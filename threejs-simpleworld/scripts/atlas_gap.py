"""Extrude Global Building Atlas footprints that OpenStreetMap does not already have.

The Atlas (Zhu et al.) traces a footprint and a height from satellite imagery.
A footprint is kept when most of it is not already an OpenStreetMap building,
water surface, street, or pedestrian area. Matching outlines are dropped so
the same house is not drawn twice. When that OpenStreetMap outline has no
height, the Atlas measurement is copied onto it. Satellite footprints on a
boulevard are left out.
"""

from __future__ import annotations

import math
import threading

import duckdb
import osm2threejs as o3
from shapely import STRtree, box, from_wkb, make_valid, union_all
from shapely.affinity import scale
from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry

# 5° tile e105_n15_e110_n10 covers longitude 105–110 and latitude 10–15.
ATLAS_PARQUET_BASE = "https://data.source.coop/tge-labs/globalbuildingatlas-lod1"
ATLAS_PARQUET_URL = f"{ATLAS_PARQUET_BASE}/e105_n15_e110_n10.parquet"
_ATLAS_INSTALL_LOCK = threading.Lock()
_ATLAS_THREAD = threading.local()

# Same fallback osm2threejs uses when a building has no height tag: 3 floors.
LEVEL_HEIGHT_M = 3.2
DEFAULT_HEIGHT_M = 3 * LEVEL_HEIGHT_M
MIN_TRUSTED_HEIGHT_M = 2.0
# A tube house is often about 4 m by 8 m. Smaller remnants are outline slivers.
MIN_FOOTPRINT_AREA_M2 = 12.0
# Outlines of the same house disagree by about a metre. This absorbs that.
FOOTPRINT_BUFFER_M = 0.5
# Above this share, the Atlas polygon is the OSM building with a different outline.
SAME_BUILDING_OVERLAP = 0.4


def atlas_height_m(value) -> float:
    """Return a height in metres. Missing and sub-storey values use the OSM fallback."""
    trusted = trusted_atlas_height(value)
    return DEFAULT_HEIGHT_M if trusted is None else trusted


def trusted_atlas_height(value):
    """A measured Atlas height, or None when the value cannot be used."""
    try:
        height = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(height) or height < MIN_TRUSTED_HEIGHT_M:
        return None
    return height


def _atlas_lon_token(degrees: int) -> str:
    """Source Coop longitude token, such as ``e105`` or ``w010``."""
    hemisphere = "w" if degrees < 0 else "e"
    return f"{hemisphere}{abs(degrees):03d}"


def _atlas_lat_token(degrees: int) -> str:
    """Source Coop latitude token, such as ``n15`` or ``s05``."""
    hemisphere = "s" if degrees < 0 else "n"
    return f"{hemisphere}{abs(degrees):02d}"


def atlas_parquet_urls(bbox: tuple[float, float, float, float]) -> list[str]:
    """5° Global Building Atlas parquet URLs that meet ``bbox``.

    A tile is named from its west and north edges, then its east and south
    edges. A box that crosses a 5° line reads every tile it touches. The east
    and north edges of ``bbox`` are exclusive, so a box that ends on a grid
    line does not pull the next tile.
    """
    min_lon, min_lat, max_lon, max_lat = bbox
    epsilon = 1e-9
    lon0 = math.floor(min_lon / 5.0) * 5
    lon1 = math.floor((max_lon - epsilon) / 5.0) * 5
    lat0 = math.floor(min_lat / 5.0) * 5
    lat1 = math.floor((max_lat - epsilon) / 5.0) * 5
    urls = []
    lon = lon0
    while lon <= lon1:
        lat = lat0
        while lat <= lat1:
            name = (
                f"{_atlas_lon_token(lon)}_{_atlas_lat_token(lat + 5)}"
                f"_{_atlas_lon_token(lon + 5)}_{_atlas_lat_token(lat)}.parquet"
            )
            urls.append(f"{ATLAS_PARQUET_BASE}/{name}")
            lat += 5
        lon += 5
    return urls


def atlas_connection():
    """One DuckDB connection per thread, with httpfs and spatial already loaded."""
    connection = getattr(_ATLAS_THREAD, "connection", None)
    if connection is not None:
        return connection
    with _ATLAS_INSTALL_LOCK:
        connection = duckdb.connect()
        connection.execute("INSTALL httpfs; LOAD httpfs; INSTALL spatial; LOAD spatial;")
    _ATLAS_THREAD.connection = connection
    return connection


def _missing_atlas_tile(exc: Exception) -> bool:
    """True when a parquet URL is absent, such as a 5° cell over the ocean."""
    text = str(exc).lower()
    return "404" in text or "not found" in text or "http error" in text


def fetch_atlas_records(bbox: tuple[float, float, float, float]):
    """Download Atlas footprints whose boxes meet ``bbox``.

    ``bbox`` is (min lon, min lat, max lon, max lat). Each record is
    ``(id, height, geometry)`` in longitude/latitude. A missing 5° parquet
    is skipped so ocean cells do not fail the tile.
    """
    min_lon, min_lat, max_lon, max_lat = bbox
    connection = atlas_connection()
    records = []
    for url in atlas_parquet_urls(bbox):
        try:
            rows = connection.execute(
                """
                SELECT id, height, ST_AsWKB(geometry)
                FROM read_parquet(?)
                WHERE bbox.xmax >= ? AND bbox.xmin <= ?
                  AND bbox.ymax >= ? AND bbox.ymin <= ?
                """,
                [url, min_lon, max_lon, min_lat, max_lat],
            ).fetchall()
        except Exception as exc:
            if _missing_atlas_tile(exc):
                continue
            raise
        for atlas_id, height, wkb in rows:
            if wkb is None:
                continue
            records.append((str(atlas_id), height, from_wkb(bytes(wkb))))
    return records


def corridor_rings(centerlines) -> list[tuple[list[tuple[float, float]], list]]:
    """Buffer each ``(lon/lat centerline, width_m)`` into a carriageway ring.

    The ring is occupied ground. An Atlas footprint that lies on it is dropped
    or cut, the same way a footprint on a mapped building is.
    """
    rings = []
    for coords, width in centerlines:
        points = [(float(lon), float(lat)) for lon, lat in coords]
        if len(points) < 2 or not width or float(width) <= 0:
            continue
        line = LineString(points)
        if line.is_empty or line.length == 0:
            continue
        latitude = sum(lat for _lon, lat in points) / len(points)
        metres_lon, metres_lat = _metres_per_degree(latitude)
        covered = _to_metres(line, metres_lon, metres_lat).buffer(
            float(width) / 2.0,
            cap_style="round",
            join_style="bevel",
        )
        for piece in _polygons(make_valid(covered)):
            outer, holes = _rings_lonlat(piece, metres_lon, metres_lat)
            if outer is not None:
                rings.append((outer, holes))
    return rings


def fill_untagged_heights(buildings, records, bbox: tuple[float, float, float, float]) -> int:
    """Give OSM footprints with no height or levels the overlapping Atlas height.

    OpenStreetMap often draws the outline and leaves the height empty. The
    Atlas measurement is kept when it covers at least 40% of that outline.
    A tagged ``height`` or ``building:levels`` is left alone. Returns how
    many buildings changed.
    """
    min_lon, min_lat, max_lon, max_lat = bbox
    metres_lon, metres_lat = _metres_per_degree((min_lat + max_lat) / 2)
    window = box(min_lon, min_lat, max_lon, max_lat)
    measured = []
    for _atlas_id, raw_height, geometry in records:
        height_m = trusted_atlas_height(raw_height)
        if height_m is None or geometry is None:
            continue
        for part in _polygons(make_valid(geometry).intersection(window)):
            projected = _to_metres(part, metres_lon, metres_lat)
            if projected.area >= MIN_FOOTPRINT_AREA_M2:
                measured.append((projected, height_m))
    if not measured:
        return 0
    index = STRtree([polygon for polygon, _height in measured])

    updated = 0
    for building in buildings:
        tags = building.tags or {}
        if "height" in tags or "building:levels" in tags:
            continue
        if str(building.osm_id).startswith("gba:"):
            continue
        polygon = _polygon_from_rings(building.footprint, building.holes)
        if polygon is None:
            continue
        projected = _to_metres(make_valid(polygon), metres_lon, metres_lat)
        if projected.area <= 0:
            continue
        best_area = 0.0
        best_height = None
        for hit in index.query(projected, predicate="intersects"):
            piece, height_m = measured[int(hit)]
            area = projected.intersection(piece).area
            if area > best_area:
                best_area = area
                best_height = height_m
        if best_height is None or best_area / projected.area < SAME_BUILDING_OVERLAP:
            continue
        building.height_m = best_height
        building.levels = max(1, round(best_height / LEVEL_HEIGHT_M))
        updated += 1
    return updated


def add_missing_atlas_buildings(city: o3.CityModel3D, records, occupied_extra=()) -> int:
    """Append Atlas buildings that do not already exist in ``city``. Return how many.

    ``occupied_extra`` is more ``(outer, holes)`` rings, such as street
    corridors and pedestrian areas.
    """
    occupied = [(building.footprint, building.holes) for building in city.buildings]
    occupied.extend((water.polygon, []) for water in city.waterbodies)
    occupied.extend(occupied_extra)
    added = missing_buildings(records, occupied, city.bbox.to_tuple())
    city.buildings.extend(added)
    return len(added)


def missing_buildings(records, occupied, bbox: tuple[float, float, float, float]):
    """Return LOD1 meshes for Atlas footprints outside ``occupied`` rings.

    ``occupied`` is a list of ``(outer, holes)`` longitude/latitude rings.
    OpenStreetMap buildings and water go here. A ring that covers 40% or more
    of an Atlas footprint suppresses that footprint. A smaller overlap is cut
    out, and the remaining piece is kept when it is at least 12 m².
    """
    min_lon, min_lat, max_lon, max_lat = bbox
    origin_lat = (min_lat + max_lat) / 2
    metres_lon, metres_lat = _metres_per_degree(origin_lat)
    window = box(min_lon, min_lat, max_lon, max_lat)
    blocked = _blocked_metres(occupied, metres_lon, metres_lat)
    index = STRtree(blocked) if blocked else None

    meshes = []
    for record_index, (atlas_id, height, geometry) in enumerate(records, start=1):
        if record_index % 5000 == 0:
            print(f"  compared {record_index} of {len(records)} Atlas footprints", flush=True)
        part_index = 0
        for part in _polygons(make_valid(geometry).intersection(window)):
            projected = _to_metres(part, metres_lon, metres_lat)
            if projected.area < MIN_FOOTPRINT_AREA_M2:
                continue
            kept = _subtract_occupied(projected, index, blocked)
            for piece in kept:
                outer, holes = _rings_lonlat(piece, metres_lon, metres_lat)
                if outer is None:
                    continue
                height_m = atlas_height_m(height)
                meshes.append(
                    o3.BuildingMesh(
                        osm_id=f"gba:{atlas_id}:{part_index}",
                        footprint=outer,
                        height_m=height_m,
                        min_height_m=0.0,
                        levels=max(1, round(height_m / LEVEL_HEIGHT_M)),
                        roof_shape="flat",
                        roof_height_m=0.0,
                        building_type="yes",
                        tags={"source": "global-building-atlas"},
                        holes=holes,
                    )
                )
                part_index += 1
    return meshes


def _metres_per_degree(latitude: float) -> tuple[float, float]:
    metres_lat = 111_320.0
    metres_lon = 111_320.0 * math.cos(math.radians(latitude))
    return metres_lon, metres_lat


def _to_metres(geometry: BaseGeometry, metres_lon: float, metres_lat: float) -> BaseGeometry:
    return scale(geometry, xfact=metres_lon, yfact=metres_lat, origin=(0.0, 0.0))


def _to_lonlat(geometry: BaseGeometry, metres_lon: float, metres_lat: float) -> BaseGeometry:
    return scale(geometry, xfact=1 / metres_lon, yfact=1 / metres_lat, origin=(0.0, 0.0))


def _polygons(geometry: BaseGeometry):
    if geometry is None or geometry.is_empty:
        return
    if isinstance(geometry, Polygon):
        yield geometry
        return
    if isinstance(geometry, (MultiPolygon, GeometryCollection)):
        for child in geometry.geoms:
            yield from _polygons(child)


def _polygon_from_rings(outer, holes) -> Polygon | None:
    ring = [(float(lon), float(lat)) for lon, lat in outer]
    if len(ring) >= 2 and ring[0] == ring[-1]:
        ring = ring[:-1]
    if len(ring) < 3:
        return None
    hole_rings = []
    for hole in holes or []:
        cleaned = [(float(lon), float(lat)) for lon, lat in hole]
        if len(cleaned) >= 2 and cleaned[0] == cleaned[-1]:
            cleaned = cleaned[:-1]
        if len(cleaned) >= 3:
            hole_rings.append(cleaned)
    polygon = Polygon(ring, hole_rings)
    if not polygon.is_valid:
        polygon = make_valid(polygon)
    if polygon.is_empty:
        return None
    return polygon


def _blocked_metres(occupied, metres_lon: float, metres_lat: float) -> list:
    blocked = []
    for outer, holes in occupied:
        polygon = _polygon_from_rings(outer, holes)
        if polygon is None:
            continue
        projected = _to_metres(make_valid(polygon), metres_lon, metres_lat)
        grown = projected.buffer(FOOTPRINT_BUFFER_M, quad_segs=2)
        blocked.extend(_polygons(grown))
    return blocked


def _subtract_occupied(projected: Polygon, index: STRtree | None, blocked: list):
    """Return pieces of ``projected`` that are not already occupied."""
    if index is None:
        return [projected]
    hits = index.query(projected, predicate="intersects")
    if len(hits) == 0:
        return [projected]
    nearby = [blocked[int(hit)] for hit in hits]
    covered = nearby[0] if len(nearby) == 1 else union_all(nearby)
    overlap = projected.intersection(covered).area
    if projected.area <= 0 or overlap / projected.area >= SAME_BUILDING_OVERLAP:
        return []
    remainder = make_valid(projected.difference(covered))
    return [
        piece
        for piece in _polygons(remainder)
        if piece.area >= MIN_FOOTPRINT_AREA_M2
    ]


def _ring_coords(ring) -> list[tuple[float, float]] | None:
    points = []
    for lon, lat in ring.coords:
        point = (float(lon), float(lat))
        if points and point == points[-1]:
            continue
        points.append(point)
    if len(points) >= 2 and points[0] == points[-1]:
        points.pop()
    if len(points) < 3:
        return None
    return points


def _rings_lonlat(piece: Polygon, metres_lon: float, metres_lat: float):
    restored = _to_lonlat(piece, metres_lon, metres_lat)
    if not isinstance(restored, Polygon):
        return None, []
    outer = _ring_coords(restored.exterior)
    holes = []
    for interior in restored.interiors:
        hole = _ring_coords(interior)
        if hole is not None:
            holes.append(hole)
    return outer, holes
