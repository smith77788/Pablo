"""A restore never changes a contact without keeping the replaced version."""
import asyncio
import json
import os

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services.mini_app_auth import make_token

DSN=os.getenv("INFRAGRAM_TEST_DSN")
BASELINE=os.getenv("CONTACT_ROLLBACK_BASELINE")=="1"
pytestmark=pytest.mark.skipif(not DSN,reason="needs PostgreSQL")


def test_restore_is_bound_to_preview_and_undo_is_atomic(monkeypatch):
    from services import mini_app_api
    from services.contacts_hub.versioning_engine import create_version

    owner, other = 77064501, 77064502
    secret="1:synthetic-contact-restore"
    monkeypatch.setenv("BOT_TOKEN",secret)

    async def run():
        async with asyncpg.create_pool(DSN,min_size=2,max_size=12) as pool:
            cid=await pool.fetchval("""
                INSERT INTO unified_contacts(owner_id,first_name,notes)
                VALUES($1,'Текущая карточка','Сохранить текущий текст') RETURNING id""",owner)
            await create_version(pool,cid,owner,{
                "first_name":"Историческое имя","notes":"Историческая заметка","birthday":"2001-02-03",
                "phones":["+380000000001"],"tags":["fixture"],
            }, changed_by="fixture")
            await pool.execute("""
                CREATE FUNCTION fixture_block_contact_undo() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.owner_id = 77064501 AND NEW.changed_by = 'rollback' THEN
                        RAISE EXCEPTION 'synthetic undo write unavailable';
                    END IF;
                    RETURN NEW;
                END
                $$;
                CREATE TRIGGER fixture_block_contact_undo BEFORE INSERT ON contact_versions
                    FOR EACH ROW EXECUTE FUNCTION fixture_block_contact_undo();
            """)
            app=web.Application()
            mini_app_api.setup_routes(app,pool)
            base=f"/api/miniapp/uch/contacts/{cid}"
            restore="/rollback/1"
            async with TestClient(TestServer(app)) as client:
                async def req(method,path,revision=None,uid=owner):
                    headers={"Authorization":"Bearer "+make_token(uid,secret)} if uid else {}
                    if revision is not None:
                        headers["If-Match"]=revision
                    async with client.request(method,base+path,headers=headers) as response:
                        return response.status,await response.json()

                async def snapshot():
                    row=await pool.fetchrow("""
                        SELECT first_name,notes,birthday,phones,tags,updated_at
                        FROM unified_contacts WHERE owner_id=$1 AND id=$2""",owner,cid)
                    return dict(row)

                before=await snapshot()
                code,preview=await req("GET",restore)
                assert code==200 and preview["total"]==5
                token=preview.get("rollback_revision",'"baseline"')
                assert (await req("POST",restore,token))[0]==500
                after_failure=await snapshot()
                if BASELINE:
                    assert after_failure["first_name"]=="Историческое имя"
                    assert await pool.fetchval("SELECT count(*) FROM contact_versions WHERE contact_id=$1",cid)==1
                    print("baseline: failure writing undo returned 500 but overwrote contact")
                    return

                assert after_failure==before
                assert await pool.fetchval("SELECT count(*) FROM contact_versions WHERE contact_id=$1",cid)==1
                await pool.execute("DROP TRIGGER fixture_block_contact_undo ON contact_versions")
                # This represents another tab editing after the preview but
                # before the owner clicks Confirm. Neither fields nor history
                # may be touched by the stale restore.
                await pool.execute("""
                    UPDATE unified_contacts SET notes='Новая правка', updated_at=now()
                    WHERE owner_id=$1 AND id=$2""",owner,cid)
                changed=await snapshot()
                assert (await req("POST",restore,token))[0]==412
                assert await snapshot()==changed
                assert (await req("GET",restore,uid=other))[0]==404
                assert (await req("POST",restore,token,uid=other))[0]==404
                assert (await req("POST",restore,token,uid=None))[0]==401

                current=(await req("GET",restore))[1]["rollback_revision"]
                assert current != token
                results=await asyncio.gather(*(req("POST",restore,current) for _ in range(12)))
                assert sorted(code for code,_ in results)==[200]+[412]*11
                restored=await snapshot()
                assert restored["first_name"]=="Историческое имя"
                assert restored["birthday"].isoformat()=="2001-02-03"
                assert json.loads(restored["phones"])==["+380000000001"]
                assert restored["tags"]==["fixture"]
                assert restored["updated_at"]>changed["updated_at"]
                rows=await pool.fetch("""
                    SELECT version_num, snapshot, changed_fields FROM contact_versions
                    WHERE owner_id=$1 AND contact_id=$2 ORDER BY version_num""",owner,cid)
                assert [r["version_num"] for r in rows]==[1,2]
                assert json.loads(rows[-1]["snapshot"])["notes"]=="Новая правка"
                assert set(rows[-1]["changed_fields"])=={"first_name","notes","phones","birthday","tags"}

                no_changes=(await req("GET",restore))[1]
                assert no_changes["total"]==0
                assert (await req("POST",restore,no_changes["rollback_revision"]))[0]==200
                assert await snapshot()==restored
                assert await pool.fetchval("SELECT count(*) FROM contact_versions WHERE contact_id=$1",cid)==2
                undo=(await req("GET","/rollback/2"))[1]
                assert (await req("POST","/rollback/2",undo["rollback_revision"]))[0]==200
                assert {k:v for k,v in (await snapshot()).items() if k!="updated_at"}=={
                    k:v for k,v in changed.items() if k!="updated_at"}
                # All remaining producers share the same contact lock for history.
                versions=await asyncio.gather(*(create_version(pool,cid,owner,{"notes":str(i)}) for i in range(12)))
                assert len(set(versions))==12
                nums=await pool.fetch("SELECT version_num FROM contact_versions WHERE contact_id=$1 ORDER BY version_num",cid)
                assert [r["version_num"] for r in nums]==list(range(1,16))
                print("restore failure preserved old fields, 12 concurrent restores => 1 change, 12 version writes => 12 distinct versions")

    asyncio.run(run())
