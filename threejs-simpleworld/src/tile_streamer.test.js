import assert from "node:assert/strict";
import test from "node:test";
import * as THREE from "three";

import { mapLonLat } from "./imagery.js";
import {
  KEEP_RADIUS,
  LOAD_RADIUS,
  SESSION_BBOX,
  STREAM_SETTLE_MS,
  createBuildingMesh,
  createStreetMesh,
  createTileStreamer,
  createTreeMesh,
  createWaterMesh,
  lonLatToTile,
  lonLatToWorld,
  originFromBbox,
  MAP_SPAN,
  mapTileFor,
  mapTilesCovering,
  planTileSet,
  tileKey,
  tileToBbox,
  tilesInRadius,
  worldToLonLat,
} from "./tile_streamer.js";

const ORIGIN = originFromBbox(SESSION_BBOX);

test("a tile round-trips through longitude and latitude", () => {
  const tile = lonLatToTile(ORIGIN.lon, ORIGIN.lat, 15);
  const bounds = tileToBbox(tile.z, tile.x, tile.y);
  assert.ok(bounds.lonWest <= ORIGIN.lon && ORIGIN.lon < bounds.lonEast);
  assert.ok(bounds.latSouth <= ORIGIN.lat && ORIGIN.lat <= bounds.latNorth);
  const again = lonLatToTile((bounds.lonWest + bounds.lonEast) / 2, (bounds.latSouth + bounds.latNorth) / 2, 15);
  assert.deepEqual(again, tile);
});

test("tile centres use the same metres as the district map", () => {
  const tile = lonLatToTile(ORIGIN.lon, ORIGIN.lat, 15);
  const bounds = tileToBbox(tile.z, tile.x, tile.y);
  const lon = (bounds.lonWest + bounds.lonEast) / 2;
  const lat = (bounds.latSouth + bounds.latNorth) / 2;
  const world = lonLatToWorld(lon, lat, ORIGIN);
  const back = mapLonLat(world.x, world.z, SESSION_BBOX);
  assert.ok(Math.abs(back.longitude - lon) < 1e-9);
  assert.ok(Math.abs(back.latitude - lat) < 1e-9);
  const roundTrip = worldToLonLat(world.x, world.z, ORIGIN);
  assert.ok(Math.abs(roundTrip.longitude - lon) < 1e-9);
  assert.ok(Math.abs(roundTrip.latitude - lat) < 1e-9);
});

test("the load radius is a 3 by 3 block and the keep radius holds the ring outside it", () => {
  const center = { z: 15, x: 100, y: 200 };
  const resident = new Set(["15/100/200", "15/102/200", "15/104/200"]);
  const plan = planTileSet(center, resident);
  const loadKeys = plan.load.map(tileKey);

  assert.equal(LOAD_RADIUS, 1);
  assert.equal(KEEP_RADIUS, 2);
  assert.equal(loadKeys.length, 9);
  assert.equal(loadKeys[0], "15/100/200");
  assert.equal(loadKeys.includes("15/101/200"), true);
  assert.equal(loadKeys.includes("15/102/200"), false);
  assert.equal(plan.drop.includes("15/102/200"), false);
  assert.equal(plan.drop.includes("15/104/200"), true);
  assert.equal(plan.keepKeys.has("15/102/200"), true);
});

test("one map tile covers the 3 by 3 block around its centre", () => {
  const center = { z: 15, x: 100, y: 199 };
  const covered = mapTilesCovering(tilesInRadius(center, LOAD_RADIUS));

  assert.equal(MAP_SPAN, 3);
  assert.deepEqual(mapTileFor(center), { z: 15, x: 33, y: 66 });
  assert.deepEqual(covered, [{ z: 15, x: 33, y: 66 }]);
});

test("a building tile on a map-tile corner needs the neighbouring map tiles", () => {
  const center = { z: 15, x: 101, y: 200 };
  const covered = mapTilesCovering(tilesInRadius(center, LOAD_RADIUS));
  const keys = covered.map((tile) => `${tile.z}/${tile.x}/${tile.y}`);

  assert.deepEqual(keys.sort(), ["15/33/66", "15/33/67", "15/34/66", "15/34/67"]);
});

test("a footprint extrudes to its height in tile-local metres", () => {
  const bounds = { lonWest: 106.7, lonEast: 106.71, latSouth: 10.77, latNorth: 10.78 };
  const group = createBuildingMesh(
    [
      {
        base: 4,
        height: 18,
        outer: [
          [106.702, 10.772],
          [106.704, 10.772],
          [106.704, 10.774],
          [106.702, 10.774],
          [106.702, 10.772],
        ],
      },
    ],
    bounds,
  );
  const mesh = group.children[0];
  mesh.geometry.computeBoundingBox();
  const box = mesh.geometry.boundingBox;
  assert.ok(Math.abs(box.min.y - 4) < 1e-4);
  assert.ok(Math.abs(box.max.y - 18) < 1e-4);
  assert.equal(mesh.material.type, "MeshLambertMaterial");
  assert.equal(mesh.material.flatShading, true);
  assert.ok(box.max.x > box.min.x);
  assert.ok(box.max.z > box.min.z);
});

test("a pond becomes a water mesh above the ground", () => {
  const bounds = { lonWest: 106.7, lonEast: 106.71, latSouth: 10.77, latNorth: 10.78 };
  const group = createWaterMesh(
    [
      {
        outer: [
          [106.702, 10.772],
          [106.704, 10.772],
          [106.704, 10.774],
          [106.702, 10.774],
          [106.702, 10.772],
        ],
        holes: [],
      },
    ],
    bounds,
  );
  assert.equal(group.children.length, 1);
  assert.ok(group.children[0].position.y > 0.2);
  group.children[0].geometry.computeBoundingBox();
  const box = group.children[0].geometry.boundingBox;
  assert.ok(box.max.x > box.min.x);
  assert.ok(box.max.z !== box.min.z);
});

test("an east-west street is a ribbon of the given width, and a bridge sits higher", () => {
  const bounds = { lonWest: 106.7, lonEast: 106.71, latSouth: 10.77, latNorth: 10.78 };
  const surface = createStreetMesh(
    [{ width: 14, bridge: false, points: [[106.702, 10.775], [106.706, 10.775]] }],
    bounds,
  );
  surface.children[0].geometry.computeBoundingBox();
  const road = surface.children[0].geometry.boundingBox;
  assert.ok(Math.abs(road.max.y - 0.12) < 1e-4);
  assert.ok(Math.abs(road.max.z - road.min.z - 14) < 0.05);
  assert.ok(road.max.x > road.min.x);

  const bridge = createStreetMesh(
    [{ width: 14, bridge: true, points: [[106.702, 10.776], [106.706, 10.776]] }],
    bounds,
  );
  bridge.children[0].geometry.computeBoundingBox();
  assert.ok(Math.abs(bridge.children[0].geometry.boundingBox.max.y - 0.55) < 1e-4);
  assert.equal(bridge.children[0].material.color.getHexString(), "3a3a3a");
});

test("a tree at the tile centre stands on the local origin", () => {
  const tile = lonLatToTile(ORIGIN.lon, ORIGIN.lat, 15);
  const bounds = tileToBbox(tile.z, tile.x, tile.y);
  const lon = (bounds.lonWest + bounds.lonEast) / 2;
  const lat = (bounds.latSouth + bounds.latNorth) / 2;
  const group = createTreeMesh([{ lon, lat, height: 6, radius: 2.5 }], bounds);
  const trunks = group.getObjectByName("tree-trunks");
  const matrix = new THREE.Matrix4();
  trunks.getMatrixAt(0, matrix);
  const position = new THREE.Vector3().setFromMatrixPosition(matrix);
  assert.ok(Math.abs(position.x) < 0.05);
  assert.ok(Math.abs(position.z) < 0.05);
  assert.ok(position.y > 0.25);
});

test("tile requests wait until the camera has stopped", async () => {
  const requested = [];
  const previous = globalThis.fetch;
  globalThis.fetch = async (url) => {
    requested.push(String(url));
    return { ok: false, status: 503 };
  };
  const scene = new THREE.Scene();
  const streamer = createTileStreamer({ scene, bbox: SESSION_BBOX });
  streamer.setActive(true);
  try {
    streamer.update({ x: 0, z: 0 }, 0);
    streamer.update({ x: 40, z: 0 }, 100);
    streamer.update({ x: 40, z: 0 }, 100 + STREAM_SETTLE_MS - 1);
    assert.equal(requested.length, 0);

    streamer.update({ x: 40.2, z: 0 }, 100 + STREAM_SETTLE_MS);
    assert.ok(requested.some((url) => url.endsWith(".json")));
    assert.equal(requested.some((url) => url.endsWith(".glb")), false);

    const afterRest = requested.length;
    streamer.update({ x: 80, z: 0 }, 1000);
    streamer.update({ x: 80, z: 0 }, 1000 + STREAM_SETTLE_MS - 1);
    assert.equal(requested.length, afterRest);
  } finally {
    streamer.dispose();
    globalThis.fetch = previous;
  }
});

test("building tiles wait until their map tile has answered", async () => {
  const requested = [];
  let releaseMap;
  const mapGate = new Promise((resolve) => {
    releaseMap = resolve;
  });
  const previous = globalThis.fetch;
  globalThis.fetch = (url) => {
    const address = String(url);
    requested.push(address);
    if (address.includes("/api/map/")) {
      return mapGate.then(() => ({ ok: false, status: 500 }));
    }
    return Promise.resolve({ ok: false, status: 503 });
  };
  const scene = new THREE.Scene();
  const streamer = createTileStreamer({ scene, bbox: SESSION_BBOX });
  streamer.setActive(true);
  try {
    streamer.update({ x: 0, z: 0 }, 0);
    streamer.update({ x: 40, z: 0 }, 100);
    streamer.update({ x: 40, z: 0 }, 100 + STREAM_SETTLE_MS);
    assert.ok(requested.length > 0);
    assert.ok(requested.every((url) => url.includes("/api/map/")));

    releaseMap();
    for (let step = 0; step < 8; step += 1) {
      await new Promise((resolve) => setImmediate(resolve));
    }
    assert.ok(requested.some((url) => url.includes("/api/tiles/")));
  } finally {
    streamer.dispose();
    globalThis.fetch = previous;
  }
});
