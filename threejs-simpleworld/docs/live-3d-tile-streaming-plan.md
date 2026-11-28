# Live 3D Tile Streaming Mode

Keep static District 1 as the default view and add a Live Stream toggle that switches to camera-driven `z=15` 3D tile streaming backed by a caching Python tile server extending `build_district1.py`.

## Architecture

Keep the existing static `district1.glb` experience as the default on load. Add a **Static / Live Stream** mode toggle in the UI. When **Live Stream** is active, hide the static District 1 mesh and ground plane, and activate a slippy `z=15` (~1.2 km x 1.2 km) 3D tile manager in Three.js backed by a local Python HTTP tile server (`127.0.0.1:8765`, proxied through Vite `/api`).

```mermaid
flowchart LR
  subgraph client [Three.js Client]
    UI["Mode Toggle (Static vs Live)"]
    TM["TileManager (z15 grid around camera)"]
    Scene["THREE.Scene (shared origin)"]
    UI --> TM
    TM --> Scene
  end

  subgraph server [Python Tile Server]
    HTTP["ThreadingHTTPServer (:8765)"]
    Cache["Disk Cache (cache/tiles/z/x/y)"]
    Builder["Parameterized build_district1 + atlas_gap"]
    HTTP --> Cache
    HTTP --> Builder
  end

  subgraph upstreams [Upstream Data]
    Overpass["Overpass Mirrors"]
    GBA["Global Building Atlas GeoParquet"]
    Esri["Esri World Imagery Tiles"]
  end

  TM -->|"GET /api/tiles/z/x/y.glb + .json"| HTTP
  TM -->|"stitchSatellite"| Esri
  Builder --> Overpass
  Builder --> GBA
```

### Shared Coordinate System

- Anchor the session world origin `(0, 0, 0)` at the center of `DISTRICT1_BBOX` (`106.69844215, 10.77523415`) in both modes.
- Toggling between **Static** and **Live Stream** preserves the exact camera position, orbit/fly state, and placed coordinate pins without jumping.
- `osm2threejs` exports each tile `.glb` in tile-local coordinates centered on that tile's bbox (preserving float32 vertex precision even far from District 1).
- Three.js positions each tile `THREE.Group` at `(eastOffset, 0, -northOffset)` using `metersPerDegree(originLat)` from [`src/imagery.js`](../src/imagery.js).

---

## Backend Changes (Python)

### 1. Parameterize [`scripts/atlas_gap.py`](../scripts/atlas_gap.py) for Any Bbox & Warm DuckDB

- Add `atlas_parquet_urls(bbox)` to compute 5-degree Source Coop tile URLs dynamically (`<e|w><lon:03d>_<n|s><north:02d>_<e|w><east:03d>_<n|s><south:02d>.parquet`), supporting tiles crossing 5-degree boundaries and ignoring HTTP 404s over ocean tiles.
- Add a thread-local or locked reusable DuckDB connection helper so `LOAD httpfs; LOAD spatial;` runs once per worker instead of per tile request.

### 2. Parameterize [`scripts/build_district1.py`](../scripts/build_district1.py) for Tile Building

Keep `main()` producing the exact same `public/models/district1.glb` and `district1.json`, while generalizing internal functions to accept `bbox`:

- Pass `bbox: tuple[float, float, float, float] = DISTRICT1_BBOX` into `city_from_overpass(payload, bbox)`, `district_overpass_query(bbox)`, `_clip_parts(parts, bbox)`, `saigon_river_rings(payload, bbox)`, `osm_water_rings(payload, bbox)`, and `pedestrian_area_rings(payload, bbox)`.
- Include landuse/park tags (`residential`, `grass`, `meadow`, `grassland`, `park`, `garden`) in tile Overpass queries so the **Map** ground mode works in Live Stream too.
- Add `build_tile_bundle(tile_bbox)` for seamless tile edges:
  - Query Overpass and Global Building Atlas using `padded_bbox` (`tile_bbox` expanded by ~35 m / `0.00035` deg) so `apply_building_parts`, road corridors, and Atlas height fills have full neighbor context.
  - Deduplicate buildings across tile borders by keeping only buildings whose footprint centroid falls within `[min_lon, max_lon) x [min_lat, max_lat)`.
  - Filter `city.trees` to `tile_bbox` and clip street `road.centerline` polylines to `tile_bbox` via Shapely `box(*tile_bbox).intersection(...)` before calling `street_surface`.
  - Handle empty building tiles (e.g., Saigon River / parks with zero buildings) in `export_district_glb` by initializing a valid minimal glTF JSON + binary buffer when `city.buildings` is empty, then appending `water`, `trees`, and `streets` primitives.

### 3. Add Tile Server [`scripts/tile_server.py`](../scripts/tile_server.py)

Use Python stdlib `http.server.ThreadingHTTPServer` (zero extra pip packages required):

- Slippy Web Mercator conversion `tile_to_bbox(z, x, y)` (restricted to `z` in `14..16`, default `15`).
- Routes:
  - `GET /api/health` -> `{"ok": true}`
  - `GET /api/tiles/{z}/{x}/{y}.glb` -> returns cached or newly built binary GLB
  - `GET /api/tiles/{z}/{x}/{y}.json` -> returns `{ bbox, building_count, street_count, tree_count, basemap }`
- Concurrency & caching:
  - Disk cache under `.cache/tiles/{z}/{x}/{y}.glb` and `.json` (atomic temp-file write + rename).
  - Per-tile in-flight lock (`dict[(z, x, y), Lock]`) so simultaneous `.glb` and `.json` requests build the tile once.
  - `BoundedSemaphore(2)` around Overpass HTTP calls rotating across `OVERPASS_ENDPOINTS` to avoid rate-limiting.

### 4. Dev Proxy & Scripts

- Update [`vite.config.js`](../vite.config.js) to proxy `/api` to `http://127.0.0.1:8765`.
- Add `"tile-server": "py scripts/tile_server.py"` (and `"tile-server-unix": "python3 scripts/tile_server.py"`) in [`package.json`](../package.json), and add `.cache/` to `.gitignore` if present.

---

## Frontend Changes (Three.js)

### 1. Create [`src/tile_streamer.js`](../src/tile_streamer.js)

Encapsulate slippy `z=15` tile scheduling, loading, ground rendering, and disposal:

- **Coordinate helpers:**
  - `lonLatToWorld(lon, lat, origin)` and `worldToLonLat(x, z, origin)` using `metersPerDegree`.
  - `lonLatToTile(lon, lat, z = 15)` and `tileToBbox(z, x, y)`.
- **Camera-driven scheduler (`update(camera, focusPoint)`):**
  - Sample focus point on ground (`y = 0`) along camera look ray (clamped to max distance when looking toward horizon) or orbit target.
  - Compute desired tiles within `LOAD_RADIUS = 1` (3x3 = 9 tiles, ~3.6 km x 3.6 km) sorted center-out by distance; retain loaded tiles up to `KEEP_RADIUS = 2` for hysteresis before unloading.
  - Limit concurrent tile fetches (e.g., 3 active fetches) and abort stale queued tiles with `AbortController` when the camera flies past them.
- **Per-tile scene node:**
  - `THREE.Group` positioned at tile center offset `(tileEast, 0, -tileNorth)`.
  - Loads `/api/tiles/{z}/{x}/{y}.glb` via `GLTFLoader` + `recolorStreets`, and `/api/tiles/{z}/{x}/{y}.json` for stats + basemap features.
  - Creates a per-tile ground quad (`y = -0.2`) textured with `stitchSatellite(tileBounds)` and lazily rendered `createBasemapCanvas(meta.basemap, tileBounds)` matching the active `groundMode` (`satellite` vs `map`).
  - Disposes all geometries, materials, and textures when evicted beyond `KEEP_RADIUS`.
- **Aggregated stats & status callbacks:**
  - Emits live totals (`buildings`, `streets`, `trees` across currently loaded tiles) and loading progress (`Streaming tiles: 4/9 loaded`) to the HUD.

### 2. Wire Mode Toggle in [`index.html`](../index.html), [`src/style.css`](../src/style.css), and [`src/main.js`](../src/main.js)

- **[`index.html`](../index.html):** Add a mode button group (`Static` | `Live Stream`) in `#panel` above the Satellite/Map toggle.
- **[`src/main.js`](../src/main.js):**
  - Keep static `district1.glb` + `groundMesh` inside a `staticGroup` (`visible = true` by default).
  - On switching to **Live Stream**:
    - Ping `/api/health`; if unreachable, show a clear status message (`Start the Python tile server: npm run tile-server`) and stay functional.
    - Hide `staticGroup`, enable `tileStreamer`, update `#panel` heading/subtitle (`Live Stream` / dynamic coordinates), and switch `sampleMap` raycasting to intersect a mathematical horizontal ground plane (`y = 0`) so cursor readout and `Mark point` work everywhere even before a tile finishes loading.
  - On switching back to **Static**:
    - Pause `tileStreamer` (hide `streamGroup`), show `staticGroup`, and restore District 1 stats and status text.

---

## Verification & Tests

- **Python unit tests** in [`tests/test_build_district1.py`](../tests/test_build_district1.py) and `tests/test_tile_server.py`:
  - `atlas_parquet_urls` 5-degree naming for positive/negative coordinates and boundary crossings.
  - `build_tile_bundle` building centroid deduplication across two adjacent tiles (no duplicates, no dropped boundary buildings) and empty-building water tile GLB export.
  - `tile_to_bbox` Web Mercator bounds accuracy.
- **Node unit tests** in `src/tile_streamer.test.js` (added to `npm test` in [`package.json`](../package.json)):
  - Round-trip `lonLatToTile` / `tileToBbox`, tile world offset alignment with `mapLonLat`, and center-out hysteresis selection (`LOAD_RADIUS` vs `KEEP_RADIUS`).

---

## Implementation Checklist

- [ ] Parameterize `scripts/atlas_gap.py` with dynamic 5-degree GeoParquet URL lookup and reusable DuckDB spatial/httpfs connection.
- [ ] Parameterize `scripts/build_district1.py` for arbitrary tile bboxes, boundary centroid deduplication, street clipping, basemap feature extraction, and empty-building GLB export.
- [ ] Create `scripts/tile_server.py` with `ThreadingHTTPServer`, disk caching, per-tile deduplication locks, Overpass concurrency limiting, and Vite `/api` proxy config.
- [ ] Implement `src/tile_streamer.js` for camera-driven `z=15` tile scheduling, GLB + satellite/map ground loading, stats aggregation, and GPU resource disposal.
- [ ] Add `Static` / `Live Stream` UI toggle in `index.html` and wire mode switching, plane raycasting, and server health checks in `src/main.js`.
- [ ] Add `pytest` and `node:test` coverage for tile math, boundary deduplication, empty tiles, and tile scheduler hysteresis.
