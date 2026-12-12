import assert from "node:assert/strict";
import test from "node:test";
import {
  blockedByClient,
  chooseClient,
  listsByClient,
  pairByGuid,
  encodeInstalled,
  gamesKey,
  INSTALLED_KEY_PREFIX,
  markAbsent,
  MAX_PAYLOAD_BYTES,
  parseInstalled,
  payloadBytes,
  remoteTargets,
  SHORTCUT_APP_TYPE,
  unmarkAbsent,
} from "../src/remote-play-model.ts";

const DECK = "3392361644683035324";
const MACHINE = "10054235970884761913";
const ALAN_ON_DECK = 2637164141;
const CLAW_ON_DECK = 2965317476;

const games = [
  { guid: "b-claw", appid: CLAW_ON_DECK, name: "Captain Claw", installed: true },
  { guid: "a-alan", appid: ALAN_ON_DECK, name: "Alan Wake 2", installed: false },
];

test("list round-trips and the comparable key ignores order and time", () => {
  const raw = encodeInstalled(games, 1000);
  const list = parseInstalled(raw);
  assert.equal(list.v, 1);
  assert.equal(list.updated, 1000);
  assert.deepEqual(list.games.map((g) => g.guid), ["a-alan", "b-claw"]);
  assert.equal(gamesKey(list.games), gamesKey([...games].reverse()));
  assert.notEqual(encodeInstalled(games, 1000), encodeInstalled(games, 2000));
});

test("80 games stay far below the payload cap", () => {
  const many = Array.from({ length: 80 }, (_, i) => ({
    guid: crypto.randomUUID(), appid: 2_000_000_000 + i, name: `Game number ${i}`, installed: i % 2 === 0,
  }));
  const bytes = payloadBytes(encodeInstalled(many, Date.now()));
  assert.ok(bytes < 10 * 1024, `${bytes}`);
  assert.ok(bytes < MAX_PAYLOAD_BYTES);
});

test("unknown versions and garbage keep Steam's behaviour", () => {
  assert.equal(parseInstalled(null), null);
  assert.equal(parseInstalled("not json"), null);
  assert.equal(parseInstalled(JSON.stringify({ v: 2, games: [] })), null);
  const list = parseInstalled(JSON.stringify({ v: 1, games: [{ guid: "x", appid: "12" }, { guid: "y", appid: 5, installed: false }] }));
  assert.deepEqual(list.games.map((g) => g.guid), ["y"]);
});

test("only the other devices' not-installed games are blocked", () => {
  const blocked = blockedByClient(
    [
      [INSTALLED_KEY_PREFIX + DECK, encodeInstalled(games, 1)],
      [INSTALLED_KEY_PREFIX + MACHINE, encodeInstalled([{ guid: "m", appid: 42, name: "M", installed: false }], 1)],
      [INSTALLED_KEY_PREFIX + "0", encodeInstalled(games, 1)],
      [INSTALLED_KEY_PREFIX + "junk", encodeInstalled(games, 1)],
    ],
    MACHINE,
  );
  assert.deepEqual([...blocked.keys()], [DECK]);
  assert.deepEqual([...blocked.get(DECK)], [ALAN_ON_DECK]);
});

test("targets are the remote shortcuts of a blocked device only", () => {
  const blocked = new Map([[DECK, new Set([ALAN_ON_DECK, 777])]]);
  const remote = (appid, clientid, app_type = SHORTCUT_APP_TYPE) => ({
    appid, app_type, per_client_data: [{ clientid, display_status: 11, installed: true }],
  });
  const targets = remoteTargets(
    [
      remote(ALAN_ON_DECK, DECK),
      remote(CLAW_ON_DECK, DECK), // installed there
      remote(777, "999"), // same appid, other device
      remote(ALAN_ON_DECK + 1, DECK, 1), // not a shortcut
      { appid: 5, app_type: SHORTCUT_APP_TYPE, per_client_data: [{ clientid: "0" }] },
    ],
    blocked,
  );
  assert.deepEqual([...targets], [[ALAN_ON_DECK, DECK]]);
});

test("mark only rewrites the ready state, and unmark only undoes the mark", () => {
  const ready = { clientid: DECK, display_status: 11, installed: true, status_percentage: 100 };
  assert.equal(markAbsent(ready), true);
  assert.deepEqual(ready, { clientid: DECK, display_status: 14, installed: false, status_percentage: 0 });
  assert.equal(markAbsent(ready), false);
  assert.equal(unmarkAbsent(ready), true);
  assert.deepEqual(ready, { clientid: DECK, display_status: 11, installed: true, status_percentage: 100 });

  const runningThere = { clientid: DECK, display_status: 4, installed: true };
  assert.equal(markAbsent(runningThere), false);
  // Steam's own "not on that device" entry has no `installed`: never turned into "Transmitir"
  const steamAbsent = { clientid: DECK, display_status: 14 };
  assert.equal(unmarkAbsent(steamAbsent), false);
  assert.equal(unmarkAbsent(null), false);
});

test("pairing is by guid: installed copies stream, every copy is a duplicate", () => {
  const MACHINE_ALAN = 2250852920;
  const MACHINE_TD6 = 1111111111;
  const lists = listsByClient(
    [
      [INSTALLED_KEY_PREFIX + MACHINE, encodeInstalled([
        { guid: "a-alan", appid: MACHINE_ALAN, name: "Alan Wake 2 (renamed there)", installed: true },
        { guid: "td6", appid: MACHINE_TD6, name: "Test Drive 6", installed: false },
        { guid: "only-there", appid: 42, name: "Bully", installed: true },
      ], 1)],
      [INSTALLED_KEY_PREFIX + DECK, encodeInstalled(games, 1)],
    ],
    DECK,
  );
  const local = [
    { guid: "a-alan", appid: ALAN_ON_DECK, name: "Alan Wake 2", installed: false },
    { guid: "td6", appid: 4197595217, name: "Test Drive 6", installed: true },
  ];
  const { streams, duplicates } = pairByGuid(local, lists);
  assert.deepEqual([...streams], [[ALAN_ON_DECK, [{ clientid: MACHINE, remoteAppid: MACHINE_ALAN }]]]);
  assert.deepEqual([...duplicates].sort(), [MACHINE_ALAN, MACHINE_TD6].sort());
});

test("the button's client follows Steam's rule and the user's choice", () => {
  assert.equal(chooseClient(true, [MACHINE], undefined), "0");
  assert.equal(chooseClient(false, [MACHINE], undefined), MACHINE);
  assert.equal(chooseClient(false, [], undefined), "0");
  assert.equal(chooseClient(true, [MACHINE], MACHINE), MACHINE);
  assert.equal(chooseClient(false, [MACHINE], "0"), "0");
  // a choice no longer offered (device went offline) falls back
  assert.equal(chooseClient(true, [], MACHINE), "0");
});

test("without its own client id a device reads no list", () => {
  assert.equal(listsByClient([[INSTALLED_KEY_PREFIX + DECK, encodeInstalled(games, 1)]], null).size, 0);
});

test("a list holding this device's own appids pairs nothing", () => {
  const local = [{ guid: "a-alan", appid: ALAN_ON_DECK, name: "Alan Wake 2", installed: true }];
  const stale = listsByClient([[INSTALLED_KEY_PREFIX + "111", encodeInstalled(local, 1)]], DECK);
  const { streams, duplicates } = pairByGuid(local, stale);
  assert.equal(streams.size, 0);
  assert.equal(duplicates.size, 0);
});
