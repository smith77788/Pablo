"""Маршруты Community Builder Workspace (экран screens/community_builder.js).

Все ручки сообщества проверяют владельца ДО чтения (`_own`), id берётся из
адреса. Изменения, которые трогают Telegram (развёртывание, публикация,
приглашения в клуб), не выполняются здесь: они ставятся операциями в общую
очередь (`operation_bus.submit`) и исполняются воркером с журналом,
прогрессом и отменой.

Слепок маршрутов — tests/test_miniapp_routes_are_not_lost.py.
"""
from __future__ import annotations

import json
import asyncio
import os
from datetime import datetime, timezone
from typing import Any

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (_err, _get_uid, _json_resp, _list_limit,
                                       _list_offset, _page_meta, _safe_fetchval,
                                       log)
    from services import community_ai as cai
    from services import community_builder as cb
    from services import community_designer as cdz
    from services import community_i18n as ci
    from services import community_translate as ctr
    from services import community_exchange as ex
    from services import community_trust as trust
    from services import community_ventures as cv
    from services import community_agents as cag
    from services import community_brain as brain
    from services import community_relay as relay
    from services import community_brain_import as brain_import
    from services import community_graph as cg
    from services import community_opportunities as opp
    from services import community_society as soc
    from services import community_templates as ct

    # ── общие помощники ──────────────────────────────────────────────────
    async def _body(request: web.Request) -> dict[str, Any]:
        try:
            data = await request.json()
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    def _int(v: Any, default: int | None = None) -> int | None:
        try:
            return int(str(v).strip())
        except (TypeError, ValueError):
            return default

    async def _own_cb_community(request: web.Request) -> tuple[int | None, int | None, web.Response | None]:
        """Калитка каждой ручки сообщества: id из адреса принадлежит uid.

        Всё, что ручка читает дальше по `community_id`, скоупится этой
        проверкой: таблицы cb_* висят на cb_communities и своего owner_id не
        имеют. Признана храповиком test_miniapp_path_param_scope_ratchet."""
        uid = _get_uid(request)
        if not uid:
            return None, None, _err("Unauthorized", 401)
        cid = _int(request.match_info.get("cid"))
        if cid is None:
            return uid, None, _err("Неверный идентификатор сообщества", 400)
        # fail-closed: ошибка базы даёт None — то есть отказ, а не пропуск.
        if not await _safe_fetchval(pool, "SELECT 1 FROM cb_communities WHERE id=$1 AND owner_id=$2", cid, uid):
            return uid, None, _err("Сообщество не найдено", 404)
        return uid, cid, None

    def _dt(v: Any) -> datetime | None:
        if not v:
            return None
        try:
            d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("Неверная дата")
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)

    def _tg():
        import aiohttp
        from config import BOT_TOKEN
        sess = aiohttp.ClientSession()
        return sess, cb.BotApiTelegram(sess, BOT_TOKEN), int(str(BOT_TOKEN).split(":", 1)[0])

    _BOT_ME: dict[str, Any] = {}

    async def _bot_username(tg) -> str:
        if "username" not in _BOT_ME:
            try:
                me = await tg.call("getMe")
                _BOT_ME["username"] = me.get("username") or ""
            except cb.TgError:
                return ""
        return _BOT_ME["username"]

    async def _submit(uid: int, op_type: str, params: dict[str, Any], *, total: int = 0,
                      scheduled_for: datetime | None = None) -> int:
        from services import operation_bus
        return await operation_bus.submit(pool, uid, op_type, params, total_items=total,
                                          scheduled_for=scheduled_for)

    # ── обзор, шаблоны ───────────────────────────────────────────────────
    async def cb_overview(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            communities = await cb.list_communities(pool, uid)
            attached = {c["tg_chat_id"] for c in communities}
            rows = await pool.fetch(
                "SELECT chat_id, title, username FROM guard_chats WHERE owner_id=$1 AND is_active "
                "ORDER BY updated_at DESC LIMIT 100", uid)
            candidates = [dict(r) for r in rows if r["chat_id"] not in attached]
            sess, tg, _ = _tg()
            try:
                bot_username = await _bot_username(tg)
            finally:
                await sess.close()
            acc_rows = await pool.fetch(
                "SELECT id, phone, first_name, username FROM tg_accounts "
                "WHERE owner_id=$1 AND is_active AND session_str IS NOT NULL "
                "ORDER BY last_used DESC NULLS LAST LIMIT 100", uid)
            accounts = [{"id": r["id"],
                         "label": (r["first_name"] or "").strip()
                                  or ("@" + r["username"] if r["username"] else "")
                                  or r["phone"] or f"#{r['id']}"}
                        for r in acc_rows]
            return _json_resp({"communities": communities, "candidates": candidates,
                               "templates": await cb.list_templates(pool, uid),
                               "bot_username": bot_username, "parts": cb.PARTS,
                               "required_rights": list(cb.REQUIRED_BOT_RIGHTS.values()),
                               "kinds": ct.TEMPLATE_KINDS, "langs": ci.catalog(),
                               "default_lang": ci.DEFAULT_LANG, "accounts": accounts})
        except Exception as exc:
            log.exception("cb_overview uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать сводку сообщества.")

    async def cb_template_get(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        t = await cb.get_template(pool, uid, request.match_info["key"])
        if not t:
            return _err("Шаблон не найден", 404)
        return _json_resp({"template": t, "permission_labels": ct.PERMISSION_LABELS})

    async def cb_template_save(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data = await _body(request)
        raw = data.get("config")
        if isinstance(data.get("json"), str):
            raw = data["json"]
        try:
            res = await cb.save_template(pool, uid, raw, key=str(data.get("key") or ""),
                                         title=str(data.get("title") or ""))
        except ct.ConfigError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True, **res})

    async def cb_template_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        ok = await cb.delete_template(pool, uid, request.match_info["key"])
        return _json_resp({"ok": ok}) if ok else _err("Шаблон не найден или встроенный", 404)

    async def cb_design(request: web.Request) -> web.Response:
        """Спроектировать конфигурацию по описанию словами. Ничего не сохраняет
        и в Telegram не ходит: результат владелец смотрит, правит и только
        потом применяет к сообществу или сохраняет шаблоном."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data = await _body(request)
        try:
            cfg = await cdz.design(uid, str(data.get("text") or ""), base_key=str(data.get("base") or ""),
                                   min_sections=_int(data.get("min_sections"), 5) or 5,
                                   max_sections=_int(data.get("max_sections"), 14) or 14,
                                   lang=ci.norm_lang(data.get("lang"), ci.DEFAULT_LANG))
        except ct.ConfigError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("cb_design uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось собрать проект сообщества.")
        return _json_resp({"ok": True, "config": cfg,
                           "sections": len(cfg["sections"]),
                           "posts": sum(len(x.get("posts") or []) for x in cfg["sections"])})

    async def cb_from_link(request: web.Request) -> web.Response:
        """Канал или сайт владельца → шаблон с разделами и базой знаний."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data = await _body(request)
        try:
            res = await cdz.from_link(pool, uid, str(data.get("link") or "")[:500],
                                      lang=ci.norm_lang(data.get("lang"), ci.DEFAULT_LANG))
        except ct.ConfigError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("cb_from_link uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось разобрать ссылку на сообщество.")
        return _json_resp({"ok": True, **res})

    async def cb_template_export(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        t = await cb.get_template(pool, uid, request.match_info["key"])
        if not t:
            return _err("Шаблон не найден", 404)
        return _json_resp({"json": ct.export_json(t), "filename": f"{t['key']}.json"})

    # ── группа: проверка и привязка ──────────────────────────────────────
    async def _inspect_for(uid: int, chat: Any) -> dict[str, Any]:
        sess, tg, bot_id = _tg()
        try:
            res = await cb.inspect_chat(tg, chat, bot_id)
            if res.get("chat_id"):
                try:
                    me = await tg.call("getChatMember", chat_id=res["chat_id"], user_id=uid)
                    res["owner_is_admin"] = me.get("status") in ("creator", "administrator")
                except cb.TgError:
                    res["owner_is_admin"] = False
                if not res["owner_is_admin"]:
                    res["ok"] = False
                    res["problems"].insert(0, "Вы не администратор этой группы — привязать её может только админ.")
            res["bot_username"] = await _bot_username(tg)
            return res
        finally:
            await sess.close()

    def _chat_ref(v: Any) -> Any:
        s = str(v or "").strip()
        if s.startswith("https://t.me/"):
            s = "@" + s.split("/")[3]
        if s.lstrip("-").isdigit():
            return int(s)
        return s if s.startswith("@") else ("@" + s if s else "")

    async def cb_inspect(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        ref = _chat_ref((await _body(request)).get("chat"))
        if not ref:
            return _err("Укажите группу: @username, ссылку или числовой id", 400)
        try:
            return _json_resp(await _inspect_for(uid, ref))
        except Exception:
            log.exception("cb_inspect uid=%s", uid)
            return _err("Не удалось проверить группу — повторите через минуту", 409)

    async def cb_create(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data = await _body(request)
        ref = _chat_ref(data.get("chat"))
        tkey = str(data.get("template_key") or "infragram_society")
        if not ref:
            return _err("Выберите группу", 400)
        try:
            info = await _inspect_for(uid, ref)
        except Exception:
            log.exception("cb_create inspect uid=%s", uid)
            return _err("Не удалось проверить группу — повторите через минуту", 409)
        if not info.get("chat_id"):
            return _err("; ".join(info.get("problems") or ["Группа недоступна боту"]), 400)
        if not info.get("owner_is_admin"):
            return _err("Вы не администратор этой группы", 403)
        lang = ci.norm_lang(data.get("lang"))
        try:
            config = None
            if lang:
                # Шаблон на другом языке переводится ДО записи: сообщество
                # появляется сразу на нужном языке или не появляется вовсе.
                tpl = await cb.get_template(pool, uid, tkey)
                if not tpl:
                    return _err("Шаблон не найден", 404)
                if ci.community_lang(tpl) != lang:
                    config = await ctr.translate_template(pool, uid, tpl, lang)
            com = await cb.create_community(
                pool, uid, int(info["chat_id"]), tkey,
                chat_info={k: info.get(k) for k in ("title", "username", "description", "is_forum",
                                                    "missing_rights", "problems")},
                overrides={"title": data.get("title"), "description": data.get("description")},
                config=config)
            await soc.kb_seed_from_config(pool, com["id"], com["config"])
        except ct.ConfigError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True, "community": com, "check": info})

    # ── сообщество ───────────────────────────────────────────────────────
    async def cb_get(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com = await cb.get_community(pool, uid, cid)
        ledger = await cb.deploy_items(pool, cid)
        com["ai_settings"] = cai.merge_settings(com.get("ai_settings"))
        com["threads"] = await cb.section_threads(pool, cid)
        username = (com.get("chat_info") or {}).get("username") or ""
        com["links"] = {k: cb.topic_link(com["tg_chat_id"], v, username) for k, v in com["threads"].items()}
        stats = {"done": sum(1 for r in ledger.values() if r["status"] == "done"),
                 "failed": sum(1 for r in ledger.values() if r["status"] == "failed"),
                 "claimed": sum(1 for r in ledger.values() if r["status"] == "claimed")}
        return _json_resp({"community": com, "ledger_stats": stats,
                           "permission_labels": ct.PERMISSION_LABELS, "langs": ci.catalog()})

    async def cb_config_put(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        try:
            cfg = await cb.save_config(pool, uid, cid, (await _body(request)).get("config"))
        except ct.ConfigError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True, "config": cfg})

    async def cb_translate(request: web.Request) -> web.Response:
        """Перевод конфигурации из редактора: всё сообщество, один раздел или
        языковые версии разделов. Ничего не сохраняет и в Telegram не ходит —
        экран получает конфигурацию, показывает её и сохраняет как обычную
        правку, а темы в группе меняет развёртывание (на месте, по ключам)."""
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        lang = ci.norm_lang(data.get("lang"))
        if not lang:
            return _err("Выберите язык", 400)
        raw = data.get("config")
        if not isinstance(raw, dict):
            raw = (await cb.get_community(pool, uid, cid) or {}).get("config") or {}
        mode = str(data.get("mode") or "all")
        try:
            if mode == "all":
                cfg = await ctr.translate_config(pool, uid, raw, lang)
                added: list[str] = []
            elif mode == "section":
                cfg = await ctr.translate_section(pool, uid, raw, str(data.get("key") or ""), lang)
                added = []
            elif mode == "versions":
                keys = [str(k) for k in (data.get("keys") or [])][:ct.MAX_SECTIONS]
                cfg, added = await ctr.add_language_versions(pool, uid, raw, keys, lang)
            else:
                return _err("Неизвестное действие перевода", 400)
        except ct.ConfigError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("cb_translate uid=%s cid=%s", uid, cid)
            return _owner_reason.response(
                exc, fallback="Не удалось перевести текст.")
        return _json_resp({"ok": True, "config": cfg, "added": added, "lang_label": ci.label(lang)})

    async def cb_apply_template(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        try:
            cfg = await cb.apply_template(pool, uid, cid, str((await _body(request)).get("template_key") or ""))
        except ct.ConfigError as e:
            return _err(str(e), 400)
        await soc.kb_seed_from_config(pool, cid, cfg)
        return _json_resp({"ok": True, "config": cfg})

    async def cb_save_as_template(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com = await cb.get_community(pool, uid, cid)
        data = await _body(request)
        try:
            res = await cb.save_template(pool, uid, com["config"], title=str(data.get("title") or com["title"]))
        except ct.ConfigError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True, **res})

    async def cb_create_group(request: web.Request) -> web.Response:
        """«Создать группу за меня»: ставит операцию, которая аккаунтом владельца
        создаёт форум-супергруппу, вводит бота администратором и запускает
        развёртывание. Само создание необратимо и выполняется воркером —
        поэтому только по явному действию владельца (эта ручка) и с отметкой
        идемпотентности внутри операции."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        data = await _body(request)
        tkey = str(data.get("template_key") or "infragram_society")
        if not await cb.get_template(pool, uid, tkey):
            return _err("Шаблон не найден", 404)
        has_acc = await _safe_fetchval(
            pool, "SELECT 1 FROM tg_accounts WHERE owner_id=$1 AND is_active AND session_str IS NOT NULL LIMIT 1", uid)
        if not has_acc:
            return _err("Нет активного аккаунта: добавьте аккаунт, которым бот создаст группу", 400)
        params = {"template_key": tkey, "lang": ci.norm_lang(data.get("lang")),
                  "title": str(data.get("title") or "").strip()[:128],
                  "description": str(data.get("description") or "").strip()[:255]}
        acc_id = _int(data.get("account_id"))
        if acc_id is not None:
            if not await _safe_fetchval(
                    pool, "SELECT 1 FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active", acc_id, uid):
                return _err("Аккаунт не найден", 404)
            params["account_id"] = acc_id
        try:
            op_id = await _submit(uid, "community_create_group", params)
        except PermissionError as exc:
            return _err(str(exc), 403)
        return _json_resp({"ok": True, "op_id": op_id})

    def _only_force(data: dict[str, Any]) -> tuple[list[str] | None, list[str] | None]:
        only = [p for p in (data.get("only") or []) if p in cb.PARTS] or None
        force = [str(k)[:120] for k in (data.get("force_keys") or [])][:50] or None
        return only, force

    async def cb_preview(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        only, force = _only_force(await _body(request))
        com = await cb.get_community(pool, uid, cid)
        try:
            cfg = ct.validate_config(com["config"])
        except ct.ConfigError as e:
            return _err(str(e), 400)
        items = cb.plan(cfg, await cb.deploy_items(pool, cid), chat_info=com.get("chat_info"),
                        only=only, force_keys=force)
        counts: dict[str, int] = {}
        for it in items:
            counts[it["action"]] = counts.get(it["action"], 0) + 1
        return _json_resp({"items": items, "counts": counts})

    async def cb_deploy(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        only, force = _only_force(await _body(request))
        com = await cb.get_community(pool, uid, cid)
        if com["status"] == "deploying" and com.get("last_op_id"):
            st = await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1 AND owner_id=$2",
                                     com["last_op_id"], uid)
            if st in ("pending", "running"):
                return _json_resp({"ok": True, "op_id": com["last_op_id"], "already": True})
        try:
            ct.validate_config(com["config"])
            op_id = await _submit(uid, "community_deploy",
                                  {"community_id": cid, "only": only or [], "force_keys": force or []})
        except PermissionError as exc:
            return _err(str(exc), 403)
        except ct.ConfigError as e:
            return _err(str(e), 400)
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("cb_deploy uid=%s cid=%s", uid, cid)
            return _owner_reason.response(
                exc, fallback="Развёртывание сообщества не запущено.")
        await pool.execute("UPDATE cb_communities SET last_op_id=$2, status='deploying', updated_at=now() "
                           "WHERE id=$1", cid, op_id)
        return _json_resp({"ok": True, "op_id": op_id})

    async def cb_recheck(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com = await cb.get_community(pool, uid, cid)
        try:
            info = await _inspect_for(uid, com["tg_chat_id"])
        except Exception:
            log.exception("cb_recheck uid=%s", uid)
            return _err("Не удалось проверить группу — повторите через минуту", 409)
        await pool.execute("UPDATE cb_communities SET chat_info=$2::jsonb, updated_at=now() WHERE id=$1",
                           cid, json.dumps({k: info.get(k) for k in ("title", "username", "description", "is_forum",
                                                                    "missing_rights", "problems")}, ensure_ascii=False))
        return _json_resp(info)

    async def cb_archive(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        await cb.archive_community(pool, uid, cid)
        return _json_resp({"ok": True})

    async def cb_ops(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        rows = await pool.fetch(
            """SELECT id, op_type, status, done_items, total_items, created_at, finished_at, result
               FROM operation_queue WHERE owner_id=$1 AND op_type LIKE 'community\\_%'
                 AND params->>'community_id' = $2 ORDER BY id DESC LIMIT 40""", uid, str(cid))
        out = []
        for r in rows:
            d = dict(r)
            res = d.pop("result", None)
            if isinstance(res, str):
                try:
                    res = json.loads(res)
                except ValueError:
                    res = {}
            d["summary"] = (res or {}).get("summary") if isinstance(res, dict) else ""
            out.append(d)
        total = int(await pool.fetchval(
            """SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 AND op_type LIKE 'community\\_%'
                 AND params->>'community_id' = $2""", uid, str(cid)) or 0)
        return _json_resp({"ops": out, "total": total})

    # ── участники, компании ──────────────────────────────────────────────
    async def cb_members(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        q = request.query
        ver = {"1": True, "0": False}.get(q.get("verified", ""))
        res = await soc.list_members(pool, cid, q=q.get("q", ""), role=q.get("role", ""), verified=ver,
                                     sort=q.get("sort", "activity"), limit=_int(q.get("limit"), 50) or 50,
                                     offset=_int(q.get("offset"), 0) or 0)
        res["roles"] = soc.ROLES
        return _json_resp(res)

    async def cb_member_set(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        mid = _int(request.match_info.get("mid"))
        data = await _body(request)
        try:
            row = await soc.set_member(pool, cid, mid or 0, role=data.get("role"),
                                       verified=data.get("verified"), verify_note=data.get("verify_note"),
                                       banned=data.get("banned"), actor=f"владелец {uid}")
        except ValueError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True, "member": row}) if row else _err("Участник не найден", 404)

    async def cb_companies(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        limit, offset = _list_limit(request, 50, 200), _list_offset(request)
        data = await soc.list_companies(pool, cid, request.query.get("q", ""),
                                        limit=limit, offset=offset)
        return _json_resp({**data, **_page_meta(offset, limit,
                                                len(data["items"]), data["total"])})

    async def cb_company_save(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        try:
            return _json_resp({"ok": True, "company": await soc.save_company(pool, cid, await _body(request))})
        except ValueError as e:
            return _err(str(e), 400)

    async def cb_company_delete(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        ok = await soc.delete_company(pool, cid, _int(request.match_info.get("oid"), 0) or 0)
        return _json_resp({"ok": ok})

    # ── маркетплейс ─────────────────────────────────────────────────────
    async def cb_listings(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        q = request.query
        return _json_resp({"items": await soc.list_listings(pool, cid, status=q.get("status", ""),
                                                            kind=q.get("kind", ""), limit=100),
                           "kinds": soc.LISTING_KINDS, "statuses": soc.LISTING_STATUSES})

    async def cb_listing_create(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        try:
            row = await soc.create_listing(pool, cid, str(data.get("kind") or "offer"),
                                           title=str(data.get("title") or ""), body=str(data.get("body") or ""),
                                           author_name=str(data.get("author_name") or "Администрация"),
                                           tags=data.get("tags") or [], source="owner", status="approved",
                                           price=ex.parse_price(data.get("price")),
                                           category=str(data.get("category") or ""))
        except ValueError as e:
            return _err(str(e), 400)
        try:
            op_id = await _submit(uid, "community_publish", {"community_id": cid, "target": "listing", "id": row["id"]},
                                  total=1)
        except PermissionError as exc:
            return _err(str(exc), 403)
        return _json_resp({"ok": True, "listing": row, "op_id": op_id})

    async def cb_listing_decision(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        lid = _int(request.match_info.get("lid"), 0) or 0
        data = await _body(request)
        decision = str(data.get("decision") or "")
        try:
            row = await soc.moderate_listing(pool, cid, lid, decision, str(data.get("reason") or ""),
                                             actor=f"владелец {uid}")
        except ValueError as e:
            return _err(str(e), 400)
        if not row:
            return _err("Публикация не найдена или уже обработана", 404)
        op_id = None
        if decision == "approve":
            try:
                op_id = await _submit(uid, "community_publish", {"community_id": cid, "target": "listing", "id": lid},
                                      total=1)
            except PermissionError as exc:
                return _err(str(exc), 403)
        return _json_resp({"ok": True, "listing": row, "op_id": op_id})

    # ── биржа: заказы, споры, отзывы ────────────────────────────────────
    async def cb_exchange(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        q = request.query
        res = await ex.list_orders(pool, cid, status=q.get("status", ""), limit=50,
                                   offset=_int(q.get("offset"), 0) or 0)
        return _json_resp({"stats": await ex.stats(pool, cid), "orders": res["items"], "total": res["total"],
                           "statuses": ex.STATUSES, "resolutions": ex.RESOLUTIONS})

    async def cb_order_get(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        o = await ex.order_history(pool, cid, _int(request.match_info.get("oid"), 0) or 0)
        if not o:
            return _err("Заказ не найден", 404)
        # Право на отзыв считает БИРЖА, а не экран: иначе кнопка «Оценить»
        # появлялась бы там, где запись её отвергнет (чужая сделка, незакрытый
        # заказ, истёкшее окно), и владелец узнавал бы об этом по нажатию.
        o["review_state"] = ex.review_state(o, o.get("reviews") or [], uid)
        return _json_resp({"order": o})

    async def cb_order_review(request: web.Request) -> web.Response:
        """Оценить вторую сторону по завершённому заказу — из мини-аппа.

        Звёзды и текст умел только бот (кнопки под сообщением о завершении
        заказа и `/review` в группе). Владелец, который ведёт биржу в
        мини-аппе, видел чужие отзывы и мог их прятать, а поставить свой по
        собственной сделке было негде: он уходил в бота. Запись — та же
        `community_exchange.add_review`, второго правила о сроке и о
        «звёзды один раз» здесь нет.
        """
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        oid = _int(request.match_info.get("oid"), 0) or 0
        order = await ex.order_history(pool, cid, oid)
        if not order:
            return _err("Заказ не найден", 404)
        data = await _body(request)
        stars = _int(data.get("stars"), 0) or None
        body = str(data.get("body") or "").strip()
        state = ex.review_state(order, order.get("reviews") or [], uid)
        if stars is not None and not state["can_stars"]:
            return _err(state["reason"] or "Оценку поставить нельзя", 409)
        if stars is None and not state["can_body"]:
            return _err(state["reason"] or "Сначала поставьте оценку", 409)
        if stars is None and not body:
            return _err("Напишите текст отзыва", 400)
        try:
            await ex.add_review(pool, oid, author_tg=uid, stars=stars, body=body)
        except ValueError as e:
            return _err(str(e), 409)
        fresh = await ex.order_history(pool, cid, oid)
        if not fresh:
            return _err("Заказ не найден", 404)
        fresh["review_state"] = ex.review_state(fresh, fresh.get("reviews") or [], uid)
        if not fresh["review_state"]["stars"] and stars is not None:
            # Перечитали и отзыва нет — не говорим «сохранено».
            return _err("Отзыв не сохранился, попробуйте ещё раз", 503)
        return _json_resp({"ok": True, "order": fresh})

    async def cb_order_resolve(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        try:
            o = await ex.resolve_dispute(pool, cid, _int(request.match_info.get("oid"), 0) or 0,
                                         resolution=str(data.get("resolution") or ""),
                                         note=str(data.get("note") or ""), actor=f"владелец {uid}")
        except ValueError as e:
            return _err(str(e), 400)
        if not o:
            return _err("Спор уже решён или заказ не в споре", 409)
        try:
            op_id = await _submit(uid, "community_publish", {"community_id": cid, "target": "order_event",
                                                             "id": o["event_id"]}, total=1)
        except PermissionError as exc:
            # Решение уже записано (стороны увидят его в /orders) — честно
            # говорим, что не ушло только уведомление, и почему.
            return _err(f"Решение записано, но уведомление сторонам не отправлено: {exc}", 403)
        return _json_resp({"ok": True, "order": o, "op_id": op_id, "notified": True})

    async def cb_review_hide(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        ok = await ex.hide_review(pool, cid, _int(request.match_info.get("rid"), 0) or 0,
                                  hidden=bool(data.get("hidden", True)))
        return _json_resp({"ok": True}) if ok else _err("Отзыв не найден", 404)

    # ── проекты участников ──────────────────────────────────────────────
    async def cb_ventures(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        res = await cv.list_ventures(pool, cid, stage=request.query.get("stage", "active"), limit=50)
        return _json_resp({"items": res["items"], "total": res["total"], "stages": cv.STAGES})

    async def cb_venture_get(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        vid = _int(request.match_info.get("vid"), 0) or 0
        v = await cv.get_venture(pool, cid, vid)
        if not v:
            return _err("Проект не найден", 404)
        return _json_resp({"venture": v, "candidates": await cv.suggest_candidates(pool, cid, vid, viewer="owner"),
                           "stages": cv.STAGES})

    async def cb_venture_stage(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        try:
            v = await cv.set_stage(pool, cid, _int(request.match_info.get("vid"), 0) or 0,
                                   str(data.get("stage") or ""), note=str(data.get("note") or ""))
        except ValueError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True, "venture": v}) if v else _err("Проект не найден", 404)

    async def cb_venture_role(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        try:
            r = await cv.add_role(pool, cid, _int(request.match_info.get("vid"), 0) or 0, str(data.get("title") or ""))
        except ValueError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True, "role": r}) if r else _err("Проект не найден", 404)

    async def cb_venture_milestone(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        try:
            due = _dt(data.get("due"))
            r = await cv.add_milestone(pool, cid, _int(request.match_info.get("vid"), 0) or 0,
                                       str(data.get("title") or ""), due=due.date() if due else None)
        except ValueError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True, "milestone": r}) if r else _err("Проект не найден", 404)

    async def cb_venture_milestone_done(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        try:
            r = await cv.complete_milestone(pool, cid, _int(request.match_info.get("mid"), 0) or 0,
                                            evidence=str(data.get("evidence") or ""))
        except ValueError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True, "milestone": r}) if r else _err("Веха не найдена или уже закрыта", 409)

    async def cb_venture_app_decide(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        r = await cv.decide(pool, _int(request.match_info.get("aid"), 0) or 0,
                            accept=bool(data.get("accept")), community_id=cid)
        return _json_resp({"ok": True, "application": r}) if r else _err("Заявка уже решена или роль занята", 409)

    # ── протокол доверия ────────────────────────────────────────────────
    async def cb_trust(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        p = await trust.profile(pool, cid, _int(request.match_info.get("tg"), 0) or 0, viewer="owner")
        if not p:
            return _err("Участник не найден", 404)
        return _json_resp({"profile": p, "fields": trust.FIELDS, "methods": trust.METHODS})

    async def cb_trust_verify(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        try:
            v = await trust.verify(pool, cid, _int(request.match_info.get("tg"), 0) or 0,
                                   field=str(data.get("field") or ""), value=str(data.get("value") or ""),
                                   method=str(data.get("method") or ""), note=str(data.get("note") or ""),
                                   by=f"владелец {uid}")
        except ValueError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True, "verification": v})

    async def cb_verification_revoke(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        r = await trust.revoke(pool, cid, _int(request.match_info.get("vid"), 0) or 0,
                               reason=str(data.get("reason") or ""), by=f"владелец {uid}")
        return _json_resp({"ok": True}) if r else _err("Подтверждение не найдено или уже отозвано", 404)

    async def cb_verifications(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        res = await trust.list_verifications(pool, cid, limit=100)
        return _json_resp({"items": res["items"], "total": res["total"], "fields": trust.FIELDS,
                           "methods": trust.METHODS})

    # ── база знаний ─────────────────────────────────────────────────────
    async def cb_kb(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        limit, offset = _list_limit(request, 50, 200), _list_offset(request)
        data = await soc.kb_list(pool, cid, q=request.query.get("q", ""),
                                 status=request.query.get("status", ""),
                                 limit=limit, offset=offset)
        return _json_resp({**data, **_page_meta(offset, limit,
                                                len(data["items"]), data["total"])})

    async def cb_kb_save(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        try:
            return _json_resp({"ok": True, "article": await soc.kb_save(pool, cid, await _body(request))})
        except ValueError as e:
            return _err(str(e), 400)

    async def cb_kb_delete(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        return _json_resp({"ok": await soc.kb_delete(pool, cid, _int(request.match_info.get("aid"), 0) or 0)})

    async def cb_kb_publish(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        aid = _int(request.match_info.get("aid"), 0) or 0
        if not await pool.fetchval("SELECT 1 FROM cb_kb_articles WHERE id=$1 AND community_id=$2", aid, cid):
            return _err("Материал не найден", 404)
        try:
            op_id = await _submit(uid, "community_publish", {"community_id": cid, "target": "kb", "id": aid}, total=1)
        except PermissionError as exc:
            return _err(str(exc), 403)
        return _json_resp({"ok": True, "op_id": op_id})

    # ── граф сообщества ─────────────────────────────────────────────────
    def _kinds(q: Any) -> list[str]:
        return [k for k in str(q.get("kinds") or "").split(",") if k in cg.KINDS]

    async def cb_graph(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        q = request.rel_url.query
        res = await cg.search(pool, cid, q=q.get("q", ""), kinds=_kinds(q), viewer="owner",
                              provenance=q.get("provenance", ""), stale_only=q.get("stale") == "1",
                              limit=_int(q.get("limit"), 60) or 60, offset=_int(q.get("offset"), 0) or 0)
        return _json_resp({"items": res["items"], "total": res["total"],
                           "stats": await cg.stats(pool, cid),
                           "provenance": cg.PROVENANCE, "visibility": cg.VISIBILITY})

    async def cb_graph_view(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        q = request.rel_url.query
        center = _int(q.get("center"))
        if center and not await pool.fetchval("SELECT 1 FROM cb_entities WHERE id=$1 AND community_id=$2",
                                              center, cid):
            return _err("Узел не найден", 404)
        return _json_resp(await cg.subgraph(pool, cid, center_id=center, kinds=_kinds(q), viewer="owner",
                                            limit=_int(q.get("limit"), 120) or 120))

    async def cb_graph_entity(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        e = await cg.get_entity(pool, cid, _int(request.match_info.get("eid"), 0) or 0, viewer="owner")
        return _json_resp({"entity": e}) if e else _err("Узел не найден", 404)

    async def cb_graph_entity_add(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        roles = [str(x).strip()[:80] for x in (data.get("roles") or []) if str(x).strip()][:12]
        owner_tg = _int(data.get("owner_tg_user_id"))
        if owner_tg and not await pool.fetchval(
                "SELECT 1 FROM cb_members WHERE community_id=$1 AND tg_user_id=$2", cid, owner_tg):
            return _err("Участник не найден в сообществе", 400)
        try:
            e = await cg.add_entity(pool, cid, kind=str(data.get("kind") or ""), title=str(data.get("title") or ""),
                                    owner_tg_user_id=owner_tg, description=str(data.get("description") or ""),
                                    attrs={"roles": roles} if roles else None,
                                    visibility=str(data.get("visibility") or "members"))
        except ValueError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True, "entity": e})

    async def cb_graph_entity_verify(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        ok = await cg.verify_entity(pool, cid, _int(request.match_info.get("eid"), 0) or 0,
                                    verified=bool(data.get("verified", True)), note=str(data.get("note") or ""))
        return _json_resp({"ok": True}) if ok else _err("Узел не найден", 404)

    async def cb_graph_entity_confirm(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        ok = await cg.confirm_entity(pool, cid, _int(request.match_info.get("eid"), 0) or 0)
        return _json_resp({"ok": True}) if ok else _err("Узел не найден", 404)

    async def cb_graph_entity_archive(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        ok = await cg.archive_entity(pool, cid, _int(request.match_info.get("eid"), 0) or 0)
        return _json_resp({"ok": True}) if ok else _err("Узел не найден или это участник", 404)

    async def cb_graph_rebuild(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        try:
            n = await cg.sync_community(pool, cid)
        except Exception as exc:
            log.exception("cb_graph_rebuild uid=%s cid=%s", uid, cid)
            return _owner_reason.response(
                exc, fallback="Не удалось пересобрать карту связей.")
        return _json_resp({"ok": True, **n})

    async def cb_graph_team(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        try:
            res = await opp.assemble_team(pool, cid, _int(request.match_info.get("eid"), 0) or 0)
        except ValueError as e:
            return _err(str(e), 404)
        return _json_resp(res)

    # ── возможности и знакомства ────────────────────────────────────────
    async def cb_opportunities(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        q = request.rel_url.query
        return _json_resp({
            "matches": await opp.match_needs(pool, cid, viewer="owner", limit=80),
            "mutual": await opp.mutual_pairs(pool, cid, limit=40),
            "intros": await opp.list_intros(pool, cid, status=q.get("status", ""), limit=100),
            "intro_stats": await opp.outcome_stats(pool, cid),
            "statuses": opp.INTRO_STATUSES, "outcomes": opp.OUTCOMES,
        })

    async def cb_intro_create(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        frm, to = _int(data.get("from_tg")), _int(data.get("to_tg"))
        if not frm or not to:
            return _err("Укажите обоих участников", 400)
        if not await pool.fetchval("SELECT 1 FROM cb_members WHERE community_id=$1 AND tg_user_id=$2", cid, frm):
            return _err("Участник не найден в сообществе", 400)
        ent = _int(data.get("entity_id"))
        if ent and not await pool.fetchval("SELECT 1 FROM cb_entities WHERE id=$1 AND community_id=$2", ent, cid):
            ent = None
        try:
            intro = await opp.create_intro(pool, cid, from_tg=frm, to_tg=to, reason=str(data.get("reason") or ""),
                                           origin="owner", entity_id=ent)
        except ValueError as e:
            return _err(str(e), 400)
        try:
            op_id = await _submit(uid, "community_publish", {"community_id": cid, "target": "intro",
                                                             "id": intro["id"]}, total=1)
        except PermissionError as exc:
            # Запрос не уйдёт — снимаем его, иначе пара заперта «ждёт ответа» на две недели.
            await pool.execute("UPDATE cb_intros SET status='undeliverable', decided_at=now() WHERE id=$1", intro["id"])
            return _err(str(exc), 403)
        return _json_resp({"ok": True, "intro": intro, "op_id": op_id})

    async def cb_intro_outcome(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        try:
            r = await opp.record_outcome(pool, cid, _int(request.match_info.get("iid"), 0) or 0,
                                         outcome=str(data.get("outcome") or ""), note=str(data.get("note") or ""))
        except ValueError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True, "intro": r}) if r else _err("Итог ставится только принятому знакомству", 409)

    # ── коллективный разум ──────────────────────────────────────────────
    async def cb_brain(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com = await cb.get_community(pool, uid, cid)
        s = cai.merge_settings(com.get("ai_settings"))
        # Три независимые выборки — одним кругом (база в другом регионе).
        b_stats, b_experts, b_imports = await asyncio.gather(
            brain.stats(pool, com), brain.experts(pool, cid, limit=20),
            brain_import.list_sources(pool, cid))
        return _json_resp({"stats": b_stats, "brain_sections": s.get("brain_sections") or [],
                           "experts": b_experts,
                           "imports": b_imports,
                           "import_max_bytes": brain_import.MAX_UPLOAD_BYTES,
                           "import_enabled": os.getenv("CB_ARCHIVE_UPLOAD_ENABLED", "0") == "1"})

    async def cb_brain_upload(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        # Enable only after all pre-import-consent workers have stopped.
        if os.getenv("CB_ARCHIVE_UPLOAD_ENABLED", "0") != "1":
            return _err("Импорт временно недоступен: обновление обработчиков ещё не завершено.", 503)
        if request.content_type != "multipart/form-data":
            return _err("Выберите JSON-файл экспорта Telegram Desktop.", 415)
        lock_key = f"cb-brain-import:{uid}"
        try:
            async with pool.acquire(timeout=5) as conn:
                locked = await conn.fetchval("SELECT pg_try_advisory_lock(hashtextextended($1::text,0))", lock_key)
                if not locked:
                    return _err("Загрузка архива уже идёт. Дождитесь её завершения.", 409)
                try:
                    async with asyncio.timeout(120):
                        reader = await request.multipart()
                        consent, payload, found, fields = False, bytearray(), False, set()
                        while (part := await reader.next()) is not None:
                            if part.name not in {"file", "consent"} or part.name in fields:
                                return _err("Нужен один файл архива и подтверждение разрешения.", 400)
                            fields.add(part.name)
                            if part.name == "consent":
                                value = await part.read_chunk(8192)
                                if not part.at_eof():
                                    return _err("Неверное подтверждение разрешения.", 400)
                                consent = value == b"true"
                            else:
                                found = True
                                while chunk := await part.read_chunk(65536):
                                    if len(payload) + len(chunk) > brain_import.MAX_UPLOAD_BYTES:
                                        return _err("Архив больше 25 МБ. Экспортируйте историю частями по датам.", 413)
                                    payload.extend(chunk)
                        if not consent:
                            return _err("Подтвердите разрешение владельца на использование архива.", 400)
                        if not found or not payload:
                            return _err("Выберите непустой JSON-файл архива.", 400)
                        try:
                            async with conn.transaction():
                                owned = await conn.fetchval(
                                    "SELECT id FROM cb_communities WHERE id=$1 AND owner_id=$2 FOR SHARE", cid, uid)
                                if not owned:
                                    return _err("Сообщество не найдено.", 404)
                                result = await brain_import.import_export(pool, cid, bytes(payload), connection=conn, hold=True)
                        except ValueError as exc:
                            return _err(str(exc), 400)
                        finally:
                            payload.clear()
                    return _json_resp({"ok": True, "import": result})
                finally:
                    await conn.execute("SELECT pg_advisory_unlock(hashtextextended($1::text,0))", lock_key)
        except (ValueError, AssertionError, UnicodeError):
            return _err("Не удалось прочитать форму загрузки. Выберите JSON-файл заново.", 400)
        except web.HTTPRequestEntityTooLarge:
            return _err("Архив больше 25 МБ. Экспортируйте историю частями по датам.", 413)
        except TimeoutError:
            return _err("Загрузка заняла слишком много времени. Проверьте список архивов и повторите.", 408)
        except Exception as exc:
            log.warning("cb_brain_upload: сохранить архив не удалось")
            return _owner_reason.response(
                exc, fallback="Архив не сохранён.")

    async def cb_brain_import_schedule(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        if data.get("pause") is True:
            async with pool.acquire() as conn, conn.transaction():
                if not await conn.fetchval("SELECT id FROM cb_communities WHERE id=$1 AND owner_id=$2 FOR SHARE", cid, uid):
                    return _err("Сообщество не найдено.", 404)
                sources = await conn.fetch("SELECT id FROM cb_brain_sources WHERE community_id=$1 FOR UPDATE", cid)
                for source in sources:
                    sid = source["id"]
                    await conn.execute(
                        """INSERT INTO cb_agent_actions(community_id,agent_key,kind,title,payload,dedup_key)
                           VALUES($1,'_brain_import_progress','note','Архив приостановлен',$2::jsonb,$3)
                           ON CONFLICT (community_id,agent_key,dedup_key) WHERE dedup_key IS NOT NULL
                           DO UPDATE SET status='proposed'""", cid, json.dumps({"source_id": sid}), f"import-hold:{sid}")
                    await conn.execute("UPDATE cb_brain_imported SET processed_at='infinity' WHERE source_id=$1 AND processed_at IS NULL", sid)
            return _json_resp({"ok": True, "paused": True})
        if data.get("consent") is not True:
            return _err("Подтвердите передачу текста выбранной ИИ-модели для разбора.", 400)
        if not await pool.fetchval(
                """SELECT 1 FROM cb_brain_imported i JOIN cb_brain_sources s ON s.id=i.source_id
                   WHERE s.community_id=$1 AND (i.processed_at IS NULL OR i.processed_at=\'infinity\') LIMIT 1""", cid):
            return _err("Нет необработанных сообщений. Сначала загрузите архив.", 409)
        async with pool.acquire() as conn, conn.transaction():
            if not await conn.fetchval("SELECT id FROM cb_communities WHERE id=$1 AND owner_id=$2 FOR SHARE", cid, uid):
                return _err("Сообщество не найдено.", 404)
            await conn.fetch("SELECT id FROM cb_brain_sources WHERE community_id=$1 FOR UPDATE", cid)
            await conn.execute(
                """UPDATE cb_agent_actions SET status='applied' WHERE community_id=$1
                   AND agent_key='_brain_import_progress' AND dedup_key LIKE 'import-hold:%'""", cid)
            await conn.execute(
                """UPDATE cb_brain_imported SET processed_at=NULL WHERE processed_at='infinity'
                   AND source_id IN (SELECT id FROM cb_brain_sources WHERE community_id=$1)""", cid)
            await cag.configure(conn, cid, "knowledge_curator",
                                {"enabled": True, "autonomy": "auto", "every_hours": 1})
            await conn.execute(
                "UPDATE cb_agents SET last_run_at=NULL WHERE community_id=$1 AND agent_key='knowledge_curator'", cid)
        return _json_resp({"ok": True, "scheduled": True, "every_hours": 1, "max_threads": 30})

    async def cb_brain_import_delete(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        sid = _int(request.match_info.get("sid"), 0) or 0
        if sid <= 0 or sid >= 2**63:
            return _err("Неверный идентификатор архива.", 400)
        async with pool.acquire() as conn, conn.transaction():
            if not await conn.fetchval("SELECT id FROM cb_communities WHERE id=$1 AND owner_id=$2 FOR SHARE", cid, uid):
                return _err("Сообщество не найдено.", 404)
            owned = await conn.fetchval(
                "SELECT id FROM cb_brain_sources WHERE id=$1 AND community_id=$2 FOR UPDATE", sid, cid)
            if not owned:
                return _err("Архив не найден.", 404)
            await conn.execute(
                """DELETE FROM cb_agent_actions WHERE community_id=$1 AND payload->>'source_id'=$2
                   AND (status='proposed' OR agent_key='_brain_import_progress')""", cid, str(sid))
            await conn.execute("DELETE FROM cb_brain_sources WHERE id=$1 AND community_id=$2", sid, cid)
        return _json_resp({"ok": True})

    async def cb_brain_ask(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com = await cb.get_community(pool, uid, cid)
        q = str((await _body(request)).get("q") or "").strip()
        if len(q) < 5:
            return _err("Напишите вопрос подробнее", 400)
        try:
            return _json_resp(await brain.answer(pool, com, q[:500]))
        except Exception as exc:
            log.exception("cb_brain_ask uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось получить ответ по базе знаний.")

    async def cb_questions(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com = await cb.get_community(pool, uid, cid)
        return _json_resp(await relay.list_open(pool, cid, int(com["tg_chat_id"] or 0), limit=30))

    async def cb_question_resolve(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        b = await _body(request)
        try:
            return _json_resp(await relay.resolve_by_owner(
                pool, cid, _int(request.match_info["qid"], 0), text=str(b.get("text") or "")[:4000],
                answer_id=_int(b.get("answer_id"), 0) or None))
        except ValueError as e:
            return _err(str(e), 409)
        except Exception as exc:
            log.exception("cb_question_resolve uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Вопрос не закрыт.")

    async def cb_brain_sections(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com = await cb.get_community(pool, uid, cid)
        keys = {x["key"] for x in (com["config"].get("sections") or [])}
        want = [k for k in ((await _body(request)).get("brain_sections") or []) if k in keys]
        s = cai.clean_settings({"brain_sections": want}, com.get("ai_settings"))
        await cai.save_settings(pool, cid, s)
        return _json_resp({"ok": True, "brain_sections": s["brain_sections"]})

    # ── администрация: агенты ───────────────────────────────────────────
    async def cb_agents(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        q = request.rel_url.query
        # Список действий и состояние агентов независимы — одним кругом.
        acts, agents = await asyncio.gather(
            cag.list_actions(pool, cid, status=q.get("status", ""), agent=q.get("agent", ""), limit=100),
            cag.agents_state(pool, cid))
        return _json_resp({"agents": agents, "actions": acts["items"],
                           "actions_total": acts["total"], "autonomy": cag.AUTONOMY,
                           "statuses": cag.STATUSES, "kinds": cag.KIND_LABELS})

    async def cb_agent_config(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        try:
            await cag.configure(pool, cid, request.match_info.get("key", ""), await _body(request))
        except ValueError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True})

    async def cb_agent_run(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        key = request.match_info.get("key", "")
        if key not in cag.AGENTS:
            return _err("Неизвестный агент", 404)
        com = await cb.get_community(pool, uid, cid)
        return _json_resp({"ok": True, **await cag.run_agent(pool, com, key)})

    async def cb_agent_action(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        aid = _int(request.match_info.get("aid"), 0) or 0
        decision = str((await _body(request)).get("decision") or "")
        if decision == "reject":
            ok = await cag.reject_action(pool, cid, aid)
            return _json_resp({"ok": True}) if ok else _err("Предложение уже обработано", 409)
        if decision not in {"apply", "apply_knowledge"}:
            return _err("Неизвестное решение", 400)
        com = await cb.get_community(pool, uid, cid)
        if not com:
            return _err("Сообщество недоступно", 404)
        res = await cag.apply_action(pool, com, aid, knowledge_only=decision == "apply_knowledge")
        if not res:
            return _err("Предложение уже обработано", 409)
        return _json_resp({"ok": res["status"] == "applied", "action": res})

    # ── опросы и мероприятия ────────────────────────────────────────────
    async def cb_events(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        limit, offset = _list_limit(request, 50, 200), _list_offset(request)
        data = await soc.event_list(pool, cid, limit=limit, offset=offset)
        return _json_resp({**data, **_page_meta(offset, limit,
                                                len(data["items"]), data["total"])})

    async def cb_event_save(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        try:
            return _json_resp({"ok": True, "event": await soc.event_save(pool, cid, await _body(request))})
        except ValueError as e:
            return _err(str(e), 400)

    async def cb_event_publish(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        eid = _int(request.match_info.get("eid"), 0) or 0
        try:
            when = _dt((await _body(request)).get("scheduled_for"))
        except ValueError as e:
            return _err(str(e), 400)
        res = await pool.execute(
            "UPDATE cb_events SET status=$3 WHERE id=$1 AND community_id=$2 AND status IN ('draft','failed')",
            eid, cid, "scheduled" if when else "draft")
        if res != "UPDATE 1":
            return _err("Событие не найдено или уже опубликовано", 404)
        try:
            op_id = await _submit(uid, "community_publish", {"community_id": cid, "target": "event", "id": eid},
                                  total=1, scheduled_for=when)
        except PermissionError as exc:
            # Отметка «к публикации» уже стоит — возвращаем событие в черновик.
            await pool.execute("UPDATE cb_events SET status='draft' WHERE id=$1 AND community_id=$2", eid, cid)
            return _err(str(exc), 403)
        await pool.execute("UPDATE cb_events SET op_id=$2 WHERE id=$1", eid, op_id)
        return _json_resp({"ok": True, "op_id": op_id})

    # ── закрытые клубы ──────────────────────────────────────────────────
    async def cb_clubs(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        return _json_resp({"items": await soc.club_list(pool, cid), "roles": soc.ROLES})

    async def cb_club_save(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        ref = _chat_ref(data.get("chat"))
        if not ref:
            return _err("Укажите приватную группу клуба", 400)
        try:
            info = await _inspect_for(uid, ref)
        except Exception:
            log.exception("cb_club inspect uid=%s", uid)
            return _err("Не удалось проверить группу — повторите через минуту", 409)
        if not info.get("chat_id") or not info.get("owner_is_admin"):
            return _err("; ".join(info.get("problems") or ["Группа недоступна"]), 400)
        if "Пригласительные ссылки" in (info.get("missing_rights") or []):
            return _err("Дайте боту в группе клуба право «Пригласительные ссылки»", 400)
        row = await soc.club_save(pool, cid, int(info["chat_id"]),
                                  str(data.get("title") or info.get("title") or "Клуб"), data.get("rule") or {})
        return _json_resp({"ok": True, "club": row})

    async def cb_club_members(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        return _json_resp({"items": await soc.club_eligible_members(
            pool, cid, _int(request.match_info.get("club"), 0) or 0)})

    async def cb_club_invite(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        club = _int(request.match_info.get("club"), 0) or 0
        if not await pool.fetchval("SELECT 1 FROM cb_clubs WHERE id=$1 AND community_id=$2", club, cid):
            return _err("Клуб не найден", 404)
        try:
            op_id = await _submit(uid, "community_club_invites", {"community_id": cid, "club_id": club})
        except PermissionError as exc:
            return _err(str(exc), 403)
        return _json_resp({"ok": True, "op_id": op_id})

    # ── аналитика, модерация ────────────────────────────────────────────
    async def cb_analytics(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com, threads = await asyncio.gather(
            cb.get_community(pool, uid, cid), cb.section_threads(pool, cid))
        stats, interests = await asyncio.gather(
            soc.analytics(pool, cid, com["config"], threads,
                          days=_int(request.query.get("days"), 30) or 30),
            cai.top_interests(pool, cid, limit=15))
        stats["interests"] = interests
        stats["structure_tips"] = cai.structure_suggestions(stats, com["config"])
        return _json_resp(stats)

    async def cb_modlog(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        from services import chat_guard
        async with pool.acquire() as conn:
            async with conn.transaction(isolation="repeatable_read", readonly=True):
                com = await cb.get_community(conn, uid, cid)
                if not com or com["status"] == "archived":
                    return _err("Настройки охраны недоступны для этого сообщества", 403)
                chat_id = com["tg_chat_id"]
                if await conn.fetchval("SELECT 1 FROM guard_chats WHERE chat_id=$1 AND owner_id<>$2", chat_id, uid):
                    return _err("Настройки охраны недоступны для этого сообщества", 403)
                guard = await chat_guard.get_chat(conn, chat_id)
                warns = await chat_guard.list_warnings(conn, chat_id, limit=50) if guard else []
                return _json_resp({"mod_log": await soc.mod_log_list(conn, cid, limit=100),
                                   "guard": guard, "warnings": warns,
                                   "pending_listings": len(await soc.list_listings(conn, cid, status="pending", limit=100))})

    async def cb_moderation_save(request: web.Request) -> web.Response:
        """Приветствие и модерация: правка в конфигурации + сразу в «Охрану чатов»."""
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com = await cb.get_community(pool, uid, cid)
        data = await _body(request)
        cfg = dict(com["config"])
        if isinstance(data.get("welcome"), dict):
            cfg["welcome"] = data["welcome"]
        if isinstance(data.get("moderation"), dict):
            cfg["moderation"] = {**(cfg.get("moderation") or {}), **data["moderation"]}
        try:
            settings = await cb.save_and_apply_moderation(pool, uid, cid, com["tg_chat_id"], cfg, title=com["title"])
        except cb.ModerationScopeDenied:
            return _err("Настройки охраны недоступны для этого сообщества", 403)
        except ct.ConfigError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True, "guard": settings})

    # ── ИИ-менеджер ─────────────────────────────────────────────────────
    async def cb_ai(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com = await cb.get_community(pool, uid, cid)
        return _json_resp({"settings": cai.merge_settings(com.get("ai_settings")),
                           "autonomy": cai.AUTONOMY, "kinds": cai.DRAFT_KINDS,
                           "post_styles": cai.POST_STYLES,
                           "statuses": cai.DRAFT_STATUSES,
                           "drafts": await cai.list_drafts(pool, cid, request.query.get("status", "")),
                           "sources": await cai.list_sources(pool, cid)})

    async def cb_ai_settings(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com = await cb.get_community(pool, uid, cid)
        s = cai.clean_settings(await _body(request), com.get("ai_settings"))
        await cai.save_settings(pool, cid, s)
        return _json_resp({"ok": True, "settings": s})

    async def cb_ai_generate(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com = await cb.get_community(pool, uid, cid)
        data = await _body(request)
        try:
            d = await cai.generate_draft(pool, com, str(data.get("kind") or "post"),
                                         section_key=str(data.get("section_key") or ""),
                                         topic=str(data.get("topic") or ""),
                                         kb_article_id=_int(data.get("kb_article_id")))
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("cb_ai_generate uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось сгенерировать текст.")
        if d.get("error"):
            return _err(d.get("error") or "Черновик не создан", 400)
        return _json_resp({"ok": True, "draft": d})

    async def cb_ai_digest(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com = await cb.get_community(pool, uid, cid)
        period = "daily" if (await _body(request)).get("period") == "daily" else "weekly"
        d = await cai.build_digest(pool, com, period, manual=True)
        if not d:
            return _err("За этот период в сообществе не было событий — дайджест был бы пустым", 404)
        return _json_resp({"ok": True, "draft": d})

    async def cb_ai_draft_create(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        try:
            d = await cai.create_manual_draft(pool, cid, kind=str(data.get("kind") or "post"),
                                              section_key=str(data.get("section_key") or ""),
                                              title=str(data.get("title") or ""), body=str(data.get("body") or ""))
        except ValueError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True, "draft": d})

    async def cb_ai_draft_edit(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        d = await cai.edit_draft(pool, cid, _int(request.match_info.get("did"), 0) or 0,
                                 title=str(data.get("title") or ""), body=str(data.get("body") or ""),
                                 section_key=str(data.get("section_key") or ""))
        return _json_resp({"ok": True, "draft": d}) if d else _err("Черновик не найден или уже опубликован", 404)

    async def cb_ai_draft_cover(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com = await cb.get_community(pool, uid, cid)
        try:
            d = await cai.redraw_cover(pool, com, _int(request.match_info.get("did"), 0) or 0)
        except Exception as exc:
            log.exception("cb_ai_draft_cover uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Обложка не сгенерирована.")
        if d is None:
            return _err("Черновик не найден или уже опубликован", 404)
        if d.get("error"):
            # У рисовальщика одна причина отказа, и она объявлена именем:
            # владельцу уходит ровно она, а не вычисленная строка. Текст тот
            # же, что пришёл канонной веткой; имя нужно потому, что храповик
            # русских отказов 5xx вычисленную строку не пропускает
            # (test_server_errors_are_russian).
            log.info("cb_ai_draft_cover uid=%s: %s", uid, d["error"])
            return _err(cai.COVER_FAILED_MESSAGE, 503)
        return _json_resp({"ok": True, "draft": d})

    async def cb_ai_draft_publish(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com = await cb.get_community(pool, uid, cid)
        try:
            when = _dt((await _body(request)).get("scheduled_for"))
            op_id = await cai.approve_and_publish(pool, com, _int(request.match_info.get("did"), 0) or 0,
                                                  scheduled_for=when, actor=f"владелец {uid}")
        except ValueError as e:
            return _err(str(e), 400)
        return _json_resp({"ok": True, "op_id": op_id})

    async def cb_ai_draft_reject(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        did = _int(request.match_info.get("did"), 0) or 0
        res = await pool.execute("UPDATE cb_ai_drafts SET status='rejected' WHERE id=$1 AND community_id=$2 "
                                 "AND status IN ('draft','approved','failed')", did, cid)
        if res != "UPDATE 1":
            return _err("Черновик не найден или уже опубликован", 404)
        await soc.mod_log(pool, cid, f"владелец {uid}", "draft_reject", None, f"черновик №{did}")
        return _json_resp({"ok": True})

    async def cb_ai_source_add(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        data = await _body(request)
        try:
            return _json_resp({"ok": True, "source": await cai.add_source(
                pool, cid, str(data.get("url") or ""), str(data.get("title") or ""))})
        except ValueError as e:
            return _err(str(e), 400)

    async def cb_ai_source_delete(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        return _json_resp({"ok": await cai.delete_source(pool, cid, _int(request.match_info.get("sid"), 0) or 0)})

    async def cb_ai_insights(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com = await cb.get_community(pool, uid, cid)
        stats = await soc.analytics(pool, cid, com["config"], await cb.section_threads(pool, cid), days=14)
        return _json_resp({
            "interests": await cai.top_interests(pool, cid, limit=15),
            "inactive_sections": stats["inactive_sections"],
            "structure_tips": cai.structure_suggestions(stats, com["config"]),
            "opportunities": await cai.match_opportunities(pool, cid, limit=30),
            "partners": await cai.match_partners(pool, cid, limit=30),
            "stale_kb": await cai.stale_kb(pool, cid),
            "performance": await cai.draft_performance(pool, cid),
            "content_plan": cai.merge_settings(com.get("ai_settings")).get("content_plan") or [],
        })

    async def cb_ai_plan(request: web.Request) -> web.Response:
        uid, cid, bad = await _own_cb_community(request)
        if bad:
            return bad
        com = await cb.get_community(pool, uid, cid)
        stats = await soc.analytics(pool, cid, com["config"], await cb.section_threads(pool, cid), days=14)
        days = max(3, min(_int((await _body(request)).get("days"), 7) or 7, 30))
        return _json_resp({"ok": True, "plan": await cai.content_plan(pool, com, stats, days)})

    app.router.add_get("/api/miniapp/cb/overview", cb_overview)
    app.router.add_get("/api/miniapp/cb/template/{key}", cb_template_get)
    app.router.add_post("/api/miniapp/cb/template", cb_template_save)
    app.router.add_delete("/api/miniapp/cb/template/{key}", cb_template_delete)
    app.router.add_get("/api/miniapp/cb/template/{key}/export", cb_template_export)
    app.router.add_post("/api/miniapp/cb/design", cb_design)
    app.router.add_post("/api/miniapp/cb/from_link", cb_from_link)
    app.router.add_post("/api/miniapp/cb/inspect", cb_inspect)
    app.router.add_post("/api/miniapp/cb/community", cb_create)
    app.router.add_post("/api/miniapp/cb/create_group", cb_create_group)
    app.router.add_get("/api/miniapp/cb/community/{cid}", cb_get)
    app.router.add_put("/api/miniapp/cb/community/{cid}/config", cb_config_put)
    app.router.add_post("/api/miniapp/cb/community/{cid}/apply_template", cb_apply_template)
    app.router.add_post("/api/miniapp/cb/community/{cid}/translate", cb_translate)
    app.router.add_post("/api/miniapp/cb/community/{cid}/save_as_template", cb_save_as_template)
    app.router.add_post("/api/miniapp/cb/community/{cid}/preview", cb_preview)
    app.router.add_post("/api/miniapp/cb/community/{cid}/deploy", cb_deploy)
    app.router.add_post("/api/miniapp/cb/community/{cid}/recheck", cb_recheck)
    app.router.add_delete("/api/miniapp/cb/community/{cid}", cb_archive)
    app.router.add_get("/api/miniapp/cb/community/{cid}/ops", cb_ops)
    app.router.add_get("/api/miniapp/cb/community/{cid}/members", cb_members)
    app.router.add_post("/api/miniapp/cb/community/{cid}/member/{mid}", cb_member_set)
    app.router.add_get("/api/miniapp/cb/community/{cid}/companies", cb_companies)
    app.router.add_post("/api/miniapp/cb/community/{cid}/company", cb_company_save)
    app.router.add_delete("/api/miniapp/cb/community/{cid}/company/{oid}", cb_company_delete)
    app.router.add_get("/api/miniapp/cb/community/{cid}/listings", cb_listings)
    app.router.add_post("/api/miniapp/cb/community/{cid}/listing", cb_listing_create)
    app.router.add_post("/api/miniapp/cb/community/{cid}/listing/{lid}/decision", cb_listing_decision)
    app.router.add_get("/api/miniapp/cb/community/{cid}/exchange", cb_exchange)
    app.router.add_get("/api/miniapp/cb/community/{cid}/order/{oid}", cb_order_get)
    app.router.add_post("/api/miniapp/cb/community/{cid}/order/{oid}/resolve", cb_order_resolve)
    app.router.add_post("/api/miniapp/cb/community/{cid}/order/{oid}/review", cb_order_review)
    app.router.add_post("/api/miniapp/cb/community/{cid}/review/{rid}/hide", cb_review_hide)
    app.router.add_get("/api/miniapp/cb/community/{cid}/trust/{tg}", cb_trust)
    app.router.add_post("/api/miniapp/cb/community/{cid}/trust/{tg}/verify", cb_trust_verify)
    app.router.add_get("/api/miniapp/cb/community/{cid}/verifications", cb_verifications)
    app.router.add_post("/api/miniapp/cb/community/{cid}/verification/{vid}/revoke", cb_verification_revoke)
    app.router.add_get("/api/miniapp/cb/community/{cid}/ventures", cb_ventures)
    app.router.add_get("/api/miniapp/cb/community/{cid}/venture/{vid}", cb_venture_get)
    app.router.add_post("/api/miniapp/cb/community/{cid}/venture/{vid}/stage", cb_venture_stage)
    app.router.add_post("/api/miniapp/cb/community/{cid}/venture/{vid}/role", cb_venture_role)
    app.router.add_post("/api/miniapp/cb/community/{cid}/venture/{vid}/milestone", cb_venture_milestone)
    app.router.add_post("/api/miniapp/cb/community/{cid}/milestone/{mid}/done", cb_venture_milestone_done)
    app.router.add_post("/api/miniapp/cb/community/{cid}/venture_app/{aid}", cb_venture_app_decide)
    app.router.add_get("/api/miniapp/cb/community/{cid}/kb", cb_kb)
    app.router.add_post("/api/miniapp/cb/community/{cid}/kb", cb_kb_save)
    app.router.add_delete("/api/miniapp/cb/community/{cid}/kb/{aid}", cb_kb_delete)
    app.router.add_post("/api/miniapp/cb/community/{cid}/kb/{aid}/publish", cb_kb_publish)
    app.router.add_get("/api/miniapp/cb/community/{cid}/graph", cb_graph)
    app.router.add_get("/api/miniapp/cb/community/{cid}/graph/view", cb_graph_view)
    app.router.add_get("/api/miniapp/cb/community/{cid}/graph/entity/{eid}", cb_graph_entity)
    app.router.add_post("/api/miniapp/cb/community/{cid}/graph/entity", cb_graph_entity_add)
    app.router.add_post("/api/miniapp/cb/community/{cid}/graph/entity/{eid}/verify", cb_graph_entity_verify)
    app.router.add_post("/api/miniapp/cb/community/{cid}/graph/entity/{eid}/confirm", cb_graph_entity_confirm)
    app.router.add_delete("/api/miniapp/cb/community/{cid}/graph/entity/{eid}", cb_graph_entity_archive)
    app.router.add_post("/api/miniapp/cb/community/{cid}/graph/rebuild", cb_graph_rebuild)
    app.router.add_get("/api/miniapp/cb/community/{cid}/graph/entity/{eid}/team", cb_graph_team)
    app.router.add_get("/api/miniapp/cb/community/{cid}/opportunities", cb_opportunities)
    app.router.add_post("/api/miniapp/cb/community/{cid}/intro", cb_intro_create)
    app.router.add_post("/api/miniapp/cb/community/{cid}/intro/{iid}/outcome", cb_intro_outcome)
    app.router.add_get("/api/miniapp/cb/community/{cid}/brain", cb_brain)
    app.router.add_post("/api/miniapp/cb/community/{cid}/brain/import", cb_brain_upload)
    app.router.add_post("/api/miniapp/cb/community/{cid}/brain/import/schedule", cb_brain_import_schedule)
    app.router.add_delete("/api/miniapp/cb/community/{cid}/brain/import/{sid}", cb_brain_import_delete)
    app.router.add_post("/api/miniapp/cb/community/{cid}/brain/ask", cb_brain_ask)
    app.router.add_get("/api/miniapp/cb/community/{cid}/questions", cb_questions)
    app.router.add_post("/api/miniapp/cb/community/{cid}/questions/{qid}/resolve", cb_question_resolve)
    app.router.add_post("/api/miniapp/cb/community/{cid}/brain/sections", cb_brain_sections)
    app.router.add_get("/api/miniapp/cb/community/{cid}/agents", cb_agents)
    app.router.add_post("/api/miniapp/cb/community/{cid}/agent/{key}/config", cb_agent_config)
    app.router.add_post("/api/miniapp/cb/community/{cid}/agent/{key}/run", cb_agent_run)
    app.router.add_post("/api/miniapp/cb/community/{cid}/agent_action/{aid}", cb_agent_action)
    app.router.add_get("/api/miniapp/cb/community/{cid}/events", cb_events)
    app.router.add_post("/api/miniapp/cb/community/{cid}/event", cb_event_save)
    app.router.add_post("/api/miniapp/cb/community/{cid}/event/{eid}/publish", cb_event_publish)
    app.router.add_get("/api/miniapp/cb/community/{cid}/clubs", cb_clubs)
    app.router.add_post("/api/miniapp/cb/community/{cid}/club", cb_club_save)
    app.router.add_get("/api/miniapp/cb/community/{cid}/club/{club}/members", cb_club_members)
    app.router.add_post("/api/miniapp/cb/community/{cid}/club/{club}/invite", cb_club_invite)
    app.router.add_get("/api/miniapp/cb/community/{cid}/analytics", cb_analytics)
    app.router.add_get("/api/miniapp/cb/community/{cid}/moderation", cb_modlog)
    app.router.add_post("/api/miniapp/cb/community/{cid}/moderation", cb_moderation_save)
    app.router.add_get("/api/miniapp/cb/community/{cid}/ai", cb_ai)
    app.router.add_put("/api/miniapp/cb/community/{cid}/ai/settings", cb_ai_settings)
    app.router.add_post("/api/miniapp/cb/community/{cid}/ai/generate", cb_ai_generate)
    app.router.add_post("/api/miniapp/cb/community/{cid}/ai/digest", cb_ai_digest)
    app.router.add_post("/api/miniapp/cb/community/{cid}/ai/draft", cb_ai_draft_create)
    app.router.add_put("/api/miniapp/cb/community/{cid}/ai/draft/{did}", cb_ai_draft_edit)
    app.router.add_post("/api/miniapp/cb/community/{cid}/ai/draft/{did}/publish", cb_ai_draft_publish)
    app.router.add_post("/api/miniapp/cb/community/{cid}/ai/draft/{did}/cover", cb_ai_draft_cover)
    app.router.add_post("/api/miniapp/cb/community/{cid}/ai/draft/{did}/reject", cb_ai_draft_reject)
    app.router.add_post("/api/miniapp/cb/community/{cid}/ai/source", cb_ai_source_add)
    app.router.add_delete("/api/miniapp/cb/community/{cid}/ai/source/{sid}", cb_ai_source_delete)
    app.router.add_get("/api/miniapp/cb/community/{cid}/ai/insights", cb_ai_insights)
    app.router.add_post("/api/miniapp/cb/community/{cid}/ai/plan", cb_ai_plan)
