#!/usr/bin/env python3
"""Сгенерировать ключ данных (DEK), завернуть его через KMS и напечатать для окружения.

Запускается ОДИН раз при переходе на envelope-шифрование, после того как в
окружении настроен провайдер KMS (KMS_PROVIDER и его доступы — см.
services/kms_provider.py и docs/KMS_SETUP.md).

Что делает:
  1. Генерирует 32 случайных байта — новый ключ данных.
  2. Просит KMS завернуть его мастер-ключом (KEK), который наружу не выдаётся.
  3. Печатает строку `VAULT_WRAPPED_DEK=<base64>` — её нужно положить в
     окружение прода. Сам ключ данных НИГДЕ не печатается и не сохраняется:
     развернуть его сможет только KMS при старте приложения.

После установки переменной и рестарта приложение пишет новые секреты уже под
DEK, а старые (под TOKEN_ENCRYPTION_KEY) читает прежним ключом. Перешифровать
старое на DEK: python3 deploy/scripts/rotate_vault_key.py --apply

РОТАЦИЯ ключа данных: запустите скрипт снова — получите новый VAULT_WRAPPED_DEK.
Прежнее значение положите в VAULT_WRAPPED_DEK_PREVIOUS (через запятую, если их
несколько), рестартните, прогоните rotate_vault_key.py --apply, затем уберите
прежнее из VAULT_WRAPPED_DEK_PREVIOUS.

Использование:
  python3 deploy/scripts/kms_init_dek.py
"""
from __future__ import annotations

import base64
import os
import sys


def main() -> int:
    # Пути проекта: скрипт лежит в deploy/scripts, корень сервиса — на два выше.
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    from services import kms_provider

    if not kms_provider.is_configured():
        print("ERROR: KMS_PROVIDER не задан (или неизвестен). Настройте провайдер "
              "KMS в окружении — см. docs/KMS_SETUP.md.", file=sys.stderr)
        return 1
    try:
        provider = kms_provider.get_provider()
        dek = kms_provider.new_dek()
        wrapped = provider.wrap(dek)
        # Проверяем обратную операцию сразу: если KMS завернул, но развернуть не
        # может (неверные права decrypt), лучше узнать здесь, а не на старте прода.
        if provider.unwrap(wrapped) != dek:
            print("ERROR: KMS развернул ключ не тем, чем завернул — проверьте "
                  "права и ключ.", file=sys.stderr)
            return 2
    except kms_provider.KMSError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    finally:
        # Не держим сам ключ данных в памяти дольше необходимого.
        dek = b""  # noqa: F841

    print(f"VAULT_WRAPPED_DEK={base64.b64encode(wrapped).decode()}")
    print(f"# провайдер: {provider.provider_id}. Положите строку выше в окружение "
          "прода и перезапустите.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
