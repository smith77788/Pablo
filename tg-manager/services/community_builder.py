"""Community Builder: сообщества, шаблоны и движок развёртывания.

ЦЕПОЧКА. Экран (screens/community_builder.js) → ручки
(services/mini_app_community_builder.py) → проверка конфигурации
(`community_templates.validate_config`) → хранилище (`cb_communities`) →
операция `community_deploy` в общей очереди (`operation_bus.submit`) →
исполнитель в op_worker → `run_deploy` здесь → Bot API от имени основного
бота Infragram → журнал `cb_deploy_items` и итог в `cb_communities.last_result`.

ПОЧЕМУ ОСНОВНОЙ БОТ. Его уже добавляют администратором в группы ради «Охраны
чатов» (services/chat_guard): он приветствует новичков, держит капчу,
антифлуд и предупреждения. Управляющий бот сообщества — тот же бот, поэтому
приветствие и модерация разворачиваются НАСТРОЙКАМИ охраны, а не второй
модерацией рядом.

ИДЕМПОТЕНТНОСТЬ. Каждый элемент инфраструктуры (раздел, первое сообщение
раздела, стартовый материал, правила, навигация, права, аватар…) имеет
устойчивый ключ и отпечаток содержимого. Журнал `cb_deploy_items` хранит, что
по ключу уже сделано в Telegram (id топика, id сообщения, отпечаток):
  • ключ есть, отпечаток тот же — элемент пропускается;
  • ключ есть, отпечаток другой — элемент ПРАВИТСЯ на месте (editForumTopic,
    editMessageText), а не создаётся второй раз;
  • ключа нет — создаётся.
Создание необратимо, поэтому ключ ЗАНИМАЕТСЯ до вызова Telegram (status
'claimed'). Строка 'claimed' без id означает, что процесс умер между вызовом
и записью: был ли создан топик — неизвестно, и повтор его НЕ создаёт
(потерянный элемент дешевле дубля). Такой элемент показывается владельцу как
«прерван» и пересоздаётся только по его явному решению (`force_keys`).
"""
from __future__ import annotations

import hashlib
import json
import logging
import random
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

import asyncpg

from services import community_i18n as ci
from services import community_templates as ct

log = logging.getLogger(__name__)

# Группы элементов для выборочного развёртывания. Подписи — для экрана.
PARTS = {
    "group": "Название, описание и аватар",
    "permissions": "Права участников",
    "topics": "Разделы-топики и их иконки",
    "content": "Описания разделов и стартовые материалы",
    "rules": "Правила сообщества",
    "navigation": "Навигация",
    "moderation": "Приветствие и модерация",
    "commands": "Команды бота в группе",
}

# Права бота, без которых развёртывание не выполнить целиком. Подписи — для
# экрана: владелец видит, какую галочку включить, а не имя поля.
REQUIRED_BOT_RIGHTS = {
    "can_change_info": "Изменение профиля группы",
    "can_pin_messages": "Закрепление сообщений",
    "can_manage_topics": "Управление темами",
    "can_delete_messages": "Удаление сообщений",
    "can_restrict_members": "Блокировка пользователей",
    "can_invite_users": "Пригласительные ссылки",
}

_PAUSE = (0.6, 1.4)          # пауза между вызовами Telegram, сек
_MAX_RETRY_AFTER = 90        # дольше этого 429 не ждём — элемент уходит в повтор


def _hash(*parts: Any) -> str:
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _jsonb(v: Any) -> Any:
    """asyncpg отдаёт jsonb строкой — разбираем на границе."""
    if isinstance(v, (dict, list)):
        return v
    if v in (None, ""):
        return {}
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return {}


def internal_chat_id(chat_id: int) -> str:
    """Id супергруппы для ссылок t.me/c/<id>/<thread>."""
    s = str(chat_id)
    return s[4:] if s.startswith("-100") else s.lstrip("-")


def topic_link(chat_id: int, thread_id: int | None, username: str = "") -> str:
    if username:
        return f"https://t.me/{username}/{thread_id}" if thread_id else f"https://t.me/{username}"
    base = f"https://t.me/c/{internal_chat_id(chat_id)}"
    return f"{base}/{thread_id}" if thread_id else f"{base}/1"


# ── Хранилище: шаблоны ───────────────────────────────────────────────────────

async def list_templates(pool: asyncpg.Pool, owner_id: int) -> list[dict[str, Any]]:
    out = []
    for t in ct.builtin_templates():
        out.append({"key": t["key"], "title": t["title"], "kind": t["kind"],
                    "kind_label": ct.TEMPLATE_KINDS.get(t["kind"], ""),
                    "description": t["description"], "builtin": True,
                    "sections": len(t["sections"]), "lang": ci.community_lang(t)})
    rows = await pool.fetch(
        "SELECT key, title, kind, description, config, updated_at FROM cb_templates "
        "WHERE owner_id=$1 ORDER BY updated_at DESC", owner_id)
    for r in rows:
        cfg = _jsonb(r["config"])
        out.append({"key": r["key"], "title": r["title"], "kind": r["kind"],
                    "kind_label": ct.TEMPLATE_KINDS.get(r["kind"], ""),
                    "description": r["description"], "builtin": False,
                    "sections": len(cfg.get("sections") or []), "lang": ci.community_lang(cfg),
                    "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None})
    return out


async def get_template(pool: asyncpg.Pool, owner_id: int, key: str) -> Optional[dict[str, Any]]:
    b = ct.builtin(key)
    if b:
        return b
    r = await pool.fetchrow(
        "SELECT key, title, kind, description, config FROM cb_templates WHERE owner_id=$1 AND key=$2",
        owner_id, key)
    if not r:
        return None
    cfg = _jsonb(r["config"])
    cfg.update({"key": r["key"], "title": r["title"], "kind": r["kind"],
                "description": r["description"], "builtin": False})
    return cfg


async def save_template(pool: asyncpg.Pool, owner_id: int, raw: Any, *,
                        key: str = "", title: str = "") -> dict[str, Any]:
    """Сохранить пользовательский шаблон (новый или поверх своего).

    Встроенный ключ перезаписать нельзя: шаблон из кода остаётся эталоном,
    правка владельца сохраняется под своим ключом."""
    cfg = ct.validate_config(raw)
    title = (title or cfg.get("title") or "Мой шаблон").strip()[:128]
    key = (key or cfg.get("key") or "").strip().lower()
    if not key or ct.builtin(key) or not ct._KEY_RE.match(key):
        base = "".join(ch for ch in title.lower() if ch.isascii() and (ch.isalnum() or ch == "_"))[:24] or "tpl"
        key = f"my_{base}_{random.randint(1000, 9999)}"
    cfg["key"], cfg["title"] = key, title
    await pool.execute(
        """INSERT INTO cb_templates(owner_id, key, title, kind, description, config)
           VALUES($1,$2,$3,$4,$5,$6::jsonb)
           ON CONFLICT (owner_id, key) DO UPDATE SET title=EXCLUDED.title,
             kind=EXCLUDED.kind, description=EXCLUDED.description,
             config=EXCLUDED.config, updated_at=now()""",
        owner_id, key, title, cfg.get("kind") or "custom",
        (cfg.get("description") or "")[:500], json.dumps(cfg, ensure_ascii=False))
    return {"key": key, "title": title}


async def delete_template(pool: asyncpg.Pool, owner_id: int, key: str) -> bool:
    res = await pool.execute("DELETE FROM cb_templates WHERE owner_id=$1 AND key=$2", owner_id, key)
    return res == "DELETE 1"


# ── Хранилище: сообщества ────────────────────────────────────────────────────

def _community_out(r: Any) -> dict[str, Any]:
    d = dict(r)
    for k in ("config", "ai_settings", "chat_info", "last_result"):
        d[k] = _jsonb(d.get(k))
    for k in ("created_at", "updated_at", "last_deploy_at"):
        if d.get(k) is not None:
            d[k] = d[k].isoformat()
    return d


async def get_community(pool: asyncpg.Pool, owner_id: int, community_id: int) -> Optional[dict[str, Any]]:
    r = await pool.fetchrow(
        "SELECT * FROM cb_communities WHERE id=$1 AND owner_id=$2", community_id, owner_id)
    return _community_out(r) if r else None


async def community_by_chat(pool: asyncpg.Pool, tg_chat_id: int) -> Optional[dict[str, Any]]:
    """Сообщество по чату — для обработчиков в группе (владелец — из записи)."""
    r = await pool.fetchrow(
        "SELECT * FROM cb_communities WHERE tg_chat_id=$1 AND status<>'archived' "
        "ORDER BY updated_at DESC LIMIT 1", tg_chat_id)
    return _community_out(r) if r else None


async def list_communities(pool: asyncpg.Pool, owner_id: int) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        """SELECT c.*,
                  (SELECT COUNT(*) FROM cb_members m WHERE m.community_id=c.id AND m.in_chat) AS members,
                  (SELECT COUNT(*) FROM cb_listings l WHERE l.community_id=c.id AND l.status='pending') AS pending_listings,
                  (SELECT COUNT(*) FROM cb_ai_drafts d WHERE d.community_id=c.id AND d.status='draft') AS pending_drafts
           FROM cb_communities c WHERE c.owner_id=$1 AND c.status<>'archived'
           ORDER BY c.updated_at DESC""", owner_id)
    out = []
    for r in rows:
        d = _community_out(r)
        d["sections"] = len((d.get("config") or {}).get("sections") or [])
        d["langs"] = ci.used_langs(d.get("config"))
        d.pop("config", None)
        out.append(d)
    return out


async def create_community(pool: asyncpg.Pool, owner_id: int, tg_chat_id: int,
                           template_key: str, chat_info: dict[str, Any] | None = None,
                           overrides: dict[str, Any] | None = None,
                           config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Привязать группу и применить шаблон (копия конфигурации в сообщество).

    `config` — уже готовая конфигурация по этому шаблону (например, шаблон,
    переведённый на язык сообщества); без неё берётся сам шаблон.

    Повторная привязка той же группы не плодит второе сообщество: запись одна
    на (владелец, чат), шаблон применяется заново только явным действием."""
    if config is None:
        config = await get_template(pool, owner_id, template_key)
        if not config:
            raise ct.ConfigError("Шаблон не найден")
    cfg = ct.validate_config(config)
    info = chat_info or {}
    if overrides:
        g = cfg["group"]
        if overrides.get("title"):
            g["title"] = str(overrides["title"]).strip()[:ct.MAX_CHAT_TITLE]
        if overrides.get("description") is not None:
            g["description"] = str(overrides["description"]).strip()[:ct.MAX_CHAT_DESCRIPTION]
    title = cfg["group"]["title"] or info.get("title") or "Сообщество"
    r = await pool.fetchrow(
        """INSERT INTO cb_communities(owner_id, tg_chat_id, title, template_key, config, chat_info, status)
           VALUES($1,$2,$3,$4,$5::jsonb,$6::jsonb,'draft')
           ON CONFLICT (owner_id, tg_chat_id) DO UPDATE SET
             status=CASE WHEN cb_communities.status='archived' THEN 'draft' ELSE cb_communities.status END,
             chat_info=EXCLUDED.chat_info, updated_at=now()
           RETURNING *""",
        owner_id, tg_chat_id, title[:128], template_key,
        json.dumps(cfg, ensure_ascii=False), json.dumps(info, ensure_ascii=False))
    return _community_out(r)


async def apply_template(pool: asyncpg.Pool, owner_id: int, community_id: int,
                         template_key: str) -> dict[str, Any]:
    """Заменить конфигурацию сообщества шаблоном. Журнал развёртывания не
    трогаем: разделы с теми же ключами останутся теми же топиками."""
    tpl = await get_template(pool, owner_id, template_key)
    if not tpl:
        raise ct.ConfigError("Шаблон не найден")
    cfg = ct.validate_config(tpl)
    res = await pool.execute(
        "UPDATE cb_communities SET config=$3::jsonb, template_key=$4, updated_at=now() "
        "WHERE id=$1 AND owner_id=$2", community_id, owner_id,
        json.dumps(cfg, ensure_ascii=False), template_key)
    if res != "UPDATE 1":
        raise ct.ConfigError("Сообщество не найдено")
    return cfg


async def save_config(pool: asyncpg.Pool, owner_id: int, community_id: int, raw: Any) -> dict[str, Any]:
    cfg = ct.validate_config(raw)
    res = await pool.execute(
        "UPDATE cb_communities SET config=$3::jsonb, title=$4, updated_at=now() "
        "WHERE id=$1 AND owner_id=$2", community_id, owner_id,
        json.dumps(cfg, ensure_ascii=False), (cfg["group"]["title"] or "Сообщество")[:128])
    if res != "UPDATE 1":
        raise ct.ConfigError("Сообщество не найдено")
    return cfg


async def archive_community(pool: asyncpg.Pool, owner_id: int, community_id: int) -> bool:
    res = await pool.execute(
        "UPDATE cb_communities SET status='archived', updated_at=now() WHERE id=$1 AND owner_id=$2",
        community_id, owner_id)
    return res == "UPDATE 1"


async def deploy_items(pool: asyncpg.Pool, community_id: int) -> dict[str, dict[str, Any]]:
    rows = await pool.fetch(
        "SELECT item_key, kind, tg_thread_id, tg_message_id, content_hash, status, error, updated_at "
        "FROM cb_deploy_items WHERE community_id=$1", community_id)
    return {r["item_key"]: dict(r) for r in rows}


async def section_threads(pool: asyncpg.Pool, community_id: int) -> dict[str, Optional[int]]:
    """Ключ раздела → id топика (None — общий раздел General)."""
    rows = await pool.fetch(
        "SELECT item_key, tg_thread_id FROM cb_deploy_items "
        "WHERE community_id=$1 AND kind='topic' AND status='done'", community_id)
    return {r["item_key"].split(":", 1)[1]: r["tg_thread_id"] for r in rows}


# ── План развёртывания ───────────────────────────────────────────────────────

@dataclass
class Item:
    key: str
    kind: str
    part: str
    label: str
    hash: str
    data: dict[str, Any] = field(default_factory=dict)


def _sections(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in (cfg.get("sections") or []) if s.get("enabled", True)]


def _anchor_section(cfg: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Где лежат правила: раздел hq, иначе первый закрытый, иначе общий."""
    secs = _sections(cfg)
    for s in secs:
        if s["key"] == "hq":
            return s
    for s in secs:
        if s.get("closed"):
            return s
    for s in secs:
        if s.get("general"):
            return s
    return secs[0] if secs else None


def _general_section(cfg: dict[str, Any]) -> Optional[dict[str, Any]]:
    for s in _sections(cfg):
        if s.get("general"):
            return s
    return None


def build_items(cfg: dict[str, Any], avatar_digest: str = "") -> list[Item]:
    """Все элементы инфраструктуры по конфигурации, в порядке исполнения.

    Порядок важен: топики раньше материалов (материалу нужен id топика),
    навигация после топиков (в ней ссылки на них)."""
    items: list[Item] = []
    g = cfg.get("group") or {}
    if g.get("title"):
        items.append(Item("group:title", "chat_title", "group", "Название группы",
                          _hash(g["title"]), {"title": g["title"]}))
    if g.get("description") is not None and "description" in g:
        items.append(Item("group:description", "chat_description", "group", "Описание группы",
                          _hash(g.get("description") or ""), {"description": g.get("description") or ""}))
    av = g.get("avatar") or {}
    if av.get("mode") in ("generate", "upload"):
        items.append(Item("group:photo", "chat_photo", "group", "Аватар группы",
                          _hash(av.get("mode"), av.get("url"), g.get("title"), avatar_digest), dict(av)))
    items.append(Item("permissions", "permissions", "permissions", "Права участников",
                      _hash(cfg.get("permissions")), {"permissions": cfg.get("permissions") or {}}))
    for s in _sections(cfg):
        title = ct.topic_title(s)
        items.append(Item(f"topic:{s['key']}", "topic", "topics", f"Раздел {title}",
                          _hash(title, s.get("emoji"), s.get("icon_color"), s.get("general")),
                          {"section": s}))
        items.append(Item(f"topic_state:{s['key']}", "topic_state", "topics",
                          f"{title}: {'только админы пишут' if s.get('closed') else 'открыт для участников'}",
                          _hash(bool(s.get("closed"))), {"section": s}))
    for s in _sections(cfg):
        intro = ct.section_intro(s, ci.section_lang(cfg, s))
        items.append(Item(f"intro:{s['key']}", "message", "content", f"Описание раздела {ct.topic_title(s)}",
                          _hash(intro), {"section": s, "text": intro, "pin": True}))
        for p in s.get("posts") or []:
            items.append(Item(f"post:{s['key']}:{p['key']}", "message", "content",
                              f"{ct.topic_title(s)}: {p.get('title') or p['key']}",
                              _hash(p["body"]), {"section": s, "text": p["body"], "pin": bool(p.get("pin"))}))
    anchor = _anchor_section(cfg)
    if cfg.get("rules") and anchor:
        items.append(Item("rules", "message", "rules", "Правила сообщества",
                          _hash(cfg["rules"]), {"section": anchor, "text": cfg["rules"],
                                                "pin": bool(cfg.get("pin_rules", True))}))
    nav = cfg.get("navigation") or {}
    if nav.get("enabled") and _sections(cfg):
        target = _general_section(cfg) or anchor
        items.append(Item("navigation", "navigation", "navigation", "Навигация по разделам",
                          "", {"section": target, "title": nav.get("title") or ci.t(ci.community_lang(cfg), "nav_title"),
                               "pin": bool(nav.get("pin", True))}))
    items.append(Item("moderation", "moderation", "moderation", "Приветствие и модерация",
                      _hash(cfg.get("welcome"), cfg.get("moderation")), {}))
    if cfg.get("commands", True):
        langs = ci.used_langs(cfg)
        items.append(Item("commands", "commands", "commands", "Команды бота в группе",
                          _commands_hash(langs), {"langs": langs}))
    return items


# Русское меню команд — в прежнем виде: отпечаток русскоязычного сообщества
# не меняется, и уже развёрнутые группы не получают «изменений» на пустом месте.
SOCIETY_COMMANDS = [(c, d) for c, d in ci.commands(ci.DEFAULT_LANG)]


def _commands_hash(langs: list[str]) -> str:
    if langs == [ci.DEFAULT_LANG]:
        return _hash(SOCIETY_COMMANDS)
    return _hash([(lg, ci.commands(lg)) for lg in langs])


def _nav_hash(cfg: dict[str, Any], threads: dict[str, Optional[int]]) -> str:
    return _hash(cfg.get("navigation"), [(s["key"], ct.topic_title(s), threads.get(s["key"]))
                                         for s in _sections(cfg)])


def plan(cfg: dict[str, Any], ledger: dict[str, dict[str, Any]], *,
         chat_info: dict[str, Any] | None = None, only: list[str] | None = None,
         force_keys: list[str] | None = None) -> list[dict[str, Any]]:
    """Предпросмотр: что будет сделано с каждым элементом и почему.

    action: create | update | skip | blocked (прерванное создание — ждёт
    решения владельца). Ничего не вызывает в Telegram."""
    info = chat_info or {}
    force = set(force_keys or [])
    threads = {k.split(":", 1)[1]: v.get("tg_thread_id") for k, v in ledger.items()
               if k.startswith("topic:") and v.get("status") == "done"}
    out = []
    for it in build_items(cfg):
        if only and it.part not in only:
            continue
        row = ledger.get(it.key)
        h = _nav_hash(cfg, threads) if it.kind == "navigation" else it.hash
        if it.key in force:
            action, why = ("create", "пересоздать по решению владельца")
        elif it.kind == "chat_title" and info.get("title") == it.data.get("title") and not row:
            action, why = ("skip", "название уже такое")
        elif it.kind == "chat_description" and (info.get("description") or "") == it.data.get("description") and not row:
            action, why = ("skip", "описание уже такое")
        elif it.kind == "moderation":
            action, why = ("update" if row and row.get("content_hash") != h else
                           "skip" if row and row.get("status") == "done" else "create",
                           "настройки охраны чата")
        elif not row:
            action, why = ("create", "ещё не развёрнут")
        elif row.get("status") == "claimed":
            action, why = ("blocked", "создание было прервано — проверьте группу и пересоздайте вручную")
        elif row.get("status") == "failed" and not (row.get("tg_thread_id") or row.get("tg_message_id")):
            action, why = ("create", "прошлая попытка не удалась: " + (row.get("error") or "")[:120])
        elif row.get("content_hash") != h:
            action, why = ("update", "содержимое изменилось")
        else:
            action, why = ("skip", "уже развёрнут, без изменений")
        out.append({"key": it.key, "part": it.part, "part_label": PARTS[it.part],
                    "label": it.label, "action": action, "reason": why})
    return out


# ── Telegram ────────────────────────────────────────────────────────────────

class TgError(Exception):
    def __init__(self, description: str, code: int = 0, retry_after: int | None = None):
        super().__init__(description)
        self.description = description
        self.code = code
        self.retry_after = retry_after


class BotApiTelegram:
    """Тонкая обёртка Bot API поверх services/bot_api (токен основного бота).

    Работает и в процессе мини-аппа, и в воркере: aiogram-инстанс не нужен,
    а разбор 429 и ретраи сети — общие с остальным продуктом."""

    def __init__(self, session, token: str):
        self._session = session
        self._token = token

    async def call(self, method: str, **params: Any) -> Any:
        from services import bot_api
        data = await bot_api._call(self._session, self._token, method, **params)
        if data.get("ok"):
            return data.get("result")
        raise TgError(str(data.get("description") or "ошибка Telegram"),
                      int(data.get("error_code") or 0), bot_api.retry_after_of(data))

    async def publish_once(self, method: str, **params: Any) -> Any:
        """One material publication attempt; transport failure is not rejection."""
        import asyncio
        import aiohttp
        from services import bot_api

        if method not in ("sendMessage", "sendPoll"):
            raise ValueError("Unsupported material send")
        try:
            async with bot_api._sem():
                async with self._session.post(
                    bot_api.api_url(self._token, method),
                    json={k: v for k, v in params.items() if v is not None},
                    timeout=aiohttp.ClientTimeout(total=15),
                    allow_redirects=False,
                ) as response:
                    status = response.status
                    data = await response.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
            raise TgError("Ответ Telegram не подтверждён") from None
        if isinstance(data, dict) and 200 <= status < 300 and data.get("ok") is True:
            return data.get("result")
        if (isinstance(data, dict) and data.get("ok") is False
                and status in (400, 401, 403, 404, 429) and data.get("error_code") == status):
            raise TgError(str(data.get("description") or "Telegram отклонил запрос"), status)
        raise TgError("Ответ Telegram не подтверждён")

    async def set_chat_photo(self, chat_id: int, photo: bytes) -> None:
        import aiohttp
        from services import bot_api
        form = aiohttp.FormData()
        form.add_field("chat_id", str(chat_id))
        form.add_field("photo", photo, filename="avatar.png", content_type="image/png")
        async with self._session.post(bot_api.api_url(self._token, "setChatPhoto"), data=form,
                                      timeout=aiohttp.ClientTimeout(total=40)) as resp:
            data = await resp.json(content_type=None)
        if not (isinstance(data, dict) and data.get("ok")):
            d = data if isinstance(data, dict) else {}
            raise TgError(str(d.get("description") or "не удалось поставить аватар"),
                          int(d.get("error_code") or 0), bot_api.retry_after_of(d))


def describe_tg_error(desc: str) -> str:
    """Ошибка Telegram — по-русски, с подсказкой, что сделать."""
    d = (desc or "").lower()
    if "not enough rights" in d or "chat_admin_required" in d or "need administrator rights" in d:
        return "у бота нет нужного права администратора в группе"
    if "topic_id_invalid" in d or "message thread not found" in d or "topic not found" in d:
        return "топик удалён в Telegram"
    if "message to edit not found" in d or "message_id_invalid" in d:
        return "сообщение удалено в Telegram"
    if "not a forum" in d or "chat is not a forum" in d or "topics" in d and "disabled" in d:
        return "в группе выключены «Темы»"
    if "chat not found" in d:
        return "группа не найдена — бот удалён или id неверный"
    if "too many requests" in d:
        return "Telegram просит подождать"
    if "chat_not_modified" in d or "chat description is not modified" in d:
        return "без изменений"
    if "photo" in d and ("invalid" in d or "crop" in d):
        return "Telegram не принял картинку аватара"
    return desc[:200] if desc else "ошибка Telegram"


async def inspect_chat(tg, chat_id: int | str, bot_id: int) -> dict[str, Any]:
    """Проверка группы до развёртывания: тип, темы, права бота.

    Возвращает {ok, chat_id, title, username, description, is_forum,
    missing_rights:[подписи], problems:[тексты]}."""
    try:
        chat = await tg.call("getChat", chat_id=chat_id)
    except TgError as e:
        return {"ok": False, "problems": [describe_tg_error(e.description)]}
    problems: list[str] = []
    if chat.get("type") != "supergroup":
        problems.append("Это не супергруппа. Откройте настройки группы в Telegram — после "
                        "включения «Тем» или публичной ссылки группа станет супергруппой.")
    missing: list[str] = []
    try:
        me = await tg.call("getChatMember", chat_id=chat["id"], user_id=bot_id)
    except TgError as e:
        me = {}
        problems.append("Не удалось проверить права бота: " + describe_tg_error(e.description))
    if me and me.get("status") not in ("administrator", "creator"):
        problems.append("Бот не администратор группы. Назначьте его администратором.")
        missing = list(REQUIRED_BOT_RIGHTS.values())
    elif me:
        missing = [lbl for k, lbl in REQUIRED_BOT_RIGHTS.items() if not me.get(k)]
    if not chat.get("is_forum"):
        problems.append("В группе выключены «Темы». Включите: Настройки группы → Темы. "
                        "Без них разделы нельзя создать.")
    if missing:
        problems.append("Включите боту права: " + ", ".join(missing))
    return {"ok": not problems, "chat_id": chat.get("id"), "title": chat.get("title") or "",
            "username": chat.get("username") or "", "description": chat.get("description") or "",
            "is_forum": bool(chat.get("is_forum")), "missing_rights": missing,
            "problems": problems}


# ── Исполнение ──────────────────────────────────────────────────────────────

@dataclass
class Hooks:
    """Связь с очередью операций (op_worker); в тестах — заглушки."""
    is_cancelled: Callable[[], Awaitable[bool]]
    progress: Callable[[int], Awaitable[None]]
    declare_total: Callable[[int], Awaitable[None]]
    pause: Callable[[float], Awaitable[Any]]


async def _claim(pool, community_id: int, it: Item, op_id: int) -> bool:
    """Занять ключ ДО создания. False — строка уже есть (кто-то уже создаёт
    или создание было прервано)."""
    res = await pool.execute(
        """INSERT INTO cb_deploy_items(community_id, item_key, kind, status, op_id)
           VALUES($1,$2,$3,'claimed',$4)
           ON CONFLICT (community_id, item_key) DO UPDATE SET status='claimed', op_id=EXCLUDED.op_id,
             error=NULL, updated_at=now()
           -- Повторно занять можно только строку, по которой Telegram точно
           -- ничего не создал: отказ без id топика и сообщения.
           WHERE cb_deploy_items.status='failed' AND cb_deploy_items.tg_thread_id IS NULL
             AND cb_deploy_items.tg_message_id IS NULL""",
        community_id, it.key, it.kind, op_id)
    return res == "INSERT 0 1"


async def _record(pool, community_id: int, key: str, kind: str, *, h: str,
                  thread_id: int | None = None, message_id: int | None = None,
                  status: str = "done", error: str | None = None, op_id: int | None = None) -> None:
    await pool.execute(
        """INSERT INTO cb_deploy_items(community_id, item_key, kind, tg_thread_id, tg_message_id,
                                       content_hash, status, error, op_id, updated_at)
           VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,now())
           ON CONFLICT (community_id, item_key) DO UPDATE SET
             kind=EXCLUDED.kind,
             tg_thread_id=COALESCE(EXCLUDED.tg_thread_id, cb_deploy_items.tg_thread_id),
             tg_message_id=COALESCE(EXCLUDED.tg_message_id, cb_deploy_items.tg_message_id),
             content_hash=EXCLUDED.content_hash, status=EXCLUDED.status,
             error=EXCLUDED.error, op_id=EXCLUDED.op_id, updated_at=now()""",
        community_id, key, kind, thread_id, message_id, h, status, error, op_id)


async def _forget(pool, community_id: int, key: str) -> None:
    await pool.execute("DELETE FROM cb_deploy_items WHERE community_id=$1 AND item_key=$2",
                       community_id, key)


async def _avatar_bytes(pool, owner_id: int, av: dict[str, Any], title: str, community_id: int) -> bytes:
    if av.get("mode") == "upload":
        from services import media_uploads as mu
        url = av.get("url") or ""
        token = url.rstrip("/").rsplit("/", 1)[-1]
        if not mu.valid_token(token):
            raise TgError("ссылка на загруженный аватар неверна — загрузите картинку заново")
        got = await mu.load_public(pool, token)
        if not got:
            raise TgError("загруженный аватар больше не хранится — загрузите картинку заново")
        return got[1]
    from services import avatar_factory
    if not avatar_factory.fonts_available():
        log.warning("community_builder: нет TTF-шрифтов — аватар без инициалов")
    return avatar_factory.generate_avatar(seed=community_id * 7919 + len(title), text=title)


async def run_deploy(pool: asyncpg.Pool, tg, *, owner_id: int, community_id: int,
                     op_id: int, bot_id: int, hooks: Hooks,
                     only: list[str] | None = None,
                     force_keys: list[str] | None = None) -> dict[str, Any]:
    """Развернуть (или обновить) инфраструктуру сообщества в Telegram.

    Возвращает итог для очереди операций: status done/partial/failed, честные
    счётчики и построчный отчёт `items` (что создано, что обновлено, что
    пропущено и почему)."""
    com = await get_community(pool, owner_id, community_id)
    if not com:
        return {"status": "failed", "summary": "⚠️ Сообщество не найдено", "ok": 0, "failed": 1}
    cfg = ct.validate_config(com["config"])
    chat_id = int(com["tg_chat_id"])
    only = [p for p in (only or []) if p in PARTS] or None
    force = set(force_keys or [])

    check = await inspect_chat(tg, chat_id, bot_id)
    # Свежие сведения о чате — для экрана и сравнения названия/описания.
    await pool.execute(
        "UPDATE cb_communities SET chat_info=$2::jsonb, status='deploying', last_op_id=$3, updated_at=now() WHERE id=$1",
        community_id, json.dumps({k: check.get(k) for k in ("title", "username", "description", "is_forum",
                                                             "missing_rights", "problems")}, ensure_ascii=False),
        op_id)
    needs_topics = not only or "topics" in only or "content" in only or "navigation" in only or "rules" in only
    if not check.get("chat_id") or (needs_topics and not check.get("is_forum")) or \
            any(p.startswith("Бот не администратор") for p in check.get("problems", [])):
        summary = "⚠️ Группа не готова: " + "; ".join(check.get("problems") or ["нет доступа"])
        await _finish(pool, community_id, "failed", {"summary": summary, "items": [], "check": check})
        return {"status": "failed", "summary": summary, "ok": 0, "failed": 1}

    for k in force:
        await _forget(pool, community_id, k)
    ledger = await deploy_items(pool, community_id)
    preview = {p["key"]: p for p in plan(cfg, ledger, chat_info=check, only=only)}
    items = [it for it in build_items(cfg) if it.key in preview]
    todo = [it for it in items if preview[it.key]["action"] in ("create", "update")]
    await hooks.declare_total(len(todo))

    report: list[dict[str, Any]] = []
    done = failed = skipped = 0
    icons: dict[str, str] | None = None
    threads = await section_threads(pool, community_id)
    cancelled = False

    for it in items:
        p = preview[it.key]
        if p["action"] in ("skip", "blocked"):
            skipped += 1
            report.append({"key": it.key, "label": it.label, "result": p["action"], "note": p["reason"]})
            continue
        if await hooks.is_cancelled():
            cancelled = True
            break
        try:
            note = await _apply_item(pool, tg, it, com=com, cfg=cfg, chat_id=chat_id,
                                     ledger=ledger, threads=threads, op_id=op_id,
                                     owner_id=owner_id, hooks=hooks,
                                     icons_ref=lambda: icons)
            if isinstance(note, tuple):
                note, icons = note
            done += 1
            report.append({"key": it.key, "label": it.label, "result": p["action"], "note": note})
        except TgError as e:
            failed += 1
            msg = describe_tg_error(e.description)
            row = ledger.get(it.key) or {}
            await _record(pool, community_id, it.key, it.kind, h=row.get("content_hash") or "",
                          status="failed", error=msg[:300], op_id=op_id,
                          thread_id=row.get("tg_thread_id"), message_id=row.get("tg_message_id"))
            report.append({"key": it.key, "label": it.label, "result": "failed", "note": msg})
            log.warning("community_deploy op=%s item=%s: %s", op_id, it.key, e.description)
        except Exception as e:  # noqa: BLE001 - один элемент не роняет весь прогон
            failed += 1
            report.append({"key": it.key, "label": it.label, "result": "failed",
                           "note": "внутренняя ошибка: " + type(e).__name__})
            log.exception("community_deploy op=%s item=%s", op_id, it.key)
        await hooks.progress(done + failed)
        await hooks.pause(random.uniform(*_PAUSE))

    blocked = sum(1 for r in report if r["result"] == "blocked")
    status = ("failed" if failed and not done else
              "partial" if failed or blocked or cancelled else "done")
    parts = [f"🏛 Сообщество «{cfg['group']['title'] or com['title']}»: выполнено {done}"]
    if skipped - blocked:
        parts.append(f"без изменений {skipped - blocked}")
    if failed:
        parts.append(f"ошибок {failed}")
    if blocked:
        parts.append(f"прерванных {blocked} — решите в Community Builder")
    if cancelled:
        parts.append("остановлено владельцем")
    summary = ", ".join(parts)
    result = {"summary": summary, "items": report, "check": check,
              "done": done, "failed": failed, "skipped": skipped, "blocked": blocked}
    await _finish(pool, community_id, "deployed" if status == "done" else status, result)
    return {"status": status, "summary": summary, "ok": done, "failed": failed,
            "skipped": skipped, "blocked": blocked, "community_id": community_id}


async def _finish(pool, community_id: int, status: str, result: dict[str, Any]) -> None:
    await pool.execute(
        "UPDATE cb_communities SET status=$2, last_result=$3::jsonb, last_deploy_at=now(), updated_at=now() WHERE id=$1",
        community_id, status, json.dumps(result, ensure_ascii=False, default=str))


async def _tg(tg, hooks: Hooks, method: str, **params: Any) -> Any:
    """Вызов с одним ожиданием по 429 (в пределах _MAX_RETRY_AFTER)."""
    try:
        return await tg.call(method, **params)
    except TgError as e:
        if e.retry_after and e.retry_after <= _MAX_RETRY_AFTER:
            await hooks.pause(float(e.retry_after) + 1)
            return await tg.call(method, **params)
        raise


async def _topic_icon(tg, hooks: Hooks, icons: dict[str, str] | None, emoji: str) -> tuple[str, dict[str, str]]:
    if icons is None:
        icons = {}
        try:
            for st in await _tg(tg, hooks, "getForumTopicIconStickers") or []:
                e = (st.get("emoji") or "").replace("️", "")
                if e and st.get("custom_emoji_id"):
                    icons.setdefault(e, st["custom_emoji_id"])
        except TgError:
            pass
    return icons.get((emoji or "").replace("️", ""), ""), icons


async def _apply_item(pool, tg, it: Item, *, com, cfg, chat_id: int, ledger, threads,
                      op_id: int, owner_id: int, hooks: Hooks, icons_ref) -> Any:
    cid = com["id"]
    row = ledger.get(it.key)
    if it.kind == "chat_title":
        try:
            await _tg(tg, hooks, "setChatTitle", chat_id=chat_id, title=it.data["title"])
        except TgError as e:
            if "not modified" not in e.description.lower():
                raise
        await _record(pool, cid, it.key, it.kind, h=it.hash, op_id=op_id)
        return "название установлено"
    if it.kind == "chat_description":
        try:
            await _tg(tg, hooks, "setChatDescription", chat_id=chat_id, description=it.data["description"])
        except TgError as e:
            if "not modified" not in e.description.lower():
                raise
        await _record(pool, cid, it.key, it.kind, h=it.hash, op_id=op_id)
        return "описание установлено"
    if it.kind == "chat_photo":
        photo = await _avatar_bytes(pool, owner_id, it.data, cfg["group"]["title"], cid)
        await tg.set_chat_photo(chat_id, photo)
        await _record(pool, cid, it.key, it.kind, h=it.hash, op_id=op_id)
        return "аватар установлен"
    if it.kind == "permissions":
        await _tg(tg, hooks, "setChatPermissions", chat_id=chat_id,
                  permissions=it.data["permissions"], use_independent_chat_permissions=True)
        await _record(pool, cid, it.key, it.kind, h=it.hash, op_id=op_id)
        return "права участников применены"
    if it.kind == "topic":
        return await _apply_topic(pool, tg, it, cid=cid, chat_id=chat_id, row=row, threads=threads,
                                  op_id=op_id, hooks=hooks, icons=icons_ref())
    if it.kind == "topic_state":
        s = it.data["section"]
        if s["key"] not in threads:
            raise TgError("раздел ещё не создан")
        tid = threads[s["key"]]
        closed = bool(s.get("closed"))
        try:
            if tid is None:
                await _tg(tg, hooks, "closeGeneralForumTopic" if closed else "reopenGeneralForumTopic",
                          chat_id=chat_id)
            else:
                await _tg(tg, hooks, "closeForumTopic" if closed else "reopenForumTopic",
                          chat_id=chat_id, message_thread_id=tid)
        except TgError as e:
            if "not_modified" not in e.description.lower() and "topic_not_modified" not in e.description.lower():
                raise
        await _record(pool, cid, it.key, it.kind, h=it.hash, thread_id=tid, op_id=op_id)
        return "только администраторы пишут" if closed else "открыт для участников"
    if it.kind == "message":
        s = it.data["section"]
        if s["key"] not in threads:
            raise TgError("раздел ещё не создан")
        return await _apply_message(pool, tg, cid=cid, chat_id=chat_id, key=it.key, h=it.hash,
                                    text=it.data["text"], thread_id=threads[s["key"]],
                                    pin=it.data.get("pin"), row=row, op_id=op_id, hooks=hooks)
    if it.kind == "navigation":
        s = it.data["section"]
        if not s or s["key"] not in threads:
            raise TgError("раздел для навигации ещё не создан")
        username = (com.get("chat_info") or {}).get("username") or ""
        lines = [it.data["title"], ""]
        buttons = []
        for sec in _sections(cfg):
            if sec["key"] not in threads:
                continue
            lines.append(f"{ct.topic_title(sec)} — {sec.get('description') or sec.get('purpose') or ''}"[:300])
            buttons.append([{"text": ct.topic_title(sec)[:64],
                             "url": topic_link(chat_id, threads[sec["key"]], username)}])
        text = "\n".join(lines)[:ct.MAX_MESSAGE]
        h = _nav_hash(cfg, threads)
        return await _apply_message(pool, tg, cid=cid, chat_id=chat_id, key=it.key, h=h, text=text,
                                    thread_id=threads[s["key"]], pin=it.data.get("pin"), row=row,
                                    op_id=op_id, hooks=hooks, markup={"inline_keyboard": buttons[:40]})
    if it.kind == "moderation":
        await apply_moderation(pool, owner_id, chat_id, cfg, title=cfg["group"]["title"])
        await _record(pool, cid, it.key, it.kind, h=it.hash, op_id=op_id)
        return "приветствие и модерация включены в «Охране чатов»"
    if it.kind == "commands":
        # Основной язык — меню по умолчанию; языки разделов — отдельные меню
        # для участников, у которых Telegram на этом языке.
        langs = it.data.get("langs") or [ci.DEFAULT_LANG]
        for n, lg in enumerate(langs):
            await _tg(tg, hooks, "setMyCommands",
                      commands=[{"command": c, "description": d} for c, d in ci.commands(lg)],
                      scope={"type": "chat", "chat_id": chat_id}, language_code=None if n == 0 else lg)
        await _record(pool, cid, it.key, it.kind, h=it.hash, op_id=op_id)
        if len(langs) > 1:
            return "команды бота показаны в группе на языках: " + ", ".join(ci.label(x) for x in langs)
        return "команды бота показаны в группе"
    raise TgError(f"неизвестный элемент {it.kind}")


async def _apply_topic(pool, tg, it: Item, *, cid, chat_id, row, threads, op_id, hooks, icons):
    s = it.data["section"]
    title = ct.topic_title(s)
    if s.get("general"):
        try:
            await _tg(tg, hooks, "editGeneralForumTopic", chat_id=chat_id, name=title)
        except TgError as e:
            if "not_modified" not in e.description.lower():
                raise
        await _record(pool, cid, it.key, it.kind, h=it.hash, thread_id=None, op_id=op_id)
        threads[s["key"]] = None
        return ("общий раздел переименован", icons)
    icon_id, icons = await _topic_icon(tg, hooks, icons, s.get("emoji") or "")
    # В названии топика эмодзи дублировало бы иконку — оставляем текст, если
    # иконка нашлась среди разрешённых Telegram.
    name = (s["title"] if icon_id else title)[:ct.MAX_TOPIC_TITLE]
    if row and row.get("tg_thread_id"):
        tid = int(row["tg_thread_id"])
        try:
            params: dict[str, Any] = {"chat_id": chat_id, "message_thread_id": tid, "name": name}
            if icon_id:
                params["icon_custom_emoji_id"] = icon_id
            await _tg(tg, hooks, "editForumTopic", **params)
            await _record(pool, cid, it.key, it.kind, h=it.hash, thread_id=tid, op_id=op_id)
            threads[s["key"]] = tid
            return ("раздел обновлён", icons)
        except TgError as e:
            if "not_modified" in e.description.lower():
                await _record(pool, cid, it.key, it.kind, h=it.hash, thread_id=tid, op_id=op_id)
                threads[s["key"]] = tid
                return ("раздел без изменений", icons)
            if describe_tg_error(e.description) != "топик удалён в Telegram":
                raise
            # Топик удалили руками: забываем его и связанные сообщения раздела —
            # их больше нет, и следующий шаг создаст раздел заново.
            await pool.execute(
                "DELETE FROM cb_deploy_items WHERE community_id=$1 AND (item_key=$2 OR item_key LIKE $3 "
                "OR item_key LIKE $4 OR item_key=$5)",
                cid, it.key, f"post:{s['key']}:%", f"intro:{s['key']}", f"topic_state:{s['key']}")
    if not await _claim(pool, cid, it, op_id):
        raise TgError("раздел уже создаётся другим прогоном или создание было прервано")
    params = {"chat_id": chat_id, "name": name, "icon_color": s.get("icon_color") or ct.TOPIC_COLORS[0]}
    if icon_id:
        params["icon_custom_emoji_id"] = icon_id
    try:
        topic = await _tg(tg, hooks, "createForumTopic", **params)
    except TgError:
        await _forget(pool, cid, it.key)   # Telegram не создал — ключ свободен
        raise
    tid = int(topic["message_thread_id"])
    await _record(pool, cid, it.key, it.kind, h=it.hash, thread_id=tid, op_id=op_id)
    threads[s["key"]] = tid
    return ("раздел создан", icons)


async def _apply_message(pool, tg, *, cid, chat_id, key, h, text, thread_id, pin, row,
                         op_id, hooks, markup=None) -> str:
    base: dict[str, Any] = {"chat_id": chat_id}
    if row and row.get("tg_message_id"):
        mid = int(row["tg_message_id"])
        try:
            await _tg(tg, hooks, "editMessageText", chat_id=chat_id, message_id=mid, text=text,
                      reply_markup=markup, link_preview_options={"is_disabled": True})
            await _record(pool, cid, key, "message", h=h, thread_id=thread_id, message_id=mid, op_id=op_id)
            return "сообщение обновлено"
        except TgError as e:
            if "not modified" in e.description.lower():
                await _record(pool, cid, key, "message", h=h, thread_id=thread_id, message_id=mid, op_id=op_id)
                return "без изменений"
            if describe_tg_error(e.description) != "сообщение удалено в Telegram":
                raise
            await _forget(pool, cid, key)
    it = Item(key, "message", "content", key, h)
    if not await _claim(pool, cid, it, op_id):
        raise TgError("сообщение уже публикуется другим прогоном или публикация была прервана")
    params = dict(base, text=text, link_preview_options={"is_disabled": True})
    if thread_id:
        params["message_thread_id"] = thread_id
    if markup:
        params["reply_markup"] = markup
    try:
        msg = await _tg(tg, hooks, "sendMessage", **params)
    except TgError:
        await _forget(pool, cid, key)
        raise
    mid = int(msg["message_id"])
    await _record(pool, cid, key, "message", h=h, thread_id=thread_id, message_id=mid, op_id=op_id)
    if pin:
        try:
            await _tg(tg, hooks, "pinChatMessage", chat_id=chat_id, message_id=mid,
                      disable_notification=True)
            return "опубликовано и закреплено"
        except TgError as e:
            return "опубликовано, закрепить не удалось: " + describe_tg_error(e.description)
    return "опубликовано"


async def apply_moderation(pool, owner_id: int, chat_id: int, cfg: dict[str, Any], *, title: str = "") -> dict:
    """Приветствие и модерация → настройки «Охраны чатов» этой группы."""
    from services import chat_guard
    await chat_guard.register_chat(pool, owner_id, chat_id, title=title or "")
    w = cfg.get("welcome") or {}
    settings = None
    if w.get("enabled") and w.get("text"):
        settings = await chat_guard.set_setting(pool, chat_id, "welcome_text", w["text"])
        settings = await chat_guard.set_setting(pool, chat_id, "welcome_ttl", int(w.get("ttl") or 0))
    else:
        settings = await chat_guard.set_setting(pool, chat_id, "welcome_text", None)
    for k, v in (cfg.get("moderation") or {}).items():
        if k in chat_guard.DEFAULT_SETTINGS:
            settings = await chat_guard.set_setting(pool, chat_id, k, v)
    return settings or {}


# ── Публикации сообщества (операция community_publish) ──────────────────────

async def _publish_thread(pool, community_id: int, cfg: dict[str, Any], section_key: str) -> tuple[bool, Optional[int]]:
    """(найден ли раздел, id топика; None — общий раздел)."""
    threads = await section_threads(pool, community_id)
    if section_key and section_key in threads:
        return True, threads[section_key]
    gen = _general_section(cfg)
    if gen and gen["key"] in threads:
        return True, threads[gen["key"]]
    return False, None


def intro_callback(action: str, intro_id: int, community_id: int) -> str:
    """Та же строка, что упаковывает `CbIntroCb` в bot/handlers/community_society.py."""
    return f"cbin:{action}:{int(intro_id)}:{int(community_id)}"


async def _run_intro(pool: asyncpg.Pool, tg, com: dict[str, Any], intro_id: int) -> dict[str, Any]:
    """Доставить адресату запрос знакомства с кнопками «Принять/Отклонить».

    Отметка доставки — до отправки: обрыв между ними стоит потерянного
    запроса, а не второго такого же сообщения человеку."""
    from services import community_opportunities as opp
    row = await pool.fetchrow(
        """UPDATE cb_intros SET delivered_at=now() WHERE id=$1 AND community_id=$2
           AND status='pending' AND delivered_at IS NULL RETURNING *""", intro_id, com["id"])
    if not row:
        return {"status": "done", "summary": "Запрос знакомства уже отправлен или закрыт", "ok": 0, "skipped": 1}
    who = await pool.fetchrow("SELECT full_name, username, specialization FROM cb_members "
                              "WHERE community_id=$1 AND tg_user_id=$2", com["id"], row["from_tg"])
    from_name = ((who["full_name"] or "участник") + (f" (@{who['username']})" if who["username"] else "")
                 + (f" — {who['specialization']}" if who["specialization"] else "")) if who else "участник"
    if row["origin"] in ("owner", "engine"):
        # Предлагает администрация: человек сам не просил, и это говорится прямо.
        from_name = "администрация сообщества предлагает познакомиться с: " + from_name
    text = opp.intro_request_text(com.get("title") or "", from_name, row["reason"])
    markup = {"inline_keyboard": [[
        {"text": "✅ Принять", "callback_data": intro_callback("ok", intro_id, com["id"])},
        {"text": "✖️ Отклонить", "callback_data": intro_callback("no", intro_id, com["id"])}]]}
    try:
        await tg.call("sendMessage", chat_id=int(row["to_tg"]), text=text[:ct.MAX_MESSAGE], reply_markup=markup)
    except TgError as e:
        await opp.mark_undeliverable(pool, intro_id)
        return {"status": "failed", "failed": 1,
                "summary": "⚠️ Запрос знакомства не доставлен: адресат не открывал бота или запретил сообщения ("
                           + describe_tg_error(e.description) + ")"}
    return {"status": "done", "summary": "🤝 Запрос знакомства доставлен", "ok": 1}


async def _run_order_event(pool: asyncpg.Pool, tg, com: dict[str, Any], event_id: int) -> dict[str, Any]:
    """Уведомить обе стороны заказа о событии (например, решении по спору).
    Событие занимается до отправки: повтор операции второй раз не пишет."""
    from services import community_exchange as ex
    got = await ex.pending_notices(pool, event_id)
    if not got or int(got["order"]["community_id"]) != int(com["id"]):
        return {"status": "done", "summary": "Уведомление по заказу уже отправлено", "ok": 0, "skipped": 1}
    order, note = got["order"], ex.notice_note(got["event"])
    ok = failed = 0
    for role, to in (("buyer", order["buyer_tg"]), ("seller", order["seller_tg"])):
        kwargs: dict[str, Any] = {"chat_id": int(to), "text": ex.order_text(order, role, event_note=note)}
        markup = ex.markup_for(order, role)
        if markup:
            kwargs["reply_markup"] = markup
        try:
            await tg.call("sendMessage", **kwargs)
            ok += 1
        except TgError:
            failed += 1
    summary = f"🔁 Заказ №{order['id']}: уведомлено сторон {ok} из 2"
    return {"status": "done" if ok else "failed", "summary": summary, "ok": ok, "failed": failed}


def _publication_unconfirmed(summary: str) -> dict[str, Any]:
    return {"status": "partial", "summary": summary, "ok": 0, "failed": 0,
            "total": 1, "delivery_unconfirmed": True}


async def _prior_material_receipt(pool, table: str, obj_id: int, community_id: int) -> dict[str, Any]:
    try:
        mid = await pool.fetchval(
            f"SELECT tg_message_id FROM {table} WHERE id=$1 AND community_id=$2", obj_id, community_id)
    except Exception:
        mid = None
    if type(mid) is int and mid > 0:
        return {"status": "done", "summary": "Публикация уже подтверждена; повтор не отправлен",
                "ok": 0, "skipped": 1, "total": 1}
    return _publication_unconfirmed(
        "Новая отправка не выполнена: предыдущая публикация не подтверждена или материал недоступен.")


async def _save_material_receipt(pool, *, op_id: int | None, owner_id: int, community_id: int,
                                 table: str, target: str, obj_id: int, chat_id: int,
                                 thread_id: int | None, message_id: int, title: str) -> None:
    from services.operation_evidence import safe_diagnostic_text

    # table and target are internal allowlisted values from run_publish.
    claim = "tg_message_id=-1" if target == "kb" else "status='published' AND tg_message_id IS NULL"
    sql = f"UPDATE {table} SET tg_message_id=$2 WHERE id=$1 AND community_id=$3 AND {claim}"
    if op_id is None:  # Direct internal callers have no operation journal.
        if await pool.execute(sql, obj_id, message_id, community_id) != "UPDATE 1":
            raise RuntimeError("Material receipt row changed")
        return

    async with pool.acquire() as connection:
        async with connection.transaction():
            owned = await connection.fetchval(
                """SELECT id FROM operation_queue WHERE id=$1 AND owner_id=$2
                   AND op_type='community_publish' AND status IN ('running','cancelled')
                   AND NOT journal_pruned AND params->>'community_id'=$3
                   AND params->>'target'=$4 AND params->>'id'=$5 FOR SHARE""",
                op_id, owner_id, str(community_id), target, str(obj_id),
            )
            if owned is None or await connection.execute(sql, obj_id, message_id, community_id) != "UPDATE 1":
                raise RuntimeError("Publication receipt identity changed")
            note = (f"Telegram подтвердил публикацию · бот сообщества · чат {chat_id}"
                    + (f" · тема {thread_id}" if thread_id else "")
                    + f" · сообщение {message_id}")
            safe_title = safe_diagnostic_text(title, clip=80)
            if safe_title:
                note += f" · «{safe_title}»"
            from services.op_worker import _journal_community_publication
            if await _journal_community_publication(connection, op_id, f"{target}:{obj_id}", note) != "INSERT 0 1":
                raise RuntimeError("Publication journal acknowledgement missing")


async def _material_publish_admitted(pool, op_id: int, owner_id: int, community_id: int,
                                     target: str, obj_id: int) -> bool:
    try:
        return await pool.fetchval(
            """SELECT id FROM operation_queue WHERE id=$1 AND owner_id=$2
               AND op_type='community_publish' AND status='running'
               AND NOT journal_pruned AND params->>'community_id'=$3
               AND params->>'target'=$4 AND params->>'id'=$5""",
            op_id, owner_id, str(community_id), target, str(obj_id),
        ) is not None
    except Exception:
        return False


def _publication_not_sent() -> dict[str, Any]:
    return _publication_unconfirmed("Операция публикации не подтверждена. Новая отправка не выполнена.")


async def run_publish(pool: asyncpg.Pool, tg, *, owner_id: int, params: dict[str, Any],
                      hooks: Hooks, op_id: int | None = None) -> dict[str, Any]:
    """Публикация одного материала в раздел сообщества.

    Отметка «опубликовано» ставится ДО отправки условным UPDATE: не прошла —
    материал уже уходил (или его отозвали), второй раз не отправляем. Отказ
    Telegram возвращает материал в статус ошибки с причиной."""
    from services import community_society as soc
    try:
        community_id = int(params.get("community_id"))
        obj_id = int(params.get("id"))
    except (TypeError, ValueError):
        return {"status": "failed", "summary": "⚠️ Публикация: неверные параметры", "failed": 1}
    target = params.get("target")
    com = await get_community(pool, owner_id, community_id)
    if not com:
        return {"status": "failed", "summary": "⚠️ Сообщество не найдено", "failed": 1}
    cfg = com["config"]
    chat_id = int(com["tg_chat_id"])
    await hooks.declare_total(1)

    if target == "intro":
        return await _run_intro(pool, tg, com, obj_id)
    if target == "order_event":
        return await _run_order_event(pool, tg, com, obj_id)
    if op_id is not None and target in ("draft", "listing", "event", "kb"):
        if not await _material_publish_admitted(pool, op_id, owner_id, community_id, target, obj_id):
            return _publication_not_sent()
    if target == "draft":
        row = await pool.fetchrow(
            "UPDATE cb_ai_drafts SET status='published', published_at=now(), error='' WHERE id=$1 "
            "AND community_id=$2 AND status IN ('approved','scheduled') RETURNING *", obj_id, community_id)
        if not row:
            return await _prior_material_receipt(pool, "cb_ai_drafts", obj_id, community_id)
        text = (f"{row['title']}\n\n{row['body']}" if row["title"] and not row["body"].startswith(row["title"])
                else row["body"])
        found, tid = await _publish_thread(pool, community_id, cfg, row["section_key"])
        table, what = "cb_ai_drafts", f"«{row['title'][:60]}»"
    elif target == "listing":
        row = await pool.fetchrow(
            """UPDATE cb_listings l SET status='published', updated_at=now() WHERE id=$1 AND community_id=$2
               AND status='approved' RETURNING l.*,
               (SELECT verified FROM cb_members m WHERE m.community_id=l.community_id
                  AND m.tg_user_id=l.author_user_id) AS author_verified""", obj_id, community_id)
        if not row:
            return await _prior_material_receipt(pool, "cb_listings", obj_id, community_id)
        text = soc.listing_text(dict(row), verified=bool(row["author_verified"]))
        found, tid = await _publish_thread(pool, community_id, cfg,
                                           soc.section_for_listing(cfg, row["kind"]) or "")
        table, what = "cb_listings", f"«{row['title'][:60]}»"
    elif target == "event":
        row = await pool.fetchrow(
            "UPDATE cb_events SET status='published' WHERE id=$1 AND community_id=$2 "
            "AND status IN ('draft','scheduled','failed') RETURNING *", obj_id, community_id)
        if not row:
            return await _prior_material_receipt(pool, "cb_events", obj_id, community_id)
        text = soc.event_text(dict(row))
        found, tid = await _publish_thread(pool, community_id, cfg, row["section_key"])
        table, what = "cb_events", f"«{row['title'][:60]}»"
    elif target == "kb":
        row = await pool.fetchrow(
            "UPDATE cb_kb_articles SET tg_message_id=-1 WHERE id=$1 AND community_id=$2 "
            "AND tg_message_id IS NULL RETURNING *", obj_id, community_id)
        if not row:
            return await _prior_material_receipt(pool, "cb_kb_articles", obj_id, community_id)
        text = f"🧠 {row['title']}\n\n{row['body']}"[:ct.MAX_MESSAGE]
        found, tid = await _publish_thread(pool, community_id, cfg, row["section_key"] or "kb")
        table, what = "cb_kb_articles", f"«{row['title'][:60]}»"
    else:
        return {"status": "failed", "summary": "⚠️ Неизвестный вид публикации", "failed": 1}

    async def _fail(msg: str) -> dict[str, Any]:
        if table == "cb_ai_drafts":
            await pool.execute("UPDATE cb_ai_drafts SET status='failed', error=$2, published_at=NULL WHERE id=$1",
                               obj_id, msg[:300])
        elif table == "cb_listings":
            await pool.execute("UPDATE cb_listings SET status='approved', reject_reason=$2 WHERE id=$1",
                               obj_id, "публикация не удалась: " + msg[:250])
        elif table == "cb_events":
            await pool.execute("UPDATE cb_events SET status='failed' WHERE id=$1", obj_id)
        else:
            await pool.execute("UPDATE cb_kb_articles SET tg_message_id=NULL WHERE id=$1", obj_id)
        return {"status": "failed", "summary": f"⚠️ {what} не опубликовано: {msg}", "failed": 1}

    # Resolving the section is asynchronous. A retired operation must neither
    # send nor roll back the protective material claim from this code path.
    if op_id is not None and not await _material_publish_admitted(pool, op_id, owner_id, community_id, target, obj_id):
        return _publication_not_sent()
    if not found:
        return await _fail("раздел не развёрнут — запустите развёртывание сообщества")
    base: dict[str, Any] = {"chat_id": chat_id}
    if tid:
        base["message_thread_id"] = tid
    sender = tg.publish_once
    try:
        if target == "event" and row["kind"] == "poll":
            opts = row["options"]
            opts = json.loads(opts) if isinstance(opts, str) else list(opts or [])
            msg = await sender("sendPoll", **base, question=row["title"][:300],
                            options=[{"text": o[:100]} for o in opts[:10]], is_anonymous=False)
        else:
            msg = await sender("sendMessage", **base, text=text[:ct.MAX_MESSAGE],
                            link_preview_options={"is_disabled": True})
    except TgError as e:
        if e.code in (400, 401, 403, 404, 429):
            return await _fail(describe_tg_error(e.description))
        return _publication_unconfirmed("Telegram не подтвердил отправку. Повтор не выполнен.")
    except Exception:
        return _publication_unconfirmed("Ответ об отправке не получен. Повтор не выполнен.")
    mid = msg.get("message_id") if isinstance(msg, dict) else None
    chat = msg.get("chat") if isinstance(msg, dict) else None
    if (type(mid) is not int or mid <= 0 or not isinstance(chat, dict) or chat.get("id") != chat_id
            or (tid and msg.get("message_thread_id") != tid)):
        return _publication_unconfirmed("Telegram не подтвердил сообщение в нужном чате или теме. Повтор не выполнен.")
    try:
        await _save_material_receipt(
            pool, op_id=op_id, owner_id=owner_id, community_id=community_id,
            table=table, target=target, obj_id=obj_id, chat_id=chat_id, thread_id=tid, message_id=mid, title=row["title"],
        )
    except Exception:
        return _publication_unconfirmed(
            "Telegram принял сообщение, но сохранение квитанции не подтверждено. Повтор не выполнен.")
    # The acknowledged target journal is authoritative if progress is unavailable.
    from contextlib import suppress
    with suppress(Exception):
        await hooks.progress(1)
    return {"status": "done", "summary": f"📣 Опубликовано {what}", "ok": 1, "message_id": mid}


async def run_club_invites(pool: asyncpg.Pool, tg, *, owner_id: int, params: dict[str, Any],
                           hooks: Hooks) -> dict[str, Any]:
    """Персональные одноразовые приглашения в закрытый клуб для тех, кто
    проходит правило доступа. Ссылка — на одного человека (member_limit=1);
    кто уже получил ссылку, второй раз не получает. Ссылку бот отправляет в
    личные сообщения — дойдёт только тем, кто запускал бота; остальным её
    выдаёт владелец из экрана клуба."""
    from services import community_society as soc
    try:
        community_id = int(params.get("community_id"))
        club_id = int(params.get("club_id"))
    except (TypeError, ValueError):
        return {"status": "failed", "summary": "⚠️ Клуб: неверные параметры", "failed": 1}
    if not await soc.own_community(pool, owner_id, community_id):
        return {"status": "failed", "summary": "⚠️ Сообщество не найдено", "failed": 1}
    club = await pool.fetchrow("SELECT * FROM cb_clubs WHERE id=$1 AND community_id=$2", club_id, community_id)
    if not club:
        return {"status": "failed", "summary": "⚠️ Клуб не найден", "failed": 1}
    members = [m for m in await soc.club_eligible_members(pool, community_id, club_id) if not m.get("invite_link")]
    await hooks.declare_total(len(members))
    made = delivered = failed = 0
    for m in members:
        if await hooks.is_cancelled():
            break
        # Дверь: строка приглашения занимается ДО создания ссылки.
        res = await pool.execute(
            "INSERT INTO cb_club_invites(club_id, tg_user_id) VALUES($1,$2) ON CONFLICT DO NOTHING",
            club_id, m["tg_user_id"])
        if res != "INSERT 0 1":
            continue
        try:
            link = await _tg(tg, hooks, "createChatInviteLink", chat_id=club["tg_chat_id"], member_limit=1,
                             name=f"club:{m['tg_user_id']}"[:32])
        except TgError as e:
            await pool.execute("DELETE FROM cb_club_invites WHERE club_id=$1 AND tg_user_id=$2",
                               club_id, m["tg_user_id"])
            failed += 1
            log.warning("club invite club=%s user=%s: %s", club_id, m["tg_user_id"], e.description)
            continue
        url = link.get("invite_link") or ""
        await pool.execute("UPDATE cb_club_invites SET invite_link=$3 WHERE club_id=$1 AND tg_user_id=$2",
                           club_id, m["tg_user_id"], url)
        made += 1
        try:
            await _tg(tg, hooks, "sendMessage", chat_id=m["tg_user_id"],
                      text=f"🔐 Вам открыт доступ в закрытый клуб «{club['title']}». Персональная ссылка: {url}")
            delivered += 1
        except TgError:
            pass
        await soc.mod_log(pool, community_id, "owner", "club_invite", m["tg_user_id"], club["title"])
        await hooks.progress(made + failed)
        await hooks.pause(random.uniform(*_PAUSE))
    status = "done" if not failed else ("partial" if made else "failed")
    return {"status": status, "ok": made, "failed": failed,
            "summary": f"🔐 Клуб «{club['title']}»: ссылок {made}, доставлено в ЛС {delivered}"
                       + (f", ошибок {failed}" if failed else "")}


# ── Автосоздание группы сообщества (операция community_create_group) ─────────
# Отметка создания живёт в cb_create_receipts: одна строка на операцию. Нельзя
# отметить ДО создания (id появляется с группой), поэтому окно сжато до «занять
# строку 'creating' → создать → вписать chat_id». Строка 'creating' без chat_id
# на повторе означает обрыв: группа могла быть создана, и второй раз мы её НЕ
# создаём — потерянная группа дешевле второй, брошенной.

async def create_receipt(pool, op_id: int) -> Optional[dict[str, Any]]:
    r = await pool.fetchrow("SELECT * FROM cb_create_receipts WHERE op_id=$1", op_id)
    return dict(r) if r else None


async def claim_create(pool, op_id: int, owner_id: int, account_id: int, title: str) -> bool:
    """Занять строку создания ДО вызова Telegram. False — строка уже есть
    (повтор): создавать нельзя."""
    res = await pool.execute(
        "INSERT INTO cb_create_receipts(op_id, owner_id, account_id, title, status) "
        "VALUES($1,$2,$3,$4,'creating') ON CONFLICT (op_id) DO NOTHING",
        op_id, owner_id, account_id, (title or "")[:128])
    return res == "INSERT 0 1"


async def settle_create(pool, op_id: int, *, tg_chat_id: int | None = None,
                        community_id: int | None = None, error: str = "") -> None:
    await pool.execute(
        "UPDATE cb_create_receipts SET status=$2, tg_chat_id=$3, community_id=$4, error=$5, updated_at=now() "
        "WHERE op_id=$1",
        op_id, "created" if tg_chat_id else "failed", tg_chat_id, community_id, (error or "")[:500])
