import { toaster } from "@decky/api";
import { ConfirmModal, showModal } from "@decky/ui";
import { createElement } from "react";
import {
  Card,
  PortableMode,
  PortableResults,
  PortableStatus,
  RaGame,
  RegistryRecord,
  RemoteGame,
  SaveRecord,
  artworkBase64,
  currentCards,
  getSettings,
  libraryCard,
  logAdd,
  portableSet,
  portableSync,
  portableUnlinkDangling,
  raGame,
  raStatus,
  registryAll,
  registryDuplicates,
  registryPut,
  remoteArtworkBase64,
  remoteCancel,
  remoteGames,
  remoteGetConfig,
  remoteInstall,
  remotePause,
  remoteRefresh,
  remoteResume,
  remoteUninstall,
  savesPush,
  savesStatus,
  shortcutIcon,
  steamSaveLaunchOptions,
  steamSaveSet,
  steamSavesList,
} from "./backend";
import { RemoteDisplay, setRemoteDisplay } from "./remote-steam";
import { publishInstalled } from "./remote-play";
import { setPlaytimeGames } from "./playtime";
import { InstalledGame } from "./remote-play-model";
import { applyRemoteGameResult, remoteUninstallableAppids } from "./remote-menu";
import {
  ShortcutSpec,
  addShortcut,
  appIcon,
  appName,
  appKind,
  applyArtwork,
  currentSteamId,
  currentCompatibilityPlatform,
  CompatibilityPlatform,
  gameRunning,
  isHidden,
  isSteamGame,
  launchOptions,
  mountedLibraries,
  openGamePage,
  removeShortcut,
  runningAppids,
  steamLibraries,
  runGame,
  runSteamGame,
  setHidden,
  setShortcutIcon,
  setSteamLaunchOptions,
  shortcutExe,
  shortcutExists,
  updateShortcut,
  waitForApp,
  waitForLibrary,
} from "./steam";
import { showBadges, showCompatibility, showPlatforms } from "./steam-badges";
import { createPlatformLookup } from "./platform-model";
import { setTabApps } from "./library-tabs";
import { setStorageLibrary } from "./storage";
import {
  achievementsSession,
  forgetAchievements,
  newAchievementsSession,
  onAchievementsViewed,
  publishAchievements,
  trackAchievements,
  trackedAchievements,
} from "./achievements";

const TITLE = "InsertPlay";

/** Game icon for the toast's `logo` slot (the square left of the title). Without an icon,
 *  or if the image fails to load (Steam game offline), the toast stays text only. */
function gameLogo(appid: number | undefined) {
  const src = appid === undefined ? null : appIcon(appid);
  if (!src) return undefined;
  return createElement("img", {
    src,
    alt: "",
    style: { width: "100%", height: "100%", objectFit: "cover" },
    onError: (e: { currentTarget: HTMLImageElement }) => {
      e.currentTarget.style.visibility = "hidden";
    },
  });
}

/** Shortcut appid of each mounted InsertPlay card: `card_removed` only carries mount and
 *  label. Filled by ensureCard, so the load-time reconciliation also fills it. */
const cardApps = new Map<string, number>();

/** Single queue: insertion, removal and reconciliation touch the same shortcut and the
 *  same registry. In parallel, a removal could hide the shortcut an insertion had
 *  just shown. */
let chain: Promise<unknown> = Promise.resolve();
export function enqueue<T>(work: () => Promise<T>): Promise<T> {
  // every shortcut decision depends on the loaded library (see waitForLibrary)
  const guarded = async () => {
    await waitForLibrary();
    return work();
  };
  const next = chain.then(guarded, guarded);
  chain = next.catch(() => undefined);
  return next;
}

/** Where a shortcut comes from: a card or a remote library game. */
interface ShortcutSource {
  guid: string;
  spec: ShortcutSpec;
  artwork?: Record<string, string>;
  toBase64: (path: string) => Promise<string>;
  icon?: string | null;
  raGameId: number | null;
  raSubsetIds: number[];
  /** `game.platform` of the manifest, for the platform badge (#108). */
  platform: string | null;
  /** Extra fields saved in the registry record (e.g. `source: "library"`). */
  record?: Partial<RegistryRecord>;
}

/** Creates or updates the shortcut of `src.guid` and saves the registry record. Shared by
 *  cards and the remote library, so the same guid is always the same shortcut. */
async function ensureShortcut(src: ShortcutSource, update = true): Promise<{ appid: number; created: boolean }> {
  const { guid, spec } = src;
  // Only the registry ties a shortcut to a card, always by guid. Adopting by name
  // overwrote other people's shortcuts with the same name and made two cards with the
  // same name share a shortcut (PR #2 review). An appid another guid also claims
  // is not trustworthy: we create our own shortcut.
  const registry = await loadRegistry();
  const known = registry[guid];
  const claimedByOther =
    known !== undefined &&
    Object.entries(registry).some(([other, record]) => other !== guid && record.appid === known.appid);
  let appid = known && !claimedByOther && shortcutExists(known.appid) ? known.appid : null;
  let created = false;

  if (appid === null) {
    appid = await addShortcut(spec);
    created = true;
    await logAdd("add", `${spec.appName}: shortcut ${appid} created`);
  } else if (update) {
    updateShortcut(appid, spec);
  }

  let artworkApplied = Boolean(known?.artworkApplied) && !created && known?.appid === appid;
  if (src.record?.artworkVersion) {
    artworkApplied = artworkApplied && known?.artworkVersion === src.record.artworkVersion;
  }
  if (!artworkApplied && src.artwork && Object.keys(src.artwork).length) {
    const failed = await applyArtwork(appid, src.artwork, src.toBase64);
    if (failed.length) await logAdd("error", `${spec.appName}: artwork failed: ${failed.join("; ")}`);
    artworkApplied = failed.length === 0;
  }
  if (src.icon) await ensureIcon(spec.appName, guid, src.icon, appid);
  await saveRecord(guid, { appid, appName: spec.appName, artworkApplied, raGameId: src.raGameId, raSubsetIds: src.raSubsetIds, platform: src.platform, ...src.record });
  return { appid, created };
}

/** Ensures the card's shortcut exists and makes it visible. `launch` is only true on a
 *  real insertion; the load-time reconciliation never opens the page or starts a game. Returns the appid. */
async function ensureCard(card: Card, launch: boolean): Promise<number | null> {
  if (card.error || !card.guid || !card.appName || !card.exe) {
    const why = card.error ?? "incomplete manifest";
    await logAdd("error", `${card.label}: ${why}`);
    toaster.toast({ title: TITLE, body: `Cartão ${card.label} não pôde ser lido: ${why}`, duration: 10000 });
    return null;
  }
  const raGameId = card.game?.retroAchievements?.gameId ?? null;
  const raSubsetIds = card.game?.retroAchievements?.subsetGameIds ?? [];
  const { appid } = await ensureShortcut({
    guid: card.guid,
    spec: {
      appName: card.appName,
      exe: card.exe,
      startDir: card.startDir ?? card.mount,
      launchOptions: card.launchOptions ?? "",
    },
    artwork: card.artwork,
    toBase64: (p) => artworkBase64(p),
    icon: card.icon,
    raGameId,
    raSubsetIds,
    platform: card.game?.platform ?? null,
  });
  // the inserted card wins over a remote library install of the same guid ({SD_ROOT} = the
  // card); the library spec is applied again when the card leaves
  libraryApplied.delete(card.guid);
  setHidden(appid, false);
  cardApps.set(card.mount, appid);
  // outside the queue: the API can take seconds and the game may already be starting
  if (raGameId) void showAchievements(appid, raIdsOf(raGameId, raSubsetIds), "auto");
  else forgetAchievements(appid);

  if (launch) await onInsert(appid, card.appName, runGame);
  else toaster.toast({ title: TITLE, body: `${card.appName} disponível`, logo: gameLogo(appid) });
  return appid;
}

/** The "Ao inserir" setting, for the single game of a card just inserted (issue #38). With a
 *  game already running it only notifies: neither the page nor the start pulls the user out
 *  of the game. */
async function onInsert(appid: number, name: string, run: (appid: number) => void): Promise<void> {
  const logo = gameLogo(appid);
  const { onInsert: setting } = await getSettings();
  const action = gameRunning() ? "none" : setting;
  if (action === "launch") {
    toaster.toast({ title: TITLE, body: `Iniciando ${name}…`, logo });
    await logAdd("launch", `${name} (${appid})`);
    run(appid);
    return;
  }
  toaster.toast({ title: TITLE, body: `${name} disponível`, logo });
  if (action !== "page") return;
  if (!(await waitForApp(appid))) {
    await logAdd("error", `${name}: page not opened, ${appid} missing from the library`);
    return;
  }
  // a game may have started during the wait (PR #39 review)
  if (gameRunning()) return;
  openGamePage(appid);
  await logAdd("page", `${name} (${appid})`);
}

/** Shortcut icon from the copy on the SSD (issue #17). Runs on every insertion, not only
 *  on creation: a new icon on the card becomes a new path. The backend decides whether to
 *  apply it (it does not overwrite an icon the user chose). A failure does not stop the flow. */
async function ensureIcon(name: string, guid: string, source: string, appid: number): Promise<void> {
  try {
    const steamid = currentSteamId();
    if (!steamid) throw new Error("unknown Steam account");
    const icon = await shortcutIcon(steamid, appid, guid, source);
    if (!icon) throw new Error("backend refused (see log)");
    if (!icon.apply) return;
    setShortcutIcon(appid, icon.path);
    await logAdd("icon", `${name}: ${icon.path}`);
  } catch (err) {
    await logAdd("error", `${name}: icon failed: ${err instanceof Error ? err.message : err}`);
  }
}

/** A fetch younger than this is not repeated on insertion or startup. */
const ACHIEVEMENTS_FRESH_SECONDS = 120;
const JUST_FETCHED_SECONDS = 5;
/** RA registers an unlock when it happens, but the emulator may still be sending it as
 *  the game closes. */
const AFTER_GAME_MS = 5000;

const reportedAchievementErrors = new Set<string>();

/** "cache": only what the backend already has (startup, absent cards); "auto": also the API
 *  when the cache is old (insertion); "force": always the API ("Atualizar agora", login). */
type AchievementsLoad = "cache" | "auto" | "force";

/** GameIDs of a card's achievements: the game, then its RA subsets (issue #30). */
function raIdsOf(gameId: number | null | undefined, subsets: number[] | null | undefined): number[] {
  return gameId ? [gameId, ...(subsets ?? [])] : [];
}

/** Progress of each GameID, the backend's cache first (it goes to the API when there is
 *  none). One request at a time: a card may list up to 10 subsets. A GameID with nothing is
 *  left out: the others are still shown. */
async function raGames(ids: number[], refresh: boolean): Promise<RaGame[]> {
  const games: RaGame[] = [];
  for (const id of ids) {
    const game = await raGame(id, refresh);
    if (game) games.push(game);
  }
  return games;
}

/** RetroAchievements progress of a shortcut (issue #24): the cache first, so the page has
 *  something right away, then the API as `mode` says. `ids` = the game, then its subsets
 *  (one Steam achievement set each). Never throws: achievements are cosmetic, and a
 *  failure is logged once per session. */
async function showAchievements(appid: number, ids: number[], mode: AchievementsLoad): Promise<void> {
  trackAchievements(appid, ids);
  const session = achievementsSession();
  try {
    // without a cache, the backend already goes to the API here
    const games = await raGames(ids, false);
    if (games[0]?.gameId === ids[0]) publishAchievements(appid, ids, games, session);
    // "force" skips only a fetch the line above has just made (game without a cache)
    const now = Date.now() / 1000;
    const ages = games.map((g) => now - g.fetchedAt);
    const fetchAgain =
      mode === "force"
        ? games.length < ids.length || ages.some((age) => age > JUST_FETCHED_SECONDS)
        : mode === "auto" && (games.length < ids.length || ages.some((age) => age > ACHIEVEMENTS_FRESH_SECONDS));
    if (fetchAgain) await refreshAchievements(appid, ids, mode);
  } catch (err) {
    const detail = `achievements ${ids.join("+")}: ${err instanceof Error ? err.message : err}`;
    if (reportedAchievementErrors.has(detail)) return;
    reportedAchievementErrors.add(detail);
    await logAdd("error", detail).catch(() => undefined);
  }
}

/** Every registered shortcut with a GameID, card in or out: the page of a removed card
 *  keeps the last state. `force` goes to the API for all of them ("Atualizar agora", login). */
export async function loadAllAchievements(force: boolean): Promise<void> {
  const registry = await loadRegistry();
  const games = new Map<number, number[]>();
  for (const record of Object.values(registry)) {
    if (record.raGameId) games.set(record.appid, raIdsOf(record.raGameId, record.raSubsetIds));
  }
  // A present card's manifest wins over the registry: it may have gained the block after
  // its last insertion. Saved, so the game-close refresh and the next startup find it too.
  for (const card of (await currentCards()) ?? []) {
    const record = card.guid ? registry[card.guid] : undefined;
    const gameId = card.game?.retroAchievements?.gameId;
    if (!card.guid || !record || !gameId) continue;
    const subsets = card.game?.retroAchievements?.subsetGameIds ?? [];
    games.set(record.appid, raIdsOf(gameId, subsets));
    if (record.raGameId !== gameId || (record.raSubsetIds ?? []).join() !== subsets.join()) {
      await registryPut(requireSteamId(), card.guid, { raGameId: gameId, raSubsetIds: subsets });
    }
  }
  for (const [appid, ids] of games) {
    if (shortcutExists(appid)) await showAchievements(appid, ids, force ? "force" : "cache");
  }
}

let refusedWarned = false;

/** Logout or login: Steam's screens go back to "no achievements" and fetches still on
 *  their way are dropped. A key refused after a new login warns again. */
export function clearAchievements(): void {
  newAchievementsSession();
  refusedWarned = false;
}

/** RA refused the saved key (issue #34): one toast per session, not one per game or per
 *  refetch of an open page. Called by the backend's `ra_refused` event and at startup (the
 *  mark survives a restart). A lack of internet never gets here. */
export async function warnIfRaRefused(): Promise<void> {
  if (refusedWarned) return;
  const session = achievementsSession();
  const status = await raStatus();
  // the startup check and the event may both be waiting here (PR #36 review), and a login
  // meanwhile ends the session the answer belongs to
  if (refusedWarned || session !== achievementsSession() || !status?.refused) return;
  refusedWarned = true;
  toaster.toast({
    title: TITLE,
    body: "RetroAchievements: a chave foi recusada. Entre de novo no painel do InsertPlay.",
    duration: 10000,
  });
}

/** Fetches again and shows it if the progress changed. Never throws. */
async function refreshAchievements(appid: number, ids: number[], why: string): Promise<void> {
  const session = achievementsSession();
  try {
    const games = await raGames(ids, true);
    // without the main game there is no base set to show the subsets under
    if (games[0]?.gameId !== ids[0]) return;
    for (const game of publishAchievements(appid, ids, games, session)) {
      await logAdd("achievements", `${game.title || game.gameId}: ${game.unlocked}/${game.total} (${why})`);
    }
  } catch (err) {
    await logAdd("error", `achievements ${ids.join("+")}: ${err instanceof Error ? err.message : err}`).catch(
      () => undefined,
    );
  }
}

/** Steam's game page or achievement list is open (card in or out, game running or not):
 *  an unlock made with the game open shows up there. Throttled in achievements.ts. */
onAchievementsViewed((appid, ids) => refreshAchievements(appid, ids, "page opened"));

/** A card game closed: fetch again to show what was unlocked in the session. */
export async function onGameClosed(appid: number): Promise<void> {
  void savesAfterGame(appid).catch((err) => logAdd("error", `saves after game: ${err}`));
  const registry = await loadRegistry();
  const record = Object.values(registry).find((r) => r.appid === appid && r.raGameId);
  if (!record?.raGameId) return;
  await new Promise((r) => setTimeout(r, AFTER_GAME_MS));
  await refreshAchievements(appid, raIdsOf(record.raGameId, record.raSubsetIds), "game closed");
}

/** Applies the "hide on removal" setting to every registered shortcut whose card is not
 *  mounted now: hides it, or shows it again if the option is off. Asks the backend
 *  instead of remembering mount→guid here: the frontend reloads without the backend
 *  knowing, and the backend has already updated the list before emitting the removal. */
async function syncAbsent(): Promise<void> {
  const present = new Set((await presentCards()).map((c) => c.guid).filter(Boolean));
  const registry = Object.entries(await loadRegistry());
  const hide = (await getSettings()).hideRemoved ?? true;
  // an appid used by a PRESENT card is never hidden, even if another (absent) guid
  // points to it in an old registry entry
  const presentAppids = new Set(registry.filter(([guid]) => present.has(guid)).map(([, r]) => r.appid));
  for (const [guid, record] of registry) {
    if (present.has(guid) || presentAppids.has(record.appid) || !shortcutExists(record.appid)) continue;
    // a remote library game has no card to wait for (#45); while the library list is
    // unknown, none of its shortcuts is hidden
    if (record.source === "library" && (libraryGames === null || libraryGames.some((g) => g.id === guid))) continue;
    if (isHidden(record.appid) !== hide) setHidden(record.appid, hide);
  }
}

/** Cards mounted now. `null` from the backend = it has not finished its first scan
 *  (or failed): carrying on with "no card" would hide the shortcut of the card in the
 *  reader, so we throw and the operation shows up as an error. */
async function presentCards(): Promise<Card[]> {
  const cards = await currentCards();
  if (!Array.isArray(cards)) throw new Error("backend has not finished scanning for cards");
  return cards;
}

/** guid → appid registry. A backend failure throws: treating it as empty would make
 *  every card look new and get a duplicate shortcut. */
function requireSteamId(): string {
  const steamid = currentSteamId();
  if (!steamid) throw new Error("could not identify the active Steam account");
  return steamid;
}

async function loadRegistry(): Promise<Record<string, RegistryRecord>> {
  const registry = await registryAll(requireSteamId());
  if (!registry || typeof registry !== "object") throw new Error("could not read the shortcut registry");
  return registry;
}

/** A write that fails silently would lose the guid → appid link and the next
 *  insertion would create another shortcut; hence it throws. */
async function saveRecord(guid: string, record: Partial<RegistryRecord>): Promise<void> {
  if (!(await registryPut(requireSteamId(), guid, record))) throw new Error(`could not save the registry entry for ${guid}`);
}

/** Removes only appids proven by the backend to be extra InsertPlay shortcuts in the active
 * account (same GUID as a canonical shortcut). Other people's shortcuts are never considered. */
async function removeDuplicateShortcuts(): Promise<void> {
  const duplicates = await registryDuplicates(requireSteamId());
  if (!duplicates.length) return;
  for (const appid of duplicates) removeShortcut(appid);
  await logAdd("duplicate", `${duplicates.length} duplicate shortcut(s) removed`);
}

/** Single-pass reconciliation: ensures every mounted card's shortcut exists and is visible,
 *  removes duplicates, and applies the "hide on removal" setting to every registered shortcut
 *  whose card is not mounted now. Asks the backend instead of remembering mount→guid here:
 *  the frontend reloads without the backend knowing, and the backend has already updated the
 *  list before emitting the removal. */
export const reconcile = () =>
  enqueue(async () => {
    await removeDuplicateShortcuts();
    const cards = await presentCards();
    for (const card of cards) await ensureCard(card, false);
    await syncAbsent();
    // without this line, "reconciled correctly" and "never ran" look the same in the log
    await logAdd("reconcile", `${cards.length} card(s): ${cards.map((c) => c.appName ?? c.label).join(", ") || "-"}`);
  })
    .catch((err) => report("Reconciliação", err))
    .finally(() => {
      void refreshBadges();
      void refreshTabs();
      // absent cards too: their shortcut pages keep the last state (cache only)
      void loadAllAchievements(false);
      void warnIfRaRefused().catch(() => undefined);
    });

/** "Hide on removal" toggled in the panel: applies right away to absent cards. */
export const applyHideRemoved = () =>
  enqueue(syncAbsent)
    .catch((err) => report("Ocultar ao remover", err))
    .finally(() => {
      void refreshBadges();
      void refreshTabs();
    });

/** "Reinstalar atalho" button: forces the artwork to be applied again. */
export const reinstall = (card: Card) =>
  enqueue(async () => {
    if (card.guid) await saveRecord(card.guid, { artworkApplied: false });
    await ensureCard(card, false);
  })
    .catch((err) => report(`Reinstalação de ${card.label}`, err))
    .finally(() => {
      void refreshBadges();
      void refreshTabs();
    });

export const launchCard = (card: Card) =>
  enqueue(async () => {
    const appid = await ensureCard(card, false);
    if (appid !== null) runGame(appid);
  }).catch((err) => report(`Início de ${card.label}`, err));

async function report(what: string, err: unknown): Promise<void> {
  const detail = err instanceof Error ? err.message : String(err);
  const stack = err instanceof Error && err.stack ? `\n${err.stack.split("\n").slice(1, 6).join("\n")}` : "";
  await logAdd("error", `${what}: ${detail}${stack}`).catch(() => undefined);
  toaster.toast({ title: TITLE, body: `${what} falhou: ${detail}`, duration: 10000 });
}

// ---- Platform badge (#108): the plugin's shortcuts by `game.platform` (registry, and the
// remote library snapshot, which is fresher than the registry), Steam's own games, and other
// shortcuts by executable (PS5 Remote Play through Asobi). Drawn on the selected cover only.
const platformLookup = createPlatformLookup({
  kind: appKind,
  exe: shortcutExe,
  changed: () => void showBadges(),
});
// order of the sources = priority: the library snapshot first, then the registry
platformLookup.setOwn("library", new Map());
platformLookup.setOwn("registry", new Map());

function refreshPlatformLibrary(): void {
  const platforms = new Map<number, string | null>();
  for (const game of libraryGames ?? []) {
    const appid = libraryApps.get(game.id);
    if (appid !== undefined) platforms.set(appid, game.shortcut.game?.platform ?? null);
  }
  platformLookup.setOwn("library", platforms);
  showBadges();
}

/** "Mostrar plataforma do jogo". Without `enabled`, reads the saved setting (plugin load). */
export async function applyPlatformBadges(enabled?: boolean): Promise<void> {
  const on = enabled ?? (await getSettings()).platformBadges ?? true;
  showPlatforms(on ? platformLookup.lookup : null);
}

let lastBadgeError = "";
export async function refreshBadges(): Promise<void> {
  try {
    const [cards, registry] = await Promise.all([presentCards(), loadRegistry()]);
    const present = new Set(cards.map((c) => c.guid).filter(Boolean));
    const steamApps = [...(steamCards?.values() ?? [])].filter((c) => c.card).flatMap((c) => c.apps);
    const shortcuts = Object.entries(registry).filter(([guid]) => present.has(guid)).map(([, record]) => record.appid);
    // every registered shortcut, card in or out: with "Ocultar ao remover" off the game stays
    platformLookup.setOwn("registry", new Map(Object.values(registry).map((r) => [r.appid, r.platform ?? null])));
    showBadges([...shortcuts, ...steamApps]);
    lastBadgeError = "";
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    if (detail === lastBadgeError) return;
    lastBadgeError = detail;
    await logAdd("error", `badges: ${detail}`).catch(() => undefined);
  }
}

let lastTabsError = "";
let tabsRead: Promise<void> | null = null;
let tabsAgain = false;
export function refreshTabs(): Promise<void> {
  if (tabsRead) {
    tabsAgain = true;
    return tabsRead;
  }
  const run = readTabs().finally(() => {
    tabsRead = null;
    if (tabsAgain) {
      tabsAgain = false;
      void refreshTabs();
    }
  });
  tabsRead = run;
  return run;
}

async function readTabs(): Promise<void> {
  try {
    await waitForLibrary();
    const platform = compatibilityPlatformValue;
    if (!platform) void detectCompatibilityPlatform().then((found) => { if (found) void refreshTabs(); });
    const [cards, registry] = await Promise.all([presentCards(), loadRegistry()]);
    const present = new Set(cards.map((c) => c.guid).filter(Boolean));
    const installedRemote = new Set((libraryGames ?? []).filter((g) => g.state === "installed").map((g) => g.id));
    const all = new Set<number>();
    const installed = new Set<number>();
    const approved = new Set<number>();
    // Remote Play signal (#103): the other device hides "Transmitir" for what is not here.
    // A library game while the library list is unknown is left out (unknown = Steam's own).
    const signal: InstalledGame[] = [];
    // Playtime shared between devices: every shortcut of the plugin, installed or not
    const playtime: { guid: string; appid: number }[] = [];
    for (const [guid, record] of Object.entries(registry)) {
      if (!record?.appid || !shortcutExists(record.appid)) continue;
      all.add(record.appid);
      playtime.push({ guid, appid: record.appid });
      const here = present.has(guid) || installedRemote.has(guid);
      if (here) installed.add(record.appid);
      if (here || record.source !== "library" || libraryGames !== null) {
        signal.push({ guid, appid: record.appid, name: record.appName ?? appName(record.appid), installed: here });
      }
    }
    publishInstalled(signal);
    setPlaytimeGames(playtime);
    for (const game of libraryGames ?? []) {
      const appid = libraryApps.get(game.id);
      const compatibility = platform === "deck"
        ? game.shortcut.game?.deckCompatibility
        : platform === "machine"
          ? game.shortcut.game?.machineCompatibility
          : undefined;
      if (appid !== undefined && compatibility === "approved") approved.add(appid);
    }
    setTabApps({
      all: [...all],
      installed: [...installed],
      approved: [...approved],
      approvedTab: platform === "deck" ? "GreatOnDeck" : platform === "machine" ? "GreatOnMachine" : null,
    });
    lastTabsError = "";
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    if (detail === lastTabsError) return;
    lastTabsError = detail;
    await logAdd("error", `library tabs: ${detail}`).catch(() => undefined);
  }
}

export const onInserted = (card: Card) =>
  enqueue(() => ensureCard(card, true))
    .catch((err) => report(`Inserção de ${card.label}`, err))
    .finally(() => {
      void refreshBadges();
      void refreshTabs();
      if (card.guid && libraryGames?.some((g) => g.id === card.guid)) void refreshLibrary(true);
    });

export const onRemoved = (card: { mount: string; label: string }) =>
  enqueue(async () => {
    await syncAbsent();
    await logAdd("hide", `${card.label} removed`);
    const appid = cardApps.get(card.mount);
    cardApps.delete(card.mount);
    toaster.toast({ title: TITLE, body: `Cartão ${card.label} removido`, logo: gameLogo(appid) });
  })
    .catch((err) => report(`Remoção de ${card.label}`, err))
    .finally(() => {
      void refreshBadges();
      void refreshTabs();
      if (libraryGames?.length) void refreshLibrary(true);
    });

interface SteamCard {
  mount: string;
  label: string;
  card: boolean;
  silent: boolean;
  onMedia: boolean;
  apps: number[];
}
let steamCards: Map<string, SteamCard> | null = null;

async function checkSteamLibraries(): Promise<void> {
  const libraries = await steamLibraries();
  const previous = steamCards;
  const next = new Map<string, SteamCard>();
  const unmountedApps = new Map(libraries.filter((l) => !l.mounted).map((l) => [l.path, l.apps]));
  if (previous) {
    for (const [path, card] of previous) {
      const apps = unmountedApps.get(path);
      if (apps) previous.set(path, { ...card, apps });
    }
  }
  for (const library of libraries.filter((l) => l.mounted)) {
    const known = previous?.get(library.path);
    if (known) {
      next.set(library.path, { ...known, apps: library.apps });
      continue;
    }
    const card = await libraryCard(library.path);
    next.set(library.path, {
      mount: card?.mount ?? library.path,
      label: card?.label ?? library.path.split("/").pop() ?? library.path,
      card: !library.fixed || Boolean(card?.removable),
      silent: !card || card.insertplay,
      onMedia: Boolean(card),
      apps: library.apps,
    });
  }
  steamCards = next;
  await syncPortable().catch((err) => report("Save portátil", err));
  if (previous === null) {
    const cards = [...next.values()]
      .filter((c) => c.card)
      .map((c) => `${c.label}${c.silent ? " (insertplay)" : ""}: ${c.apps.length}`);
    await logAdd("steam", `snapshot: ${cards.join(", ") || "-"}`);
    return;
  }
  const byMount = (cards: Map<string, SteamCard>) => {
    const out = new Map<string, SteamCard>();
    for (const card of cards.values()) {
      const seen = out.get(card.mount);
      out.set(
        card.mount,
        seen
          ? { ...seen, card: seen.card || card.card, silent: seen.silent || card.silent, apps: [...seen.apps, ...card.apps] }
          : card,
      );
    }
    return out;
  };
  const before = byMount(previous);
  const after = byMount(next);
  const gone = (from: Map<string, SteamCard>, other: Map<string, SteamCard>) =>
    [...from.values()].filter((card) => !other.has(card.mount) && card.card && !card.silent && card.apps.length > 0);
  for (const card of gone(before, after)) {
    await logAdd("steam", `${card.label} removed (${card.apps.join(", ")})`);
    const apps = [...new Set(card.apps)];
    const logo = apps.length === 1 ? gameLogo(apps[0]) : undefined;
    toaster.toast({ title: TITLE, body: `Cartão ${card.label} removido`, logo });
  }
  for (const card of gone(after, before)) await steamCardInserted(card);
}

async function steamCardInserted(card: SteamCard): Promise<void> {
  const apps = [...new Set(card.apps)];
  await logAdd("steam", `${card.label} inserted (${apps.join(", ")})`);
  if (apps.length > 1) {
    toaster.toast({ title: TITLE, body: `Cartão ${card.label}: ${apps.length} jogos disponíveis` });
    return;
  }
  const [appid] = apps;
  await onInsert(appid, appName(appid), runSteamGame);
}

export const onSteamLibrariesChanged = () =>
  enqueue(async () => {
    await checkSteamLibraries();
    await reconcileSteamSaveSync();
  }).catch((err) => report("Biblioteca Steam no cartão", err)).finally(refreshBadges);

export interface PortableCard {
  mount: string;
  label: string;
  libraries: string[];
  apps: number[];
}
export function steamCardsPresent(): PortableCard[] {
  const out = new Map<string, PortableCard>();
  for (const [path, card] of steamCards ?? []) {
    if (!card.card || !card.onMedia) continue;
    const seen = out.get(card.mount) ?? { mount: card.mount, label: card.label, libraries: [], apps: [] };
    seen.libraries.push(path);
    seen.apps = [...new Set([...seen.apps, ...card.apps])];
    out.set(card.mount, seen);
  }
  return [...out.values()];
}

const RESULT_TEXT: Record<string, string> = {
  migrated: "save levado para o cartão",
  conflict: "havia outro save; o mais antigo foi guardado como backup",
  restored: "save copiado de volta para o aparelho",
};
const reportedPortableErrors = new Set<string>();
const warnedCompatPath = new Set<number>();

async function warnPrefixOverride(card: PortableCard, results: PortableResults): Promise<void> {
  for (const id of Object.keys(results)) {
    const appid = Number(id);
    if (warnedCompatPath.has(appid)) continue;
    if (!/STEAM_COMPAT_DATA_PATH|WINEPREFIX/.test((await launchOptions(appid)) ?? "")) continue;
    warnedCompatPath.add(appid);
    await logAdd("portable", `${card.label} ${appid}: launch options override the prefix`);
    toaster.toast({
      title: TITLE,
      body: `${appName(appid)}: as opções de inicialização mudam o prefixo do Proton. O save portátil não vale para este jogo enquanto elas existirem.`,
      duration: 10000,
    });
  }
}

async function announcePortable(card: PortableCard, results: PortableResults): Promise<void> {
  await warnPrefixOverride(card, results);
  for (const [id, result] of Object.entries(results)) {
    const name = appName(Number(id));
    if (result.startsWith("error")) {
      const key = `${card.mount}|${id}|${result}`;
      if (reportedPortableErrors.has(key)) continue;
      reportedPortableErrors.add(key);
      await logAdd("error", `portable ${card.label} ${id}: ${result}`);
      toaster.toast({ title: TITLE, body: `Save portátil de ${name} falhou: ${result.slice(7)}`, duration: 10000 });
    } else if (RESULT_TEXT[result]) {
      toaster.toast({ title: TITLE, body: `${name}: ${RESULT_TEXT[result]}` });
    }
  }
}

async function elsewhereOf(card: PortableCard): Promise<number[]> {
  return (await mountedLibraries()).filter((l) => !card.libraries.includes(l.path)).flatMap((l) => l.apps);
}
async function syncPortable(): Promise<void> {
  const running = runningAppids();
  if (!running) return;
  await portableUnlinkDangling(running);
  for (const card of steamCardsPresent()) {
    const results = await portableSync(card.mount, card.libraries, card.apps, running, await elsewhereOf(card));
    if (results) await announcePortable(card, results);
  }
}

let portableTicking = false;
export const portableTick = () => {
  if (portableTicking) return Promise.resolve();
  portableTicking = true;
  return enqueue(syncPortable).catch((err) => report("Save portátil", err)).finally(() => { portableTicking = false; });
};

export interface PortableChange { mode: PortableMode; done: boolean }
const portableChanges = new Map<string, PortableChange>();
const portableListeners = new Set<() => void>();
export const portableChange = (mount: string): PortableChange | null => portableChanges.get(mount) ?? null;
export function settlePortableChange(mount: string): void {
  if (portableChanges.get(mount)?.done) portableChanges.delete(mount);
}
export function onPortableChange(callback: () => void): () => void {
  portableListeners.add(callback);
  return () => void portableListeners.delete(callback);
}
function trackPortable(mount: string, change: PortableChange | null): void {
  if (change) portableChanges.set(mount, change);
  else portableChanges.delete(mount);
  portableListeners.forEach((callback) => callback());
}
export const setPortable = (card: PortableCard, mode: PortableMode) => {
  trackPortable(card.mount, { mode, done: false });
  return runSetPortable(card, mode).then((status) => {
    trackPortable(card.mount, status?.mode === mode ? { mode, done: true } : null);
    return status;
  });
};
const runSetPortable = (card: PortableCard, mode: PortableMode) =>
  enqueue(async (): Promise<PortableStatus> => {
    const running = runningAppids();
    if (!running) throw new Error("não deu para saber quais jogos estão abertos");
    const result = await portableSet(card.mount, mode, card.libraries, card.apps, running, await elsewhereOf(card));
    if (!result) throw new Error("veja o log de eventos");
    if (result.status.mode !== mode && Object.values(result.results).includes("running")) {
      toaster.toast({ title: TITLE, body: `Feche o jogo do cartão ${card.label} antes de mudar o save portátil` });
    }
    await announcePortable(card, result.results);
    return result.status;
  }).catch(async (err) => {
    await report(`Save portátil de ${card.label}`, err);
    return null;
  });

// ---- Remote library ("Biblioteca Remota", #45). The engine is the backend (#47); this part
// keeps one shortcut per library game and tells remote-steam.ts what the game page shows.

let libraryGames: RemoteGame[] | null = null;
const libraryApps = new Map<string, number>();
const libraryApplied = new Map<string, string>();
let libraryCardGuids = new Set<string>();
let compatibilityPlatformValue: CompatibilityPlatform | null = null;
let compatibilityPlatformError = "";
let compatibilityPlatformDetection: Promise<CompatibilityPlatform | null> | null = null;
const lastStates = new Map<string, RemoteGame["state"]>();
const libraryListeners = new Set<() => void>();
let lastCompatibilityBadgeKey = "";
export const remoteLibraryGames = (): RemoteGame[] | null => libraryGames;

/** Art of a Remote Library game, for the other device's tile of the same guid (#87). */
export function libraryArtwork(guid: string): { artwork: Record<string, string>; toBase64: (path: string) => Promise<string> } | null {
  const game = libraryGames?.find((g) => g.id === guid);
  if (!game?.shortcut?.artwork) return null;
  return {
    artwork: game.shortcut.artwork,
    toBase64: (path) => remoteArtworkBase64(guid, (path.split("/").pop() ?? "").split(".")[0]),
  };
}
export function onRemoteLibraryChange(callback: () => void): () => void {
  libraryListeners.add(callback);
  return () => void libraryListeners.delete(callback);
}

async function detectCompatibilityPlatform(): Promise<CompatibilityPlatform | null> {
  if (compatibilityPlatformValue) return compatibilityPlatformValue;
  if (!compatibilityPlatformDetection) {
    compatibilityPlatformDetection = (async () => {
      try {
        compatibilityPlatformValue = await currentCompatibilityPlatform();
        compatibilityPlatformError = "";
        return compatibilityPlatformValue;
      } catch (err) {
        const detail = err instanceof Error ? err.message : String(err);
        if (detail !== compatibilityPlatformError) {
          compatibilityPlatformError = detail;
          await logAdd("error", `compatibility platform: ${detail}`).catch(() => undefined);
        }
        return null;
      }
    })();
  }
  return compatibilityPlatformDetection;
}

function displayOf(game: RemoteGame): RemoteDisplay {
  switch (game.state) {
    case "downloading": return { status: 7, percent: game.percent, speed: game.speed };
    case "queued": return { status: 23, percent: game.percent, speed: 0 };
    case "paused": return { status: 22, percent: game.percent, speed: 0 };
    case "installed": return { status: null, percent: 100, speed: 0 };
    default: return { status: 9, percent: 0, speed: 0 };
  }
}
function publishLibrary(): void {
  const display = new Map<number, RemoteDisplay>();
  for (const game of libraryGames ?? []) {
    const appid = libraryApps.get(game.id);
    if (appid === undefined || libraryCardGuids.has(game.id)) continue;
    display.set(appid, displayOf(game));
  }
  setRemoteDisplay(libraryApps.values(), display, remoteUninstallableAppids(libraryGames ?? [], libraryApps, libraryCardGuids));
  setStorageLibrary(libraryGames ?? [], libraryApps, libraryCardGuids);
  refreshPlatformLibrary();
  refreshCompatibilityBadges();
  libraryListeners.forEach((callback) => callback());
}

/** Replays compatibility after a Steam library route remount. The source of truth is the
 * current remote snapshot, so a route does not depend on the timing of the backend refresh. */
export function refreshCompatibilityBadges(): void {
  if (!compatibilityPlatformValue) {
    void detectCompatibilityPlatform().then((platform) => {
      if (platform) {
        refreshCompatibilityBadges();
        void refreshTabs();
      }
    });
    return;
  }
  const badges = (libraryGames ?? []).flatMap((game) => {
    const appid = libraryApps.get(game.id);
    const state = compatibilityPlatformValue === "deck"
      ? game.shortcut.game?.deckCompatibility
      : game.shortcut.game?.machineCompatibility;
    return appid !== undefined && state ? [[appid, state] as const] : [];
  });
  const key = `${compatibilityPlatformValue}:${badges.length}`;
  if (badges.length > 0 && key !== lastCompatibilityBadgeKey) {
    lastCompatibilityBadgeKey = key;
    void logAdd("compatibility", `${compatibilityPlatformValue}: ${badges.length} remote badge(s)`).catch(() => undefined);
  }
  showCompatibility(badges, compatibilityPlatformValue);
}

function announceLibrary(games: RemoteGame[], first: boolean): void {
  for (const game of games) {
    const before = lastStates.get(game.id);
    lastStates.set(game.id, game.state);
    if (first || before === undefined || before === game.state) continue;
    const logo = gameLogo(libraryApps.get(game.id));
    if (game.state === "installed") toaster.toast({ title: TITLE, body: `${game.name} instalado`, logo });
    else if (game.state === "error" && game.error) {
      toaster.toast({ title: TITLE, body: `${game.name}: ${game.error.message}`, logo, duration: 10000 });
    }
  }
}

async function syncLibraryShortcuts(games: RemoteGame[]): Promise<void> {
  const cards = await presentCards();
  libraryCardGuids = new Set(cards.map((c) => c.guid).filter((g): g is string => Boolean(g)));
  for (const game of games) {
    const sc = game.shortcut;
    if (!sc?.appName || !sc.exe) {
      await logAdd("error", `remote ${game.id}: incomplete manifest`);
      continue;
    }
    const record = (await loadRegistry())[game.id];
    if (libraryCardGuids.has(game.id) && record && shortcutExists(record.appid)) {
      libraryApps.set(game.id, record.appid);
      if (record.source !== "library") await saveRecord(game.id, { source: "library" });
      continue;
    }
    const spec = { appName: sc.appName, exe: sc.exe, startDir: sc.startDir, launchOptions: sc.launchOptions };
    const key = JSON.stringify(spec);
    const fresh = record?.source !== "library";
    const raGameId = sc.game?.retroAchievements?.gameId ?? null;
    const raSubsetIds = sc.game?.retroAchievements?.subsetGameIds ?? [];
    const { appid, created } = await ensureShortcut({
      guid: game.id,
      spec,
      artwork: sc.artwork,
      toBase64: (path) => remoteArtworkBase64(game.id, (path.split("/").pop() ?? "").split(".")[0]),
      icon: sc.icon,
      raGameId,
      raSubsetIds,
      platform: sc.game?.platform ?? null,
      record: { source: "library" },
    }, libraryApplied.get(game.id) !== key);
    libraryApplied.set(game.id, key);
    if (created || fresh) setHidden(appid, false);
    if (created) await logAdd("remote", `${sc.appName}: library shortcut ${appid}`);
    libraryApps.set(game.id, appid);
    const raIds = raIdsOf(raGameId, raSubsetIds);
    if (raIds.length && trackedAchievements(appid) !== raIds.join()) void showAchievements(appid, raIds, "cache");
  }
}

const MISSING_RETRY_MS = 30_000;
let lastMissingSync = 0;
async function readLibrary(shortcuts: boolean): Promise<void> {
  const result = await remoteGames();
  if (!result || !result.ok) return;
  // Hardware detection may be slow while Steam starts. Do not hold the remote game list or
  // its shortcuts behind it; a successful later probe republishes badges and approved tabs.
  void detectCompatibilityPlatform().then((platform) => {
    if (platform) {
      refreshCompatibilityBadges();
      void refreshTabs();
    }
  });
  const first = libraryGames === null;
  libraryGames = result.games;
  const missing = result.games.some((g) => !libraryApps.has(g.id)) && Date.now() - lastMissingSync > MISSING_RETRY_MS;
  if (shortcuts || missing) {
    lastMissingSync = Date.now();
    await enqueue(() => syncLibraryShortcuts(result.games));
  }
  // A backend refresh is the source of truth even when it did not create shortcuts. Without
  // this publish, startup left Steam's shortcut defaults intact (`installed=true`, "Jogar")
  // and the panel's subscribers kept their previous snapshot.
  publishLibrary();
  announceLibrary(result.games, first);
  const compatibilityKey = compatibilityPlatformValue === "deck"
    ? result.games.map((g) => `${g.id}:${g.shortcut.game?.deckCompatibility ?? "unknown"}`).join(",")
    : compatibilityPlatformValue === "machine"
      ? result.games.map((g) => `${g.id}:${g.shortcut.game?.machineCompatibility ?? "unknown"}`).join(",")
      : "unknown-platform";
  const tabsKey = `${[...libraryApps.values()].join(",")}|${result.games.filter((g) => g.state === "installed").map((g) => g.id).join(",")}|${compatibilityKey}`;
  if (shortcuts || tabsKey !== lastTabsKey) {
    lastTabsKey = tabsKey;
    void refreshTabs();
  }
}
let lastTabsKey = "";
let libraryRead: Promise<void> | null = null;
let libraryAgain = false;
let libraryShortcutsAgain = false;
export function refreshLibrary(shortcuts = false): Promise<void> {
  if (libraryRead) {
    libraryAgain = true;
    if (shortcuts) libraryShortcutsAgain = true;
    return libraryRead;
  }
  const run = readLibrary(shortcuts).catch((err) => report("Biblioteca Remota", err)).finally(() => {
    libraryRead = null;
    if (libraryAgain) {
      const again = libraryShortcutsAgain;
      libraryAgain = libraryShortcutsAgain = false;
      void refreshLibrary(again);
    }
  });
  libraryRead = run;
  return run;
}

const SAVES_START_WAIT_MS = 45_000;
const SAVES_AFTER_GAME_MS = 4_000;
const SAVES_BUSY_WAIT_MS = 180_000;
const savesToasted = new Map<string, number>();
function saveToastText(name: string, r: SaveRecord): { body: string; long?: boolean } | null {
  switch (r.result) {
    case "downloaded": return { body: `${name}: save baixado do servidor${r.fromDevice ? ` (feito em ${r.fromDevice})` : ""}` };
    case "conflict_downloaded": return { body: `${name}: o save do servidor era mais recente e foi baixado. O deste aparelho ficou no backup.`, long: true };
    case "conflict_uploaded": return { body: `${name}: o save deste aparelho era mais recente e foi enviado. O do servidor ficou no backup.`, long: true };
    case "uploaded": return { body: `${name}: save enviado ao servidor` };
    case "offline": return r.op === "pull"
      ? { body: `${name}: servidor de saves fora do ar. Jogando com o save deste aparelho.`, long: true }
      : { body: `${name}: servidor de saves fora do ar. O save será enviado depois.`, long: true };
    case "no_strategy": return { body: `Não foi possível identificar os saves de ${name}: jogo sem sincronização.`, long: true };
    case "error": return { body: `${name}: erro ao sincronizar o save (${r.message})`, long: true };
    default: return null;
  }
}
function toastSave(appid: number, guid: string, record: SaveRecord): void {
  if ((savesToasted.get(guid) ?? 0) >= record.at) return;
  const text = saveToastText(appName(appid), record);
  if (!text) return;
  savesToasted.set(guid, record.at);
  toaster.toast({ title: TITLE, body: text.body, logo: gameLogo(appid), duration: text.long ? 10000 : undefined });
}

async function lifecycleSaveKey(appid: number): Promise<string | null> {
  const guid = guidOf(appid);
  if (guid) return (await getSettings()).savesSync ? guid : null;
  const steamid = currentSteamId();
  if (!steamid) return null;
  const selection = await steamSavesList(steamid);
  return selection?.selected.includes(appid) ? `steam-${appid}` : null;
}

export async function onGameStarted(appid: number): Promise<void> {
  const key = await lifecycleSaveKey(appid);
  if (!key || !(await launchOptions(appid))?.includes("insertplay-run")) return;
  const started = Date.now() / 1000 - 5;
  const deadline = Date.now() + SAVES_START_WAIT_MS;
  while (Date.now() < deadline) {
    const last = (await savesStatus(key))?.last;
    if (last && last.op === "pull" && last.at >= started) {
      toastSave(appid, key, last);
      return;
    }
    await new Promise((r) => setTimeout(r, 1000));
  }
}
async function savesAfterGame(appid: number): Promise<void> {
  const key = await lifecycleSaveKey(appid);
  if (!key) return;
  const closed = Date.now() / 1000 - 5;
  await new Promise((r) => setTimeout(r, SAVES_AFTER_GAME_MS));
  let pushed = await savesPush(key);
  if (pushed && pushed.result !== "unchanged" && pushed.result !== "busy") {
    toastSave(appid, key, pushed);
    return;
  }
  const deadline = Date.now() + SAVES_BUSY_WAIT_MS;
  for (let i = 1; ; i++) {
    const last = (await savesStatus(key))?.last;
    if (last && last.op === "push" && last.at >= closed) {
      toastSave(appid, key, last);
      return;
    }
    if (pushed?.result !== "busy" || Date.now() > deadline) return;
    await new Promise((r) => setTimeout(r, 2000));
    if (i % 8 === 0) {
      pushed = await savesPush(key);
      if (pushed && pushed.result !== "unchanged" && pushed.result !== "busy") {
        toastSave(appid, key, pushed);
        return;
      }
    }
  }
}
export async function startLibrary(): Promise<void> {
  await refreshLibrary(true);
  const config = await remoteGetConfig();
  if (!config?.url || !config.tokenSet) return;
  const fetched = await remoteRefresh();
  if (fetched && !fetched.ok) await logAdd("remote", `refresh at load: ${fetched.code}`);
  await refreshLibrary(true);
}
export async function refreshRemoteIndex(): Promise<string | null> {
  const fetched = await remoteRefresh();
  await refreshLibrary(true);
  if (!fetched) return "veja o log de eventos";
  return fetched.ok ? null : fetched.message;
}

const guidOf = (appid: number): string | undefined =>
  [...libraryApps.entries()].find(([, a]) => a === appid)?.[0];
const nameOf = (guid: string) => libraryGames?.find((g) => g.id === guid)?.name ?? guid;
export type RemoteAction = "install" | "pause" | "resume" | "cancel" | "uninstall";
function uninstallBlocked(game: RemoteGame, appid: number): string | null {
  if (game.state !== "installed" || libraryCardGuids.has(game.id) || libraryApps.get(game.id) !== appid) {
    return "este jogo não está instalado pela Biblioteca Remota";
  }
  const running = runningAppids();
  if (!running) return "não deu para saber quais jogos estão abertos";
  if (running.length) return "feche o jogo em execução antes de desinstalar";
  return null;
}
function confirmRemoteUninstall(appid: number): void {
  const guid = guidOf(appid);
  const game = libraryGames?.find((item) => item.id === guid);
  if (!guid || !game) return;
  const blocked = uninstallBlocked(game, appid);
  if (blocked) {
    toaster.toast({ title: TITLE, body: `${game.name}: ${blocked}`, duration: 10000 });
    return;
  }
  showModal(createElement(ConfirmModal, {
    strTitle: `Desinstalar ${game.name}`,
    strDescription: `Apaga ${game.name} deste aparelho, inclusive saves locais gravados dentro da pasta do jogo (memory cards e saves do Wine). O atalho continuará na biblioteca para uma futura instalação.`,
    strOKButtonText: "Desinstalar",
    strCancelButtonText: "Cancelar",
    onOK: () => void remoteAction(game.id, "uninstall"),
  }));
}
export async function remoteAction(guid: string, action: RemoteAction): Promise<void> {
  const name = nameOf(guid);
  try {
    let result: { ok: boolean; message?: string; game?: RemoteGame } | null;
    if (action === "install") {
      result = await remoteInstall(guid);
      if (result?.ok) toaster.toast({ title: TITLE, body: `Baixando ${name}…`, logo: gameLogo(libraryApps.get(guid)) });
    } else if (action === "pause") result = await remotePause(guid);
    else if (action === "resume") result = await remoteResume(guid);
    else if (action === "cancel") result = await remoteCancel(guid);
    else {
      const appid = libraryApps.get(guid);
      const game = libraryGames?.find((item) => item.id === guid);
      if (appid === undefined || !game) return;
      const blocked = uninstallBlocked(game, appid);
      if (blocked) {
        toaster.toast({ title: TITLE, body: `${game.name}: ${blocked}`, duration: 10000 });
        return;
      }
      result = await remoteUninstall(guid);
      if (result?.ok) toaster.toast({ title: TITLE, body: `${name} desinstalado` });
    }
    if (result?.ok && result.game && libraryGames) {
      libraryGames = applyRemoteGameResult(libraryGames, { ok: true, game: result.game });
      announceLibrary(libraryGames, false);
      publishLibrary();
      void refreshTabs();
    }
    if (!result?.ok) {
      const message = result?.message ?? "veja o log de eventos";
      toaster.toast({ title: TITLE, body: `${name}: ${message}`, duration: 10000 });
      await logAdd("remote", `${action} ${guid}: ${message}`);
    }
  } catch (err) {
    await report(`Biblioteca Remota (${name})`, err);
  } finally {
    await refreshLibrary();
  }
}
export const remoteSteamHandlers = {
  install(appid: number) {
    const guid = guidOf(appid);
    if (guid) void remoteAction(guid, "install");
  },
  resume(appid: number) {
    const guid = guidOf(appid);
    const state = libraryGames?.find((g) => g.id === guid)?.state;
    if (guid && (state === "paused" || state === "error")) void remoteAction(guid, "resume");
  },
  pause(appid: number) {
    const guid = guidOf(appid);
    if (guid) void remoteAction(guid, "pause");
  },
  uninstall(appid: number) { confirmRemoteUninstall(appid); },
};
export async function setSteamSaveSync(appid: number, enabled: boolean): Promise<SaveRecord | null> {
  const steamid = currentSteamId();
  if (!steamid) throw new Error("não foi possível identificar a conta Steam");
  if (runningAppids()?.includes(appid)) throw new Error("feche o jogo antes de mudar a sincronização");
  const original = await launchOptions(appid);
  if (typeof original !== "string") throw new Error("não foi possível ler as opções de abertura do jogo");
  const changed = await steamSaveLaunchOptions(appid, enabled, original);
  if (changed === null || changed === undefined) throw new Error("o wrapper de saves não está disponível");
  setSteamLaunchOptions(appid, changed);
  try {
    const result = await steamSaveSet(steamid, appid, enabled);
    if (!result) throw new Error("não foi possível salvar a configuração de saves");
    return result.migration;
  } catch (err) {
    const current = await launchOptions(appid);
    if (current === changed) setSteamLaunchOptions(appid, original);
    throw err;
  }
}

/** Reconcile globally enabled/disabled Steam save selections into this device's launch options automatically at startup and library changes. */
export async function reconcileSteamSaveSync(): Promise<void> {
  const steamid = currentSteamId();
  const running = runningAppids();
  if (!steamid || running === null) return;
  const libraries = await mountedLibraries();
  const appids = [...new Set(libraries.flatMap((library) => library.apps))].filter(isSteamGame);
  const selection = await steamSavesList(steamid, appids);
  if (!selection) return;
  const selected = new Set(selection.selected);
  for (const appid of appids) {
    if (running.includes(appid)) continue;
    const options = await launchOptions(appid);
    if (typeof options !== "string") continue;
    const enabled = options.includes("insertplay-run") && options.includes(`steam-${appid}`);
    const desired = selected.has(appid);
    if (enabled === desired) continue;
    await setSteamSaveSync(appid, desired);
  }
}
