// Remote Play between InsertPlay devices (issue #102): each plugin publishes which of its games
// are installed (#103), and the other device folds the remote copy of each game into the local
// InsertPlay page (#87): one tile, Steam's own "Jogar de" menu with "Transmitir de: <device>".
//
// Steam on the device that has the shortcut always announces it as installed (`installed:
// true`, `display_status` 11) and nothing the plugin can change in the shortcut reaches the
// other device. So each plugin publishes its real state in Steam's cloud config storage
// (src/steam.ts, `cloudStore`) and reads the other devices' keys. A shortcut's appid is drawn
// at random by `AddShortcut`, so the same game has one appid per device: the lists carry the
// guid, which pairs them. Measured on the Deck and the Machine (SteamOS 3.9.8, 2026-12-12;
// docs/steam-api-notes.md, "Remote Play"):
// - the receiver's remote shortcut has the publisher's appid, and its remote entry lives in
//   both `per_client_data` and `remote_per_client_data`. Rewriting that entry to
//   `installed=false`, `display_status` 14 turns "Transmitir de: X" into "Instalar em: X"
//   (pressing it called nothing and changed nothing on X). Used for a remote game with no
//   local shortcut here;
// - `per_client_data` must never be emptied: the game page crashed and stayed in Decky's
//   error screen until Steam restarted;
// - `per_client_data = [local, remote entry]` with `most_available_clientid` /
//   `selected_clientid` on the LOCAL shortcut gives Steam's own menu ("Este Steam Deck" /
//   "Transmitir de: steammachine") and button. The menu calls
//   `SteamClient.Apps.SetStreamingClientForApp(appid, clientid)`, the button
//   `SteamClient.Apps.StreamGame(appid, clientid, -1)`: both are wrapped for the plugin's
//   paired shortcuts only. The stream must start with the REMOTE appid, and Steam then stays
//   on the page: when the remote app shows up in `RunningApps`, `SetRunningApp` +
//   `NavigateToRunningApp` (what the native "Conectar-se" does) bring the game up;
// - the duplicate remote tile leaves the library when its overview is not
//   `visible_in_game_list` and the app map notifies (`appStore.allApps` filters on it);
// - Steam replaces the overview object on changes, so everything is re-applied on
//   `RegisterForAppOverviewChanges` (via remote-steam.ts) and on a timer, like remote-steam.ts.
// All of it is in memory only: Steam's own state comes back on unload or restart.

import { logAdd } from "./backend";
import {
  blockedFromLists,
  chooseClient,
  encodeInstalled,
  gamesKey,
  INSTALLED_KEY_PREFIX,
  InstalledGame,
  InstalledList,
  listsByClient,
  markAbsent,
  MAX_PAYLOAD_BYTES,
  pairByGuid,
  Pairing,
  parseInstalled,
  payloadBytes,
  RemoteCopy,
  REMOTE_ABSENT,
  remoteTargets,
  unmarkAbsent,
} from "./remote-play-model";
import { onOverviewChanged } from "./remote-steam";
import {
  cloudEntries,
  cloudGet,
  cloudReady,
  applyArtwork,
  cloudStore,
  allOverviews,
  currentPath,
  hasAppWindow,
  isHidden,
  mainRunningAppid,
  onCloudChange,
  remotePlayClientId,
  requestIconData,
  runningAppids,
  setRunningApp,
  setOverviewVisible,
  showRunningApp,
  waitForLibrary,
} from "./steam";

declare const appStore: any;
declare const SteamClient: any;
declare const SteamUIStore: any;

const APPLY_MS = 1000;
/** New remote shortcuts reach this device in 10–20 s (measured, #102). */
const RESCAN_MS = 10_000;
/** The remote app showed up in `RunningApps` 1–3 s after `StreamGame` (measured). */
const STREAM_WAIT_MS = 30_000;
/** `display_status` of an app running on that device ("Conectar-se"). */
const RUNNING = 4;
const STREAM_STABLE_MS = 3_000;
const STREAM_MAX_NAVIGATIONS = 10;
/** How long a stream window must go without a running game before Steam is pointed at it. */
const REPAIR_AFTER_MS = 3_000;
/** Steam's own navigation to a local launch came well within this (it is immediate). */
const HOST_NAVIGATE_MS = 5_000;

let selfClientId: string | null = null;
let lists = new Map<string, InstalledList>();
/** This device's shortcuts, as last published. */
let localGames: InstalledGame[] = [];
let pairing: Pairing = { streams: new Map(), duplicates: new Set(), twins: new Map() };
/** Remote appid (no local shortcut of its guid) → clientid whose entry is marked absent (#103). */
let targets = new Map<number, string>();
/** appid → clientid we marked, to undo when it leaves `targets`. */
const touched = new Map<number, string>();
/** Local appids whose `per_client_data` we extended. */
const injected = new Set<number>();
/** Remote appids we hid. */
const hidden = new Set<number>();
/** Local appid → client chosen in the page menu (this session). */
const chosen = new Map<number, string>();
let applyTimer: ReturnType<typeof setInterval> | null = null;
let rescanTimer: ReturnType<typeof setInterval> | null = null;
let stopCloud: (() => void) | null = null;
let stopOverview: (() => void) | null = null;
const restore: (() => void)[] = [];
let running = false;

/** Where the art of a guid comes from (the Remote Library's cache), set by flow.ts. */
export type ArtworkSource = (guid: string) => { artwork: Record<string, string>; toBase64: (path: string) => Promise<string> } | null;
let artworkSource: ArtworkSource | null = null;
/** Remote appids whose art was applied or tried this session. */
const artDone = new Set<number>();
let artBusy = false;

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

/** Steam's entry for `clientid` on the remote app, as Steam last wrote it. */
function remoteEntry(copy: RemoteCopy): any {
  const o = overview(copy.remoteAppid);
  const list = o?.per_client_data;
  return Array.isArray(list) ? list.find((e: any) => e?.clientid === copy.clientid) ?? null : null;
}

/** Local page: Steam's local entry first (remote-steam.ts writes `[0]`), then one entry per
 *  device where the game is installed and online. Writes only what differs. */
function injectLocal(appid: number, copies: RemoteCopy[]): void {
  const o = overview(appid);
  const list = o?.per_client_data;
  if (!Array.isArray(list) || !list.length) return;
  const local = list.find((e: any) => e?.clientid === "0") ?? list[0];
  const remotes = copies
    .map((c) => remoteEntry(c))
    .filter((e) => e && e.display_status !== REMOTE_ABSENT && e.installed !== false)
    .map((e) => ({ ...e }));
  const next = [local, ...remotes];
  const ids = remotes.map((e) => e.clientid);
  // the plugin's own state: Steam reports a card shortcut as installed with the card out
  const here = localGames.find((g) => g.appid === appid)?.installed ?? local.installed !== false;
  const client = chooseClient(here, ids, chosen.get(appid));
  const same =
    list.length === next.length &&
    list[0] === local &&
    next.slice(1).every((e, i) => {
      const cur = list[i + 1];
      return cur?.clientid === e.clientid && cur.display_status === e.display_status && cur.client_name === e.client_name;
    });
  let changed = !same;
  if (!same) o.per_client_data = next;
  const most = here || !ids.length ? "0" : ids[0];
  if (o.most_available_clientid !== most) {
    o.most_available_clientid = most;
    changed = true;
  }
  if (o.selected_clientid !== client) {
    o.selected_clientid = client;
    changed = true;
  }
  if (changed) redrawPlayButton(appid);
  if (remotes.length) injected.add(appid);
  else injected.delete(appid);
}

/** The local shortcut's overview is a plain object: Steam makes an overview observable only
 *  when its own update changes an observable field, and the remote state reaches the local
 *  shortcut only through this file. So writing `per_client_data` did not redraw the open
 *  page's play button: it kept "Retomar" after the stream ended, and "Instalar" after the
 *  other device installed the game (#115, measured on the Deck; re-navigating to the same
 *  route did not help, leaving the page did). Redraws that button, the class component with
 *  `ShowStreamingMenu`, found from the page's buttons by shape; after the current task,
 *  never during a render. */
function redrawPlayButton(appid: number): void {
  setTimeout(() => {
    try {
      const match = /^\/library\/app\/(\d+)/.exec(currentPath() ?? "");
      if (!match || Number(match[1]) !== appid) return;
      const store = SteamUIStore?.m_WindowStore ?? SteamUIStore?.WindowStore;
      const doc: Document | undefined = store?.SteamUIWindows?.[0]?.BrowserWindow?.document;
      if (!doc) return;
      const buttons = new Set<any>();
      for (const element of Array.from(doc.querySelectorAll('[role="button"]'))) {
        const key = Object.keys(element).find((name) => name.startsWith("__reactFiber"));
        let fiber = key ? (element as any)[key] : null;
        for (let depth = 0; fiber && depth < 12; depth++, fiber = fiber.return) {
          const node = fiber.stateNode;
          if (node && typeof node.ShowStreamingMenu === "function" && typeof node.forceUpdate === "function") {
            if (Number(node.props?.overview?.appid) === appid) buttons.add(node);
            break;
          }
        }
      }
      for (const node of buttons) node.forceUpdate();
    } catch (err) {
      reportOnce("redraw play button", err);
    }
  }, 0);
}

/** Undoes the injection (no longer paired, or unload): only the local entry stays. */
function uninjectLocal(appid: number): void {
  const o = overview(appid);
  const list = o?.per_client_data;
  if (Array.isArray(list) && list.length > 1) {
    const local = list.find((e: any) => e?.clientid === "0") ?? list[0];
    o.per_client_data = [local];
  }
  if (o) {
    o.most_available_clientid = "0";
    o.selected_clientid = "0";
  }
}

function apply(): void {
  try {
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
    for (const [appid, copies] of pairing.streams) injectLocal(appid, copies);
    for (const appid of [...injected]) {
      if (pairing.streams.has(appid)) continue;
      uninjectLocal(appid);
      injected.delete(appid);
    }
    // the duplicate tile is hidden except while this device streams it: Steam scopes its
    // running apps from the VISIBLE apps, and a hidden stream left the local appid as the
    // running game ("Voltar ao jogo" / "Sair do jogo" did nothing; measured)
    // nor when the local tile is itself hidden (card out, "hide on removal"): then the remote
    // tile is the way to the game
    const hide = (appid: number) => {
      const twin = pairing.twins.get(appid);
      return Boolean(twin) && !hasAppWindow(appid) && !isHidden(twin!.localAppid);
    };
    for (const appid of pairing.duplicates) {
      if (!hide(appid)) continue;
      if (overview(appid) && setOverviewVisible(appid, false)) hidden.add(appid);
    }
    for (const [appid, twin] of pairing.twins) copyIcon(appid, twin.localAppid);
    for (const appid of [...hidden]) {
      if (pairing.duplicates.has(appid) && hide(appid)) continue;
      setOverviewVisible(appid, true);
      hidden.delete(appid);
    }
    repairRunningStream();
  } catch (err) {
    reportOnce("apply", err);
  }
}

/** The duplicate remote tile shows in the Steam menu and "Jogo atual" while it is streamed:
 *  give it the same art as the local shortcut. `SetCustomArtworkForApp` on a remote appid
 *  works (measured, #87) and is saved in this device's grid; skipped when the app already has
 *  custom images. One game at a time. */
function applyRemoteArt(): void {
  if (artBusy || !artworkSource) return;
  for (const [appid, twin] of pairing.twins) {
    if (artDone.has(appid)) continue;
    const o = overview(appid);
    if (!o) continue;
    if (o.BHasCustomImages?.()) {
      artDone.add(appid);
      continue;
    }
    // no source yet (Remote Library list still loading): tried again on the next rescan
    const source = artworkSource(twin.guid);
    if (!source || !Object.keys(source.artwork).length) continue;
    artDone.add(appid);
    artBusy = true;
    void applyArtwork(appid, source.artwork, source.toBase64)
      .then((failed) =>
        logAdd(failed.length ? "error" : "remoteplay", `${o.display_name}: art on remote tile ${appid}${failed.length ? ` failed: ${failed.join("; ")}` : ""}`),
      )
      .catch((err) => reportOnce("art", err))
      .finally(() => {
        artBusy = false;
        applyRemoteArt();
      });
    return;
  }
}

/** The remote tile has no icon (a shortcut's icon lives in the shortcut, on the other
 *  device): the local shortcut's icon is copied into its overview, in memory. Steam loads a
 *  shortcut's `icon_data` lazily (`GetIconURLForApp` calls `RequestIconDataForApp` while it is
 *  `undefined`) and drops it when the overview is replaced, so the last one seen is kept. */
const icons = new Map<number, { data: string; format: string }>();
const iconRequested = new Set<number>();
function copyIcon(remoteAppid: number, localAppid: number): void {
  const r = overview(remoteAppid);
  const l = overview(localAppid);
  if (!r) return;
  if (l?.icon_data) icons.set(localAppid, { data: l.icon_data, format: l.icon_data_format });
  const icon = icons.get(localAppid);
  if (!icon) {
    if (l && l.icon_data === undefined && !iconRequested.has(localAppid)) {
      iconRequested.add(localAppid);
      try {
        requestIconData(localAppid);
      } catch {
        // cosmetic
      }
    }
    return;
  }
  if (r.icon_data === icon.data) return;
  r.icon_data = icon.data;
  r.icon_data_format = icon.format;
}

export function setArtworkSource(source: ArtworkSource): void {
  artworkSource = source;
  if (running) applyRemoteArt();
}

/** What `startRemotePlay` could not get in time (slow or offline Steam start): retried on
 *  every rescan until it works, then the lists are read. */
let idAsked = false;
function ensureReady(): void {
  if (!selfClientId && !idAsked) {
    idAsked = true;
    void remotePlayClientId()
      .then((id) => {
        if (!id || !running) return;
        selfClientId = id;
        readLists();
        if (pending) void flush();
      })
      .catch((err) => reportOnce("clientid", err))
      .finally(() => {
        idAsked = false;
      });
  }
  if (!stopCloud && cloudReady()) subscribe();
}

/** Steam calls back at registration with every key, synchronously: the guard keeps that
 *  first `readLists` → `rescan` → `ensureReady` from registering again. */
let subscribing = false;
function subscribe(): void {
  if (stopCloud || subscribing) return;
  subscribing = true;
  try {
    stopCloud = onCloudChange((keys) => {
      if (keys.some((k) => k.startsWith(INSTALLED_KEY_PREFIX))) readLists();
    });
  } catch (err) {
    reportOnce("notifications", err);
  } finally {
    subscribing = false;
  }
  if (stopCloud) readLists();
}

function rescan(): void {
  ensureReady();
  try {
    const all = allOverviews();
    // a game with a local shortcut is folded into it; the #103 mark is for the others
    const blocked = blockedFromLists(lists);
    for (const set of blocked.values()) for (const appid of pairing.duplicates) set.delete(appid);
    targets = remoteTargets(all, blocked);
    apply();
    applyRemoteArt();
  } catch (err) {
    reportOnce("rescan", err);
  }
}

function repair(): void {
  const before = `${[...pairing.streams].map(([a, c]) => `${a}:${c.map((x) => x.clientid)}`)}|${pairing.duplicates.size}`;
  pairing = pairByGuid(localGames, lists);
  const after = `${[...pairing.streams].map(([a, c]) => `${a}:${c.map((x) => x.clientid)}`)}|${pairing.duplicates.size}`;
  if (after !== before) {
    void logAdd("remoteplay", `${pairing.duplicates.size} remote duplicate(s), ${pairing.streams.size} game(s) to stream`).catch(() => undefined);
  }
  rescan();
}

/** Re-reads the other devices' lists (sync snapshot of the cloud map). */
function readLists(): void {
  try {
    lists = listsByClient(cloudEntries(INSTALLED_KEY_PREFIX), selfClientId);
    repair();
  } catch (err) {
    reportOnce("read", err);
  }
}

function wrap(owner: any, name: string, make: (orig: (...args: any[]) => any) => (...args: any[]) => any): void {
  const orig = owner?.[name];
  if (typeof orig !== "function") throw new Error(`Steam method missing: ${name}`);
  const wrapped = make(orig.bind(owner));
  owner[name] = wrapped;
  restore.push(() => {
    if (owner[name] === wrapped) owner[name] = orig;
  });
}

/** Local appid → when this device started streaming it. Steam reports the LOCAL appid as
 *  started and closed around a stream (measured): the save sync and achievements must not
 *  treat that as a game played here. */
const streamedAt = new Map<number, number>();
/** A start/close of `appid` reported while it was being streamed, not played here. */
const streamedSessions = new Set<number>();
const STREAM_START_WINDOW_MS = 120_000;

/** Called on Steam's "game started" for `appid`: true when it is a stream from this device's
 *  point of view (the game runs on the other device). */
export function isStreamStart(appid: number): boolean {
  const at = streamedAt.get(appid);
  const streamed = (at !== undefined && Date.now() - at < STREAM_START_WINDOW_MS) || streamingCopy(appid) !== null;
  if (streamed) streamedSessions.add(appid);
  return streamed;
}

/** Called on Steam's "game closed" for `appid`: true when that session was a stream. */
export function isStreamEnd(appid: number): boolean {
  if (!streamedSessions.has(appid)) return false;
  streamedSessions.delete(appid);
  streamedAt.delete(appid);
  return true;
}

/** The remote copy of a local shortcut this device is streaming now, if any. */
function streamingCopy(localAppid: number): RemoteCopy | null {
  return pairing.streams.get(localAppid)?.find((c) => hasAppWindow(c.remoteAppid)) ?? null;
}

function copyFor(appid: number, clientid: string): RemoteCopy | null {
  return pairing.streams.get(appid)?.find((c) => c.clientid === clientid) ?? null;
}

let followGeneration = 0;

/** The stream runs: the host reports the game running, or this device has the stream's
 *  window. Measured on the Deck over 4G (#102): after the connection dropped and came back
 *  through the relay, the stream played but the remote entry stayed 11. A window that was
 *  already there when "Transmitir" was pressed (the dropped stream's) does not count until it
 *  has gone away once: it is not the new stream. */
function streamUp(copy: RemoteCopy, staleWindow: { open: boolean }): boolean {
  if (remoteEntry(copy)?.display_status === RUNNING) return true;
  const open = hasAppWindow(copy.remoteAppid);
  if (staleWindow.open) {
    if (!open) staleWindow.open = false;
    return false;
  }
  return open;
}

/** Since when each streamed remote appid has had a window with no running game, and the ones
 *  already repaired while that window lasts. */
const orphanSince = new Map<number, number>();
const repaired = new Set<number>();

/** A stream this device shows (its window exists) that Steam does not count as the running
 *  game, e.g. after a reconnection: "Retomar", "Voltar ao jogo" and "Sair do jogo" had nothing
 *  to act on. Points Steam's running game at it without changing the screen. Only after the
 *  state lasted REPAIR_AFTER_MS (a window closing after "Sair do jogo" must not bring the game
 *  back), and once per window. */
function repairRunningStream(): void {
  const main = mainRunningAppid();
  const seen = new Set<number>();
  for (const [localAppid, copies] of pairing.streams) {
    const copy = copies.find((c) => hasAppWindow(c.remoteAppid));
    if (!copy) continue;
    const remote = copy.remoteAppid;
    seen.add(remote);
    const orphan = main === null || main === localAppid;
    if (!orphan || repaired.has(remote)) {
      orphanSince.delete(remote);
      continue;
    }
    const since = orphanSince.get(remote) ?? Date.now();
    orphanSince.set(remote, since);
    if (Date.now() - since < REPAIR_AFTER_MS) continue;
    orphanSince.delete(remote);
    repaired.add(remote);
    setRunningApp(remote);
    const ok = mainRunningAppid() === remote;
    void logAdd(ok ? "remoteplay" : "error", `${ok ? "" : "remote play: "}${remote} stream had no running game: ${ok ? "restored" : "not restored"}`).catch(() => undefined);
  }
  for (const remote of [...orphanSince.keys()]) if (!seen.has(remote)) orphanSince.delete(remote);
  for (const remote of [...repaired]) if (!seen.has(remote)) repaired.delete(remote);
}

/** Brings the stream up once it runs (Steam stays on the page otherwise). Measured with
 *  Captain Claw and Alan Wake 2 (same name on both devices): Steam put the LOCAL appid in
 *  `RunningApps` only when "Retomar" was pressed, and its `/apprunning` showed a spinner;
 *  the remote app's entry went to `display_status` 4 (running there). `SetRunningApp(remote)`
 *  + `NavigateToRunningApp` then showed the stream. */
async function followStream(copy: RemoteCopy): Promise<void> {
  // a new "Transmitir" (e.g. pressed again after the connection dropped) takes over: the
  // older wait stops quietly instead of logging "not shown" next to the one that worked
  const generation = ++followGeneration;
  const start = Date.now();
  const staleWindow = { open: hasAppWindow(copy.remoteAppid) };
  let attempts = 0;
  let stableSince = 0;
  while (running && Date.now() - start < STREAM_WAIT_MS) {
    await new Promise((r) => setTimeout(r, 250));
    if (generation !== followGeneration) return;
    if (!streamUp(copy, staleWindow)) continue;
    const shown = currentPath() === "/apprunning" && mainRunningAppid() === copy.remoteAppid;
    if (shown) {
      // Steam's own page flow can take the screen back after the first navigation (measured:
      // one navigation as soon as the game ran there left the Deck on the page): done only
      // once the stream has stayed on screen for a while
      if (!stableSince) stableSince = Date.now();
      if (Date.now() - stableSince >= STREAM_STABLE_MS) {
        void logAdd("remoteplay", `${copy.remoteAppid} on screen after ${attempts} navigation(s)`).catch(() => undefined);
        return;
      }
      continue;
    }
    stableSince = 0;
    if (attempts >= STREAM_MAX_NAVIGATIONS) break;
    attempts++;
    try {
      showRunningApp(copy.remoteAppid);
    } catch (err) {
      reportOnce("show stream", err);
      return;
    }
    await new Promise((r) => setTimeout(r, 1000));
  }
  void logAdd("error", `remote play: ${copy.remoteAppid} stream not shown (${attempts} navigation(s))`).catch(() => undefined);
}

/** Host side: a game started by another device's stream ran, but this device's Steam stayed on
 *  its page, so the stream showed the library instead of the game (measured on the Machine:
 *  `SetRunningApp` + `NavigateToRunningApp` there brought Captain Claw up on the Deck). For the
 *  plugin's games only, and only if Steam did not go to the running game by itself. */
export function onLocalGameStarted(appid: number): void {
  if (!running || !localGames.some((g) => g.appid === appid)) return;
  const start = Date.now();
  const check = () => {
    if (!running) return;
    if (currentPath() === "/apprunning") return;
    if (Date.now() - start < HOST_NAVIGATE_MS) {
      setTimeout(check, 250);
      return;
    }
    if (!runningAppids()?.includes(appid)) return;
    // only a game running HERE: on the streaming device Steam also reports the local appid
    // as started, while its local entry stays 11 (measured, Captain Claw on the Deck)
    const local = overview(appid)?.per_client_data?.find?.((e: any) => e?.clientid === "0");
    if (local?.display_status !== RUNNING) return;
    void logAdd("remoteplay", `${appid} started without the game screen: showing it`).catch(() => undefined);
    try {
      showRunningApp(appid);
    } catch (err) {
      reportOnce("show game", err);
    }
  };
  setTimeout(check, 250);
}

function installWraps(): void {
  const part = (what: string, fn: () => void) => {
    try {
      fn();
    } catch (err) {
      reportOnce(what, err);
    }
  };
  part("menu", () =>
    wrap(SteamClient?.Apps, "SetStreamingClientForApp", (orig) => (appid: any, clientid: any, ...rest: any[]) => {
      const id = Number(appid);
      if (!injected.has(id)) return orig(appid, clientid, ...rest);
      const client = String(clientid);
      chosen.set(id, client);
      const o = overview(id);
      if (o) o.selected_clientid = client;
      return Promise.resolve();
    }),
  );
  // "Retomar" on the local page, and Steam's own flow after "Transmitir", point the running
  // game at the LOCAL appid, which has no window: the stream's is the remote appid's
  part("running", () => {
    const store = SteamUIStore;
    const own = Object.prototype.hasOwnProperty.call(store ?? {}, "SetRunningApp");
    const orig = store?.SetRunningApp;
    if (typeof orig !== "function") throw new Error("Steam method missing: SetRunningApp");
    const wrapped = function (this: unknown, appid: any, ...rest: any[]) {
      const copy = streamingCopy(Number(appid));
      return orig.call(store, copy ? copy.remoteAppid : appid, ...rest);
    };
    store.SetRunningApp = wrapped;
    restore.push(() => {
      if (store.SetRunningApp !== wrapped) return;
      if (own) store.SetRunningApp = orig;
      else delete store.SetRunningApp;
    });
  });
  part("stream", () =>
    wrap(SteamClient?.Apps, "StreamGame", (orig) => (appid: any, clientid: any, ...rest: any[]) => {
      const copy = copyFor(Number(appid), String(clientid));
      if (!copy) return orig(appid, clientid, ...rest);
      void logAdd("remoteplay", `stream ${appid} from ${clientid} as ${copy.remoteAppid}`).catch(() => undefined);
      streamedAt.set(Number(appid), Date.now());
      const result = orig(copy.remoteAppid, clientid, ...rest);
      void followStream(copy);
      return result;
    }),
  );
}

export async function startRemotePlay(): Promise<void> {
  if (running) return;
  running = true;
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
  // Without its own id this device would read its own list as another device's (seen once
  // in the log right after a deploy): ask again until Steam answers.
  for (let tries = 0; running && !selfClientId && tries < 60; tries++) {
    try {
      selfClientId = await remotePlayClientId();
    } catch (err) {
      reportOnce("clientid", err);
    }
    if (!selfClientId) await new Promise((r) => setTimeout(r, 1000));
  }
  if (!running) return;
  if (!selfClientId) reportOnce("clientid", "Remote Play client id unknown");
  subscribe();
  stopOverview = onOverviewChanged(apply);
  installWraps();
  readLists();
  applyTimer = setInterval(apply, APPLY_MS);
  rescanTimer = setInterval(rescan, RESCAN_MS);
  if (pending) void flush();
}

/** The plugin's shortcuts on this device and whether each is installed (card present or
 *  remote library installed). Written only when the list changes; also the local side of
 *  the guid pairing. */
export function publishInstalled(games: InstalledGame[]): void {
  pending = games;
  if (gamesKey(games) !== gamesKey(localGames)) {
    localGames = games;
    if (running) repair();
  }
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

/** Plugin unload: Steam's entries, tiles and functions come back; the published key stays
 *  (it is still true). */
export function stopRemotePlay(): void {
  running = false;
  if (applyTimer) clearInterval(applyTimer);
  if (rescanTimer) clearInterval(rescanTimer);
  applyTimer = rescanTimer = null;
  stopCloud?.();
  stopOverview?.();
  stopCloud = stopOverview = null;
  for (const undo of restore.splice(0).reverse()) {
    try {
      undo();
    } catch {
      // already gone
    }
  }
  targets = new Map();
  pairing = { streams: new Map(), duplicates: new Set(), twins: new Map() };
  apply();
  lists = new Map();
  localGames = [];
  chosen.clear();
  orphanSince.clear();
  repaired.clear();
  pending = null;
  published = null;
}
