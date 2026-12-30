# Звук для проверки локального распознавания

`librivox_en.ogg` — 7 секунд английской речи (LibriVox, «Sense and Sensibility», глава 1,
общественное достояние), взятые из тестовых данных pocketsphinx и пережатые в ogg/opus 16 кбит/с,
как присылает голосовые Telegram. Сказано: «and mister john dashwood had then leisure to consider
how much there might be prudently in his power to do for them».

Нужен тестам `tests/test_local_stt.py` и проверке образа в `Dockerfile` (этап распознавания).
