"""Lossless, deterministic gzip for server-owned Mini App bundles."""
from __future__ import annotations

import ctypes
import gzip
import logging

log = logging.getLogger(__name__)
_LEVEL = 9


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


def _level(size: int, static_js: bool, *, full_html: bool = False) -> int:
    # The full fallback shares one off-loop compression per version. The
    # default lazy document keeps its existing cheaper first-open policy.
    if full_html:
        return 10
    # Medium scripts save enough bytes to justify the extra off-loop work.
    # Keep the existing ceiling, and leave HTML, CSS and lazy chunks alone.
    return 10 if static_js and 8 * 1024 <= size <= 120 * 1024 else _LEVEL


def compress(data: bytes, *, static_js: bool = False, full_html: bool = False) -> bytes:
    """Return RFC 1952 gzip, without modifying or interpreting the given bytes."""
    lib = _native
    if lib is not None:
        compressor = lib.libdeflate_alloc_compressor(_level(len(data), static_js, full_html=full_html))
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
