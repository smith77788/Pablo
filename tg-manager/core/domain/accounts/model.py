"""Словарь домена аккаунтов: значения, которые пишет экран и читает база."""
from __future__ import annotations

# Стадии жизненного цикла аккаунта (колонка tg_accounts.stage). Один список
# для ручек мини-аппа (`services.mini_app_api.ACCOUNT_STAGES` — тот же объект)
# и для команд домена.
ACCOUNT_STAGES = frozenset({"new", "warming", "ready", "in_work", "resting", "frozen", "reserve"})

NOTE_MAX = 500
CLUSTER_MAX = 64
LABEL_MAX = 128
STAGE_MAX = 20
