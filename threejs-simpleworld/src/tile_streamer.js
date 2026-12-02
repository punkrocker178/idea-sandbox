import * as THREE from "three";

import { ROAD_COLOR, createBasemapCanvas } from "./basemap.js";
import { metersPerDegree, stitchSatellite } from "./imagery.js";

/** District 1 box. The live and static views share its centre as the world origin. */
export const SESSION_BBOX = [106.6816889, 10.753519, 106.7151954, 10.7969493];

export const STREAM_ZOOM = 15;
export const LOAD_RADIUS = 1;
export const KEEP_RADIUS = 2;
/** One map tile covers this many building tiles on each side. */
export const MAP_SPAN = 3;
/** Wait this long after the last real camera move before requesting tiles. */
export const STREAM_SETTLE_MS = 400;
/** Motion smaller than this, in metres, counts as stopped. */
export const STREAM_MOVE_METRES = 1;
const WATER_COLOR = "#2a6cb3";
const TREE_COLOR = "#3c8f4a";
const BUILDING_COLOR = "#d7cfc3";
const WATER_Y = 0.35;
const TREE_Y = 0.25;
const STREET_Y = 0.12;
const BRIDGE_Y = 0.55;
const MAX_STREET_WIDTH = 30;
const MAX_MAP_FETCHES = 2;
const MAX_DETAIL_FETCHES = 2;

export function originFromBbox(bbox) {
  return {
    lon: (bbox[0] + bbox[2]) / 2,
    lat: (bbox[1] + bbox[3]) / 2,
  };
}

/** Session metres. +X east, +Z south, from a longitude/latitude origin. */
export function lonLatToWorld(lon, lat, origin) {
  const { mLon, mLat } = metersPerDegree(origin.lat);
  return {
    x: (lon - origin.lon) * mLon,
    z: -((lat - origin.lat) * mLat),
  };
}

export function worldToLonLat(x, z, origin) {
  const { mLon, mLat } = metersPerDegree(origin.lat);
  return {
    longitude: origin.lon + x / mLon,
    latitude: origin.lat - z / mLat,
  };
}

export function lonLatToTile(lon, lat, zoom = STREAM_ZOOM) {
  const n = 2 ** zoom;
  const latRad = (lat * Math.PI) / 180;
  const wrapped = Math.floor(((lon + 180) / 360) * n);
  const x = ((wrapped % n) + n) % n;
  let y = Math.floor(
    ((1 - Math.log(Math.tan(latRad) + 1 / Math.cos(latRad)) / Math.PI) / 2) * n,
  );
  y = Math.min(n - 1, Math.max(0, y));
  return { z: zoom, x, y };
}

function tileLatitude(row, n) {
  const mercator = Math.PI * (1 - (2 * row) / n);
  return (Math.atan(Math.sinh(mercator)) * 180) / Math.PI;
}

export function tileToBbox(z, x, y) {
  const n = 2 ** z;
  return {
    lonWest: (x / n) * 360 - 180,
    lonEast: ((x + 1) / n) * 360 - 180,
    latNorth: tileLatitude(y, n),
    latSouth: tileLatitude(y + 1, n),
  };
}

export function tileKey(tile) {
  return `${tile.z}/${tile.x}/${tile.y}`;
}

/** Map-tile index for a building tile. A map tile is a 3 by 3 block. */
export function mapTileFor(tile, span = MAP_SPAN) {
  return {
    z: tile.z,
    x: Math.floor(tile.x / span),
    y: Math.floor(tile.y / span),
  };
}

export function mapTileKey(tile) {
  return `map/${tile.z}/${tile.x}/${tile.y}`;
}

/** Unique map tiles covering ``tiles``, in the order those tiles arrive. */
export function mapTilesCovering(tiles, span = MAP_SPAN) {
  const seen = new Set();
  const maps = [];
  for (const tile of tiles) {
    const map = mapTileFor(tile, span);
    const key = mapTileKey(map);
    if (seen.has(key)) continue;
    seen.add(key);
    maps.push(map);
  }
  return maps;
}

export function tilesInRadius(center, radius) {
  const n = 2 ** center.z;
  const tiles = [];
  for (let dx = -radius; dx <= radius; dx += 1) {
    for (let dy = -radius; dy <= radius; dy += 1) {
      const y = center.y + dy;
      if (y < 0 || y >= n) continue;
      const wrapped = center.x + dx;
      const x = ((wrapped % n) + n) % n;
      const chebyshev = Math.max(Math.abs(dx), Math.abs(dy));
      tiles.push({
        z: center.z,
        x,
        y,
        chebyshev,
        distance: Math.hypot(dx, dy),
      });
    }
  }
  tiles.sort((a, b) => a.chebyshev - b.chebyshev || a.distance - b.distance || a.y - b.y || a.x - b.x);
  return tiles;
}

/**
 * Tiles to fetch (load radius) and loaded tiles to drop (outside the keep radius).
 * `residentKeys` is the set of tiles already loaded, queued, or in flight.
 */
export function planTileSet(center, residentKeys, { loadRadius = LOAD_RADIUS, keepRadius = KEEP_RADIUS } = {}) {
  const load = tilesInRadius(center, loadRadius);
  const keepKeys = new Set(tilesInRadius(center, keepRadius).map(tileKey));
  const drop = [];
  for (const key of residentKeys) {
    if (!keepKeys.has(key)) drop.push(key);
  }
  return { load, drop, keepKeys };
}

function textureFromCanvas(canvas) {
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

function tileCenter(bounds) {
  return {
    lon: (bounds.lonWest + bounds.lonEast) / 2,
    lat: (bounds.latSouth + bounds.latNorth) / 2,
  };
}

function localGround(bounds) {
  const center = tileCenter(bounds);
  const { mLon, mLat } = metersPerDegree(center.lat);
  const x0 = (bounds.lonWest - center.lon) * mLon;
  const x1 = (bounds.lonEast - center.lon) * mLon;
  const zSouth = -((bounds.latSouth - center.lat) * mLat);
  const zNorth = -((bounds.latNorth - center.lat) * mLat);
  const y = -0.2;
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute(
    "position",
    new THREE.Float32BufferAttribute(
      [x0, y, zSouth, x1, y, zSouth, x1, y, zNorth, x0, y, zNorth],
      3,
    ),
  );
  geometry.setAttribute("uv", new THREE.Float32BufferAttribute([0, 0, 1, 0, 1, 1, 0, 1], 2));
  geometry.setIndex([0, 1, 2, 0, 2, 3]);
  geometry.computeVertexNormals();
  return new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({ color: "#e6dfd3" }));
}

function disposeTileObject(group) {
  const materials = new Set();
  group.traverse((child) => {
    child.geometry?.dispose();
    const list = Array.isArray(child.material) ? child.material : [child.material];
    for (const material of list) {
      if (material) materials.add(material);
    }
  });
  for (const material of materials) material.dispose();
}

/** Metres from the tile centre. +X east, +Z south, matching the building GLB. */
export function lonLatToTileLocal(lon, lat, bounds) {
  const center = tileCenter(bounds);
  const { mLon, mLat } = metersPerDegree(center.lat);
  return {
    x: (lon - center.lon) * mLon,
    z: -((lat - center.lat) * mLat),
    east: (lon - center.lon) * mLon,
    north: (lat - center.lat) * mLat,
  };
}

function openRing(ring) {
  if (!Array.isArray(ring) || ring.length < 3) return null;
  const last = ring.length - 1;
  const closed = ring[0][0] === ring[last][0] && ring[0][1] === ring[last][1];
  const body = closed ? ring.slice(0, -1) : ring.slice();
  return body.length >= 3 ? body : null;
}

function ringVectors(ring, bounds) {
  const open = openRing(ring);
  if (!open) return null;
  return open.map(([lon, lat]) => {
    const { east, north } = lonLatToTileLocal(lon, lat, bounds);
    return new THREE.Vector2(east, north);
  });
}

function pushBuildingVertex(positions, east, y, north) {
  positions.push(east, y, -north);
}

/** One LOD1 mesh for every footprint. `height` is the roof, `base` the floor. */
export function createBuildingMesh(buildings, bounds) {
  const positions = [];
  const indices = [];
  for (const building of buildings || []) {
    const outer = ringVectors(building?.outer, bounds);
    if (!outer || outer.length < 3) continue;
    const holes = [];
    for (const hole of building.holes || []) {
      const ring = ringVectors(hole, bounds);
      if (ring && ring.length >= 3) holes.push(ring);
    }
    let faces;
    try {
      faces = THREE.ShapeUtils.triangulateShape(outer, holes);
    } catch {
      continue;
    }
    if (!faces?.length) continue;
    const base = Number.isFinite(building.base) ? building.base : 0;
    const height = Number(building.height);
    const top = Number.isFinite(height) && height > base ? height : base + 3;
    const rings = [outer, ...holes];
    const ringStarts = [];
    const floorIndex = positions.length / 3;
    for (const ring of rings) {
      ringStarts.push(positions.length / 3);
      for (const point of ring) pushBuildingVertex(positions, point.x, base, point.y);
    }
    const topShift = positions.length / 3 - floorIndex;
    for (const ring of rings) {
      for (const point of ring) pushBuildingVertex(positions, point.x, top, point.y);
    }
    for (const [a, b, c] of faces) {
      indices.push(floorIndex + a + topShift, floorIndex + b + topShift, floorIndex + c + topShift);
      indices.push(floorIndex + a, floorIndex + c, floorIndex + b);
    }
    rings.forEach((ring, ringIndex) => {
      const start = ringStarts[ringIndex];
      for (let index = 0; index < ring.length; index += 1) {
        const next = (index + 1) % ring.length;
        const a = start + index;
        const b = start + next;
        indices.push(a, b, b + topShift, a, b + topShift, a + topShift);
      }
    });
  }

  const group = new THREE.Group();
  group.name = "buildings";
  if (!indices.length) return group;
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  geometry.setIndex(indices);
  const mesh = new THREE.Mesh(
    geometry,
    new THREE.MeshLambertMaterial({
      name: "buildings",
      color: BUILDING_COLOR,
      flatShading: true,
      side: THREE.DoubleSide,
    }),
  );
  mesh.name = "buildings";
  group.add(mesh);
  return group;
}

function traceRing(path, ring, bounds) {
  ring.forEach(([lon, lat], index) => {
    const { east, north } = lonLatToTileLocal(lon, lat, bounds);
    if (index === 0) path.moveTo(east, north);
    else path.lineTo(east, north);
  });
}

/** Flat water polygons in tile-local space, sitting just above the ground. */
export function createWaterMesh(rings, bounds) {
  const group = new THREE.Group();
  group.name = "water";
  const material = new THREE.MeshLambertMaterial({
    color: WATER_COLOR,
    flatShading: true,
    side: THREE.DoubleSide,
  });
  for (const feature of rings || []) {
    const outer = openRing(feature?.outer);
    if (!outer) continue;
    const shape = new THREE.Shape();
    traceRing(shape, outer, bounds);
    for (const hole of feature.holes || []) {
      const points = openRing(hole);
      if (!points) continue;
      const path = new THREE.Path();
      traceRing(path, points, bounds);
      shape.holes.push(path);
    }
    const geometry = new THREE.ShapeGeometry(shape);
    geometry.rotateX(-Math.PI / 2);
    const mesh = new THREE.Mesh(geometry, material);
    mesh.name = "water";
    mesh.position.y = WATER_Y;
    group.add(mesh);
  }
  if (!group.children.length) material.dispose();
  return group;
}

function cleanCenterline(points) {
  const cleaned = [];
  for (const point of points) {
    const last = cleaned[cleaned.length - 1];
    if (!last || Math.hypot(point[0] - last[0], point[1] - last[1]) > 0.05) cleaned.push(point);
  }
  let closed = false;
  if (
    cleaned.length >= 3 &&
    Math.hypot(cleaned[0][0] - cleaned[cleaned.length - 1][0], cleaned[0][1] - cleaned[cleaned.length - 1][1]) <= 0.05
  ) {
    cleaned.pop();
    closed = true;
  }
  return { points: cleaned, closed };
}

function leftNormal(start, end) {
  const dx = end[0] - start[0];
  const dy = end[1] - start[1];
  const length = Math.hypot(dx, dy) || 1;
  return [-dy / length, dx / length];
}

function leftOffsets(points, closed) {
  const count = points.length;
  const at = (index) => points[((index % count) + count) % count];
  const offsets = [];
  for (let index = 0; index < count; index += 1) {
    if (!closed && index === 0) {
      offsets.push(leftNormal(points[0], points[1]));
      continue;
    }
    if (!closed && index === count - 1) {
      offsets.push(leftNormal(points[count - 2], points[count - 1]));
      continue;
    }
    const incoming = leftNormal(closed ? at(index - 1) : points[index - 1], points[index]);
    const outgoing = leftNormal(points[index], closed ? at(index + 1) : points[index + 1]);
    const mx = incoming[0] + outgoing[0];
    const my = incoming[1] + outgoing[1];
    const length = Math.hypot(mx, my);
    if (length < 1e-6) {
      offsets.push(incoming);
      continue;
    }
    const unit = [mx / length, my / length];
    const dot = incoming[0] * unit[0] + incoming[1] * unit[1];
    offsets.push(dot < 0.5 ? incoming : [unit[0] / dot, unit[1] / dot]);
  }
  return offsets;
}

/** Dark gray street ribbons in tile-local space. Bridges sit above the water. */
export function createStreetMesh(roads, bounds) {
  const positions = [];
  const indices = [];
  for (const road of roads || []) {
    const projected = [];
    for (const pair of road?.points || []) {
      if (!Array.isArray(pair) || pair.length < 2) continue;
      if (!Number.isFinite(pair[0]) || !Number.isFinite(pair[1])) continue;
      const local = lonLatToTileLocal(pair[0], pair[1], bounds);
      projected.push([local.east, local.north]);
    }
    const { points, closed } = cleanCenterline(projected);
    if (points.length < 2) continue;
    const width = Math.min(MAX_STREET_WIDTH, Math.max(Number(road.width) || 0.5, 0.5));
    const half = width / 2;
    const elevation = road.bridge ? BRIDGE_Y : STREET_Y;
    const base = positions.length / 3;
    const offsets = leftOffsets(points, closed);
    points.forEach(([east, north], index) => {
      const [nx, ny] = offsets[index];
      positions.push(east + nx * half, elevation, -(north + ny * half));
      positions.push(east - nx * half, elevation, -(north - ny * half));
    });
    const segmentCount = closed ? points.length : points.length - 1;
    for (let index = 0; index < segmentCount; index += 1) {
      const next = (index + 1) % points.length;
      const leftIndex = base + index * 2;
      const rightIndex = leftIndex + 1;
      const nextLeft = base + next * 2;
      const nextRight = nextLeft + 1;
      indices.push(leftIndex, rightIndex, nextLeft, rightIndex, nextRight, nextLeft);
    }
  }

  const group = new THREE.Group();
  group.name = "streets";
  if (!indices.length) return group;
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  geometry.setIndex(indices);
  const mesh = new THREE.Mesh(
    geometry,
    new THREE.MeshLambertMaterial({
      name: "streets",
      color: ROAD_COLOR,
      flatShading: true,
      side: THREE.DoubleSide,
    }),
  );
  mesh.name = "streets";
  group.add(mesh);
  return group;
}

/** Instanced trunks and crowns for OSM tree points. */
export function createTreeMesh(trees, bounds) {
  const group = new THREE.Group();
  group.name = "trees";
  const list = (trees || []).filter((tree) => Number.isFinite(tree?.lon) && Number.isFinite(tree?.lat));
  if (!list.length) return group;

  const trunks = new THREE.InstancedMesh(
    new THREE.CylinderGeometry(0.5, 0.5, 1, 4),
    new THREE.MeshLambertMaterial({ color: "#5c4632", flatShading: true }),
    list.length,
  );
  const crowns = new THREE.InstancedMesh(
    new THREE.ConeGeometry(1, 1, 6),
    new THREE.MeshLambertMaterial({ color: TREE_COLOR, flatShading: true }),
    list.length,
  );
  trunks.name = "tree-trunks";
  crowns.name = "tree-crowns";
  trunks.frustumCulled = false;
  crowns.frustumCulled = false;

  const dummy = new THREE.Object3D();
  list.forEach((tree, index) => {
    const local = lonLatToTileLocal(tree.lon, tree.lat, bounds);
    const height = tree.height > 0 ? tree.height : 6;
    const radius = tree.radius > 0 ? tree.radius : 2.5;
    const trunkH = Math.min(2.2, height * 0.38);
    dummy.position.set(local.x, TREE_Y + trunkH / 2, local.z);
    dummy.scale.set(0.32, trunkH, 0.32);
    dummy.rotation.set(0, 0, 0);
    dummy.updateMatrix();
    trunks.setMatrixAt(index, dummy.matrix);

    const crownH = height * 0.62;
    dummy.position.set(local.x, TREE_Y + height * 0.38 + crownH / 2, local.z);
    dummy.scale.set(radius, crownH, radius);
    dummy.updateMatrix();
    crowns.setMatrixAt(index, dummy.matrix);
  });
  trunks.instanceMatrix.needsUpdate = true;
  crowns.instanceMatrix.needsUpdate = true;
  group.add(trunks, crowns);
  return group;
}

function boundsFromBbox(bbox) {
  const [lonWest, latSouth, lonEast, latNorth] = bbox;
  return { lonWest, latSouth, lonEast, latNorth };
}

export function createTileStreamer({ scene, bbox, onStats, onStatus }) {
  const origin = originFromBbox(bbox);
  const root = new THREE.Group();
  root.name = "stream";
  root.visible = false;
  scene.add(root);

  const maps = new Map();
  const details = new Map();
  const mapInflight = new Map();
  const detailInflight = new Map();
  const mapQueued = new Set();
  const detailQueued = new Set();
  const mapQueue = [];
  const detailQueue = [];
  const mapFailed = new Set();
  let wantedMaps = new Set();
  let wantedDetails = new Set();
  let detailTiles = [];
  let active = false;
  let groundMode = "satellite";
  let mapFetching = 0;
  let detailFetching = 0;
  let anchor = null;
  let stillSince = 0;
  let awaitingRest = false;

  function applyGround(record) {
    const texture = groundMode === "map" ? record.mapTexture : record.satelliteTexture;
    record.ground.material.map = texture || record.mapTexture || null;
    record.ground.material.color.set(record.ground.material.map ? "#ffffff" : "#e6dfd3");
    record.ground.material.needsUpdate = true;
  }

  function snapshot() {
    let buildings = 0;
    let streets = 0;
    let trees = 0;
    let mapsReady = 0;
    let detailsReady = 0;
    for (const [key, record] of maps) {
      if (!record.meta) continue;
      streets += Number(record.meta.street_count) || 0;
      if (wantedMaps.has(key)) mapsReady += 1;
    }
    for (const [key, record] of details) {
      if (!record.meta) continue;
      buildings += Number(record.meta.building_count) || 0;
      trees += Number(record.meta.tree_count) || 0;
      if (wantedDetails.has(key)) detailsReady += 1;
    }
    const pending = mapFetching + mapQueued.size + detailFetching + detailQueued.size;
    const stats = {
      buildings,
      streets,
      trees,
      ready: detailsReady,
      total: wantedDetails.size,
      pending,
      mapsReady,
      mapsTotal: wantedMaps.size,
    };
    onStats?.(stats);
    if (!active) return stats;
    if (pending > 0) {
      onStatus?.(
        `Map ${mapsReady}/${wantedMaps.size} · buildings ${detailsReady}/${wantedDetails.size}`,
      );
    } else if (mapsReady > 0 || detailsReady > 0) onStatus?.("ready");
    return stats;
  }

  function dropGroup(record) {
    if (!record) return;
    root.remove(record.group);
    disposeTileObject(record.group);
    record.satelliteTexture?.dispose();
    record.mapTexture?.dispose();
  }

  function cancelMap(key) {
    wantedMaps.delete(key);
    mapFailed.delete(key);
    mapQueued.delete(key);
    mapInflight.get(key)?.abort();
    mapInflight.delete(key);
    const record = maps.get(key);
    dropGroup(record);
    maps.delete(key);
  }

  function cancelDetail(key) {
    wantedDetails.delete(key);
    detailQueued.delete(key);
    detailInflight.get(key)?.abort();
    detailInflight.delete(key);
    const record = details.get(key);
    dropGroup(record);
    details.delete(key);
  }

  function enqueueMap(tile) {
    const key = mapTileKey(tile);
    if (maps.has(key) || mapInflight.has(key) || mapQueued.has(key) || !wantedMaps.has(key)) return false;
    mapQueued.add(key);
    mapQueue.push(tile);
    pumpMaps();
    return true;
  }

  function enqueueDetail(tile) {
    const key = tileKey(tile);
    const mapKey = mapTileKey(mapTileFor(tile));
    if (details.has(key) || detailInflight.has(key) || detailQueued.has(key) || !wantedDetails.has(key)) {
      return false;
    }
    if (!maps.has(mapKey) && !mapFailed.has(mapKey)) return false;
    detailQueued.add(key);
    detailQueue.push(tile);
    pumpDetails();
    return true;
  }

  function releaseDetails() {
    for (const tile of detailTiles) enqueueDetail(tile);
  }

  function pumpMaps() {
    while (mapFetching < MAX_MAP_FETCHES && mapQueue.length) {
      const tile = mapQueue.shift();
      const key = mapTileKey(tile);
      if (!mapQueued.has(key) || !wantedMaps.has(key)) {
        mapQueued.delete(key);
        continue;
      }
      mapQueued.delete(key);
      startMap(tile);
    }
  }

  function pumpDetails() {
    while (detailFetching < MAX_DETAIL_FETCHES && detailQueue.length) {
      const tile = detailQueue.shift();
      const key = tileKey(tile);
      if (!detailQueued.has(key) || !wantedDetails.has(key)) {
        detailQueued.delete(key);
        continue;
      }
      detailQueued.delete(key);
      startDetail(tile);
    }
  }

  function place(group, bounds) {
    const center = tileCenter(bounds);
    const world = lonLatToWorld(center.lon, center.lat, origin);
    group.position.set(world.x, 0, world.z);
  }

  async function startMap(tile) {
    const key = mapTileKey(tile);
    const controller = new AbortController();
    mapInflight.set(key, controller);
    mapFetching += 1;
    let failed = false;
    try {
      const response = await fetch(`/api/map/${tile.z}/${tile.x}/${tile.y}.json`, {
        signal: controller.signal,
      });
      if (!response.ok) throw new Error(`Map ${key} failed (${response.status})`);
      const meta = await response.json();
      if (controller.signal.aborted || !wantedMaps.has(key)) return;
      const bounds = boundsFromBbox(meta.bbox);
      const group = new THREE.Group();
      group.name = `map-${tile.z}/${tile.x}/${tile.y}`;
      place(group, bounds);
      const ground = localGround(bounds);
      ground.name = "ground";
      group.add(ground, createWaterMesh(meta.water, bounds), createStreetMesh(meta.basemap?.roads, bounds));
      const record = {
        group,
        ground,
        meta,
        satelliteTexture: null,
        mapTexture: null,
      };
      if (meta.basemap) record.mapTexture = textureFromCanvas(createBasemapCanvas(meta.basemap, bounds));
      mapFailed.delete(key);
      maps.set(key, record);
      root.add(group);
      applyGround(record);
      stitchSatellite(bounds)
        .then((canvas) => {
          if (controller.signal.aborted || maps.get(key) !== record) return;
          record.satelliteTexture = textureFromCanvas(canvas);
          applyGround(record);
        })
        .catch(() => {});
    } catch (error) {
      if (error?.name === "AbortError") return;
      failed = true;
      mapFailed.add(key);
    } finally {
      mapFetching -= 1;
      mapInflight.delete(key);
      releaseDetails();
      if (failed) onStatus?.(`Map ${tile.z}/${tile.x}/${tile.y} failed. Buildings still load.`, true);
      else snapshot();
      pumpMaps();
    }
  }

  async function startDetail(tile) {
    const key = tileKey(tile);
    const controller = new AbortController();
    detailInflight.set(key, controller);
    detailFetching += 1;
    try {
      const response = await fetch(`/api/tiles/${key}.json`, { signal: controller.signal });
      if (!response.ok) throw new Error(`Tile ${key} failed (${response.status})`);
      const meta = await response.json();
      if (controller.signal.aborted || !wantedDetails.has(key)) return;
      const bounds = tileToBbox(tile.z, tile.x, tile.y);
      const group = new THREE.Group();
      group.name = `tile-${key}`;
      place(group, bounds);
      group.add(createBuildingMesh(meta.buildings, bounds), createTreeMesh(meta.trees, bounds));
      details.set(key, { group, meta });
      root.add(group);
    } catch (error) {
      if (error?.name === "AbortError") return;
      onStatus?.(`Tile ${key} failed. The rest of the stream continues.`, true);
    } finally {
      detailFetching -= 1;
      detailInflight.delete(key);
      snapshot();
      pumpDetails();
    }
  }

  return {
    root,
    get active() {
      return active;
    },
    setActive(value) {
      active = Boolean(value);
      root.visible = active;
      if (!active) {
        anchor = null;
        awaitingRest = false;
      }
    },
    setGroundMode(mode) {
      groundMode = mode === "map" ? "map" : "satellite";
      for (const record of maps.values()) applyGround(record);
    },
    update(focus, now = performance.now()) {
      if (!active || !focus) return;
      const moved =
        !anchor || Math.hypot(focus.x - anchor.x, focus.z - anchor.z) > STREAM_MOVE_METRES;
      if (moved) {
        const hadAnchor = anchor != null;
        anchor = { x: focus.x, z: focus.z };
        stillSince = now;
        if (hadAnchor && !awaitingRest) onStatus?.("Camera moving. Tiles load when it stops.");
        awaitingRest = true;
        return;
      }
      if (!awaitingRest || now - stillSince < STREAM_SETTLE_MS) return;
      awaitingRest = false;
      const { longitude, latitude } = worldToLonLat(focus.x, focus.z, origin);
      const center = lonLatToTile(longitude, latitude, STREAM_ZOOM);
      const detailResident = new Set([...details.keys(), ...detailInflight.keys(), ...detailQueued]);
      const plan = planTileSet(center, detailResident);
      wantedDetails = new Set(plan.load.map(tileKey));
      detailTiles = plan.load;
      for (const key of plan.drop) cancelDetail(key);

      const mapLoad = mapTilesCovering(plan.load);
      const mapKeep = new Set(mapTilesCovering(tilesInRadius(center, KEEP_RADIUS)).map(mapTileKey));
      const mapResident = new Set([...maps.keys(), ...mapInflight.keys(), ...mapQueued]);
      wantedMaps = new Set(mapLoad.map(mapTileKey));
      for (const key of mapResident) {
        if (!mapKeep.has(key)) cancelMap(key);
      }
      for (const tile of mapLoad) enqueueMap(tile);
      releaseDetails();
      snapshot();
    },
    dispose() {
      for (const key of [...maps.keys(), ...mapInflight.keys(), ...mapQueued]) cancelMap(key);
      for (const key of [...details.keys(), ...detailInflight.keys(), ...detailQueued]) cancelDetail(key);
      scene.remove(root);
    },
  };
}
