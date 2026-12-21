"""Publication transport ambiguity is never permission to replay."""
import json

import asyncpg
import pytest

from tests.test_community_publication_outcome_postgres import _new_material, migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["lost", "gateway", "malformed", "redirect", "refused",
                                   "429_then_ok", "429_cancelled", "429_then_lost"])
async def test_publication_transport_preserves_guard(monkeypatch, migrated_local_dsn, mode):  # noqa: F811
    from services import bot_api, community_builder as cb
    monkeypatch.setattr(bot_api, "api_url", lambda *_args: "https://fixture.invalid/publication")
    monkeypatch.setattr(bot_api, "_semaphore", None)
    monkeypatch.setattr(bot_api, "_BASE_BACKOFF", 0)
    accepted = (200, {"ok": True, "result": {"message_id": 711}})
    lost = (200, TimeoutError("fixture lost response after acceptance"))
    flood = (429, {"ok": False, "error_code": 429, "parameters": {"retry_after": 3}})
    # The first provider refusal is definite. A rejected/malformed envelope,
    # gateway, redirect or broken acknowledgement is not a refusal.
    scripts = {
        "lost": [lost, accepted],
        "gateway": [(502, {"ok": False, "error_code": 502}), accepted],
        "malformed": [(200, ValueError("fixture invalid JSON")), accepted],
        "redirect": [(307, {"ok": True, "result": {"message_id": 711}}), accepted],
        "refused": [(403, {"ok": False, "error_code": 403, "description": "fixture denied"})],
        "429_then_ok": [flood, accepted],
        "429_cancelled": [flood, accepted],
        "429_then_lost": [flood, lost, accepted],
    }
    replies, sent, pauses, progress = list(scripts[mode]), [], [], []

    class SyntheticSession:
        def post(self, url, **kwargs):
            assert url == "https://fixture.invalid/publication"
            sent.append(kwargs)
            status, report = replies.pop(0)

            class Response:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, *_args):
                    return None

                async def json(self):
                    if isinstance(report, Exception):
                        raise report
                    return report

            response = Response()
            response.status = status
            return response

    async def noop(*_args):
        return None

    async def pause(n):
        pauses.append(n)

    async def cancelled():
        return mode == "429_cancelled"

    async def update(n):
        progress.append(n)

    async def thread(*_args):
        return True, 73

    monkeypatch.setattr(cb, "_publish_thread", thread)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        owner = 987181
        cid = await pool.fetchval(
            "INSERT INTO cb_communities(owner_id,tg_chat_id) VALUES($1,$2) RETURNING id", owner, -781)
        oid = await _new_material(pool, "listing", cid, "Synthetic listing", "approved", None)
        params = {"target": "listing", "id": oid, "community_id": cid}
        qid = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id,op_type,status,params)
               VALUES ($1,'community_publish','pending',$2::jsonb) RETURNING id""",
            owner, json.dumps(params))
        hooks = cb.Hooks(is_cancelled=cancelled, progress=update, declare_total=noop, pause=pause)
        transport = cb.BotApiTelegram(SyntheticSession(), "fixture")

        async def submit():
            return await cb.run_publish(pool, transport, owner_id=owner, params=params, hooks=hooks, op_id=qid)

        result = await submit()
        row = await pool.fetchrow("SELECT status,tg_message_id FROM cb_listings WHERE id=$1", oid)
        if mode == "429_then_ok":
            assert result["status"] == "done" and progress == [1] and row["tg_message_id"] == 711
        elif mode in {"refused", "429_cancelled"}:
            assert result["status"] == "failed" and row["status"] == "approved" and not progress
        else:
            assert result["status"] == "partial" and result["ok"] == 0 and not progress
            assert result["community_publication_unconfirmed"] is True and "message_id" not in result
            assert row["status"] == "published" and row["tg_message_id"] is None
            later = await submit()
            assert later["status"] == "partial" and not progress
        assert len(sent) == (2 if mode in {"429_then_ok", "429_then_lost"} else 1)
        assert pauses == ([4.0] if mode.startswith("429_") else [])
        assert all(s["allow_redirects"] is False and "publication_send" not in s["json"]
                   and "retry_ambiguous" not in s["json"] for s in sent)
