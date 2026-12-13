import assert from "node:assert/strict";
import test from "node:test";
import {
  combine,
  encodePlaytime,
  extrasByGuid,
  MAX_PLAYTIME_BYTES,
  nextOwnList,
  parsePlaytime,
  PLAYTIME_KEY_PREFIX,
  playtimeByClient,
  playtimeKey,
} from "../src/playtime-model.ts";

const DECK = "3392361644683035324";
const MACHINE = "10054235970884761913";
const OTHER = "777";
const CLAW = "7f26a098-e025-4f6c-ae39-a77ba0594273";
const TD6 = "15e17c97-6ed7-49ef-82df-289812fae749";

const entry = (guid, appid, minutes, base = 0, last = 0) => ({ guid, appid, minutes, base, last });
const key = (clientid) => PLAYTIME_KEY_PREFIX + clientid;
const raw = (games) => encodePlaytime(games, 1);

test("encode/parse round trip, sorted by guid", () => {
  const games = [entry(TD6, 2, 10, 0, 100), entry(CLAW, 1, 4, 3, 200)];
  const list = parsePlaytime(encodePlaytime(games, 42));
  assert.equal(list.updated, 42);
  assert.deepEqual(list.games, [entry(TD6, 2, 10, 0, 100), entry(CLAW, 1, 4, 3, 200)]);
  assert.equal(playtimeKey(games), playtimeKey([...games].reverse()));
});

test("parse rejects other versions and bad entries", () => {
  assert.equal(parsePlaytime(null), null);
  assert.equal(parsePlaytime("{"), null);
  assert.equal(parsePlaytime(JSON.stringify({ v: 2, games: [] })), null);
  const list = parsePlaytime(
    JSON.stringify({
      v: 1,
      games: [
        { guid: CLAW, appid: 1, minutes: -5, base: "x", last: 7.9 },
        { guid: CLAW, appid: 9, minutes: 50 },
        { guid: TD6, appid: 0, minutes: 50 },
        { guid: "", appid: 3, minutes: 50 },
      ],
    }),
  );
  assert.deepEqual(list.games, [entry(CLAW, 1, 0, 0, 7)]);
});

test("other devices only, by clientid", () => {
  const entries = [
    [key(DECK), raw([entry(CLAW, 1, 4)])],
    [key(MACHINE), raw([entry(CLAW, 2, 66)])],
    [key("0"), raw([entry(CLAW, 3, 1)])],
    [key("abc"), raw([entry(CLAW, 3, 1)])],
    [key(OTHER), "garbage"],
  ];
  const lists = playtimeByClient(entries, DECK);
  assert.deepEqual([...lists.keys()], [MACHINE]);
  assert.equal(playtimeByClient(entries, null).size, 0);
});

test("3 h on the Deck + 4 h on the Machine shows 7 h on both", () => {
  const deckOwn = [entry(CLAW, 1, 180, 0, 1000)];
  const machineOwn = [entry(CLAW, 2, 240, 0, 2000)];
  const onDeck = extrasByGuid(deckOwn, new Map([[MACHINE, { v: 1, updated: 0, games: machineOwn }]]));
  const onMachine = extrasByGuid(machineOwn, new Map([[DECK, { v: 1, updated: 0, games: deckOwn }]]));
  const deckPage = combine({ nPlaytimeForever: 180, rtLastTimePlayed: 1000 }, onDeck.get(CLAW));
  const machinePage = combine({ nPlaytimeForever: 240, rtLastTimePlayed: 2000 }, onMachine.get(CLAW));
  assert.deepEqual(deckPage, { nPlaytimeForever: 420, rtLastTimePlayed: 2000 });
  assert.deepEqual(machinePage, { nPlaytimeForever: 420, rtLastTimePlayed: 2000 });
});

test("three devices, base included, guid on one device only", () => {
  const others = new Map([
    [MACHINE, { v: 1, updated: 0, games: [entry(CLAW, 2, 60, 10, 50), entry(TD6, 5, 30)] }],
    [OTHER, { v: 1, updated: 0, games: [entry(CLAW, 7, 5, 0, 90)] }],
  ]);
  const extras = extrasByGuid([entry(CLAW, 1, 4, 20)], others);
  assert.deepEqual(extras.get(CLAW), { minutes: 20 + 70 + 5, last: 90 });
  assert.deepEqual(extras.get(TD6), { minutes: 30, last: 0 });
  assert.equal(extras.has("nope"), false);
});

test("combine leaves details alone without extra", () => {
  const d = { nPlaytimeForever: 4, rtLastTimePlayed: 10, other: true };
  assert.equal(combine(d, undefined), d);
  assert.deepEqual(combine(d, { minutes: 0, last: 0 }), { nPlaytimeForever: 4, rtLastTimePlayed: 10, other: true });
  assert.deepEqual(combine({ nPlaytimeForever: 4, rtLastTimePlayed: 99 }, { minutes: 6, last: 10 }), {
    nPlaytimeForever: 10,
    rtLastTimePlayed: 99,
  });
});

test("own list: new guid, same appid, never lower", () => {
  const current = new Map([
    [CLAW, { appid: 1, playtime: { minutes: 10, last: 300 } }],
    [TD6, { appid: 2, playtime: { minutes: 3, last: 0 } }],
  ]);
  const next = nextOwnList([entry(CLAW, 1, 12, 5, 200)], current);
  assert.deepEqual(
    next.sort((a, b) => (a.guid < b.guid ? -1 : 1)),
    [entry(TD6, 2, 3, 0, 0), entry(CLAW, 1, 12, 5, 300)].sort((a, b) => (a.guid < b.guid ? -1 : 1)),
  );
});

test("own list: a recreated shortcut keeps the old minutes in base", () => {
  const next = nextOwnList([entry(CLAW, 1, 40, 5, 500)], new Map([[CLAW, { appid: 9, playtime: { minutes: 0, last: 0 } }]]));
  assert.deepEqual(next, [entry(CLAW, 9, 0, 45, 500)]);
  // the shown total on this device: Steam's 0 + base 45
  const extras = extrasByGuid(next, new Map());
  assert.equal(combine({ nPlaytimeForever: 0, rtLastTimePlayed: 0 }, extras.get(CLAW)).nPlaytimeForever, 45);
});

test("own list: a guid without a shortcut now stays published", () => {
  const next = nextOwnList([entry(CLAW, 1, 40)], new Map());
  assert.deepEqual(next, [entry(CLAW, 1, 40)]);
});

test("400 games fit the limit", () => {
  const games = Array.from({ length: 400 }, (_, i) =>
    entry(`${String(i).padStart(8, "0")}-e025-4f6c-ae39-a77ba0594273`, 2_000_000_000 + i, 99999, 99999, 1797159675),
  );
  assert.ok(new TextEncoder().encode(encodePlaytime(games, Date.now())).length < MAX_PLAYTIME_BYTES);
});
