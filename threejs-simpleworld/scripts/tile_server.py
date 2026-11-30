"""Serve camera-driven 3D tiles built by scripts/build_district1.py.

The viewer proxies ``/api`` to this process. A tile is built once, then read
from ``.cache/tiles/v3``. Two Overpass downloads may run at a time.
``v3`` tiles store buildings only in the GLB. Streets, water, and trees are
in the JSON, so an older cache entry is not reused.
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

from scripts.build_district1 import build_tile_bundle

HOST = "127.0.0.1"
PORT = 8765
TILE_ZOOM_MIN = 14
TILE_ZOOM_MAX = 16
CACHE_DIR = ROOT / ".cache" / "tiles" / "v3"
TILE_PATH = re.compile(r"^/api/tiles/(\d+)/(\d+)/(\d+)\.(glb|json)$")

_TILE_LOCKS_GUARD = threading.Lock()
_TILE_LOCKS: dict[tuple[int, int, int], threading.Lock] = {}
_OVERPASS_SLOTS = threading.BoundedSemaphore(2)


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


def _tile_lock(key: tuple[int, int, int]) -> threading.Lock:
    with _TILE_LOCKS_GUARD:
        lock = _TILE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _TILE_LOCKS[key] = lock
        return lock


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    temporary.write_bytes(payload)
    os.replace(temporary, path)


def cached_tile_paths(z: int, x: int, y: int) -> tuple[Path, Path]:
    """GLB and JSON paths for one tile."""
    directory = CACHE_DIR / str(z) / str(x)
    return directory / f"{y}.glb", directory / f"{y}.json"


def ensure_tile(z: int, x: int, y: int) -> tuple[Path, Path]:
    """Build a tile when it is not already on disk. Concurrent callers share one build."""
    glb_path, json_path = cached_tile_paths(z, x, y)
    if glb_path.exists() and json_path.exists():
        return glb_path, json_path
    with _tile_lock((z, x, y)):
        if glb_path.exists() and json_path.exists():
            return glb_path, json_path
        print(f"Building tile {z}/{x}/{y}…", flush=True)
        with _OVERPASS_SLOTS:
            glb, meta = build_tile_bundle(tile_to_bbox(z, x, y))
        _atomic_write(glb_path, glb)
        _atomic_write(json_path, (json.dumps(meta) + "\n").encode("utf-8"))
        print(
            f"Cached tile {z}/{x}/{y}: {meta['building_count']} buildings, {len(glb)} bytes",
            flush=True,
        )
    return glb_path, json_path


class TileHandler(BaseHTTPRequestHandler):
    """GET /api/health and GET /api/tiles/{z}/{x}/{y}.glb|.json."""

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
        match = TILE_PATH.fullmatch(path)
        if match is None:
            self._send_json(404, {"error": "not found"})
            return
        z, x, y = (int(match.group(index)) for index in range(1, 4))
        kind = match.group(4)
        if not tile_zoom_allowed(z):
            self._send_json(400, {"error": f"zoom must be {TILE_ZOOM_MIN}..{TILE_ZOOM_MAX}"})
            return
        try:
            tile_to_bbox(z, x, y)
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        try:
            glb_path, json_path = ensure_tile(z, x, y)
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})
            return
        if kind == "glb":
            self._send(200, glb_path.read_bytes(), "model/gltf-binary")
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
