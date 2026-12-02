"""Serve camera-driven map tiles built by scripts/build_district1.py.

The viewer proxies ``/api`` to this process. A map tile is a 3 by 3 block of
slippy tiles and carries streets, land use, and water. A building tile is one
slippy tile of footprints and trees. The map query is the one that should
return first. Both are cached under ``.cache/tiles/v5``. The Global Building
Atlas is not queried here.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.build_district1 import build_detail_document, build_map_document

HOST = "127.0.0.1"
PORT = 8765
TILE_ZOOM_MIN = 14
TILE_ZOOM_MAX = 16
CACHE_DIR = ROOT / ".cache" / "tiles" / "v5"
TILE_PATH = re.compile(r"^/api/tiles/(\d+)/(\d+)/(\d+)\.json$")
MAP_PATH = re.compile(r"^/api/map/(\d+)/(\d+)/(\d+)\.json$")
# One map tile covers this many slippy tiles on each side (3 x 3 = 9).
MAP_SPAN = 3
NEIGHBORHOOD_RADIUS = 1

_TILE_LOCKS_GUARD = threading.Lock()
_MAP_FLIGHTS: dict[tuple[int, int, int], threading.Event] = {}
_DETAIL_FLIGHTS: dict[tuple[int, int, int], threading.Event] = {}
# The map keeps its own Overpass slot, so a building query cannot delay it.
_MAP_SLOTS = threading.BoundedSemaphore(1)
_DETAIL_SLOTS = threading.BoundedSemaphore(1)


def tile_to_bbox(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    """Web Mercator tile as (min lon, min lat, max lon, max lat)."""
    if z < 0:
        raise ValueError(f"zoom must be positive, got {z}")
    n = 2**z
    if not (0 <= x < n and 0 <= y < n):
        raise ValueError(f"tile {z}/{x}/{y} is outside the map")

    def longitude(column: int) -> float:
        return column / n * 360.0 - 180.0

    def latitude(row: int) -> float:
        mercator = math.pi * (1.0 - 2.0 * row / n)
        return math.degrees(math.atan(math.sinh(mercator)))

    west = longitude(x)
    east = longitude(x + 1)
    north = latitude(y)
    south = latitude(y + 1)
    return (west, south, east, north)


def tile_zoom_allowed(z: int) -> bool:
    """True for the zooms the viewer is allowed to request."""
    return TILE_ZOOM_MIN <= z <= TILE_ZOOM_MAX


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    temporary.write_bytes(payload)
    os.replace(temporary, path)


def map_cache_path(z: int, mx: int, my: int) -> Path:
    """JSON path for one 3 by 3 map tile."""
    return CACHE_DIR / "map" / str(z) / str(mx) / f"{my}.json"


def detail_cache_path(z: int, x: int, y: int) -> Path:
    """JSON path for one building tile."""
    return CACHE_DIR / "detail" / str(z) / str(x) / f"{y}.json"


def map_tile_bounds(z: int, mx: int, my: int, span: int = MAP_SPAN) -> tuple[float, float, float, float]:
    """Lon/lat box of map tile ``(mx, my)``. It covers ``span`` by ``span`` slippy tiles."""
    if z < 0:
        raise ValueError(f"zoom must be positive, got {z}")
    n = 2**z
    x0 = mx * span
    y0 = my * span
    if x0 < 0 or y0 < 0 or x0 >= n or y0 >= n:
        raise ValueError(f"map tile {z}/{mx}/{my} is outside the map")
    x1 = min(x0 + span, n) - 1
    y1 = min(y0 + span, n) - 1
    west, _south, _east, north = tile_to_bbox(z, x0, y0)
    _west, south, east, _north = tile_to_bbox(z, x1, y1)
    return (west, south, east, north)


def neighborhood_tiles(z: int, x: int, y: int, radius: int = NEIGHBORHOOD_RADIUS) -> list[tuple[int, int, int]]:
    """Slippy tiles within ``radius`` of ``(x, y)``, centre first."""
    n = 2**z
    tiles = []
    for dy in range(-radius, radius + 1):
        row = y + dy
        if row < 0 or row >= n:
            continue
        for dx in range(-radius, radius + 1):
            column = (x + dx) % n
            tiles.append((z, column, row, max(abs(dx), abs(dy))))
    tiles.sort(key=lambda item: (item[3], item[2], item[1]))
    return [(tz, tx, ty) for tz, tx, ty, _rank in tiles]


def _claim(flights: dict[tuple[int, int, int], threading.Event], key: tuple[int, int, int]):
    """Reserve ``key``, or return the event already waiting on it."""
    with _TILE_LOCKS_GUARD:
        existing = flights.get(key)
        if existing is not None:
            return False, existing
        event = threading.Event()
        flights[key] = event
        return True, event


def _release(flights: dict[tuple[int, int, int], threading.Event], key, event: threading.Event) -> None:
    with _TILE_LOCKS_GUARD:
        if flights.get(key) is event:
            flights.pop(key, None)
    event.set()


def _write_json(path: Path, document: dict) -> bytes:
    body = (json.dumps(document) + "\n").encode("utf-8")
    _atomic_write(path, body)
    return body


def _ensure(path: Path, key: tuple[int, int, int], flights, slots, build) -> Path:
    """Return ``path``, running ``build`` once when it is missing."""
    if path.exists():
        return path
    owner, event = _claim(flights, key)
    if not owner:
        event.wait(timeout=300)
        if not path.exists():
            raise RuntimeError(f"tile {key[0]}/{key[1]}/{key[2]} was not cached")
        return path
    try:
        with slots:
            if not path.exists():
                build()
    finally:
        _release(flights, key, event)
    if not path.exists():
        raise RuntimeError(f"tile {key[0]}/{key[1]}/{key[2]} was not cached")
    return path


def ensure_map(z: int, mx: int, my: int) -> Path:
    """Return the map JSON, querying streets and water on a cache miss."""
    path = map_cache_path(z, mx, my)

    def build() -> None:
        document = build_map_document(map_tile_bounds(z, mx, my))
        body = _write_json(path, document)
        print(
            f"Cached map {z}/{mx}/{my}: {document['street_count']} streets, {len(body)} bytes",
            flush=True,
        )

    return _ensure(path, (z, mx, my), _MAP_FLIGHTS, _MAP_SLOTS, build)


def ensure_detail(z: int, x: int, y: int) -> Path:
    """Return the building JSON, querying footprints and trees on a cache miss."""
    path = detail_cache_path(z, x, y)

    def build() -> None:
        document = build_detail_document(tile_to_bbox(z, x, y))
        body = _write_json(path, document)
        print(
            f"Cached buildings {z}/{x}/{y}: "
            f"{document['building_count']} buildings, {document['tree_count']} trees, {len(body)} bytes",
            flush=True,
        )

    return _ensure(path, (z, x, y), _DETAIL_FLIGHTS, _DETAIL_SLOTS, build)


class TileHandler(BaseHTTPRequestHandler):
    """GET /api/health, GET /api/map/{z}/{x}/{y}.json, and GET /api/tiles/{z}/{x}/{y}.json."""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        if args and str(args[0]).startswith("GET /api/health"):
            return
        super().log_message(fmt, *args)

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"), "application/json")

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/health":
            self._send_json(200, {"ok": True})
            return
        map_match = MAP_PATH.fullmatch(path)
        detail_match = TILE_PATH.fullmatch(path)
        match = map_match or detail_match
        if match is None:
            self._send_json(404, {"error": "not found"})
            return
        z, x, y = (int(match.group(index)) for index in range(1, 4))
        if not tile_zoom_allowed(z):
            self._send_json(400, {"error": f"zoom must be {TILE_ZOOM_MIN}..{TILE_ZOOM_MAX}"})
            return
        try:
            if map_match is not None:
                map_tile_bounds(z, x, y)
            else:
                tile_to_bbox(z, x, y)
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        try:
            json_path = ensure_map(z, x, y) if map_match is not None else ensure_detail(z, x, y)
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})
            return
        self._send(200, json_path.read_bytes(), "application/json")


def main() -> int:
    server = ThreadingHTTPServer((HOST, PORT), TileHandler)
    print(f"Tile server http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
