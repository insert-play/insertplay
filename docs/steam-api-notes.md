# Steam API: notes measured on the Deck

The plugin uses internal Steam functions (`SteamClient.Apps.*`, `appStore`, `collectionStore`) that have no documentation. All the code that depends on them lives in [src/steam.ts](../src/steam.ts). This file records what was **measured** on the device.

## How to measure

```powershell
node scripts/spike.mjs
```
The script connects to the Deck's Steam on port 8081 (Chrome DevTools Protocol) and:
- creates an "IP Teste" shortcut and measures each call;
- takes screenshots of the game page and the home screen (`out/screens/spike-*.png`);
- starts the game and waits for Steam to report that it opened and closed;
- deletes the shortcut at the end, even if something fails.

It asks no questions and needs nobody watching. The result goes to `out/spike-result.json`.

Run it again **after every Steam/SteamOS update**.

## Revalidation: 2026-10-24, SteamOS 3.9.5 + Decky v3.3.0

`spike.mjs`: 15/15 OK, same behavior as the table below, with artwork confirmed by screenshot. Nothing changed in the calls the plugin uses.

## Result: 2026-10-24, Steam Deck (Jupiter), SteamOS 3.8.28, Steam Deck Stable

| Call | Result |
|---|---|
| `await SteamClient.Apps.AddShortcut(nome, exe, startDir, opts)` | Returns the appid (number). **Ignores the name**: the tile is born as `bash` (executable name). |
| `SteamClient.Apps.SetShortcutName(appid, nome)` | Works, immediate effect in `appStore`. |
| `SteamClient.Apps.SetShortcutLaunchOptions(appid, opts)` | Works: with `-c 'sleep 15'` the game stayed running for 17 s. There is no reliable read of the string (`GetLaunchOptionsForApp` returns `[]` for shortcuts). |
| `await SteamClient.Apps.SetCustomArtworkForApp(appid, base64, "png", tipo)` | Works. Confirmed by screenshot: **0 = vertical cover**, **1 = hero**, **2 = logo**. Type 3 (horizontal) accepts the call; visual confirmation is still pending. |
| `collectionStore.SetAppsAsHidden([appid], bool)` + `BIsHidden(appid)` | Works both ways. |
| `appStore.GetAppOverviewByAppID(appid).m_gameid` | Equal to `(appid << 32) \| 0x02000000`. |
| `SteamClient.Apps.RunGame(gameid, "", -1, 100)` | Starts the shortcut. `GameSessions.RegisterForAppLifetimeNotifications` reports the start and the exit. |
| `SteamClient.Apps.SetShortcutExe(appid, '"/bin/bash"')` | Does not throw. The stored form (quotes) was not checked visually. |
| `SteamClient.Apps.RemoveShortcut(appid)` | Removes; `appStore` stops having the appid within ~1 s. |
| `SteamClient.System.SuspendPC()` | Dev tools only (`deck.mjs suspend`). Suspends the device like the menu: logind logs `suspend requested from client … ('dbus-send')`. Measured on the Deck (S3) and the Machine (s2idle), 2026-11-06. Call it delayed (`setTimeout`), or the CEF answer doesn't come back before the sleep. |
| `SteamUIStore.Navigate(path)` | Navigates (`/library/app/<appid>`, `/library/home`). Used by "Abrir página do jogo"; see [Opening the game page](#opening-the-game-page-measured-2026-11-01). |

## Steam startup (measured 2026-10-24)

Measured with `SteamClient.User.StartRestart(false)` and the card inserted. Times count from the restart request:

| ms | Event |
|---|---|
| ~7 000 | new SharedJSContext |
| ~7 900 | `appStore` defined, but still empty |
| ~11 900 | **Decky loads the plugin**, which already runs the initial check |
| ~12 450 | `appStore.m_bIsInitialized = true`; shortcuts appear in `allApps` and `GetAppOverviewByAppID` at the same instant |
| later | collections: `collectionStore.SetAppsAsHidden` → `GetCollection` throws "reading 'get'" until they load |

Consequences in the code:
- `waitForLibrary()` in `src/steam.ts` waits for `m_bIsInitialized` **and** `GetCollection("hidden")` without error before any decision.
- Before that, the plugin thought the shortcut did not exist and **created a duplicate** (real bug, reproduced and fixed).

Non-Steam shortcuts have `app_type === 1073741824` and `BIsShortcut() === true`, and appear in `appStore.allApps`.

**Exist and not used yet:**
- `GetShortcutDataForPath`;
- `LaunchNonSteamApp`;
- `SetShortcutSortAs`.

## Shortcut icon (issue #17, measured 2026-10-27, SteamOS 3.9.5)

Used by `ensureIcon` (`src/flow.ts`) and by the `shortcut_icon` RPC (`main.py`, logic in `py_modules/insertplay_decky/icons.py`). Test shortcuts `IP Teste…` and the NFS Underground card.

| Call / situation | Result |
|---|---|
| `SteamClient.Apps.SetShortcutIcon(appid, caminho)` | Steam stores **only the path** (`icon` field of `shortcuts.vdf`) and reads the file on demand. The overview gets `icon_data` (base64 PNG), `icon_data_format` and `icon_hash` in under 2.5 s, without a restart. Path `""` clears the field in `shortcuts.vdf`, but the old `icon_data` stays in the overview until the restart. |
| Write to `shortcuts.vdf` | ~0.16 s after the call (file mtime). That is why the backend reads the file to know the current icon. |
| Icon path in the frontend | Does not exist: neither the overview nor `appDetailsStore.GetAppDetails` carry the path. Only `shortcuts.vdf` (`userdata/<account>/config/`). The account comes from `App.m_CurrentUser.strSteamID` (steamid64 − 76561197960265728). |
| Icon on a card path, Steam restarted with the card out | Shortcut without icon. With the card back, neither `RequestIconDataForApp` nor a new `SetShortcutIcon` **with the same path** reload until a restart. That is why the icon is copied to `~/homebrew/data/InsertPlay/icons/<guid>-<short sha256>-<generation>.<ext>`. |
| Icon on the SSD, Steam restarted with the card out | The icon stays (`RequestIconDataForApp` → `icon_data`). |
| Path already loaded in the session | Going back to a path Steam already read in this session does not change `icon_data`. That is why all new content gets a never-used path (hash + generation), even when going back to an icon already used (A → B → A); the same content keeps its path. |
| Insertion with the card's icon changed | New path applied and `icon_data` changed within seconds, without a restart. The old copy is only removed on a following call, when no `shortcuts.vdf` (of any account) uses it anymore. |
| Icon outside the plugin folder on the shortcut (like SteamGridDB's) | The plugin does not apply its own. SteamGridDB does not use `SetShortcutIcon`: it edits `shortcuts.vdf` directly and stores the icon in `userdata/<account>/config/grid/<appid>_icon.<ext>`. |
| Reconciliation at Steam startup, card in, shortcut without icon | Applies and loads. |

**When the icon only shows up after the next restart** (the path is already correct in `shortcuts.vdf`, and the following restart loads it from the SSD):
- In the session opened by a `deploy` (the webhelper is relaunched), no `icon_data` reached the frontend for shortcuts that already existed, not even with `RequestIconDataForApp`. A shortcut created in that session did get it.
- NFS shortcut **without icon** and with the **card out** when Steam started: in that session it refused any path, even a never-used one and even after the card came back. The cause was not identified. Tested and ruled out: hidden shortcut, `RunGame` right after, the `updateShortcut` calls right before, and a nonexistent start folder (a test shortcut without icon and with a nonexistent start folder accepted it). Only one of the two factors is not enough: with an icon at startup and the card out, or without an icon and the card in, it applied. Affects shortcuts created before the icon existed; after the first icon, the case does not recur.

## Game icon in the toast (measured 2026-10-31, SteamOS 3.9.5, Decky `@decky/api` 1.1.3)

Used by `appIcon` (`src/steam.ts`) and `gameLogo` (`src/flow.ts`) for the insertion and removal toasts.

| Call / situation | Result |
|---|---|
| `appStore.GetIconURLForApp(overview)`, InsertPlay shortcut | `data:image/png;base64,…`, the icon applied by `SetShortcutIcon` (NFS Underground, 2483608115). Works offline. Right after a new `SetShortcutIcon` the old (or no) icon may still come back: `icon_data` takes up to 2.5 s (see above). |
| `appStore.GetIconURLForApp(overview)`, Steam game | CDN URL `https://shared.steamstatic.com/community_assets/images/apps/<appid>/<icon_hash>.jpg` (AoE DE, 1017900). Offline it depends on the CEF cache; `gameLogo` hides the image if it fails to load. |
| `toaster.toast({ …, logo: <img/> })` | Steam draws `logo` as the square left of the title, the image filling it with `width/height: 100%`. Toasts are drawn in their own CEF window, `notificationtoasts_uid2`: capture it with `deck.mjs toasts`, the plain `screenshot` misses it. Toasts fired together queue up and show one at a time. |

## Achievement Sets page (issue #30, measured 2026-11-14, SteamOS 3.9.5, Steam client of 2026-11-13)

The Steam client of 2026-11-13 (`sSteamBuildDate: Nov 13 2026`, same build on the Deck and the Steam Machine; SteamOS is still 3.9.5) shipped the redesigned achievements page with **Achievement Sets**. Since then no card shows achievements: the list page says "0 conquistas / Este jogo não está na sua biblioteca" and the "Conquistas" section is gone from the game page. The plugin itself did not fail: no `achievements patch:` in the event log, the three parts of [Achievements on a shortcut](#achievements-on-a-shortcut-issue-24-measured-2026-11-01-steamos-395) were found and installed, the RA fetch worked (`God of War: 2/43`) and the old store still held the plugin's data. The screens simply stopped reading it.

**Where the screens read from now.** The list page `/library/app/<appid>/achievements/my/individual` and the game page section ("Suas coisas") read three TanStack Query queries on Steam's global `QueryClient` (a webpack export object with `getQueryCache` and `setQueryData`; the only one):

| Query key | Fetcher (service `Player.*` on a webpack export object with `GetGameAchievements`) | `staleTime` | Data |
|---|---|---|---|
| `["achievements", appid, "schema"]` | `GetGameAchievements({appid, language})` | 24 h | `{appid, language, schema_hash, schema_version, groups: [Group]}` |
| `["achievements", appid, "globalpercentages"]` | `GetGlobalAchievementPercentages({appid})` | 24 h | `{percentages: {[internal_key]: pct}}` |
| `["achievements", appid, "user_achievements", steamid64]` | `GetUserAchievements({appid, steamid})` | 10 min | `{appid, steamid, schema_hash, achievements: {[internal_key]: {internal_key, unlocked, unlock_time, progress}}, groups: {[groupid]: {groupid, is_achievable, completed_achievements, is_completed, time_completed}}}` |

- `Group` = `{id, name, archived, ispublic, developeronly, dlcappid, order, achievements: [{internal_key, api_name, name, description, hidden, archived, icon_achieved, icon_unachieved, groupid, min_progress, max_progress}]}`. Group `0` is the base game (Steam names it "Jogo base" in the query's `select`). The fetcher builds the icon URLs as `<CDN>/community_assets/images/apps/<appid>/<icon>`, so a fake service answer cannot carry RA's badge URLs; data put straight into the query can (an absolute `icon_achieved` was drawn).
- For a shortcut the service answers empty: `groups: []`, `percentages: {}`, `achievements: {}`, all with status `success`.
- Derived queries (`summary`, `by_status`) are keyed by the `dataUpdatedAt` of the three above, so they recompute when any of them changes.
- A set counts as "achievable" only if the user's `groups[id].is_achievable` is `true` (a DLC the user owns, or a set with `dlcappid: 0`). Rare = global % < 10.
- `QueryClient.defaultQueryOptions(options)` (public TanStack method) is called for every query's options, including during render; its result carries the `queryFn` that `Query.fetch` runs.
- Measured on Steam games with sets (pages opened with the user's go-ahead, games not started): Euro Truck Simulator 2 (227300, 16 sets, two with `dlcappid: 0`: "Conjuntos: 0/3", "10/42 … em 3 conjuntos") and Age of Empires II: DE (813780, 12 DLC sets: "Conjuntos: 0/5", "69/241"). The user query only lists unlocked achievements, achievements with progress, and the sets the user can achieve.
- The cache is **not** persisted: right after a Steam restart there was no `achievements` query at all, neither the cards' nor ETS2's (measured 2026-11-14). So the plugin's data never outlives the plugin.

**Proof in memory (Deck, eval only, undone afterwards).** `setQueryData` on the three keys of the God of War shortcut (3041130592), built from the plugin's data, made the list page show "2/43 conquistas alcançadas (5%)" with RA badges and unlock dates, and the "Conquistas 2/43 (5%)" section in "Suas coisas" (the `GetSections` patch still adds it; without the queries the section component renders nothing). With two groups on the New Super Mario Bros. Wii shortcut (base 95 as group 0, RA subset 38093 as group 1 "Multiplayer", both `dlcappid: 0`) the page showed "Conjuntos: 0/2", "168 conquistas (2 raras) … em 2 conjuntos", "Todos os conjuntos (2)".

**What else changed in the old objects.**
- `appDetailsStore.GetAchievements` is still read by the in-game overlay ("Suas conquistas", module with `AppOverlay_GameOverview_YourAchievements`): the `details` patch stays.
- The store with `m_mapMyAchievements` gained `m_mapAchievementsByID` / `GetMyAchievementsByID` (timeline markers), but `GetMyAchievements` has **no reader** outside the store itself: the `list` patch no longer shows anything.

**RetroAchievements subsets.** A subset is its own RA game whose `ParentGameID` points to the main game: `New Super Mario Bros. Wii [Subset - Multiplayer]` is **38093** (`ParentGameID: 95`, 82 achievements); `God of War II [Subset - Bonus]` is 28250 (`ParentGameID: 2783`). `API_GetGameInfoAndUserProgress` and `API_GetGameExtended` of the main game list no subsets, and there is no public endpoint from parent to children, so a card has to name its subsets. (38083, the number first given for the NSMB Wii subset, is an unrelated DS game.)

**How the plugin uses it (PR for #30, measured on the Deck).** A `queries` part patches `defaultQueryOptions` on the `QueryClient` instance: for the three keys of a card appid it swaps `queryFn` for one that returns the plugin's data (falling back to Steam's latest `queryFn` when there is none yet) and schedules the once-a-minute refresh (it runs on every render of the list or the section, so it only computes and schedules). A change of progress calls `invalidateQueries(["achievements", appid])` from a timer; logout, a card that drops its GameID and the plugin unload remove the inactive queries and reset the active ones, so Steam's cache keeps neither our data nor our `queryFn`. Results: God of War list "2/43 (5%)" with badges and dates, the "Conquistas 2/43" section in "Suas coisas", also right after a Steam restart, after a Decky restart and with the game running ("Retomar"); New Super Mario Bros. Wii "0/86"; Test Drive 6 (an RA game with no achievements) shows no section, like before. `steamwebhelper` at ~1% CPU with the list open for 30 s.

**Subsets (PR for #30, measured on the Deck).** With `subsetGameIds: [38093]` in the library manifest of New Super Mario Bros. Wii, the page showed "Conjuntos: 0/2", "168 conquistas (2 raras) … em 2 conjuntos", the sets "Jogo base" (86) and "Multiplayer" (82). Set `i` is the card's `i`-th GameID, so a set keeps its id when another one could not be fetched; `schema_hash` is derived from the card's GameIDs. The section and the overlay count all sets, as Steam does with sets that need no DLC.

`spike.mjs` on the same day: 14/14 OK. `steamwebhelper` idle at 4–15% CPU.


## Steam client of 2026-12-16: ES modules, Decky 4 (measured 2026-12-17, Deck, SteamOS 3.9.8)

The Steam client of 2026-12-16 (`sSteamBuildDate: Dec 16 2026 16:39:07`, `nSteamVersion` 1797451042; SteamOS unchanged, 3.9.8 / 20261208.2) loads its UI as ES modules.

- **Decky 3.3.1 stops loading** in it: `plugin_loader` logs "Loading Decky frontend!", `window.deckyHasLoaded` is `true`, but `DFL` / `DeckyPluginLoader` never appear and no plugin loads (upstream issue SteamDeckHomebrew/decky-loader#1027). **Decky v4.0.0** (2026-12-16) fixes it. Its `@decky/ui` 5.x adds `findVar` / `findScope` / `findModuleScopeByVar`: objects that are no longer exported can be found among the variables of a module's scope.
- **`GetSections` class:** no longer an export (`findModuleExport` finds nothing, `achievements patch: sections: class with prototype.GetSections not found`). `findVar` with the same shape test finds it. Patching its prototype works as before.
- **QueryClient** and the **mobx `observable`** are still exports.
- **Achievement query kinds:**

| Before | Since 2026-12-16 |
|---|---|
| `["achievements", appid, "schema"]` | `["achievements", appid, "schema_v2"]`: same data shape; achievements may carry `min_progress` / `max_progress` |
| `["achievements", appid, "user_achievements", steamid]` | the same, plus `["achievements", appid, "local_user_achievements", steamid]` with the same shape |
| `globalpercentages` | unchanged |
| `summary` (derived) | `["achievements", appid, "summary", steamid, t1, t2, t3]`, derived by Steam from the others: `{achievements, achievable, unlocked: {total, base, dlc, rare}, groups, groups_achievable, groups_completed, has_groups}` |

- **Icon URLs:** the hook that reads the schema (`useQuery` with a `select`) maps each `icon_achieved` / `icon_unachieved` through `fnGetAchievementIconURL` from a React context (default `<CDN>/community_assets/images/apps/<appid>/<icon>`; in the client, `https://steamloopback.host/clientassets/achievements/<appid>/<icon>`). An absolute RA URL turns into `…/clientassets/achievements/<appid>/https://media.retroachievements.org/…` and the image is blank. The plugin wraps the `select` of the schema query of a card appid: Steam's `select` still runs (it names the base set "Jogo base"), then the RA URLs are put back. The data in the cache is not the plugin's object: TanStack's structural sharing copies it. So the wrapper finds the card by `data.appid`.
- **Result on the Deck:** with the plugin patched, the Heart of Darkness list shows "5/21 conquistas alcançadas (24%)" with RA badges and dates, and the "Conquistas 5/21" section shows in "Suas coisas". ETS2 icons (Steam) are unchanged. `spike.mjs`: every item OK.
- **Settings → Storage (#117):** the chart component (props `{backend}`, `backend.folder` = the install folder, `backend.nCapacity`) no longer has the string `DriveUsageOther`; it has `#ContentManagement_UsedByOther` (the "Não Steam" label), still next to `nFreeSpace`. `src/storage.ts` recognized no chart, so the InsertPlay segment was missing: remote games were counted in "Não Steam" (110,06 GB on the Deck). That label now has 4 parts (dot, text, an info icon with a tooltip, amount), so the plugin rewrites the last part. A provider (`rSelectedAppIDs`, `nActiveStorageBackendId`) wraps the page. The list (`#ContentManagement_Items` + `rowRenderer`) and the row (`#ContentManagement_UninstallButton` + `onButtonDown`) keep their shapes. After the fix on the Deck: "InsertPlay 80,87 GB" and "Não Steam 29,18 GB". The rows of remote games carry the plugin's handler ("Desinstalar" only, no "Mover conteúdo"); the rows of Steam games are not wrapped. The bottom bar that uninstalls the selected apps returns `null` in Game Mode.
## Achievements on a shortcut (issue #24, measured 2026-11-01, SteamOS 3.9.5)

> **Partly obsolete since the Steam client of 2026-11-13:** the list page and the game page section read the queries described in [Achievement Sets page](#achievement-sets-page-issue-30-measured-2026-11-14-steamos-395-steam-client-of-2026-11-13). What still holds: finding objects by shape, `GetSections`, `appDetailsStore.GetAchievements` (in-game overlay) and the render-loop rules below. The achievements store row is history: the plugin no longer patches it.

Used by `src/achievements.ts` to show RetroAchievements progress in the game page's "Conquistas" section and in the list page `/library/app/<appid>/achievements/my/individual`. Same shapes on the Deck and on the Steam Machine (read-only there).

**The export names are minified** (`N_`, `p6`) and change between builds: every object is found by its shape, never by name. Each of the three parts is installed on its own, and one that is not found disables only its part (logged as `achievements patch: …`).

| Object | How it is found | Use |
|---|---|---|
| Class with `prototype.GetSections(app, …)` | webpack export that is a function with `prototype.GetSections` | Sections of the game page. For a shortcut (`BIsModOrShortcut()`) only `nonsteam`, `notes`, `screenshots`. Returns a **`Set`**, memoized in `this.m_setSectionsMemo` (same object while its contents don't change). The patch returns a derived `Set` with `achievements` after `nonsteam`, cached per Steam `Set`, so its identity is stable too. |
| `appDetailsStore.GetAchievements(appid)` | global | `return GetAppData(appid).details?.achievements`, and calls `RequestAchievements` when `vecHighlight` is `undefined`. Until the client of 2026-11-13 the section read from here; now the in-game overlay does. The patch returns our object for card appids and **writes nothing**. |
| `appDetailsStore.m_mapAppData.get(appid).details.achievements` | global | `{nAchieved, nTotal, vecHighlight, vecUnachieved, vecAchievedHidden}`. Only exists after Steam loads the details (opening the page); for a shortcut Steam sets `nTotal: 0` and writes it again on every reload of the page. **The plugin does not write it**: after a Steam restart it stayed `0/0` and the section showed 5/76 through the patched getter alone. |
| Achievements store | webpack export object with the key `m_mapMyAchievements` and a `LoadMyAchievements` method | `m_mapMyAchievements.get(appid) = {data: {achieved: {id: Ach}, unachieved: {…}, hidden: {}}}`, `m_mapGlobalAchievements.get(appid) = {data: {id: pct}}`. `GetMyAchievements(appid)` stores `{loading: true}` and calls `LoadMyAchievements` when the appid is missing, during render. The original `LoadMyAchievements` calls `SteamClient.Apps.GetMyAchievementsForApp` and, for a shortcut, stores `{error: 8}`; the patch ignores card appids and writes our data on a timer. |

`Ach`, the shape of a Steam game's achievement (AoE DE, 1017900): `{strID, strName, strDescription, bAchieved, rtUnlocked, strImage, bHidden, flMinProgress, flCurrentProgress, flMaxProgress, flAchieved}`, `flAchieved` being the global %. In that game (12/44), `vecHighlight` had the 12 achieved ones from the most recent `rtUnlocked`, and `vecUnachieved` the **12** most common locked ones (by `flAchieved`), not all 32.

**Render loop (do not repeat).** A first version wrote `details.achievements` (a mobx observable) inside the patched `GetAchievements`, which Steam calls while rendering. The steamwebhelper went to 133% CPU, the SharedJSContext stopped answering (CDP and the power button), and ~6 min later a watchdog dumped core and Steam reopened its UI. Rules in the code:
- never write an observable inside a getter Steam calls while rendering (`GetAchievements`, `GetSections`, `GetMyAchievements` → `LoadMyAchievements`);
- write once, from outside (card flow, timers), and only when the value changed (identity of the object built per fetch);
- write only what is needed: the achievements store for the list page. `details.achievements` is not needed (see the table).
- refresh on view: `GetAchievements` (section) and `GetMyAchievements` (list) only **schedule** a fetch (`setTimeout`), at most once a minute per game; the fetch result replaces the objects only if the unlocks changed (compared by achievement id + unlock time, not by fetch time), so a fetch with nothing new makes Steam redraw nothing. Measured: opening the page fetched once, opening the list 8 s later did not, and with the list open for a minute the steamwebhelper used ~1 s of CPU and no further fetch happened.
- a card shortcut with no data yet (first load failed offline) is still known by GameID: opening its game page (`GetSections`) schedules the retry. Measured with a refused key and no cache: the fetch on page open worked, but the section only shows on the **next** opening, since Steam had already computed the sections and nothing the plugin holds is observable. Accepted: forcing a redraw would mean writing an observable from that path.

Measured with the NFSU2 card (2026-11-01): section "5/76 alcançadas (6%)" in "Suas coisas" and the list "5 de 76 conquistas alcançadas (7%)" with badge, local unlock date and global %; the three patches found at plugin load, also right after a Steam restart; steamwebhelper at ~1% CPU with the list page idle.

`Navigation.NavigateToExternalWeb(url)` (`@decky/ui`) opens Steam's own browser in Game Mode. With `https://retroachievements.org/settings` the user logged in, copied the Web API key there and pasted it in the panel's text field: that is the "Abrir página da chave" button.

Not needed: `appStore` overview `.BHasStoreCategory(22)` (`false` for a shortcut, the section showed anyway) and `appAchievementProgressCache` (changed nothing on the page or the list).

**RetroAchievements API from the backend.** `urllib` in the Python embedded in Decky's PluginLoader reaches `https://retroachievements.org` (a login with a well-formed fake key came back 401, not a certificate error), so the requests stay in Python (`py_modules/insertplay_decky/retroachievements.py`). `API_GetGameInfoAndUserProgress.php?u=<user>&g=<gameId>&a=1`: 200, ~400 ms, 35 KB for 76 achievements. Dates are UTC (`YYYY-MM-DD HH:MM:SS`); the emulators of the measured cards log in hardcore, so unlocks come as `DateEarnedHardcore`.

## Opening the game page (measured 2026-11-01)

Used by "Ao inserir" → "Abrir página do jogo" (issue #38, `waitForApp` and `openGamePage` in `src/steam.ts`). Measured on the Deck (SteamOS 3.9.5, Game Mode) with `IP Teste Navegação` shortcuts, removed afterwards:

| Case | Result |
|---|---|
| `SteamUIStore.Navigate("/library/app/<appid>")` in the same tick as `AddShortcut` + `SetShortcutName` | `appStore.GetAppOverviewByAppID` still `undefined`. The route changes to the page and **bounces to `/library/home`** (screenshot: home). Returns `undefined`. |
| Polling `GetAppOverviewByAppID` every 25 ms after `AddShortcut` | The overview showed up after ~130 ms. `Navigate` then opened the page (screenshot: title, "Jogar", tabs). |
| `Navigation.Navigate` (`@decky/ui`) to an existing shortcut | Opens the page too. Not used: `SteamUIStore.Navigate` is enough and stays with the other Steam calls. |

Current route, to check a navigation: `(SteamUIStore.m_WindowStore ?? SteamUIStore.WindowStore).SteamUIWindows[0].m_history.location.pathname`.

## Steam libraries on the card (measured 2026-10-24, SteamOS 3.9.5)

Used by the card badge (`src/steam-badges.tsx`) to also mark Steam games installed on the card, not only InsertPlay shortcuts, and by the notification and the "Ao inserir" action of those games (issue #10, `checkSteamLibraries` in `src/flow.ts`).

| Call | Result |
|---|---|
| `await SteamClient.InstallFolder.GetInstallFolders()` | One entry per library Steam has ever seen, mounted or not: `strFolderPath`, `bIsDefaultFolder`, `bIsMounted`, `bIsFixed`, `vecApps[].nAppID`. The card in the reader (`/run/media/deck/Expedition 33`) came with `bIsMounted: true`, `bIsFixed: false` and the game's appid. Absent cards stay in the list with `bIsMounted: false` **and the old appids**, so you must filter by `bIsMounted`. |
| `SteamClient.InstallFolder.RegisterForInstallFolderChanges(cb)` | Returns `{ unregister }`. Calls `cb({ folderIndex })` once right after registration (`folderIndex: 0`). Card removal: notification ~0.5 s after the kernel unmount. Insertion: two notifications within 1 s after the mount. No polling needed. |
| Sequence of notifications (probe with 100 ms polling, 2026-10-24) | Removal: one notification, already with `bIsMounted: false` and the appids kept. Insertion: two identical notifications, already with `bIsMounted: true` and the appids. No intermediate state (mounted without apps). The insertion notification arrived ~1 s after the kernel mount. |
| Moving a game from the SSD to the card (Settings → Storage) | The start of the move generates no notification. At the end, `vecApps` switches folder **silently** (probe: 18:24:22) and the notification only arrives **~12 s later** (18:24:34). Pulling the card in that window made the removal go out without a toast, because the snapshot still had the library empty. That is why the removal uses the appids Steam keeps in the unmounted folder, not those from the last notification. Formatting through Steam remounts the card with the new label (`/run/media/deck/<label>`), and the new folder starts empty. |
| Installing a game on an already-inserted card | The appid enters `vecApps` **with a notification** as soon as the download starts, before it finishes. Uninstalling removes the appid from the list. In other words, the move is the case without a notification; installation is not. |
| List when restarting Steam | Starts **empty** (`[]`, not even the default folder). ~3 s later it appears all at once, **without a notification**; then ~30 notifications in a row with the same list. In the measurements it filled before `appStore.m_bIsInitialized` (3.0 s vs 5.6 s), but a snapshot taken with the empty list turned the already-inserted card into "absent" and the following removal got lost. That is why `installFolders()` waits for the internal library (index 0) to appear before using the list. |
| `bIsDefaultFolder` vs internal library (2026-10-25) | `bIsDefaultFolder` is the **default install location**, not the SSD: when installing the Prince of Persia trilogy choosing the `PoP Sands of Tim` card as default, the flag moved to the card (`nFolderIndex: 33`). The internal library (`/home/deck/.local/share/Steam`) is always `nFolderIndex: 0` (Deck and Machine). The plugin discarded the "default folder" and, with it, the whole card: no badge, no snapshot and no portable save. |
| `bIsFixed` on the Steam Machine (2026-10-24) | The Machine's card reader is USB (`/dev/sda1`, `lsblk`: `RM 1`, `HOTPLUG 1`, `TRAN usb`), and Steam marks the card library as **`bIsFixed: true`**, with `strDriveName` equal to the mount point. On the Deck (reader `mmcblk0`) it comes `false`. That is why the card is "not fixed for Steam **or** removable disk for the kernel": the backend (`disk_is_removable`) reads `removable` from the disk in `/sys/dev/block/<maj>:<min>/..`. On the Machine, `/sys/block/sda/removable` = 1 and the NVMe = 0. With the Expedition 33 card prepared on the Deck, the Machine listed the unmounted folder with 0 apps and, on insertion, started listing 1903340 (toast and badge ok). |
| `strUserLabel` | Label the user gave the library in Steam. Not always the card label (`/run/media/deck/The Witcher 3` came as "Assassins Creed Unity"). The toast uses the mount folder name, like the InsertPlay cards flow. |
| `strFolderPath` | Can be the card root (`/run/media/deck/Expedition 33`) or a subfolder (`/run/media/deck/Games/SteamLibrary`). The backend (`library_card`) climbs up to the mount point and looks at the InsertPlay manifest on disk. The NFS Underground card has an empty Steam library besides the manifest. |
| `SteamClient.Apps.RunGame("1903340", "", -1, 100)` | Opens the Steam game (Clair Obscur, appid 1903340): `SteamUIStore.RunningApps` started having the appid. A Steam game has no `m_gameid` in the overview (`undefined`); the gameid is the appid itself as a string. |
| `appStore.GetAppOverviewByAppID(1903340).display_name` | "Clair Obscur: Expedition 33". Used in the toast. |

Library DOM (window "Steam — Modo Big Picture", 854×534 CSS px on the Deck): on the home screen every card `div[role="listitem"]` has `data-id` with the appid, including store covers whose URL uses a hash instead of the appid.

**Updating a game installed on a card** (Cyberpunk 2077, 1091500, Deck, 2026-11-01/02). Steam downloaded and staged the update **on the internal drive** and only then moved the result to the card:

| | During the update | After |
|---|---|---|
| `appmanifest_1091500.acf` (on the card) | `StagingFolder "0"` (library 0 = internal drive), `BytesToDownload` 28.8 GB, `BytesToStage` 88 GB, `buildid` 20383525 → `TargetBuildID` 26161058 | `StateFlags "4"` (fully installed), `buildid` 26161058, `BytesStaged` = `BytesToStage` |
| Internal drive, `steamapps/downloading/` | `.delta` and `state_*.patch` files, and `downloading/1091500` already holding 83 GB (147 files, allocated at once, not sparse) | `downloading/1091500` gone |
| Card, `steamapps/downloading/` and `temp/` | `downloading/` empty, `temp/1091500` empty | both empty |
| Game folder on the card / free space on the card | 92 GB / 26 GB | 83 GB / 35 GB |

The staging needed 88 GB and the card had 26 GB free, so Steam most likely picked another library with room. A small update that fits on the card was not measured; it probably stages in the card's own `steamapps/downloading`. In practice: a big update of a card game needs that much free space on the internal drive for a while, and the card must stay in until the update finishes, since the last step writes to it.

## "Install" button and download progress on a shortcut (measured 2026-11-13, SteamOS 3.9.5, Decky v3.3.1)

Groundwork for the network library (games installed from a home server). Test shortcut `IP Teste Instalar` (`/bin/bash -c 'sleep 5'`), removed afterwards; Steam restarted at the end to drop the injected state. What the plugin uses is in the next section.

| Call / situation | Result |
|---|---|
| `appStore.GetAppOverviewByAppID(id).per_client_data` | Every app has it, shortcuts included. Shortcut: `[{clientid:"0", display_status:11, status_percentage:100, installed:true, …}]`. Uninstalled Steam game: `display_status:9`, no `installed`. The overview's `installed`, `display_status` and `status_percentage` are getters over it. Values seen: 9 ready to install, 11 ready to launch, 7 downloading. |
| `per_client_data[0].installed = false; display_status = 9` on a shortcut | The game page shows the blue **"Instalar"** (Install) button, but only on its **next render** (leave the page and come back): the overview is not observable. |
| Pressing that "Instalar" | Calls `SteamClient.Installs.OpenInstallWizard([appid], "0")`. Measured by wrapping the function (call logged, not forwarded). It is the hook point: handle the plugin's own appids, forward the others. |
| `display_status = 7; status_percentage = 42` | Game page: "Pausar" (Pause) button, "BAIXANDO / Progresso: 42%" (Downloading / Progress) and a progress bar under the button. |
| `downloadsStore.OnDownloadItems(true, [{remote_client_id:"0", item_data:[item, …real]}])` + `downloadsStore.OnDownloadOverview({…overview, update_appid:id, update_state:"Downloading", …})` | The top bar shows the download indicator (icon with a blue bar). `/library/downloads` (the route of the gamepad UI; `/downloads` renders nothing) opens, but the "downloading now" header stayed empty with a minimal item copied from a finished one; the "A seguir" (Up next) queue lists only `queue_index > 0`. Not investigated further. |
| `OnDownloadOverview` without `history` | It does `m_DownloadHistory.set(id, overview.history)`; with `undefined`, the speed graph of `/library/downloads` throws `reading 'length'` and Decky's error screen **stays** even after the store is fixed, until Steam restarts. Always pass `history: downloadsStore.DownloadHistory`. |
| How long the injected state lasts | Memory only: a Steam restart brings back `display_status:11`. During the download injection Steam rewrote `per_client_data` once (back to 11 within 29 s); idle, with a 250 ms poll, it stayed for 90 s. A real implementation has to re-apply on `RegisterForAppOverviewChanges` and on its own timer, like the achievements store. |

## Remote library in Steam's game page (issue #45, measured 2026-11-13, SteamOS 3.9.5, Decky v3.3.1)

What `src/remote-steam.ts` relies on. Measured on the Deck with an `IP Teste Instalar` shortcut (removed afterwards) and then with the two library games of #46 (Test Drive 6, Captain Claw).

| Call / situation | Result |
|---|---|
| `per_client_data[0]` after `AddShortcut` | Steam rewrote it (back to `display_status:11`) within the first second of a new shortcut. |
| What replaces it | Every overview change of the app gives a **new** `per_client_data` object with Steam's values: `SetShortcutName` (same or new name) is enough. So `updateShortcut` on every sync would undo "Instalar"; the plugin calls it only when the spec changed. |
| `SteamClient.Apps.RegisterForAppOverviewChanges(cb)` | Returns `undefined` (nothing to unregister). `cb` gets one buffer per batch (178 KB on registration, 89 bytes for a rename) and runs after Steam's own handler; re-applying in `setTimeout(0)` from it worked. Steam's `appStore` kept updating with our callback registered. The plugin registers it once per Steam JS context (`globalThis.__insertplayOverviewHook`) and swaps its handler to a no-op on unload. |
| `display_status` with `installed=false` | 9 "Instalar"; 7 "Pausar" + "BAIXANDO" (no percent by itself); 22 "Retomar" + "DOWNLOAD PAUSADO / Progresso: N%"; 23 "Baixar" + "DOWNLOAD NA FILA / Progresso: N%"; 21 "Atualizar" + "atualizações desativadas… modo off-line"; 18 "Retomar" + "ATUALIZAÇÃO PAUSADA"; 3 "Instalar" + "INSTALANDO". `status_percentage` drives the bar and the percent of 22/23. |
| "Progresso: N%" under "BAIXANDO" (status 7) | Comes from `downloadsStore.CurrentViewingDownloadOverview` / `LocalDownloadOverview` with `update_appid` = the app and `overall_percent_complete`. A synthetic `GetDownloadItem` did nothing. The plugin shadows those two getters **on the store instance** (no store write) while one of its games downloads and Steam's own overview is idle (`update_appid` 0). With 0 % Steam shows "BAIXANDO" without the percent. |
| Re-rendering the page | Writing `per_client_data` re-renders nothing. The page reads the overview getters in every state, so the shadowed getters read a mobx box of ours (`observable.box`, found with `findModuleExport`): `box.set` from a timer re-rendered the page at once (10 % → 55 %, "Pausar" → "Retomar", "Instalar" → "Jogar" → "Instalar"), without leaving it. |
| Buttons | "Instalar" → `SteamClient.Installs.OpenInstallWizard([appid], "0")`; "Retomar" (22) and "Baixar" (23) → `SteamClient.Downloads.ResumeAppUpdate(appid, "0")`; "Pausar" (7) → `SteamClient.Downloads.EnableAllDownloads(false, "0")`, **without an appid** (measured by wrapping every `Downloads`/`Installs`/`Apps` function without forwarding, then clicking). The plugin treats `EnableAllDownloads(false)` as its own only while its overview is the one shown, i.e. Steam had no download. |
| Uninstall entry | A non-Steam shortcut has “Remover jogo não Steam” under “Gerenciar”; calling `SteamClient.Apps.RemoveShortcut(appid)` deletes the shortcut. On the 2026-11-18 build, the plugin intercepts that method only for an installed Remote Library appid and scopes the `#GameAction_RemoveShortcut` localization to the active `/library/app/<appid>` route. The measured menu then shows **“Desinstalar”** and the method opens InsertPlay's modal instead of calling Steam's original. The modal texts and Cancelar/Desinstalar buttons were captured; Cancelar left the appid, folder and `installed:true` unchanged, while confirming deleted the folder and changed the page to `installed:false, display_status:9` while keeping the shortcut. Other appids still call Steam's original method and keep “Remover jogo não Steam”. |
| `/library/downloads` while a library game downloads (getters shadowed) | Renders normally ("A seguir (0)", "Não há downloads na fila", Steam's scheduled items); our game is not listed. The top bar shows the download indicator with the game's icon. |
| Library grid ("Não Steam" tab) | The not-installed Test Drive 6 tile looks like any other (full-color capsule, no dimming). |
| A shortcut while it runs (#57, 2026-11-14) | `IP Teste Running` (`/usr/bin/sleep 40`, removed afterwards) opened with `RunGame`: `display_status` 4 within 0.5 s, `installed:true`; the page shows **"Retomar"** and an **X** (screenshot). After `TerminateApp`, back to 11 within 0.5 s. So an installed library game must keep Steam's value: forcing 11 every second showed "Jogar" with Captain Claw open. The plugin now writes only over its own values (9, 7, 22, 23 or `installed:false`). |
| Steam restart with both shortcuts in "Instalar" | After `StartRestart`, `plugin_loader` active, both back to `installed:false, display_status:9`, same appids, no duplicate, not hidden; "Instalar" on the page (screenshot). |

End to end on the Deck (both games, `out/screens/`): "Instalar" → button pressed → "BAIXANDO / Progresso: N%" (Steam's "Pausar" and "Retomar" paused and resumed the engine) → "Jogar" → the game ran (gamescope screenshot: Test Drive 6 intro, Captain Claw main menu) → closed → panel "Desinstalar" (confirm modal) → folder gone, "Instalar" again. Test Drive 6 (580 MB, 15 files) installed in 57 s and 46 s; Captain Claw (2.3 GB, 27 339 files) in 1064 s, ~135 KB/s while on the small files.

Download speed and CPU (#45, 2026-11-14, main 70cd9b0): Test Drive 6 (580 MB, 15 files) from the BeaglePlay, sampled every second from `/proc` during the download:
- **Speed:** "Instalar" → "Jogar" in 9.0 s; the install folder grew ~65–70 MB/s.
- **Plugin backend:** `InsertPlay` process (`urllib` + SHA-256) at 29–37 % of one core.
- **Whole Deck:** 13–24 % busy (8 threads).
- **Afterwards:** idle back to 0 %.

So the stdlib download is not the bottleneck: what costs is the time per small file (#61).

Screenshots of the running game: the plain `screenshot` captures Steam's CEF window, not the game. `XDG_RUNTIME_DIR=/run/user/1000 gamescopectl screenshot /tmp/x.png` (over SSH) captures what is on screen.

## Remote-game compatibility (measured 2026-11-30, SteamOS 3.9.5 / Steam build 1794536281)

The free Steam Deck was used for the mutation test with one disposable shortcut named `IP Teste Compatibilidade`; it was removed and the post-cleanup count was zero. The Steam Machine was read-only and had Forza Horizon 2 running, so no UI, restart or shortcut test was performed there.

- Native overview fields are `steam_deck_compat_category` and `steam_machine_compat_category`; both are getters over the writable `steam_hw_compat_category_packed` field. The packed layout measured was Deck `(packed & 3)`, SteamOS `(packed >> 4 & 3)`, Machine `(packed >> 6 & 3)` and Steam Frame `(packed >> 8 & 3)`.
- Category values measured on native games: `0` unknown, `1` unsupported, `2` playable, `3` verified/approved. Remote metadata intentionally has only `unknown`, `playable`, `approved`; unsupported is not exposed as a value.
- Assigning packed `227` (`approved` on Deck/Machine and playable on SteamOS) to the test shortcut changed the getters and `BIsSteamDeckVerified` / `BIsSteamMachineCompatible` to true immediately, but Steam replaced the packed field with `0` on the next overview update/navigation. Re-applying it on a timer still did not show Steam's compatibility row on the non-Steam shortcut page. Therefore metadata alone cannot use Steam's native shortcut badge rendering safely.
- Steam has collections `deck-games` and `machine-games`. On this Deck, the visible tab descriptor was `{id: "GreatOnDeck", collection: "deck-games"}`; the implementation maps the corresponding Machine tab as `GreatOnMachine`. The Machine has not had UI/tab verification because its game was running during the measurement session. The Deck's optimized collection did not include a shortcut merely because its native category field had been set; shortcuts need to be merged explicitly.
- Native approved game pages show a green check on the compatibility information row; playable pages show an amber/yellow `!`. The plugin badge follows that check/`!` visual language, adds gray `?` for its distinct `unknown` state and is kept in the top-right of remote capsules so it does not cover Steam's bottom-right status controls or InsertPlay's left card badge.
- Current platform is taken from `SteamClient.System.GetSystemInfo().eGamingDeviceType`: `544` on Jupiter/Steam Deck and `546` on Fremont/Steam Machine. `sOSVariantId` was `steamdeck` on both and is therefore not suitable for platform selection.

Implementation consequence: compatibility badges are rendered by the existing single `steam-badges.tsx` observer, and approved remote appids are merged into Steam's own `deckGamesCollection` / `machineGamesCollection` through the existing fail-open `library-tabs.tsx` collection patch. No Steam store is mutated, and no user shortcut is renamed, hidden or deleted.

## Library tabs "Todos os jogos" / "Instalados" (issue #52, measured 2026-11-14, SteamOS 3.9.5, Decky v3.3.1)

What `src/library-tabs.tsx` relies on. Measured on the Deck with a temporary build and `IP Teste Abas` / `IP Teste Coleção`, removed afterwards.

**Why shortcuts are missing.** `collectionStore.allGamesCollection` (id `my-games`, "Todos") is a mobx `computed` (keepAlive): `GetCollectionForAppType(game).allApps`, plus `.filter(a => !a.BIsShortcut())` when the gamepad UI is active. `localGamesCollection` (`local-install`) is the same with `local_per_client_data?.installed`. Both, and `collectionStore.GetCollection`, are own instance properties, non-configurable and non-writable, so the store cannot be patched. The Filter menu (X) only narrows a collection (features, status Installed/ReadyToPlay/PlayedPreviously/Unplayed/ValidPlatform/Private, app type, store tags): no option brings shortcuts back.

**Where the tabs come from.** Route `/library`: Decky wrapper → Steam's library route component (source has `GetLastLibraryTab`) → a `React.memo` whose inner function (source has `rgTabs`) renders the tabs element (`props.tabs`, an array). Tab shape: `{id: "AllGames" | "Installed" | …, title, renderTabAddon: () => <Count collection/>, content: <Provider>{<Grid collection eSortBy …/>}</Provider>, footer}`. The grid reads `collection.visibleApps` and passes `collection.id` to the sort/filter UI.

| Call / situation | Result |
|---|---|
| Swap `collection` in the AllGames/Installed `content` and `renderTabAddon` for an object of Steam's own class (`new (Object.getPrototypeOf(collectionStore.allGamesCollection).constructor)(id, name)`) filled with `SetApps(steam ids + ours)` | Todos 309 → 312, Instalados 3 → 4 (screenshots: Captain Claw in the Todos grid, an `IP Teste` shortcut in Instalados). The not-installed remote games appear only in Todos. |
| `SetApps` on our object from a timer | The grid and the tab count update at once, without leaving the page, with no render of the tab component (`m_rgApps` is observable). |
| Steam recomputes its collection (`AddShortcut` / `RemoveShortcut` of another app) | New collection identity, noticed in the next tab render; a `setTimeout(sync, 0)` rebuilt ours. |
| Library open and idle for 60 s | 0 renders, 0 syncs. |
| `routerHook.removePatch` | Back to 309/3 on the next router render (leave and re-enter the library). |
| Deploy and 2 × `StartRestart` | Re-applied at plugin load; 312/4 with the right contents. |
| Decky's element passed to the patch | Its `type` is a new arrow function on every router pass: the wrapper we put in its place must be a module-level component, or the library remounts. |
| `collectionStore.BIsHidden` at plugin load | Threw `reading 'get'` right after a deploy and after one of two restarts (collections not loaded yet). Unguarded, it aborted `definePlugin`. |
| `per_client_data.installed` of Remote Library shortcuts at plugin load | Still Steam's `true` until remote-steam re-applies "Instalar": "installed" must come from the plugin's state. |

How the plugin uses it: one collection object per tab, keeping Steam's id (sort and filter keep working), rebuilt by `syncTabs` only outside a render (plugin events through `refreshTabs` in `flow.ts`, and a `setTimeout(0)` when a render sees a new Steam collection) and only when the id list changed. A tab is swapped only while its collection id is still the one ours was built from; a shape not found leaves the tab as Steam built it and is logged once. `syncTabs` is retried every second (up to 2 minutes) while the collections are not loaded.

**Collections (measured, not used).** `NewUnsavedCollection(name, undefined, overviews)` + `SaveCollection`; `AddOrRemoveApp(appids, add, id)` saves by itself; `DeleteCollection(id)` leaves `is_deleted: true` in the cloud. `ToStorageFormat()` splits members: Steam apps in `roamingData` (cloud, `config/cloudstorage/cloud-storage-namespace-1.json`, key `user-collections.<id>`), shortcuts in `localData` (`SteamClient.Storage` key `user-collections`, i.e. `localconfig.vdf`, this device only). A shortcut member survived a Steam restart. `SaveCollection` of a new collection first deletes any user collection with the same name.

Not measured: the Steam Machine (other plugins, cloud view of collections), a physical A press on a remote tile, search and home shelves.

## Panel navigation: full-screen route vs Quick Access subpage (issue #53, measured 2026-11-14, SteamOS 3.9.5, Decky v3.3.1)

Test routes and components (`IP Teste …`) were injected by eval and removed afterwards. Buttons were simulated with `FocusNavController.DispatchVirtualGamepad("vgp_onbuttondown" | "vgp_onbuttonup", {button, source: 1})`, which goes through Steam's focus controller (`GamepadButton`: OK 1, CANCEL 2, DIR_DOWN 10, DIR_RIGHT 12). Focus was read from the window's `activeElement` and checked on screenshots.

**Full-screen route** (`routerHook.addRoute(path, Component)` + `Navigation.Navigate(path)` + `Navigation.CloseSideMenus()`):

| Situation | Result |
|---|---|
| A on a panel button that navigates | The Quick Access closes and the page opens in the Big Picture window. |
| `SidebarNavigation` with `pages[].route` (`/x/cartoes`, `/x/biblioteca`, `/x/geral`) | The focus lands on the sidebar item of the open page; a deep link selects that page. D-pad down switches pages (replacing the history entry); right enters the content. |
| B | In the content: the focus goes back to the sidebar. In the sidebar: back to the previous Steam screen; the Quick Access does not reopen. |
| Plain page (no sidebar) | B goes back too, but no button had the focus until a D-pad press. |
| `showModal(<ConfirmModal/>)` from the route | Over the page in Big Picture, focus on OK. B cancels and the focus returns to the button that opened it; OK keeps the route open. |
| `removeRoute` while the route is open | The page stays until the next navigation; then the path renders an empty screen. Leave the route before removing it on unload. |
| History entries (`m_history.length`, measured with the real build) | D-pad down on the sidebar **replaces** the entry (length 3 → 3); a plain `Navigate` to another category **pushes** one (3 → 4). B goes back one entry per press. `m_history` is a memory history (`length, action, location, createHref, push, replace, go, goBack, goForward, block, listen`) without `entries` or `index`; each entry has its own `location.key`. |
| Leaving every route entry on unload | The plugin follows `m_history.listen` from load (PUSH/REPLACE/POP by `location.key`) and on unload calls `go(-k)`, k = route entries on top. Measured: `/insertplay/geral` + `/insertplay/biblioteca` on top of `/library/home`, `unloadPlugin("InsertPlay")` → `/library/home` rendered, and a virtual B stayed there. The panel's category button with the route open uses `replace` (length 2 → 2). Tracking starts at load, or on the first category opened if the window was not there yet. Not handled: route entries left below another screen (e.g. the key page in Steam's browser) when the plugin unloads. |
| Current path | `(SteamUIStore.m_WindowStore ?? SteamUIStore.WindowStore).SteamUIWindows[0].m_history.location.pathname` follows the route (`currentPath()` in `src/steam.ts`). |

The route's pages mount when opened and unmount when left, so each page loads its own data on mount.

**Subpage inside the Quick Access panel** (React state):

| Situation | Result |
|---|---|
| Page swap | The focus goes to the Quick Access tab column. `navRef` on `Focusable` + `navRef.current.TakeFocus()` after the swap puts it on the first item. |
| B, no handler | Decky goes back to its plugin list. With `Focusable onCancel` + `stopPropagation()`: back to the main page. |
| `showModal` from the panel | Opens in Big Picture and closes the Quick Access. On cancel the Quick Access reopens with the panel remounted: the subpage state is lost. |

Decision: full-screen route with `SidebarNavigation` (`/insertplay`, `src/panel/route.tsx`). The panel keeps a summary and one button per category. Route paths must not collide with Steam's or other plugins' (Decky had `/decky/store`, `/decky/settings`, `/steamgriddb/:appid/:assetType?`, `/plugins/PowerTools/settings_store`). Not yet confirmed with a physical controller press, on the Steam Machine, or with a game running.

## Plugin installation through Decky (measured 2026-10-24, Decky v3.3.0)

Not a Steam API, but it is the other undocumented global the plugin uses (`src/selfupdate.ts`).

- `DeckyBackend.call("utilities/install_plugin", artifact, name, version, hash, installType)`:
  - it is the same route as the store and "Install Plugin from ZIP File";
  - `artifact` can be `file:///absolute/path.zip`;
  - it installs nothing by itself: it opens **Decky's native modal** ("Tem certeza que você deseja atualizar InsertPlay 0.2.1?", i.e. "Are you sure you want to update InsertPlay 0.2.1?"), and only "Atualizar"/"Instalar" (Update/Install) installs;
  - `installType` (0 INSTALL, 1 REINSTALL, 2 UPDATE, 3 DOWNGRADE, 4 OVERWRITE) only changes the modal text;
  - Decky always removes the installed version's folder and extracts the zip as is into `~/homebrew/plugins`. The zip's root folder must be `InsertPlay/`, otherwise it becomes another plugin.
- `hash`: SHA-256 of the zip. If it does not match, Decky refuses the installation; empty skips the check. We pass the hash the backend read, so a zip swapped after the read is refused.
- With `version` other than `"dev"`, the name comes from the `name` argument and must equal the `name` in `plugin.json`.
- What survives the update: `~/homebrew/settings/InsertPlay` (guid → appid registry) and `~/homebrew/data/InsertPlay`. Decky only cleans the plugin's entries in the loader's `pluginOrder`, `hiddenPlugins` and `disabled_plugins`.
- After installing, Decky reloaded the plugin twice in a row (file watcher). That ran two reconciliations and did not duplicate a shortcut.
- Installed by Decky, the files are `deck:deck 755`. Through `deploy-plugin.sh` they are `root:root`.
- Decky's modal appears in the "Steam — Modo Big Picture" window. `Page.captureScreenshot` of that window comes out black while the modal is open, so check the text with `document.body.innerText` (via `cdp.mjs`).
- **File picker** of "Install Plugin from ZIP File": opens at `/home/deck`, but the ↑ button goes up to `/`. You can reach `/run/media/deck/<label>/insertplay/decky/InsertPlay.zip`. The picker backend (`utilities/filepicker_ls`) runs as root and does not restrict the path. Tapping the zip already opens the "instalar InsertPlay dev?" (install InsertPlay dev?) modal, and Decky reads the name from `plugin.json`.

## Proton prefix on the card via symlink (issue #13, measured 2026-10-24, SteamOS 3.9.5)

Call of Juarez Gunslinger (204450), ext4 card `Call of Juarez G`, Game Mode. Prefix copied to `<card>/.insertplay/prefixes/204450` and `~/.local/share/Steam/steamapps/compatdata/204450` replaced by a symlink to it.

| Situation | Result |
|---|---|
| Opening the game | Proton (11.0-100) and pressure-vessel follow the link to `/run/media`. `pfx/*.reg`, `version`, `tracked_files` and the game's `Settings` were written to the card; nothing new on the SSD. The link stayed a link. |
| `config_info` | Stores absolute paths (`/home/deck/.local/share/Steam/steamapps/common/Proton 11.0/files/...`) and the Proton version. Steam did not rewrite it in any of the tests. |
| "Running Script" step (before opening and after each move) | Writes through the link (`tracked_files`, `version`, `pfx`). Does not replace the link with a folder. |
| Verify integrity of game files | Link kept; "erro na validação de 0 arquivo(s)" (0 file(s) failed to validate) = no error. The downloaded shader cache goes to `shadercache/204450` on the SSD, separate from the prefix. |
| Move card → SSD (with the card's `steamapps/compatdata/204450` out of the way) | Passed. Link and card prefix intact. Steam did **not** recreate a folder on the SSD: the path already exists (the link). The game stays on the SSD with the prefix on the card. |
| Move SSD → card | Passed. Steam **follows the link and copies** the whole prefix to the card's `steamapps/compatdata/204450` (493 MB) and **does not delete the source**: link and `.insertplay/prefixes/204450` stayed the same (2,327 items). This copy is the one that, according to the issue, blocks the move back. |
| Pulling the card with the link active | The link stays broken and Steam does not touch it. Opening another Proton game (Duke Nukem 3D, 434050) changes nothing in `compatdata`. The card's game shows only as "Instalar" (Install). Reinserting the card makes the link resolve again. |
| Uninstalling with the link active (game on the card) | "finished uninstall (No Error)". Deleted `shadercache/204450` from the SSD; **did not touch** the link, `.insertplay` (2,329 items, no difference) or the card's `steamapps/compatdata/204450`. The link is left over on the SSD. |

Where the save lives is not a rule: CoJ writes the save to `userdata/<account>/204450/remote` (Steam Cloud) and, in the prefix, only the settings. To test the portable save you need a game that saves inside the prefix (to be checked in Bully and Metro Redux).

### Whole prefix on a slow card vs only `steamuser` (2026-10-25, Bully 12200)

Card `Bully`: old 8 GB SDHC (`SA08G`), ext4, ~0.4 MB/s write with the ext4 journal (`do_get_write_access`).

- **Whole prefix on the card:** each launch took minutes, with Proton (`python3 proton`) in state `D`.
  - Every run rewrites **~115 MB** in the prefix: Steam DLLs (`steamclient*.dll`, `GameOverlayRenderer*.dll`), `vrclient`, `openxr`, `Fonts` and part of `system32`/`syswow64`. This happens even with the same `config_info`: `try_copy` copies without comparing.
  - On the first launch after changing the prefix, the rewrite happens **twice**: in the install script (`iscriptevaluator`, `Install=1`) and when opening the game.
  - The save was written to the card (`Documents/Bully Scholarship Edition/BullyFile1`).
- **Only `pfx/drive_c/users/steamuser` on the card** (200 KB), with a link on the SSD:
  - launching became fast: the DLL copy went to the SSD and took less than 1 s;
  - the game writes through the link (`AppData/Local/Temp`, `BullyFile2`);
  - Wine follows the link, and Proton only touches the links inside (`My Documents` → `Documents`).
- **Device without a prefix** (simulated by moving `compatdata/12200` out of the way): with only `compatdata/12200/pfx/drive_c/users/steamuser` (the link) in place, Proton built the whole prefix around it (441 MB), kept the link and the game opened with both saves already on the first time.
- Turning off through the plugin (card → SSD copy of 441 MB) took 3.9 s. Reading from the card is fast; writing is not.
- **`STEAM_COMPAT_DATA_PATH` in launch options works on SteamOS** (Steam Machine, 2026-10-25).
  - With `STEAM_COMPAT_DATA_PATH="/run/media/deck/Bully/compatdata" %command%`, a leftover from an old test, Proton used the prefix at the card root (the `environ` of `proton waitforexitandrun` shows the variable) and ignored the link in `compatdata/12200`. The game opened without the saves and wrote ~115 MB of DLLs to the card, which is why the launch took ~2 min.
  - Launch options are stored **per device**: on the Deck the field was empty. They can be read in `appDetailsStore.GetAppDetails(appid).strLaunchOptions`, but that cache only exists after someone opens the game page. Without it, `SteamClient.Apps.RegisterForAppDetails(appid, cb)` loads the details: the callback arrived in ~40 ms (Deck and Machine).
- **The Deck's Bully on the Steam Machine, "Saves" mode** (2026-10-25, launch option removed):
  - on inserting the card, the plugin replaced the Machine's empty `steamuser` (from 19/09) with a link (`linked`) and kept the original as a backup;
  - the game opened fast and loaded the saves made on the Deck;
  - the resolution stayed each device's own (800p on the Deck, 4K on the Machine): Bully stores its settings outside `steamuser`.

## Native Steam launch-options API (measured 2026-11-29)

`SteamClient.Apps.SetAppLaunchOptions(appid, options)` was measured on 2026-11-29 with no game running. A no-op write of Bully's current empty string persisted unchanged, and `RegisterForAppDetails(12200, cb)` read it back as `strLaunchOptions: ""`. This is the setter used for native Steam save sync; `SetShortcutLaunchOptions` remains the shortcut-only call.

## Save sync launch hook (issue #63 stage 0, measured 2026-11-14, SteamOS 3.9.5, Decky v3.3.1)

Two test shortcuts (`IP Teste Hook`: a mini card whose game is `sleep`, in a folder with a space in its name; `IP Teste Hook Proton`: the Captain Claw install), both removed afterwards. Launch options: `"<wrapper>" <key> -- "<root>/insertplay-start.sh" --guid <guid>`, exe `/bin/bash`. The wrapper ran the game without `exec`, trapped INT/TERM and logged with timestamps.

- **Quoting:** Steam passed the arguments intact, including the path with a space: the wrapper got 3 arguments after `--`.
- **Process tree:** the wrapper's parent is `steamrt64/reaper SteamLaunch AppId=<appid> -- /bin/bash <wrapper> …`. Everything runs in the systemd scope `app.slice/app-steam-app<appid>-<pid>.scope`.
- **Normal exit:** the code after the game runs in full (`post+3` logged). Steam counts the game as running until the wrapper exits (`RunningApps` empties after it).
- **"Sair do jogo" (`SteamClient.Apps.TerminateApp`):
  - the wrapper gets SIGINT, then SIGTERM ~40 ms later;
  - the whole group is killed **~1.7–1.8 s after the TERM**, with the `sleep` game and with Proton (Claw exited with rc 130 in 0.2 s, but the wrapper's `post+3` never ran). Code after the game is not reliable;
  - a unit started from the trap with `systemd-run --user --collect` is outside the scope and survives: it ran 5 s later, in both tests;
  - an `flock` taken by the wrapper (inherited by the game) is free right after the kill.
  - So the post-game push runs inline on a normal exit and, after a TERM, in a detached `systemd-run --user` unit that waits for the lock. The backend push on the frontend's "game closed" event stays as the safety net.
- **`python3` in Steam's environment:** `/usr/bin/python3` 3.14.6 runs, with `ssl`, `tarfile`, `urllib`, `fcntl`. `PATH` starts with `steamrt64/pv-runtime/steam-runtime-steamrt/bin` and `LD_PRELOAD` holds both `gameoverlayrenderer.so`. Every process prints a harmless `ld.so` warning about the 32-bit one (`wrong ELF class`).
- **guid guard:** still works with the wrapper in front: with a wrong identity, `insertplay-start.sh` logged "wrong card" and exited **0**. The wrapper cannot tell a refusal from a game that ran, so it must check the card's guid itself before any pull or push.
- **Proton on a missing prefix** (the Alan Wake 2 case on the Machine):
  - setup: Claw's `prefix/` moved away, only `prefix/pfx/drive_c/users/steamuser/Documents/IP-Teste/marker.txt` left;
  - Proton built the whole prefix around it (`version` 10.1000-105, `system.reg`, `user.reg`) and the game opened. The marker survived, after the game ran and after the kill;
  - a new prefix's `steamuser` has 3 symlinks: `My Documents → ./Documents`, `Application Data → ./AppData/Roaming`, `Local Settings/Application Data → ../AppData/Local`. A save snapshot must not follow symlinks, or every file would be counted twice.
  - So restoring a `proton-default` save before the first launch works.

## Non-Steam ghost shortcuts (measured 2026-11-30, Steam Machine)

The Steam Machine occasionally showed repeated remote-library games in the **Não Steam** tab, but the active Steam account's `shortcuts.vdf` contained no duplicate InsertPlay GUIDs: 27 InsertPlay shortcuts plus Google Chrome, all 27 InsertPlay entries had an icon path, and `registry_duplicates` found none.

| State | Total shortcuts in `deckDesktopApps` | `display_status 11` | `display_status 14` |
|---|---:|---:|---:|
| Before test | 66 | 28 | 38 |
| Remote Library disabled + Decky restarted | 66 | 28 | 38 |
| Steam restarted | 28 | 28 | 0 |

The 38 extra entries had no matching record or artwork files in `shortcuts.vdf`/the account's `grid`, while the 27 canonical InsertPlay shortcuts had all of those files. Disabling the InsertPlay Remote Library and restarting only Decky changed nothing; restarting Steam removed every extra entry. Their app IDs therefore belonged to stale overviews in Steam's in-memory app store/Non-Steam collection, not to duplicate shortcuts persisted or currently created by InsertPlay. The same symptom in Windows Steam is consistent with that client-side/account synchronization cache rather than the Decky backend. Remote Play was not involved in this measurement. The Remote Library URL/token was restored after the test.

## Remote Play between InsertPlay devices (issues #102, #103, measured 2026-12-12, SteamOS 3.9.8 on the Deck and the Machine, Decky v3.3.1)

What `src/remote-play.ts` and `src/remote-play-model.ts` rely on. Test shortcuts `IP Teste RP …` and in-memory injections only; all removed at the end. The Machine was idle (no game running) for every read; nothing was written to it.

**How one device sees the other's shortcuts**

| Call / situation | Result |
|---|---|
| `SteamClient.Apps.AddShortcut` twice with the same arguments | Two different appids: the appid is drawn at random. The same game has one appid on the Deck (Alan Wake 2: `2637164141`) and another on the Machine (`2250852920`), and Steam shows two apps. Forcing the same appid needs `shortcuts.vdf` edited with Steam closed: discarded. |
| The other device's shortcut on the receiver | An overview with the **publisher's appid**, `app_type` 1073741824, its `per_client_data` holds only the remote entry `{clientid, client_name, display_status: 11, installed: true, …}` (4 while it runs there, "Conectar-se"), always, whatever the plugin shows on the publisher. The same entry is in `remote_per_client_data`, next to the account's other clients with `{clientid, client_name, display_status: 14}` (no `installed`) when they do not have the app. |
| What reaches the other device | The shortcut's **existence** (create/remove in 10–20 s), its **name** at creation (a later rename was unstable: once ≤ 10 s, twice nothing after 2 min) and the **running** state. Not: exe (a missing one too), start dir, launch options, icon, VR flag, custom `sort_as`, hidden. Invisible characters in the name (U+200B, U+2060) are stripped. So "not installed" cannot be marked on the shortcut. |
| Remote Play outside the LAN | Deck on the phone's 4G hotspot, Machine at home: each saw the other `Connected` with `bHasLocalConnection: false`, the same game list, and streaming opened the game and took the controller. LAN-only paths (plugin ↔ plugin over `steammachine.local`, the BeaglePlay server) do not cover it. |
| `SteamClient.RemotePlay.GetClientID()` | **Async** (a Promise inside an async function). Deck: `"3392361644683035324"`, the same with the `wjsantos123` and the `dalilaviana` accounts. It is the `clientid` the other device sees. |

**The receiver's game page** (Deck, Machine's remote Alan Wake 2 `2250852920`, in memory)

| Change | Result |
|---|---|
| none | "Transmitir de: steammachine". |
| `per_client_data = []` | `installed` getter threw `reading 'installed'`; the page went to Decky's error screen (`reading 'display_status'`) and stayed there after the data was put back and after navigating away. Only a Steam restart fixed it. **Never empty `per_client_data`.** |
| remote entry (in `per_client_data` and `remote_per_client_data`) → `installed: false, display_status: 14, status_percentage: 0` | "**Instalar** em: steammachine" + "DISPONÍVEL PARA" (on the next render). A press (A through `FocusNavController.DispatchVirtualGamepad`, with every `Installs`/`RemotePlay`/`Apps`/`Downloads` function wrapped without forwarding) called nothing, and the Machine's screen did not change. This is what the plugin writes. |
| Collections after that change | `uc-…` "Dísponíveis" (a dynamic collection) and `all-apps-alpha` still had the app: membership is not recomputed by an in-memory write. Hiding the remote tile is #87. |

**The signal: Steam's cloud config storage** (`collectionStore.m_cloudStorage`, `CCloudConfigStore` namespace 1, where the library collections live; the collections code reads only the `user-collections.` prefix, the plugin's key is `insertplay-installed.<clientid>`)

| Call / situation | Result |
|---|---|
| `StoreString(key, value)` / `await GetString(key)` / `RemoveObject(key)` | Written on the Deck, read on the Machine (polling every 1 s) in ~2–3 s; update and removal too; also with the Deck on 4G (~2 s). `GetString` is async. `StoreString` throws `StoreString failed with eResult N` when Steam refuses the write. |
| `SteamClient.RoamingStorage` | Writes `userdata/<account>/7/remote/sharedconfig.vdf`; the Machine still said "Not found" after 1 min. Not usable. |
| `GetMapForPrefix(prefix)` | Synchronous map (mobx) of the keys with that prefix, keys **without** the prefix (`favorite`, `hidden`, …). |
| `RegisterForChangeNotifications(cb)` | Returns `{Unregister}`. `cb(namespace, keys[])`: once at registration with every key, then per change. A Deck write reached the Machine's callback ~2.6 s later. |
| At plugin load (after a deploy) | `collectionStore.m_cloudStorage` was still missing; the plugin waits for it. |
| Size per key | 16, 64 and 256 KB, one at a time: on the Machine in 3–5 s. **1 MB**: `StoreString` did not throw, but nothing of the namespace reached the Machine any more (a small key written after it did not arrive in 30 s) until the 1 MB key was removed; then sync came back in ~18 s. The plugin refuses lists over 64 KB. 28 games (guid, appid, name, installed) = 3.3 KB; 80 ≈ 7 KB. |
| Write rate | 20 writes in 5 s: the Machine had the 18th after 2 s and the last after 4 s. The plugin still writes only when its list changes. |
| Another Steam account | Key written with `wjsantos123`, Steam restarted as `dalilaviana` (`SteamClient.User.RestartAsUser`, no card inserted): `GetString` gave `null`, and none of the Machine's apps (logged in as `wjsantos123`) were visible. Back on `wjsantos123` the key was there. The key and Remote Play are both per account, so a list never crosses accounts. |
| Device without the plugin / old plugin | No key: the receiver keeps Steam's behaviour. |
| Publisher off | The receiver keeps the last list. Harmless: Steam offers "Transmitir" only while that device is online, and its plugin republishes on load. So a list is trusted at any age. |

**End to end** (main + this branch deployed on the Deck; the Machine still on 0.14.0, read only):
- the Deck published 9 of 28 shortcuts installed (3337 bytes) at load; the next load found the same list in the cloud and did not write;
- a fake Machine key written from the Deck with `2250852920` not installed: the Deck's plugin marked the entry within ~4 s and the page showed "Instalar em: steammachine"; removing the key brought "Transmitir de: steammachine" back;
- Test Drive 6 installed from the Remote Library: the Deck rewrote its key 0.2 s after `installed`, and the Machine read `installed: true`; after the uninstall the Machine read `installed: false` 4–6 s later.

### One tile per game: streaming from the InsertPlay page (issue #87, measured 2026-12-12, same devices)

What `src/remote-play.ts` does on top of the signal above. The local and remote copies of a game are paired by the guid in the lists, never by name. Tested by the user on the Deck with Captain Claw (installed on both) and Alan Wake 2 (only on the Machine); every test game was closed at the end with `SteamClient.Apps.TerminateApp(gameid, false)` on the Machine.

| Call / situation | Result |
|---|---|
| `per_client_data = [local, copy of the remote app's entry]`, `most_available_clientid`, `selected_clientid` on the local shortcut | Steam's own button and menu: "Transmitir de: steammachine" (not installed here) or "Jogar" + "Transmitir de" in the arrow menu (installed on both). Measured in the #102 session with test shortcuts, confirmed on the real ones. |
| Menu choice | `SteamClient.Apps.SetStreamingClientForApp(appid, clientid)`. Wrapped for paired shortcuts: the choice is kept and written to `selected_clientid`. |
| "Transmitir" | `SteamClient.Apps.StreamGame(appid, clientid, -1)`. Wrapped: called with the **remote** appid. The Deck's `streaming_client` then ran with `--appid <remote>` and the game opened on the Machine. |
| Host side after `StreamGame` | The Machine started the game but its Steam stayed on the library, so the stream showed the library. `BCanAutoNavigateToRunningApp` needs `MainRunningApp.display_status == 4` or a remote stream. `SetRunningApp(appid)` + `NavigateToRunningApp()` on the Machine brought the game up. The plugin does that for its own games when Steam has not gone to `/apprunning` 5 s after the start and the local entry is 4 (running here). |
| Client side after `StreamGame` | Steam stays on the page. The stream's window belongs to the remote appid (`m_WindowStore.BHasAppWindow(remote)` true, local false). With the same name on both devices, the page's flow put the **local** appid in `m_runningAppIDs`, so `/apprunning` showed only a spinner. A single `SetRunningApp(remote)` as soon as the remote entry went to `display_status` 4 did not stick: Steam took the screen back. Navigating again until the stream stayed on screen for 3 s took 2 navigations each time. |
| `ScopeRunningApps` | Rebuilds the running apps from `appStore.allApps` (visible apps only) by `local_per_client_data.display_status` or by `BHasAppWindow`, plus `m_remoteClientStreams` (which held `[0]` during the stream). With the remote tile hidden, the stream fell out of it and the local appid stayed as the running game: "Voltar ao jogo" and "Sair do jogo" did nothing. So the remote tile is visible while it has a window, and `SteamUIStore.SetRunningApp` (an instance property after the wrap) maps a paired local appid to the remote one while the stream runs. Then the Steam menu, "Voltar ao jogo", "Sair do jogo" and the page's "Retomar" worked (user test). |
| Hiding the duplicate tile | `appStore.allApps` filters `visible_in_game_list`; the overview is not observable, so the entry is re-set in `appStore.m_mapApps` (`delete` + `set`): "Não Steam" went from 60 to 32 tiles (28 duplicates; the Machine's Google Chrome, not a plugin shortcut, stays). A dynamic user collection ("Dísponíveis") keeps its own `m_setApps` and its `UpdateApps` skips invisible apps without removing them, so the app is deleted from that set too (never from a manually added list); `UpdateApps([overview], [])` puts it back. |
| Art on the remote tile | `SetCustomArtworkForApp(remoteAppid, …)` with the Remote Library's art: files in the Deck's `userdata/<account>/config/grid/<remote>…` and `BHasCustomImages()` true; 28 tiles, no error. Survival across a Steam restart not measured. |
| Icon on the remote tile | Empty `icon_data`. `GetIconURLForApp` uses `icon_data` and, for a shortcut with `icon_data === undefined`, calls `SteamClient.Apps.RequestIconDataForApp(appid)`; Steam drops it when the overview is replaced. The plugin requests the local shortcut's icon once, keeps the last one seen and copies it into the remote overview (memory). |
| Connection lost and back (Deck on a 4G hotspot, Machine at home, 2026-12-12) | The Deck's Steam dropped the Machine ("ping timeout") and reconnected through the relay ("indirect connection"). The next `StreamGame` ran `streaming_client` and the game played (audio), but the remote entry stayed `display_status` 11 and `m_runningAppIDs` was `[0]`: no running game, so neither "Retomar" nor the plugin (which waited for 4) could reach the stream, and the remote tile stayed visible next to the local one. `SetRunningApp(remote)` + `NavigateToRunningApp()` brought it back (`m_runningAppIDs` `[remote, 0]`). Since then the plugin counts the stream as up when the remote entry is 4 **or** the remote appid has a window, and points Steam's running game at a streamed remote appid that has a window when there has been no running game (or only its local twin) for 3 s, once per window, without changing the screen. A window already open when "Transmitir" is pressed (the dropped stream's) only counts after it has closed once. User test on the hotspot: data off mid-game, Steam ended the stream; "Transmitir" again reconnected to the game still running on the Machine and the plugin brought it on screen in 1 s. |

**Page that kept "Retomar" after a stream (#115, measured 2026-12-18, Steam client of 2026-12-16).** Heart of Darkness installed only on the Machine, streamed to the Deck from the local page and stopped with `TerminateApp`: `RunningApps` was `[]` and the remote entry back to 11, yet the page still showed "Retomar" + X. The play button is a class component (it has `ShowStreamingMenu` and `PerformAppAction`) whose `render` computes the action from `overview.selected_per_client_data`. Computed by hand at that moment, the action was already `Stream`. The page simply did not redraw:
- the local shortcut's overview is a plain `d9` object: `appStore.UpdateAppOverview` swaps in an observable one (`iva`) only when Steam's own update changes an observable field, and the remote state reaches the local overview only through the plugin;
- `Navigate` to the same route changed nothing; leaving the page and coming back did;
- the same page also kept "Instalar" after the Machine finished installing the game, until it was reopened.

`forceUpdate()` on that button instance showed "Transmitir de: steammachine" at once. The plugin now does that after every change it writes to the local overview, on the open page of that appid only, from a timer. With it, the same stream ended with "Transmitir" on the page.

## Stopping an AppImage emulator (#115, measured 2026-12-18)

DuckStation (AppImage, build 0.1-11609) left a SIGABRT core dump every time Steam stopped it, on both devices, with or without Remote Play (dumps from 2026-12-15 too). Its stderr showed `Received CTRL+C, attempting graceful shutdown` and, 10 ms later, `Aborting application.`: DuckStation's crash handler, not its second-signal path. The stack in `coredumpctl` ends inside that handler's own backtrace, so the first fault is not visible.

- **Timeline** (Heart of Darkness on the Machine, polling `/proc` every 5 ms during `TerminateApp`): DuckStation got the signal at .484; the AppImage's mount was gone from `/proc/mounts` at .490; `Aborting application.` at .495. The FUSE process is the AppImage runtime's own child, in its own session and reparented to Steam's reaper, so Steam reaches it as one of the game's processes, not through the wrapper.
- **Control:** one `SIGTERM` sent only to DuckStation, with the mount alive: it closed in 0.2 s, no core dump, and wrote `savestates/SLUS-00696_resume.sav` (the card has `SaveStateOnExit = true`). With Steam's stop that file was never written.
- **What is lost:** DuckStation writes a memory card 5 s (emulated) after the game's last write, and once more on a clean exit. The file write itself is atomic (temporary file + rename, in DuckStation's source), so the card is not corrupted; a save made in the last seconds before "Sair do jogo" and the resume state are lost, and the wrapper then uploads the card without them.
- **Signals a plain game gets** (test shortcut whose game logged `sigwaitinfo`): `SIGINT` from `srt-launcher-service`; the wrapper also got `SIGTERM` ~100 ms later; the whole scope is killed ~1.7 s after.
- **Fixes tried on the Deck** (test shortcut, a copy of the HoD card in `/tmp`):
  | Start | Result |
  |---|---|
  | AppImage as on the card | crash, as on the Machine |
  | `APPIMAGE_EXTRACT_AND_RUN=1` | the runtime stays as DuckStation's parent, dies at the signal and takes DuckStation with it within 20 ms: no crash, no resume state |
  | extracted `AppRun` run directly (`APPIMAGE` set to the real file: DuckStation finds its portable data folder through it) | clean exit in 0.17 s, resume state written; costs 234 MB extracted and 2.2 s on the first start |
  | AppImage with `INT`, `TERM`, `HUP` ignored (`env --ignore-signal=INT,TERM,HUP`; `trap '' INT TERM HUP` before `exec` gives the same ignored mask, `SigIgn 0x4003`) | the FUSE process (libfuse installs its handlers only over the default action) kept the mount until Steam's kill; DuckStation closed in 0.18 s, resume state written, no core dump |
- So the card template ignores those signals before starting the AppImage. It is a card change, not a wrapper one: ignoring them for every game would leave a game without its own handlers running until Steam's kill.
- **Dead mounts.** With the signals ignored, the FUSE process of a classic AppImage (DuckStation, PCSX2) outlives the emulator until Steam's kill (it did not exit in the 1.4 s left), and the kill leaves a dead `/tmp/.mount_*` entry (`stat`: "Transport endpoint is not connected"). `fusermount -u` as the user removes it; the launch wrapper does that for dead `/tmp/.mount_*` FUSE mounts before each game (a live mount next to a dead one was left alone). Dolphin's runtime (sharun) unmounted by itself.

**Other emulators** (same day, Deck, each stopped with `TerminateApp` after 30–50 s, `/proc` polled every 2 ms; masks from `SigCgt`):

| Emulator (card) | Own INT/TERM handler | Stopped by Steam, as on the cards | With `trap '' INT TERM HUP` | On the cards |
|---|---|---|---|---|
| PCSX2 (Simpsons Hit & Run) | yes: graceful shutdown, a second signal forces it (same code base as DuckStation) | `Aborting application.`, SIGABRT core dump, like DuckStation | closed in 0.55 s, no core dump; FUSE kept until the kill (dead mount) | trap added |
| Dolphin (NSMB Wii, sharun AppImage) | yes: "A signal was received. A second signal will force Dolphin to stop." | closed in 0.13 s; its FUSE process exited at Steam's TERM 0.2 s after the INT (`FUSE loop exited with error: 15`). No crash, but only by that margin | closed in 0.14 s, mount kept until then, no dead mount | trap added |
| Cemu (Super Mario 3D World) | yes, but it is `_Exit(0)` (Cemu's source: "there's no clean exit pathway") | gone in ~50 ms, no core dump | the same, plus a dead mount | unchanged: nothing runs on exit |
| Xenia edge (NFS Carbon; the start script runs it without `exec`) | no: only SDL's, which SDL installs only over the default action | not closed by the signal: killed ~2 s later, no core dump | ignored the signal, killed at the same time | unchanged: the trap changes nothing |
| LAS-Recomp (Link's Awakening) | yes | gone in ~50 ms; runs extracted (`APPIMAGE_EXTRACT_AND_RUN`), no FUSE mount | not tried | unchanged |

Forza Horizon's card runs Pinyon Shift (a native binary), not its Xenia AppImage. Booting NFS Carbon in Xenia changed its save each time (pushed as `uploaded`, rev 2 and 3; the previous one is kept as a server backup).

## Playtime of shortcuts (measured 2026-12-13, SteamOS 3.9.8, Decky v3.3.1)

What `src/playtime.ts` and `src/playtime-model.ts` rely on. Deck: in-memory wraps and one test shortcut (`IP Teste PT`, `/usr/bin/sleep 75`), all removed at the end. Machine: read only, no game running.

| Call / situation | Result |
|---|---|
| `overview.minutes_playtime_forever` / `minutes_playtime_last_two_weeks` | **0** on every shortcut of the Deck (29 of the plugin's), also on games played for hours. `rt_last_time_played` is filled. |
| `await SteamClient.Apps.GetPlaytime(appid)` | Async. `{nPlaytimeForever: 4, nPlaytimeLastTwoWeeks: 4, rtLastTimePlayed: 1797109021}` for Captain Claw on the Deck (minutes, Unix seconds); 66 minutes on the Machine. Per device: each counts only what ran there. |
| Where the game page reads "TEMPO DE JOGO" / "ÚLTIMA SESSÃO" | **Not** `GetPlaytime` (wrapped with a log: no call while the page opened). From `appDetailsStore.GetAppDetails(appid)` → `nPlaytimeForever`, `rtLastTimePlayed` (observable: writing them changed the open page at once). |
| How `appDetailsStore` gets them | `RegisterForAppData` calls `SteamClient.Apps.RegisterForAppDetails(appid, this.AppDetailsChanged)` when the first user asks (`cRegistered` 0 → 1) and unregisters when the last one leaves (going to `/library/home` dropped it to 0). Every callback brings a **fresh plain object** (100 keys): a value written in the store is gone on the next page open. |
| Wrapping `RegisterForAppDetails` and changing `nPlaytimeForever` / `rtLastTimePlayed` in the callback | The page showed the changed values ("7,1 horas", "hoje"), and again on every later open. This is what the plugin does, for its own shortcuts only. |
| `entry.hAppDetails.unregister()` + `entry.hAppDetails = RegisterForAppDetails(appid, appDetailsStore.AppDetailsChanged)` on an open page | Steam answered at once and the open page changed (Captain Claw 4 → 70 minutes when another device's 66 arrived in the cloud, and back to 4 when its key was removed, ~2 s each). The plugin does this when the sum changes and at unload. |
| A shortcut running (test shortcut, 75 s) | `GetPlaytime` went 0 → 1 minute after 60 s, while running; no details callback then. At exit: lifetime `bRunning: false` and, in the same millisecond, a details callback with the new count. So a closed game's count is final at once. |
| Plugins of the Machine (PlayCount, SteamGridDB) | `GetPlaytime` and `RegisterForAppDetails` still `[native code]` there: neither wraps them. |
| Sharing | Same storage as the Remote Play signal (above): key `insertplay-playtime.<clientid>`, 29 games = 2.9 KB. Per Steam account, like the counts themselves. |

| Remote Play stream (user test, 2026-12-13: Alan Wake 2, ~20 min from the Machine to the Deck) | Only the host counts: the Machine went 757 → 778 minutes and republished at the close. On the Deck the local shortcut (`2637164141`) stayed at 0 minutes and never played, and the Machine's remote appid (`2250852920`) got `rtLastTimePlayed` but 0 minutes. The Deck's page showed 778 (0 + 778): no double count. The remote appid is not a plugin shortcut, so the plugin ignores it. |


## Platform badge (issue #108, measured 2026-12-13, SteamOS 3.9.8, Decky v3.3.1)

| What | Result |
|---|---|
| Executable of a shortcut in the app overview | Not there: `appStore.GetAppOverviewByAppID` of a PS5 Remote Play shortcut made by Asobi has no exe field (`app_type` 1073741824, `canonicalAppType` 1). |
| `SteamClient.Apps.RegisterForAppDetails(appid, cb)` for every shortcut | 36 shortcuts in parallel on the Deck: 42 ms. `strShortcutExe` is the quoted path, e.g. `"/home/deck/.local/share/Steam/steamapps/common/Asobi/asobideck"`; the 2 Asobi shortcuts found. The plugin reads it only for the selected shortcut that is not its own, once per appid (`shortcutExe` in `src/steam.ts`). |
| Steam's own game | `app_type` 1 in the overview (384 on the Deck). Tools (4), demos, soundtracks (8192…) get no badge. |
| Size on the TV | The Steam Machine at 3840×2160 runs Big Picture at `devicePixelRatio` 3.36: the 20 px badge keeps the same size relative to the cover as on the Deck, so one set of heights serves both. |
| Focus | The selected cover has `.gpfocuswithin`, as for the compatibility badge; the existing observer (`class` attribute changes, one pass per frame) moves the badge with the focus. Measured with trusted key presses over CDP (`Input.dispatchKeyEvent` on the Big Picture tab), which also switch Steam's button hints to the keyboard until the next gamepad input. |
