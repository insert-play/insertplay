// Pure rules of the playtime shared between InsertPlay devices. No Steam globals here:
// playtime.ts does the Steam side, tests/playtime.test.mjs covers this file.
//
// Steam counts a shortcut's playtime on each device only (`GetPlaytime`, `localconfig.vdf`).
// Each plugin publishes its own minutes per guid in Steam's cloud config storage, under
// `insertplay-playtime.<Remote Play clientid>` (the same storage as the "installed" signal of
// #103), and shows on its game page its own minutes plus the other devices'. Measured
// 2026-12-13, SteamOS 3.9.8 (docs/steam-api-notes.md).

export const PLAYTIME_KEY_PREFIX = "insertplay-playtime.";

/** Same limit as the installed list: a 1 MB key held back the whole namespace (measured). */
export const MAX_PLAYTIME_BYTES = 64 * 1024;

export interface PlaytimeEntry {
  guid: string;
  /** The shortcut's appid on the publishing device when `minutes` was read. */
  appid: number;
  /** Steam's own count for that appid, in minutes. */
  minutes: number;
  /** Minutes of earlier shortcuts of the same guid on that device (a shortcut recreated with
   *  a new appid starts Steam's count at 0). */
  base: number;
  /** Last time played on that device (Unix seconds); 0 = never. */
  last: number;
}

export interface PlaytimeList {
  v: 1;
  /** ms since epoch; informative. */
  updated: number;
  games: PlaytimeEntry[];
}

/** What Steam gives for one shortcut on this device. */
export interface LocalPlaytime {
  minutes: number;
  last: number;
}

function count(value: unknown): number {
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : 0;
}

function sorted(games: PlaytimeEntry[]): PlaytimeEntry[] {
  return [...games]
    .map((g) => ({ guid: g.guid, appid: g.appid, minutes: g.minutes, base: g.base, last: g.last }))
    .sort((a, b) => (a.guid < b.guid ? -1 : a.guid > b.guid ? 1 : 0));
}

/** The comparable part of a list: what changes when someone plays. */
export function playtimeKey(games: PlaytimeEntry[]): string {
  return JSON.stringify(sorted(games));
}

export function encodePlaytime(games: PlaytimeEntry[], now: number): string {
  const list: PlaytimeList = { v: 1, updated: now, games: sorted(games) };
  return JSON.stringify(list);
}

/** `null` for anything that is not a valid v1 list. */
export function parsePlaytime(raw: unknown): PlaytimeList | null {
  if (typeof raw !== "string" || !raw) return null;
  let value: any;
  try {
    value = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!value || value.v !== 1 || !Array.isArray(value.games)) return null;
  const games: PlaytimeEntry[] = [];
  const seen = new Set<string>();
  for (const g of value.games) {
    if (!g || typeof g.guid !== "string" || !g.guid || seen.has(g.guid)) continue;
    if (!Number.isInteger(g.appid) || g.appid <= 0) continue;
    seen.add(g.guid);
    games.push({ guid: g.guid, appid: g.appid, minutes: count(g.minutes), base: count(g.base), last: count(g.last) });
  }
  return { v: 1, updated: Number(value.updated) || 0, games };
}

/** This device's next list: Steam's current count for each of its shortcuts, on top of what it
 *  published before.
 *
 *  - A guid whose shortcut got a new appid keeps the old shortcut's minutes in `base`.
 *  - A guid published before but without a shortcut now (card game whose shortcut was removed)
 *    stays as it was: that time was really played.
 *  - Steam's count never goes down for the same appid; a lower read (Steam still loading) keeps
 *    the published one. */
export function nextOwnList(
  previous: PlaytimeEntry[],
  current: Map<string, { appid: number; playtime: LocalPlaytime }>,
): PlaytimeEntry[] {
  const before = new Map(previous.map((g) => [g.guid, g]));
  const out = new Map<string, PlaytimeEntry>();
  for (const g of previous) out.set(g.guid, { ...g });
  for (const [guid, { appid, playtime }] of current) {
    const old = before.get(guid);
    const minutes = count(playtime.minutes);
    const last = count(playtime.last);
    if (!old) {
      out.set(guid, { guid, appid, minutes, base: 0, last });
    } else if (old.appid !== appid) {
      out.set(guid, { guid, appid, minutes, base: old.base + old.minutes, last: Math.max(old.last, last) });
    } else {
      out.set(guid, { guid, appid, minutes: Math.max(old.minutes, minutes), base: old.base, last: Math.max(old.last, last) });
    }
  }
  return [...out.values()];
}

/** Every valid list, by the publishing device's clientid (this device's own key excluded). */
export function playtimeByClient(entries: Iterable<[string, unknown]>, selfClientId: string | null): Map<string, PlaytimeList> {
  const out = new Map<string, PlaytimeList>();
  // without its own id a device cannot tell its list from the others': it would add itself
  if (!selfClientId) return out;
  for (const [key, raw] of entries) {
    const clientid = key.startsWith(PLAYTIME_KEY_PREFIX) ? key.slice(PLAYTIME_KEY_PREFIX.length) : key;
    if (!/^\d+$/.test(clientid) || clientid === "0" || clientid === selfClientId) continue;
    const list = parsePlaytime(raw);
    if (list) out.set(clientid, list);
  }
  return out;
}

export interface Extra {
  /** Minutes to add to Steam's count of the local shortcut. */
  minutes: number;
  /** Latest play on any device (Unix seconds); 0 = none. */
  last: number;
}

/** guid → what the other devices played, plus this device's earlier shortcuts of the guid. */
export function extrasByGuid(own: PlaytimeEntry[], others: Map<string, PlaytimeList>): Map<string, Extra> {
  const out = new Map<string, Extra>();
  const add = (guid: string, minutes: number, last: number) => {
    const cur = out.get(guid) ?? { minutes: 0, last: 0 };
    out.set(guid, { minutes: cur.minutes + minutes, last: Math.max(cur.last, last) });
  };
  for (const g of own) if (g.base) add(g.guid, g.base, 0);
  for (const list of others.values()) for (const g of list.games) add(g.guid, g.base + g.minutes, g.last);
  return out;
}

/** Steam's app details as the game page reads them (`nPlaytimeForever` minutes,
 *  `rtLastTimePlayed` seconds), with the other devices folded in. */
export function combine<T extends { nPlaytimeForever?: number; rtLastTimePlayed?: number }>(details: T, extra: Extra | undefined): T {
  if (!extra || (!extra.minutes && !extra.last)) return details;
  details.nPlaytimeForever = count(details.nPlaytimeForever) + extra.minutes;
  details.rtLastTimePlayed = Math.max(count(details.rtLastTimePlayed), extra.last);
  return details;
}
