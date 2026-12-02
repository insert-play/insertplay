import assert from "node:assert/strict";
import test from "node:test";
import { interceptStorageUninstall, storageButtonPassesThrough, storageModel } from "../src/storage-model.ts";

const GIB = 1024 ** 3;
const folder = (overrides = {}) => ({
  nFolderIndex: 0,
  strFolderPath: "/home/deck/.local/share/Steam",
  strDriveName: "/home",
  nCapacity: 100 * GIB,
  nFreeSpace: 20 * GIB,
  nUsedSize: 60 * GIB,
  nAppSize: 10 * GIB,
  nDLCSize: 0,
  nWorkshopSize: 0,
  nStagedSize: 0,
  nShaderSize: 10 * GIB,
  vecApps: [{
    nAppID: 10,
    strAppName: "Native",
    nUsedSize: 10 * GIB,
    nAppSize: 10 * GIB,
    nDLCSize: 0,
    nWorkshopSize: 0,
    nStagedSize: 0,
    nShaderSize: 0,
  }],
  ...overrides,
});

const game = (overrides = {}) => ({
  id: "a",
  name: "Remote A",
  state: "installed",
  bytesTotal: 4 * GIB,
  installPath: "/home/deck/Games/InsertPlay/A",
  ...overrides,
});

test("internal drive maps only installed remote games below its content mount", () => {
  const result = storageModel(folder(), [
    game(),
    game({ id: "queued", state: "queued" }),
    game({ id: "card", installPath: "/home/deck/Games/InsertPlay/Card" }),
    game({ id: "outside", installPath: "/run/media/deck/Card/Game" }),
  ], new Map([
    ["a", 101],
    ["queued", 102],
    ["card", 103],
    ["outside", 104],
  ]), new Set(["card"]));

  assert.deepEqual(result.folder.vecApps.map((app) => app.nAppID), [10, 101]);
  assert.deepEqual([...result.appids], [101]);
  assert.equal(result.insertPlayBytes, 4 * GIB);
});

test("a remote shortcut already native in vecApps is never double-counted", () => {
  const result = storageModel(folder(), [game()], new Map([["a", 10]]), new Set());
  assert.equal(result.appCount, 0);
  assert.equal(result.folder.vecApps.length, 1);
  assert.equal(result.insertPlayBytes, 0);
});

test("InsertPlay bytes remove exactly that amount from the residual without going negative", () => {
  const base = folder();
  const residual = base.nCapacity - base.nFreeSpace - base.nUsedSize - base.nStagedSize;
  const result = storageModel(base, [game(), game({ id: "b", name: "B", bytesTotal: 3 * GIB })], new Map([["a", 101], ["b", 102]]), new Set());
  assert.equal(result.insertPlayBytes, 7 * GIB);
  assert.equal(base.nCapacity - base.nFreeSpace - (base.nUsedSize + result.insertPlayBytes), residual - result.insertPlayBytes);

  const small = storageModel(folder({ nCapacity: 25 * GIB, nFreeSpace: 5 * GIB, nUsedSize: 15 * GIB }), [game({ bytesTotal: 20 * GIB })], new Map([["a", 101]]), new Set());
  assert.equal(small.insertPlayBytes, 5 * GIB, "partially loaded or stale sizes are clamped to residual");
});

test("the Storage patch never maps the physical card drive", () => {
  const card = folder({ nFolderIndex: 7, strFolderPath: "/run/media/deck/Card", strDriveName: "/run/media/deck/Card" });
  const result = storageModel(card, [game()], new Map([["a", 101]]), new Set());
  assert.equal(result.folder, card);
});

test("a changed folder shape without vecApps passes through unchanged", () => {
  const changed = folder({ vecApps: undefined });
  const result = storageModel(changed, [game()], new Map([["a", 101]]), new Set());
  assert.equal(result.folder, changed);
  assert.equal(result.insertPlayBytes, 0);
  assert.equal(result.appCount, 0);
});

test("new appid/GUID mapping replaces the previous account snapshot", () => {
  const first = storageModel(folder(), [game()], new Map([["a", 101]]), new Set());
  const second = storageModel(folder(), [game()], new Map([["a", 202]]), new Set());
  assert.deepEqual([...first.appids], [101]);
  assert.deepEqual([...second.appids], [202]);
  assert.equal(second.folder.vecApps.at(-1).nAppID, 202);
});

test("Storage uninstall interception is limited to eligible rows and the secondary button", () => {
  const eligible = new Set([101]);
  const calls = [];
  assert.equal(interceptStorageUninstall(101, 3, eligible, (appid) => calls.push(appid)), true);
  assert.equal(interceptStorageUninstall(101, 4, eligible, (appid) => calls.push(appid)), false);
  assert.equal(interceptStorageUninstall(999, 3, eligible, (appid) => calls.push(appid)), false);
  assert.deepEqual(calls, [101]);
});

test("gamepad directional and OK events keep Steam's native row behavior", () => {
  assert.equal(storageButtonPassesThrough(1), true); // OK
  assert.equal(storageButtonPassesThrough(10), true); // down
  assert.equal(storageButtonPassesThrough(11), true); // up
  assert.equal(storageButtonPassesThrough(4), false); // move, unsupported
});
