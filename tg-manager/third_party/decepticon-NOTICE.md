# Источник проверки самохостинг-модели (Ollama/llama.cpp)

Decepticon: https://github.com/BitterSecurity/Decepticon/tree/39dea04949ec9016cb6cc844dfae36e1689861f2

Файл `third_party/decepticon/ollama_probe.py` — адаптация `config/ollama_probe.py`
этого коммита (версия 2.2.2). Взята логика проверки доступности локального
LLM-эндпоинта: `GET /api/tags` (доступность, с явными подсказками про петлю
loopback из контейнера, «connection refused» при привязке только к 127.0.0.1,
DNS и таймаут) и `POST /api/show` (модель действительно загружена на хосте, плюс
признак возможности `tools`). Инфраструктурная диагностика, без каких-либо
наступательных функций.

Что изменено относительно оригинала:
- добавлено поле `code` в `ProbeResult`, чтобы вызывающий сам формировал текст
  (Infragram показывает владельцу русские строки, английские наружу не идут);
- убрана диагностика, специфичная для WSL2 и docker-compose Decepticon
  (Infragram работает в Linux-контейнере Railway), и убран модуль `os` —
  зависимостей, кроме стандартной библиотеки, у файла нет;
- возможность `tools` теперь сообщается, а не требуется: самохостинг-модель в
  Infragram используется для обычного чата, поэтому её отсутствие не считается
  сбоем;
- убраны формулировки, относящиеся к агентам Decepticon.

Русская обёртка `services/ollama_probe.py` и подключение к статусу провайдеров —
код Infragram, не копируется из Decepticon.

## Decepticon — Apache License 2.0

Copyright 2025 BitterSecurity

Полный текст лицензии: `third_party/decepticon/LICENSE`.

Licensed under the Apache License, Version 2.0 (the "License"); you may not use
this file except in compliance with the License. You may obtain a copy of the
License at http://www.apache.org/licenses/LICENSE-2.0 . Unless required by
applicable law or agreed to in writing, software distributed under the License
is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
KIND, either express or implied. See the License for the specific language
governing permissions and limitations under the License.
