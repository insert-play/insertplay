"""Save sync algorithm (docs/remote-library.md#client).

Files under `home` (`~/.local/share/insertplay`), shared by the launch wrapper's CLI and
the plugin backend:

    saves/config.json        url, token, sync, backup, device (mode 0600, written by the plugin)
    saves/state/<key>.json   lastLocalHash, lastServerHash, lastRev, pending, root, spec
    saves/hints/<key>.json   {"saves": <block or null>} from the library index (written by the
                             plugin): wins over the installed manifest, which only changes on
                             reinstall; null = the index has no block (server or inference decide)
    saves/last/<key>.json    result of the last operation, read by the panel and the toasts
    saves/locks/<key>.lock   flock: held by the wrapper for the whole game
    saves/tmp/               archives being built or downloaded
"""
import json
import os
import re
import socket
import time

from . import client as http
from .snapshot import Snapshot, SnapshotError, restore, scan, write_archive
from .strategies import StrategyError, from_block, infer, manifest_spec, read_manifest

KEY_RE = re.compile(r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|steam-[0-9]{1,10})$")
GUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
DEVICE_RE = re.compile(r"[^A-Za-z0-9._-]")
IDENTITY = "shortcut-identity.json"
# results that leave the game without sync this time (the wrapper runs the game directly);
# cli.py exits 3 on them. Lost in d22b017: every CLI run then ended in an AttributeError
SKIP = ("disabled", "wrong_card", "no_strategy", "busy")
STEAM_KEY_RE = re.compile(r"^steam-([0-9]{1,10})$")


def default_home() -> str:
    return os.path.join(os.path.expanduser("~"), ".local", "share", "insertplay")


def device_name() -> str:
    name = DEVICE_RE.sub("-", socket.gethostname() or "device").strip("-.") or "device"
    return name[:64]


def _read_json(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_json(path: str, data: dict, private: bool = False) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, ensure_ascii=False, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


class Paths:
    def __init__(self, home: str = None):
        self.home = home or default_home()
        self.saves = os.path.join(self.home, "saves")
        self.config = os.path.join(self.saves, "config.json")
        self.tmp = os.path.join(self.saves, "tmp")

    def state(self, key: str) -> str:
        return os.path.join(self.saves, "state", f"{key}.json")

    def last(self, key: str) -> str:
        return os.path.join(self.saves, "last", f"{key}.json")

    def lock(self, key: str) -> str:
        return os.path.join(self.saves, "locks", f"{key}.lock")

    def hint(self, key: str) -> str:
        return os.path.join(self.saves, "hints", f"{key}.json")


def load_config(paths: Paths) -> dict:
    data = _read_json(paths.config) or {}
    return {
        "url": data.get("url") if isinstance(data.get("url"), str) else None,
        "token": data.get("token") if isinstance(data.get("token"), str) else None,
        "sync": data.get("sync") is True,
        "backup": data.get("backup") is not False,
        "device": data.get("device") if isinstance(data.get("device"), str) and data.get("device") else device_name(),
        "steamRoot": data.get("steamRoot") if isinstance(data.get("steamRoot"), str) else os.path.join(os.path.expanduser("~"), ".local", "share", "Steam"),
        "steamKeys": sorted({k for k in (data.get("steamKeys") or []) if isinstance(k, str) and steam_appid(k) is not None}),
        # the plugin's Tailscale HTTP proxy (#111); None without it
        "proxy": data.get("proxy") if http.parse_proxy(data.get("proxy")) else None,
    }


def write_config(paths: Paths, url, token, sync: bool, backup: bool, device: str = None,
                 steam_root: str = None, steam_keys=None, proxy: str = None) -> None:
    _write_json(
        paths.config,
        {
            "url": url,
            "token": token,
            "sync": bool(sync),
            "backup": bool(backup),
            "device": device or device_name(),
            "steamRoot": steam_root or os.path.join(os.path.expanduser("~"), ".local", "share", "Steam"),
            "steamKeys": sorted({k for k in (steam_keys or []) if isinstance(k, str) and steam_appid(k) is not None}),
            "proxy": proxy if http.parse_proxy(proxy) else None,
        },
        private=True,
    )


def load_state(paths: Paths, key: str) -> dict:
    return _read_json(paths.state(key)) or {}


def save_state(paths: Paths, key: str, state: dict) -> None:
    _write_json(paths.state(key), {**state, "updatedAt": time.time()})


def write_hints(paths: Paths, blocks: dict) -> None:
    """Replaces the hints with `{key: saves block or None}`, the library index's games. A game
    in the index without a block gets `{"saves": null}`, so a block removed from the library
    never falls back to the installed one; a game out of the index loses its hint."""
    folder = os.path.join(paths.saves, "hints")
    wanted = {k: {"saves": b if isinstance(b, dict) else None} for k, b in blocks.items() if KEY_RE.match(k or "")}
    for key, data in wanted.items():
        if _read_json(paths.hint(key)) != data:
            _write_json(paths.hint(key), data)
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        if name.endswith(".json") and name[:-5] not in wanted:
            try:
                os.remove(os.path.join(folder, name))
            except OSError:
                pass


def forget_state(paths: Paths, key: str) -> None:
    """Drops this device's sync history of a game (#88). Called when the game is installed or
    uninstalled: the save is then gone or fresh from the card, and the old hashes would make
    the install's save look like progress made since the last sync, uploaded over the server's."""
    for path in (paths.state(key), paths.last(key)):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def last_result(paths: Paths, key: str):
    return _read_json(paths.last(key))


def pending_keys(paths: Paths) -> list:
    folder = os.path.join(paths.saves, "state")
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    out = []
    for name in names:
        key = name[:-5] if name.endswith(".json") else ""
        if KEY_RE.match(key) and (load_state(paths, key).get("pending") is True):
            out.append(key)
    return out


def identity_guid(root: str):
    for path in (os.path.join(root, IDENTITY), os.path.join(root, "insertplay", IDENTITY)):
        data = None
        try:
            with open(path, encoding="utf-8-sig") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(k, str) and k.lower() == "guid" and isinstance(v, str) and GUID_RE.match(v.strip()):
                    return v.strip().lower()
        return None
    return None


class Lock:
    """flock on `saves/locks/<key>.lock`. `wait` seconds: 0 = don't wait."""

    def __init__(self, paths: Paths, key: str, wait: float = 0):
        self.path = paths.lock(key)
        self.wait = wait
        self.fd = None

    def acquire(self) -> bool:
        import fcntl  # Linux only; imported here so the module loads anywhere

        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        deadline = time.monotonic() + self.wait
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(self.fd)
                    self.fd = None
                    return False
                time.sleep(0.25)

    def release(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


class Sync:
    """One game's sync on this device. `root` is the game folder ({SD_ROOT})."""

    def __init__(self, paths: Paths, key: str, root: str, config: dict = None, now=time.time):
        self.paths = paths
        self.key = key
        self.root = root
        self.config = config if config is not None else load_config(paths)
        self.now = now
        self.state = load_state(paths, key)
        self.client = None
        self.spec = None
        self._snap = None

    # ---- results

    def _record(self, op: str, result: str, message: str = "", persist: bool = True, **extra) -> dict:
        record = {
            "key": self.key,
            "op": op,
            "result": result,
            "message": message,
            "at": self.now(),
            "device": self.config["device"],
            "strategy": self.spec.strategy if self.spec else None,
            "source": self.spec.source if self.spec else None,
            "pending": bool(self.state.get("pending")),
            **extra,
        }
        if persist:
            try:
                _write_json(self.paths.last(self.key), record)
            except OSError:
                pass
        return record

    def _synced(self, local_hash: str, server_hash: str, rev) -> None:
        """Both sides after a sync. They differ only after a download that left out paths this
        device excludes: the server keeps them, this device doesn't have them."""
        self.state.update({
            "lastLocalHash": local_hash,
            "lastServerHash": server_hash,
            "lastRev": str(rev) if rev is not None else None,
            "pending": False,
        })
        self.state.pop("lastSyncedHash", None)
        self._save()

    def _base(self, side: str):
        """Hash of this side at the last sync (state written before the split: one hash)."""
        return self.state.get(side) or self.state.get("lastSyncedHash")

    def _save(self) -> None:
        self.state["root"] = self.root
        if self.spec is not None and self.spec.source not in ("manifest", "library"):
            self.state["spec"] = {**self.spec.as_json(), "source": self.spec.source}
        save_state(self.paths, self.key, self.state)

    # ---- setup

    def _ready(self, op: str):
        """None when sync can go on, else the result record."""
        if not KEY_RE.match(self.key or ""):
            return self._record(op, "wrong_card", "invalid key")
        cfg = self.config
        appid = steam_appid(self.key)
        enabled = self.key in cfg["steamKeys"] if appid is not None else cfg["sync"]
        if not enabled or not cfg["url"] or not cfg["token"]:
            return self._record(op, "disabled")
        if appid is not None:
            expected = steam_profile_root(cfg["steamRoot"], appid)
            if os.path.normcase(os.path.realpath(self.root)) != os.path.normcase(os.path.realpath(expected)):
                return self._record(op, "wrong_card", f"{self.root} is not the Steam profile for app {appid}")
        elif identity_guid(self.root) != self.key:
            return self._record(op, "wrong_card", f"{self.root} is not the game {self.key}")
        try:
            self.client = http.Client(cfg["url"], cfg["token"], cfg["device"], proxy=cfg.get("proxy"))
        except http.ServerError as exc:
            return self._record(op, "error", str(exc))
        return None

    def _resolve(self):
        """Manifest block, then the server's strategy.json, then the one cached from an
        earlier run, then inference (written to the server). Raises StrategyError."""
        manifest = read_manifest(self.root)
        hint = _read_json(self.paths.hint(self.key))
        if hint is not None and "saves" in hint:
            spec = from_block(hint["saves"], "library") if hint["saves"] is not None else None
        else:
            spec = manifest_spec(manifest)
        if spec is not None:
            return spec, False
        offline = False
        try:
            block = self.client.strategy(self.key)
            if block is not None:
                return from_block(block, "server"), False
        except http.Offline:
            offline = True
        cached = self.state.get("spec")
        if isinstance(cached, dict):
            try:
                return from_block(cached, cached.get("source") or "server"), offline
            except StrategyError:
                pass
        if steam_appid(self.key) is not None:
            spec = from_block({"strategy": "steam-userdata"}, "configured")
        else:
            spec = infer(self.root, manifest)
        if not offline:
            try:
                payload = {**spec.as_json(), "inferred": True, "device": self.config["device"], "at": self.now()}
                if steam_appid(self.key) is not None:
                    payload["syncEnabled"] = True
                self.client.put_strategy(self.key, payload)
            except http.Offline:
                offline = True
        return spec, offline

    def _tmp(self, name: str) -> str:
        os.makedirs(self.paths.tmp, exist_ok=True)
        return os.path.join(self.paths.tmp, f"{self.key}-{os.getpid()}-{name}")

    # ---- transfers

    def _upload(self, snap: Snapshot, rev, backup: bool) -> dict:
        path = self._tmp("up.tar.gz")
        try:
            write_archive(self.root, snap, path)
            result = self.client.upload(self.key, path, rev, snap.hash, snap.newest, backup)
        finally:
            if os.path.exists(path):
                os.remove(path)
        self._synced(snap.hash, snap.hash, result["meta"]["rev"])
        return result

    def _backup_local(self, snap: Snapshot) -> dict:
        """Sends the local save to the server's backups before it is overwritten."""
        path = self._tmp("bk.tar.gz")
        try:
            size = write_archive(self.root, snap, path)
            limit = self.client.backup_limit(self.key)
            # the server would drop it anyway: don't send 159 MB for nothing (Alan Wake 2)
            if limit is not None and size > limit:
                return {"stored": False, "reason": "limit", "size": size}
            return self.client.backup(self.key, path)
        finally:
            if os.path.exists(path):
                os.remove(path)

    def _download(self, expected_hash: str) -> Snapshot:
        path = self._tmp("down.tar.gz")
        try:
            got = self.client.download(self.key, path)
            restored = restore(self.root, self.spec, path, got["hash"] or expected_hash)
        finally:
            if os.path.exists(path):
                os.remove(path)
        self._synced(restored.hash, got["hash"] or expected_hash, got["rev"])
        return restored

    # ---- operations

    def pull(self) -> dict:
        """Before the game: bring the newest save to this device (table in the contract)."""
        return self._guarded("pull", self._pull)

    def push(self) -> dict:
        """After the game (and on retries): upload the save if it changed."""
        return self._guarded("push", self._push)

    def _guarded(self, op: str, fn) -> dict:
        """Every failure ends in a result record: the wrapper, the panel and the toasts need one."""
        early = self._ready(op)
        if early:
            return early
        try:
            return fn(op)
        except StrategyError as exc:
            return self._record(op, "no_strategy", str(exc))
        except http.Offline as exc:
            return self._offline(op, self._snap, str(exc))
        except http.ServerError as exc:
            return self._record(op, "error", str(exc))
        except (SnapshotError, OSError, ValueError) as exc:
            return self._record(op, "error", f"{type(exc).__name__}: {exc}")

    def _pull(self, op: str) -> dict:
        self.spec, offline = self._resolve()
        snap = self._snap = scan(self.root, self.spec)
        if offline:
            return self._offline(op, snap, "server unreachable")
        return self._decide(op, snap, attempts=2)

    def _push(self, op: str) -> dict:
        self.spec, offline = self._resolve()
        snap = self._snap = scan(self.root, self.spec)
        if snap.empty:
            return self._record("push", "empty")
        if snap.hash == self._base("lastLocalHash"):
            cleared = bool(self.state.get("pending"))
            if cleared:
                self.state["pending"] = False
                self._save()
            # written to last/<key>.json only when it cleared a pending upload: otherwise the
            # panel keeps showing the upload that matters
            return self._record("push", "unchanged", hash=snap.hash, rev=self.state.get("lastRev"), persist=cleared)
        if offline:
            return self._offline("push", snap, "server unreachable")
        rev = self.state.get("lastRev") if self._base("lastServerHash") else None
        try:
            result = self._upload(snap, rev, self.config["backup"])
            return self._record("push", "uploaded", hash=snap.hash, rev=result["meta"]["rev"],
                                size=snap.size, backup=result.get("backup"))
        except http.Conflict:
            # the other device uploaded since our last sync: decide like at launch
            return self._decide("push", snap, attempts=1)

    def _offline(self, op: str, snap, message: str) -> dict:
        # a launch without history has nothing to upload yet: the files may be the install's
        # own (an untouched shipped save must never become a pending upload)
        played_or_known = op == "push" or self._base("lastServerHash")
        if snap is not None and not snap.empty and snap.hash != self._base("lastLocalHash") and played_or_known:
            self.state["pending"] = True
            self._save()
        return self._record(op, "offline", message, hash=snap.hash if snap is not None else None)

    def _decide(self, op: str, snap: Snapshot, attempts: int) -> dict:
        meta = self.client.meta(self.key)
        try:
            if meta is None:
                if snap.empty:
                    return self._record(op, "empty")
                result = self._upload(snap, None, False)
                return self._record(op, "uploaded", hash=snap.hash, rev=result["meta"]["rev"], size=snap.size)
            if meta.get("hash") == snap.hash:
                self._synced(snap.hash, snap.hash, meta.get("rev"))
                return self._record(op, "unchanged", hash=snap.hash, rev=meta.get("rev"))
            # First sync of this game on this device, at launch: the local save has no history
            # and its file times can't be trusted (a save shipped with the game, like Captain
            # Claw's CLAW.USR, has the time of the download). Not on a push, and not with an
            # upload pending: then the device has played.
            first_sync = (op == "pull" and not snap.empty and not self._base("lastServerHash")
                          and not self.state.get("pending"))
            local_changed = not snap.empty and snap.hash != self._base("lastLocalHash")
            server_changed = meta.get("hash") != self._base("lastServerHash")
            if not local_changed and not server_changed and not snap.empty:
                # same as the last sync on both sides (the device excludes part of it). An
                # empty local save is not "the same": it was deleted, and is downloaded again
                # below (else the game makes a blank one and the push uploads it)
                return self._record(op, "unchanged", hash=snap.hash, rev=meta.get("rev"))
            if not local_changed:
                backup = self._backup_local(snap) if (self.config["backup"] and not snap.empty) else None
                restored = self._download(meta.get("hash"))
                return self._record(op, "downloaded", hash=restored.hash, rev=self.state.get("lastRev"),
                                    fromDevice=meta.get("device"), size=restored.size, backup=backup)
            if not server_changed:
                result = self._upload(snap, meta.get("rev"), self.config["backup"])
                return self._record(op, "uploaded", hash=snap.hash, rev=result["meta"]["rev"], size=snap.size,
                                    backup=result.get("backup"))
            # both changed: the newest wins, the loser always goes to the backups. On a first
            # sync the server wins, as long as the local save could be kept in the backups
            # (else the times decide, as before: nothing is lost without a copy)
            server_wins = float(meta.get("newestMtime") or 0) > snap.newest
            backup = None
            message = ""
            if first_sync and not server_wins:
                backup = self._backup_local(snap)
                if backup.get("stored"):
                    server_wins = True
                    message = "first sync on this device: the server's save wins"
            if server_wins:
                if backup is None:
                    backup = self._backup_local(snap)
                restored = self._download(meta.get("hash"))
                return self._record(op, "conflict_downloaded", message, hash=restored.hash,
                                    rev=self.state.get("lastRev"), fromDevice=meta.get("device"),
                                    size=restored.size, backup=backup)
            result = self._upload(snap, meta.get("rev"), True)
            return self._record(op, "conflict_uploaded", hash=snap.hash, rev=result["meta"]["rev"], size=snap.size,
                                backup=result.get("backup"))
        except http.Conflict:
            if attempts > 1:
                return self._decide(op, snap, attempts - 1)
            return self._record(op, "error", "the server changed during the sync; will retry")


def pull(paths: Paths, key: str, root: str) -> dict:
    return Sync(paths, key, root).pull()


def push(paths: Paths, key: str, root: str, wait: float = 0) -> dict:
    """Takes the key's lock (waiting up to `wait` s): never uploads while the game runs.
    State and config are read only once the lock is held: after a wait they may have changed."""
    lock = Lock(paths, key, wait)
    if not lock.acquire():
        # not written to last/<key>.json: the last real result stays visible
        return Sync(paths, key, root)._record("push", "busy", "the game is running", persist=False)
    try:
        return Sync(paths, key, root).push()
    finally:
        lock.release()


def steam_appid(key: str):
    match = STEAM_KEY_RE.match(key or "")
    return int(match.group(1)) if match else None


def steam_profile_root(steam_root: str, appid: int) -> str:
    return os.path.join(steam_root, "steamapps", "compatdata", str(appid), "pfx", "drive_c", "users", "steamuser")
