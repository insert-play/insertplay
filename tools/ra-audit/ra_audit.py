#!/usr/bin/env python3
"""ra-audit: which ROMs in a folder RetroAchievements recognises, and which it doesn't.

Three steps, so the heavy one runs where the ROMs are and the one that needs the API key
runs on the PC:

  hash   <roms dir> -o hashes.json        no network: the RA hash of every ROM (rcheevos rules)
  report hashes.json -o <out dir>         needs RA_USER/RA_API_KEY: classifies each ROM and
         [--dedupe]                       writes report.md, report.csv and unsupported.txt;
                                          --dedupe also marks extra copies of the same game
  delete unsupported.txt --root <dir>     dry run unless --yes: removes the listed ROMs and
         [--playlists <dir>] [--yes]      their entries in RetroArch's .lpl playlists

Standard library only (Python 3.9+): it runs on SteamOS's python3 as is. It does not import
the plugin and is not shipped in the release zip. See tools/README.md.
"""
import argparse
import csv
import difflib
import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

# ---------------------------------------------------------------- systems -------------------

# system -> (RA console id, ROM extensions, folder names that imply it)
SYSTEMS = {
    "genesis": (1, {".md", ".gen", ".smd", ".bin"}, {"genesis", "megadrive", "mega drive", "md"}),
    "n64": (2, {".z64", ".n64", ".v64"}, {"n64", "nintendo 64"}),
    "snes": (3, {".sfc", ".smc", ".swc", ".fig"}, {"snes", "super nintendo", "sfc"}),
    "gb": (4, {".gb"}, {"gb", "game boy", "gameboy"}),
    "gba": (5, {".gba"}, {"gba", "game boy advance"}),
    "gbc": (6, {".gbc"}, {"gbc", "game boy color"}),
    "nes": (7, {".nes", ".fds", ".unf", ".unif", ".unh"}, {"nes", "famicom", "fds"}),
    "sms": (11, {".sms"}, {"sms", "master system", "mastersystem"}),
    "gamegear": (15, {".gg"}, {"gg", "game gear", "gamegear"}),
    "nds": (18, {".nds"}, {"nds", "ds", "nintendo ds"}),
}
ROM_EXTS = set().union(*(exts for _, exts, _ in SYSTEMS.values()))
# extensions shared by several systems (or by other files: README.md): only the folder decides
AMBIGUOUS_EXTS = {".bin", ".md"}
SKIP_EXTS = {".sh", ".conf", ".txt", ".lpl", ".cfg", ".srm", ".sav", ".state", ".png", ".jpg", ".xml", ".dat", ".bak", ".json"}


def system_for(ext: str, folder_parts) -> str:
    """By the ROM's extension; the folder only decides ambiguous ones (.bin, .md). "" if unknown."""
    ext = ext.lower()
    if ext not in AMBIGUOUS_EXTS:
        for name, (_, exts, _) in SYSTEMS.items():
            if ext in exts:
                return name
    for part in reversed([p.lower() for p in folder_parts]):
        for name, (_, exts, folders) in SYSTEMS.items():
            # .bin is a generic dump name in any system's folder; .md only means Mega Drive
            if part in folders and (ext in exts or ext == ".bin"):
                return name
    return ""


# ---------------------------------------------------------------- hashing -------------------
# Port of rcheevos' rc_hash.c for the systems above. RA identifies a game by this MD5.


def _md5(*chunks: bytes) -> str:
    h = hashlib.md5()
    for c in chunks:
        h.update(c)
    return h.hexdigest()


def hash_nes(data: bytes) -> str:
    """iNES/NES 2.0 and fwNES (FDS) headers are 16 bytes and not part of the hash."""
    if data[:4] in (b"NES\x1a", b"FDS\x1a"):
        data = data[16:]
    return _md5(data)


def hash_snes(data: bytes) -> str:
    """A copier header (512 bytes) shows as size % 8 KiB == 512."""
    if len(data) % 0x2000 == 512:
        data = data[512:]
    return _md5(data)


def hash_n64(data: bytes) -> str:
    """Always hashed as big-endian (.z64). 0x37 = byte-swapped (.v64), 0x40 = little-endian (.n64)."""
    if not data:
        return _md5(data)
    first = data[0]
    if first == 0x37:
        out = bytearray(len(data))
        out[0::2] = data[1::2]
        out[1::2] = data[0::2]
        data = bytes(out)
    elif first == 0x40:
        out = bytearray(len(data))
        out[0::4] = data[3::4]
        out[1::4] = data[2::4]
        out[2::4] = data[1::4]
        out[3::4] = data[0::4]
        data = bytes(out)
    return _md5(data)


def _u32(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 4], "little")


def hash_nds(data: bytes) -> str:
    """Header (0x160) + ARM9 code + ARM7 code + icon/title (0xA00, zero-padded), as rcheevos.
    A SuperCard dump has 0x200 extra bytes in front."""
    base = 0
    head = data[:0x160]
    if head[:4] == b"\x2e\x00\x00\xea" and head[0xB0:0xB4] == b"\x44\x46\x96\x00":
        base = 0x200
        head = data[base : base + 0x160]
    if len(head) < 0x160:
        raise ValueError("NDS file smaller than its header")
    arm9_addr, arm9_size = _u32(head, 0x20), _u32(head, 0x2C)
    arm7_addr, arm7_size = _u32(head, 0x30), _u32(head, 0x3C)
    icon_addr = _u32(head, 0x68)
    if arm9_size + arm7_size > 16 * 1024 * 1024:
        raise ValueError("NDS ARM9+ARM7 larger than 16 MiB: not a valid header")
    chunks = [head, data[base + arm9_addr : base + arm9_addr + arm9_size], data[base + arm7_addr : base + arm7_addr + arm7_size]]
    if icon_addr:
        icon = data[base + icon_addr : base + icon_addr + 0xA00]
        chunks.append(icon + b"\x00" * (0xA00 - len(icon)))
    return _md5(*chunks)


HASHERS = {"nes": hash_nes, "snes": hash_snes, "n64": hash_n64, "nds": hash_nds}


def ra_hash(system: str, data: bytes) -> str:
    return HASHERS.get(system, _md5)(data)


def _rom_in_zip(zf: zipfile.ZipFile):
    """First entry with a ROM extension: what RetroArch loads (`file.zip#entry`)."""
    for info in zf.infolist():
        if not info.is_dir() and os.path.splitext(info.filename)[1].lower() in ROM_EXTS:
            return info
    return None


ARCHIVES = {".zip", ".7z"}
SEVEN_ZIP_WINDOWS = [r"C:\Program Files\7-Zip\7z.exe", r"C:\Program Files (x86)\7-Zip\7z.exe"]


def seven_zip() -> str:
    """The 7-Zip command line (7z, 7za or 7zz; SteamOS ships /usr/bin/7z). "" if missing."""
    for name in ("7z", "7zz", "7za"):
        found = shutil.which(name)
        if found:
            return found
    return next((p for p in SEVEN_ZIP_WINDOWS if os.path.isfile(p)), "")


def parse_7z_listing(text: str):
    """File paths, in archive order, from `7z l -slt` (directories left out)."""
    files = []
    body = text.split("\n----------\n", 1)[-1] if "\n----------\n" in text else ""
    for block in re.split(r"\r?\n\s*\r?\n", body):
        fields = dict(line.split(" = ", 1) for line in block.splitlines() if " = " in line)
        path = fields.get("Path")
        if path and fields.get("Folder", "-") != "+" and "D" not in fields.get("Attributes", "").split(" ")[0]:
            files.append(path)
    return files


def _read_7z(path: str):
    """(entry, bytes) of the first ROM inside a .7z, as RetroArch loads it; (None, None) if none."""
    exe = seven_zip()
    if not exe:
        raise RuntimeError("7-Zip (7z) is not installed: needed for .7z files")
    listing = subprocess.run([exe, "l", "-slt", "-sccUTF-8", "--", path], capture_output=True)
    if listing.returncode != 0:
        raise RuntimeError(f"7z could not list the archive (exit {listing.returncode})")
    names = parse_7z_listing(listing.stdout.decode("utf-8", "replace").replace("\r\n", "\n"))
    entry = next((n for n in names if os.path.splitext(n)[1].lower() in ROM_EXTS), None)
    if entry is None:
        return None, None
    # -spd: the name is literal, not a wildcard ('[' and '*' happen in ROM names)
    out = subprocess.run([exe, "e", "-so", "-spd", "-sccUTF-8", "--", path, entry], capture_output=True)
    if out.returncode != 0:
        raise RuntimeError(f"7z could not extract {entry} (exit {out.returncode})")
    return entry.replace("\\", "/"), out.stdout


def hash_file(path: str, rel: str) -> dict:
    parts = rel.replace("\\", "/").split("/")[:-1]
    ext = os.path.splitext(path)[1].lower()
    entry = {"file": rel, "system": "", "inner": "", "md5": "", "error": ""}
    try:
        if ext == ".zip":
            with zipfile.ZipFile(path) as zf:
                info = _rom_in_zip(zf)
                if info is None:
                    entry["error"] = "no ROM inside the zip"
                    return entry
                entry["inner"] = info.filename
                ext = os.path.splitext(info.filename)[1].lower()
                data = zf.read(info)
        elif ext == ".7z":
            inner, data = _read_7z(path)
            if inner is None:
                entry["error"] = "no ROM inside the 7z"
                return entry
            entry["inner"] = inner
            ext = os.path.splitext(inner)[1].lower()
        else:
            with open(path, "rb") as f:
                data = f.read()
        entry["system"] = system_for(ext, parts)
        if not entry["system"]:
            entry["error"] = f"unknown system for {ext}"
            return entry
        entry["md5"] = ra_hash(entry["system"], data)
    except (OSError, zipfile.BadZipFile, ValueError, RuntimeError) as exc:
        entry["error"] = f"{type(exc).__name__}: {exc}"
    return entry


def scan(root: str):
    """ROMs (and .zip/.7z) under root, as paths relative to it, sorted."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            ext = os.path.splitext(name)[1].lower()
            if ext in ARCHIVES or ext in ROM_EXTS:
                full = os.path.join(dirpath, name)
                found.append(os.path.relpath(full, root).replace(os.sep, "/"))
    return found


def cmd_hash(args) -> int:
    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        print(f"not a folder: {root}", file=sys.stderr)
        return 2
    files = scan(root)
    entries = []
    for i, rel in enumerate(files, 1):
        entries.append(hash_file(os.path.join(root, rel), rel))
        if i % 100 == 0:
            print(f"  {i}/{len(files)}", file=sys.stderr)
    out = {"root": root, "createdAt": int(time.time()), "entries": entries}
    _write_json(args.output, out)
    errors = sum(1 for e in entries if e["error"])
    print(f"{len(entries)} ROMs hashed ({errors} with errors) -> {args.output}", file=sys.stderr)
    return 0


# ---------------------------------------------------------------- RA web API ----------------

API_URL = "https://retroachievements.org/API/"
TIMEOUT_SECONDS = 60
CACHE_DAYS = 7


class RAError(Exception):
    pass


def load_env(path: str) -> dict:
    """KEY=VALUE lines; # starts a comment. Same format as the other tools in tools/."""
    env = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return env


def _ssl_context():
    try:
        import certifi  # noqa: PLC0415

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


class Client:
    """GET on the web API. Errors never carry the URL: it has the key."""

    # RA answers 429 to bursts: space the calls out and back off when it still happens
    MIN_INTERVAL = 1.0
    RETRIES = 6

    def __init__(self, user: str, key: str, opener=None, sleep=time.sleep, clock=time.monotonic):
        self.user, self.key, self.opener = user, key, opener
        self.sleep, self.clock, self.last = sleep, clock, None

    def call(self, endpoint: str, params: dict):
        for attempt in range(self.RETRIES):
            if self.last is not None:
                wait = self.MIN_INTERVAL - (self.clock() - self.last)
                if wait > 0:
                    self.sleep(wait)
            self.last = self.clock()
            try:
                return self._call(endpoint, params)
            except urllib.error.HTTPError as exc:
                if exc.code != 429 or attempt == self.RETRIES - 1:
                    raise RAError(f"{endpoint}: HTTP {exc.code}" + (" (check RA_USER/RA_API_KEY)" if exc.code in (401, 403) else "")) from None
                try:
                    delay = float((exc.headers or {}).get("Retry-After") or 0)
                except ValueError:
                    delay = 0
                self.sleep(max(delay, 5 * 2**attempt))

    def _call(self, endpoint: str, params: dict):
        query = urllib.parse.urlencode({**params, "y": self.key})
        request = urllib.request.Request(f"{API_URL}{endpoint}?{query}", headers={"User-Agent": "InsertPlay-ra-audit/1.0"})
        try:
            if self.opener:
                body = self.opener(request)
            else:
                with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS, context=_ssl_context()) as response:
                    body = response.read()
            return json.loads(body)
        except urllib.error.HTTPError:
            raise  # call() decides: retry on 429, RAError otherwise
        except (urllib.error.URLError, OSError) as exc:
            raise RAError(f"{endpoint}: {type(exc).__name__}: {getattr(exc, 'reason', exc)}") from None
        except ValueError:
            raise RAError(f"{endpoint}: response is not JSON") from None


class CachedApi:
    """Game lists per console and hash lists per game, cached on disk for CACHE_DAYS."""

    def __init__(self, client: Client, folder: str, refresh: bool = False, now=time.time):
        self.client, self.folder, self.refresh, self.now = client, folder, refresh, now

    def _cached(self, name: str, fetch):
        path = os.path.join(self.folder, name)
        if not self.refresh and os.path.exists(path) and self.now() - os.path.getmtime(path) < CACHE_DAYS * 86400:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        data = fetch()
        _write_json(path, data)
        return data

    def game_list(self, console_id: int):
        data = self._cached(f"games-{console_id}.json", lambda: self.client.call("API_GetGameList.php", {"i": console_id, "h": 1}))
        if not isinstance(data, list):
            raise RAError(f"unexpected game list for console {console_id}")
        return data

    def game_hashes(self, game_id: int):
        data = self._cached(f"hashes-{game_id}.json", lambda: self.client.call("API_GetGameHashes.php", {"i": game_id}))
        results = data.get("Results") if isinstance(data, dict) else None
        return results if isinstance(results, list) else []


# ---------------------------------------------------------------- classification ------------

OK, NO_ACHIEVEMENTS, WRONG_DUMP, UNSUPPORTED, ERROR = "ok", "no-achievements", "wrong-dump", "unsupported", "error"
DUPLICATE, POSSIBLE_DUPLICATE = "duplicate", "possible-duplicate"
CATEGORY_TEXT = {
    OK: "RA recognises the dump and the game has achievements",
    NO_ACHIEVEMENTS: "RA recognises the dump, but the game has no achievements yet",
    WRONG_DUMP: "RA has achievements for this game, but not for this dump: get one of the accepted dumps",
    UNSUPPORTED: "RA has nothing for this game",
    ERROR: "could not hash the file",
    DUPLICATE: "another copy of a game that stays (same file, or same RA game by hash)",
    POSSIBLE_DUPLICATE: "same title as a ROM that stays, but not proven by hash: review before deleting (commented out in unsupported.txt)",
}


def normalize_title(name: str) -> str:
    """'Legend of Zelda, The - A Link to the Past (USA) [T-En]' -> 'the legend of zelda a link to the past'."""
    name = re.sub(r"\.[A-Za-z0-9]{1,4}$", "", name)
    name = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", name)  # (USA), [T-En by X], [Subset - Bonus]
    name = name.replace("~", " ")  # ~Hack~, ~Homebrew~
    m = re.match(r"^(.*?),\s*(The|A|An)\b(.*)$", name, re.IGNORECASE)
    if m:
        name = f"{m.group(2)} {m.group(1)}{m.group(3)}"
    name = name.lower().replace("&", " and ")
    name = re.sub(r"[^a-z0-9]+", " ", name)
    return " ".join(name.split())


def _is_tagged(title: str) -> bool:
    """RA's hacks, homebrew, prototypes and subsets: never the substitute for a retail game."""
    return title.startswith("~") or "[Subset" in title


ROMAN = {"ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii", "xiii", "xiv", "xv", "xvi", "xvii", "xviii", "xix", "xx"}


def _sequel_markers(key: str) -> frozenset:
    """Tokens that tell sequels apart: numbers ('2', 'x2', '64') and roman numerals.
    'contra' / 'contra 2' / 'contra iii' and 'mega man x' / 'mega man x2' all differ."""
    return frozenset(t for t in key.split() if t in ROMAN or any(c.isdigit() for c in t))


class Index:
    def __init__(self, games):
        self.by_hash = {}
        self.by_title = {}
        for g in games:
            for h in g.get("Hashes") or []:
                self.by_hash[str(h).lower()] = g
            title = str(g.get("Title") or "")
            if int(g.get("NumAchievements") or 0) > 0 and not _is_tagged(title):
                for alt in title.split(" | "):
                    key = normalize_title(alt)
                    if key:
                        self.by_title.setdefault(key, g)

    def by_name(self, file_name: str):
        key = normalize_title(file_name)
        if not key:
            return None
        if key in self.by_title:
            return self.by_title[key]
        # a close title is only the same game if no sequel number differs (mega man x2 ~ mega man x: 0.95)
        markers = _sequel_markers(key)
        for close in difflib.get_close_matches(key, list(self.by_title), n=3, cutoff=0.9):
            if _sequel_markers(close) == markers:
                return self.by_title[close]
        return None


def classify(entries, api: CachedApi):
    """One row per ROM: category, RA game and, for a wrong dump, the dumps RA accepts."""
    indexes = {}
    rows = []
    for e in entries:
        row = {"file": e["file"], "system": e["system"], "md5": e["md5"], "category": "", "ra_game": "", "ra_id": "", "achievements": "", "accepted_dumps": "", "note": e.get("error", ""), "duplicate_of": "", "reason": ""}
        if e.get("error") or not e.get("md5"):
            row["category"] = ERROR
            rows.append(row)
            continue
        console_id = SYSTEMS[e["system"]][0]
        if console_id not in indexes:
            indexes[console_id] = Index(api.game_list(console_id))
        index = indexes[console_id]
        game = index.by_hash.get(e["md5"].lower())
        if game:
            n = int(game.get("NumAchievements") or 0)
            row["category"] = OK if n > 0 else NO_ACHIEVEMENTS
        else:
            game = index.by_name(os.path.basename(e["inner"] or e["file"]))
            row["category"] = WRONG_DUMP if game else UNSUPPORTED
            if game:
                dumps = api.game_hashes(int(game["ID"]))
                row["accepted_dumps"] = " ; ".join(_dump_text(d) for d in dumps)
        if game:
            row["ra_game"] = str(game.get("Title") or "")
            row["ra_id"] = str(game.get("ID") or "")
            row["achievements"] = str(int(game.get("NumAchievements") or 0))
        rows.append(row)
    return rows


# ---------------------------------------------------------------- duplicates ----------------

DEFAULT_REGIONS = "USA,World,Europe,Brazil,Japan"
CATEGORY_RANK = {OK: 0, NO_ACHIEVEMENTS: 1, WRONG_DUMP: 2, UNSUPPORTED: 3}
PRERELEASE = re.compile(r"\b(beta|proto|prototype|demo|sample|kiosk|preview)\b", re.IGNORECASE)


def _tags(file: str):
    """'(USA, Europe) (Rev 1) [T-En by X]' -> ['USA, Europe', 'Rev 1', 'T-En by X']."""
    return re.findall(r"[\(\[]([^\)\]]*)[\)\]]", os.path.basename(file))


def _keep_rank(row: dict, prefer) -> tuple:
    """Lower is better: the copy that stays in a group of duplicates."""
    tags = _tags(row["file"])
    regions = {part.strip() for t in tags for part in t.split(",")}
    english_patch = any(t.startswith("T-En") or t == "En" for t in tags)
    region = min([prefer.index(r) for r in regions if r in prefer] + ([0] if english_patch else []) + [len(prefer)])
    prerelease = any(PRERELEASE.search(t) for t in tags)
    rev = 0
    for t in tags:
        m = re.fullmatch(r"Rev ([0-9]+|[A-Z])", t)
        if m:
            rev = int(m.group(1)) if m.group(1).isdigit() else ord(m.group(1)) - ord("A") + 1
    # a final release beats a beta of a preferred region
    return (CATEGORY_RANK.get(row["category"], 9), prerelease, region, -rev, row["file"])


def _recognised(row: dict) -> bool:
    """RA matched this file by hash: its ra_id is proof, not a guess from the title."""
    return row["category"] in (OK, NO_ACHIEVEMENTS)


def dedupe(rows, prefer_regions: str = DEFAULT_REGIONS):
    """Marks the extra copies of a game, per system. Certain (`duplicate`): the same MD5, or
    the same RA game matched by hash. Suspected (`possible-duplicate`): the same normalised
    title when at least one side is not matched by hash. Sequels never match: titles are
    compared exactly and keep their numbers. Changes `rows` in place and returns it."""
    prefer = [r.strip() for r in prefer_regions.split(",") if r.strip()]
    live = [r for r in rows if r["category"] in CATEGORY_RANK]

    def mark(group, category, reason):
        group = sorted(group, key=lambda r: _keep_rank(r, prefer))
        keep = group[0]
        for r in group[1:]:
            if r["category"] in CATEGORY_RANK:
                r.update(category=category, duplicate_of=keep["file"], reason=reason, note=f"same game as {keep['file']}")

    for key, reason in ((lambda r: r["md5"].lower(), "same file (MD5)"), (lambda r: r["ra_id"] if _recognised(r) else "", "same RA game (hash)")):
        groups = {}
        for r in live:
            k = key(r)
            if k and r["category"] in CATEGORY_RANK:
                groups.setdefault((r["system"], k), []).append(r)
        for group in groups.values():
            if len(group) > 1:
                mark(group, DUPLICATE, reason)

    groups = {}
    for r in live:
        if r["category"] in CATEGORY_RANK:
            k = normalize_title(os.path.basename(r["file"]))
            if k:
                groups.setdefault((r["system"], k), []).append(r)
    for group in groups.values():
        group.sort(key=lambda r: _keep_rank(r, prefer))
        keep = group[0]
        for r in group[1:]:
            # two files both matched by hash to different RA games are different games
            # (e.g. Super Mario Bros. 2 USA and Japan)
            if _recognised(keep) and _recognised(r):
                continue
            r.update(category=POSSIBLE_DUPLICATE, duplicate_of=keep["file"], reason="same title", note=f"same title as {keep['file']}")
    return rows


def _dump_text(d: dict) -> str:
    name = str(d.get("Name") or d.get("MD5") or "")
    labels = ", ".join(str(x) for x in d.get("Labels") or [])
    return f"{name} [{labels}]" if labels else name


# ---------------------------------------------------------------- report --------------------

CSV_FIELDS = ["file", "system", "category", "ra_game", "ra_id", "achievements", "md5", "accepted_dumps", "duplicate_of", "reason", "note"]
ORDER = [OK, WRONG_DUMP, NO_ACHIEVEMENTS, UNSUPPORTED, ERROR]
DUPLICATE_ORDER = [DUPLICATE, POSSIBLE_DUPLICATE]


def _md_cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def write_report(rows, root: str, out_dir: str) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "report.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in CSV_FIELDS})
    with open(os.path.join(out_dir, "unsupported.txt"), "w", encoding="utf-8") as f:
        f.write("# ROMs that are not 'ok' (relative to the ROM folder). Remove a line to keep that file.\n")
        f.write(f"# root: {root}\n")
        for r in rows:
            if r["category"] == POSSIBLE_DUPLICATE:
                # not proven: commented out, remove the leading "# " to delete it
                f.write(f"# {r['file']}\t# {r['category']} of {r['duplicate_of']}\n")
            elif r["category"] == ERROR:
                # unknown system, BIOS, arcade zip...: never deleted without review
                f.write(f"# {r['file']}\t# {r['category']}: {r.get('note', '')}\n")
            elif r["category"] == DUPLICATE:
                f.write(f"{r['file']}\t# {r['category']} of {r['duplicate_of']}\n")
            elif r["category"] != OK:
                f.write(f"{r['file']}\t# {r['category']}\n")

    systems = sorted({r["system"] or "?" for r in rows})
    order = ORDER + [c for c in DUPLICATE_ORDER if any(r["category"] == c for r in rows)]
    totals = {c: sum(1 for r in rows if r["category"] == c) for c in order}
    lines = [
        "# RetroAchievements audit",
        "",
        f"Folder: `{root}`  ",
        f"Generated: {time.strftime('%Y-%m-%d %H:%M')}  ",
        f"ROMs: {len(rows)}",
        "",
        "| Category | Meaning | ROMs |",
        "|---|---|---|",
    ]
    lines += [f"| `{c}` | {CATEGORY_TEXT[c]} | {totals[c]} |" for c in order]
    lines += ["", "## Per system", "", "| System | " + " | ".join(f"`{c}`" for c in order) + " | Total |", "|---|" + "---|" * (len(order) + 1)]
    for s in systems:
        counts = [sum(1 for r in rows if (r["system"] or "?") == s and r["category"] == c) for c in order]
        lines.append(f"| {s} | " + " | ".join(str(n) for n in counts) + f" | {sum(counts)} |")
    for c in order:
        group = [r for r in rows if r["category"] == c]
        if not group:
            continue
        lines += ["", f"## `{c}` ({len(group)})", "", CATEGORY_TEXT[c] + ".", ""]
        if c == WRONG_DUMP:
            lines += ["| File | RA game | Achievements | Dumps RA accepts |", "|---|---|---|---|"]
            lines += [f"| {_md_cell(r['file'])} | [{_md_cell(r['ra_game'])}](https://retroachievements.org/game/{r['ra_id']}) | {r['achievements']} | {_md_cell(r['accepted_dumps'])} |" for r in group]
        elif c in DUPLICATE_ORDER:
            lines += ["| File | Stays | Reason |", "|---|---|---|"]
            lines += [f"| {_md_cell(r['file'])} | {_md_cell(r['duplicate_of'])} | {_md_cell(r['reason'])} |" for r in group]
        elif c in (OK, NO_ACHIEVEMENTS):
            lines += ["| File | RA game | Achievements |", "|---|---|---|"]
            lines += [f"| {_md_cell(r['file'])} | [{_md_cell(r['ra_game'])}](https://retroachievements.org/game/{r['ra_id']}) | {r['achievements']} |" for r in group]
        else:
            lines += ["| File | Note |", "|---|---|"]
            lines += [f"| {_md_cell(r['file'])} | {_md_cell(r['note'])} |" for r in group]
    with open(os.path.join(out_dir, "report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return totals


def cmd_report(args) -> int:
    with open(args.hashes, encoding="utf-8") as f:
        data = json.load(f)
    env = {**load_env(args.env), **{k: v for k, v in os.environ.items() if k in ("RA_USER", "RA_API_KEY")}}
    user, key = env.get("RA_USER", ""), env.get("RA_API_KEY", "")
    if not user or not key:
        print(f"RA_USER and RA_API_KEY are missing: set them in {args.env} (see tools/.env.example)", file=sys.stderr)
        return 2
    cache = args.cache or os.path.join(os.path.dirname(os.path.abspath(args.output)), "cache")
    api = CachedApi(Client(user, key), cache, refresh=args.refresh)
    try:
        rows = classify(data["entries"], api)
    except RAError as exc:
        print(f"RetroAchievements API: {exc}", file=sys.stderr)
        return 1
    if args.dedupe:
        dedupe(rows, args.prefer_regions)
    totals = write_report(rows, data.get("root", ""), args.output)
    print(f"{len(rows)} ROMs: " + ", ".join(f"{c} {n}" for c, n in totals.items()))
    print(f"report: {os.path.join(args.output, 'report.md')}")
    return 0


# ---------------------------------------------------------------- delete --------------------


def read_list(path: str):
    files = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.split("\t#", 1)[0].strip()
            if line and not line.startswith("#"):
                files.append(line)
    return files


def _inside(root: str, path: str) -> bool:
    root = os.path.realpath(root)
    path = os.path.realpath(path)
    return os.path.commonpath([root, path]) == root and path != root


def plan_delete(root: str, rels):
    """Absolute paths to remove. Refuses everything if any line escapes root or is missing."""
    paths, problems = [], []
    for rel in rels:
        full = os.path.join(root, rel)
        if os.path.isabs(rel) or not _inside(root, full):
            problems.append(f"outside the root: {rel}")
        elif not os.path.isfile(full):
            problems.append(f"not found: {rel}")
        else:
            paths.append(os.path.realpath(full))
    return paths, problems


def _playlist_target(item: dict, base: str) -> str:
    path = str(item.get("path") or "").split("#", 1)[0]
    if path and not os.path.isabs(path) and base:
        path = os.path.join(base, path)
    return os.path.realpath(path) if path else ""


def prune_playlists(folder: str, removed, write: bool):
    """{playlist: entries removed}. With write, rewrites each changed .lpl atomically after a .bak."""
    removed = set(removed)
    changes = {}
    if not folder or not os.path.isdir(folder):
        return changes
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".lpl"):
            continue
        path = os.path.join(folder, name)
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue  # old text-format playlists: left alone
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            continue
        base = str(data.get("base_content_directory") or "")
        keep = [it for it in items if not (isinstance(it, dict) and _playlist_target(it, base) in removed)]
        if len(keep) == len(items):
            continue
        changes[name] = len(items) - len(keep)
        if write:
            shutil.copy2(path, path + ".bak")
            data["items"] = keep
            _write_json(path, data, indent=2)
    return changes


def cmd_delete(args) -> int:
    root = os.path.abspath(args.root)
    paths, problems = plan_delete(root, read_list(args.list))
    if problems:
        print("nothing removed; fix the list first:", file=sys.stderr)
        for p in problems:
            print(f"  {p}", file=sys.stderr)
        return 1
    playlists = args.playlists
    changes = prune_playlists(playlists, paths, write=False)
    verb = "removing" if args.yes else "would remove"
    print(f"{verb} {len(paths)} ROMs under {root}")
    for p in paths:
        print(f"  {os.path.relpath(p, os.path.realpath(root))}")
    for name, n in changes.items():
        print(f"{verb} {n} entries from playlist {name}")
    if not args.yes:
        print("dry run: repeat with --yes to remove")
        return 0
    for p in paths:
        os.remove(p)
    prune_playlists(playlists, paths, write=True)
    print("done (playlists backed up as .lpl.bak)")
    return 0


# ---------------------------------------------------------------- misc ----------------------


def _write_json(path: str, data, indent=None) -> None:
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def main(argv=None) -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    p = argparse.ArgumentParser(prog="ra_audit.py", description="RetroAchievements audit of a ROM folder")
    sub = p.add_subparsers(dest="command", required=True)
    h = sub.add_parser("hash", help="RA hash of every ROM (no network)")
    h.add_argument("root")
    h.add_argument("-o", "--output", default="hashes.json")
    r = sub.add_parser("report", help="classify the hashes against RetroAchievements")
    r.add_argument("hashes")
    r.add_argument("-o", "--output", required=True, help="folder for report.md, report.csv, unsupported.txt")
    r.add_argument("--env", default=os.path.normpath(os.path.join(here, "..", ".env")))
    r.add_argument("--cache", help="API cache folder (default: <output>/../cache)")
    r.add_argument("--refresh", action="store_true", help="ignore the cache")
    r.add_argument("--dedupe", action="store_true", help="also mark extra copies of the same game")
    r.add_argument("--prefer-regions", default=DEFAULT_REGIONS, help=f"which copy stays with --dedupe (default {DEFAULT_REGIONS})")
    d = sub.add_parser("delete", help="remove the listed ROMs (dry run without --yes)")
    d.add_argument("list")
    d.add_argument("--root", required=True)
    d.add_argument("--playlists", help="RetroArch playlists folder to prune")
    d.add_argument("--yes", action="store_true")
    args = p.parse_args(argv)
    return {"hash": cmd_hash, "report": cmd_report, "delete": cmd_delete}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
