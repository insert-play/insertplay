"""Plugin local persistence: per-Steam-account guid → shortcut registry, settings and event log."""
import json
import os
import tempfile
import threading
import time


def _load(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _save(path: str, data) -> None:
    """Atomic write: a plugin_loader restarted mid-write must not corrupt the registry."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


class Registry:
    """A guid → shortcut map for each Steam account on this device.

    Steam shortcuts are per account, so a single device-wide guid → appid map overwrites the
    mapping of the previous account (issue #8). Version 2 namespaces those mappings by the
    numeric account-id folder in Steam's ``userdata`` directory. The old flat document is
    deliberately accepted as the first account encountered during migration.
    """

    VERSION = 2

    def __init__(self, path: str):
        self.path = path

    def _data(self) -> dict:
        data = _load(self.path, {})
        return data if isinstance(data, dict) else {}

    def legacy(self) -> dict:
        data = self._data()
        if data.get("version") != self.VERSION:
            return {guid: record for guid, record in data.items() if isinstance(record, dict)}
        return {}

    def has_account(self, account: str) -> bool:
        data = self._data()
        accounts = data.get("accounts") if data.get("version") == self.VERSION else {}
        return isinstance(accounts, dict) and account in accounts

    def template(self) -> dict:
        """Per-guid metadata to carry when adopting shortcuts in another account."""
        data = self._data()
        if data.get("version") != self.VERSION:
            return self.legacy()
        accounts = data.get("accounts")
        if not isinstance(accounts, dict):
            return {}
        template = {}
        for records in accounts.values():
            if isinstance(records, dict):
                template.update(records)
        return template

    def all(self, account: str) -> dict:
        data = self._data()
        if data.get("version") != self.VERSION:
            # Returned only after `seed`; callers must not persist this flat shape by chance.
            return {}
        accounts = data.get("accounts")
        records = accounts.get(account) if isinstance(accounts, dict) else None
        return records if isinstance(records, dict) else {}

    def seed(self, account: str, records: dict) -> dict:
        """Creates or updates one account, converting a legacy registry only once."""
        old = self._data()
        if old.get("version") == self.VERSION:
            accounts = old.get("accounts")
            accounts = dict(accounts) if isinstance(accounts, dict) else {}
        else:
            accounts = {}
        accounts[account] = records
        data = {"version": self.VERSION, "accounts": accounts}
        _save(self.path, data)
        return records

    def put(self, account: str, guid: str, record: dict) -> dict:
        data = self.all(account)
        merged = {**data.get(guid, {}), **record, "updatedAt": time.time()}
        return self.seed(account, {**data, guid: merged})[guid]

    def forget(self, account: str, guid: str) -> None:
        data = self.all(account)
        if data.pop(guid, None) is not None:
            self.seed(account, data)


class SteamSaveSelections:
    """Opt-in appids for native Steam save sync, isolated by Steam account."""

    def __init__(self, path: str):
        self.path = path

    def _data(self) -> dict:
        data = _load(self.path, {})
        return data if isinstance(data, dict) and isinstance(data.get("accounts"), dict) else {"accounts": {}}

    @staticmethod
    def _valid_account(account: str) -> str:
        account = str(account or "")
        if not account.isdigit():
            raise ValueError("invalid Steam account")
        return account

    def all(self, account: str) -> list:
        accounts = self._data()["accounts"]
        values = accounts.get(self._valid_account(account), [])
        return sorted({int(v) for v in values if isinstance(v, int) and not isinstance(v, bool) and 0 < v < 10**10})

    def selected(self) -> set:
        out = set()
        for account in self._data()["accounts"]:
            if isinstance(account, str) and account.isdigit():
                out.update(self.all(account))
        return out

    def set(self, account: str, appid: int, enabled: bool) -> list:
        account = self._valid_account(account)
        if isinstance(appid, bool) or not isinstance(appid, int) or not (0 < appid < 10**10):
            raise ValueError(f"invalid Steam appid {appid!r}")
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be boolean")
        data = self._data()
        accounts = dict(data["accounts"])
        values = set(self.all(account))
        if enabled:
            values.add(appid)
        else:
            values.discard(appid)
        accounts[account] = sorted(values)
        _save(self.path, {"version": 1, "accounts": accounts})
        return sorted(values)


# savesSync / savesBackup: save sync through the remote library (#63), global for now (#68).
# platformBadges: platform badge on the selected game (#108).
DEFAULT_SETTINGS = {
    "onInsert": "launch",
    "hideRemoved": True,
    "savesSync": False,
    "savesBackup": True,
    "platformBadges": True,
}
# Settings that take one value from a list, not any value of the default's type.
SETTING_CHOICES = {"onInsert": ("none", "page", "launch")}


def _valid(key: str, value) -> bool:
    if key not in DEFAULT_SETTINGS or type(value) is not type(DEFAULT_SETTINGS[key]):
        return False
    return value in SETTING_CHOICES.get(key, (value,))


class Settings:
    def __init__(self, path: str):
        self.path = path

    def all(self) -> dict:
        data = _load(self.path, {})
        data = data if isinstance(data, dict) else {}
        # Up to 0.8.0 the choice was the `autoLaunch` toggle (issue #38). The old key is
        # dropped here and leaves the file on the next `set`.
        legacy = data.pop("autoLaunch", None)
        if "onInsert" not in data and isinstance(legacy, bool):
            data["onInsert"] = "launch" if legacy else "none"
        return {**DEFAULT_SETTINGS, **{k: v for k, v in data.items() if _valid(k, v)}}

    def set(self, key: str, value) -> dict:
        if not _valid(key, value):
            raise ValueError(f"unknown setting or invalid value: {key}={value!r}")
        data = self.all()
        data[key] = value
        _save(self.path, data)
        return data


class EventLog:
    """Append-only JSONL; trims to the last `keep` lines once past `limit`."""

    def __init__(self, path: str, limit: int = 1000, keep: int = 500):
        self.path, self.limit, self.keep = path, limit, keep
        self._lock = threading.Lock()

    def add(self, kind: str, message: str) -> None:
        # the remote library's worker thread logs here too
        with self._lock:
            self._add(kind, message)

    def _add(self, kind: str, message: str) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        line = json.dumps({"ts": time.time(), "kind": kind, "message": message}, ensure_ascii=False)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        lines = self._lines()
        if len(lines) > self.limit:
            with open(self.path, "w", encoding="utf-8") as f:
                f.writelines(l + "\n" for l in lines[-self.keep:])

    def _lines(self) -> list:
        try:
            with open(self.path, encoding="utf-8") as f:
                return [l.rstrip("\n") for l in f if l.strip()]
        except OSError:
            return []

    def tail(self, count: int = 50) -> list:
        out = []
        for line in self._lines()[-count:]:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return list(reversed(out))
