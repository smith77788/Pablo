"""Пароль 2FA, который владелец сам положил рядом с аккаунтом в архиве.

ЗАЧЕМ. Автозащита флота заводит запасной ключ аккаунта (второй наш сеанс).
Если на аккаунте облачный пароль 2FA, без него второй сеанс не войдёт, а
достать пароль из самой сессии нельзя: в tdata и в строке сессии лежит только
ключ авторизации (auth_key + номер DC), облачного пароля Telegram там нет.
Но владельцы и продавцы аккаунтов кладут пароль текстом в папку аккаунта —
строкой вида «2fa: пароль» в .txt или в файле «2fa.txt». Импорт сам находит
эту строку и сохраняет пароль у ЭТОГО аккаунта (зашифрованным, как пароль,
введённый при входе), и запасной ключ дальше заводится без участия человека.

ГРАНИЦЫ.
- Смотрим только папку одного аккаунта и без вложенных папок: чужой пароль
  не может достаться соседнему аккаунту архива.
- Только маленькие текстовые файлы; бинарные файлы tdata пропускаются.
- Значение — секрет: функции его только возвращают, в лог не пишут.

Модуль ЧИСТЫЙ, кроме чтения файлов в `find_in_dir`.
"""
from __future__ import annotations

import os
import re

# «2fa», «2FA», «twofa», «two-fa», «two_fa», «2фа», с необязательным словом
# «пароль»/«password»/«pass» вокруг и в кавычках (строка из JSON).
_MARK = r"(?:пароль\s+|password\s+|pass\s+)?(?:2\s*fa|2\s*фа|two[\s_-]?fa)(?:\s+(?:пароль|password|pass))?"
_LINE = re.compile(
    r"""^\s*["']?""" + _MARK + r"""["']?\s*(?::|=|-|—|\s)\s*(.+?)\s*$""",
    re.IGNORECASE,
)
_STEM_IS_MARK = re.compile(r"^" + _MARK + r"$", re.IGNORECASE)
_EMPTY_WORDS = {"", "-", "—", "нет", "да", "no", "yes", "none", "null", "false", "true",
                "on", "off", "enabled", "disabled", "вкл", "выкл"}

_MAX_FILE = 64 * 1024
_MAX_FILES = 60
_TEXT_EXT = {"", ".txt", ".json", ".ini", ".cfg", ".conf", ".text", ".md", ".csv"}


def _clean(value: str) -> str | None:
    v = value.strip()
    # Хвост строки JSON: "2fa": "пароль",
    if v.endswith(","):
        v = v[:-1].rstrip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'`":
        v = v[1:-1]
    v = v.strip()
    if v.lower() in _EMPTY_WORDS or len(v) > 256 or any(c in v for c in "\r\n\x00"):
        return None
    return v


def find_in_text(text: str, *, file_stem: str = "") -> str | None:
    """Пароль из текста или None. Строка с меткой 2fa главнее.

    Файл, названный самой меткой («2fa.txt», «2FA»), с одной непустой строкой
    без метки — это и есть пароль.
    """
    if not text or "\x00" in text:
        return None
    lines = [ln for ln in text.splitlines() if ln.strip()]
    for ln in lines:
        m = _LINE.match(ln)
        if m:
            got = _clean(m.group(1))
            if got:
                return got
    if file_stem and _STEM_IS_MARK.match(file_stem.strip()) and len(lines) == 1:
        return _clean(lines[0])
    return None


def _decode(raw: bytes) -> str | None:
    if b"\x00" in raw:
        return None
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


def find_in_files(files: dict[str, bytes]) -> str | None:
    """Пароль из набора {имя файла: байты} одной папки аккаунта или None.

    Файл, названный меткой, смотрится первым, затем остальные по имени.
    """
    def _key(name: str):
        stem = os.path.splitext(os.path.basename(name))[0]
        return (0 if _STEM_IS_MARK.match(stem.strip()) else 1, name)

    for name in sorted(files, key=_key)[:_MAX_FILES]:
        base = os.path.basename(name)
        stem, ext = os.path.splitext(base)
        if ext.lower() not in _TEXT_EXT or base.startswith("._"):
            continue
        raw = files[name]
        if not raw or len(raw) > _MAX_FILE:
            continue
        text = _decode(raw)
        if text is None:
            continue
        got = find_in_text(text, file_stem=stem)
        if got:
            return got
    return None


def find_in_dir(path: str) -> str | None:
    """Пароль из файлов одной папки (без вложенных) или None. Не бросает."""
    files: dict[str, bytes] = {}
    try:
        names = sorted(os.listdir(path))
    except OSError:
        return None
    for base in names:
        full = os.path.join(path, base)
        try:
            if os.path.islink(full) or not os.path.isfile(full):
                continue
            ext = os.path.splitext(base)[1].lower()
            if ext not in _TEXT_EXT or os.path.getsize(full) > _MAX_FILE:
                continue
            with open(full, "rb") as fh:
                files[base] = fh.read(_MAX_FILE + 1)
        except OSError:
            continue
        if len(files) >= _MAX_FILES:
            break
    return find_in_files(files)


def account_dirs_for_tdata(root: str, extract_dir: str, all_roots: list[str]) -> list[str]:
    """Папки, где искать пароль аккаунта с папкой tdata `root`.

    Сама папка tdata и её родитель — если родитель внутри распакованного
    архива и в нём нет другой папки tdata (иначе файл рядом не понять, чей).
    """
    out = [root]
    parent = os.path.dirname(os.path.normpath(root))
    base = os.path.normpath(extract_dir)
    inside = parent == base or parent.startswith(base + os.sep)
    siblings = [r for r in all_roots
                if os.path.dirname(os.path.normpath(r)) == parent]
    if inside and len(siblings) == 1:
        out.insert(0, parent)
    return out


def find_for_tdata(root: str, extract_dir: str, all_roots: list[str]) -> str | None:
    for d in account_dirs_for_tdata(root, extract_dir, all_roots):
        got = find_in_dir(d)
        if got:
            return got
    return None
