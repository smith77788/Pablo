"""Звук вложения → моно PCM 16 кГц (f32 little-endian) для локального распознавания.

Запускается ОТДЕЛЬНЫМ процессом из services/local_stt.py (``python -I stt_decode.py``):
вложение прислал чужой человек, его разбирает ffmpeg внутри PyAV, и если кривой файл
уронит декодер, упадёт этот процесс, а не бот. Сеть не нужна и не используется:
байты приходят в stdin, PCM уходит в stdout. Ничего, кроме av и стандартной библиотеки,
не импортируется, поэтому файл работает и с ``-I`` (без путей проекта).

Коды выхода: 0 — готово, 3 — формат не принимаем, 4 — звук длиннее предела,
5 — файл не разобрался.
"""
from __future__ import annotations

import io
import sys

RATE = 16_000
# Контейнеры, в которых Telegram присылает голосовые, кружки и аудиофайлы. Остальное
# не разбираем: каждый лишний демультиплексор — лишняя поверхность для чужого файла.
FORMATS = frozenset({"ogg", "mp3", "mov,mp4,m4a,3gp,3g2,mj2", "wav", "flac", "matroska,webm", "aac"})


def decode(data: bytes, max_seconds: float) -> bytes:
    """PCM всего звука. ValueError("format"/"long") — отказ по правилам выше."""
    import av

    limit = int(max_seconds * RATE) * 4
    out = bytearray()
    with av.open(io.BytesIO(data), mode="r") as box:
        if box.format.name not in FORMATS:
            raise ValueError("format")
        stream = next((s for s in box.streams if s.type == "audio"), None)
        if stream is None:
            raise ValueError("format")
        resampler = av.AudioResampler(format="flt", layout="mono", rate=RATE)

        def take(frames) -> None:
            for frame in frames:
                out.extend(bytes(frame.planes[0])[: frame.samples * 4])
            if len(out) > limit:
                raise ValueError("long")

        for frame in box.decode(stream):
            take(resampler.resample(frame))
        take(resampler.resample(None))
    return bytes(out)


def main(argv: list[str]) -> int:
    max_seconds = float(argv[1]) if len(argv) > 1 else 600.0
    data = sys.stdin.buffer.read()
    try:
        pcm = decode(data, max_seconds)
    except ValueError as e:
        return 4 if str(e) == "long" else 3
    except Exception:
        return 5
    sys.stdout.buffer.write(pcm)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
