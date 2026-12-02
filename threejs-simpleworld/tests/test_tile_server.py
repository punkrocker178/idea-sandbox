"""Slippy-tile bounds for the live stream server."""

import math
import threading
from http.client import HTTPConnection

from scripts import tile_server
from scripts.tile_server import (
    MAP_SPAN,
    map_tile_bounds,
    neighborhood_tiles,
    tile_to_bbox,
    tile_zoom_allowed,
)


def test_zoom_0_covers_the_world_short_of_the_poles():
    west, south, east, north = tile_to_bbox(0, 0, 0)
    assert west == -180
    assert east == 180
    assert north > 85
    assert south < -85


def test_district_centre_lies_inside_its_zoom_15_tile():
    lon, lat = 106.69844215, 10.77523415
    zoom = 15
    n = 2**zoom
    x = math.floor((lon + 180) / 360 * n)
    lat_rad = math.radians(lat)
    y = math.floor((1 - math.log(math.tan(lat_rad) + 1 / math.cos(lat_rad)) / math.pi) / 2 * n)

    west, south, east, north = tile_to_bbox(zoom, x, y)

    assert west <= lon < east
    assert south <= lat <= north
    assert east - west == 360 / n


def test_a_neighbourhood_is_the_centre_tile_plus_its_eight_neighbours():
    tiles = neighborhood_tiles(15, 100, 200)
    assert tiles[0] == (15, 100, 200)
    assert len(tiles) == 9
    assert (15, 101, 201) in tiles
    assert (15, 102, 200) not in tiles


def test_one_map_tile_covers_a_three_by_three_block():
    zoom = 15
    x, y = 100, 200
    west, south, east, north = map_tile_bounds(zoom, x // MAP_SPAN, y // MAP_SPAN)
    tile_width = 360 / 2**zoom
    slippy_west, slippy_south, slippy_east, slippy_north = tile_to_bbox(zoom, x, y)

    assert MAP_SPAN == 3
    assert abs((east - west) - MAP_SPAN * tile_width) < 1e-9
    assert west <= slippy_west and slippy_east <= east
    assert south <= slippy_south and slippy_north <= north
    assert map_tile_bounds(zoom, (x // MAP_SPAN) + 1, y // MAP_SPAN)[0] == east


def test_a_cached_map_is_served_without_building_it(monkeypatch, tmp_path):
    monkeypatch.setattr(tile_server, "CACHE_DIR", tmp_path)
    body = b'{"street_count": 2}\n'
    path = tile_server.map_cache_path(15, 1, 2)
    path.parent.mkdir(parents=True)
    path.write_bytes(body)
    calls = []
    monkeypatch.setattr(tile_server, "build_map_document", lambda *_args, **_kwargs: calls.append("map"))

    server = tile_server.ThreadingHTTPServer(("127.0.0.1", 0), tile_server.TileHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        connection.request("GET", "/api/map/15/1/2.json")
        response = connection.getresponse()
        assert response.status == 200
        assert response.read() == body
        assert calls == []
    finally:
        server.shutdown()
        server.server_close()


def test_live_stream_zooms_are_14_through_16():
    assert tile_zoom_allowed(14)
    assert tile_zoom_allowed(15)
    assert tile_zoom_allowed(16)
    assert not tile_zoom_allowed(13)
    assert not tile_zoom_allowed(17)
