"""Шаблоны Instagram и отчёты рассылок; доступ только из сессии владельца."""
from __future__ import annotations

import io
import logging
from functools import wraps

from aiohttp import web

from services import instagram_templates
from services.instagram import InstagramError
from services.instagram_campaign import _outcome, campaign_actions, control_campaign
from services.mini_app_instagram import _body, _positive_id
from services.op_status import label
from services.security import safe_csv_writer

log = logging.getLogger(__name__)


def _counts(rows):
    counts = {"sent": 0, "failed": 0, "skipped": 0, "uncertain": 0}
    for row in rows:
        counts[_outcome(row["status"], row["message"])] += 1
    return counts


async def campaign_report(pool, owner_id, op_id):
    row = await pool.fetchrow(
        "SELECT id,label,status,pause_requested,scheduled_for,created_at,started_at,finished_at,total_items,done_items "
        "FROM operation_queue WHERE owner_id=$1 AND id=$2 AND op_type='instagram_campaign'", owner_id, op_id)
    if not row:
        raise InstagramError("Рассылка не найдена", 404)
    rows = await pool.fetch(
        "SELECT DISTINCT ON (l.target) l.target,l.status,l.message,l.created_at "
        "FROM operation_log l JOIN operation_queue q ON q.id=l.op_id "
        "WHERE q.owner_id=$1 AND q.id=$2 AND q.op_type='instagram_campaign' "
        "AND l.target ~ '^instagram:[0-9]+$' AND l.status IN ('ok','skip','error') "
        "ORDER BY l.target,l.id DESC", owner_id, op_id)
    counts = _counts(rows)
    campaign = dict(row)
    campaign["status_label"] = label(campaign["status"])
    campaign["pause_requested"] = bool(campaign["pause_requested"])
    campaign["allowed_actions"] = campaign_actions(campaign["status"], campaign["pause_requested"])
    campaign["counts"] = counts
    campaign["remaining"] = max(0, int(campaign["total_items"] or 0) - sum(counts.values()))
    # Отчёт называл получателя ОДНИМ ВНУТРЕННИМ НОМЕРОМ («Контакт #412»), и в
    # выгрузке стоял тот же номер в колонке «Диалог». По такому отчёту нельзя
    # ответить на главный вопрос — кому ушло, а кому нет: имя и ник лежат рядом,
    # в instagram_threads, и просто не запрашивались. Берём их одним запросом по
    # списку целей (не по одной на строку) и строго со скоупом владельца.
    thread_ids = [int(row["target"].split(":", 1)[1]) for row in rows]
    names = {}
    if thread_ids:
        for row in await pool.fetch(
                "SELECT id, peer_name, peer_username FROM instagram_threads "
                "WHERE owner_id=$1 AND id = ANY($2::bigint[])", owner_id, thread_ids):
            names[int(row["id"])] = {"peer_name": row["peer_name"] or "",
                                     "peer_username": row["peer_username"] or ""}
    targets = []
    for row in rows:
        tid = int(row["target"].split(":", 1)[1])
        who = names.get(tid, {"peer_name": "", "peer_username": ""})
        targets.append({"thread_id": tid,
                        "status": _outcome(row["status"], row["message"]),
                        "message": row["message"] or "", "created_at": row["created_at"],
                        "peer_name": who["peer_name"], "peer_username": who["peer_username"],
                        "peer_label": who["peer_name"] or (("@" + who["peer_username"])
                                                           if who["peer_username"] else "")})
    return {"campaign": campaign, "counts": counts, "targets": targets}


async def list_campaigns(pool, owner_id, *, limit=20, offset=0):
    rows = await pool.fetch(
        "SELECT id,label,status,pause_requested,scheduled_for,created_at,started_at,finished_at,total_items,done_items "
        "FROM operation_queue WHERE owner_id=$1 AND op_type='instagram_campaign' "
        "ORDER BY id DESC LIMIT $2 OFFSET $3", owner_id, limit, offset)
    ids = [row["id"] for row in rows]
    logs = await pool.fetch(
        "SELECT DISTINCT ON (l.op_id,l.target) l.op_id,l.target,l.status,l.message "
        "FROM operation_log l JOIN operation_queue q ON q.id=l.op_id "
        "WHERE q.owner_id=$1 AND q.op_type='instagram_campaign' AND q.id=ANY($2::bigint[]) "
        "AND l.target ~ '^instagram:[0-9]+$' AND l.status IN ('ok','skip','error') "
        "ORDER BY l.op_id,l.target,l.id DESC", owner_id, ids)
    grouped = {op_id: [] for op_id in ids}
    for row in logs:
        grouped[row["op_id"]].append(row)
    campaigns = []
    for row in rows:
        item = dict(row)
        item["counts"] = _counts(grouped[item["id"]])
        item["remaining"] = max(0, int(item["total_items"] or 0) - sum(item["counts"].values()))
        item["status_label"] = label(item["status"])
        item["pause_requested"] = bool(item["pause_requested"])
        item["allowed_actions"] = campaign_actions(item["status"], item["pause_requested"])
        campaigns.append(item)
    total = await pool.fetchval(
        "SELECT count(*) FROM operation_queue WHERE owner_id=$1 AND op_type='instagram_campaign'", owner_id)
    return {"campaigns": campaigns, "total": total}


def report_csv(report):
    def cell(value):
        text = str(value or "")
        # Тексты ответа/ошибки могут прийти извне. Табличный редактор не
        # должен исполнять их как формулу при открытии выгрузки.
        return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text

    out = io.StringIO()
    writer = safe_csv_writer(out)
    writer.writerow(["Получатель", "Ник", "Диалог", "Результат", "Причина", "Время"])
    labels = {"sent": "Отправлено", "failed": "Ошибка", "skipped": "Пропущено",
              "uncertain": "Доставка не подтверждена"}
    for row in report["targets"]:
        writer.writerow([cell(row.get("peer_name")), cell(row.get("peer_username")), row["thread_id"],
                         labels[row["status"]], cell(row["message"]), row["created_at"]])
    return "\ufeff" + out.getvalue()


def setup_routes(app: web.Application, pool):
    from services.mini_app_api import _err, _get_uid, _json_resp, _owner_ru

    def authenticated(handler):
        @wraps(handler)
        async def wrapped(request):
            owner_id = _get_uid(request)
            if not owner_id:
                return _err("Войдите в Infragram", 401)
            try:
                result = await handler(request, owner_id)
                return result if isinstance(result, web.StreamResponse) else _json_resp(result)
            except InstagramError as exc:
                return _err(_owner_ru(exc.message), exc.status)
            except ValueError as exc:
                return _err(str(exc), 400)
            except Exception as exc:  # noqa: BLE001 — граница HTTP без тела и секретов ошибки
                log.error("Instagram campaigns %s: %s", handler.__name__, type(exc).__name__)
                return _err("Не удалось выполнить действие Instagram. Повторите позже.", 500)
        return wrapped

    @authenticated
    async def instagram_templates_list(request, owner_id):
        return {"templates": await instagram_templates.list_templates(pool, owner_id)}

    @authenticated
    async def instagram_templates_save(request, owner_id):
        data = await _body(request)
        template_id = _positive_id(data["template_id"], "Шаблон") if "template_id" in data else None
        return {"template": await instagram_templates.save_template(
            pool, owner_id, data.get("name"), data.get("text"), template_id)}

    @authenticated
    async def instagram_templates_delete(request, owner_id):
        data = await _body(request)
        await instagram_templates.delete_template(pool, owner_id, _positive_id(data.get("template_id"), "Шаблон"))
        return {"ok": True}

    @authenticated
    async def instagram_templates_preview(request, owner_id):
        data = await _body(request)
        return await instagram_templates.preview_template(
            pool, owner_id, _positive_id(data.get("template_id"), "Шаблон"),
            _positive_id(data.get("thread_id"), "Диалог"))

    @authenticated
    async def instagram_campaigns_list(request, owner_id):
        # Потолок — общей дверью _list_limit: её видит храповик честности
        # списков (tests/test_a_capped_list_says_it_is_capped.py).
        from services.mini_app_api import _list_limit, _page_meta
        limit = _list_limit(request, 20, 100)
        raw_offset = request.query.get("offset", "0")
        offset = 0 if raw_offset == "0" else _positive_id(raw_offset, "Страница")
        if offset > 10000:
            raise ValueError("Слишком большой номер страницы")
        res = await list_campaigns(pool, owner_id, limit=limit, offset=offset)
        # Конверт страницы: экран видит, что кампаний больше, чем показано.
        res["page"] = _page_meta(offset, limit, len(res["campaigns"]), res["total"])
        return res

    @authenticated
    async def instagram_campaigns_control(request, owner_id):
        data = await _body(request)
        return await control_campaign(
            pool, owner_id, _positive_id(data.get("op_id"), "Рассылка"), data.get("action"),
            data.get("expected_status"), data.get("expected_pause_requested", False))

    @authenticated
    async def instagram_campaigns_report(request, owner_id):
        return await campaign_report(pool, owner_id, _positive_id(request.query.get("op_id"), "Рассылка"))

    @authenticated
    async def instagram_campaigns_csv(request, owner_id):
        op_id = _positive_id(request.query.get("op_id"), "Рассылка")
        report = await campaign_report(pool, owner_id, op_id)
        return web.Response(text=report_csv(report), content_type="text/csv", charset="utf-8",
                            headers={"Content-Disposition": f'attachment; filename="instagram-{op_id}.csv"',
                                     "Cache-Control": "no-store"})

    app.router.add_get("/api/miniapp/instagram/templates", instagram_templates_list)
    app.router.add_post("/api/miniapp/instagram/templates", instagram_templates_save)
    app.router.add_post("/api/miniapp/instagram/templates/delete", instagram_templates_delete)
    app.router.add_post("/api/miniapp/instagram/templates/preview", instagram_templates_preview)
    app.router.add_get("/api/miniapp/instagram/campaigns", instagram_campaigns_list)
    app.router.add_post("/api/miniapp/instagram/campaigns/control", instagram_campaigns_control)
    app.router.add_get("/api/miniapp/instagram/campaigns/report", instagram_campaigns_report)
    app.router.add_get("/api/miniapp/instagram/campaigns/report.csv", instagram_campaigns_csv)
