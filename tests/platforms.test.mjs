import assert from "node:assert/strict";
import { readdirSync } from "node:fs";
import test from "node:test";
import { EXE_RETRY_MS, PLATFORMS, createPlatformLookup, platformBadge, platformOfExe } from "../src/platform-model.ts";

const ASOBI = '"/home/deck/.local/share/Steam/steamapps/common/Asobi/asobideck"';

function lookupWith({ kinds = {}, exes = {}, clock = { t: 0 } } = {}) {
  const calls = [];
  let changed = 0;
  const pending = [];
  const deps = {
    kind: (appid) => kinds[appid] ?? null,
    exe: (appid) => {
      calls.push(appid);
      const value = exes[appid];
      const promise = value instanceof Error ? Promise.reject(value) : Promise.resolve(value);
      pending.push(promise.catch(() => undefined));
      return promise;
    },
    changed: () => (changed += 1),
    now: () => clock.t,
  };
  const lookup = createPlatformLookup(deps);
  return { ...lookup, calls, changed: () => changed, settle: () => Promise.all(pending).then(() => new Promise((r) => setTimeout(r, 0))) };
}

test("every platform has an icon file", () => {
  const files = new Set(readdirSync(new URL("../assets/platform-icons/", import.meta.url)).map((f) => f.replace(/\.svg$/, "")));
  for (const [id, row] of Object.entries(PLATFORMS)) assert.ok(files.has(row.icon), `${id}: ${row.icon}.svg`);
});

test("platformBadge knows the table and nothing else", () => {
  assert.deepEqual(platformBadge("ps2"), { id: "ps2", name: "PlayStation 2", icon: "playstation", suffix: "2", height: 16 });
  assert.equal(platformBadge("wiiu").height, 12);
  assert.equal(platformBadge("n64"), null);
  assert.equal(platformBadge("toString"), null);
  assert.equal(platformBadge(null), null);
  assert.equal(platformBadge(""), null);
});

test("platformOfExe finds Asobi, quoted or not, and nothing else", () => {
  assert.equal(platformOfExe(ASOBI), "ps5");
  assert.equal(platformOfExe("/opt/Asobi/asobideck"), "ps5");
  assert.equal(platformOfExe('"/usr/bin/flatpak"'), null);
  assert.equal(platformOfExe('"/bin/bash"'), null);
  assert.equal(platformOfExe("/opt/asobideck-helper"), null);
  assert.equal(platformOfExe(undefined), null);
});

test("own shortcuts use their platform, even null, and are never looked up by executable", () => {
  const l = lookupWith({ kinds: { 10: "shortcut", 11: "shortcut" } });
  l.setOwn("registry", new Map([[10, "ps2"], [11, null]]));
  assert.equal(l.lookup(10).id, "ps2");
  assert.equal(l.lookup(11), null);
  assert.deepEqual(l.calls, []);
});

test("the source registered first wins, also after it is replaced", () => {
  const l = lookupWith();
  l.setOwn("library", new Map());
  l.setOwn("registry", new Map([[10, null], [12, "gog"]]));
  l.setOwn("library", new Map([[10, "xbox360"]]));
  assert.equal(l.lookup(10).id, "xbox360");
  assert.equal(l.lookup(12).id, "gog");
});

test("Steam's own games are steam; tools and unknown appids get nothing", () => {
  const l = lookupWith({ kinds: { 220: "steam" } });
  assert.equal(l.lookup(220).id, "steam");
  assert.equal(l.lookup(999), null);
  assert.deepEqual(l.calls, []);
});

test("another shortcut is read once by executable, then redrawn", async () => {
  const l = lookupWith({ kinds: { 20: "shortcut", 21: "shortcut" }, exes: { 20: ASOBI, 21: '"/usr/bin/flatpak"' } });
  assert.equal(l.lookup(20), undefined);
  assert.equal(l.lookup(20), undefined);
  assert.equal(l.lookup(21), undefined);
  await l.settle();
  assert.equal(l.changed(), 2);
  assert.equal(l.lookup(20).id, "ps5");
  assert.equal(l.lookup(21), null);
  assert.deepEqual(l.calls, [20, 21]);
});

test("a failed executable read is retried only after a while", async () => {
  const clock = { t: 1000 };
  const l = lookupWith({ kinds: { 30: "shortcut", 31: "shortcut" }, exes: { 30: undefined, 31: new Error("gone") }, clock });
  l.lookup(30);
  l.lookup(31);
  await l.settle();
  assert.equal(l.lookup(30), null);
  assert.equal(l.lookup(31), null);
  clock.t += EXE_RETRY_MS;
  assert.equal(l.lookup(30), undefined);
  assert.deepEqual(l.calls, [30, 31, 30]);
});
