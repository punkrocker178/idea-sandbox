import assert from "node:assert/strict";
import test from "node:test";

import { mapLonLat } from "./imagery.js";
import {
  KEEP_RADIUS,
  LOAD_RADIUS,
  SESSION_BBOX,
  lonLatToTile,
  lonLatToWorld,
  originFromBbox,
  planTileSet,
  tileKey,
  tileToBbox,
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
