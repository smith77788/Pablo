"""Bounded public VA illustration catalog. No private prompt or external transport."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import re
import time
from dataclasses import dataclass

W, H = 960, 540
MAX_JSON = 32768
MAX_SHAPES = 64
MAX_POINTS = 16
TOPICS = {
    "infrastructure": "An isometric server cabinet connected to three luminous network nodes. Deep indigo, cyan, lavender.",
    "analytics": "A large display with ascending bars and a dynamic line chart, magnifier, and subtle data grid. Indigo, mint, teal.",
    "knowledge": "An open book with a glowing desk lamp and floating paper shapes. Deep navy, warm amber, ivory.",
    "community": "Three stylized human figures around a circular discussion table, overlapping speech bubbles. Plum, coral, peach.",
}
ALIASES = {
    "infrastructure": ("network", "server", "infrastructure", "сеть", "сети", "сервер", "серверы", "инфраструктура"),
    "analytics": ("analytics", "report", "metrics", "dashboard", "аналитика", "метрики", "отчёт", "график"),
    "knowledge": ("knowledge", "guide", "tutorial", "learning", "знания", "обучение", "руководство", "гайд"),
    "community": ("community", "discussion", "collaboration", "team", "сообщество", "обсуждение", "команда"),
}
SYSTEM = (
    "Generate one public vector illustration catalog, not individual posts. JSON only. "
    "Output exactly {version:1,scenes:{<topic>:{background:'#RRGGBB',shapes:[...]}}}. "
    "Each scene has fixed 960x540 canvas, 8 to 64 layered shapes, no text, symbols, logos, "
    "external assets, URLs, SVG, HTML, JS, arbitrary keys or metadata. Colors six-digit hex. "
    "rect and ellipse: {kind,box:[x0,y0,x1,y1],fill}; polygon: {kind,points:[[x,y],...],fill}; "
    "line: {kind,points:[[x,y],...],fill,width}; width 1-24; 2 to 16 points, integer in canvas. "
    "Create meaningful polished editorial artwork, a clearly distinct subject for each topic, "
    "balanced lighting and negative space. No generic abstract card."
)
PUBLIC_BATCH = "\n".join(f"{key}: {value}" for key, value in TOPICS.items())
FREE_ID = re.compile(r"~?[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+:free\Z")
HEX = re.compile(r"#[0-9a-fA-F]{6}\Z")

class InvalidScene(ValueError):
    pass


def _pairs(pairs):
    d = {}
    for k,v in pairs:
        if k in d:
            raise InvalidScene("duplicate key")
        d[k] = v
    return d


def _integer(x, lo, hi):
    return type(x) is int and lo <= x <= hi


def _color(x):
    return type(x) is str and HEX.fullmatch(x) is not None


def _point(p):
    return type(p) is list and len(p) == 2 and _integer(p[0], 0, W-1) and _integer(p[1], 0, H-1)


def _shape(s):
    if type(s) is not dict or type(s.get("kind")) is not str or not _color(s.get("fill")):
        return False
    k = s["kind"]
    if k in ("rect","ellipse"):
        b = s.get("box")
        return (set(s) == {"kind","box","fill"} and type(b) is list and len(b) == 4
                and _point(b[:2]) and _point(b[2:]) and b[2] > b[0] and b[3] > b[1])
    if k not in ("polygon","line"):
        return False
    p = s.get("points")
    if type(p) is not list or not (3 if k == "polygon" else 2) <= len(p) <= MAX_POINTS or not all(_point(x) for x in p):
        return False
    if k == "line":
        return set(s) == {"kind","points","fill","width"} and _integer(s.get("width"),1,24) and len({tuple(x) for x in p}) > 1
    area = sum(p[i][0]*p[(i+1)%len(p)][1] - p[(i+1)%len(p)][0]*p[i][1] for i in range(len(p)))
    return set(s) == {"kind","points","fill"} and area != 0


def parse_batch(raw):
    if type(raw) is not str or len(raw) > MAX_JSON or len(raw.encode("utf-8",errors="replace")) > MAX_JSON:
        raise InvalidScene("bounded JSON required")
    try:
        d = json.loads(raw, object_pairs_hook=_pairs, parse_constant=lambda _: (_ for _ in ()).throw(InvalidScene("nonfinite")))
    except (ValueError, RecursionError, UnicodeError):
        raise InvalidScene("invalid catalog") from None
    if type(d) is not dict or set(d) != {"version","scenes"} or type(d["version"]) is not int or d["version"] != 1:
        raise InvalidScene("catalog version or keys")
    scenes = d["scenes"]
    if type(scenes) is not dict or set(scenes) != set(TOPICS):
        raise InvalidScene("public topics must match")
    for scene in scenes.values():
        if (type(scene) is not dict or set(scene) != {"background","shapes"} or not _color(scene["background"])
                or type(scene["shapes"]) is not list or not 8 <= len(scene["shapes"]) <= MAX_SHAPES
                or not all(_shape(s) for s in scene["shapes"])):
            raise InvalidScene("invalid bounded scene")
    return scenes


def render_scene(scene):
    # Only called after parse_batch. Fixed canvas + supersampling, no file/URL/font loading.
    from PIL import Image, ImageDraw
    scale = 2
    im = Image.new("RGB", (W*scale,H*scale), scene["background"])
    d = ImageDraw.Draw(im)
    for s in scene["shapes"]:
        k = s["kind"]
        if k in ("rect","ellipse"):
            getattr(d,"rectangle" if k=="rect" else "ellipse")(tuple(v*scale for v in s["box"]),fill=s["fill"])
        else:
            pts = [tuple(v*scale for v in p) for p in s["points"]]
            if k=="line":
                d.line(pts,fill=s["fill"],width=s["width"]*scale,joint="curve")
            else:
                d.polygon(pts,fill=s["fill"])
    im = im.resize((W,H),Image.Resampling.LANCZOS)
    out = io.BytesIO()
    im.save(out,format="PNG",optimize=True)
    return out.getvalue()


@dataclass(frozen=True)
class Choice:
    kind: str
    topic: str | None = None


def select_local(text, *, pillar="", approved_photo=False, approved_reference=False,
                 select_media=True, caption_fits=True, cache_ready=False):
    # Caller already verifies ownership and authorization/caption rules on actual photos.
    # No draft-derived token enters build_public_catalog or any provider call.
    if approved_photo:
        return Choice("approved_photo" if caption_fits else "blocked_photo_caption")
    if not select_media or not caption_fits:
        return Choice("none")
    if approved_reference:
        return Choice("approved_reference")
    if not cache_ready or type(text) is not str or type(pillar) is not str or len(text.strip()) < 20:
        return Choice("none")
    words = set(re.findall(r"[^\W_]+", (text[:4000]+" "+pillar[:200]).casefold(), flags=re.UNICODE))
    if words & {"опрос","цитата","poll","quote"}:
        return Choice("none")
    scored = [(len(words.intersection(aliases)),key) for key,aliases in ALIASES.items()]
    scored.sort(reverse=True)
    if scored[0][0] < 2 or scored[0][0] == scored[1][0]:
        return Choice("none")
    return Choice("catalog",scored[0][1])

# Two bounded global rows: a durable 24h attempt lease and the successful catalogue.
CLAIM_KEY = "va_public_illustrations_v1_attempt"
CACHE_KEY = "va_public_illustrations_v1"
TOKEN = re.compile(r"v1:([0-9a-f]{64}):([a-z]+)\Z")
log = logging.getLogger(__name__)
_RENDER_RECEIPT_INTERVAL_S = 300.0
_render_receipt_at: float | None = None


def _receipt(event: str, scene_count: int) -> None:
    """A receipt cannot fail or change the already completed work."""
    try:
        log.info("%s version=1 scene_count=%d", event, scene_count)
    except Exception:
        return


def normalize(raw):
    scenes = parse_batch(raw)
    return json.dumps({"version": 1, "scenes": scenes}, sort_keys=True, separators=(",", ":"))


async def _load(pool):
    raw = await pool.fetchval("SELECT value FROM platform_settings WHERE key=$1 "
                              "AND updated_at > clock_timestamp() - interval '7 days'", CACHE_KEY)
    if raw:
        try:
            return normalize(raw)
        except InvalidScene:
            return None
    return None


async def refresh_due(pool):
    """A global claim BEFORE any model call, independent of draft/owner selection."""
    if not await pool.fetchval("SELECT EXISTS(SELECT 1 FROM va_channel_admin WHERE enabled)"):
        return False
    claim = await pool.fetchval(
        "INSERT INTO platform_settings(key,value,updated_at) VALUES($1,'',clock_timestamp()) "
        "ON CONFLICT(key) DO UPDATE SET updated_at=clock_timestamp() "
        "WHERE platform_settings.updated_at <= clock_timestamp() - interval '24 hours' "
        "RETURNING updated_at", CLAIM_KEY)
    if claim is None:
        return False
    from services import va_image
    try:
        raw = await asyncio.wait_for(va_image.decide_illustration(), timeout=30)
        normalized = normalize(raw)
        if len(normalized.encode("utf-8")) > MAX_JSON:
            return False
        result = await pool.execute(
            "INSERT INTO platform_settings(key,value,updated_at) "
            "SELECT $1,$2,clock_timestamp() WHERE EXISTS "
            "(SELECT 1 FROM platform_settings WHERE key=$3 AND updated_at=$4) "
            "ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=EXCLUDED.updated_at",
            CACHE_KEY, normalized, CLAIM_KEY, claim)
        if result == "INSERT 0 1":
            _receipt("va_public_catalog_refresh_committed", len(TOPICS))
            return True
        return False
    except (InvalidScene, RuntimeError, TimeoutError, OSError, ValueError):
        return False


async def token_for(pool, topic):
    if topic not in TOPICS:
        return None
    raw = await _load(pool)
    if raw is None:
        return None
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"v1:{digest}:{topic}"


async def resolve_bytes(pool, token):
    """Resolve fixed public scene only; stale/malformed receipt is not an image."""
    if type(token) is not str or len(token) > 100:
        return None
    found = TOKEN.fullmatch(token)
    if not found or found[2] not in TOPICS:
        return None
    raw = await _load(pool)
    if raw is None or hashlib.sha256(raw.encode("utf-8")).hexdigest() != found[1]:
        return None
    scene = parse_batch(raw)[found[2]]
    data = await asyncio.to_thread(render_scene, scene)
    if data:
        # First successful render, then at most one aggregate per five minutes/process.
        # This is a local render receipt, not delivery or publication.
        global _render_receipt_at
        now = time.monotonic()
        if _render_receipt_at is None or now - _render_receipt_at >= _RENDER_RECEIPT_INTERVAL_S:
            _render_receipt_at = now
            _receipt("va_public_catalog_rendered", 1)
    return data
