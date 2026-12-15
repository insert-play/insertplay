"""Access from outside home (issue #111): the HTTP clients through the plugin's Tailscale proxy
and the management of the userspace Tailscale (vpn.py), without the Deck."""
import hashlib
import http.server as httpserver
import io
import json
import os
import socket
import sys
import tarfile
import threading

import pytest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "py_modules"))
sys.path.insert(0, os.path.join(HERE, "..", "server", "saves"))

import saves_server as ss  # noqa: E402
from insertplay_decky import remote_library as rl  # noqa: E402
from insertplay_decky import vpn  # noqa: E402
from insertplay_decky.saves import client as http  # noqa: E402
from insertplay_decky.saves import sync  # noqa: E402

TOKEN = "s" * 40
KEY = "b093444f-c500-4c96-9050-9176acd31dbb"
VPN_URL = "http://100.100.112.32:8080/"


# ---------------------------------------------------------------- fakes


class ConnectProxy:
    """What tailscaled's --outbound-http-proxy-listen does for the clients: answers CONNECT and
    relays the bytes. Here every tunnel goes to `upstream` (the test server), whatever the
    target; the targets asked for are recorded."""

    def __init__(self, upstream):
        self.upstream = upstream
        self.targets = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.address = f"127.0.0.1:{self.sock.getsockname()[1]}"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = conn.recv(1)
            if not chunk:
                conn.close()
                return
            head += chunk
        line = head.split(b"\r\n", 1)[0].decode()
        method, target, _ = line.split(" ", 2)
        if method != "CONNECT":
            conn.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n")
            conn.close()
            return
        self.targets.append(target)
        up = socket.create_connection(self.upstream)
        conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")

        def pump(a, b):
            try:
                while True:
                    data = a.recv(65536)
                    if not data:
                        break
                    b.sendall(data)
            except OSError:
                pass
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        threading.Thread(target=pump, args=(up, conn), daemon=True).start()
        pump(conn, up)

    def close(self):
        self.sock.close()


def closed_port() -> str:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"127.0.0.1:{port}"


@pytest.fixture
def saves_server(tmp_path):
    store = ss.Store(str(tmp_path / "server"), backup_limit=50_000, max_size=10_000_000)
    os.makedirs(store.root)
    srv = ss.Server(("127.0.0.1", 0), TOKEN, store)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


class _Index(httpserver.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen = []

    def do_GET(self):
        _Index.seen.append((self.path, self.headers.get("Host"), self.headers.get("Authorization")))
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def index_server():
    _Index.seen = []
    srv = httpserver.ThreadingHTTPServer(("127.0.0.1", 0), _Index)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


# ---------------------------------------------------------------- proxy choice


@pytest.mark.parametrize(
    "host, expected",
    [
        ("100.100.112.32", ("127.0.0.1", 41080)),
        ("100.64.0.1", ("127.0.0.1", 41080)),
        ("100.127.255.254", ("127.0.0.1", 41080)),
        ("100.63.255.255", None),  # just below the range
        ("100.128.0.1", None),  # just above
        ("192.168.1.83", None),
        ("fd7a:115c:a1e0::514c:7021", None),  # VPN IPv6: Docker only publishes on IPv4
        ("beagleplay", None),
        ("", None),
    ],
)
def test_only_vpn_ipv4_goes_through_the_proxy(host, expected):
    assert http.tunnel_via(host, "127.0.0.1:41080") == expected


def test_no_proxy_or_a_bad_one_means_direct():
    assert http.tunnel_via("100.100.112.32", None) is None
    assert http.tunnel_via("100.100.112.32", "") is None
    assert http.tunnel_via("100.100.112.32", "192.168.1.5:41080") is None  # never off the device
    assert http.tunnel_via("100.100.112.32", "127.0.0.1:0") is None
    assert http.tunnel_via("100.100.112.32", "127.0.0.1:x") is None
    assert http.parse_proxy("[::1]:41080") == ("::1", 41080)


def test_connection_tunnels_to_the_server_through_the_proxy():
    conn = http.connection("http", "100.100.112.32", 8080, 5, "127.0.0.1:41080")
    assert (conn.host, conn.port) == ("127.0.0.1", 41080)
    assert (conn._tunnel_host, conn._tunnel_port) == ("100.100.112.32", 8080)
    lan = http.connection("http", "192.168.1.83", 8080, 5, "127.0.0.1:41080")
    assert (lan.host, lan.port, lan._tunnel_host) == ("192.168.1.83", 8080, None)
    tls = http.connection("https", "100.100.112.32", None, 5, "127.0.0.1:41080")
    assert (tls._tunnel_host, tls._tunnel_port) == ("100.100.112.32", 443)


def test_vpn_host_of_the_configured_url():
    assert vpn.vpn_host(VPN_URL) == "100.100.112.32"
    assert vpn.vpn_host("http://192.168.1.83:8080/") is None
    assert vpn.vpn_host(None) is None


# ---------------------------------------------------------------- saves client


def test_saves_client_goes_through_the_proxy(saves_server):
    proxy = ConnectProxy(saves_server.server_address)
    try:
        client = http.Client(VPN_URL, TOKEN, "deck", proxy=proxy.address)
        assert client.meta(KEY) is None  # 404 from the real server, through the tunnel
        assert proxy.targets == ["100.100.112.32:8080"]
    finally:
        proxy.close()


def test_saves_client_with_the_proxy_down_is_offline():
    client = http.Client(VPN_URL, TOKEN, "deck", proxy=closed_port())
    with pytest.raises(http.Offline):
        client.meta(KEY)


def test_saves_config_keeps_the_proxy(tmp_path):
    paths = sync.Paths(str(tmp_path / "home"))
    sync.write_config(paths, VPN_URL, TOKEN, True, True, "deck", proxy="127.0.0.1:41080")
    assert sync.load_config(paths)["proxy"] == "127.0.0.1:41080"
    sync.write_config(paths, VPN_URL, TOKEN, True, True, "deck", proxy="10.0.0.1:41080")
    assert sync.load_config(paths)["proxy"] is None
    sync.write_config(paths, VPN_URL, TOKEN, True, True, "deck")
    assert sync.load_config(paths)["proxy"] is None


def _game(folder):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "shortcut-identity.json"), "w") as f:
        json.dump({"guid": KEY}, f)
    with open(os.path.join(folder, "steam-shortcut.json"), "w") as f:
        json.dump({"schemaVersion": 1, "shortcut": {"appName": "Jogo", "launch": {"exe": "/bin/bash"}},
                   "saves": {"strategy": "custom-path", "paths": ["saves"]}}, f)
    os.makedirs(os.path.join(folder, "saves"), exist_ok=True)
    return str(folder)


def test_tailscale_stopped_keeps_the_local_save_and_the_upload_pending(saves_server, tmp_path):
    """Acceptance 5: with tailscaled down the result is `offline`, never a server error, and
    the upload goes out once the VPN is back."""
    paths = sync.Paths(str(tmp_path / "home"))
    root = _game(tmp_path / "game")
    with open(os.path.join(root, "saves", "a.sav"), "w") as f:
        f.write("v1")
    proxy = ConnectProxy(saves_server.server_address)
    try:
        sync.write_config(paths, VPN_URL, TOKEN, True, True, "deck", proxy=proxy.address)
        assert sync.Sync(paths, KEY, root).pull()["result"] == "uploaded"
        with open(os.path.join(root, "saves", "a.sav"), "w") as f:
            f.write("v2")
        sync.write_config(paths, VPN_URL, TOKEN, True, True, "deck", proxy=closed_port())
        assert sync.Sync(paths, KEY, root).pull()["result"] == "offline"  # the game opens with v2
        r = sync.Sync(paths, KEY, root).push()
        assert r["result"] == "offline" and sync.load_state(paths, KEY)["pending"] is True
        sync.write_config(paths, VPN_URL, TOKEN, True, True, "deck", proxy=proxy.address)
        assert sync.push(paths, KEY, root, 0)["result"] == "uploaded"
        assert sync.load_state(paths, KEY)["pending"] is False
    finally:
        proxy.close()


# ---------------------------------------------------------------- remote library client


def test_remote_library_client_goes_through_the_proxy(index_server):
    proxy = ConnectProxy(index_server.server_address)
    try:
        client = rl._Http(VPN_URL, TOKEN, 5, proxy.address)
        body = client.get_bytes(VPN_URL + "index.json", 1000, "bad_index")
        body2 = client.get_bytes(VPN_URL + "index.json", 1000, "bad_index")  # keep-alive
        client.close()
        assert body == body2 == b'{"ok": true}'
        assert proxy.targets == ["100.100.112.32:8080"]  # one tunnel for both requests
        assert _Index.seen[0] == ("/index.json", "100.100.112.32:8080", "Bearer " + TOKEN)
        # the host check stays on the server's URL, not the proxy's
        with pytest.raises(rl.RemoteError):
            client.get_bytes(f"http://{proxy.address}/index.json", 1000, "bad_index")
    finally:
        proxy.close()


def test_remote_library_with_the_proxy_down_is_unreachable(tmp_path):
    lib = rl.RemoteLibrary(str(tmp_path / "games"), str(tmp_path / "data"), str(tmp_path / "remote.json"))
    lib.config.set(VPN_URL, TOKEN)
    lib.proxy = closed_port()
    result = lib.refresh()
    assert result["ok"] is False and result["code"] == "unreachable"


# ---------------------------------------------------------------- Tailscale management


class FakeSystem:
    """systemctl/systemd-run/tailscale answers, and every command run."""

    def __init__(self):
        self.calls = []
        self.active = set()
        self.status = {"BackendState": "NeedsLogin", "AuthURL": "", "Self": {}, "Peer": {}}
        self.ping_out = ""

    def run(self, argv, timeout=None):
        self.calls.append(argv)
        if argv[0] == "systemctl":
            cmd = argv[2]
            if cmd == "is-active":
                return (0, "active\n", "") if argv[3] in self.active else (3, "inactive\n", "")
            if cmd == "enable" or cmd == "restart":
                self.active.add(argv[-1])
            if cmd in ("disable", "stop"):
                self.active.discard(argv[-1])
            return 0, "", ""
        if argv[0] == "systemd-run":
            return 0, "", ""
        if argv[0].endswith("tailscale"):
            if "status" in argv:
                return 0, json.dumps(self.status), ""
            if "ping" in argv:
                return (0, self.ping_out, "") if self.ping_out else (1, "", "timeout")
            return 0, "", ""
        raise AssertionError(argv)


def _package(version=vpn.VERSION, names=("tailscale", "tailscaled")) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in (*names, "systemd/tailscaled.service"):
            data = f"#!/bin/sh\necho {name}\n".encode()
            info = tarfile.TarInfo(f"tailscale_{version}_amd64/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _fetcher(data: bytes):
    def fetch(url, dest):
        assert url == vpn.URL
        with open(dest, "wb") as f:
            f.write(data)
        return hashlib.sha256(data).hexdigest()

    return fetch


@pytest.fixture
def ts(tmp_path, monkeypatch):
    data = _package()
    monkeypatch.setattr(vpn, "SHA256", hashlib.sha256(data).hexdigest())
    system = FakeSystem()
    t = vpn.Tailscale(str(tmp_path / "home"), uid=1000, run=system.run, fetch=_fetcher(data))
    t.system = system
    return t


def test_install_writes_the_binaries_and_the_unit(ts):
    assert ts.proxy() is None
    ts.install()
    assert ts.installed() and ts.proxy() == "127.0.0.1:41080"
    assert sorted(os.listdir(ts.bin)) == ["tailscale", "tailscaled"]  # nothing else of the package
    unit = open(ts.unit_path).read()
    assert "--tun=userspace-networking" in unit and "--outbound-http-proxy-listen=127.0.0.1:41080" in unit
    assert "--socket=%t/insertplay-tailscaled.sock" in unit and "WantedBy=default.target" in unit
    assert ["systemctl", "--user", "enable", "--now", vpn.UNIT] in ts.system.calls
    assert not os.path.exists(os.path.join(ts.dir, "download.tgz"))


def test_wrong_sha256_installs_nothing(tmp_path):
    system = FakeSystem()
    t = vpn.Tailscale(str(tmp_path / "home"), uid=1000, run=system.run, fetch=_fetcher(_package()))
    with pytest.raises(vpn.VpnError, match="sha256"):
        t.install()  # the real pinned SHA256 never matches this fake package
    assert not t.installed() and not os.path.exists(t.bin) and not os.path.exists(t.unit_path)
    assert os.listdir(t.dir) == [] and system.calls == []


def test_package_without_the_daemon_installs_nothing(tmp_path, monkeypatch):
    data = _package(names=("tailscale",))
    monkeypatch.setattr(vpn, "SHA256", hashlib.sha256(data).hexdigest())
    t = vpn.Tailscale(str(tmp_path / "home"), uid=1000, run=FakeSystem().run, fetch=_fetcher(data))
    with pytest.raises(vpn.VpnError, match="tailscaled"):
        t.install()
    assert not t.installed()


def test_remove_leaves_nothing_behind(ts):
    ts.install()
    assert ts.log_dir.startswith(ts.dir) and os.path.isdir(ts.log_dir)  # TS_LOGS_DIR must exist
    assert f'Environment="TS_LOGS_DIR={ts.log_dir}"' in open(ts.unit_path).read()
    with open(os.path.join(ts.log_dir, "tailscaled.log.conf"), "w") as f:
        f.write("{}")
    other = os.path.join(ts.home, ".local", "share", "insertplay", "saves")
    os.makedirs(other)
    # another Tailscale of the user (#114 review): never the plugin's to delete
    foreign = os.path.join(ts.home, ".local", "share", "tailscale")
    os.makedirs(foreign)
    assert ts.remove() == []
    assert not os.path.exists(ts.dir) and not os.path.exists(ts.unit_path)
    assert os.path.isdir(other)  # the save sync folder next to it stays
    assert os.path.isdir(foreign)
    calls = ts.system.calls
    assert any(c[0].endswith("tailscale") and "logout" in c for c in calls)
    assert ["systemctl", "--user", "disable", "--now", vpn.UNIT] in calls
    assert ts.proxy() is None


def test_status_not_installed(ts):
    s = ts.status("100.100.112.32")
    assert (s["installed"], s["state"], s["server"]) == (False, "not_installed", None)


def test_status_stopped_and_needs_login(ts):
    ts.install()
    ts.system.active.clear()
    assert ts.status()["state"] == "stopped"
    ts.system.active.add(vpn.UNIT)
    ts.system.status["AuthURL"] = "https://login.tailscale.com/a/abc"
    s = ts.status()
    assert s["state"] == "needs_login" and s["login"]["authUrl"] == "https://login.tailscale.com/a/abc"


def _peer(**kw):
    peer = {"HostName": "beagleplay", "TailscaleIPs": ["100.100.112.32", "fd7a:115c:a1e0::514c:7021"],
            "Online": True, "Active": True, "CurAddr": "", "Relay": "sao"}
    peer.update(kw)
    return peer


@pytest.mark.parametrize(
    "peer, state",
    [
        (_peer(CurAddr="192.168.1.83:41641"), "direct"),
        (_peer(), "relay"),
        (_peer(Active=False), "idle"),
        (_peer(Online=False), "offline"),
        (_peer(TailscaleIPs=["100.70.0.9"]), "missing"),
    ],
)
def test_status_running_with_the_path_to_the_server(ts, peer, state):
    ts.install()
    ts.system.status = {"BackendState": "Running", "Self": {"HostName": "steamdeck", "TailscaleIPs": ["100.96.1.2"]},
                        "Peer": {"nodekey:1": peer}}
    s = ts.status("100.100.112.32")
    assert s["state"] == "running" and s["ips"] == ["100.96.1.2"]
    assert s["server"]["state"] == state


def test_probe_pings_the_server(ts):
    ts.install()
    ts.system.status = {"BackendState": "Running", "Self": {}, "Peer": {"k": _peer(CurAddr="192.168.1.83:41641")}}
    ts.system.ping_out = "pong from beagleplay (100.100.112.32) via 192.168.1.83:41641 in 16ms\n"
    s = ts.status("100.100.112.32", probe=True)
    assert s["server"]["ms"] == 16.0 and s["server"]["state"] == "direct"
    assert any("ping" in c for c in ts.system.calls)
    assert ts.status("100.100.112.32")["server"]["ms"] is None  # no ping without probe


def test_login_runs_up_in_its_own_unit_and_reads_its_json(ts):
    ts.install()
    ts.login()
    run = next(c for c in ts.system.calls if c[0] == "systemd-run")
    assert f"--unit={vpn.LOGIN_UNIT}" in run and "up" in run and "--json" in run
    assert "--accept-dns=false" in run and any(a.startswith("--hostname=") for a in run)
    # what `tailscale up --json` prints: the auth URL block, then the final one
    with open(ts.login_out, "w") as f:
        f.write('{\n  "AuthURL": "https://login.tailscale.com/a/abc",\n  "QR": "data:image/png;base64,iVBO",\n'
                '  "BackendState": "NeedsLogin"\n}\n')
    ts.system.active.add(f"{vpn.LOGIN_UNIT}.service")
    s = ts.login_state()
    assert s == {"running": True, "authUrl": "https://login.tailscale.com/a/abc", "qr": "data:image/png;base64,iVBO",
                 "error": ""}
    with open(ts.login_out, "a") as f:
        f.write('{\n  "BackendState": "Running"\n}\n')
    ts.system.active.discard(f"{vpn.LOGIN_UNIT}.service")
    assert ts.login_state()["running"] is False


def test_failed_login_shows_the_error(ts):
    ts.install()
    with open(ts.login_err, "w") as f:
        f.write("backend error: 502 Bad gateway\n")
    assert "502" in ts.login_state()["error"]


def test_clean_env_drops_decky_bundle_paths(monkeypatch):
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEIxyz")
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    env = vpn.clean_env(1000)
    assert "LD_LIBRARY_PATH" not in env
    assert env["XDG_RUNTIME_DIR"] == "/run/user/1000"
    assert env["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/run/user/1000/bus"


def test_remove_pressed_twice_runs_once(ts):
    """The panel's second press while the first removal runs (measured on the Deck: the
    first gave no feedback) waits for it and finds nothing left to do."""
    ts.install()
    started, release = threading.Event(), threading.Event()
    run = ts.system.run

    def slow(argv, timeout=None):
        if "logout" in argv:
            started.set()
            release.wait(5)
        return run(argv, timeout)

    ts._run = slow
    results = []
    first = threading.Thread(target=lambda: results.append(ts.remove()))
    first.start()
    assert started.wait(5)
    second = threading.Thread(target=lambda: results.append(ts.remove()))
    second.start()
    release.set()
    first.join(5)
    second.join(5)
    assert results == [[], []]
    assert sum(1 for c in ts.system.calls if "logout" in c) == 1



def test_old_unit_is_rewritten_once_at_load(ts):
    ts.install()
    with open(ts.unit_path, "w") as f:
        f.write("[Service]\nExecStart=old\n")
    ts.system.calls.clear()
    assert ts.refresh_unit() is True
    assert open(ts.unit_path).read() == ts.unit_text()
    assert ["systemctl", "--user", "restart", vpn.UNIT] in ts.system.calls
    assert ts.refresh_unit() is False


def test_link_member_does_not_pass_for_the_binary(tmp_path, monkeypatch):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = b"x"
        info = tarfile.TarInfo(f"tailscale_{vpn.VERSION}_amd64/tailscale")
        info.size = 1
        tar.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo(f"tailscale_{vpn.VERSION}_amd64/tailscaled")
        link.type = tarfile.SYMTYPE
        link.linkname = "/bin/sh"
        tar.addfile(link)
    raw = buf.getvalue()
    monkeypatch.setattr(vpn, "SHA256", hashlib.sha256(raw).hexdigest())
    t = vpn.Tailscale(str(tmp_path / "home"), uid=1000, run=FakeSystem().run, fetch=_fetcher(raw))
    with pytest.raises(vpn.VpnError, match="tailscaled"):
        t.install()
    assert not t.installed()


def test_spent_login_link_is_dropped_once_running(ts):
    ts.install()
    with open(ts.login_out, "w") as f:
        f.write('{"AuthURL": "https://login.tailscale.com/a/old", "QR": "data:x"}')
    ts.system.status = {"BackendState": "Running", "Self": {}, "Peer": {}}
    ts.status()
    assert not os.path.exists(ts.login_out)
    ts.system.status = {"BackendState": "NeedsLogin", "Self": {}, "Peer": {}}
    assert ts.status()["login"]["authUrl"] == ""  # no old link the day it needs a login again
