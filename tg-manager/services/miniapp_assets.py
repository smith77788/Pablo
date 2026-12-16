"""Версии файлов мини-аппа в ссылках: повторное открытие без сети.

Замер 08.11.2026 (Chromium, процессор ×4, мобильная сеть 150 мс): повторное
открытие мини-аппа занимало 3,8 с и 45 запросов. Все файлы отдавались с
`Cache-Control: no-cache`, то есть браузер на КАЖДОМ открытии переспрашивал
сервер про index.html и ещё 36 скриптов и стилей — по запросу на файл, и
каждый стоил задержку сети, даже когда ответом было пустое 304.

Решение — версия в адресе: страница ссылается на `screens/x.js?v=<версия>`,
где версия — отпечаток содержимого файла (см. `version_token`).
Ответ на адрес с ТЕКУЩЕЙ версией кэшируется навсегда (`immutable`):
изменится файл — изменится и версия в ссылке, и браузер пойдёт по новому
адресу. index.html по-прежнему перепроверяется каждый раз, и его ETag
включает версии всех файлов, на которые он ссылается: иначе после деплоя,
поменявшего только скрипт экрана, браузер получил бы 304 на старую страницу
со старыми ссылками и навсегда застрял на прошлой версии экрана.
"""
from __future__ import annotations

import functools
import hashlib
import os
import re

# Свои относительные ссылки на скрипты и стили: src="screens/x.js",
# href="ui_kit.css". Абсолютные (http://, //, /) и уже версионированные не
# трогаем.
_REF = re.compile(
    r'(?P<attr>\b(?:src|href))="(?P<path>(?![a-z]+:|/)[A-Za-z0-9_\-/.]+\.(?:js|css))"')

IMMUTABLE = "public, max-age=31536000, immutable"


def asset_refs(html: str) -> list[str]:
    """Относительные пути скриптов и стилей, на которые ссылается страница."""
    seen: list[str] = []
    for m in _REF.finditer(html):
        p = m.group("path")
        if p not in seen:
            seen.append(p)
    return seen


# Версия по СОДЕРЖИМОМУ, а не по времени изменения (16.12.2026).
#
# Раньше версией был отпечаток mtime и размера. Но образ собирается заново на
# каждый деплой (Dockerfile: `COPY . .` из свежего снимка репозитория), и
# время изменения у ВСЕХ файлов становится временем сборки — даже когда деплой
# правил только сервер. Итог: после каждого серверного деплоя у страницы новый
# ETag, у стилей новый `?v=`, и каждый человек заново качает страницу
# (~177 КБ gzip) и стили, хотя ни один байт интерфейса не изменился. Деплоев
# десятки в день, и почти все — серверные.
#
# Теперь версия — первые 16 знаков SHA-256 содержимого. Считается один раз на
# состояние файла: ключ кэша — (путь, mtime в нс, размер, inode), то есть на
# каждом открытии страницы остаётся один `stat`, как и было.
_TOKENS: dict[str, tuple[tuple[int, int, int], str]] = {}


def content_digest(data: bytes) -> str:
    """Отпечаток содержимого для версий и ETag."""
    return hashlib.sha256(data).hexdigest()[:16]


def version_token(full_path: str) -> str | None:
    """Версия файла: отпечаток его содержимого (None — файла нет)."""
    try:
        st = os.stat(full_path)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size, st.st_ino)
    hit = _TOKENS.get(full_path)
    if hit and hit[0] == key:
        return hit[1]
    try:
        with open(full_path, "rb") as f:
            tok = content_digest(f.read())
    except OSError:
        return None
    _TOKENS[full_path] = (key, tok)
    return tok


@functools.lru_cache(maxsize=2048)
def resolve(static_root: str, rel: str) -> str | None:
    """Путь файла внутри mini_app/ или None (выход наружу через «../» — None).

    Запоминается: страница сверяет версии ВСЕХ своих скриптов (~90) на каждом
    открытии, и `realpath` — это lstat на каждый компонент пути, то есть сотни
    системных вызовов на цикле событий. Каждый вызов отпускает GIL, и пока
    рядом в потоке идёт тяжёлая работа (нарезка страницы после выкладки), он
    ждёт его обратно до 5 мс: замер 07.12.2026 — открытие страницы держало
    цикл больше секунды. Каталог мини-аппа внутри образа не меняется, а
    `version_token` по-прежнему делает `stat` и видит новую версию файла.
    """
    root = os.path.realpath(static_root)
    full = os.path.realpath(os.path.join(root, rel))
    if not full.startswith(root + os.sep):
        return None
    return full


def versions_for(static_root: str, html: str) -> dict[str, str]:
    """{относительный путь: версия} для всех существующих ссылок страницы."""
    out: dict[str, str] = {}
    for rel in asset_refs(html):
        full = resolve(static_root, rel)
        tok = version_token(full) if full else None
        if tok:
            out[rel] = tok
    return out


def stamp_versions(html: str, versions: dict[str, str]) -> str:
    """Дописать `?v=<версия>` к ссылкам на известные файлы."""
    def _sub(m: re.Match) -> str:
        p = m.group("path")
        v = versions.get(p)
        if not v:
            return m.group(0)
        return f'{m.group("attr")}="{p}?v={v}"'
    return _REF.sub(_sub, html)


def page_etag(index_key, versions: dict[str, str]) -> str:
    """ETag страницы: сама страница (отпечаток её содержимого) + версии всех
    её файлов."""
    h = hashlib.sha1(repr((index_key, sorted(versions.items()))).encode(), usedforsecurity=False).hexdigest()[:16]
    return f'W/"{h}"'
