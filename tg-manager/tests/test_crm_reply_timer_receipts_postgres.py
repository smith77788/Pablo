"""Owner-only replies and timestamp-watermark reminder receipts, no real sends."""
from datetime import datetime, timezone, timedelta
from tests.test_vault_dialogs_postgres import pool, _run, _put, _clean, OWNER  # noqa: F401
from services import crm_reply_timer as timer

def test_nudge_does_not_reintroduce_old_items(pool, monkeypatch):
    from services import crm_settings, crm_holdout, quiet_hours, notify_outbox
    uid = 997711
    now = datetime.now(timezone.utc)
    old = {"source":"vault", "conv_id":1, "user_id":1, "name":"OLD", "at":now-timedelta(hours=1), "where":"Telegram"}
    new = {"source":"vault", "conv_id":2, "user_id":2, "name":"NEW", "at":now-timedelta(minutes=20), "where":"Telegram"}
    items = [old]
    sent = []
    async def settings(*a): return {"reply_nudge":True, "reply_target_min":15, "holdout_pct":0}
    async def waiting(*a, **k): return list(items)
    async def split(*a): return {1,2}
    async def quiet(*a): return False
    async def enqueue(*a): sent.append(a[3]); return True
    monkeypatch.setattr(crm_settings,"get",settings)
    monkeypatch.setattr(timer,"waiting",waiting)
    monkeypatch.setattr(crm_holdout,"split",split)
    monkeypatch.setattr(quiet_hours,"should_hold",quiet)
    monkeypatch.setattr(notify_outbox,"enqueue",enqueue)
    _run(pool.execute("DELETE FROM crm_reply_nudges WHERE owner_id=$1",uid))
    assert _run(timer.nudge_owner(pool,uid))
    items.append(new)
    assert _run(timer.nudge_owner(pool,uid))
    assert len(sent)==2 and "NEW" in sent[1] and "OLD" not in sent[1]


def test_known_system_bot_and_non_private_chats_are_not_customers(pool):
    _clean(pool)
    _put(pool, 5101, "in", "System notification", 30)
    _put(pool, -5102, "in", "Group message", 30)
    _put(pool, 5103, "in", "Есть вопрос?", 30)
    got = _run(timer.waiting(pool,OWNER,10,bot_id=5101))
    assert {v["conv_id"] for v in got if v["source"]=="vault"} == {5103}


def test_nudge_rechecks_if_answer_arrives_before_notification(pool, monkeypatch):
    from services import crm_settings, crm_holdout, quiet_hours, notify_outbox
    uid = 997712
    item = {"source":"vault", "conv_id":1, "user_id":1, "name":"Answered", "at":datetime.now(timezone.utc)-timedelta(minutes=30),"where":"Telegram"}
    calls = []
    async def settings(*a): return {"reply_nudge":True, "reply_target_min":15, "holdout_pct":0}
    async def waiting(*a, **k):
        calls.append(1)
        return [item] if len(calls)==1 else []
    async def split(*a): return {1}
    async def quiet(*a): return False
    async def enqueue(*a): raise AssertionError("answer already received")
    monkeypatch.setattr(crm_settings,"get",settings)
    monkeypatch.setattr(timer,"waiting",waiting)
    monkeypatch.setattr(crm_holdout,"split",split)
    monkeypatch.setattr(quiet_hours,"should_hold",quiet)
    monkeypatch.setattr(notify_outbox,"enqueue",enqueue)
    _run(pool.execute("DELETE FROM crm_reply_nudges WHERE owner_id=$1",uid))
    assert not _run(timer.nudge_owner(pool,uid))
    assert not _run(pool.fetchval("SELECT 1 FROM crm_reply_nudges WHERE owner_id=$1",uid))


def test_queued_reminder_revalidates_at_delivery(pool, monkeypatch):
    from services import crm_settings, crm_holdout, quiet_hours, notify_outbox
    from types import SimpleNamespace
    _clean(pool)
    _run(pool.execute("DELETE FROM crm_reply_nudges WHERE owner_id=$1",OWNER))
    chat = 5301
    _put(pool,chat,"in","Первый вопрос?",30)
    _put(pool,5302,"in","Второй вопрос?",20)
    queued, sent, dropped = [], [], []
    async def settings(*a): return {"reply_nudge":True,"reply_target_min":15,"holdout_pct":0}
    async def split(*a): return {chat,5302}
    async def quiet(*a): return False
    async def enqueue(*a):
        queued.append({"id":1,"user_id":OWNER,"pref":a[2],"text":a[3],
                       "reply_markup":notify_outbox._markup_to_text(a[4]),"attempts":1,
                       "age_s":40,"project_key":None,"project_title":None,"topic":"sales"})
        return True
    async def claim(*a): return list(queued)
    async def send(*a, **k):
        assert k["topic"] == "sales"
        sent.append(a[2])
    async def drop(*a): dropped.append(a[1]); return True
    monkeypatch.setattr(crm_settings,"get",settings)
    monkeypatch.setattr(crm_holdout,"split",split)
    monkeypatch.setattr(quiet_hours,"should_hold",quiet)
    monkeypatch.setattr(notify_outbox,"enqueue",enqueue)
    monkeypatch.setattr(notify_outbox,"_claim",claim)
    monkeypatch.setattr(notify_outbox,"_send",send)
    monkeypatch.setattr(notify_outbox,"_drop",drop)
    assert _run(timer.nudge_owner(pool,OWNER))
    assert len(queued) == 1 and "Ждут ответа: 2" in queued[0]["text"]
    _put(pool,chat,"out","Ответ уже дан",5)
    assert _run(notify_outbox.deliver_once(pool,SimpleNamespace(id=99999)))==1
    assert "Клиент ждёт ответа" in sent[0] and "Ждут ответа: 2" not in sent[0]
    _put(pool,5302,"out","Ответ уже дан",4)
    assert _run(notify_outbox.deliver_once(pool,SimpleNamespace(id=99999)))==0
    assert len(sent) == 1 and dropped == [1,1]


def test_legacy_and_other_lead_reminders_are_not_treated_as_new_batch():
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    other = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Действие",callback_data="crmplan:weekoff")]])
    assert timer.queued_batch(other) is None
    assert timer.queued_batch(timer._markup()) is None
    stamp = datetime.now(timezone.utc)
    assert timer.queued_batch(timer._markup(batch_at=stamp)) == stamp


def test_claim_released_only_for_matching_batch_on_failed_read(pool, monkeypatch):
    from services import crm_settings, crm_holdout, quiet_hours, notify_outbox
    uid=997713
    now=datetime.now(timezone.utc)
    item={"source":"vault","conv_id":1,"user_id":1,"name":"Waiting","at":now-timedelta(minutes=30),"where":"Telegram"}
    calls=[]
    async def settings(*a): return {"reply_nudge":True,"reply_target_min":15,"holdout_pct":0}
    async def waiting(*a, **k):
        calls.append(1)
        if len(calls)==3:
            raise RuntimeError("synthetic database read failure")
        return [item]
    async def split(*a): return {1}
    async def quiet(*a): return False
    async def enqueue(*a): raise AssertionError("must not send unknown")
    monkeypatch.setattr(crm_settings,"get",settings)
    monkeypatch.setattr(timer,"waiting",waiting)
    monkeypatch.setattr(crm_holdout,"split",split)
    monkeypatch.setattr(quiet_hours,"should_hold",quiet)
    monkeypatch.setattr(notify_outbox,"enqueue",enqueue)
    _run(pool.execute("DELETE FROM crm_reply_nudges WHERE owner_id=$1",uid))
    import pytest
    with pytest.raises(RuntimeError,match="synthetic database read failure"):
        _run(timer.nudge_owner(pool,uid))
    assert not _run(pool.fetchval("SELECT 1 FROM crm_reply_nudges WHERE owner_id=$1",uid))


def test_temporarily_omitted_claims_released_without_touching_delivered(pool, monkeypatch):
    from services import crm_settings, crm_holdout, quiet_hours, notify_outbox
    uid=997714
    at=datetime.now(timezone.utc)-timedelta(minutes=30)
    items=[{"source":"vault","conv_id":i,"user_id":i,"name":f"Peer{i}","at":at,"where":"Telegram"} for i in (1,2)]
    reads=[]
    sent=[]
    async def settings(*a): return {"reply_nudge":True,"reply_target_min":15,"holdout_pct":0}
    async def waiting(*a,**k):
        reads.append(1)
        return [items[0]] if len(reads)==3 else list(items)
    async def split(*a): return {1,2}
    async def quiet(*a): return False
    async def enqueue(*a): sent.append(a[3]); return True
    monkeypatch.setattr(crm_settings,"get",settings)
    monkeypatch.setattr(timer,"waiting",waiting)
    monkeypatch.setattr(crm_holdout,"split",split)
    monkeypatch.setattr(quiet_hours,"should_hold",quiet)
    monkeypatch.setattr(notify_outbox,"enqueue",enqueue)
    _run(pool.execute("DELETE FROM crm_reply_nudges WHERE owner_id=$1",uid))
    assert _run(timer.nudge_owner(pool,uid)) and "Peer1" in sent[0] and "Peer2" not in sent[0]
    assert {x["conv_id"] for x in _run(pool.fetch("SELECT conv_id FROM crm_reply_nudges WHERE owner_id=$1",uid))}=={1}
    assert _run(timer.nudge_owner(pool,uid)) and "Peer2" in sent[1] and "Peer1" not in sent[1]


def test_delivery_releases_only_omitted_exact_batch(pool, monkeypatch):
    from services import crm_settings
    uid=997715
    at=datetime.now(timezone.utc)-timedelta(minutes=30)
    batch=datetime.now(timezone.utc)-timedelta(seconds=40)
    _run(pool.execute("DELETE FROM crm_reply_nudges WHERE owner_id IN($1,$2)",uid,uid+1))
    for owner, conv, stamp, sent_at in [(uid,1,at,batch),(uid,2,at,batch),(uid,3,at+timedelta(seconds=1),batch+timedelta(seconds=1)),(uid+1,2,at,batch)]:
        _run(pool.execute("INSERT INTO crm_reply_nudges(owner_id, source, conv_id,last_in_at,sent_at) VALUES($1,'vault',$2,$3,$4)",owner,conv,stamp,sent_at))
    items=[{"source":"vault","conv_id":1,"user_id":1,"name":"Peer1","at":at,"where":"Telegram"}]
    async def settings(*a): return {"reply_nudge":True,"reply_target_min":15,"holdout_pct":0}
    async def waiting(*a,**k): return list(items)
    monkeypatch.setattr(crm_settings,"get",settings)
    monkeypatch.setattr(timer,"waiting",waiting)
    result=_run(timer.refresh_queued_batch(pool,uid,batch))
    assert "Peer1" in result[0] and "Peer2" not in result[0]
    assert {(r["owner_id"],r["conv_id"]) for r in _run(pool.fetch("SELECT owner_id,conv_id FROM crm_reply_nudges WHERE owner_id IN($1,$2)",uid,uid+1))}=={(uid,1),(uid,3),(uid+1,2)}
    items.clear()
    assert _run(timer.refresh_queued_batch(pool,uid,batch)) is None
    assert {(r["owner_id"],r["conv_id"]) for r in _run(pool.fetch("SELECT owner_id,conv_id FROM crm_reply_nudges WHERE owner_id IN($1,$2)",uid,uid+1))}=={(uid,3),(uid+1,2)}


def test_no_timestamp_only_mutating_action_on_reminder():
    item={"source":"vault","conv_id":1,"user_id":1,"name":"Peer1","at":datetime.now(timezone.utc),"where":"Telegram"}
    kb=timer._markup([item],batch_at=item["at"])
    assert all(not (b.callback_data or "").startswith("crmplan:done:") for row in kb.inline_keyboard for b in row)


def test_delivery_does_not_send_when_release_receipt_write_fails(pool, monkeypatch):
    from services import crm_settings
    import pytest
    uid=997717
    at=datetime.now(timezone.utc)-timedelta(minutes=30)
    batch=datetime.now(timezone.utc)-timedelta(seconds=40)
    _run(pool.execute("DELETE FROM crm_reply_nudges WHERE owner_id=$1",uid))
    for conv in (1,2):
        _run(pool.execute("INSERT INTO crm_reply_nudges(owner_id,source,conv_id,last_in_at,sent_at) VALUES($1,'vault',$2,$3,$4)",uid,conv,at,batch))
    async def settings(*a): return {"reply_nudge":True,"reply_target_min":15,"holdout_pct":0}
    async def waiting(*a,**k):
        return [{"source":"vault","conv_id":1,"user_id":1,"name":"Peer1","at":at,"where":"Telegram"}]
    async def no_write(*a,**k): raise RuntimeError("synthetic release write failure")
    monkeypatch.setattr(crm_settings,"get",settings)
    monkeypatch.setattr(timer,"waiting",waiting)
    monkeypatch.setattr(timer,"_release_receipts",no_write)
    with pytest.raises(RuntimeError,match="synthetic release write failure"):
        _run(timer.refresh_queued_batch(pool,uid,batch))
    assert _run(pool.fetchval("SELECT count(*) FROM crm_reply_nudges WHERE owner_id=$1",uid))==2


def test_disabled_queued_reminder_releases_exact_batch(pool, monkeypatch):
    from services import crm_settings
    uid=997718
    at=datetime.now(timezone.utc)-timedelta(minutes=30)
    batch=datetime.now(timezone.utc)-timedelta(seconds=40)
    _run(pool.execute("DELETE FROM crm_reply_nudges WHERE owner_id=$1",uid))
    for conv, sent_at in ((1,batch),(2,batch+timedelta(seconds=1))):
        _run(pool.execute("INSERT INTO crm_reply_nudges(owner_id,source,conv_id,last_in_at,sent_at) VALUES($1,'vault',$2,$3,$4)",uid,conv,at,sent_at))
    async def settings(*a): return {"reply_nudge":False,"reply_target_min":15,"holdout_pct":0}
    async def waiting(*a,**k): raise AssertionError("disabled owner must not read messages")
    monkeypatch.setattr(crm_settings,"get",settings)
    monkeypatch.setattr(timer,"waiting",waiting)
    assert _run(timer.refresh_queued_batch(pool,uid,batch)) is None
    assert {r["conv_id"] for r in _run(pool.fetch("SELECT conv_id FROM crm_reply_nudges WHERE owner_id=$1",uid))}=={2}
