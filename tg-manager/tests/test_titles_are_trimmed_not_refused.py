"""Длинное название обрезается до лимита Telegram, а не отклоняется.

Мастера создания каналов и групп и SEO-правка отвечали «Название от 1 до
128 символов. Попробуйте ещё раз» — человек переписывал то, что система
могла обрезать сама. Юзернейм канала с «@», заглавными или ссылкой t.me
приводится к виду Telegram (username_engine.normalize_username).
"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1] / "bot" / "handlers"


def _src(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_no_length_refusals_left():
    for f in ("channel_factory.py", "channel_ops.py", "group_factory.py", "seo.py"):
        src = _src(f)
        for gone in ("len(title) > 128", "len(prefix) > 100",
                     "Название от 1 до 128", "Название не более 128",
                     "Описание не более 255"):
            assert gone not in src, (f, gone)


def test_username_is_normalized():
    from services.username_engine import normalize_username

    assert "normalize_username as _nu" in _src("channel_factory.py")
    assert normalize_username("t.me/My_Channel".rsplit("/", 1)[-1]) == "my_channel"
    assert normalize_username("@My Channel") == "my_channel"
