"""Lossless, deterministic gzip for server-owned Mini App bundles."""
from __future__ import annotations

import ctypes
import gzip
import hashlib
import io
import logging
from pathlib import Path
import zlib

log = logging.getLogger(__name__)
_LEVEL = 9
_DENSE_LEVEL = 10
_ARTIFACT_DIR = Path(__file__).with_name("_miniapp_gzip_assets")
_DENSE_ASSETS = frozenset({"screens/va_admin.js", "screens/sales_manager.js"})


def _load_native():
    try:
        lib = ctypes.CDLL("libdeflate.so.0")
        lib.libdeflate_alloc_compressor.argtypes = [ctypes.c_int]
        lib.libdeflate_alloc_compressor.restype = ctypes.c_void_p
        lib.libdeflate_gzip_compress_bound.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        lib.libdeflate_gzip_compress_bound.restype = ctypes.c_size_t
        lib.libdeflate_gzip_compress.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t,
        ]
        lib.libdeflate_gzip_compress.restype = ctypes.c_size_t
        lib.libdeflate_free_compressor.argtypes = [ctypes.c_void_p]
        lib.libdeflate_free_compressor.restype = None
        return lib
    except (OSError, AttributeError) as exc:
        log.info("Mini App gzip: native encoder unavailable (%s)", type(exc).__name__)
        return None


_native = _load_native()


def using_native() -> bool:
    return _native is not None


def compress(data: bytes, *, level: int = _LEVEL) -> bytes:
    """Return RFC 1952 gzip, without modifying or interpreting the given bytes."""
    lib = _native
    if lib is not None:
        compressor = lib.libdeflate_alloc_compressor(level)
        if compressor:
            try:
                capacity = lib.libdeflate_gzip_compress_bound(compressor, len(data))
                out = ctypes.create_string_buffer(capacity)
                written = lib.libdeflate_gzip_compress(compressor, data, len(data), out, capacity)
                if 0 < written <= capacity:
                    return ctypes.string_at(out, written)
            finally:
                lib.libdeflate_free_compressor(compressor)
    # Non-Linux/dev environments and native refusal still serve the same bytes.
    return gzip.compress(data, compresslevel=6, mtime=0)

def _artifact(directory: Path, rel: str, data: bytes) -> Path:
    return directory / f"{Path(rel).name}-{hashlib.sha256(data).hexdigest()}.gz"


def compress_asset(data: bytes, rel: str) -> bytes:
    """Use a matching build artifact or the normal request-time encoder."""
    if rel in _DENSE_ASSETS:
        try:
            path = _artifact(_ARTIFACT_DIR, rel, data)
            with path.open("rb") as file:
                packed = file.read(len(data) + 1)
            if len(packed) <= len(data):
                with gzip.GzipFile(fileobj=io.BytesIO(packed)) as gz:
                    if gz.read(len(data) + 1) == data:
                        return packed
        except (OSError, EOFError, zlib.error):
            # Missing, stale or damaged image artifact: same serving path as
            # all other assets; never raise compression effort on a request.
            pass
    return compress(data)


def prepare_assets(static_dir: Path, destination: Path) -> None:
    """Image build step; never invoked during a request or worker startup."""
    from services import miniapp_minify as mm

    if not using_native():
        raise RuntimeError("native gzip required to prepare Mini App assets")
    destination.mkdir(parents=True, exist_ok=True)
    for rel in sorted(_DENSE_ASSETS):
        src = static_dir / rel
        data = mm.safe(mm.strip_js, src.read_bytes().decode("utf-8"), src.name).encode("utf-8")
        packed = min((compress(data), compress(data, level=_DENSE_LEVEL)), key=len)
        if gzip.decompress(packed) != data:
            raise RuntimeError("Mini App gzip build artifact is not lossless")
        _artifact(destination, rel, data).write_bytes(packed)


if __name__ == "__main__":
    prepare_assets(Path("mini_app"), _ARTIFACT_DIR)
