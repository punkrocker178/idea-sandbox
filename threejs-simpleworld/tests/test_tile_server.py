"""Slippy-tile bounds for the live stream server."""

import math

from scripts.tile_server import neighborhood_tiles, tile_to_bbox, tile_zoom_allowed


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


def test_live_stream_zooms_are_14_through_16():
    assert tile_zoom_allowed(14)
    assert tile_zoom_allowed(15)
    assert tile_zoom_allowed(16)
    assert not tile_zoom_allowed(13)
    assert not tile_zoom_allowed(17)
