// Playtime shared between InsertPlay devices: each plugin publishes Steam's count of its own
// shortcuts in Steam's cloud config storage, and its game pages show the sum of every device.
// Rules in playtime-model.ts; measurements in docs/steam-api-notes.md ("Playtime of shortcuts").
// All of it is in memory: Steam's own counts are never written, and unload shows them again.

import { logAdd } from "./backend";
import {
  combine,
  encodePlaytime,
  Extra,
  extrasByGuid,
  LocalPlaytime,
  MAX_PLAYTIME_BYTES,
  nextOwnList,
  parsePlaytime,
  PLAYTIME_KEY_PREFIX,
  playtimeByClient,
  playtimeKey,
  PlaytimeEntry,
  PlaytimeList,
} from "./playtime-model";
import {
  cloudEntries,
  cloudGet,
  cloudReady,
  cloudStore,
  localPlaytime,
  onCloudChange,
  refreshAppDetails,
  remotePlayClientId,
  waitForLibrary,
  wrapAppDetails,
} from "./steam";

export interface PlaytimeGame {
  guid: string;
  appid: number;
}

/** Measured: a closing game's details already carry the new count; a short wait covers a
 *  slower Steam. */
const AFTER_CLOSE_MS = 3_000;

let running = false;
/** Set when the start found this device's id and list: publishing waits for it. */
let ready = false;
let selfClientId: string | null = null;
/** This device's shortcuts (guid ↔ appid), as `readTabs` last gave them. */
let games: PlaytimeGame[] = [];
let guidOf = new Map<number, string>();
/** This device's list as published (or read back from the cloud at start); `null` = not read. */
let own: PlaytimeEntry[] | null = null;
let others = new Map<string, PlaytimeList>();
let extras = new Map<string, Extra>();
let stopCloud: (() => void) | null = null;
let unwrap: (() => void) | null = null;
let dirty = false;
/** Whether this session already published (or found nothing to change). */
let publishedOnce = false;
let publishing: Promise<void> | null = null;
const reported = new Set<string>();

function reportOnce(what: string, err: unknown): void {
  const detail = err instanceof Error ? err.message : String(err);
  const key = `${what}: ${detail}`;
  if (reported.has(key)) return;
  reported.add(key);
  void logAdd("error", `playtime: ${key}`).catch(() => undefined);
}

/** Adds the other devices to a details object of one of the plugin's shortcuts. */
function adjust(appid: number, details: any): void {
  const guid = guidOf.get(appid);
  if (guid) combine(details, extras.get(guid));
}

/** Recomputes the sums and re-asks Steam for the open pages whose sum changed (all of them
 *  with `all`, when the shortcuts changed). */
function recompute(all = false): void {
  const before = new Map(extras);
  extras = extrasByGuid(own ?? [], others);
  for (const { guid, appid } of games) {
    const a = before.get(guid);
    const b = extras.get(guid);
    if (all || a?.minutes !== b?.minutes || a?.last !== b?.last) {
      try {
        refreshAppDetails(appid);
      } catch (err) {
        reportOnce("refresh", err);
      }
    }
  }
}

function readOthers(): void {
  try {
    others = playtimeByClient(cloudEntries(PLAYTIME_KEY_PREFIX), selfClientId);
    recompute();
  } catch (err) {
    reportOnce("read", err);
  }
}

export async function startPlaytime(): Promise<void> {
  if (running) return;
  running = true;
  try {
    await waitForLibrary();
    const start = Date.now();
    while (running && !cloudReady()) {
      if (Date.now() - start > 60_000) throw new Error("Steam cloud storage did not load");
      await new Promise((r) => setTimeout(r, 500));
    }
  } catch (err) {
    reportOnce("start", err);
  }
  // without its own id the device would count its own list as another device's
  for (let tries = 0; running && !selfClientId && tries < 60; tries++) {
    try {
      selfClientId = await remotePlayClientId();
    } catch (err) {
      reportOnce("clientid", err);
    }
    if (!selfClientId) await new Promise((r) => setTimeout(r, 1000));
  }
  if (!running) return;
  if (!selfClientId) {
    reportOnce("clientid", "Remote Play client id unknown");
    return;
  }
  try {
    own = parsePlaytime(await cloudGet(PLAYTIME_KEY_PREFIX + selfClientId))?.games ?? [];
  } catch (err) {
    reportOnce("read own", err);
    own = null;
  }
  try {
    unwrap = wrapAppDetails(adjust);
  } catch (err) {
    reportOnce("wrap", err);
  }
  try {
    stopCloud = onCloudChange((keys) => {
      if (keys.some((k) => k.startsWith(PLAYTIME_KEY_PREFIX))) readOthers();
    });
  } catch (err) {
    reportOnce("notifications", err);
  }
  readOthers();
  ready = true;
  if (dirty) void flush();
}

/** The plugin's shortcuts on this device (from the registry): published at load and whenever
 *  the list changes. */
export function setPlaytimeGames(list: PlaytimeGame[]): void {
  const key = (l: PlaytimeGame[]) => JSON.stringify([...l].sort((a, b) => (a.guid < b.guid ? -1 : 1)));
  const changed = key(list) !== key(games);
  games = list;
  guidOf = new Map(list.map((g) => [g.appid, g.guid]));
  if (!changed && publishedOnce) return;
  dirty = true;
  if (!ready) return;
  if (changed) recompute(true);
  void flush();
}

/** A game closed on this device (not a stream): Steam has the new count. */
export function onPlaytimeGameClosed(appid: number): void {
  if (!guidOf.has(appid)) return;
  setTimeout(() => {
    dirty = true;
    if (ready) void flush();
  }, AFTER_CLOSE_MS);
}

function flush(): Promise<void> {
  if (publishing) return publishing;
  publishing = (async () => {
    while (dirty && ready) {
      dirty = false;
      try {
        await write();
      } catch (err) {
        reportOnce("publish", err);
      }
    }
  })().finally(() => {
    publishing = null;
  });
  return publishing;
}

async function write(): Promise<void> {
  const key = PLAYTIME_KEY_PREFIX + selfClientId;
  if (own === null) own = parsePlaytime(await cloudGet(key))?.games ?? [];
  const current = new Map<string, { appid: number; playtime: LocalPlaytime }>();
  for (const { guid, appid } of games) {
    try {
      current.set(guid, { appid, playtime: await localPlaytime(appid) });
    } catch (err) {
      reportOnce("read local", err);
    }
  }
  const next = nextOwnList(own, current);
  publishedOnce = true;
  if (playtimeKey(next) === playtimeKey(own)) return;
  const raw = encodePlaytime(next, Date.now());
  const bytes = new TextEncoder().encode(raw).length;
  if (bytes > MAX_PLAYTIME_BYTES) throw new Error(`list too large (${bytes} bytes), not published`);
  await cloudStore(key, raw);
  own = next;
  recompute();
  const minutes = next.reduce((sum, g) => sum + g.base + g.minutes, 0);
  await logAdd("playtime", `published ${next.length} games, ${minutes} min (${bytes} bytes)`).catch(() => undefined);
}

/** Plugin unload: open pages show Steam's own count again; the published key stays. */
export function stopPlaytime(): void {
  running = false;
  ready = false;
  stopCloud?.();
  stopCloud = null;
  unwrap?.();
  unwrap = null;
  extras = new Map();
  for (const { appid } of games) {
    try {
      refreshAppDetails(appid);
    } catch {
      // the page shows the old value until reopened
    }
  }
  others = new Map();
  own = null;
  games = [];
  guidOf = new Map();
  dirty = false;
  publishedOnce = false;
  selfClientId = null;
}
