# InsertPlay card format

An InsertPlay card is an SD card (or USB drive) with a game and a small manifest at its root. When the card is mounted, the plugin reads the manifest, creates or updates a non-Steam shortcut for the game, applies the artwork and, if enabled, starts the game. The plugin never writes these files: cards are prepared by hand, starting from [`card-template/`](../card-template/). A tool to build cards from the plugin is tracked in [#19](https://github.com/insert-play/insertplay/issues/19).

## Layout

Every card uses the same layout at its root. Only what InsertPlay and RetroAchievements use is fixed; the emulator's and the game's own folders are up to you.

```
<card root>/
├── steam-shortcut.json        manifest, with the "game" block on emulator cards (required)
├── shortcut-identity.json     card guid (required)
├── insertplay-start.sh        launch script; the card root is the script's own folder
├── insertplay-guid-guard.sh   guid check, sourced by the launch script
├── steam-artwork/             icon.png, capsule.png, horizontal.png, hero.png, logo.png (optional)
├── insertplay/decky/InsertPlay.zip   the plugin itself, for installing and updating (optional)
├── libraryfolder.vdf, steamapps/, lost+found/   created by Steam's "Format" and by ext4: keep them
└── …                          the emulator and the game (e.g. duckstation/, game.cue, game.bin)
```

The plugin looks for cards in `/run/media/*` and `/run/media/*/*` every second. `steam-shortcut.json` and `shortcut-identity.json` are read from the card root first and then from `insertplay/`, the layout of older cards; new cards keep them at the root.

## `steam-shortcut.json`

```json
{
  "schemaVersion": 1,
  "shortcut": {
    "appName": "My Game",
    "launch": {
      "exe": "/bin/bash",
      "args": "\"{SD_ROOT}/insertplay-start.sh\"",
      "startDir": "{SD_ROOT}"
    },
    "artwork": {
      "icon": "steam-artwork/icon.png",
      "capsule": "steam-artwork/capsule.png",
      "horizontal": "steam-artwork/horizontal.png",
      "hero": "steam-artwork/hero.png",
      "logo": "steam-artwork/logo.png"
    }
  }
}
```

| Field | Required | Meaning |
|---|---|---|
| `shortcut.appName` | yes | Name of the shortcut in the Steam library. |
| `shortcut.launch.exe` | yes | Executable of the shortcut. Use `/bin/bash` with the script in `args`: the script then needs no exec bit, which exFAT cards can't store. |
| `shortcut.launch.args` | no | Launch options. The plugin appends ` --guid <guid>` to them. |
| `shortcut.launch.startDir` | no | Working directory. Defaults to the card root. |
| `shortcut.artwork.<kind>` | no | Artwork path, relative to the card root or absolute. Kinds: `icon`, `capsule`, `horizontal`, `hero`, `logo`. |

- `{SD_ROOT}` is replaced by the card mount point in `exe`, `args`, `startDir` and the artwork paths. The mount point depends on the card label and the device, so always use it instead of a fixed path.
- Keys are case-insensitive (`appName` and `AppName` both work).
- A missing or unreadable artwork falls back to `steam-artwork/<kind>.png`; without it, Steam's default stays.
- Steam keeps only the path of a shortcut icon, so the plugin copies `icon` to the device (`~/homebrew/data/InsertPlay/icons/`). The icon stays visible after the card is removed. An icon the user picked in Steam is never replaced.

### `game`

Optional block, at the top level next to `shortcut`, that says which game and emulator the card holds. The plugin uses it for RetroAchievements (see the [README](../README.md#achievements-retroachievements)); a card without it works as before.

```json
{
  "schemaVersion": 1,
  "shortcut": { "...": "..." },
  "game": {
    "platform": "ps2",
    "emulator": "pcsx2",
    "retroAchievements": { "gameId": 5613 },
    "deckCompatibility": "approved",
    "machineCompatibility": "approved"
  }
}
```

| Field | Meaning |
|---|---|
| `game.platform` | Where the game comes from, shown as the platform badge on the selected cover. Known values: `gog`, `windows`, `epic`, `gc`, `wii`, `wiiu`, `switch`, `switch2`, `ps1`, `ps2`, `ps3`, `ps5`, `xbox360`, `xboxone` (table in `src/platform-model.ts`). A recompilation or a wrapper gives the **original** platform (Longshot → `switch2`, SpeedBreaker → `xbox360`). Lowercase letters, digits, `-` and `_`; another value is accepted but shows no badge. |
| `game.emulator` | `duckstation`, `pcsx2`, `dolphin`, `cemu`, … Same format. |
| `game.retroAchievements.gameId` | The game's ID on retroachievements.org: the number in `retroachievements.org/game/<id>`. A JSON integer greater than 0 (not a string). Only cards with it show achievements. |
| `game.retroAchievements.subsetGameIds` | Optional list of the game's RA subsets, e.g. `[38093]` for New Super Mario Bros. Wii's "[Subset - Multiplayer]". Each one is shown in Steam as one more achievement set, after the base game, in this order and named after the subset ("Multiplayer"). Same format as `gameId`; up to 10. Ignored without `gameId`. |
| `game.deckCompatibility` | Compatibility on Steam Deck: `unknown`, `playable` or `approved`. Missing or invalid becomes `unknown`. |
| `game.machineCompatibility` | Compatibility on Steam Machine: the same three values and fallback. |

- Keys are case-insensitive, as in `shortcut`.
- Compatibility is additive in schema v1. In this release it is consumed only for shortcuts from the [remote library](remote-library.md): Steam Deck uses `deckCompatibility` and Steam Machine uses `machineCompatibility`. A physical-card-only shortcut is unchanged. A physical card with the same GUID as a remote game uses the remote shortcut metadata already on the device.
- An invalid value is ignored without refusing the card: the shortcut still works, only that field is missing (`rpc current_cards` shows the block as the plugin read it).
- For a game with subsets, `gameId` is the main game's ID and the subsets go in `subsetGameIds`. A subset is its own RA game whose page shows "Subset" in the title and whose `ParentGameID` is the main game; RA has no list from a game to its subsets, so they have to be named here. Whether the emulator unlocks a subset's achievements depends on the emulator and the subset type, not on the plugin.

#### RetroAchievements checklist for a new card

Every card (SD card or remote library folder) whose emulator supports RetroAchievements should come ready for it:

1. **Log the emulator in** with the user's account, so the token travels with the card. Where each one keeps it:
   - DuckStation: `duckstation/settings.ini`, section `[Cheevos]`;
   - PCSX2: `PCSX2/inis/secrets.ini`;
   - Dolphin: `dolphin/User/Config/RetroAchievements.ini` (`Username`, `ApiToken`). The token is written only when Dolphin closes after a successful login, and the login needs Dolphin's window: start it once without `-b -e`.
2. **Take the game ID from the emulator's log**, not from the title. The emulator hashes the disc and prints the game it found:
   - PCSX2 `PCSX2/logs/emulog.txt`: `Achievements: Identified game: 2782 "God of War"`;
   - Dolphin `User/Logs/dolphin.log` (with `RetroAchievements = True` in `User/Config/Logger.ini`): `Identified game: 95 "New Super Mario Bros. Wii"`.

   A card named "God of War II" turned out to hold God of War 1 this way.
3. **Put the ID in `game.retroAchievements.gameId`.** Without it, the plugin shows no achievements even when the emulator unlocks them. If the game has subsets on RA (titles `<game> [Subset - …]`), add their IDs to `subsetGameIds`.
4. The token is a credential: it goes into the card and the library on purpose, so a fresh install is already logged in. Keep the library server private (token, LAN only).

### `saves`

Optional block, at the top level, that says where the game keeps its save, for save sync through the remote library ([remote-library.md](remote-library.md#saves)). A card without it still syncs when the plugin can infer the strategy.

```json
"saves": { "strategy": "proton-default", "exclude": ["Documents/My Games/DiRT2/hardwaresettings"] }
```

| Field | Meaning |
|---|---|
| `saves.strategy` | One of the strategies below. |
| `saves.paths` | Save files or folders, relative to the card root. Replaces the strategy's default folders. |
| `saves.exclude` | Files or folders that never sync, relative to the save folders: per-device settings and caches kept next to the save. Added to the strategy's default exclusions. |

| Strategy | Default folders | Default exclusions | Measured on |
|---|---|---|---|
| `proton-default` | `prefix/pfx/drive_c/users/steamuser` | `Temp`, `AppData/Local/Temp`, `AppData/Local/Microsoft`, `AppData/LocalLow/Microsoft`, `AppData/Roaming/Microsoft`, `AppData/Local/D3DSCache`, `AppData/Local/NVIDIA`, `AppData/Local/AMD` | DiRT 2, Alan Wake 2 |
| `custom-path` | none: `paths` is required | none | Captain Claw (`game/CLAW.USR`) |
| `duckstation` | `duckstation/memcards` | none | Test Drive 6 |
| `pcsx2` | `pcsx2/PCSX2/memcards` | none | God of War II (`paths: ["PCSX2/memcards"]`) |
| `cemu` | `cemu/portable/mlc01/usr/save/00050000` | none (`usr/save/system` and `mlc01/sys` stay out by the default folder) | Super Mario 3D World |
| `dolphin` | `dolphin/User/GC` and `dolphin/User/Wii/title/00010000/*/data` | none (the Wii system titles `00000001` and `content/` stay out) | New Super Mario Bros. Wii |

- Keys are case-insensitive. An unknown strategy, or `custom-path` without `paths`, makes the game sync nothing and the plugin shows an error notification; the game still opens.
- `paths` and `exclude` may use `*` in one segment (as in the Dolphin default). Absolute paths and `..` are refused.
- A card going into the remote library should not carry a save in its game files (Captain Claw's `game/CLAW.USR` was removed from the library copy for this): every install would bring it. Save sync copes anyway (on a device's first sync the server's save wins), but a fresh install then starts from that old save until the first sync.
- Settings and caches that differ per device (resolution, renderer) belong in `exclude`, or they travel with the save: DiRT 2 keeps `hardwaresettings/` next to its saves, Alan Wake 2 keeps `cache/`, `renderer.ini` and `eos.log` next to its slots.

## `shortcut-identity.json`

```json
{ "guid": "3f2b8c1e-5d4a-4f7b-9c2e-8a1d6e0b7c45" }
```

The guid ties the card to its shortcut: the same card inserted again, even on another slot or under another label, reuses the same shortcut. **Every card needs its own guid.** Never copy one between cards, and replace the all-zero guid of the template. To generate one:

- Linux: `uuidgen`
- Windows (PowerShell): `[guid]::NewGuid()`

Without a valid `shortcut-identity.json`, the card is refused and the panel shows the reason.

## Launch script

The plugin starts the shortcut as `exe args --guid <guid>`. The template's [`insertplay-start.sh`](../card-template/insertplay-start.sh) lives at the card root and takes the card root from its own folder (`SD_ROOT`). Then:

1. **Guid check.** It sources [`insertplay-guid-guard.sh`](../card-template/insertplay-guid-guard.sh), which compares `--guid` with the card's `shortcut-identity.json` and refuses to start if they differ. Without it, a shortcut left in the library could start whatever game is on the card currently inserted. Keep it, and keep the guard file the same on every card.
2. **Game.** It runs an emulator AppImage on the card with the game's disc image, and points the emulator's data folder (settings, BIOS, memory cards, saves) to the card, so everything travels with it. Edit `EMULATOR`, `GAME` and the data-folder variable for your emulator:

| Emulator | How | Data folder |
|---|---|---|
| DuckStation | an empty `portable.txt` next to the AppImage (the script recreates it if a copy lost it); current releases ignore `XDG_DATA_HOME` | `duckstation/` |
| PCSX2 | `-portable` argument | `PCSX2/` next to the AppImage (e.g. `pcsx2/PCSX2/`) |
| Cemu | a `portable/` folder next to the AppImage; game with `-g`, fullscreen with `-f` | `cemu/portable/` |

Keep paths in the emulator's settings relative to its data folder, so the card works under any mount point.

- **PCSX2 and OpenGL:** use PCSX2 2.8 or later. With 2.6.3 under gamescope, the OpenGL renderer kept the window's initial 640×480 size and the picture filled only the bottom-left quarter of the screen until the renderer was switched ([#32](https://github.com/insert-play/insertplay/issues/32)). To update, replace the AppImage and keep the data folder; savestates from an older version may not load, memory cards are unaffected.
- **Remote Play:** Steam streams a game's window only when its overlay runs inside the game ([#115](https://github.com/insert-play/insertplay/issues/115)). Without it, the other device gets sound and a black screen. Two things in a start script keep it out: pointing `XDG_DATA_HOME` at the card hides the overlay's Vulkan layer (`~/.local/share/vulkan/implicit_layer.d`), and AppImages built with sharun (the "anylinux" builds, e.g. Dolphin's) drop `LD_PRELOAD`. For Remote Library games the plugin's launch wrapper fixes both: it sets `SHARUN_ALLOW_LD_PRELOAD=1` and appends the user's data folder to `XDG_DATA_DIRS`. A card that is not in the library has no wrapper: set the same two variables in its start script.
- **Closing an AppImage emulator ([#115](https://github.com/insert-play/insertplay/issues/115)):** Steam's "Sair do jogo" signals every process of the game, including the AppImage's FUSE process, which unmounts the AppImage within milliseconds. DuckStation, still closing, then crashes (SIGABRT, core dump) before it writes a memory card save from its last 5 s or its resume state. The template's `trap '' INT TERM HUP` before `exec` fixes it: the FUSE process inherits the ignored signals and keeps the mount, and DuckStation installs its own handlers, so it still gets them and closes in about 0.2 s. PCSX2 crashes the same way and the line fixes it too; Dolphin closes just before its mount goes away and gets the line as well. Leave it out for Cemu (its handler is `_Exit(0)`) and Xenia (no handler of its own: Steam kills it either way); measure any other emulator before copying it. Details in [steam-api-notes.md](steam-api-notes.md#stopping-an-appimage-emulator-115-measured-2026-12-18). A FUSE process that outlived the emulator is killed by Steam and leaves a dead `/tmp/.mount_*`; the launch wrapper unmounts those before the next game.
- **DuckStation's first start:** without settings, DuckStation opens its setup wizard instead of the game. Put a minimal `duckstation/settings.ini` on the card (and the BIOS in `duckstation/bios/`):

  ```ini
  [Main]
  SetupWizardIncomplete = false
  NoDesktopFile = true
  ConfirmPowerOff = false
  [AutoUpdater]
  CheckAtStartup = false
  ```

  `NoDesktopFile` keeps the AppImage from writing a `.desktop` file to the device. Measured with DuckStation v0.1-12442 on the Test Drive 6 card (2026-11-13).
- **Several discs:** write a `.m3u` with one disc file name per line (e.g. `disc1.cue`, `disc2.cue`) and point `GAME` to it. The emulator then swaps discs by itself. DuckStation names a per-game memory card after the `.m3u` file, so name it like the existing card (e.g. `Heart of Darkness (USA).m3u` for `Heart of Darkness (USA)_1.mcd`).
- **`.cue` files:** the `FILE` line must name the `.bin` next to it. A `.bin` renamed after the `.cue` was written (e.g. to `game.bin`) needs the line fixed.
- **A Windows game:** replace the game block with Proton, the Steam Linux Runtime and a Wine prefix on the card:

```bash
GAME="$SD_ROOT/game/Game.exe"
PREFIX="$SD_ROOT/prefix"
export STEAM_COMPAT_DATA_PATH="$PREFIX"
export STEAM_COMPAT_CLIENT_INSTALL_PATH="$HOME/.local/share/Steam"
export STEAM_RUNTIME_PREFER_HOST_LIBRARIES=0
mkdir -p "$PREFIX"
cd "$(dirname "$GAME")"
exec "$SD_ROOT/runtime/SteamLinuxRuntime_4/_v2-entry-point" -- "$SD_ROOT/proton/proton" run "$GAME"
```

A Windows game card has no `game` block.

## Migrating an older card

Cards made for the legacy InsertPlay (the C# CLI) work with the plugin as they are, but carry leftovers. To bring one to the layout above:

1. Back up, off the card, the files you change.
2. If `steam-shortcut.json` or `shortcut-identity.json` is still in `insertplay/`, move it to the card root, keeping the guid. The new guard reads the identity only at the root. Put `insertplay-start.sh` at the root too, with `launch.args` pointing to `{SD_ROOT}/insertplay-start.sh`.
3. In `steam-shortcut.json`: fix `appName`, add the `game` block and drop `shortcut.visibility` and `shortcut.launchVerification` (the plugin ignores them).
4. Replace `insertplay-start.sh` and `insertplay-guid-guard.sh` with the template's, keeping the card's own game block. The old script found the card root by looking for `autorun.sh`.
5. Remove and insert the card again. The plugin reads the manifest when the card is inserted: that updates the shortcut's name and launch options and the GameID. "Atualizar agora" (section Conquistas, category Geral) only reloads the GameID and the achievements, not the shortcut.
6. Test that the game starts from its shortcut, then delete the leftovers: `autorun.sh`, `install-shortcut.sh`, `sd-monitor.sh`, `insertplay.sh`, `insertplay.update.lock`, `delay-suspend.sh`, `assets/`, a `pulse/` folder (written by the old script) and everything in `insertplay/` **except `insertplay/decky/`**.

## Plugin package on the card

A card can carry the plugin itself at `insertplay/decky/InsertPlay.zip`. Decky installs it with "Install Plugin from ZIP File", and the plugin panel offers to update from it (see the [README](../README.md)). To put it there, either:

- copy `InsertPlay.zip` from a [release](https://github.com/insert-play/insertplay/releases) to `insertplay/decky/`; or
- with the card inserted in a device that has the plugin, use **Gravar plugin vX no cartão** ("write plugin vX to the card") in the **Plugin** section (category **Geral**).

## Filesystem

- Any filesystem SteamOS mounts works for InsertPlay cards.
- **Portable saves** (Steam games installed on the card, see the README) need **ext4**, the format Steam's "Format" option uses. On exFAT/NTFS that option is disabled.
