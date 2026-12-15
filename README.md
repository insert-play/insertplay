# InsertPlay

A [Decky Loader](https://decky.xyz/) plugin that turns SD cards into game cartridges on SteamOS (Steam Deck, Steam Machine).

![InsertPlay panel and a card game in the library](docs/images/insertplay.png)

- **Insert an InsertPlay card** and its game shows up in the Steam library with the card's own artwork and, depending on "Ao inserir", its page opens or the game starts. **Remove the card** and the shortcut is hidden.
- **SD card badge** on the covers of every game on the inserted card: InsertPlay shortcuts and Steam games installed in a library on the card.
- **Platform badge** on the selected cover: Steam for Steam's own games, and the platform of an InsertPlay game from its card's `game.platform` (GOG, Windows, Epic, GameCube, Wii, Wii U, Switch, Switch 2, PS1–PS3, PS5, Xbox 360, Xbox One). PS5 Remote Play shortcuts made by Asobi get the PS5 badge too; the shortcut itself is not touched. Icons and how to add a platform: [assets/platform-icons/](assets/platform-icons/README.md).
- **Steam games on a card**: a card with a Steam library and no InsertPlay manifest also gets a notification when inserted and removed and, if the card has exactly one game, the same "Ao inserir" action.
- **Portable saves**: Steam games installed on a card can keep their saves on the card, so they follow it to another device.
- **Library tabs**: Steam lists non-Steam shortcuts only in the "Não Steam" tab. The plugin's own games (cards and remote library) also show up in "Todos os jogos" and, while the card is inserted or the remote game is installed, in "Instalados" (Game Mode, `src/library-tabs.tsx`). Other shortcuts are left alone.
- **Playtime on every device**: the game page of a card or remote library game shows the playtime and last session of every device with the plugin on the same Steam account (3 h on the Deck + 4 h on the Machine = 7 h on both). Steam's own per-device counts are never changed; the plugin shares them through Steam's cloud config storage (`src/playtime.ts`).
- No Steam restart needed for any of this.

> The plugin UI is in Brazilian Portuguese for now. Translation is tracked in [#21](https://github.com/insert-play/insertplay/issues/21). This README gives each UI label in Portuguese with its meaning.

## Install

InsertPlay is not on the Decky store. You install it from a release or from a card, through Decky's developer options. Decky Loader itself must already be installed.

1. In Game Mode, press `…` → Decky icon → gear → **General**: turn on **Developer mode** (once).
2. Decky settings → **Developer**, then one of:
   - **Install Plugin from URL**: `https://github.com/insert-play/insertplay/releases/latest/download/InsertPlay.zip`; or
   - **Install Plugin from ZIP File** → **Browse**: pick `InsertPlay.zip`, downloaded from the [releases](https://github.com/insert-play/insertplay/releases) or carried by a card. On a card it is in `insertplay/decky/`. In the file picker, press **↑** until `/`, then go to `run` → `media` → `deck` → `<card label>` → `insertplay` → `decky`.
3. Accept the third-party plugin warning and confirm.

InsertPlay shows up in the Decky menu (Quick Access). Its panel shows the inserted cards and the remote library downloads in progress, and one button per category: **Cartões**, **Biblioteca Remota** and **Geral**. Each opens a full-screen page with the category's settings, with the categories in a sidebar; B goes back.

A script on the card that installs Decky and the plugin in one step is tracked in [#20](https://github.com/insert-play/insertplay/issues/20).

## Update from a card

A card can carry the plugin at `insertplay/decky/InsertPlay.zip`. The **Plugin** section (category **Geral**) shows the installed version and, for each inserted card, the version it carries:

| The card has | Button | What happens |
|---|---|---|
| a newer version | Atualizar plugin para vX (update plugin) | Decky asks for confirmation and replaces the plugin with the card's version. |
| the same version | Reinstalar plugin do cartão (reinstall) | Same as above, same version. |
| an older version or an invalid zip | Atualizar cartão para vX (update card) | Asks for confirmation and writes the installed version to the card. |
| no package | Gravar plugin vX no cartão (write to card) | Writes the installed version to the card. |

Inserting a card with a newer version shows a notification. The plugin never updates itself. The link between cards and shortcuts (`~/homebrew/settings/InsertPlay`) survives updates. If you had hidden or reordered InsertPlay in Decky's list, that goes back to the default, as with a store update.

## Make a card

Cards are prepared by hand for now: a manifest, a guid and a launch script at the card root. See **[docs/card-format.md](docs/card-format.md)** and start from [`card-template/`](card-template/). The plugin never writes the manifest or the guid; a card without `shortcut-identity.json` is refused with a message in the panel.

## Settings

Category **Cartões**:

- **Ao inserir** (on insert): what inserting a card does with its game. Applies to InsertPlay cards and to cards with exactly one Steam game; with another game already running it only notifies.
  - **Nenhum** (none): only the "available" notification.
  - **Abrir página do jogo** (open the game's page): the notification and the game's page in the library.
  - **Abrir jogo** (open the game): starts the game. The default, and what the old "Iniciar ao inserir" toggle did when on; a setting saved with the toggle off becomes "Nenhum".

Category **Biblioteca Remota**:

- **Sincronizar saves** (sync saves, off by default): keeps the latest save of each remote library game on the server, so the same game continues on another device. Also for a card with the same game (same guid). See [Save sync](#save-sync-remote-library).
- **Guardar backup dos saves** (keep save backups, on by default): the save replaced on the server is kept as a backup, up to 50 MB per game.
- **Acesso de fora de casa** (access from outside home): installs the plugin's own Tailscale (userspace, no root), logs in with a link or QR code, shows whether the server is reached directly or through a relay, and removes it. With the server address set to its VPN one (`http://100.x.y.z:8080/`), saves and library downloads work from anywhere. See [docs/remote-library.md](docs/remote-library.md#access-from-outside-home).

Category **Geral**:

- **Ocultar ao remover o cartão** (hide when the card is removed): hides the shortcut while its card is out.
- **Mostrar plataforma do jogo** (show the game's platform, on by default): the platform badge on the selected cover.
- **Eventos** (events): what the plugin did recently. The same log is in `~/homebrew/data/InsertPlay/events.jsonl`.

## Portable saves (Steam games on a card)

In Game Mode, Steam keeps the Proton prefix (where many games save) on the internal drive, even for a game installed on a card. A game without Steam Cloud, or with Cloud broken on SteamOS, leaves its save on the device. **Portable saves** move that data to the card and, while the card is inserted, link the internal drive to it with a symlink.

The **Save portátil** section (category **Cartões**) has one choice per card with Steam games. It applies to every game on the card and only shows up while such a card is inserted:

| Mode | Moved to the card | Stays on the device |
|---|---|---|
| **Desligado** (off, default) | nothing | everything |
| **Saves** | `pfx/drive_c/users/steamuser` (Documents, AppData, Saved Games), in `.insertplay/users/<appid>/` | the rest of the prefix, with `steamuser` turned into a link |
| **Prefixo completo** (full prefix) | the whole `compatdata/<appid>`, in `.insertplay/prefixes/<appid>` | just the link |

- **Use "Saves".** Proton copies ~115 MB of DLLs into the prefix **on every launch**. With the full prefix on a slow card, such as an old SDHC at 0.4 MB/s, each launch took minutes. In "Saves" mode that copy stays on the internal drive.
  - "Saves" doesn't carry what the game writes to the Windows registry (`user.reg`), which is rare for saves. In exchange, graphics settings kept in the registry stay per device. Measured with Bully: the Deck's saves loaded on the Steam Machine, and the resolution stayed each device's own (800p on the Deck, 4K on the Machine). A game that keeps its settings in `Documents` or `AppData` takes them along.
  - "Prefixo completo" carries the registry, but is only usable on a fast card (A1/A2).
- **The choice is stored on the card** (`.insertplay/portable-saves.json`). On another device with the plugin, the links are recreated on insert without choosing again.
- **A game that never ran on that device**, in "Saves" mode: the plugin creates just the path down to `users/` with the link. Proton builds the rest around it, and the save is there on the first launch.
- **The card must be ext4** (Steam's "Format"). On exFAT/NTFS the choice is disabled.
- **Launch options with `STEAM_COMPAT_DATA_PATH` or `WINEPREFIX`** make Proton use another prefix and ignore the link. The plugin warns with a notification but doesn't remove them. They are stored per device: remove them on each one.
- **More than one candidate for the same game** (internal drive, card, the copy a move leaves in `steamapps/compatdata`): the one with the most recent user files wins. A folder with no user files (just created by Steam) never beats one with a save.
  - The others become backups and are never deleted: on the internal drive, `<path>.insertplay-backup-<date>`; on the card, `.insertplay/backups/`.
  - If the loser had a save, a notification says so.
- **Running game**: the plugin leaves it alone. The pass runs every 30 s and on every library change, before the "Ao inserir" action.
- **Leaving a mode** (turning it off, or switching modes) copies what is on the card back to the internal drive. The card's copy stays.
- **Game moved off the card**: the link becomes a copy on the internal drive.
- **Game uninstalled**: only the link goes away.
- **Card removed**: the broken link is deleted on the next pass.
- **A device with a plugin older than 0.5.0** ignores `.insertplay` and uses its own prefix. After updating, the most-recent rule applies.
- **Out of scope**: the shader cache (`shadercache/<appid>`), which stays on the device, and InsertPlay cards (non-Steam shortcuts), whose launch script already keeps the prefix on the card.

## Achievements (RetroAchievements)

A card whose manifest declares the game's [RetroAchievements](https://retroachievements.org) ID (`game.retroAchievements.gameId`, see [docs/card-format.md](docs/card-format.md#game)) shows its achievements in Steam's own screens: the **Conquistas** section of the game page and the achievements page (with Steam's achievement sets, since the Steam client of November 2026).

- **The plugin only shows progress.** Unlocking stays with the emulator (PCSX2, DuckStation and Dolphin have RetroAchievements built in and show their own pop-up during the game). Log in to RetroAchievements in each emulator on your own: the plugin never reads or writes the emulators' credentials.
- **Login**: section **Conquistas** (category **Geral**), with your RetroAchievements user and **Web API Key** (retroachievements.org → Settings → Keys). **Abrir página da chave** (open the key page) opens that page in Steam's own browser, also in Game Mode: copy the key there, go back to the **Geral** page and paste it. A Web API key, not your password: it can only read the API, and you can regenerate it without touching your password or the emulators' login. The key is used only to read the API and is stored in `~/homebrew/settings/InsertPlay/ra_credentials.json`, readable only by your user. It never goes to a log.
- **When it updates**: when you open the game page or its achievement list (at most once a minute per game, also from the Steam menu with the game running), on card insertion, at Steam startup (from the cache), when the card's game closes, and with **Atualizar agora** (update now).
- **Offline**: the last fetch of each game is cached in `~/homebrew/data/InsertPlay/ra-cache/`. The page of a removed card keeps showing it. Badge images come from `media.retroachievements.org` and need the network. No internet, or RetroAchievements down, raises no warning: the pages keep the cache.
- **Key refused** (HTTP 401/403, e.g. the key was regenerated on the site): one toast per session, and the **Conquistas** section asks for a new login. Until then the plugin stops calling the API and the pages keep the cache. A new login, or **Sair**, clears it.
- Hardcore and softcore unlocks both count.
- **Subsets** (a separate RetroAchievements game with a `ParentGameID`, like "[Subset - Multiplayer]") are shown as more achievement sets after the base game when the card lists them in `game.retroAchievements.subsetGameIds`.

## How it works

- `main.py` + `py_modules/insertplay_decky/` (Python backend):
  - scans `/run/media/*` and `/run/media/*/*` every second;
  - reads `steam-shortcut.json` and `shortcut-identity.json` without writing to the card;
  - tells the frontend with `card_inserted` and `card_removed`;
  - copies the shortcut icon to the device (`~/homebrew/data/InsertPlay/icons/`): Steam stores only the path, and an icon on the card would vanish with the card (#17).
- `src/` (frontend, runs inside Steam):
  - creates or updates the shortcut with `SteamClient.Apps.*`;
  - applies the artwork and the icon (never replacing an icon picked by the user), hides and shows the shortcut, and starts the game;
  - draws the SD card, compatibility and platform badges on library covers (`src/steam-badges.tsx`, depends on Steam's DOM; platforms in `src/platform-model.ts`);
  - shows RetroAchievements progress in Steam's achievement screens (`src/achievements.ts`, patches Steam's internal stores);
  - adds its shortcuts to the "Todos os jogos" and "Instalados" library tabs (`src/library-tabs.tsx`, wraps the `/library` render; Steam's stores are not modified);
  - adds the other devices' playtime to its games' pages (`src/playtime.ts`, wraps `SteamClient.Apps.RegisterForAppDetails`; Steam's counts are not modified).
- Registry `guid → appid` in `~/homebrew/settings/InsertPlay/registry.json`.

The plugin relies on undocumented Steam client APIs (`SteamClient.*`); the calls in use and how they were measured are in [docs/steam-api-notes.md](docs/steam-api-notes.md). A Steam update can break them.

Installing games from a home server ("Biblioteca Remota", the remote library) is a proof of concept on the home network: the panel takes the server address and token and lists its games; each one gets a shortcut that shows "Instalar", the download progress and then "Jogar" in Steam's own game page. The server layout, index format and backend RPCs are specified in [docs/remote-library.md](docs/remote-library.md).

## Save sync (remote library)

With **Sincronizar saves** on, each remote library game launches through a small wrapper (`~/.local/share/insertplay/bin/insertplay-run`) that downloads the newest save from the server before the game and uploads it when the game closes. If both devices changed the save, the newest one wins and the other goes to the server's backups. With the server down, the game opens with the local save after a few seconds and the upload happens later. A notification says what happened (save downloaded, sent, server down).

Where each game keeps its save comes from the `saves` block of its card ([docs/card-format.md](docs/card-format.md#saves)): emulator memory cards, a file in the game folder, or the Wine prefix. A card without the block still syncs when the plugin can tell the strategy; otherwise a notification says the game has no sync. The server side, the algorithm and the files on the device are in [docs/remote-library.md](docs/remote-library.md#saves).

Native Steam games in a mounted library can be enabled one at a time in the same panel. They are off by default, because most should keep using Steam Cloud. A selected game's Proton `steamuser` profile uses the same server algorithm and launch wrapper under the key `steam-<appid>`; Steam Cloud's separate `userdata/.../remote` folder is not included. Enabling performs the first upload/download immediately. It can coexist with **Save portátil**: the shared `flock` prevents a remote save transfer and a card migration from changing the same profile at once.

Where each non-Steam game keeps its save comes from the `saves` block of its card ([docs/card-format.md](docs/card-format.md#saves)): emulator memory cards, a file in the game folder, or the Wine prefix. A card without the block still syncs when the plugin can tell the strategy; otherwise a notification says the game has no sync. The server side, the algorithm and the files on the device are in [docs/remote-library.md](docs/remote-library.md#saves).

## Known limitations

- The shortcut registry is per device, but shortcuts are per Steam account: with two accounts on one device, a card can get a shortcut in each ([#8](https://github.com/insert-play/insertplay/issues/8)).
- Steam's home screen doesn't refresh when a card is inserted or removed ([#5](https://github.com/insert-play/insertplay/issues/5)).
- Steam sometimes doesn't read the games of a freshly mounted card ([#15](https://github.com/insert-play/insertplay/issues/15)).

## Development

See [docs/development.md](docs/development.md).

## License

[BSD-3-Clause](LICENSE). Parts are adapted from [decky-nonsteam-sync](https://github.com/JoseArkadio/decky-nonsteam-sync); see [NOTICE](NOTICE).
