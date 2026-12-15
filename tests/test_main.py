"""main.py RPCs with a fake `decky` module: waiting for the first scan and the
fallbacks that must not look "empty"."""
import asyncio
import importlib
import json
import logging
import os
import sys
import types

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")


@pytest.fixture
def main(tmp_path, monkeypatch):
    fake = types.ModuleType("decky")
    fake.DECKY_PLUGIN_SETTINGS_DIR = str(tmp_path / "settings")
    fake.DECKY_PLUGIN_RUNTIME_DIR = str(tmp_path / "data")
    fake.DECKY_USER_HOME = str(tmp_path / "home")
    fake.logger = logging.getLogger("fake-decky")

    async def emit(*args):
        pass

    fake.emit = emit
    monkeypatch.setitem(sys.modules, "decky", fake)
    monkeypatch.syspath_prepend(ROOT)
    sys.modules.pop("main", None)
    module = importlib.import_module("main")
    # no real scan of /run/media during the test
    monkeypatch.setattr(module.cards, "default_media_roots", lambda: [str(tmp_path / "media")])
    yield module
    sys.modules.pop("main", None)


def test_rpc_waits_for_the_initial_scan(main):
    async def scenario():
        plugin = main.Plugin()
        early = asyncio.create_task(plugin.current_cards())
        await asyncio.sleep(0.2)
        assert not early.done()  # without a scan, doesn't answer "no card"
        await plugin._main()
        result = await early
        await plugin._unload()
        return result

    assert asyncio.run(scenario()) == []


def test_unknown_state_is_none_not_empty(main, monkeypatch):
    monkeypatch.setattr(main, "READY_TIMEOUT_SECONDS", 0.2)

    async def scenario():
        plugin = main.Plugin()  # _main never runs
        return (
            await plugin.current_cards(),
            await plugin.registry_all("76561198068701803"),
            await plugin.registry_put("76561198068701803", "g", {}),
        )

    assert asyncio.run(scenario()) == (None, None, None)


def test_registry_round_trip_after_ready(main):
    async def scenario():
        plugin = main.Plugin()
        await plugin._main()
        steamid = "76561198068701803"
        await plugin.registry_put(steamid, "g", {"appid": 7})
        result = await plugin.registry_all(steamid)
        await plugin._unload()
        return result

    assert asyncio.run(scenario())["g"]["appid"] == 7


def test_account_registry_migrates_legacy_appid_from_the_own_vdf(main, tmp_path, monkeypatch):
    guid = "0f8fad5b-d9cb-469f-a165-70867728950e"
    registry_path = tmp_path / "settings" / "registry.json"
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text(
        json.dumps({guid: {"appid": 3000000001, "appName": "Game", "raGameId": 42}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        main.icons,
        "plugin_shortcuts",
        lambda path: {guid: [{"appid": 3000000000, "appName": "Game"}, {"appid": 3000000001, "appName": "Game"}]},
    )

    async def scenario():
        plugin = main.Plugin()
        await plugin._main()
        records = await plugin.registry_all("76561198068701803")
        stored = json.loads(registry_path.read_text(encoding="utf-8"))
        await plugin._unload()
        return records, stored

    records, stored = asyncio.run(scenario())
    assert records[guid] == {"appid": 3000000001, "appName": "Game", "raGameId": 42}
    assert stored["version"] == 2
    assert stored["accounts"]["108436075"][guid] == records[guid]


def test_account_registry_adopts_own_shortcut_without_reusing_other_account_appid(main, monkeypatch):
    guid = "0f8fad5b-d9cb-469f-a165-70867728950e"
    monkeypatch.setattr(
        main.icons,
        "plugin_shortcuts",
        lambda path: {guid: [{"appid": 3000000010, "appName": "Game"}]},
    )

    async def scenario():
        plugin = main.Plugin()
        await plugin._main()
        plugin.registry.seed("108436075", {guid: {"appid": 3000000001, "appName": "Game", "raGameId": 42}})
        records = await plugin.registry_all("76561198345355298")
        all_accounts = plugin.registry._data()["accounts"]
        await plugin._unload()
        return records, all_accounts

    records, accounts = asyncio.run(scenario())
    assert records[guid] == {"appid": 3000000010, "appName": "Game", "raGameId": 42}
    assert accounts["108436075"][guid]["appid"] == 3000000001
    assert accounts["385089570"][guid]["appid"] == 3000000010


def _plugin_dir(root, version):
    plugin = root / "installed" / "InsertPlay"
    (plugin / "dist").mkdir(parents=True)
    (plugin / "plugin.json").write_text('{"name": "InsertPlay", "flags": []}', encoding="utf-8")
    (plugin / "package.json").write_text('{"version": "%s"}' % version, encoding="utf-8")
    (plugin / "main.py").write_text("", encoding="utf-8")
    (plugin / "dist" / "index.js").write_text("", encoding="utf-8")
    return plugin


def test_write_package_to_card_and_status(main, tmp_path):
    main.decky.DECKY_PLUGIN_DIR = str(_plugin_dir(tmp_path, "0.2.0"))
    main.decky.DECKY_PLUGIN_VERSION = "0.2.0"
    card = tmp_path / "media" / "SD1"
    card.mkdir(parents=True)
    (card / "steam-shortcut.json").write_text("{}", encoding="utf-8")

    async def scenario():
        plugin = main.Plugin()
        await plugin._main()
        before = await plugin.package_status()
        written = await plugin.write_package_to_card(str(card))
        after = await plugin.package_status()
        outside = await plugin.write_package_to_card(str(tmp_path))
        inside = await plugin.write_package_to_card(str(card / "insertplay"))
        await plugin._unload()
        return before, written, after, outside, inside

    before, written, after, outside, inside = asyncio.run(scenario())
    assert before["installed"] == "0.2.0"
    assert [c["relation"] for c in before["cards"]] == ["missing"]
    assert written["relation"] == "same" and written["version"] == "0.2.0"
    assert after["cards"][0]["zipPath"].endswith(os.path.join("insertplay", "decky", "InsertPlay.zip"))
    # outside a card, or in a subfolder of it, is refused (fallback None)
    assert outside is None and inside is None


def test_portable_rpcs_refuse_paths_outside_mounted_media(main, tmp_path):
    async def scenario():
        plugin = main.Plugin()
        await plugin._main()
        args = (str(tmp_path / "home" / "deck"), "userdata", [], [1], [], [])
        result = await plugin.portable_set(*args), await plugin.portable_status(args[0])
        await plugin._unload()
        return result

    assert asyncio.run(scenario()) == (None, None)


@pytest.mark.skipif(os.name != "posix", reason="symlink")
def test_portable_enable_then_disable_round_trip(main, tmp_path, monkeypatch):
    mount = tmp_path / "media" / "deck" / "Bully"
    (mount / "steamapps").mkdir(parents=True)
    ssd = tmp_path / "home" / ".local" / "share" / "Steam" / "steamapps" / "compatdata" / "12200"
    (ssd / "pfx" / "drive_c" / "users" / "steamuser").mkdir(parents=True)
    (ssd / "pfx" / "drive_c" / "users" / "steamuser" / "save.dat").write_text("level 3", encoding="utf-8")
    main.decky.DECKY_USER_HOME = str(tmp_path / "home")
    main.decky.DECKY_PLUGIN_VERSION = "0.5.0"
    real = os.path.realpath(mount)
    monkeypatch.setattr(main.cards, "library_card", lambda path, roots: {"mount": real} if os.path.realpath(path) == real else None)
    # `status()` reads `_mount_entry`; replacing only `fs_type` made the test depend on where
    # the host's tmp_path is mounted (tmpfs, overlayfs)
    monkeypatch.setattr(main.prefixes, "_mount_entry", lambda m, mounts_file="/proc/mounts": ("ext4", ("rw",)))
    monkeypatch.setattr(main.prefixes, "LIVE_APPIDS", lambda: set())

    async def scenario():
        plugin = main.Plugin()
        await plugin._main()
        on = await plugin.portable_set(str(mount), "prefix", [str(mount)], [12200], [], [])
        linked = os.path.islink(ssd)
        off = await plugin.portable_set(str(mount), "off", [str(mount)], [12200], [], [])
        await plugin._unload()
        return on, linked, off

    on, linked, off = asyncio.run(scenario())
    assert on["results"] == {12200: "migrated"} and on["status"]["mode"] == "prefix"
    assert linked
    assert off["results"] == {12200: "restored"} and off["status"]["mode"] == "off"
    assert (ssd / "pfx" / "drive_c" / "users" / "steamuser" / "save.dat").read_text(encoding="utf-8") == "level 3"
    assert (mount / ".insertplay" / "prefixes" / "12200" / "pfx").is_dir()  # card intact



@pytest.mark.skipif(os.name != "posix", reason="symlink")
def test_portable_sync_does_not_activate_on_a_read_only_card(main, tmp_path, monkeypatch):
    mount = tmp_path / "media" / "deck" / "Bully"
    (mount / "steamapps").mkdir(parents=True)
    ssd = tmp_path / "home" / ".local" / "share" / "Steam" / "steamapps" / "compatdata" / "12200"
    (ssd / "pfx" / "drive_c" / "users" / "steamuser").mkdir(parents=True)
    (ssd / "pfx" / "drive_c" / "users" / "steamuser" / "save.dat").write_text("level 3", encoding="utf-8")
    main.decky.DECKY_USER_HOME = str(tmp_path / "home")
    main.decky.DECKY_PLUGIN_VERSION = "0.5.0"
    real = os.path.realpath(mount)
    monkeypatch.setattr(main.cards, "library_card", lambda path, roots: {"mount": real} if os.path.realpath(path) == real else None)
    monkeypatch.setattr(main.prefixes, "LIVE_APPIDS", lambda: set())
    main.prefixes._write_mode(real, "userdata", "0.5.0")  # turned on on another device
    monkeypatch.setattr(main.prefixes, "_mount_entry", lambda m, mounts_file="/proc/mounts": ("ext4", ("rw", "emergency_ro")))

    async def scenario():
        plugin = main.Plugin()
        await plugin._main()
        result = await plugin.portable_sync(str(mount), [str(mount)], [12200], [], [])
        await plugin._unload()
        return result

    assert asyncio.run(scenario()) == {}
    assert not (ssd / "pfx" / "drive_c" / "users" / "steamuser").is_symlink()


def test_shortcut_icon_copies_to_ssd_and_respects_user_icons(main, tmp_path):
    from test_icons import GUID, vdf

    main.decky.DECKY_USER_HOME = str(tmp_path / "home")
    card = tmp_path / "media" / "SD1"
    (card / "steam-artwork").mkdir(parents=True)
    (card / "steam-shortcut.json").write_text("{}", encoding="utf-8")
    source = card / "steam-artwork" / "icon.png"
    source.write_bytes(b"png")
    userdata = tmp_path / "home" / ".local" / "share" / "Steam" / "userdata"
    config = userdata / "108436075" / "config"
    other = userdata / "385089570" / "config"
    config.mkdir(parents=True)
    other.mkdir(parents=True)
    steamid, appid = "76561198068701803", 2483608115
    icons_dir = tmp_path / "data" / "icons"

    def set_icon(folder, path):
        (folder / "shortcuts.vdf").write_bytes(vdf([(appid, path)]))

    async def call(path=source, guid=GUID):
        return await plugin.shortcut_icon(steamid, appid, guid, str(path))

    plugin = main.Plugin()

    async def scenario():
        await plugin._main()
        steps = {"no_vdf": await call()}  # without the file, there's no telling whose icon it is
        set_icon(config, "")
        set_icon(other, "")
        steps["first"] = await call()
        set_icon(config, steps["first"]["path"])
        set_icon(other, steps["first"]["path"])  # the other account uses this version too
        steps["again"] = await call()
        source.write_bytes(b"new png")
        steps["changed"] = await call()
        # Steam hasn't written the new one yet: the old one stays on disk
        steps["files_before_steam"] = sorted(os.listdir(icons_dir))
        set_icon(config, steps["changed"]["path"])
        await call()
        steps["files_other_account"] = sorted(os.listdir(icons_dir))
        set_icon(other, "/grid/user_icon.png")
        await call()
        steps["files_after"] = sorted(os.listdir(icons_dir))
        set_icon(config, "/grid/user_icon.png")
        steps["user"] = await call()
        steps["outside"] = await call(path=tmp_path / "home" / "x.png")
        steps["bad_guid"] = await call(guid="../../etc")
        await plugin._unload()
        return steps

    steps = asyncio.run(scenario())
    first, changed = steps["first"], steps["changed"]
    name = lambda r: os.path.basename(r["path"])  # noqa: E731
    assert steps["no_vdf"] is None
    assert first["apply"] is True and first["current"] == ""
    assert os.path.dirname(first["path"]) == str(icons_dir)
    assert steps["again"]["apply"] is False and steps["again"]["path"] == first["path"]
    assert changed["apply"] is True and changed["path"] != first["path"]
    assert steps["files_before_steam"] == sorted([name(first), name(changed)])
    assert steps["files_other_account"] == sorted([name(first), name(changed)])
    assert steps["files_after"] == sorted([name(first), name(changed)])  # recent staged copy waits for Steam to update VDF
    assert steps["user"]["apply"] is False and steps["user"]["current"] == "/grid/user_icon.png"
    assert steps["outside"] is None and steps["bad_guid"] is None


RA_KEY = "AbCdEf0123456789AbCdEf0123456789"


def _ra_plugin(main):
    plugin = main.Plugin()
    asyncio.run(plugin._main())
    return plugin


def test_ra_login_saves_only_when_the_api_accepts(main, monkeypatch, caplog):
    plugin = _ra_plugin(main)
    calls = []

    def verify(user, key, agent):
        calls.append(user)
        if user == "Bad":
            raise main.ra.RAError("refused", "HTTP 401")
        return "Someone"

    monkeypatch.setattr(main.ra, "verify_login", verify)
    assert asyncio.run(plugin.ra_login("Bad", RA_KEY)) == {"user": None, "error": "refused"}
    assert asyncio.run(plugin.ra_status()) == {"user": None, "refused": False}
    assert asyncio.run(plugin.ra_login("x", "short")) == {"user": None, "error": "invalid"}
    assert calls == ["Bad"]  # the bad format never reached the API
    assert asyncio.run(plugin.ra_login("someone", RA_KEY)) == {"user": "Someone", "error": None}
    assert asyncio.run(plugin.ra_status()) == {"user": "Someone", "refused": False}
    # the key never goes to the event log or the Python log
    events = json.dumps(asyncio.run(plugin.log_tail(50)))
    assert RA_KEY not in events and RA_KEY not in caplog.text
    asyncio.run(plugin.ra_logout())
    assert asyncio.run(plugin.ra_status()) == {"user": None, "refused": False}
    asyncio.run(plugin._unload())


def test_ra_game_uses_the_cache_and_falls_back_to_it(main, monkeypatch):
    plugin = _ra_plugin(main)
    assert asyncio.run(plugin.ra_game(5613)) is None  # not logged in
    plugin.ra_credentials.save("Someone", RA_KEY)
    fetched = []

    def fetch(user, key, game_id, agent):
        fetched.append(game_id)
        if len(fetched) > 1:
            raise main.ra.RAError("network", "offline")
        return {"gameId": game_id, "title": "NFSU2", "total": 2, "unlocked": 1, "achievements": []}

    monkeypatch.setattr(main.ra, "fetch_game", fetch)
    first = asyncio.run(plugin.ra_game(5613))
    assert (first["unlocked"], first["stale"]) == (1, False) and first["fetchedAt"] > 0
    assert asyncio.run(plugin.ra_game(5613)) == first  # cache, no second fetch
    assert fetched == [5613]
    stale = asyncio.run(plugin.ra_game(5613, True))  # refresh fails: cache, marked stale
    assert stale == {**first, "stale": True}
    assert asyncio.run(plugin.ra_game(1, True)) is None  # no cache and offline
    assert asyncio.run(plugin.ra_game(0)) is None  # invalid id, through @guarded
    asyncio.run(plugin._unload())


def test_ra_game_logs_only_when_progress_changes(main, monkeypatch):
    plugin = _ra_plugin(main)
    plugin.ra_credentials.save("Someone", RA_KEY)
    unlocked = [1]
    monkeypatch.setattr(
        main.ra,
        "fetch_game",
        lambda user, key, game_id, agent: {"gameId": game_id, "title": "G", "total": 3, "unlocked": unlocked[0], "achievements": []},
    )

    def lines():
        return [e["message"] for e in asyncio.run(plugin.log_tail(50)) if e["kind"] == "achievements"]

    asyncio.run(plugin.ra_game(7, True))
    asyncio.run(plugin.ra_game(7, True))
    assert lines() == ["G: 1/3"]
    unlocked[0] = 2
    asyncio.run(plugin.ra_game(7, True))
    assert lines() == ["G: 2/3", "G: 1/3"]
    asyncio.run(plugin._unload())


def test_ra_game_drops_a_fetch_that_outlived_its_session(main, monkeypatch):
    plugin = _ra_plugin(main)
    plugin.ra_credentials.save("Someone", RA_KEY)

    def fetch(user, key, game_id, agent):
        plugin.ra_credentials.clear()  # logout while the request is in flight
        plugin.ra_credentials.save("Other", RA_KEY)  # and someone else logs in
        return {"gameId": game_id, "title": "G", "total": 3, "unlocked": 1, "achievements": []}

    monkeypatch.setattr(main.ra, "fetch_game", fetch)
    assert asyncio.run(plugin.ra_game(7, True)) is None
    assert plugin.ra_cache.get(7, "Someone") is None and plugin.ra_cache.get(7, "Other") is None
    asyncio.run(plugin._unload())


def _ra_emits(main, monkeypatch):
    emitted = []

    async def emit(event, *args):
        emitted.append(event)

    monkeypatch.setattr(main.decky, "emit", emit)
    return emitted


@pytest.mark.parametrize("status", [401, 403])
def test_ra_game_refused_key_warns_once_and_pauses_the_api(main, monkeypatch, caplog, status):
    plugin = _ra_plugin(main)
    plugin.ra_credentials.save("Someone", RA_KEY)
    emitted = _ra_emits(main, monkeypatch)
    plugin.ra_cache.put(7, "Someone", {"gameId": 7, "title": "G", "total": 3, "unlocked": 1, "achievements": []}, 1.0)
    fetched = []
    real_fetch = main.ra.fetch_game

    def opener(request):
        fetched.append(request)
        raise main.ra.urllib.error.HTTPError(request.full_url, status, "no", {}, None)

    def fetch(user, key, game_id, agent):
        return real_fetch(user, key, game_id, agent, opener)  # the real 401/403 mapping

    monkeypatch.setattr(main.ra, "fetch_game", fetch)
    stale = asyncio.run(plugin.ra_game(7, True))
    assert (stale["unlocked"], stale["stale"]) == (1, True)  # the page keeps the cache
    assert asyncio.run(plugin.ra_status()) == {"user": "Someone", "refused": True}
    assert emitted == ["ra_refused"]
    # paused: neither another game nor the minute refetch of the open page reach the API
    assert asyncio.run(plugin.ra_game(7, True))["stale"] is True
    assert asyncio.run(plugin.ra_game(7))["stale"] is True  # the cache-only answer too
    assert asyncio.run(plugin.ra_game(8, True)) is None
    assert len(fetched) == 1 and emitted == ["ra_refused"]
    events = json.dumps(asyncio.run(plugin.log_tail(50)))
    assert "refused the key" in events and RA_KEY not in events and RA_KEY not in caplog.text

    # a new login clears it and the API is called again
    monkeypatch.setattr(main.ra, "verify_login", lambda user, key, agent: "Someone")
    asyncio.run(plugin.ra_login("Someone", RA_KEY))
    assert asyncio.run(plugin.ra_status()) == {"user": "Someone", "refused": False}
    monkeypatch.setattr(
        main.ra, "fetch_game", lambda user, key, game_id, agent: {"gameId": 7, "title": "G", "total": 3, "unlocked": 2, "achievements": []}
    )
    fresh = asyncio.run(plugin.ra_game(7, True))
    assert (fresh["unlocked"], fresh["stale"]) == (2, False)
    asyncio.run(plugin._unload())


def test_ra_game_network_failure_is_silent(main, monkeypatch):
    plugin = _ra_plugin(main)
    plugin.ra_credentials.save("Someone", RA_KEY)
    emitted = _ra_emits(main, monkeypatch)
    plugin.ra_cache.put(7, "Someone", {"gameId": 7, "title": "G", "total": 3, "unlocked": 1, "achievements": []}, 1.0)
    fetched = []

    def fetch(user, key, game_id, agent):
        fetched.append(game_id)
        raise main.ra.RAError("network", "URLError: offline")

    monkeypatch.setattr(main.ra, "fetch_game", fetch)
    assert asyncio.run(plugin.ra_game(7, True))["stale"] is True
    assert asyncio.run(plugin.ra_game(7, True))["stale"] is True
    assert fetched == [7, 7]  # not paused: the next try may have internet
    assert asyncio.run(plugin.ra_status()) == {"user": "Someone", "refused": False}
    assert emitted == []
    assert not [e for e in asyncio.run(plugin.log_tail(50)) if e["kind"] == "error"]
    asyncio.run(plugin._unload())


def test_remote_library_rpcs_never_return_the_token(main, tmp_path):
    secret = "s3cr3t-token-value"

    async def scenario():
        plugin = main.Plugin()
        await plugin._main()
        try:
            assert await plugin.remote_get_config() == {"url": None, "tokenSet": False}
            assert (await plugin.remote_games())["games"] == []
            assert (await plugin.remote_refresh())["code"] == "not_configured"
            assert (await plugin.remote_set_config("ftp://x/", secret))["code"] == "bad_config"
            out = await plugin.remote_set_config("http://127.0.0.1:9/", secret)
            assert out == {"ok": True, "url": "http://127.0.0.1:9/", "tokenSet": True}
            assert await plugin.remote_get_config() == {"url": "http://127.0.0.1:9/", "tokenSet": True}
            assert (await plugin.remote_install("../../etc"))["code"] == "unknown_game"
            assert (await plugin.remote_install("fa41e0e7-0133-4f21-b5f4-1a143a2f52ef"))["code"] == "unknown_game"
            assert await plugin.remote_progress() == {"active": None, "queue": [], "games": []}
            assert await plugin.remote_artwork_base64("x", "capsule") == ""
            refresh = await plugin.remote_refresh()  # nothing listens on port 9
            assert refresh["code"] == "unreachable"
            return await plugin.log_tail(50)
        finally:
            await plugin._unload()
            assert not plugin.remote._thread.is_alive()

    tail = asyncio.run(scenario())
    assert any(e["kind"] == "remote" for e in tail)
    assert secret not in json.dumps(tail)
    config = tmp_path / "settings" / "remote_library.json"
    assert oct(config.stat().st_mode & 0o777) == "0o600"
    assert not (tmp_path / "home" / "Games").exists()  # nothing created before an install


def test_shortcut_icon_accepts_the_remote_library_cache_of_the_same_guid(main, tmp_path):
    """#45: a library shortcut gets its icon from the artwork cache, before any download.
    Only the cache folder of that guid counts; a virtual card is never a card."""
    from test_icons import GUID, vdf

    other_guid = "fa41e0e7-0133-4f21-b5f4-1a143a2f52ef"
    cache = tmp_path / "data" / "library" / "artwork"
    (cache / GUID).mkdir(parents=True)
    (cache / other_guid).mkdir(parents=True)
    icon = cache / GUID / "icon.png"
    icon.write_bytes(b"png")
    (cache / other_guid / "icon.png").write_bytes(b"other")
    config = tmp_path / "home" / ".local" / "share" / "Steam" / "userdata" / "108436075" / "config"
    config.mkdir(parents=True)
    steamid, appid = "76561198068701803", 2483608115
    (config / "shortcuts.vdf").write_bytes(vdf([(appid, "")]))
    # an installed game is a folder in the card layout under ~/Games/InsertPlay
    virtual = tmp_path / "home" / "Games" / "InsertPlay" / GUID
    virtual.mkdir(parents=True)
    (virtual / "steam-shortcut.json").write_text("{}", encoding="utf-8")

    async def scenario():
        plugin = main.Plugin()
        await plugin._main()
        try:
            return (
                await plugin.shortcut_icon(steamid, appid, GUID, str(icon)),
                await plugin.shortcut_icon(steamid, appid, GUID, str(cache / other_guid / "icon.png")),
                await plugin.shortcut_icon(steamid, appid, GUID, str(cache / GUID)),
                await plugin.current_cards(),
            )
        finally:
            await plugin._unload()

    ok, other, folder, cards = asyncio.run(scenario())
    assert ok["apply"] is True and os.path.dirname(ok["path"]) == str(tmp_path / "data" / "icons")
    assert other is None and folder is None
    assert cards == []  # the virtual card never raises "card inserted"


def test_save_sync_wraps_only_library_games(main, tmp_path, monkeypatch):
    guid = "b093444f-c500-4c96-9050-9176acd31dbb"
    card = tmp_path / "media" / "deck" / "Alan Wake 2"
    card.mkdir(parents=True)
    (card / "shortcut-identity.json").write_text(json.dumps({"guid": guid}), encoding="utf-8")
    (card / "steam-shortcut.json").write_text(
        json.dumps({"shortcut": {"appName": "AW2", "launch": {"exe": "/bin/bash", "args": '"{SD_ROOT}/insertplay-start.sh"'}}}),
        encoding="utf-8",
    )
    info = {"mount": str(card), "label": "Alan Wake 2", "real": str(card)}

    async def scenario():
        plugin = main.Plugin()
        await plugin._main()
        try:
            wrapper = plugin.saves_wrapper
            assert wrapper and os.path.isfile(wrapper)
            assert main._describe(info, plugin._wrap_launch)["launchOptions"].startswith('"')  # untouched card line
            plain = main._describe(info, plugin._wrap_launch)["launchOptions"]
            assert wrapper not in plain
            monkeypatch.setattr(plugin.remote, "knows", lambda g: g == guid)
            wrapped = main._describe(info, plugin._wrap_launch)["launchOptions"]
            assert wrapped.startswith(f'"{wrapper}" {guid} "{os.path.realpath(card)}" -- "/bin/bash" ')
            assert wrapped.endswith(f"insertplay-start.sh\" --guid {guid}")
            # the config the wrapper reads follows the settings, never with sync on by default
            cfg = json.loads(open(plugin.saves_paths.config, encoding="utf-8").read())
            assert cfg["sync"] is False and cfg["backup"] is True
            await plugin.set_setting("savesSync", True)
            cfg = json.loads(open(plugin.saves_paths.config, encoding="utf-8").read())
            assert cfg["sync"] is True
            status = await plugin.saves_status(guid)
            assert status == {"guid": guid, "last": None, "pending": False, "rev": None}
            monkeypatch.setattr(plugin.remote, "knows", lambda g: False)
            assert (await plugin.saves_push(guid))["result"] == "not_library"
        finally:
            await plugin._unload()

    asyncio.run(scenario())


def test_native_steam_save_selection_and_migration_are_account_scoped(main, monkeypatch):
    records = []

    def pull(paths, key, root):
        records.append((key, root))
        return {"key": key, "op": "pull", "result": "uploaded", "message": "", "at": 1, "device": "deck"}

    monkeypatch.setattr(main.Plugin, "_steam_saves_migrate", pull)
    remote_selection = {}

    class SelectionClient:
        def __init__(self, *args, proxy=None):
            pass

        def put_steam_selection(self, appid, enabled):
            remote_selection[appid] = enabled

    monkeypatch.setattr(main.saves_http, "Client", SelectionClient)

    async def scenario():
        plugin = main.Plugin()
        await plugin._main()
        try:
            first = await plugin.steam_save_set("76561198068701803", 12200, True)
            other = await plugin.steam_saves_list("76561198345355298")
            own = await plugin.steam_saves_list("76561198068701803")
            config = json.loads(open(plugin.saves_paths.config, encoding="utf-8").read())
            off = await plugin.steam_save_set("76561198068701803", 12200, False)
            return first, other, own, config, off
        finally:
            await plugin._unload()

    first, other, own, config, off = asyncio.run(scenario())
    assert first["selected"] == [12200] and first["migration"]["result"] == "uploaded"
    assert other == {"selected": [], "status": {}}
    assert own["selected"] == [12200]
    assert config["steamKeys"] == ["steam-12200"]
    assert records[0][0] == "steam-12200"
    assert records[0][1].endswith(os.path.join("compatdata", "12200", "pfx", "drive_c", "users", "steamuser"))
    assert off["selected"] == [] and off["migration"] is None
    assert remote_selection == {12200: False}


def test_native_steam_shared_selection_reconciles_wrapper_config(main, monkeypatch):
    proxies = []

    class SelectionClient:
        def __init__(self, *args, proxy=None):
            proxies.append(proxy)

        def steam_selection(self, appid):
            return appid == 12200

    monkeypatch.setattr(main.saves_http, "Client", SelectionClient)
    monkeypatch.setattr(main.remote_library.Config, "load", lambda self: {"url": "http://server/", "token": "s" * 40})
    # with the plugin's Tailscale installed the selection goes through its proxy (#114 review)
    monkeypatch.setattr(main.vpn.Tailscale, "proxy", lambda self: "127.0.0.1:41080")

    async def scenario():
        plugin = main.Plugin()
        await plugin._main()
        try:
            result = await plugin.steam_saves_list("76561198068701803", [12200, 19680])
            config = json.loads(open(plugin.saves_paths.config, encoding="utf-8").read())
            return result, config
        finally:
            await plugin._unload()

    result, config = asyncio.run(scenario())
    assert result["selected"] == [12200]
    assert config["steamKeys"] == ["steam-12200"]
    assert proxies and set(proxies) == {"127.0.0.1:41080"}


def test_native_steam_save_set_rejects_invalid_appids(main):
    async def scenario():
        plugin = main.Plugin()
        await plugin._main()
        try:
            return await asyncio.gather(
                plugin.steam_save_set("76561198068701803", 0, True),
                plugin.steam_save_set("76561198068701803", 10**10, True),
                plugin.steam_save_set("76561198068701803", True, True),
            )
        finally:
            await plugin._unload()

    assert asyncio.run(scenario()) == [None, None, None]
