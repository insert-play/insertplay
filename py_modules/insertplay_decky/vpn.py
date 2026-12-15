"""The plugin's own Tailscale, in userspace mode (issue #111, measured in the POC #110).

Everything lives in the user's home, nothing needs root:
- binaries of a pinned release in `~/.local/share/insertplay/tailscale/bin`, installed only when
  the download matches the sha256 below;
- a `systemd --user` unit (`insertplay-tailscaled.service`, enabled in `default.target`: game
  mode opens the `deck` user session by itself, so it comes back after a reboot);
- `tailscaled --tun=userspace-networking` with an HTTP proxy on 127.0.0.1:PROXY_PORT. In
  userspace mode the 100.x addresses are not routable by the system: the HTTP clients reach
  the server through that proxy with `set_tunnel` (saves/client.py).

Updating Tailscale = a new plugin version with a new VERSION and SHA256.
"""
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import tarfile
import threading
import ssl
import urllib.parse
import urllib.request

from .saves.client import tunnel_via

VERSION = "1.106.5"
SHA256 = "260dac5f494b7cac5f15afcf52231295e225d7d4200d3cee5af8ba53bc6ccf60"
URL = f"https://pkgs.tailscale.com/stable/tailscale_{VERSION}_amd64.tgz"
DOWNLOAD_LIMIT = 128 * 1024 * 1024

UNIT = "insertplay-tailscaled.service"
LOGIN_UNIT = "insertplay-tailscale-login"
SOCKET_NAME = "insertplay-tailscaled.sock"
PROXY_HOST = "127.0.0.1"
PROXY_PORT = 41080
PROXY = f"{PROXY_HOST}:{PROXY_PORT}"
CLI_TIMEOUT = 10
PING_TIMEOUT = 8
ADMIN_URL = "https://login.tailscale.com/admin/machines"

_PING_RE = re.compile(r"\bvia (?P<via>\S+) in (?P<ms>[\d.]+)\s*ms")
_HOSTNAME_RE = re.compile(r"[^a-z0-9-]+")


class VpnError(Exception):
    pass


def _ca_context():
    """Decky's bundled Python may not find the system CAs by itself: load SteamOS's bundle too."""
    ctx = ssl.create_default_context()
    bundle = "/etc/ssl/certs/ca-certificates.crt"
    if os.path.isfile(bundle):
        try:
            ctx.load_verify_locations(cafile=bundle)
        except (OSError, ssl.SSLError):
            pass
    return ctx


def _fetch(url: str, dest: str) -> str:
    """Downloads `url` to `dest`; returns the sha256 of what was written."""
    h = hashlib.sha256()
    got = 0
    with urllib.request.urlopen(url, timeout=30, context=_ca_context()) as resp, open(dest, "wb") as f:
        for chunk in iter(lambda: resp.read(1024 * 1024), b""):
            got += len(chunk)
            if got > DOWNLOAD_LIMIT:
                raise VpnError("download maior que o esperado")
            h.update(chunk)
            f.write(chunk)
    return h.hexdigest()


def clean_env(uid: int = None) -> dict:
    """Environment for systemctl/systemd-run from the plugin. The plugin runs under Decky's
    PyInstaller bundle, as `deck` but forked from a root system service: its LD_LIBRARY_PATH
    points at the bundle and there is no user session bus in the environment."""
    uid = os.getuid() if uid is None else uid
    env = dict(os.environ)
    orig = env.pop("LD_LIBRARY_PATH_ORIG", None)
    env.pop("LD_LIBRARY_PATH", None)
    if orig:
        env["LD_LIBRARY_PATH"] = orig
    runtime = f"/run/user/{uid}"
    env["XDG_RUNTIME_DIR"] = runtime
    env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={runtime}/bus"
    return env


def hostname() -> str:
    name = _HOSTNAME_RE.sub("-", socket.gethostname().lower()).strip("-")
    return name[:63] or "steamdeck"


def _parse_json_stream(text: str) -> list:
    """`tailscale up --json` prints one pretty-printed object per step (auth URL, then done)."""
    out, dec, i = [], json.JSONDecoder(), 0
    while True:
        while i < len(text) and text[i] not in "{":
            i += 1
        if i >= len(text):
            return out
        try:
            obj, i = dec.raw_decode(text, i)
        except ValueError:
            return out
        if isinstance(obj, dict):
            out.append(obj)


def vpn_host(url):
    """The host of `url` when it is a VPN address (100.64.0.0/10), else None."""
    try:
        host = urllib.parse.urlsplit(url or "").hostname
    except ValueError:
        return None
    return host if host and tunnel_via(host, PROXY) else None


def peer_path(status: dict, host: str) -> dict:
    """Path to the peer with VPN address `host` in `tailscale status --json`.
    state: direct | relay | idle (no recent traffic) | offline | missing (not in the tailnet)."""
    for peer in (status.get("Peer") or {}).values():
        if not isinstance(peer, dict) or host not in (peer.get("TailscaleIPs") or []):
            continue
        out = {"name": peer.get("HostName") or "", "relay": peer.get("Relay") or "", "addr": peer.get("CurAddr") or ""}
        if not peer.get("Online"):
            return {**out, "state": "offline"}
        if out["addr"]:
            return {**out, "state": "direct"}
        if peer.get("Active") and out["relay"]:
            return {**out, "state": "relay"}
        return {**out, "state": "idle"}
    return {"state": "missing", "name": "", "relay": "", "addr": ""}


class Tailscale:
    """`home` is `~`. `run(argv, env, timeout)` returns (code, stdout, stderr); tests replace it
    and `fetch(url, dest) -> sha256`."""

    def __init__(self, home: str, uid: int = None, run=None, fetch=None):
        self.home = home
        self.uid = os.getuid() if uid is None else uid
        self.dir = os.path.join(home, ".local", "share", "insertplay", "tailscale")
        self.bin = os.path.join(self.dir, "bin")
        self.state_dir = os.path.join(self.dir, "state")
        self.login_out = os.path.join(self.dir, "login.json")
        self.login_err = os.path.join(self.dir, "login.err")
        self.unit_dir = os.path.join(home, ".config", "systemd", "user")
        self.unit_path = os.path.join(self.unit_dir, UNIT)
        # tailscaled's log config and buffers (TS_LOGS_DIR): without it they went to
        # ~/.local/share/tailscale (measured in #110), which another Tailscale of the user may use
        self.log_dir = os.path.join(self.dir, "logs")
        self.runtime = f"/run/user/{self.uid}"
        self.socket = os.path.join(self.runtime, SOCKET_NAME)
        self._run = run or self._subprocess
        self._fetch = fetch or _fetch
        # install, start, login and remove one at a time: a second press while one runs
        # waits for it and then finds the result (remove twice = the second has nothing to do)
        self._busy = threading.Lock()

    # ---- helpers

    def _subprocess(self, argv, timeout=CLI_TIMEOUT):
        try:
            done = subprocess.run(argv, env=clean_env(self.uid), capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return 124, "", "timeout"
        except OSError as exc:
            return 127, "", str(exc)
        return done.returncode, done.stdout, done.stderr

    def _systemctl(self, *args, timeout=CLI_TIMEOUT):
        return self._run(["systemctl", "--user", *args], timeout=timeout)

    def _cli(self, *args, timeout=CLI_TIMEOUT):
        return self._run([os.path.join(self.bin, "tailscale"), f"--socket={self.socket}", *args], timeout=timeout)

    def unit_text(self) -> str:
        daemon = os.path.join(self.bin, "tailscaled")
        return (
            "# Written by the InsertPlay plugin (issue #111): edits are lost. Removed from the panel.\n"
            "[Unit]\n"
            "Description=Tailscale for InsertPlay (userspace)\n"
            "After=network-online.target\n"
            "\n"
            "[Service]\n"
            f'Environment="TS_LOGS_DIR={self.log_dir}"\n'
            f'ExecStart="{daemon}" --tun=userspace-networking --statedir="{self.state_dir}" '
            f"--socket=%t/{SOCKET_NAME} --outbound-http-proxy-listen={PROXY}\n"
            "Restart=on-failure\n"
            "RestartSec=5\n"
            "\n"
            "[Install]\n"
            "WantedBy=default.target\n"
        )

    def installed(self) -> bool:
        return (
            os.path.isfile(self.unit_path)
            and os.path.isfile(os.path.join(self.bin, "tailscale"))
            and os.path.isfile(os.path.join(self.bin, "tailscaled"))
        )

    def proxy(self):
        """What the HTTP clients use for a VPN server: None without the plugin's Tailscale."""
        return PROXY if self.installed() else None

    # ---- install / remove

    def install(self) -> None:
        with self._busy:
            self._install()

    def start(self) -> None:
        with self._busy:
            self._start()

    def remove(self) -> list:
        with self._busy:
            return self._remove()

    def login(self) -> None:
        with self._busy:
            self._login()

    def _install(self) -> None:
        """Download, check the sha256, unpack the two binaries, write and start the unit.
        A wrong sha256 installs nothing."""
        os.makedirs(self.dir, exist_ok=True)
        tgz = os.path.join(self.dir, "download.tgz")
        try:
            digest = self._fetch(URL, tgz)
            if digest.lower() != SHA256:
                raise VpnError(f"o pacote baixado não confere com o sha256 do plugin ({digest[:12]}…); nada foi instalado")
            staging = os.path.join(self.dir, ".bin.new")
            shutil.rmtree(staging, ignore_errors=True)
            os.makedirs(staging)
            wanted = {f"tailscale_{VERSION}_amd64/{name}": name for name in ("tailscale", "tailscaled")}
            with tarfile.open(tgz, "r:gz") as tar:
                for member in tar.getmembers():
                    # only a regular file counts: a link of the same name leaves the binary missing
                    if member.name not in wanted or not member.isfile():
                        continue
                    name = wanted.pop(member.name)
                    src = tar.extractfile(member)
                    with open(os.path.join(staging, name), "wb") as f:
                        shutil.copyfileobj(src, f)
                    os.chmod(os.path.join(staging, name), 0o755)
            if wanted:
                shutil.rmtree(staging, ignore_errors=True)
                raise VpnError("pacote sem " + ", ".join(sorted(wanted.values())))
            shutil.rmtree(self.bin, ignore_errors=True)
            os.replace(staging, self.bin)
        finally:
            if os.path.exists(tgz):
                os.remove(tgz)
        self._write_unit()
        for args in (("daemon-reload",), ("enable", "--now", UNIT)):
            code, _, err = self._systemctl(*args, timeout=30)
            if code != 0:
                raise VpnError(f"o serviço não iniciou (systemctl --user {' '.join(args)}: {err.strip() or code})")

    def _write_unit(self) -> None:
        os.makedirs(self.state_dir, mode=0o700, exist_ok=True)
        os.makedirs(self.log_dir, mode=0o700, exist_ok=True)  # TS_LOGS_DIR is used only if it exists
        os.makedirs(self.unit_dir, exist_ok=True)
        tmp = self.unit_path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(self.unit_text())
        os.replace(tmp, self.unit_path)

    def refresh_unit(self) -> bool:
        """At plugin load: an install made by an older plugin gets this version's unit and the
        daemon restarts once with it. True when it changed."""
        with self._busy:
            if not self.installed():
                return False
            try:
                with open(self.unit_path, encoding="utf-8") as f:
                    if f.read() == self.unit_text():
                        return False
            except OSError:
                pass
            self._write_unit()
            self._systemctl("daemon-reload")
            if self.active():
                self._systemctl("restart", UNIT, timeout=30)
            return True

    def _start(self) -> None:
        code, _, err = self._systemctl("restart", UNIT, timeout=30)
        if code != 0:
            raise VpnError(f"o serviço não iniciou (systemctl --user restart: {err.strip() or code})")

    def _remove(self) -> list:
        """Logout, stop and delete the unit, delete the folders. Returns what is left."""
        if self.installed() and self.active():
            self._cli("logout", timeout=15)
        self._systemctl("stop", f"{LOGIN_UNIT}.service")
        self._systemctl("disable", "--now", UNIT, timeout=30)
        for path in (self.unit_path, self.unit_path + ".tmp"):
            if os.path.exists(path):
                os.remove(path)
        self._systemctl("daemon-reload")
        self._systemctl("reset-failed", UNIT)
        # the logs live inside the folder (TS_LOGS_DIR); ~/.local/share/tailscale is never touched
        shutil.rmtree(self.dir, ignore_errors=True)
        return self.leftovers()

    def leftovers(self) -> list:
        return [p for p in (self.dir, self.unit_path) if os.path.exists(p)]

    # ---- login

    def _login(self) -> None:
        """`tailscale up` in a unit of its own: it has to stay alive until the user authorizes
        the device (#110: with the CLI gone, the first login was lost). Its JSON goes to
        `login.json`; a retry stops the previous one first."""
        if not self.active():
            self._start()
        self._systemctl("stop", f"{LOGIN_UNIT}.service")
        self._systemctl("reset-failed", f"{LOGIN_UNIT}.service")
        for path in (self.login_out, self.login_err):
            if os.path.exists(path):
                os.remove(path)
        argv = [
            "systemd-run", "--user", "--collect", "--quiet", f"--unit={LOGIN_UNIT}",
            f"--property=StandardOutput=truncate:{self.login_out}",
            f"--property=StandardError=truncate:{self.login_err}",
            os.path.join(self.bin, "tailscale"), f"--socket={self.socket}",
            "up", "--json", "--reset", "--accept-dns=false", f"--hostname={hostname()}",
        ]
        code, _, err = self._run(argv, timeout=15)
        if code != 0:
            raise VpnError(f"o login não começou (systemd-run: {err.strip() or code})")

    def login_state(self) -> dict:
        """{running, authUrl, qr, error} of the last `tailscale up`."""
        code, out, _ = self._systemctl("is-active", f"{LOGIN_UNIT}.service")
        running = code == 0 and out.strip() in ("active", "activating")
        steps = []
        try:
            with open(self.login_out, encoding="utf-8", errors="replace") as f:
                steps = _parse_json_stream(f.read())
        except OSError:
            pass
        auth = next((s for s in reversed(steps) if s.get("AuthURL")), {})
        error = next((s.get("Error") for s in reversed(steps) if s.get("Error")), "")
        if not error and not running and not steps:
            try:
                with open(self.login_err, encoding="utf-8", errors="replace") as f:
                    error = f.read().strip()[-300:]
            except OSError:
                pass
        return {"running": running, "authUrl": auth.get("AuthURL") or "", "qr": auth.get("QR") or "", "error": error}

    # ---- state

    def active(self) -> bool:
        code, out, _ = self._systemctl("is-active", UNIT)
        return code == 0 and out.strip() == "active"

    def status_json(self):
        code, out, _ = self._cli("status", "--json")
        if code != 0 and not out.strip().startswith("{"):
            return None
        try:
            data = json.loads(out)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def ping(self, host: str):
        """One disco ping, so the status says direct or relay right now. {via, ms} or None."""
        code, out, _ = self._cli("ping", "-c", "1", "--timeout", "5s", host, timeout=PING_TIMEOUT)
        m = _PING_RE.search(out or "")
        if code != 0 or not m:
            return None
        return {"via": m.group("via"), "ms": float(m.group("ms"))}

    def status(self, server_host: str = None, probe: bool = False) -> dict:
        """What the panel shows. `server_host`: the server's VPN address, if the configured URL
        is one. `probe` pings it first (a few seconds at most)."""
        out = {
            "installed": self.installed(),
            "version": VERSION,
            "adminUrl": ADMIN_URL,
            "hostname": hostname(),
            "proxy": PROXY,
            "active": False,
            "state": "not_installed",
            "ips": [],
            "login": {"running": False, "authUrl": "", "qr": "", "error": ""},
            "server": None,
        }
        if not out["installed"]:
            return out
        out["active"] = self.active()
        out["login"] = self.login_state()
        if not out["active"]:
            out["state"] = "stopped"
            return out
        ping = self.ping(server_host) if (probe and server_host) else None
        data = self.status_json()
        if data is None:
            out["state"] = "starting"
            return out
        backend = data.get("BackendState") or ""
        out["state"] = {"Running": "running", "NeedsLogin": "needs_login", "NeedsMachineAuth": "needs_auth",
                        "Stopped": "needs_login", "NoState": "starting", "Starting": "starting"}.get(backend, "starting")
        me = data.get("Self") or {}
        out["ips"] = [ip for ip in (me.get("TailscaleIPs") or []) if isinstance(ip, str)]
        if me.get("HostName"):
            out["hostname"] = me["HostName"]
        if out["state"] == "running":
            # the last login's link is spent once the device is in: dropped from disk too, or it
            # would come back the day the device needs a login again (key expired, node deleted)
            out["login"] = {**out["login"], "authUrl": "", "qr": "", "error": ""}
            if not out["login"]["running"]:
                for path in (self.login_out, self.login_err):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
        elif not out["login"]["authUrl"] and data.get("AuthURL"):
            out["login"]["authUrl"] = data["AuthURL"]
        if server_host and out["state"] == "running":
            path = peer_path(data, server_host)
            path["ms"] = ping["ms"] if ping else None
            out["server"] = {"host": server_host, **path}
        return out
