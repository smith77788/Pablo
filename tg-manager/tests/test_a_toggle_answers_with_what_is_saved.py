"""Тумблер отвечает тем, что ЛЕЖИТ В БАЗЕ, а не тем, что собирались записать.

НАХОДКА. Четыре переключателя считали новое состояние в Python и отдавали его
экрану, не перечитывая строку: аккаунт (вкл/выкл), прокси (резервный), цепочка
(включена) и авто-переоптимизация ботов. Если строки уже нет (удалили в
соседней вкладке) или запись молча не прошла, UPDATE не трогал ничего, а экран
рисовал переключатель в новом положении. Владелец видел «включено» и считал,
что работа идёт.

КАК СТЕРЕЖЁМ. Сторож ищет POST-ручки мини-аппа, которые отвечают `"ok": True`
после записи, не перечитав состояние и не проверив, сколько строк изменилось.
Оставшиеся места вписаны в опись; опись только сокращается.

Замыслы 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from tests.miniapp_source import api_function

ROOT = Path(__file__).resolve().parents[1]
_FUNC = (ast.AsyncFunctionDef, ast.FunctionDef)

#: Ручки, которым перечитывание не нужно, и почему.
_ALLOWED = {
    # Удаления: строка уже проверена на владельца, а исход «её нет» совпадает
    # с целью запроса — перечитывать нечего.
    "niche_delete", "widget_delete", "widget_edit", "channels_bulk_delete",
    # Массовые и пакетные действия отвечают СВОИМ отчётом (сколько тронуто,
    # что не вышло), а не состоянием одной строки.
    "accounts_mass", "proxies_bulk", "import_proxies", "add_proxy",
    "bot_subscribers_tag_all", "bot_subscriber_tag", "accounts_revive",
    "clear_operations", "pause_operations", "resume_operations",
    "cb_deploy", "cb_brain_upload", "cb_brain_import_schedule",
    "mass_report_submit", "mass_inviter_submit",
    # Создание отдаёт идентификатор созданного — это и есть подтверждение.
    "create_funnel", "auto_funnel_create", "experiment_create",
    "cb_intro_create", "cb_event_publish", "presence_pack_create",
    "global_presence_create", "dm_campaign_launch",
    # Внешние проверки: отвечают результатом обращения к Telegram или панели.
    "check_proxy", "panel_check", "bot_avatar", "bot_add",
    "account_twofa_known", "set_bot_swarm_api",
    # Состояние этих действий живёт в очереди операций и читается её экраном.
    "monitor_toggle", "dm_campaign_pause", "dm_campaign_keep_winner",
    "warmup_resume_plan", "warmup_cancel_plan", "ract_status",
    "experiment_set_winner", "move_funnel_step", "planner_broadcast_edit",
    "promo_cancel_order", "admin_payout_decide", "preset_library_clone",
    "cb_ai_draft_reject", "niche_asset_skip", "ecosystem_auto_manage",
    "mailbox_connect", "mailbox_enable", "topics_save", "user_settings_save",
    "channel_settings_set",
    # Прогон сценария отвечает идентификатором запуска от самого исполнителя:
    # это и есть подтверждение, а отказ уходит кодом ошибки, не «ok».
    "workflow_execute",
}


def _spots() -> list[str]:
    out = []
    for p in sorted((ROOT / "services").glob("mini_app*.py")):
        src = p.read_text("utf-8")
        lines = src.splitlines()
        posts = set(m.group(1) for m in re.finditer(
            r'add_post\("[^"]+",\s*([A-Za-z_][\w]*)\)', src))
        for fn in ast.walk(ast.parse(src)):
            if not isinstance(fn, _FUNC) or fn.name not in posts:
                continue
            seg = "\n".join(lines[fn.lineno - 1:(fn.end_lineno or fn.lineno)])
            if '"ok": True' not in seg:
                continue
            # Без \b: в коде встречаются обёртки `_safe_execute`/`_safe_fetchrow`,
            # и пропустить их значит объявить ручку беспроверочной зря.
            writes = [m.start() for m in re.finditer(r"(execute|executemany)\(", seg)]
            if not writes:
                continue
            last = max(writes)
            if any(m.start() > last for m in re.finditer(
                    r"(fetchrow|fetchval|fetch)\(", seg)):
                continue
            if re.search(r"=\s*await\s+\w*\.?execute\(", seg) and re.search(
                    r'(UPDATE 1|DELETE 1|INSERT 0 1|endswith\(|rowcount)', seg):
                continue
            if fn.name in _ALLOWED:
                continue
            out.append(f"{p.name}:{fn.lineno} {fn.name}")
    return out


def test_novyh_tumblerov_bez_perechityvaniya_net():
    bad = _spots()
    assert not bad, (
        "ручка отвечает «ok» после записи, не перечитав состояние и не "
        "проверив число изменённых строк — экран покажет то, чего в базе может "
        "не быть:\n  " + "\n  ".join(bad))


def test_opis_tolko_sokrashchaetsya():
    assert len(_ALLOWED) <= 54, (
        "в описи стало больше мест: новая ручка без перечитывания — это долг")


def test_chetyre_tumblera_chitayut_bazu():
    for name, needle in (
        ("account_toggle", 'SELECT is_active FROM tg_accounts WHERE id=$1 AND owner_id=$2'),
        ("proxy_toggle_backup", "SELECT COALESCE(is_backup, FALSE) AS is_backup FROM user_proxies "),
        ("flow_active", "SELECT is_active FROM flow_definitions WHERE id=$1 AND owner_id=$2"),
        ("reopt_setting", "SELECT auto_reoptimize FROM visibility_alert_settings WHERE owner_id=$1"),
    ):
        fn = api_function(name)
        assert needle in fn, f"{name} не перечитывает сохранённое"
        assert "saved" in fn


def test_ischeznuvshaya_stroka_nazvana_a_ne_pokazana_sostoyaniem():
    assert "Аккаунт не найден — возможно, он удалён" in api_function("account_toggle")
    assert "Прокси не найден — возможно, он удалён" in api_function("proxy_toggle_backup")
    assert "Цепочка не найдена — возможно, она удалена" in api_function("flow_active")
    assert "Настройка не сохранилась — повторите" in api_function("reopt_setting")


def test_otvet_beret_znachenie_iz_perechitannoi_stroki():
    """Недостаточно перечитать — ответ обязан нести ИМЕННО это значение."""
    assert 'bool(saved["is_active"])' in api_function("account_toggle")
    assert 'bool(saved["is_backup"])' in api_function("proxy_toggle_backup")
    assert 'bool(saved["is_active"])' in api_function("flow_active")
    assert '"enabled": bool(saved)' in api_function("reopt_setting")
