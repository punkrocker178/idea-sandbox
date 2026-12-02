"""Checks the District 1 builder turns OSM elements into a named city model."""

import json
import struct

from shapely.geometry import box

from scripts.build_district1 import (
    DISTRICT1_BBOX,
    apply_surveyed_heights,
    assemble_tile_city,
    build_tile_document,
    build_tile_documents,
    city_from_overpass,
    OVERPASS_ENDPOINTS,
    district_overpass_query,
    export_district_glb,
    footprint_centroid,
    in_half_open_bbox,
    osm_water_rings,
    pedestrian_area_rings,
    saigon_river_rings,
    street_corridor_rings,
    build_detail_document,
    build_map_document,
    detail_overpass_query,
    map_overpass_query,
    tile_overpass_query,
)
from scripts.atlas_gap import add_missing_atlas_buildings


def test_la_vela_keeps_its_surveyed_height_when_the_atlas_is_short():
    # Way 862121651 is the hotel. The Atlas measures 32 m; the tower is 110 m.
    payload = {
        "elements": [
            {"type": "node", "id": 1, "lon": 106.68552, "lat": 10.78848},
            {"type": "node", "id": 2, "lon": 106.68621, "lat": 10.78848},
            {"type": "node", "id": 3, "lon": 106.68621, "lat": 10.78923},
            {"type": "node", "id": 4, "lon": 106.68552, "lat": 10.78923},
            {
                "type": "way",
                "id": 862121651,
                "nodes": [1, 2, 3, 4, 1],
                "tags": {"building": "yes"},
            },
        ]
    }
    city = city_from_overpass(payload)
    city.buildings[0].height_m = 32.42

    updated = apply_surveyed_heights(city.buildings)

    assert updated == 1
    assert city.buildings[0].height_m == 110


def test_district1_bbox_contains_ben_thanh_market():
    min_lon, min_lat, max_lon, max_lat = DISTRICT1_BBOX
    assert min_lon < 106.698 < max_lon
    assert min_lat < 10.772 < max_lat
    assert max_lon - min_lon < 0.05
    assert max_lat - min_lat < 0.06


def test_city_from_overpass_extrudes_one_building(tmp_path):
    payload = {
        "elements": [
            {"type": "node", "id": 1, "lon": 106.7000, "lat": 10.7750},
            {"type": "node", "id": 2, "lon": 106.7004, "lat": 10.7750},
            {"type": "node", "id": 3, "lon": 106.7004, "lat": 10.7753},
            {"type": "node", "id": 4, "lon": 106.7000, "lat": 10.7753},
            {
                "type": "way",
                "id": 10,
                "nodes": [1, 2, 3, 4, 1],
                "tags": {"building": "yes", "building:levels": "4"},
            },
        ]
    }

    city = city_from_overpass(payload)
    out = tmp_path / "block.glb"
    city.to_glb(str(out))

    assert city.name == "Ho Chi Minh City — District 1"
    assert city.building_count == 1
    assert city.buildings[0].height_m == 4 * 3.2
    data = out.read_bytes()
    assert data[:4] == b"glTF"
    assert b"buildings" in data


def _closed_way(way_id, lon0, lat0, lon1, lat1, tags=None):
    """A rectangular closed way and its corner nodes."""
    a, b, c, d = way_id * 10 + 1, way_id * 10 + 2, way_id * 10 + 3, way_id * 10 + 4
    return [
        {"type": "node", "id": a, "lon": lon0, "lat": lat0},
        {"type": "node", "id": b, "lon": lon1, "lat": lat0},
        {"type": "node", "id": c, "lon": lon1, "lat": lat1},
        {"type": "node", "id": d, "lon": lon0, "lat": lat1},
        {
            "type": "way",
            "id": way_id,
            "nodes": [a, b, c, d, a],
            **({"tags": tags} if tags else {}),
        },
    ]


def _gltf_json(data: bytes) -> dict:
    assert data[:4] == b"glTF"
    json_len = struct.unpack_from("<I", data, 12)[0]
    return json.loads(data[20 : 20 + json_len])


def _open_way(way_id, points, tags):
    """An open way through the given (lon, lat) points."""
    nodes = []
    node_ids = []
    for index, (lon, lat) in enumerate(points):
        node_id = way_id * 10 + index + 1
        node_ids.append(node_id)
        nodes.append({"type": "node", "id": node_id, "lon": lon, "lat": lat})
    return nodes + [{"type": "way", "id": way_id, "nodes": node_ids, "tags": tags}]


def test_streets_are_drawn_from_osm_highways_and_paths_are_not(tmp_path):
    # Centre of the district box. A residential street runs east from here.
    origin_lon = (DISTRICT1_BBOX[0] + DISTRICT1_BBOX[2]) / 2
    origin_lat = (DISTRICT1_BBOX[1] + DISTRICT1_BBOX[3]) / 2
    street = _open_way(
        50,
        [(origin_lon, origin_lat), (origin_lon + 0.002, origin_lat)],
        {"highway": "residential", "name": "Đường Nguyễn Huệ"},
    )
    footway = _open_way(
        60,
        [(origin_lon, origin_lat + 0.01), (origin_lon + 0.001, origin_lat + 0.01)],
        {"highway": "footway"},
    )
    tunnel = _open_way(
        70,
        [(origin_lon, origin_lat - 0.01), (origin_lon + 0.001, origin_lat - 0.01)],
        {"highway": "primary", "tunnel": "yes"},
    )
    bridge = _open_way(
        80,
        [(origin_lon, origin_lat), (origin_lon + 0.001, origin_lat)],
        {"highway": "primary", "bridge": "yes", "lanes": "4"},
    )
    payload = {"elements": street + footway + tunnel + bridge}

    city = city_from_overpass(payload)
    out = tmp_path / "streets.glb"
    export_district_glb(city, [], out)
    gltf = _gltf_json(out.read_bytes())

    streets = next(material for material in gltf["materials"] if material["name"] == "streets")
    streets_index = gltf["materials"].index(streets)
    primitive = next(
        item for item in gltf["meshes"][0]["primitives"] if item["material"] == streets_index
    )
    position = gltf["accessors"][primitive["attributes"]["POSITION"]]
    min_x, min_y, min_z = position["min"]
    max_x, max_y, max_z = position["max"]

    # The street runs east. The 4-lane bridge is 14 m wide and sets the cross span.
    assert max_x - min_x > 200
    assert abs((max_z - min_z) - 14) < 0.3
    # The footway is ~1.1 km north and the tunnel ~1.1 km south. Neither is drawn.
    assert min_z > -20
    assert max_z < 20
    # Bridges sit above the river surface; surface streets stay near the ground.
    assert min_y < 0.3
    assert max_y > 0.4


def test_saigon_river_is_a_blue_surface_inside_the_district(tmp_path):
    # The rectangle crosses the district's east edge (106.715) and must be clipped.
    river = _closed_way(20, 106.7100, 10.7700, 106.7300, 10.7740)
    pond = _closed_way(40, 106.7020, 10.7760, 106.7022, 10.7762)
    building = _closed_way(10, 106.7000, 10.7750, 106.7004, 10.7753, {"building": "yes"})
    payload = {
        "elements": building
        + river
        + pond
        + [
            {
                "type": "relation",
                "id": 3850169,
                "tags": {
                    "type": "multipolygon",
                    "natural": "water",
                    "water": "river",
                    "name": "Sông Sài Gòn",
                },
                "members": [{"type": "way", "ref": 20, "role": "outer"}],
            },
            {
                "type": "relation",
                "id": 99,
                "tags": {"type": "multipolygon", "natural": "water", "name": "Ao sen"},
                "members": [{"type": "way", "ref": 40, "role": "outer"}],
            },
        ]
    }

    rings = saigon_river_rings(payload)
    assert len(rings) == 1

    city = city_from_overpass(payload)
    out = tmp_path / "district.glb"
    export_district_glb(city, rings, out)
    gltf = _gltf_json(out.read_bytes())

    water = next(material for material in gltf["materials"] if material["name"] == "water")
    red, _green, blue, _alpha = water["pbrMetallicRoughness"]["baseColorFactor"]
    assert blue > red

    water_index = gltf["materials"].index(water)
    primitive = next(
        item for item in gltf["meshes"][0]["primitives"] if item["material"] == water_index
    )
    position = gltf["accessors"][primitive["attributes"]["POSITION"]]
    _min_x, _min_y, _min_z = position["min"]
    max_x, _max_y, _max_z = position["max"]
    # District east edge is about 1.8 km east of the bbox centre. The unclipped
    # bank sits another 1.6 km further east and must not survive.
    assert max_x < 2000
    assert max_x > 0


def test_osm_water_includes_ponds_and_canals_and_skips_centerlines(tmp_path):
    origin_lon = (DISTRICT1_BBOX[0] + DISTRICT1_BBOX[2]) / 2
    origin_lat = (DISTRICT1_BBOX[1] + DISTRICT1_BBOX[3]) / 2
    pond = _closed_way(
        30,
        origin_lon,
        origin_lat,
        origin_lon + 0.0004,
        origin_lat + 0.0003,
        {"natural": "water", "water": "pond"},
    )
    canal = _closed_way(
        31,
        origin_lon + 0.002,
        origin_lat,
        origin_lon + 0.004,
        origin_lat + 0.0002,
        {"natural": "water", "water": "canal", "name": "Kênh Bến Nghé"},
    )
    centerline = _open_way(
        32,
        [(origin_lon, origin_lat), (origin_lon + 0.003, origin_lat)],
        {"waterway": "river", "name": "Sông Sài Gòn"},
    )
    culvert = _closed_way(
        33,
        origin_lon,
        origin_lat + 0.004,
        origin_lon + 0.0003,
        origin_lat + 0.0043,
        {"natural": "water", "tunnel": "culvert"},
    )
    payload = {"elements": pond + canal + centerline + culvert}

    rings = osm_water_rings(payload)
    assert len(rings) == 2

    city = city_from_overpass(payload)
    out = tmp_path / "water.glb"
    export_district_glb(city, rings, out)
    gltf = _gltf_json(out.read_bytes())
    assert any(material["name"] == "water" for material in gltf["materials"])
    assert all(material["name"] != "trees" for material in gltf["materials"])


def test_osm_trees_are_green_and_stand_above_the_ground(tmp_path):
    origin_lon = (DISTRICT1_BBOX[0] + DISTRICT1_BBOX[2]) / 2
    origin_lat = (DISTRICT1_BBOX[1] + DISTRICT1_BBOX[3]) / 2
    payload = {
        "elements": [
            {
                "type": "node",
                "id": 7,
                "lon": origin_lon,
                "lat": origin_lat,
                "tags": {"natural": "tree"},
            }
        ]
    }
    city = city_from_overpass(payload)
    out = tmp_path / "trees.glb"
    export_district_glb(city, [], out)
    gltf = _gltf_json(out.read_bytes())

    trees = next(material for material in gltf["materials"] if material["name"] == "trees")
    red, green, _blue, _alpha = trees["pbrMetallicRoughness"]["baseColorFactor"]
    assert green > red

    trees_index = gltf["materials"].index(trees)
    primitive = next(
        item for item in gltf["meshes"][0]["primitives"] if item["material"] == trees_index
    )
    position = gltf["accessors"][primitive["attributes"]["POSITION"]]
    min_x, min_y, min_z = position["min"]
    max_x, max_y, max_z = position["max"]
    # The node sits on the district centre, so the crown is a few metres wide.
    assert abs(min_x) < 5
    assert abs(max_x) < 5
    assert abs(min_z) < 5
    assert abs(max_z) < 5
    assert min_y < 0.5
    assert max_y > 5
    assert city.tree_count == 1


def test_overpass_tries_the_asia_extract_before_the_france_fallback():
    assert OVERPASS_ENDPOINTS[0] == "https://ovp.dresel.systems/api-as/interpreter"
    assert OVERPASS_ENDPOINTS[1] == "https://overpass.openstreetmap.fr/api/interpreter"


def test_overpass_query_includes_pedestrian_street_areas():
    assert 'relation["highway"="pedestrian"]' in district_overpass_query()


def test_tile_query_includes_residential_landuse():
    assert 'way["landuse"="residential"]' in tile_overpass_query(DISTRICT1_BBOX)
    assert 'relation["leisure"="garden"]' in tile_overpass_query(DISTRICT1_BBOX)


def test_map_query_asks_for_streets_and_not_buildings():
    query = map_overpass_query(DISTRICT1_BBOX)
    assert 'way["highway"]' in query
    assert 'way["natural"="water"]' in query
    assert 'way["landuse"="residential"]' in query
    assert 'way["building"]' not in query
    assert 'node["natural"="tree"]' not in query


def test_detail_query_asks_for_buildings_and_trees_only():
    query = detail_overpass_query(DISTRICT1_BBOX)
    assert 'way["building"]' in query
    assert 'way["building:part"]' in query
    assert 'node["natural"="tree"]' in query
    assert 'way["highway"]' not in query
    assert 'way["natural"="water"]' not in query


def test_map_document_keeps_streets_and_water_and_drops_buildings():
    tile = (106.70, 10.77, 106.71, 10.78)
    building = _closed_way(1, 106.702, 10.772, 106.703, 10.773, {"building": "yes", "height": "10"})
    pond = _closed_way(30, 106.705, 10.775, 106.706, 10.776, {"natural": "water"})
    road = _open_way(
        80,
        [(106.701, 10.7745), (106.708, 10.7745)],
        {"highway": "primary", "lanes": "4"},
    )
    document = build_map_document(tile, {"elements": building + pond + road})

    assert document["bbox"] == list(tile)
    assert document["street_count"] == 1
    assert document["water"]
    assert "buildings" not in document
    assert document["basemap"]["roads"][0]["points"][0] == [106.701, 10.7745]


def test_detail_document_keeps_buildings_and_trees_only():
    tile = (106.70, 10.77, 106.71, 10.78)
    building = _closed_way(1, 106.702, 10.772, 106.703, 10.773, {"building": "yes", "height": "10"})
    tree = {
        "type": "node",
        "id": 7,
        "lon": 106.704,
        "lat": 10.774,
        "tags": {"natural": "tree"},
    }
    road = _open_way(
        80,
        [(106.701, 10.7745), (106.708, 10.7745)],
        {"highway": "primary", "lanes": "4"},
    )
    document = build_detail_document(tile, {"elements": building + [tree] + road})

    assert document["building_count"] == 1
    assert document["buildings"][0]["height"] == 10
    assert document["tree_count"] == 1
    assert "basemap" not in document
    assert "water" not in document
    assert "street_count" not in document


def test_adjacent_tiles_keep_each_building_once():
    west = _closed_way(1, 106.702, 10.772, 106.704, 10.774, {"building": "yes", "height": "10"})
    boundary = _closed_way(2, 106.709, 10.772, 106.711, 10.774, {"building": "yes", "height": "12"})
    east = _closed_way(3, 106.712, 10.772, 106.714, 10.774, {"building": "yes", "height": "8"})
    payload = {"elements": west + boundary + east}
    tile_a = (106.70, 10.77, 106.71, 10.78)
    tile_b = (106.71, 10.77, 106.72, 10.78)

    city_a, _rings_a, _basemap_a = assemble_tile_city(tile_a, payload, [])
    city_b, _rings_b, _basemap_b = assemble_tile_city(tile_b, payload, [])
    ids_a = {building.osm_id for building in city_a.buildings}
    ids_b = {building.osm_id for building in city_b.buildings}

    assert ids_a.isdisjoint(ids_b)
    assert ids_a | ids_b == {1, 2, 3}
    for city, tile in ((city_a, tile_a), (city_b, tile_b)):
        for building in city.buildings:
            lon, lat = footprint_centroid(building)
            assert in_half_open_bbox(lon, lat, tile)


def test_a_water_tile_with_no_buildings_still_returns_water():
    tile = (106.70, 10.77, 106.71, 10.78)
    pond = _closed_way(30, 106.702, 10.772, 106.704, 10.774, {"natural": "water"})
    meta = build_tile_document(tile, {"elements": pond})

    assert meta["building_count"] == 0
    assert meta["buildings"] == []
    assert meta["bbox"] == list(tile)
    assert meta["water"]
    assert meta["water"][0]["outer"][0] == [106.702, 10.772]


def test_streamed_tile_sends_buildings_streets_water_and_trees_as_json():
    tile = (106.70, 10.77, 106.71, 10.78)
    building = _closed_way(1, 106.702, 10.772, 106.703, 10.773, {"building": "yes", "height": "10"})
    pond = _closed_way(30, 106.705, 10.775, 106.706, 10.776, {"natural": "water"})
    tree = {
        "type": "node",
        "id": 7,
        "lon": 106.704,
        "lat": 10.774,
        "tags": {"natural": "tree"},
    }
    bridge = _open_way(
        80,
        [(106.701, 10.7745), (106.708, 10.7745)],
        {"highway": "primary", "bridge": "yes", "lanes": "4"},
    )
    meta = build_tile_document(tile, {"elements": building + pond + [tree] + bridge})

    assert meta["building_count"] >= 1
    assert meta["buildings"][0]["height"] == 10
    assert meta["buildings"][0]["base"] == 0
    assert [106.702, 10.772] in meta["buildings"][0]["outer"]
    assert meta["tree_count"] == 1
    assert meta["street_count"] == 1
    assert meta["trees"] == [{"lon": 106.704, "lat": 10.774, "height": 6.0, "radius": 2.5}]
    assert len(meta["water"]) == 1
    assert meta["basemap"]["roads"] == [
        {
            "width": 14.0,
            "bridge": True,
            "points": [[106.701, 10.7745], [106.708, 10.7745]],
        }
    ]


def test_one_payload_fills_each_tile_document():
    west = _closed_way(1, 106.702, 10.772, 106.704, 10.774, {"building": "yes", "height": "10"})
    east = _closed_way(2, 106.712, 10.772, 106.714, 10.774, {"building": "yes", "height": "8"})
    tile_a = (106.70, 10.77, 106.71, 10.78)
    tile_b = (106.71, 10.77, 106.72, 10.78)
    docs = build_tile_documents([tile_a, tile_b], payload={"elements": west + east})

    assert [doc["building_count"] for doc in docs] == [1, 1]
    assert docs[0]["buildings"][0]["height"] == 10
    assert docs[1]["buildings"][0]["height"] == 8


def test_footpaths_do_not_block_atlas_buildings():
    origin_lon = (DISTRICT1_BBOX[0] + DISTRICT1_BBOX[2]) / 2
    origin_lat = (DISTRICT1_BBOX[1] + DISTRICT1_BBOX[3]) / 2
    footway = _open_way(
        70,
        [(origin_lon, origin_lat), (origin_lon + 0.001, origin_lat)],
        {"highway": "footway"},
    )
    city = city_from_overpass({"elements": footway})
    assert street_corridor_rings(city) == []


def test_walking_street_and_carriageway_block_atlas_buildings():
    # Nguyễn Huệ-style plaza, plus a Hàm Nghi-style primary road south of it.
    plaza = [
        (106.7030, 10.7730),
        (106.7040, 10.7730),
        (106.7040, 10.7740),
        (106.7030, 10.7740),
        (106.7030, 10.7730),
    ]
    elements = []
    for index, (lon, lat) in enumerate(plaza, start=1):
        elements.append({"type": "node", "id": index, "lon": lon, "lat": lat})
    elements.append({"type": "way", "id": 10, "nodes": [1, 2, 3, 4, 1], "tags": {}})
    elements.append(
        {
            "type": "relation",
            "id": 20,
            "members": [{"type": "way", "ref": 10, "role": "outer"}],
            "tags": {"type": "multipolygon", "highway": "pedestrian", "name": "Đường đi bộ Nguyễn Huệ"},
        }
    )
    elements.extend(
        _open_way(
            30,
            [(106.7010, 10.7710), (106.7050, 10.7710)],
            {"highway": "primary", "name": "Hàm Nghi", "lanes": "3"},
        )
    )
    payload = {"elements": elements}
    city = city_from_overpass(payload)
    blockers = pedestrian_area_rings(payload) + street_corridor_rings(city)

    on_plaza = box(106.7034, 10.7734, 106.7036, 10.7736)
    on_road = box(106.7029, 10.77098, 106.7031, 10.77102)
    house = box(106.7034, 10.7755, 106.7036, 10.7757)
    added = add_missing_atlas_buildings(
        city,
        [("plaza", 6.0, on_plaza), ("road", 20.0, on_road), ("house", 9.0, house)],
        blockers,
    )

    assert added == 1
    assert city.buildings[-1].osm_id == "gba:house:0"
