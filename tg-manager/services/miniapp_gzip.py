"""Lossless, deterministic gzip for server-owned Mini App bundles."""
from __future__ import annotations

import ctypes
import gzip
import logging
import os
import zlib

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
    # The full fallback shares one off-loop compression per version, then is
    # served from cache, so it takes libdeflate's densest level (12): ~0.45 s
    # of one-off CPU per version for ~0.5 KB less on every full download. The
    # default lazy document keeps its existing cheaper first-open policy.
    if full_html:
        return 12
    # Static scripts are compressed once per version, off the event loop, and
    # then served from cache, so every script takes the densest level. The old
    # 8-120 KB window left the largest screen (community_builder, ~150 KB) and
    # forty small ones at level 9: 2.1 KB more per full download for ~0.1 s of
    # one-off CPU in total. HTML, CSS and lazy chunks keep their levels.
    return 12 if static_js else _LEVEL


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


def _checked_sidecar(sidecar: str, data: bytes) -> bytes | None:
    """Accept only a single bounded gzip stream for precisely these bytes."""
    try:
        with open(sidecar, "rb") as f:
            packed = f.read(len(data) + 1)
        if 0 < len(packed) < len(data):
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
            plain = decoder.decompress(packed, len(data) + 1)
            if (decoder.eof and not decoder.unused_data and
                    not decoder.unconsumed_tail and plain == data):
                return packed
    except (OSError, zlib.error):
        pass
    return None


def full_page(root: str, data: bytes, *, stamped: bool) -> bytes:
    """Full HTML only; lazy HTML retains its existing encoder and cache."""
    name = "index.stamped.html.gz" if stamped else "index.html.gz"
    sidecar = os.path.join(root + "-packed", name)
    return _checked_sidecar(sidecar, data) or compress(data, full_html=True)


def static_asset(path: str, data: bytes) -> bytes:
    """Use a build-time gzip sidecar only for the exact current JS bytes.

    The image contains immutable, public assets. Never serve a sidecar for
    another version, a broken file, a concatenated stream, or an oversized
    expansion. Source-only/development deployments keep the native fallback.
    The caller already runs this work off the event loop.
    """
    if path.endswith(".js") and os.path.basename(os.path.dirname(path)) == "screens":
        # Keep precompressed representations OUTSIDE the publicly served
        # Mini App tree. FileResponse must never discover them implicitly.
        root = os.path.dirname(os.path.dirname(path))
        sidecar = os.path.join(root + "-packed", "screens", os.path.basename(path) + ".gz")
        packed = _checked_sidecar(sidecar, data)
        if packed is not None:
            return packed
    return compress(data, static_js=path.endswith(".js"))
