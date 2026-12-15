"""Plugin RPC layer. The only module that imports `decky`; the logic lives in
py_modules/insertplay_decky and is tested without the Deck."""
import asyncio
import base64
import functools
import os
import sys
import time

import decky

sys.path.append(os.path.join(os.path.dirname(__file__), "py_modules"))

from insertplay_decky import cards, icons, plugin_package, prefixes  # noqa: E402
from insertplay_decky import retroachievements as ra  # noqa: E402
from insertplay_decky import remote_library  # noqa: E402
from insertplay_decky import vpn  # noqa: E402
from insertplay_decky.saves import client as saves_http  # noqa: E402
from insertplay_decky.saves import install as saves_install  # noqa: E402
from insertplay_decky.saves import launch as saves_launch  # noqa: E402
from insertplay_decky.saves import sync as saves_sync  # noqa: E402
from insertplay_decky.manifest import GUID_RE, CardError, load_card, read_guid  # noqa: E402
from insertplay_decky.store import EventLog, Registry, Settings, SteamSaveSelections  # noqa: E402

POLL_SECONDS = 1.0
SAVES_RETRY_FIRST_SECONDS = 60.0
SAVES_RETRY_SECONDS = 300.0
READY_TIMEOUT_SECONDS = 15.0


def guarded(fallback):
    """An exception in an RPC becomes an empty response + a log line, never a stuck plugin.

    Every RPC waits for `_main` to finish the first scan: Decky serves RPCs in
    parallel with `_main`, and before that `mounted` and the registry don't exist. Answering
    "no card" or "empty registry" in that window made the frontend hide the card
    that was present or create a duplicate shortcut (PR #2 review)."""

    def wrap(method):
        @functools.wraps(method)
        async def inner(self, *args, **kwargs):
            try:
                await self._wait_ready()
                return await method(self, *args, **kwargs)
            except Exception as exc:
                decky.logger.exception("InsertPlay: %s failed", method.__name__)
                try:
                    self.log.add("error", f"{method.__name__}: {type(exc).__name__}: {exc}")
                except Exception:
                    pass
                return fallback()

        return inner

    return wrap


def _describe(card: dict, wrap=None) -> dict:
    """Detected card + parsed manifest. A read error goes in the payload instead of
    breaking detection: the panel has to show *why* the card is unusable.

    `wrap(guid, root, exe, options)`: the save sync wrapper for a card whose guid is in the
    remote library (#63); the card stays as it is, only the shortcut's options change."""
    out = {"mount": card["mount"], "label": card["label"], "error": None}
    try:
        out.update(load_card(card["mount"]))
    except CardError as exc:
        out["error"] = str(exc)
    if wrap and not out["error"] and out.get("guid") and out.get("exe"):
        wrapped = wrap(out["guid"], card["mount"], out["exe"], out.get("launchOptions") or "")
        if wrapped:
            out["exe"], out["launchOptions"] = wrapped
    return out


def _on_mounted_card(mounted: dict, path: str) -> str:
    """Real path of `path`, as long as it is inside a mounted card. RPCs that
    read or write files must not become arbitrary disk access."""
    real = os.path.realpath(path)
    if not any(real == root or real.startswith(root.rstrip(os.sep) + os.sep) for root in mounted):
        raise PermissionError(f"{path} is not on a mounted InsertPlay card")
    return real


def _steam_card(mount: str, libraries: list) -> tuple:
    """Real mount point of a card with a Steam library, and its libraries.
    The portable saves RPCs write to the card and to the SSD `compatdata`: the card has
    to be truly mounted media, and every library has to be inside it."""
    card = cards.library_card(mount, cards.default_media_roots())
    real = os.path.realpath(mount)
    if not card or card["mount"] != real:
        raise PermissionError(f"{mount} is not a mounted card")
    libs = [os.path.realpath(lib) for lib in libraries]
    if any(not (lib == real or lib.startswith(real + os.sep)) for lib in libs):
        raise PermissionError(f"a library is not on {mount}")
    return real, libs


def _home() -> str:
    return getattr(decky, "DECKY_USER_HOME", None) or os.path.expanduser("~")


def _steam_root() -> str:
    return os.path.join(_home(), ".local", "share", "Steam")


class Plugin:
    # class attribute: exists before `_main` runs, when RPCs already arrive
    ready = False

    async def _wait_ready(self):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + READY_TIMEOUT_SECONDS
        while not self.ready:
            if loop.time() > deadline:
                raise TimeoutError("initial card scan did not finish")
            await asyncio.sleep(0.1)

    def _setup(self):
        settings_dir = decky.DECKY_PLUGIN_SETTINGS_DIR
        self.registry = Registry(os.path.join(settings_dir, "registry.json"))
        self.settings = Settings(os.path.join(settings_dir, "settings.json"))
        self.steam_saves = SteamSaveSelections(os.path.join(settings_dir, "steam_saves.json"))
        self.log = EventLog(os.path.join(decky.DECKY_PLUGIN_RUNTIME_DIR, "events.jsonl"))
        self.ra_credentials = ra.Credentials(os.path.join(settings_dir, "ra_credentials.json"))
        self.ra_cache = ra.Cache(os.path.join(decky.DECKY_PLUGIN_RUNTIME_DIR, "ra-cache"))
        self.mounted = {}
        self.watcher = None
        self.loop = None
        self.remote = remote_library.RemoteLibrary(
            games_root=os.path.join(_home(), "Games", "InsertPlay"),
            data_dir=os.path.join(decky.DECKY_PLUGIN_RUNTIME_DIR, "library"),
            config_path=os.path.join(settings_dir, "remote_library.json"),
            log=self._remote_log,
            on_change=self._remote_emit,
            on_forget=lambda gid: saves_sync.forget_state(self.saves_paths, gid),
        )
        self.saves_paths = saves_sync.Paths(os.path.join(_home(), ".local", "share", "insertplay"))
        self.tailscale = vpn.Tailscale(_home())
        self.remote.proxy = self.tailscale.proxy()
        self.saves_wrapper = None
        self.remote.wrap_launch = self._wrap_launch

    # ---- save sync (#63)

    def _wrap_launch(self, guid: str, root: str, exe: str, options: str):
        """Launch line with the save sync wrapper, for remote library games (installed or
        on a card with the same guid). Without the wrapper installed: the line as it is."""
        if not self.saves_wrapper or not self.remote.knows(guid):
            return None
        return saves_launch.wrap(exe, options, guid, os.path.realpath(root), self.saves_wrapper)

    def _saves_setup(self) -> None:
        """Wrapper and module in ~/.local/share/insertplay, and the config the wrapper reads."""
        try:
            if saves_install.install(self.saves_paths.home):
                decky.logger.info("InsertPlay: save sync wrapper installed")
            self.saves_wrapper = saves_install.wrapper_path(self.saves_paths.home)
        except Exception:
            decky.logger.exception("InsertPlay: save sync wrapper not installed")
            self.saves_wrapper = None
        self._saves_config()
        self._saves_hints()

    def _saves_hints(self) -> None:
        """The index's `saves` block of each library game, for the wrapper: a block fixed on
        the server reaches games installed before the fix."""
        try:
            saves_sync.write_hints(self.saves_paths, self.remote.saves_blocks())
        except Exception:
            decky.logger.exception("InsertPlay: save sync hints not written")

    def _saves_config(self) -> None:
        try:
            cfg = self.remote.config.load()
            settings = self.settings.all()
            saves_sync.write_config(
                self.saves_paths,
                cfg["url"],
                cfg["token"],
                settings["savesSync"],
                settings["savesBackup"],
                steam_root=_steam_root(),
                steam_keys=[f"steam-{appid}" for appid in self.steam_saves.selected()],
                proxy=self.tailscale.proxy(),
            )
        except Exception:
            decky.logger.exception("InsertPlay: save sync config not written")

    def _saves_root(self, guid: str):
        """Where the game is now: a mounted card with this guid wins over the install."""
        for card in self.mounted.values():
            try:
                if read_guid(card["mount"]) == guid:
                    return os.path.realpath(card["mount"])
            except CardError:
                continue
        return self.remote.installed_root(guid)

    def _steam_saves_root(self, key: str):
        appid = saves_sync.steam_appid(key)
        if appid is None:
            return None
        return saves_sync.steam_profile_root(_steam_root(), appid)

    def _steam_saves_migrate(self, key: str, root: str) -> dict:
        lock = saves_sync.Lock(self.saves_paths, key, 10)
        if not lock.acquire():
            return {"key": key, "op": "pull", "result": "busy", "message": "the game or portable save sync is running"}
        try:
            return saves_sync.Sync(self.saves_paths, key, root).pull()
        finally:
            lock.release()


    def _saves_log(self, record: dict) -> None:
        quiet = ("unchanged", "empty", "disabled", "busy")
        if record.get("result") not in quiet:
            message = f"{record.get('key')}: {record.get('op')} {record.get('result')}"
            if record.get("message"):
                message += f" ({record['message']})"
            self.log.add("saves", message)

    def _remote_log(self, message: str) -> None:
        """Called from the download thread too. Messages never carry the token."""
        decky.logger.info("InsertPlay: remote: %s", message)
        try:
            self.log.add("remote", message)
        except Exception:
            pass

    def _remote_emit(self, progress: dict) -> None:
        loop = self.loop
        if loop is not None and not loop.is_closed():
            asyncio.run_coroutine_threadsafe(decky.emit("remote_state", progress), loop)

    async def _main(self):
        self._setup()
        # The first snapshot is the initial state, not an insertion: the frontend reads it
        # with current_cards() and reconciles without auto-launch. So restarting
        # plugin_loader with the card inserted doesn't start the game by itself.
        self.mounted = {c["real"]: c for c in await asyncio.to_thread(cards.find_cards, cards.default_media_roots())}
        self.loop = asyncio.get_running_loop()
        # downloads that were running or queued when the plugin stopped resume here; a
        # failure here must not keep the card RPCs waiting for `ready`
        try:
            await asyncio.to_thread(self.remote.start)
        except Exception:
            decky.logger.exception("InsertPlay: remote library did not start")
        await asyncio.to_thread(self._saves_setup)
        # a Tailscale installed by an older version gets this version's unit (#111)
        try:
            if await asyncio.to_thread(self.tailscale.refresh_unit):
                decky.logger.info("InsertPlay: Tailscale unit updated")
        except Exception:
            decky.logger.exception("InsertPlay: Tailscale unit not updated")
        self.ready = True
        self.watcher = asyncio.get_event_loop().create_task(self._watch())
        self.saves_retrier = asyncio.get_event_loop().create_task(self._saves_retry_loop())
        decky.logger.info("InsertPlay: started with %d card(s)", len(self.mounted))

    async def _unload(self):
        # `remote.stop()` runs right here, not through `asyncio.to_thread`: measured on the
        # Deck (#59), during Decky's unload the `await` of a `to_thread` never resumes even
        # with the thread already finished, so the plugin hung until Decky's SIGKILL at 5 s.
        # `stop()` is bounded (UNLOAD_WAIT_SECONDS) and the loop has nothing else to do now.
        if self.watcher:
            self.watcher.cancel()
        if getattr(self, "saves_retrier", None):
            self.saves_retrier.cancel()
        remote = getattr(self, "remote", None)
        if remote is not None:
            remote.stop()

    async def _saves_retry_loop(self):
        """Pending uploads (server was down) go out a minute after load, then every 5 min."""
        await asyncio.sleep(SAVES_RETRY_FIRST_SECONDS)
        while True:
            try:
                await asyncio.to_thread(self._saves_retry)
            except asyncio.CancelledError:
                raise
            except Exception:
                decky.logger.exception("InsertPlay: save upload retry failed")
            await asyncio.sleep(SAVES_RETRY_SECONDS)

    def _saves_retry(self) -> list:
        out = []
        steam_keys = set(saves_sync.load_config(self.saves_paths)["steamKeys"])
        for key in saves_sync.pending_keys(self.saves_paths):
            appid = saves_sync.steam_appid(key)
            if appid is not None and key not in steam_keys:
                continue
            root = self._saves_root(key) if appid is None else self._steam_saves_root(key)
            if root is None:
                continue
            record = saves_sync.push(self.saves_paths, key, root, 0)
            self._saves_log(record)
            out.append(record)
        return out

    def _saves_overview(self) -> dict:
        out = {}
        for game in self.remote.games().get("games", []):
            gid = game["id"]
            state = saves_sync.load_state(self.saves_paths, gid)
            last = saves_sync.last_result(self.saves_paths, gid)
            if state or last:
                out[gid] = {"last": last, "pending": bool(state.get("pending")), "rev": state.get("lastRev")}
        return out

    async def _watch(self):
        while True:
            try:
                found = await asyncio.to_thread(cards.find_cards, cards.default_media_roots())
                current = {c["real"]: c for c in found}
                inserted, removed = cards.diff(self.mounted, current)
                self.mounted = current
                for card in removed:
                    self.log.add("removed", card["mount"])
                    await decky.emit("card_removed", {"mount": card["mount"], "label": card["label"]})
                for card in inserted:
                    payload = await asyncio.to_thread(_describe, card, self._wrap_launch)
                    self.log.add("inserted", f"{card['mount']}: {payload.get('appName') or payload['error']}")
                    await decky.emit("card_inserted", payload)
            except asyncio.CancelledError:
                raise
            except Exception:
                decky.logger.exception("InsertPlay: watcher iteration failed")
            await asyncio.sleep(POLL_SECONDS)

    # fallback None, not []: "don't know" must not look like "no card" (the frontend hides
    # the shortcuts of every card not in the list)
    @guarded(lambda: None)
    async def current_cards(self) -> list:
        return [await asyncio.to_thread(_describe, c, self._wrap_launch) for c in self.mounted.values()]

    @guarded(str)
    async def artwork_base64(self, path: str) -> str:
        """Only serves files from inside a mounted card — the RPC must not become
        an arbitrary disk read."""
        real = _on_mounted_card(self.mounted, path)
        if real in self.mounted:
            raise PermissionError(f"{path} is a card, not a file")
        with open(real, "rb") as f:
            return base64.b64encode(f.read()).decode("ascii")

    def _prune_icons(self, icons_dir: str, keep: set) -> None:
        """Cleanup is optional: an unreadable `shortcuts.vdf` only postpones it, never breaks the RPC."""
        try:
            used = icons.referenced_icons(_steam_root())
        except Exception as exc:
            decky.logger.warning("InsertPlay: icon cleanup skipped: %s", exc)
            return
        try:
            now = time.time()
            keep |= {
                os.path.join(icons_dir, name)
                for name in os.listdir(icons_dir)
                if now - os.path.getmtime(os.path.join(icons_dir, name)) < 300
            }
        except OSError:
            pass
        removed = icons.prune(icons_dir, used | keep)
        if removed:
            self.log.add("icon", f"removed unused: {', '.join(removed)}")

    def _library_icon(self, source: str, guid: str):
        """Real path of `source` if it is a regular file in the artwork cache of `guid`
        (`<runtime>/library/artwork/<guid>/`), else None. Another game's cache, a symlink
        or anything outside the cache is not accepted here."""
        folder = os.path.realpath(os.path.join(self.remote.artwork_dir, guid))
        real = os.path.realpath(source)
        if os.path.dirname(real) != folder or os.path.islink(source) or not os.path.isfile(real):
            return None
        return real

    # None = "don't know": the frontend leaves the icon alone
    @guarded(lambda: None)
    async def shortcut_icon(self, steamid: str, appid: int, guid: str, source: str) -> dict:
        """Copies the card's icon to the SSD and tells whether the frontend should apply it with
        `SetShortcutIcon` (issue #17). Never applied over an icon the user chose.

        `source` is a file on a mounted card, or the remote library's cached icon of the same
        guid (#45: the "Instalar" shortcut has its icon before the game is downloaded)."""
        if not GUID_RE.match(guid or ""):
            raise ValueError(f"invalid guid {guid!r}")
        guid = guid.lower()
        real = self._library_icon(source, guid)
        if real is None:
            real = _on_mounted_card(self.mounted, source)
            if real in self.mounted or not os.path.isfile(real):
                raise PermissionError(f"{source} is not a file on a card")
        icons_dir = os.path.join(decky.DECKY_PLUGIN_RUNTIME_DIR, "icons")
        # without shortcuts.vdf there's no telling whose the current icon is: raise, don't apply
        current = (await asyncio.to_thread(icons.shortcut_icons, icons.shortcuts_vdf(_steam_root(), steamid))).get(
            int(appid)
        )
        target = await asyncio.to_thread(icons.target_path, current, real, guid, icons_dir)
        apply = icons.plan(current, target, icons_dir)
        if apply:
            await asyncio.to_thread(icons.stage, real, target)
        await asyncio.to_thread(self._prune_icons, icons_dir, {target} if apply else set())
        return {"path": target, "apply": apply, "current": current}

    # None = "don't know": the frontend treats it as an InsertPlay card and notifies nothing
    @guarded(lambda: None)
    async def library_card(self, path: str) -> dict:
        """Card holding a Steam library, and whether it is an InsertPlay card (issue #10)."""
        return await asyncio.to_thread(cards.library_card, path, cards.default_media_roots())

    @guarded(lambda: None)
    async def package_status(self) -> dict:
        """Installed version and, per card, the version of the plugin package it carries."""
        installed = decky.DECKY_PLUGIN_VERSION
        out = []
        for card in self.mounted.values():
            status = await asyncio.to_thread(plugin_package.card_status, card["mount"], installed)
            out.append({"mount": card["mount"], "label": card["label"], **status})
        return {"installed": installed, "cards": out}

    @guarded(lambda: None)
    async def write_package_to_card(self, mount: str) -> dict:
        """Writes the installed plugin version to the card. Returns the written package's status."""
        real = _on_mounted_card(self.mounted, mount)
        if real not in self.mounted:
            raise PermissionError(f"{mount} is not the root of a mounted card")
        card_mount = self.mounted[real]["mount"]
        written = await asyncio.to_thread(plugin_package.write_card_package, decky.DECKY_PLUGIN_DIR, card_mount)
        self.log.add("package", f"{card_mount}: wrote plugin v{written['version']}")
        # build_zip_from_dir already left the result in the cache: this doesn't reread the zip
        return await asyncio.to_thread(plugin_package.card_status, card_mount, decky.DECKY_PLUGIN_VERSION)

    # None, not {}: a registry "empty" because of a failure would make the frontend create duplicate shortcuts
    async def _account_registry(self, steamid: str) -> tuple:
        account = str(icons.account_id(steamid))
        path = icons.shortcuts_vdf(_steam_root(), steamid)
        try:
            discovered = icons.plugin_shortcuts(path)
        except FileNotFoundError:
            discovered = {}
        records = self.registry.all(account)
        template = self.registry.template()

        # Migrate the old device-wide map to the account that owns its appids. A registry entry
        # for an appid found in the VDF is trustworthy; other accounts adopt one of their own
        # shortcuts with the same metadata but never reuse another account's appid.
        seed = dict(records)
        legacy = self.registry.legacy()
        for guid, shortcuts in discovered.items():
            base = legacy.get(guid) or template.get(guid)
            preferred = base.get("appid") if isinstance(base, dict) else None
            canonical = next((item for item in shortcuts if item["appid"] == preferred), None)
            canonical = canonical or shortcuts[0]
            current = seed.get(guid)
            if not isinstance(current, dict) or current.get("appid") not in {item["appid"] for item in shortcuts}:
                seed[guid] = {**(base or {}), **canonical}

        # Preserve a legacy map even when Steam has not flushed a brand-new shortcut to the
        # VDF yet. On version 2, entries that truly disappeared are left for the frontend's
        # existing shortcutExists check to replace.
        if not self.registry.has_account(account):
            if legacy and not discovered:
                seed.update(legacy)
            self.registry.seed(account, seed)
        elif seed != records:
            self.registry.seed(account, seed)
        return account, seed

    @guarded(lambda: None)
    async def registry_all(self, steamid: str) -> dict:
        await self._wait_ready()
        _, records = await self._account_registry(steamid)
        return records

    @guarded(list)
    async def registry_duplicates(self, steamid: str) -> list:
        await self._wait_ready()
        account, records = await self._account_registry(steamid)
        path = icons.shortcuts_vdf(_steam_root(), steamid)
        duplicates = await asyncio.to_thread(icons.duplicate_shortcuts, path, records)
        if duplicates:
            self.log.add("duplicate", f"{account}: {len(duplicates)} extra InsertPlay shortcut(s)")
        return duplicates

    @guarded(lambda: None)
    async def registry_put(self, steamid: str, guid: str, record: dict) -> dict:
        await self._wait_ready()
        account, _ = await self._account_registry(steamid)
        return self.registry.put(account, guid, record)

    @guarded(lambda: None)
    async def registry_forget(self, steamid: str, guid: str) -> None:
        await self._wait_ready()
        account, _ = await self._account_registry(steamid)
        self.registry.forget(account, guid)

    @guarded(dict)
    async def get_settings(self) -> dict:
        return self.settings.all()

    @guarded(dict)
    async def set_setting(self, key: str, value) -> dict:
        result = self.settings.set(key, value)
        if key in ("savesSync", "savesBackup"):
            await asyncio.to_thread(self._saves_config)
            self.log.add("saves", f"{key} = {value}")
        return result

    def _log_portable(self, mount: str, results: dict) -> None:
        quiet = ("ok", "none", "running")
        changed = {appid: r for appid, r in results.items() if r not in quiet}
        if changed:
            detail = ", ".join(f"{appid} {r}" for appid, r in sorted(changed.items()))
            self.log.add("portable", f"{os.path.basename(mount)}: {detail}")

    # None = "don't know": the panel keeps the toggle disabled
    @guarded(lambda: None)
    async def portable_status(self, mount: str) -> dict:
        real, _ = _steam_card(mount, [])
        return await asyncio.to_thread(prefixes.status, real)

    @guarded(lambda: None)
    async def portable_set(
        self, mount: str, mode: str, libraries: list, appids: list, running: list, elsewhere: list
    ) -> dict:
        """Portable saves mode for the whole card: "off", "userdata" or "prefix". Leaving
        a mode copies back to the SSD; with a card game open, nothing changes."""
        real, libs = _steam_card(mount, libraries)
        if mode != "off":
            status = await asyncio.to_thread(prefixes.status, real)
            if not status["fsOk"]:
                raise ValueError(status["reason"])
        results = await asyncio.to_thread(
            prefixes.set_mode, real, mode, libs, appids, running, elsewhere, _steam_root(), decky.DECKY_PLUGIN_VERSION,
            None, self.saves_paths.home
        )
        status = await asyncio.to_thread(prefixes.status, real)
        if status["mode"] == mode:
            self.log.add("portable", f"{os.path.basename(real)}: mode {mode}")
        self._log_portable(real, results)
        return {"status": status, "results": results}

    @guarded(lambda: None)
    async def portable_sync(self, mount: str, libraries: list, appids: list, running: list, elsewhere: list) -> dict:
        """One pass over a card. When off, does nothing (returns {})."""
        real, libs = _steam_card(mount, libraries)
        status = await asyncio.to_thread(prefixes.status, real)
        # Unwritable card (ext4 remounted read-only, for example) with the mode on: don't
        # link anything, or the game would keep its prefix or save somewhere it can't write.
        # When off, the pass goes ahead: it only copies from the card back to the SSD.
        if status["mode"] != "off" and not status["fsOk"]:
            return {}
        results = await asyncio.to_thread(
            prefixes.sync, real, libs, appids, running, elsewhere, _steam_root(), None, self.saves_paths.home
        )
        self._log_portable(real, results)
        return results

    @guarded(lambda: None)
    async def portable_unlink_dangling(self, running: list = ()) -> list:
        removed = await asyncio.to_thread(prefixes.unlink_dangling, _steam_root(), running, self.saves_paths.home)
        if removed:
            self.log.add("portable", f"unlinked (card absent): {', '.join(map(str, removed))}")
        return removed

    def _ra_user_agent(self) -> str:
        return f"InsertPlay/{getattr(decky, 'DECKY_PLUGIN_VERSION', 'dev')}"

    @guarded(lambda: None)
    async def ra_status(self) -> dict:
        """RetroAchievements login, without the key. `refused`: RA refused the saved key,
        the panel asks for a new login (issue #34)."""
        creds = self.ra_credentials.load()
        return {"user": creds["user"] if creds else None, "refused": self.ra_credentials.refused()}

    @guarded(lambda: {"user": None, "error": "failed"})
    async def ra_login(self, user: str, key: str) -> dict:
        """Saves only after the API accepts the key. Returns `{user, error}`; `error` is
        "invalid", "refused" or "network". Neither the key nor the URL go to the log."""
        try:
            user, key = ra.check_credentials(user, key)
            name = await asyncio.to_thread(ra.verify_login, user, key, self._ra_user_agent())
        except ra.RAError as exc:
            self.log.add("achievements", f"login {user!r} failed: {exc.code}")
            return {"user": None, "error": exc.code}
        self.ra_credentials.save(name, key)
        self.log.add("achievements", f"logged in as {name}")
        return {"user": name, "error": None}

    @guarded(lambda: None)
    async def ra_logout(self) -> dict:
        self.ra_credentials.clear()
        self.log.add("achievements", "logged out")
        return {"user": None}

    # None = nothing to show (not logged in, or no cache and the API failed): the frontend
    # keeps what it already shows
    @guarded(lambda: None)
    async def ra_game(self, game_id: int, refresh: bool = False) -> dict:
        """Progress of one game, already in Steam's format. Cache first; `refresh` goes to the
        API, and a failed fetch returns the cache marked `stale`."""
        if isinstance(game_id, bool) or not isinstance(game_id, int) or game_id <= 0:
            raise ValueError(f"invalid gameId {game_id!r}")
        creds = self.ra_credentials.load()
        if not creds:
            return None
        cached = await asyncio.to_thread(self.ra_cache.get, game_id, creds["user"])
        # a refused key is not retried: an open game page would make one refused request
        # per minute (issue #34). A new login clears it. Before the cache-only answer, so the
        # cache is `stale` while paused.
        if self.ra_credentials.refused():
            return {**cached, "stale": True} if cached else None
        if cached and not refresh:
            return {**cached, "stale": False}
        try:
            game = await asyncio.to_thread(
                ra.fetch_game, creds["user"], creds["key"], game_id, self._ra_user_agent()
            )
        except ra.RAError as exc:
            if self.ra_credentials.load() != creds:
                return None
            self.log.add("achievements", f"game {game_id}: fetch failed ({exc})")
            # "network" stays silent: the page keeps the cache
            if exc.code == "refused" and self.ra_credentials.mark_refused(creds):
                self.log.add("error", "RetroAchievements refused the key: fetches paused until a new login")
                await decky.emit("ra_refused")
            return {**cached, "stale": True} if cached else None
        # logout or another login while the request was in flight (PR #28 review): this
        # progress belongs to a session that is over, neither cached nor shown
        if self.ra_credentials.load() != creds:
            return None
        fresh = await asyncio.to_thread(self.ra_cache.put, game_id, creds["user"], game, time.time())
        # an open game page refetches every minute: only a change goes to the event log
        if not cached or (cached.get("unlocked"), cached.get("total")) != (game["unlocked"], game["total"]):
            self.log.add("achievements", f"{game['title'] or game_id}: {game['unlocked']}/{game['total']}")
        return {**fresh, "stale": False}

    # Remote library (docs/remote-library.md). Actions return {"ok": ...}; None = "don't know".

    @guarded(lambda: None)
    async def remote_get_config(self) -> dict:
        return await asyncio.to_thread(self.remote.get_config)

    @guarded(lambda: None)
    async def remote_set_config(self, url: str, token=None) -> dict:
        result = await asyncio.to_thread(self.remote.set_config, url, token)
        await asyncio.to_thread(self._saves_config)
        # another server: its index (and its saves blocks) replace the old one's
        await asyncio.to_thread(self._saves_hints)
        return result

    # Access from outside home (#111): the plugin's userspace Tailscale. None = "don't know".

    def _vpn_changed(self) -> None:
        """Installed or removed: the HTTP clients use the proxy only while it exists."""
        self.remote.proxy = self.tailscale.proxy()
        self._saves_config()

    def _vpn_status(self, probe: bool = False) -> dict:
        host = vpn.vpn_host(self.remote.config.load()["url"])
        return self.tailscale.status(host, bool(probe))

    @guarded(lambda: None)
    async def vpn_status(self, probe: bool = False) -> dict:
        return await asyncio.to_thread(self._vpn_status, probe)

    @guarded(lambda: None)
    async def vpn_install(self) -> dict:
        try:
            await asyncio.to_thread(self.tailscale.install)
        except Exception as exc:  # download, sha256, tar or systemctl: the panel shows why
            self.log.add("vpn", f"install failed: {exc}")
            detail = str(exc) if isinstance(exc, vpn.VpnError) else f"{type(exc).__name__}: {exc}"
            return {"ok": False, "message": f"Não foi possível instalar o Tailscale: {detail}"}
        finally:
            await asyncio.to_thread(self._vpn_changed)
        self.log.add("vpn", f"Tailscale {vpn.VERSION} installed")
        return {"ok": True, "status": await asyncio.to_thread(self._vpn_status)}

    @guarded(lambda: None)
    async def vpn_start(self) -> dict:
        try:
            await asyncio.to_thread(self.tailscale.start)
        except vpn.VpnError as exc:
            return {"ok": False, "message": f"Não foi possível iniciar o Tailscale: {exc}"}
        return {"ok": True, "status": await asyncio.to_thread(self._vpn_status)}

    @guarded(lambda: None)
    async def vpn_login(self) -> dict:
        try:
            await asyncio.to_thread(self.tailscale.login)
        except vpn.VpnError as exc:
            self.log.add("vpn", f"login failed: {exc}")
            return {"ok": False, "message": f"Não foi possível entrar no Tailscale: {exc}"}
        return {"ok": True, "status": await asyncio.to_thread(self._vpn_status)}

    @guarded(lambda: None)
    async def vpn_remove(self) -> dict:
        left = await asyncio.to_thread(self.tailscale.remove)
        await asyncio.to_thread(self._vpn_changed)
        self.log.add("vpn", "Tailscale removed" + (f"; left: {', '.join(left)}" if left else ""))
        return {"ok": not left, "left": left}

    @guarded(lambda: None)
    async def remote_refresh(self) -> dict:
        result = await asyncio.to_thread(self.remote.refresh)
        if isinstance(result, dict) and result.get("ok"):
            await asyncio.to_thread(self._saves_hints)
        return result

    @guarded(lambda: None)
    async def remote_games(self) -> dict:
        return await asyncio.to_thread(self.remote.games)

    @guarded(lambda: None)
    async def remote_install(self, game_id: str) -> dict:
        return await asyncio.to_thread(self.remote.install, game_id)

    @guarded(lambda: None)
    async def remote_pause(self, game_id: str) -> dict:
        return await asyncio.to_thread(self.remote.pause, game_id)

    @guarded(lambda: None)
    async def remote_resume(self, game_id: str) -> dict:
        return await asyncio.to_thread(self.remote.resume, game_id)

    @guarded(lambda: None)
    async def remote_cancel(self, game_id: str) -> dict:
        return await asyncio.to_thread(self.remote.cancel, game_id)

    @guarded(lambda: None)
    async def remote_uninstall(self, game_id: str) -> dict:
        return await asyncio.to_thread(self.remote.uninstall, game_id)

    @guarded(lambda: None)
    async def remote_progress(self) -> dict:
        return await asyncio.to_thread(self.remote.progress)

    @guarded(str)
    async def remote_artwork_base64(self, game_id: str, kind: str) -> str:
        return await asyncio.to_thread(self.remote.artwork_base64, game_id, kind)

    @guarded(lambda: None)
    async def steam_save_launch_options(self, appid: int, enabled: bool, options: str) -> str:
        """Inserts/removes the existing save wrapper from a native Steam launch string."""
        if isinstance(appid, bool) or not isinstance(appid, int) or not (0 < appid < 10**10):
            raise ValueError(f"invalid Steam appid {appid!r}")
        if not isinstance(enabled, bool) or not isinstance(options, str):
            raise ValueError("enabled and options have invalid types")
        if not self.saves_wrapper:
            raise RuntimeError("save wrapper is unavailable")
        key = f"steam-{appid}"
        root = self._steam_saves_root(key)
        changed = saves_launch.steam_wrap(options, key, root, self.saves_wrapper) if enabled else saves_launch.steam_unwrap(options, key, root, self.saves_wrapper)
        if changed is None:
            raise ValueError("cannot wrap this Steam save path safely")
        return changed

    # Save sync (#63, docs/remote-library.md#saves). None = "don't know".

    @guarded(lambda: None)
    async def saves_status(self, guid: str) -> dict:
        """Last sync result of one GUID or steam-<appid> key on this device."""
        if not saves_sync.KEY_RE.match(guid or ""):
            raise ValueError(f"invalid save key {guid!r}")
        key = guid.lower()
        state = await asyncio.to_thread(saves_sync.load_state, self.saves_paths, key)
        last = await asyncio.to_thread(saves_sync.last_result, self.saves_paths, key)
        out = {"guid": key, "last": last, "pending": bool(state.get("pending")), "rev": state.get("lastRev")}
        return {**out, "key": key} if saves_sync.steam_appid(key) is not None else out

    @guarded(lambda: None)
    async def saves_overview(self) -> dict:
        """`saves_status` of every remote library game, for the panel."""
        return await asyncio.to_thread(self._saves_overview)

    @guarded(lambda: None)
    async def saves_push(self, guid: str) -> dict:
        """Uploads a GUID library game or selected native Steam game if it changed."""
        if not saves_sync.KEY_RE.match(guid or ""):
            raise ValueError(f"invalid save key {guid!r}")
        key = guid.lower()
        if saves_sync.steam_appid(key) is not None:
            if key not in saves_sync.load_config(self.saves_paths)["steamKeys"]:
                return {"key": key, "op": "push", "result": "disabled"}
            root = self._steam_saves_root(key)
        else:
            if not self.remote.knows(key):
                return {"key": key, "op": "push", "result": "not_library"}
            root = self._saves_root(key)
        if root is None:
            return {"key": key, "op": "push", "result": "not_here"}
        record = await asyncio.to_thread(saves_sync.push, self.saves_paths, key, root, 0)
        self._saves_log(record)
        return record

    @guarded(lambda: None)
    async def steam_saves_list(self, steamid: str, appids: list = ()) -> dict:
        """Per-account view of the globally selected native Steam saves on the server."""
        installed = sorted({appid for appid in appids if isinstance(appid, int) and not isinstance(appid, bool) and 0 < appid < 10**10})
        if installed:
            cfg = self.remote.config.load()
            if cfg["url"] and cfg["token"]:
                client = saves_http.Client(cfg["url"], cfg["token"], saves_sync.device_name(), proxy=self.tailscale.proxy())
                enabled = []
                for appid in installed:
                    try:
                        selection = client.steam_selection(appid)
                        if selection is True:
                            enabled.append(appid)
                        elif selection is False:
                            enabled.append(-appid)
                    except saves_http.Offline:
                        enabled = None
                        break
                if enabled is not None:
                    for appid in installed:
                        selected_state = next((v > 0 for v in enabled if abs(v) == appid), None)
                        if selected_state is not None:
                            await asyncio.to_thread(self.steam_saves.set, steamid, appid, selected_state)
                    await asyncio.to_thread(self._saves_config)
        selected = await asyncio.to_thread(self.steam_saves.all, steamid)
        status = {}
        for appid in selected:
            key = f"steam-{appid}"
            state = await asyncio.to_thread(saves_sync.load_state, self.saves_paths, key)
            status[str(appid)] = {
                "last": await asyncio.to_thread(saves_sync.last_result, self.saves_paths, key),
                "pending": bool(state.get("pending")),
                "rev": state.get("lastRev"),
            }
        return {"selected": selected, "status": status}

    @guarded(lambda: None)
    async def steam_save_set(self, steamid: str, appid: int, enabled: bool) -> dict:
        """Changes one global opt-in. Enabling immediately performs this device's safe migration."""
        if isinstance(appid, bool) or not isinstance(appid, int) or not (0 < appid < 10**10):
            raise ValueError(f"invalid Steam appid {appid!r}")
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be boolean")
        cfg = self.remote.config.load()
        client = saves_http.Client(cfg["url"], cfg["token"], saves_sync.device_name(), proxy=self.tailscale.proxy())
        await asyncio.to_thread(client.put_steam_selection, appid, enabled)
        selected = await asyncio.to_thread(self.steam_saves.set, steamid, appid, enabled)
        await asyncio.to_thread(self._saves_config)
        key = f"steam-{appid}"
        record = None
        if enabled:
            root = self._steam_saves_root(key)
            record = await asyncio.to_thread(self._steam_saves_migrate, key, root)
            self._saves_log(record)
        self.log.add("saves", f"{key} steam sync = {enabled}")
        return {"selected": selected, "enabled": enabled, "key": key, "migration": record}

    @guarded(lambda: None)
    async def saves_retry_pending(self) -> list:
        """Retries pending uploads (server was down) now. Returns the results."""
        return await asyncio.to_thread(self._saves_retry)

    @guarded(lambda: None)
    async def log_add(self, kind: str, message: str) -> None:
        self.log.add(kind, message)

    @guarded(list)
    async def log_tail(self, count: int = 30) -> list:
        return self.log.tail(count)
