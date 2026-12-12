// Remote Play between InsertPlay devices: no "Transmitir" for a game that is not installed on
// the other device (issue #103, part of #102).
//
// Steam on the device that has the shortcut always announces it as installed (`installed:
// true`, `display_status` 11) and nothing the plugin can change in the shortcut reaches the
// other device. So each plugin publishes its real state in Steam's cloud config storage
// (src/steam.ts, `cloudStore`) and reads the other devices' keys. Measured on the Deck and
// the Machine (SteamOS 3.9.8, 2026-12-12; docs/steam-api-notes.md, "Remote Play"):
// - the receiver's remote shortcut has the publisher's appid, and its remote entry lives in
//   both `per_client_data` and `remote_per_client_data`. Rewriting that entry to
//   `installed=false`, `display_status` 14 turns "Transmitir de: X" into "Instalar em: X"
//   (pressing it called nothing and changed nothing on X);
// - `per_client_data` must never be emptied: the game page crashed and stayed in Decky's
//   error screen until Steam restarted;
// - Steam replaces the overview object on changes, so the marks are re-applied on
//   `RegisterForAppOverviewChanges` (via remote-steam.ts) and on a timer, like remote-steam.ts.
// The change is in memory only: Steam's own state comes back on unload or restart.

import { logAdd } from "./backend";
import {
  blockedByClient,
  encodeInstalled,
  gamesKey,
  INSTALLED_KEY_PREFIX,
  InstalledGame,
  markAbsent,
  MAX_PAYLOAD_BYTES,
  parseInstalled,
  payloadBytes,
  remoteTargets,
  unmarkAbsent,
} from "./remote-play-model";
import { onOverviewChanged } from "./remote-steam";
import { cloudEntries, cloudGet, cloudReady, cloudStore, onCloudChange, remotePlayClientId, waitForLibrary } from "./steam";

declare const appStore: any;

const APPLY_MS = 1000;
/** New remote shortcuts reach this device in 10–20 s (measured, #102). */
const RESCAN_MS = 10_000;

let selfClientId: string | null = null;
let blocked = new Map<string, Set<number>>();
/** remote appid → clientid whose entry is marked absent. */
let targets = new Map<number, string>();
/** appid → clientid we marked, to undo when it leaves `targets`. */
const touched = new Map<number, string>();
let applyTimer: ReturnType<typeof setInterval> | null = null;
let rescanTimer: ReturnType<typeof setInterval> | null = null;
let stopCloud: (() => void) | null = null;
let stopOverview: (() => void) | null = null;
let running = false;

/** Last list written (or found already in the cloud), by `gamesKey`. */
let published: string | null = null;
let pending: InstalledGame[] | null = null;
let publishing: Promise<void> | null = null;

const reported = new Set<string>();
function reportOnce(what: string, err: unknown): void {
  const detail = err instanceof Error ? err.message : String(err);
  const key = `${what}: ${detail}`;
  if (reported.has(key)) return;
  reported.add(key);
  void logAdd("error", `remote play: ${key}`).catch(() => undefined);
}

function overview(appid: number): any {
  try {
    return appStore?.GetAppOverviewByAppID?.(appid) ?? null;
  } catch {
    return null;
  }
}

function entriesOf(o: any, clientid: string): any[] {
  const out: any[] = [];
  for (const list of [o?.per_client_data, o?.remote_per_client_data]) {
    if (!Array.isArray(list)) continue;
    for (const entry of list) if (entry?.clientid === clientid) out.push(entry);
  }
  return out;
}

function apply(): void {
  for (const [appid, clientid] of targets) {
    const o = overview(appid);
    if (!o) continue;
    for (const entry of entriesOf(o, clientid)) markAbsent(entry);
    touched.set(appid, clientid);
  }
  for (const [appid, clientid] of [...touched]) {
    if (targets.get(appid) === clientid) continue;
    for (const entry of entriesOf(overview(appid), clientid)) unmarkAbsent(entry);
    touched.delete(appid);
  }
}

function rescan(): void {
  try {
    const all = appStore?.allApps;
    targets = remoteTargets(Array.isArray(all) ? all : [], blocked);
    apply();
  } catch (err) {
    reportOnce("rescan", err);
  }
}

/** Re-reads the other devices' lists (sync snapshot of the cloud map). */
function readLists(): void {
  try {
    const before = JSON.stringify([...blocked].map(([c, s]) => [c, [...s].sort()]));
    blocked = blockedByClient(cloudEntries(INSTALLED_KEY_PREFIX), selfClientId);
    const after = JSON.stringify([...blocked].map(([c, s]) => [c, [...s].sort()]));
    if (after !== before) {
      const total = [...blocked.values()].reduce((n, s) => n + s.size, 0);
      void logAdd("remoteplay", `${blocked.size} device(s), ${total} game(s) not installed there`).catch(() => undefined);
    }
    rescan();
  } catch (err) {
    reportOnce("read", err);
  }
}

export async function startRemotePlay(): Promise<void> {
  if (running) return;
  running = true;
  try {
    selfClientId = await remotePlayClientId();
  } catch (err) {
    reportOnce("clientid", err);
  }
  // at plugin load (deploy, Steam start) the cloud storage is not there yet (measured)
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
  if (!running) return;
  try {
    stopCloud = onCloudChange((keys) => {
      if (keys.some((k) => k.startsWith(INSTALLED_KEY_PREFIX))) readLists();
    });
  } catch (err) {
    reportOnce("notifications", err);
  }
  stopOverview = onOverviewChanged(apply);
  readLists();
  applyTimer = setInterval(apply, APPLY_MS);
  rescanTimer = setInterval(rescan, RESCAN_MS);
  if (pending) void flush();
}

/** The plugin's shortcuts on this device and whether each is installed (card present or
 *  remote library installed). Written only when the list changes. */
export function publishInstalled(games: InstalledGame[]): void {
  pending = games;
  if (running) void flush();
}

function flush(): Promise<void> {
  if (publishing) return publishing;
  publishing = (async () => {
    while (pending && running) {
      const games = pending;
      pending = null;
      try {
        await write(games);
      } catch (err) {
        reportOnce("publish", err);
      }
    }
  })().finally(() => {
    publishing = null;
  });
  return publishing;
}

async function write(games: InstalledGame[]): Promise<void> {
  if (!selfClientId) throw new Error("Remote Play client id unknown");
  const key = INSTALLED_KEY_PREFIX + selfClientId;
  const wanted = gamesKey(games);
  if (published === null) {
    // first publish of this session: skip the write if the cloud already has this list
    const current = parseInstalled(await cloudGet(key));
    if (current && gamesKey(current.games) === wanted) {
      published = wanted;
      return;
    }
  }
  if (wanted === published) return;
  const raw = encodeInstalled(games, Date.now());
  const bytes = payloadBytes(raw);
  if (bytes > MAX_PAYLOAD_BYTES) throw new Error(`list too large (${bytes} bytes), not published`);
  await cloudStore(key, raw);
  published = wanted;
  const installed = games.filter((g) => g.installed).length;
  await logAdd("remoteplay", `published ${installed}/${games.length} installed (${bytes} bytes)`).catch(() => undefined);
}

/** Plugin unload: Steam's entries come back; the published key stays (it is still true). */
export function stopRemotePlay(): void {
  running = false;
  if (applyTimer) clearInterval(applyTimer);
  if (rescanTimer) clearInterval(rescanTimer);
  applyTimer = rescanTimer = null;
  stopCloud?.();
  stopOverview?.();
  stopCloud = stopOverview = null;
  targets = new Map();
  apply();
  blocked = new Map();
  pending = null;
  published = null;
}
