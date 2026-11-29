# Development

Commands run from the repository root, on Windows (PowerShell) or WSL. AI agents: read [CLAUDE.md](../CLAUDE.md) too, which has the rules for working on the real devices.

## Build and test

```powershell
npx -y pnpm@9 install
npx -y pnpm@9 typecheck
npx -y pnpm@9 build     # read the output: TypeScript errors show up as warnings and the build still exits 0
uvx pytest tests -q     # backend; on Windows ~30 tests fail by design, run it on WSL/Linux (see below)
bash scripts/package.sh # (WSL/Linux) build + out/InsertPlay.zip, fails on TypeScript errors
```

**Run the backend tests on WSL/Linux.** The suite assumes POSIX paths and symlinks. On Windows, `uvx pytest` skips the symlink tests and ~30 others fail (paths with `\`, e.g. in `test_remote_library.py` and two in `test_main.py`); that is expected, not a regression. The reference result is **all tests passing on WSL** (376 at the time of writing). WSL may have no pip: unpack pytest's wheels once and point `PYTHONPATH` at them:

```sh
uvx pip download pytest -d ~/.cache/insertplay-pytest-whl --only-binary=:all: --python-version 3.12 --platform any   # once, from Windows or WSL
# unzip the wheels into ~/.cache/insertplay-pytest (python3 -m zipfile -e <wheel> <dir>), then:
wsl -e bash -lc 'cd /mnt/d/projetos/insert-play/insertplay && PYTHONPATH=~/.cache/insertplay-pytest python3 -m pytest tests -q -p no:cacheprovider'
```

On Windows, set `PYTHONUTF8=1` too, or `test_case_insensitive_manifest_keys_and_bom` fails on the cp1252 locale.

Layout:

| Path | What |
|---|---|
| `main.py` | Decky entry point (`Plugin` class, the methods the frontend calls). |
| `py_modules/insertplay_decky/` | Backend logic, without `import decky`, so it runs and is tested off the device. |
| `src/` | Frontend (React, runs inside Steam). Steam calls are in `src/steam.ts`. |
| `tests/` | pytest for the backend. |
| `scripts/` | `package.sh`, `deck.mjs` (device access), `spike.mjs`, `cdp.mjs`, `deck-setup/`. |
| `tools/` | Helpers for the Windows dev machine, outside the plugin and the release zip. Per-machine settings in `tools/.env` (not versioned; template `tools/.env.example`). See [tools/README.md](../tools/README.md). |
| `card-template/`, `docs/card-format.md` | Template and spec of an InsertPlay card. |

CI (`.github/workflows/ci.yml`) runs pytest, the typecheck and `package.sh` on every push and pull request, and keeps `InsertPlay.zip` as a build artifact.

## Release

1. Bump `version` in `package.json`. The plugin compares it with the card's package to decide which one is newer, so every release needs a new version.
2. Merge to `main`, then tag: `git tag vX.Y.Z && git push origin vX.Y.Z`.
3. On a `v*` tag, the `release` job of `.github/workflows/ci.yml` checks that the tag matches `package.json`, builds, and publishes a GitHub release with `InsertPlay.zip`. The `releases/latest/download/InsertPlay.zip` URL in the README always points to it.

To put a build on a card without a release: copy `out/InsertPlay.zip` to `insertplay/decky/` on the card, or, with the card mounted on the dev Deck, `node scripts/deck.mjs stage-card <label> [--version X]`. It builds and writes the zip with the plugin's own `write_card_package`; `--version` changes the version inside the zip only, to test "newer card" and "older card".

## Dev machine tools: `tools/`

`scripts/` talks to the Deck and the Steam Machine; `tools/` holds helpers for the PC you develop on. Anything that depends on the machine (a disk serial, a drive letter, a WSL distro name) is read from `tools/.env`, which is in `.gitignore`: copy `tools/.env.example` to `tools/.env` and fill it in. [tools/README.md](../tools/README.md) describes each tool.

Today there is one: `tools/wsl-disk.ps1 mount|unmount|status`, which mounts a Linux-formatted (ext4, btrfs) USB disk through WSL2 under its own drive letter, so a Remote Library data disk can be plugged into the PC and copied to from Explorer. It needs Windows Developer Mode and asks for one UAC prompt per mount.

## Device access: `scripts/deck.mjs`

Devices are listed in `deck.config.json` (not in git; copy `deck.config.example.json`): `deck` is the dev Steam Deck (default) and `machine` the Steam Machine used as production. Add `--device machine` to any command to use another device.

Each entry under `devices` has a `host` (IP or hostname), `user`, and `role`. For a Wi-Fi device, also set `wifi` to the **device's exact SSID**, for example `"CABO CANAVERAL 5G"`; this is the network the device normally joins, not the development PC's current SSID. Leave `wifi` out for a wired-only device. On a connection failure, compare the PC's active SSID with the selected entry's `wifi` before changing its DHCP address. On Windows, `netsh wlan show interfaces` prints the PC's active SSID.

| Command | What for |
|---|---|
| `check` | Diagnostics: SSH, Decky, passwordless deploy, wake-on-LAN, plugin installed, Steam over CEF. Saves the device's MAC and sleep mode to `deck.config.json`; without an answer, says whether it may be asleep or the IP changed. |
| `deploy [--skip-build]` | Build, upload and install on the device; restarts Decky. |
| `logs [n]` | Decky journal lines about InsertPlay. |
| `eval "<js>"` | Runs JS inside Steam (SharedJSContext). |
| `screenshot [name]` / `panel [name]` | Captures Steam / the InsertPlay panel to `out/screens/`. |
| `toasts [name]` | Captures the toast popup window to `out/screens/` (the screenshot misses it). |
| `rpc <method> [args JSON…]` | Calls a `main.py` method through Decky. |
| `ssh "<cmd>"` | Command on the device as `deck`. |
| `stage-card <label> [--version X]` | Writes the plugin zip to a mounted card. |
| `restart` / `remove` | Restarts Decky / uninstalls InsertPlay. |
| `setup-access` | Uploads the passwordless deploy installer (below). |
| `wake` | Wakes a sleeping device with a wake-on-LAN magic packet and waits for SSH ([below](#wake-on-lan-wake)). |
| `suspend` | Suspends the device through Steam, to test `wake`. Refuses with a game running, and on a device that sleeps in S3 (the Deck: `wake` cannot bring it back) unless `--deep-ok`. |
| `mount [X] [path] [--ro]` / `unmount [X]` | Windows only: maps the device's mounted cards (`/run/media/deck`, or `path`) as drive `X:` (default `S:`) in Explorer, e.g. to copy saves. Needs [SSHFS-Win](https://github.com/winfsp/sshfs-win) (`winget install WinFsp.WinFsp SSHFS-Win.SSHFS-Win`) and uses your `~/.ssh` key. Read-only with `--ro`, and always on a `prod` device. |

`node scripts/spike.mjs` checks the Steam API calls the plugin uses ([steam-api-notes.md](steam-api-notes.md)). Run it after a Steam update.

## Prepare a Steam Deck for development (once)

Everything goes over the network (Wi-Fi). The Deck and the PC must be on the same network.

### Step 1: on the Deck (Desktop Mode → Konsole)
```bash
passwd                              # sets a password for the deck user (if it has none)
sudo systemctl enable --now sshd    # starts the SSH server
ip -4 addr show | grep inet         # shows the IP; use the one starting with 192.168... or 10...
```
Write down the IP, for example `192.168.0.42`, and use it as `<ip>` below.

### Step 2: on Windows (PowerShell), test the connection
```powershell
ssh deck@<ip>
```
- The first time it asks `Are you sure you want to continue connecting?`. Type `yes`.
- Then it asks for the password from step 1.
- If the prompt `(deck@steamdeck ~)$` shows up, it worked. Type `exit`.

### Step 3: on Windows, SSH key (no more password prompts)
```powershell
# creates the key (press Enter on every question); skip if ~\.ssh\id_ed25519.pub already exists
ssh-keygen -t ed25519

# sends the public key to the Deck (asks for the password one last time)
type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh deck@<ip> "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 700 ~/.ssh && chmod 600 ~/.ssh/authorized_keys"
```
`ssh deck@<ip>` should now log in without a password. `sudo` still asks for it; step 5c removes that for the deploy only.

### Step 4: on the Deck, install Decky
- Install Decky Loader (official installer, from the browser in Desktop Mode).
- Back in Game Mode: `…` (Quick Access) → Decky icon → gear: turn on **Developer mode** and then, under Developer, **Allow Remote CEF Debugging**.

### Step 5: on Windows, open the Deck's Steam console
In Chrome or Edge: `chrome://inspect` → **Configure…** → add `<ip>:8081` → Done. After a few seconds the Deck's tabs show up; click **inspect** on **SharedJSContext**.

That is the DevTools **of the Deck's Steam**: everything run there runs inside Steam, like the plugin. Keep it open while testing: frontend errors show up in red in **Console**. If Steam restarts, go back to `chrome://inspect` and click **inspect** again.

### Step 5b: on Windows, set the IP and check everything
Copy `deck.config.example.json` to `deck.config.json` and fill in the IPs and each Wi-Fi device's `wifi` SSID. Then:
```powershell
node scripts/deck.mjs check
```
It prints an OK/FAIL table: SSH, Decky, Steam over CEF, etc. "passwordless deploy" only turns OK after the next step.

### Step 5c: passwordless deploy (once)
To let the AI (or you) install and test the plugin without typing the password every time, install on the Deck a fixed script that `sudo` allows **only to install InsertPlay and restart Decky**. It isn't general sudo: the script refuses any plugin that asks for root. On Windows:
```powershell
node scripts/deck.mjs setup-access
ssh -t deck@<ip> "sudo bash /tmp/insertplay-deck-setup/install-dev-access.sh"
```
The first command uploads the installer. The second asks for the deck password once and installs it. Run `node scripts/deck.mjs check` again: "passwordless deploy" should be OK.

To undo it, on the Deck: `sudo rm -rf /etc/insertplay-dev /etc/sudoers.d/zz-insertplay-dev /etc/NetworkManager/conf.d/zz-insertplay-wake.conf`.

The script validates and installs a root-owned private copy, never files the `deck` user can still change. Known limit: `~/homebrew` belongs to `deck` by Decky's design, and with that ownership `deck` already controls what Decky (root) loads at boot. The script doesn't create that risk, but doesn't remove it either. Use this only on the development device.

Run `setup-access` and the `ssh -t … install-dev-access.sh` command again when:
- **SteamOS updates**: the update wipes `/etc/insertplay-dev` and `/etc/sudoers.d/zz-insertplay-dev` (measured on 3.8.28 → 3.9.5). `check` shows "passwordless deploy: FAIL";
- `scripts/deck-setup/` changes: the Deck uses the copy installed in `/etc/insertplay-dev`.

### Wake-on-LAN (`wake`)
The step 5c installer also turns on wake-on-LAN (magic packet) through `/etc/NetworkManager/conf.d/zz-insertplay-wake.conf` and `iw … wowlan enable`, **only on devices that sleep in `s2idle`**. Measured on 2026-11-06 (issue #27):
- **Steam Machine** (Wi-Fi ath11k; the Ethernet port is unused; `s2idle` only): WoWLAN supported, off by default. With it on, `suspend` → `wake` woke it about 1 s after the first packet, and `check` passed right after.
- **Steam Deck** (Wi-Fi rtw88_8822ce, sleeps in S3 `deep`): with WoWLAN on, the magic packet did not wake it; after the power button, the driver logged `Unknown wakeup reason 0`. In the ACPI table (`/proc/acpi/wakeup`) the Wi-Fi root port (`GPP3`) wakes the system only from S0. The installer turns WoWLAN off there, so the radio does not stay associated during sleep for nothing. Wake the Deck with the power button.

The magic packet is a broadcast: the PC must be on **the same subnet** as the device. From another subnet (through the router) neither broadcast nor unicast arrived. `check` saves the MAC (`devices.<name>.mac`) and the sleep mode (`sleep`) while the device is awake; `wake` uses them.

### Step 6: install the plugin
```powershell
node scripts/deck.mjs deploy
```
InsertPlay shows up in the Decky menu (Quick Access). Plugin logs: `node scripts/deck.mjs logs`.
