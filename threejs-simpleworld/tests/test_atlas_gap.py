"""Atlas footprints are extruded only where OpenStreetMap has no building."""

import math

from shapely.affinity import scale
from shapely.geometry import Polygon, box

from scripts.atlas_gap import (
    ATLAS_PARQUET_URL,
    DEFAULT_HEIGHT_M,
    MIN_FOOTPRINT_AREA_M2,
    add_missing_atlas_buildings,
    atlas_height_m,
    atlas_parquet_urls,
    corridor_rings,
    fill_untagged_heights,
    missing_buildings,
)
from scripts.build_district1 import DISTRICT1_BBOX, city_from_overpass, export_district_glb


BBOX = (106.70, 10.77, 106.71, 10.78)


def test_district_1_uses_the_existing_five_degree_atlas_tile():
    assert atlas_parquet_urls(DISTRICT1_BBOX) == [ATLAS_PARQUET_URL]


def test_a_box_that_ends_on_a_grid_line_does_not_include_the_next_tile():
    assert atlas_parquet_urls((105, 10, 110, 15)) == [ATLAS_PARQUET_URL]


def test_atlas_urls_cross_the_equator_and_the_prime_meridian():
    urls = atlas_parquet_urls((-0.1, -0.1, 0.1, 0.1))
    names = {url.rsplit("/", 1)[-1] for url in urls}
    assert names == {
        "w005_n00_e000_s05.parquet",
        "w005_n05_e000_n00.parquet",
        "e000_n00_e005_s05.parquet",
        "e000_n05_e005_n00.parquet",
    }


def _rect(lon0, lat0, lon1, lat1):
    return box(lon0, lat0, lon1, lat1)


def _area_m2(mesh, latitude):
    metres_lon = 111_320.0 * math.cos(math.radians(latitude))
    polygon = Polygon(mesh.footprint, mesh.holes)
    return scale(polygon, xfact=metres_lon, yfact=111_320.0, origin=(0.0, 0.0)).area


def test_untagged_osm_building_uses_the_overlapping_atlas_height():
    # Trường THPT Đông Đô has a footprint and no height, so the model was 3 floors.
    payload = {
        "elements": [
            {"type": "node", "id": 1, "lon": 106.71164, "lat": 10.78847},
            {"type": "node", "id": 2, "lon": 106.71213, "lat": 10.78847},
            {"type": "node", "id": 3, "lon": 106.71213, "lat": 10.78912},
            {"type": "node", "id": 4, "lon": 106.71164, "lat": 10.78912},
            {
                "type": "way",
                "id": 1041338118,
                "nodes": [1, 2, 3, 4, 1],
                "tags": {"building": "school", "name": "Trường Trung học phổ thông Đông Đô"},
            },
        ]
    }
    city = city_from_overpass(payload)
    assert city.buildings[0].height_m == DEFAULT_HEIGHT_M
    records = [
        ("1041338118", 6.43, _rect(106.71164, 10.78847, 106.71213, 10.78912)),
        ("elsewhere", 40.0, _rect(106.7050, 10.7800, 106.7054, 10.7803)),
    ]

    updated = fill_untagged_heights(city.buildings, records, DISTRICT1_BBOX)

    assert updated == 1
    assert city.buildings[0].height_m == 6.43


def test_a_tagged_height_is_not_replaced_by_the_atlas():
    payload = {
        "elements": [
            {"type": "node", "id": 1, "lon": 106.71164, "lat": 10.78847},
            {"type": "node", "id": 2, "lon": 106.71213, "lat": 10.78847},
            {"type": "node", "id": 3, "lon": 106.71213, "lat": 10.78912},
            {"type": "node", "id": 4, "lon": 106.71164, "lat": 10.78912},
            {
                "type": "way",
                "id": 10,
                "nodes": [1, 2, 3, 4, 1],
                "tags": {"building": "yes", "height": "147"},
            },
        ]
    }
    city = city_from_overpass(payload)
    records = [("cover", 6.43, _rect(106.71164, 10.78847, 106.71213, 10.78912))]

    updated = fill_untagged_heights(city.buildings, records, DISTRICT1_BBOX)

    assert updated == 0
    assert city.buildings[0].height_m == 147


def test_heights_below_one_storey_use_the_osm_fallback():
    assert atlas_height_m(None) == DEFAULT_HEIGHT_M
    assert atlas_height_m(-999) == DEFAULT_HEIGHT_M
    assert atlas_height_m(0.4) == DEFAULT_HEIGHT_M
    assert atlas_height_m(6.5) == 6.5


def test_atlas_houses_are_added_only_where_osm_has_none():
    osm = [(106.7020, 10.7720), (106.7024, 10.7720), (106.7024, 10.7723), (106.7020, 10.7723)]
    duplicate = _rect(106.70198, 10.77198, 106.70242, 10.77232)
    neighbor = _rect(106.7030, 10.7720, 106.7034, 10.7723)
    # The mapped house is about a fifth of this block, so the rest is still a house.
    block = _rect(106.7040, 10.7740, 106.7060, 10.7744)
    mapped_part = [
        (106.7040, 10.7740),
        (106.7044, 10.7740),
        (106.7044, 10.7744),
        (106.7040, 10.7744),
    ]
    sliver = _rect(106.7080, 10.7760, 106.70801, 10.77602)
    outside = _rect(106.7200, 10.7720, 106.7210, 10.7730)
    records = [
        ("dup", 11.0, duplicate),
        ("neighbor", 7.5, neighbor),
        ("block", 8.0, block),
        ("sliver", 5.0, sliver),
        ("outside", 5.0, outside),
        ("unknown", -999, _rect(106.7050, 10.7760, 106.7054, 10.7763)),
    ]

    meshes = missing_buildings(records, [(osm, []), (mapped_part, [])], BBOX)
    by_id = {mesh.osm_id: mesh for mesh in meshes}

    assert "gba:dup:0" not in by_id
    assert by_id["gba:neighbor:0"].height_m == 7.5
    assert by_id["gba:unknown:0"].height_m == DEFAULT_HEIGHT_M
    assert "gba:sliver:0" not in by_id
    assert "gba:outside:0" not in by_id

    kept_block = by_id["gba:block:0"]
    metres_lon = 111_320.0 * math.cos(math.radians(10.775))
    full_area = scale(block, xfact=metres_lon, yfact=111_320.0, origin=(0.0, 0.0)).area
    kept_area = _area_m2(kept_block, 10.775)
    assert kept_area < full_area * 0.9
    assert kept_area >= MIN_FOOTPRINT_AREA_M2
    assert max(lon for lon, _lat in kept_block.footprint) <= BBOX[2]


def test_a_street_corridor_suppresses_an_atlas_footprint():
    # A 20 m boulevard through the middle of the footprint.
    corridor = corridor_rings(
        [([(106.7010, 10.77215), (106.7040, 10.77215)], 20.0)]
    )
    on_the_road = _rect(106.7020, 10.7720, 106.7024, 10.7723)
    beside = _rect(106.7020, 10.7730, 106.7024, 10.7733)
    meshes = missing_buildings(
        [("on-road", 12.0, on_the_road), ("beside", 9.0, beside)],
        corridor,
        BBOX,
    )
    assert [mesh.osm_id for mesh in meshes] == ["gba:beside:0"]


def test_a_shallow_overlap_is_cut_out_of_the_atlas_footprint():
    corridor = corridor_rings(
        [([(106.7010, 10.77200), (106.7040, 10.77200)], 16.0)]
    )
    spilling = _rect(106.7020, 10.77200, 106.7024, 10.77240)
    meshes = missing_buildings([("spill", 8.0, spilling)], corridor, BBOX)
    assert len(meshes) == 1
    kept = _area_m2(meshes[0], 10.772)
    full = _area_m2_polygon(spilling, 10.772)
    assert MIN_FOOTPRINT_AREA_M2 <= kept < full * 0.85


def _area_m2_polygon(polygon, latitude):
    metres_lon = 111_320.0 * math.cos(math.radians(latitude))
    return scale(polygon, xfact=metres_lon, yfact=111_320.0, origin=(0.0, 0.0)).area


def test_water_suppresses_an_atlas_footprint():
    pond = [(106.7020, 10.7720), (106.7030, 10.7720), (106.7030, 10.7730), (106.7020, 10.7730)]
    house_in_pond = _rect(106.7022, 10.7722, 106.7026, 10.7726)
    meshes = missing_buildings([("boat", 4.0, house_in_pond)], [(pond, [])], BBOX)
    assert meshes == []


def test_added_atlas_building_is_extruded_with_the_osm_model(tmp_path):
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
                "tags": {"building": "yes", "height": "12"},
            },
        ]
    }
    city = city_from_overpass(payload)
    records = [
        ("same", 9.0, _rect(106.69998, 10.77498, 106.70042, 10.77532)),
        ("gap", 8.0, _rect(106.7010, 10.7750, 106.7014, 10.7753)),
    ]

    added = add_missing_atlas_buildings(city, records)

    assert added == 1
    assert city.building_count == 2
    assert city.buildings[0].height_m == 12
    assert city.buildings[1].osm_id == "gba:gap:0"
    assert city.buildings[1].height_m == 8
    out = tmp_path / "with-atlas.glb"
    export_district_glb(city, [], out)
    assert out.read_bytes()[:4] == b"glTF"
    assert DISTRICT1_BBOX[0] < 106.701 < DISTRICT1_BBOX[2]
