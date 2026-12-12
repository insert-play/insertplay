// Pure rules of the "installed" signal between InsertPlay devices (issue #103, part of #102).
// No Steam globals here: remote-play.ts does the Steam side, tests/remote-play.test.mjs
// covers this file.
//
// Each plugin publishes, in Steam's cloud config storage (the namespace of the library
// collections), one key per device: `insertplay-installed.<Remote Play clientid>`. The
// other device reads it and stops offering "Transmitir" for the plugin's shortcuts that
// are not installed there. Measured 2026-12-12, SteamOS 3.9.8 (docs/steam-api-notes.md).

export const INSTALLED_KEY_PREFIX = "insertplay-installed.";

/** Measured: a 256 KB key synced in ~4 s, but a 1 MB key held back the whole namespace
 *  upload (the library collections included) until it was removed. 80 games ≈ 7 KB. */
export const MAX_PAYLOAD_BYTES = 64 * 1024;

/** Steam `app_type` of a non-Steam shortcut. */
export const SHORTCUT_APP_TYPE = 1073741824;

/** `display_status` of a remote client that has the game ready to stream. */
export const REMOTE_READY = 11;
/** `display_status` Steam gives a remote client that does not have the game (measured:
 *  the page then shows "Instalar em: <device>" instead of "Transmitir de: <device>"). */
export const REMOTE_ABSENT = 14;

export interface InstalledGame {
  guid: string;
  /** The shortcut's appid on the publishing device: the one the other device sees. */
  appid: number;
  name: string;
  installed: boolean;
}

export interface InstalledList {
  v: 1;
  /** ms since epoch; informative (a list is trusted at any age, see `blockedByClient`). */
  updated: number;
  games: InstalledGame[];
}

function sorted(games: InstalledGame[]): InstalledGame[] {
  return [...games]
    .map((g) => ({ guid: g.guid, appid: g.appid, name: g.name, installed: g.installed }))
    .sort((a, b) => (a.guid < b.guid ? -1 : a.guid > b.guid ? 1 : a.appid - b.appid));
}

/** The comparable part of a list: what changes when a game is installed or removed. */
export function gamesKey(games: InstalledGame[]): string {
  return JSON.stringify(sorted(games));
}

export function encodeInstalled(games: InstalledGame[], now: number): string {
  const list: InstalledList = { v: 1, updated: now, games: sorted(games) };
  return JSON.stringify(list);
}

export function payloadBytes(raw: string): number {
  return new TextEncoder().encode(raw).length;
}

/** `null` for anything that is not a valid v1 list: an unknown version keeps Steam's own
 *  behaviour instead of hiding games on a guess. */
export function parseInstalled(raw: unknown): InstalledList | null {
  if (typeof raw !== "string" || !raw) return null;
  let value: any;
  try {
    value = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!value || value.v !== 1 || !Array.isArray(value.games)) return null;
  const games: InstalledGame[] = [];
  for (const g of value.games) {
    if (!g || typeof g.guid !== "string" || !Number.isInteger(g.appid) || g.appid <= 0) continue;
    if (typeof g.installed !== "boolean") continue;
    games.push({ guid: g.guid, appid: g.appid, name: typeof g.name === "string" ? g.name : "", installed: g.installed });
  }
  return { v: 1, updated: Number(value.updated) || 0, games };
}

/** clientid → appids that device's plugin declares as its own and NOT installed. Only those
 *  are touched: a shortcut the plugin did not create there (absent from the list), or a
 *  device without the plugin (no key), keeps Steam's "Transmitir".
 *
 *  A list is trusted at any age: Steam only offers "Transmitir" while that device is online,
 *  and its plugin republishes on load. */
export function blockedByClient(
  entries: Iterable<[string, unknown]>,
  selfClientId: string | null,
): Map<string, Set<number>> {
  return blockedFromLists(listsByClient(entries, selfClientId));
}

export function blockedFromLists(lists: Map<string, InstalledList>): Map<string, Set<number>> {
  const out = new Map<string, Set<number>>();
  for (const [clientid, list] of lists) {
    const blocked = new Set(list.games.filter((g) => !g.installed).map((g) => g.appid));
    if (blocked.size) out.set(clientid, blocked);
  }
  return out;
}

export interface ClientEntry {
  clientid: string;
  installed?: boolean;
  display_status?: number;
  status_percentage?: number;
}

/** Remote shortcut on this device → the clientid whose "Transmitir" must go. */
export function remoteTargets(
  overviews: Iterable<{ appid: number; app_type: number; per_client_data?: ClientEntry[] | null }>,
  blocked: Map<string, Set<number>>,
): Map<number, string> {
  const out = new Map<number, string>();
  if (!blocked.size) return out;
  for (const o of overviews) {
    if (o?.app_type !== SHORTCUT_APP_TYPE || !Array.isArray(o.per_client_data)) continue;
    for (const entry of o.per_client_data) {
      if (entry?.clientid && entry.clientid !== "0" && blocked.get(entry.clientid)?.has(o.appid)) {
        out.set(o.appid, entry.clientid);
        break;
      }
    }
  }
  return out;
}

/** Marks a remote client entry as "not installed there". Returns whether it changed.
 *  Only Steam's "ready" state is rewritten: 4 (running there) and anything else stay. */
export function markAbsent(entry: ClientEntry | null | undefined): boolean {
  if (!entry || entry.display_status !== REMOTE_READY) return false;
  entry.installed = false;
  entry.display_status = REMOTE_ABSENT;
  entry.status_percentage = 0;
  return true;
}

/** Undoes `markAbsent` (the origin installed the game, or the plugin unloads). Never
 *  removes the entry: an empty `per_client_data` crashed the game page (measured). */
export function unmarkAbsent(entry: ClientEntry | null | undefined): boolean {
  if (!entry || entry.display_status !== REMOTE_ABSENT || entry.installed !== false) return false;
  entry.installed = true;
  entry.display_status = REMOTE_READY;
  entry.status_percentage = 100;
  return true;
}

/** Every valid list, by the publishing device's clientid (this device's own key excluded). */
export function listsByClient(entries: Iterable<[string, unknown]>, selfClientId: string | null): Map<string, InstalledList> {
  const out = new Map<string, InstalledList>();
  // without its own id a device cannot tell its list from the others': read none
  if (!selfClientId) return out;
  for (const [key, raw] of entries) {
    const clientid = key.startsWith(INSTALLED_KEY_PREFIX) ? key.slice(INSTALLED_KEY_PREFIX.length) : key;
    if (!/^\d+$/.test(clientid) || clientid === "0" || clientid === selfClientId) continue;
    const list = parseInstalled(raw);
    if (list) out.set(clientid, list);
  }
  return out;
}

export interface RemoteCopy {
  clientid: string;
  /** The game's appid on that device (the remote app this device sees). */
  remoteAppid: number;
}

export interface Pairing {
  /** local appid → devices where the same guid is installed (stream sources). */
  streams: Map<number, RemoteCopy[]>;
  /** remote appids that have a local shortcut of the same guid: the duplicate tiles (#87). */
  duplicates: Set<number>;
  /** remote appid → its guid and the local shortcut of that guid. */
  twins: Map<number, { guid: string; localAppid: number }>;
}

/** Pairs this device's shortcuts with the other devices' by guid (#87): never by name. */
export function pairByGuid(local: InstalledGame[], lists: Map<string, InstalledList>): Pairing {
  const localByGuid = new Map(local.map((g) => [g.guid, g.appid]));
  // this device's own appids are never another device's copy (a stale key of this device
  // under an old clientid would otherwise hide every local tile)
  const localAppids = new Set(local.map((g) => g.appid));
  const streams = new Map<number, RemoteCopy[]>();
  const duplicates = new Set<number>();
  const twins = new Map<number, { guid: string; localAppid: number }>();
  for (const [clientid, list] of [...lists].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))) {
    for (const game of list.games) {
      const localAppid = localByGuid.get(game.guid);
      if (localAppid === undefined || localAppids.has(game.appid)) continue;
      duplicates.add(game.appid);
      twins.set(game.appid, { guid: game.guid, localAppid });
      if (!game.installed) continue;
      const copies = streams.get(localAppid) ?? [];
      copies.push({ clientid, remoteAppid: game.appid });
      streams.set(localAppid, copies);
    }
  }
  return { streams, duplicates, twins };
}

/** Which client the page's button uses: the user's last choice while still offered, else this
 *  device when the game is installed here (Steam's rule for "Jogar"), else the first remote. */
export function chooseClient(localInstalled: boolean, remotes: string[], chosen: string | undefined): string {
  if (chosen !== undefined && (chosen === "0" || remotes.includes(chosen))) return chosen;
  return localInstalled || !remotes.length ? "0" : remotes[0];
}
