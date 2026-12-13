// The only file that touches Steam's undocumented API. When Valve changes a
// method, the fix goes here.
//
// Parts adapted from decky-nonsteam-sync (src/steam.ts),
// Copyright (c) 2026, JoseArkadio — BSD 3-Clause.
//
// Measured on the Deck (SteamOS 3.8.28, 2026-10-24) with scripts/spike.mjs: every call
// below works as used here. Results in docs/steam-api-notes.md; run the
// spike again after a Steam update.

import { SHORTCUT_APP_TYPE } from "./remote-play-model";

declare const appStore: any;
declare const appDetailsStore: any;
declare const collectionStore: any;
declare const SteamUIStore: any;
// Typed as `any` on purpose: not every @decky/ui version declares the global,
// and the real signatures are the ones step 0 measures on the Deck.
declare const SteamClient: any;

const apps = (): any => (typeof appStore === "undefined" ? null : appStore);
const collections = (): any => (typeof collectionStore === "undefined" ? null : collectionStore);
const client = (): any => (typeof SteamClient === "undefined" ? null : (SteamClient as any));

function method(owner: any, name: string, label: string): (...args: any[]) => any {
  const fn = owner?.[name];
  if (typeof fn !== "function") throw new Error(`Steam method missing: ${label}`);
  return fn.bind(owner);
}

export interface ShortcutSpec {
  appName: string;
  exe: string;
  startDir: string;
  launchOptions: string;
}

/** Waits for Steam to finish loading the library and the collections.
 *
 *  Measured on the Deck when restarting Steam:
 *  - Decky loads the plugin ~0.5 s BEFORE `appStore.m_bIsInitialized`, and shortcuts
 *    only show up in `appStore` at that moment. Asking earlier answered "the shortcut does
 *    not exist" and the plugin created a duplicate;
 *  - the collections load AFTER that: `SetAppsAsHidden` → `GetCollection` threw
 *    "reading 'get'". We test the "hidden" collection itself, which is what we use.
 *  Until that is ready we decide nothing: throws instead of carrying on blindly. */
function libraryReady(): boolean {
  if (!apps()?.m_bIsInitialized) return false;
  try {
    return Boolean(collections()?.GetCollection?.("hidden"));
  } catch {
    return false;
  }
}

export async function waitForLibrary(timeoutMs = 60_000): Promise<void> {
  const start = Date.now();
  while (!libraryReady()) {
    if (Date.now() - start > timeoutMs) {
      throw new Error("Steam library did not finish loading; not touching shortcuts");
    }
    await new Promise((r) => setTimeout(r, 250));
  }
}

export function shortcutExists(appid: number): boolean {
  return Boolean(apps()?.GetAppOverviewByAppID?.(appid));
}

export async function addShortcut(spec: ShortcutSpec): Promise<number> {
  const apps = client()?.Apps;
  const appid: number = await method(apps, "AddShortcut", "SteamClient.Apps.AddShortcut")(
    spec.appName,
    spec.exe,
    startDirOf(spec.startDir),
    spec.launchOptions,
  );
  if (!appid) throw new Error("AddShortcut returned no appid");
  // Measured in nonsteam-sync: AddShortcut ignores the name and uses the executable's. Here the
  // exe is /bin/bash, so without this every card would become a tile named "bash".
  method(apps, "SetShortcutName", "SteamClient.Apps.SetShortcutName")(appid, spec.appName);
  method(apps, "SetShortcutLaunchOptions", "SteamClient.Apps.SetShortcutLaunchOptions")(appid, spec.launchOptions);
  return appid;
}

/** Deletes a shortcut from the active Steam account. The caller must own the appid. */
export function removeShortcut(appid: number): void {
  method(client()?.Apps, "RemoveShortcut", "SteamClient.Apps.RemoveShortcut")(appid);
}

/** Reapplies name, exe, folder and options. The card's mount point changes between
 *  devices and labels, and the shortcut stores a fixed path. */
export function updateShortcut(appid: number, spec: ShortcutSpec): void {
  const apps = client()?.Apps;
  method(apps, "SetShortcutName", "SteamClient.Apps.SetShortcutName")(appid, spec.appName);
  // Measured in nonsteam-sync: AddShortcut quotes the exe, SetShortcutExe stores it verbatim.
  const quoted = spec.exe.startsWith('"') ? spec.exe : `"${spec.exe}"`;
  method(apps, "SetShortcutExe", "SteamClient.Apps.SetShortcutExe")(appid, quoted);
  apps?.SetShortcutStartDir?.(appid, startDirOf(spec.startDir));
  method(apps, "SetShortcutLaunchOptions", "SteamClient.Apps.SetShortcutLaunchOptions")(appid, spec.launchOptions);
}

function startDirOf(dir: string): string {
  return dir.endsWith("/") ? dir : `${dir}/`;
}

export function setHidden(appid: number, hidden: boolean): void {
  method(collections(), "SetAppsAsHidden", "collectionStore.SetAppsAsHidden")([appid], hidden);
}

export function isHidden(appid: number): boolean {
  return Boolean(collections()?.BIsHidden?.(appid));
}

// 0 = vertical capsule, 1 = hero, 2 = logo, 3 = horizontal capsule (measured in nonsteam-sync).
const ASSET_TYPE: Record<string, number> = { capsule: 0, hero: 1, logo: 2, horizontal: 3 };

/** Applies the card's artwork. One artwork failing does not block the others;
 *  returns the list of what failed. */
export async function applyArtwork(
  appid: number,
  artwork: Record<string, string>,
  toBase64: (path: string) => Promise<string>,
): Promise<string[]> {
  const set = method(client()?.Apps, "SetCustomArtworkForApp", "SteamClient.Apps.SetCustomArtworkForApp");
  const failed: string[] = [];
  for (const [kind, path] of Object.entries(artwork)) {
    const assetType = ASSET_TYPE[kind];
    if (assetType === undefined) continue;
    try {
      const data = await toBase64(path);
      if (!data) throw new Error("empty image");
      const ext = (path.split(".").pop() ?? "").toLowerCase();
      await set(appid, data, ext === "jpg" || ext === "jpeg" ? "jpg" : "png", assetType);
    } catch (err) {
      failed.push(`${kind}: ${err}`);
    }
  }
  return failed;
}

/** A shortcut's icon. Steam stores only the path and reads the file on demand (measured
 *  on the Deck, 2026-10-27): so the path must be on the SSD, never on the card. */
export function setShortcutIcon(appid: number, path: string): void {
  method(client()?.Apps, "SetShortcutIcon", "SteamClient.Apps.SetShortcutIcon")(appid, path);
}

/** steamid64 of the logged-in account; `null` = could not tell. */
export function currentSteamId(): string | null {
  const id = (globalThis as any).App?.m_CurrentUser?.strSteamID;
  return typeof id === "string" && /^\d+$/.test(id) ? id : null;
}

/** Reconciles again after Steam finishes changing accounts. Polling here is intentional:
 * Steam exposes account state globally but no stable login/logout callback was found. */
export function onSteamAccountChanged(callback: (steamid: string) => void): () => void {
  let previous = currentSteamId();
  const timer = setInterval(() => {
    const next = currentSteamId();
    if (!next || next === previous) return;
    previous = next;
    callback(next);
  }, 1000);
  return () => clearInterval(timer);
}

export type CompatibilityPlatform = "deck" | "machine";

// Measured 2026-11-30 through SteamClient.System.GetSystemInfo on SteamOS 3.9.5:
// Jupiter (Steam Deck) reports 544; Fremont (Steam Machine) reports 546.
let compatibilityPlatform: Promise<CompatibilityPlatform> | null = null;
export function currentCompatibilityPlatform(): Promise<CompatibilityPlatform> {
  if (!compatibilityPlatform) {
    compatibilityPlatform = (async () => {
      const getInfo = method(client()?.System, "GetSystemInfo", "SteamClient.System.GetSystemInfo");
      const info = await Promise.race([
        getInfo(),
        new Promise<never>((_, reject) => setTimeout(() => reject(new Error("GetSystemInfo timed out")), 3000)),
      ]);
      if (Number(info?.eGamingDeviceType) === 544) return "deck";
      if (Number(info?.eGamingDeviceType) === 546) return "machine";
      throw new Error(`unsupported gaming device type: ${String(info?.eGamingDeviceType)}`);
    })().catch((err) => {
      compatibilityPlatform = null;
      throw err;
    });
  }
  return compatibilityPlatform;
}
export interface SteamLibrary {
  path: string;
  mounted: boolean;
  /** Steam's `bIsFixed`. It only tells the card apart on the Deck: on the Steam Machine, the
   *  card in the USB reader comes as fixed (measured on 2026-10-24). `libraryCard` decides. */
  fixed: boolean;
  apps: number[];
}

/** Steam's internal library (`~/.local/share/Steam`) is always index 0 (measured
 *  on the Deck and the Steam Machine, 2026-10-25). Not `bIsDefaultFolder`: that flag is the
 *  default install location and moves to the card when the user picks it on install. With
 *  it, a card chosen as default vanished: no badge and no portable saves. */
const isInternal = (folder: any): boolean => folder?.nFolderIndex === 0;

/** Library list once loaded. Measured on the Deck when restarting Steam: it comes
 *  empty at first and, ~3 s later, shows up whole at once with no Steam notification.
 *  The internal library always exists, so a list without it = still loading. Using the
 *  empty list as a snapshot would make the inserted card look inserted on the next notice. */
async function installFolders(timeoutMs = 60_000): Promise<any[]> {
  const get = method(client()?.InstallFolder, "GetInstallFolders", "SteamClient.InstallFolder.GetInstallFolders");
  const start = Date.now();
  for (;;) {
    const folders: any[] = await get();
    if (Array.isArray(folders) && folders.some(isInternal)) return folders;
    if (Date.now() - start > timeoutMs) throw new Error("Steam library folders did not finish loading");
    await new Promise((r) => setTimeout(r, 250));
  }
}

/** Steam libraries other than the internal one, mounted or not, with the installed appids.
 *
 *  Measured on the Deck (2026-10-24, SteamOS 3.9.5): every library Steam has ever seen becomes
 *  a folder in `GetInstallFolders()`, mounted or not. The one of the card in the reader has
 *  `bIsMounted: true`. Those of absent cards stay in the list with `bIsMounted: false`
 *  and the appids they had: callers that want only what is in the reader filter by `mounted`. */
export async function steamLibraries(): Promise<SteamLibrary[]> {
  const folders = await installFolders();
  return folders
    .filter((f) => f && !isInternal(f) && f.strFolderPath)
    .map((f) => ({
      path: String(f.strFolderPath),
      mounted: Boolean(f.bIsMounted),
      fixed: Boolean(f.bIsFixed),
      apps: (f.vecApps ?? []).map((a: any) => Number(a?.nAppID)).filter((appid: number) => appid > 0),
    }));
}

/** Appids installed in each mounted library, including the internal one (SSD). */
export async function mountedLibraries(): Promise<{ path: string; apps: number[] }[]> {
  const folders = await installFolders();
  return folders
    .filter((f) => f?.strFolderPath && (f.bIsMounted || isInternal(f)))
    .map((f) => ({
      path: String(f.strFolderPath),
      apps: (f.vecApps ?? []).map((a: any) => Number(a?.nAppID)).filter((appid: number) => appid > 0),
    }));
}

/** Notifies when libraries appear, disappear or change contents. Returns the unsubscribe function.
 *  Measured on the Deck: the notification arrives less than 1 s after the card mounts or unmounts. */
export function onInstallFoldersChanged(callback: () => void): () => void {
  const registration = client()?.InstallFolder?.RegisterForInstallFolderChanges?.(callback);
  return () => registration?.unregister?.();
}

/** Shortcut gameid = (appid << 32) | 0x02000000. Prefers the value Steam exposes. */
function gameIdOf(appid: number): string {
  const fromStore = apps()?.GetAppOverviewByAppID?.(appid)?.m_gameid;
  if (fromStore) return String(fromStore);
  return ((BigInt(appid >>> 0) << 32n) | 0x02000000n).toString();
}

export function runGame(appid: number): void {
  method(client()?.Apps, "RunGame", "SteamClient.Apps.RunGame")(gameIdOf(appid), "", -1, 100);
}

/** Steam game: the overview has no `m_gameid` (measured on the Deck) and the gameid is the
 *  appid itself, without the shortcut bits. */
export function runSteamGame(appid: number): void {
  method(client()?.Apps, "RunGame", "SteamClient.Apps.RunGame")(String(appid), "", -1, 100);
}

/** Waits for the game to be in `appStore`, up to `timeoutMs`. Returns false if it never
 *  showed up. Measured on the Deck (2026-11-01): right after `AddShortcut` the shortcut is
 *  not there yet and opening its page bounces to `/library/home`; it showed up ~130 ms later. */
export async function waitForApp(appid: number, timeoutMs = 5_000): Promise<boolean> {
  const start = Date.now();
  while (!shortcutExists(appid)) {
    if (Date.now() - start > timeoutMs) return false;
    await new Promise((r) => setTimeout(r, 50));
  }
  return true;
}

/** Opens the game's page in the library. Call `waitForApp` first for a new shortcut. */
export function openGamePage(appid: number): void {
  method(typeof SteamUIStore === "undefined" ? null : SteamUIStore, "Navigate", "SteamUIStore.Navigate")(
    `/library/app/${appid}`,
  );
}

/** Path of the Big Picture window's current route (`null` = unknown). Measured on the Deck
 *  (2026-11-14, issue #53): `SteamUIWindows[0].m_history.location.pathname` follows the
 *  route a plugin opens with `Navigation.Navigate`. */
export function currentPath(): string | null {
  const path = windowHistory()?.location?.pathname;
  return typeof path === "string" ? path : null;
}

/** The Big Picture window's history (`null` = not found). Measured on the Deck (2026-11-14,
 *  issue #53): a memory history with `length, action, location, createHref, push, replace, go,
 *  goBack, goForward, block, listen`; no `entries` or `index`. Every entry has its own
 *  `location.key`. */
export interface WindowHistory {
  action: string;
  location: { pathname: string; key?: string };
  replace(path: string): void;
  go(n: number): void;
  listen(cb: (location: { pathname: string; key?: string }, action: string) => void): () => void;
}

export function windowHistory(): WindowHistory | null {
  try {
    const store = typeof SteamUIStore === "undefined" ? null : SteamUIStore?.m_WindowStore ?? SteamUIStore?.WindowStore;
    const history = store?.SteamUIWindows?.[0]?.m_history;
    return history && typeof history.listen === "function" ? history : null;
  } catch {
    return null;
  }
}

/** Notifies when a game starts (`running` true) or closes, with its appid (a shortcut's
 *  appid, not the gameid). Measured with spike.mjs: `RegisterForAppLifetimeNotifications`
 *  reports `{unAppID, bRunning}` at start and exit; for a shortcut the start comes as soon as
 *  Steam runs the launch command (the save sync wrapper downloads after it). Returns the
 *  unsubscribe function. */
export function onAppLifetime(callback: (appid: number, running: boolean) => void): () => void {
  const registration = client()?.GameSessions?.RegisterForAppLifetimeNotifications?.((e: any) => {
    if (e && typeof e.bRunning === "boolean" && Number(e.unAppID) > 0) callback(Number(e.unAppID), e.bRunning);
  });
  return () => registration?.unregister?.();
}

export function appName(appid: number): string {
  return apps()?.GetAppOverviewByAppID?.(appid)?.display_name || `app ${appid}`;
}

/** Steam app_type 1 is a game. Tools such as Proton, runtimes and redistributables use other
 * values (measured 2026-11-29: Proton and Steam Linux Runtime are type 4). */
export function isSteamGame(appid: number): boolean {
  return Number(apps()?.GetAppOverviewByAppID?.(appid)?.app_type) === 1;
}

/** The game's icon as an `<img>` URL; `null` = none. Measured on the Deck (2026-10-31): a
 *  shortcut gives a `data:` URI with its `SetShortcutIcon` icon, a Steam game gives the CDN
 *  URL. Cosmetic: never throws. */
export function appIcon(appid: number): string | null {
  try {
    const overview = apps()?.GetAppOverviewByAppID?.(appid);
    const url = overview ? apps()?.GetIconURLForApp?.(overview) : null;
    return typeof url === "string" && url ? url : null;
  } catch {
    return null;
  }
}

/** Some game is running now. When unsure (store missing), answers yes: the worst case is
 *  not auto-starting. */
export function gameRunning(): boolean {
  const running = typeof SteamUIStore === "undefined" ? undefined : SteamUIStore?.RunningApps;
  return !Array.isArray(running) || running.length > 0;
}

/** Appids of the running games. `null` = unknown (store missing or item without appid): when
 *  unsure, portable saves touch no prefix at all. */
export function runningAppids(): number[] | null {
  const running = typeof SteamUIStore === "undefined" ? undefined : SteamUIStore?.RunningApps;
  if (!Array.isArray(running)) return null;
  const ids = running.map((app: any) => Number(app?.appid));
  return ids.every((id) => id > 0) ? ids : null;
}

/** The game's launch options (`undefined` = could not tell).
 *
 *  Measured (2026-10-25): `appDetailsStore.GetAppDetails(appid)` only has data after
 *  Steam loads the details, which happens when the game's page is opened. Without a cache,
 *  `SteamClient.Apps.RegisterForAppDetails` forces the load: the callback arrived in ~40 ms with
 *  `strLaunchOptions`. The text is stored per device. */
export async function launchOptions(appid: number): Promise<string | undefined> {
  const details = await appDetails(appid, (d) => typeof d?.strLaunchOptions === "string");
  return typeof details?.strLaunchOptions === "string" ? details.strLaunchOptions : undefined;
}

/** The shortcut's executable as Steam stores it, quotes included (`undefined` = could not
 *  tell). Measured on the Deck (2026-12-13): the app overview has no executable; loading the
 *  details of all 36 shortcuts in parallel took 42 ms (issue #108). */
export async function shortcutExe(appid: number): Promise<string | undefined> {
  const details = await appDetails(appid, (d) => typeof d?.strShortcutExe === "string");
  return typeof details?.strShortcutExe === "string" ? details.strShortcutExe : undefined;
}

/** Steam's own game (`app_type` 1), a non-Steam shortcut, or anything else (tool, demo,
 *  soundtrack, unknown appid). */
export function appKind(appid: number): "steam" | "shortcut" | null {
  const type = apps()?.GetAppOverviewByAppID?.(appid)?.app_type;
  return type === 1 ? "steam" : type === SHORTCUT_APP_TYPE ? "shortcut" : null;
}

/** The app details from `appDetailsStore` when `ready` says they are loaded, otherwise loaded
 *  through `RegisterForAppDetails` (up to 3 s). `undefined` = could not load. */
function appDetails(appid: number, ready: (details: any) => boolean): Promise<any | undefined> {
  try {
    const cached = typeof appDetailsStore === "undefined" ? undefined : appDetailsStore?.GetAppDetails?.(appid);
    if (ready(cached)) return Promise.resolve(cached);
  } catch {
    // fall through to the load
  }
  return new Promise((resolve) => {
    let registration: any = null;
    let finished = false;
    const finish = (value: any) => {
      if (finished) return;
      finished = true;
      try {
        registration?.unregister?.();
      } catch {
        // nothing to undo
      }
      resolve(value);
    };
    try {
      registration = client()?.Apps?.RegisterForAppDetails?.(appid, (details: any) => finish(details ?? undefined));
    } catch {
      return finish(undefined);
    }
    // the callback may have arrived before `registration` existed
    if (finished) registration?.unregister?.();
    else if (!registration) finish(undefined);
    else setTimeout(() => finish(undefined), 3000);
  });
}

/** Native Steam app launch options. Measured on the Deck (SteamOS 3.9.5, 2026-11-29):
 * `SetAppLaunchOptions(appid, options)` persisted an unchanged string; `RegisterForAppDetails`
 * exposed the same value in `strLaunchOptions`. */
export function setSteamLaunchOptions(appid: number, options: string): void {
  method(client()?.Apps, "SetAppLaunchOptions", "SteamClient.Apps.SetAppLaunchOptions")(appid, options);
}

// Steam cloud config storage, namespace 1 (`collectionStore.m_cloudStorage`): where the
// library collections live, synced between the account's devices in ~2–3 s, also outside
// the LAN (measured 2026-12-12, issue #103). The plugin's keys never use the
// `user-collections.` prefix, which is the only one the collections code reads.
function cloudStorage(): any {
  const storage = collections()?.m_cloudStorage;
  if (!storage) throw new Error("Steam cloud storage missing");
  return storage;
}

/** The storage object appears some time after the plugin loads (measured after a deploy). */
export function cloudReady(): boolean {
  return Boolean(collections()?.m_cloudStorage);
}

/** Throws when Steam refuses the write (`StoreString failed with eResult N`). */
export async function cloudStore(key: string, value: string): Promise<void> {
  await method(cloudStorage(), "StoreString", "m_cloudStorage.StoreString")(key, value);
}

/** Async: without `await` Steam returns a Promise (measured). `null` = no such key. */
export async function cloudGet(key: string): Promise<string | null> {
  const value = await method(cloudStorage(), "GetString", "m_cloudStorage.GetString")(key);
  return typeof value === "string" ? value : null;
}

/** Synchronous snapshot of every key with `prefix` (full key → value). */
export function cloudEntries(prefix: string): [string, string][] {
  const map = method(cloudStorage(), "GetMapForPrefix", "m_cloudStorage.GetMapForPrefix")(prefix);
  return Array.from(map.entries() as Iterable<[string, string]>).map(([key, value]) => [prefix + key, value]);
}

/** Called with the changed keys, locally or from another device (~2.6 s after the remote
 *  write, measured); once at registration with every key. */
export function onCloudChange(callback: (keys: string[]) => void): () => void {
  const registration = method(cloudStorage(), "RegisterForChangeNotifications", "m_cloudStorage.RegisterForChangeNotifications")(
    (_namespace: unknown, keys: unknown) => callback(Array.isArray(keys) ? keys.map(String) : []),
  );
  return () => registration?.Unregister?.();
}

/** This device's Remote Play client id: the `clientid` the account's other devices see in
 *  `per_client_data`. Async, and the same for every Steam account on the device (measured). */
export async function remotePlayClientId(): Promise<string | null> {
  const id = await client()?.RemotePlay?.GetClientID?.();
  return typeof id === "string" && /^\d+$/.test(id) ? id : null;
}

/** Shows or hides an app's library tile (#87, a remote duplicate). Measured on the Deck
 *  (2026-12-12): `appStore.allApps`, which the system collections ("Não Steam"…) derive from,
 *  filters on `visible_in_game_list`; the overview is not observable, so the app map is told by
 *  re-setting the entry. A dynamic user collection keeps its own set (`m_setApps`) and its
 *  update skips invisible apps without removing them, so the app is taken out of those sets
 *  too (never from a manually added list). Memory only: Steam's next overview of the app
 *  brings its own value back, so callers re-apply. Returns false when the app is unknown. */
export function setOverviewVisible(appid: number, visible: boolean): boolean {
  const map = apps()?.m_mapApps;
  const o = map?.get?.(appid);
  if (!o) return false;
  if (o.visible_in_game_list !== visible) {
    o.visible_in_game_list = visible;
    map.delete(appid);
    map.set(appid, o);
  }
  for (const c of collections()?.userCollections ?? []) {
    if (!c?.bIsDynamic || c.m_setAddedManually?.has?.(appid)) continue;
    if (!visible && c.m_setApps?.has?.(appid)) c.m_setApps.delete(appid);
    else if (visible && typeof c.UpdateApps === "function") c.UpdateApps([o], []);
  }
  return true;
}

/** Brings a running app (a stream) to the screen: what Steam's own "Conectar-se" does
 *  (measured, #87). */
export function showRunningApp(appid: number): void {
  setRunningApp(appid);
  const store = SteamUIStore?.m_WindowStore ?? SteamUIStore?.WindowStore;
  method(store?.SteamUIWindows?.[0], "NavigateToRunningApp", "SteamUIWindows[0].NavigateToRunningApp")();
}

/** Makes the app Steam's running game ("Jogo atual", "Retomar") without leaving the screen.
 *  Measured on the Deck (#102): after a stream reconnected over the relay Steam ran the
 *  stream with no running app (`m_runningAppIDs` [0]); this put the remote appid back. */
export function setRunningApp(appid: number): void {
  method(SteamUIStore, "SetRunningApp", "SteamUIStore.SetRunningApp")(appid);
}

/** Whether Steam has a window for the app: a stream's window belongs to the REMOTE appid
 *  (measured on the Deck, #87). */
export function hasAppWindow(appid: number): boolean {
  try {
    const store = SteamUIStore?.m_WindowStore ?? SteamUIStore?.WindowStore;
    return Boolean(store?.BHasAppWindow?.(appid));
  } catch {
    return false;
  }
}

/** Every app overview Steam knows, hidden ones included (`allApps` drops the invisible). */
export function allOverviews(): any[] {
  const map = apps()?.m_mapApps;
  if (map?.values) return Array.from(map.values());
  const all = apps()?.allApps;
  return Array.isArray(all) ? all : [];
}

/** The game Steam shows as running (first of `m_runningAppIDs`); `null` = none. */
export function mainRunningAppid(): number | null {
  const id = typeof SteamUIStore === "undefined" ? undefined : Number(SteamUIStore?.MainRunningAppID);
  return id && id > 0 ? id : null;
}

/** Asks Steam to load a shortcut's `icon_data` (what `GetIconURLForApp` does on render). */
export function requestIconData(appid: number): void {
  client()?.Apps?.RequestIconDataForApp?.(appid);
}

/** Steam's own playtime of an app on this device. Measured on the Deck (2026-12-13): for a
 *  shortcut `GetPlaytime` is async and gives `{nPlaytimeForever, nPlaytimeLastTwoWeeks,
 *  rtLastTimePlayed}` (minutes, seconds); the overview's `minutes_playtime_forever` is 0 for
 *  every shortcut. While the game runs the count goes up once a minute. */
export async function localPlaytime(appid: number): Promise<{ minutes: number; last: number }> {
  const p = await method(client()?.Apps, "GetPlaytime", "SteamClient.Apps.GetPlaytime")(appid);
  return { minutes: Number(p?.nPlaytimeForever) || 0, last: Number(p?.rtLastTimePlayed) || 0 };
}

/** Lets `adjust` change an app's details before Steam's store gets them. Measured on the Deck
 *  (2026-12-13): the game page's "TEMPO DE JOGO" / "ÚLTIMA SESSÃO" come from
 *  `appDetailsStore` (`nPlaytimeForever`, `rtLastTimePlayed`), fed by
 *  `SteamClient.Apps.RegisterForAppDetails(appid, cb)` — never from `GetPlaytime`. The store
 *  registers when a page (or anything else) first asks for the app and unregisters when the
 *  last user leaves; every callback brings a fresh plain object (one at registration, one when
 *  a game closes with the new count). Returns the undo. */
export function wrapAppDetails(adjust: (appid: number, details: any) => void): () => void {
  const owner = client()?.Apps;
  const orig = owner?.RegisterForAppDetails;
  if (typeof orig !== "function") throw new Error("Steam method missing: SteamClient.Apps.RegisterForAppDetails");
  const wrapped = (appid: any, callback: any, ...rest: any[]) => {
    if (typeof callback !== "function") return orig.call(owner, appid, callback, ...rest);
    const id = Number(appid);
    return orig.call(
      owner,
      appid,
      (details: any, ...more: any[]) => {
        if (details && typeof details === "object") {
          try {
            adjust(id, details);
          } catch {
            // Steam's value is shown as is
          }
        }
        return callback(details, ...more);
      },
      ...rest,
    );
  };
  owner.RegisterForAppDetails = wrapped;
  return () => {
    if (owner.RegisterForAppDetails === wrapped) owner.RegisterForAppDetails = orig;
  };
}

/** Makes `appDetailsStore` ask Steam again for an app it is watching (an open game page), so
 *  the current `wrapAppDetails` applies. Measured: a new registration is answered at once with
 *  the details. An app nobody watches is left alone: its next registration goes through the
 *  wrap anyway. */
export function refreshAppDetails(appid: number): void {
  const store = typeof appDetailsStore === "undefined" ? null : appDetailsStore;
  const entry = store?.m_mapAppData?.get?.(appid);
  if (!entry || !(entry.cRegistered > 0) || typeof store.AppDetailsChanged !== "function") return;
  const apps = client()?.Apps;
  entry.hAppDetails?.unregister?.();
  entry.hAppDetails = method(apps, "RegisterForAppDetails", "SteamClient.Apps.RegisterForAppDetails")(appid, store.AppDetailsChanged);
}
