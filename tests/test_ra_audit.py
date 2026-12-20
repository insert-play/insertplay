import hashlib
import json
import os
import sys
import zipfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools", "ra-audit"))

import ra_audit  # noqa: E402

md5 = lambda b: hashlib.md5(b).hexdigest()  # noqa: E731
PRG = bytes(range(256)) * 64


# ---- hashing -------------------------------------------------------------------------------


def test_nes_skips_ines_and_fds_headers():
    assert ra_audit.hash_nes(b"NES\x1a" + b"\x01" * 12 + PRG) == md5(PRG)
    assert ra_audit.hash_nes(b"FDS\x1a" + b"\x00" * 12 + PRG) == md5(PRG)
    assert ra_audit.hash_nes(PRG) == md5(PRG)


def test_snes_skips_copier_header_only():
    rom = b"\x42" * 0x8000
    assert ra_audit.hash_snes(b"\x00" * 512 + rom) == md5(rom)
    assert ra_audit.hash_snes(rom) == md5(rom)


def test_n64_all_byte_orders_hash_as_big_endian():
    z64 = bytes([0x80, 0x37, 0x12, 0x40]) + bytes(range(4, 64))
    v64 = bytearray(len(z64))
    v64[0::2], v64[1::2] = z64[1::2], z64[0::2]
    n64 = bytearray(len(z64))
    for i in range(4):
        n64[i::4] = z64[3 - i :: 4]
    assert v64[0] == 0x37 and n64[0] == 0x40
    assert ra_audit.hash_n64(z64) == ra_audit.hash_n64(bytes(v64)) == ra_audit.hash_n64(bytes(n64)) == md5(z64)


def _nds(arm9=b"9" * 0x100, arm7=b"7" * 0x80, icon=b"I" * 0xA00, prefix=b""):
    head = bytearray(0x200)
    a9, a7, ic = 0x4000, 0x8000, 0x9000

    def put(off, val):
        head[off : off + 4] = val.to_bytes(4, "little")

    put(0x20, a9), put(0x2C, len(arm9)), put(0x30, a7), put(0x3C, len(arm7)), put(0x68, ic)
    rom = bytearray(head) + bytearray(ic + len(icon) - len(head))
    rom[a9 : a9 + len(arm9)] = arm9
    rom[a7 : a7 + len(arm7)] = arm7
    rom[ic : ic + len(icon)] = icon
    return prefix + bytes(rom), bytes(head[:0x160])


def test_nds_hashes_header_code_and_icon():
    rom, head = _nds()
    assert ra_audit.hash_nds(rom) == md5(head + b"9" * 0x100 + b"7" * 0x80 + b"I" * 0xA00)


def test_nds_short_icon_is_zero_padded():
    rom, head = _nds(icon=b"I" * 0x10)
    rom = rom[: 0x9000 + 0x10]
    assert ra_audit.hash_nds(rom) == md5(head + b"9" * 0x100 + b"7" * 0x80 + b"I" * 0x10 + b"\x00" * (0xA00 - 0x10))


def test_nds_supercard_prefix():
    prefix = bytearray(0x200)
    prefix[0:4] = b"\x2e\x00\x00\xea"
    prefix[0xB0:0xB4] = b"\x44\x46\x96\x00"
    plain, _ = _nds()
    rom, _ = _nds(prefix=bytes(prefix))
    assert ra_audit.hash_nds(rom) == ra_audit.hash_nds(plain)


def test_whole_file_systems():
    assert ra_audit.ra_hash("gba", PRG) == md5(PRG)
    assert ra_audit.ra_hash("genesis", PRG) == md5(PRG)


def test_system_by_extension_and_folder():
    assert ra_audit.system_for(".sfc", ["SNES"]) == "snes"
    assert ra_audit.system_for(".gg", ["whatever"]) == "gamegear"
    assert ra_audit.system_for(".bin", ["Genesis"]) == "genesis"
    assert ra_audit.system_for(".bin", ["misc"]) == ""
    assert ra_audit.system_for(".xyz", ["NES"]) == ""
    # a README.md is not a Mega Drive ROM unless it sits in a Mega Drive folder
    assert ra_audit.system_for(".md", ["NES"]) == ""
    assert ra_audit.system_for(".md", []) == ""
    assert ra_audit.system_for(".md", ["megadrive"]) == "genesis"


def test_hash_command_reads_zips_and_skips_non_roms(tmp_path):
    roms = tmp_path / "roms"
    (roms / "NES").mkdir(parents=True)
    (roms / "cloud").mkdir()
    with zipfile.ZipFile(roms / "NES" / "Game (USA).zip", "w") as zf:
        zf.writestr("readme.txt", "hi")
        zf.writestr("Game (USA).nes", b"NES\x1a" + b"\x00" * 12 + PRG)
    with zipfile.ZipFile(roms / "NES" / "Empty.zip", "w") as zf:
        zf.writestr("readme.txt", "hi")
    (roms / "cloud" / "Netflix.sh").write_text("#!/bin/sh")
    out = tmp_path / "h.json"
    assert ra_audit.main(["hash", str(roms), "-o", str(out)]) == 0
    entries = {e["file"]: e for e in json.loads(out.read_text())["entries"]}
    assert set(entries) == {"NES/Game (USA).zip", "NES/Empty.zip"}
    assert entries["NES/Game (USA).zip"]["md5"] == md5(PRG)
    assert entries["NES/Game (USA).zip"]["inner"] == "Game (USA).nes"
    assert entries["NES/Empty.zip"]["error"]


# ---- classification ------------------------------------------------------------------------


def test_normalize_title():
    assert ra_audit.normalize_title("Legend of Zelda, The - A Link to the Past (USA) [T-En by X].sfc") == "the legend of zelda a link to the past"
    assert ra_audit.normalize_title("~Hack~ Super Mario World: Return") == "hack super mario world return"
    assert ra_audit.normalize_title("Ren & Stimpy") == "ren and stimpy"


class FakeApi:
    def __init__(self, games, hashes=None):
        self.games, self.hashes, self.hash_calls = games, hashes or {}, []

    def game_list(self, console_id):
        return self.games.get(console_id, [])

    def game_hashes(self, game_id):
        self.hash_calls.append(game_id)
        return self.hashes.get(game_id, [])


def test_classify_categories():
    games = {
        7: [
            {"ID": 1, "Title": "Super Mario Bros. 3", "NumAchievements": 50, "Hashes": ["aaaa"]},
            {"ID": 2, "Title": "Obscure Game", "NumAchievements": 0, "Hashes": ["bbbb"]},
            {"ID": 3, "Title": "Legend of Zelda, The", "NumAchievements": 40, "Hashes": ["cccc"]},
            {"ID": 4, "Title": "~Hack~ Zelda Something", "NumAchievements": 10, "Hashes": ["dddd"]},
        ]
    }
    api = FakeApi(games, {3: [{"Name": "Legend of Zelda, The (USA)", "MD5": "cccc", "Labels": ["nointro"]}]})
    entries = [
        {"file": "NES/SMB3 (USA).zip", "system": "nes", "inner": "Super Mario Bros. 3 (USA).nes", "md5": "AAAA", "error": ""},
        {"file": "NES/Obscure.zip", "system": "nes", "inner": "Obscure Game (Japan).nes", "md5": "bbbb", "error": ""},
        {"file": "NES/Zelda.zip", "system": "nes", "inner": "Legend of Zelda, The (Europe) (Rev 1).nes", "md5": "eeee", "error": ""},
        {"file": "NES/Nothing.zip", "system": "nes", "inner": "Nothing At All (USA).nes", "md5": "ffff", "error": ""},
        {"file": "NES/Bad.zip", "system": "", "inner": "", "md5": "", "error": "BadZipFile"},
    ]
    rows = {r["file"]: r for r in ra_audit.classify(entries, api)}
    assert rows["NES/SMB3 (USA).zip"]["category"] == "ok"
    assert rows["NES/SMB3 (USA).zip"]["achievements"] == "50"
    assert rows["NES/Obscure.zip"]["category"] == "no-achievements"
    assert rows["NES/Zelda.zip"]["category"] == "wrong-dump"
    assert rows["NES/Zelda.zip"]["ra_id"] == "3"
    assert rows["NES/Zelda.zip"]["accepted_dumps"] == "Legend of Zelda, The (USA) [nointro]"
    assert rows["NES/Nothing.zip"]["category"] == "unsupported"
    assert rows["NES/Bad.zip"]["category"] == "error"
    assert api.hash_calls == [3]


def test_report_files(tmp_path):
    rows = [
        {"file": "NES/a.zip", "system": "nes", "md5": "1", "category": "ok", "ra_game": "A", "ra_id": "1", "achievements": "5", "accepted_dumps": "", "note": ""},
        {"file": "NES/b|c.zip", "system": "nes", "md5": "2", "category": "unsupported", "ra_game": "", "ra_id": "", "achievements": "", "accepted_dumps": "", "note": ""},
    ]
    totals = ra_audit.write_report(rows, "/roms", str(tmp_path))
    assert totals["ok"] == 1 and totals["unsupported"] == 1
    assert ra_audit.read_list(str(tmp_path / "unsupported.txt")) == ["NES/b|c.zip"]
    assert "b\\|c.zip" in (tmp_path / "report.md").read_text(encoding="utf-8")


def test_error_rows_are_commented_out_never_deleted(tmp_path):
    # PS1 tracks, BIOS files, arcade zips: unknown to the tool, so never in the delete list
    rows = [
        {"file": "PSX/Game (Track 1).bin", "system": "", "md5": "", "category": "error", "ra_game": "", "ra_id": "", "achievements": "", "accepted_dumps": "", "note": "unknown system"},
        {"file": "arcade/sf2.zip", "system": "", "md5": "", "category": "error", "ra_game": "", "ra_id": "", "achievements": "", "accepted_dumps": "", "note": "no ROM inside the zip"},
    ]
    ra_audit.write_report(rows, "/roms", str(tmp_path))
    assert ra_audit.read_list(str(tmp_path / "unsupported.txt")) == []
    assert "# arcade/sf2.zip\t# error: no ROM inside the zip" in (tmp_path / "unsupported.txt").read_text(encoding="utf-8")


def test_cached_api_uses_cache_and_hides_key(tmp_path):
    calls = []

    def opener(request):
        calls.append(request.full_url)
        return json.dumps([{"ID": 1, "Title": "X", "NumAchievements": 1, "Hashes": []}]).encode()

    api = ra_audit.CachedApi(ra_audit.Client("user", "SECRETKEY", opener), str(tmp_path))
    assert api.game_list(7)[0]["ID"] == 1
    assert api.game_list(7)[0]["ID"] == 1
    assert len(calls) == 1
    assert "SECRETKEY" not in (tmp_path / "games-7.json").read_text()

    def failing(request):
        raise ra_audit.urllib.error.HTTPError(request.full_url, 401, "no", {}, None)

    with pytest.raises(ra_audit.RAError) as exc:
        ra_audit.Client("user", "SECRETKEY", failing).call("API_GetGameList.php", {"i": 1})
    assert "SECRETKEY" not in str(exc.value)


# ---- delete --------------------------------------------------------------------------------


def _card(tmp_path):
    roms = tmp_path / "roms"
    (roms / "NES").mkdir(parents=True)
    for n in ("a", "b"):
        (roms / "NES" / f"{n}.zip").write_bytes(b"x")
    pl = tmp_path / "playlists"
    pl.mkdir()
    items = [{"path": f"{roms}/NES/{n}.zip#{n}.nes", "label": n} for n in ("a", "b")]
    (pl / "NES.lpl").write_text(json.dumps({"version": "1.5", "base_content_directory": str(roms), "items": items}))
    lst = tmp_path / "list.txt"
    lst.write_text("# comment\nNES/a.zip\t# unsupported\n")
    return roms, pl, lst


def test_delete_dry_run_changes_nothing(tmp_path):
    roms, pl, lst = _card(tmp_path)
    assert ra_audit.main(["delete", str(lst), "--root", str(roms), "--playlists", str(pl)]) == 0
    assert (roms / "NES" / "a.zip").exists()
    assert len(json.loads((pl / "NES.lpl").read_text())["items"]) == 2


def test_delete_removes_file_and_playlist_entry(tmp_path):
    roms, pl, lst = _card(tmp_path)
    assert ra_audit.main(["delete", str(lst), "--root", str(roms), "--playlists", str(pl), "--yes"]) == 0
    assert not (roms / "NES" / "a.zip").exists()
    assert (roms / "NES" / "b.zip").exists()
    items = json.loads((pl / "NES.lpl").read_text())["items"]
    assert [i["label"] for i in items] == ["b"]
    assert len(json.loads((pl / "NES.lpl.bak").read_text())["items"]) == 2


def test_delete_refuses_paths_outside_root_or_missing(tmp_path):
    roms, pl, lst = _card(tmp_path)
    (tmp_path / "outside.zip").write_bytes(b"x")
    lst.write_text("NES/a.zip\n../outside.zip\nNES/missing.zip\n")
    assert ra_audit.main(["delete", str(lst), "--root", str(roms), "--yes"]) == 1
    assert (roms / "NES" / "a.zip").exists()
    assert (tmp_path / "outside.zip").exists()


def test_client_backs_off_on_429():
    answers = [429, 429, 200]
    sleeps = []

    def opener(request):
        code = answers.pop(0)
        if code != 200:
            raise ra_audit.urllib.error.HTTPError(request.full_url, code, "slow down", {"Retry-After": "7"}, None)
        return b"[]"

    client = ra_audit.Client("user", "KEY", opener, sleep=sleeps.append, clock=lambda: 0.0)
    assert client.call("API_GetGameList.php", {"i": 1}) == []
    assert sleeps == [7, 1, 10, 1]  # Retry-After; 1 s spacing; 5 * 2**1; spacing


# ---- duplicates (--dedupe) -----------------------------------------------------------------


def _row(file, category="unsupported", ra_id="", md5=None, system="nes"):
    return {"file": file, "system": system, "md5": md5 or ra_audit.hashlib.md5(file.encode()).hexdigest(), "category": category, "ra_game": "", "ra_id": ra_id, "achievements": "", "accepted_dumps": "", "note": "", "duplicate_of": "", "reason": ""}


def _cats(rows):
    return {r["file"]: r["category"] for r in rows}


SEQUELS = [
    "Contra (USA).zip", "Contra 2 (USA).zip", "Contra 3 (USA).zip", "Contra III (Japan).zip",
    "Mega Man X (USA).zip", "Mega Man X2 (USA).zip", "Mega Man X3 (USA).zip",
    "Final Fantasy II (USA).zip", "Final Fantasy III (USA).zip",
    "Street Fighter II (USA).zip", "Super Street Fighter II (USA).zip",
]


@pytest.mark.parametrize("recognised", [False, True])
def test_dedupe_keeps_sequels(recognised):
    rows = [_row(f, "ok" if recognised else "unsupported", str(i) if recognised else "") for i, f in enumerate(SEQUELS, 1)]
    before = _cats(rows)
    ra_audit.dedupe(rows)
    assert _cats(rows) == before


def test_title_match_does_not_link_a_sequel_to_the_original():
    index = ra_audit.Index([{"ID": 1, "Title": "Mega Man X", "NumAchievements": 50, "Hashes": []}])
    assert index.by_name("Mega Man X2 (USA).sfc") is None
    assert index.by_name("Mega Man X (USA).sfc")["ID"] == 1


def test_dedupe_same_ra_game_keeps_best_copy():
    rows = [_row("NES/SMB3 (USA).zip", "ok", "1"), _row("NES/SMB3 (Europe).zip", "ok", "1"), _row("NES/SMB3 (USA) (Rev 1).zip", "ok", "1")]
    ra_audit.dedupe(rows)
    cats = _cats(rows)
    assert cats["NES/SMB3 (USA) (Rev 1).zip"] == "ok"
    assert cats["NES/SMB3 (USA).zip"] == cats["NES/SMB3 (Europe).zip"] == "duplicate"
    assert all(r["duplicate_of"] == "NES/SMB3 (USA) (Rev 1).zip" for r in rows if r["category"] == "duplicate")


def test_dedupe_same_md5_in_two_folders():
    rows = [_row("A/Game (USA).zip", "unsupported", md5="abc"), _row("B/Other Name.zip", "unsupported", md5="ABC")]
    ra_audit.dedupe(rows)
    assert sorted(_cats(rows).values()) == ["duplicate", "unsupported"]


def test_dedupe_title_only_is_possible_duplicate_and_commented_out(tmp_path):
    rows = [_row("SNES/Star Fox (USA).zip", "ok", "7"), _row("SNES/Star Fox (USA) (Rev 2).zip", "wrong-dump", "7")]
    ra_audit.dedupe(rows)
    assert _cats(rows) == {"SNES/Star Fox (USA).zip": "ok", "SNES/Star Fox (USA) (Rev 2).zip": "possible-duplicate"}
    ra_audit.write_report(rows, "/roms", str(tmp_path))
    assert ra_audit.read_list(str(tmp_path / "unsupported.txt")) == []
    assert "# SNES/Star Fox (USA) (Rev 2).zip\t# possible-duplicate of SNES/Star Fox (USA).zip" in (tmp_path / "unsupported.txt").read_text(encoding="utf-8")


def test_dedupe_measured_smb2_case_is_never_certain():
    # The Lost Levels (Japan) got the USA game's RA id by title: not a proven duplicate
    rows = [_row("NES/Super Mario Bros. 2 (Japan) (En).zip", "wrong-dump", "1"), _row("NES/Super Mario Bros. 2 (USA) (Rev 1).zip", "ok", "1")]
    ra_audit.dedupe(rows)
    assert _cats(rows)["NES/Super Mario Bros. 2 (Japan) (En).zip"] == "possible-duplicate"
    assert _cats(rows)["NES/Super Mario Bros. 2 (USA) (Rev 1).zip"] == "ok"


def test_dedupe_two_hash_matched_games_with_the_same_title_stay():
    rows = [_row("NES/Super Mario Bros. 2 (Japan).zip", "ok", "1"), _row("NES/Super Mario Bros. 2 (USA).zip", "ok", "2")]
    ra_audit.dedupe(rows)
    assert set(_cats(rows).values()) == {"ok"}


def test_dedupe_english_translation_beats_japanese():
    rows = [_row("SNES/Live A Live (Japan).zip", "ok", "5"), _row("SNES/Live A Live (Japan) [T-En by Aeon Genesis].zip", "ok", "5")]
    ra_audit.dedupe(rows)
    assert _cats(rows)["SNES/Live A Live (Japan) [T-En by Aeon Genesis].zip"] == "ok"
    assert _cats(rows)["SNES/Live A Live (Japan).zip"] == "duplicate"


def test_dedupe_prefer_regions_and_prerelease():
    rows = [_row("Game (USA) (Beta).zip", "ok", "3"), _row("Game (Europe).zip", "ok", "3"), _row("Game (Japan).zip", "ok", "3")]
    ra_audit.dedupe(rows)
    assert _cats(rows)["Game (Europe).zip"] == "ok"
    rows = [_row("Game (USA).zip", "ok", "3"), _row("Game (Japan).zip", "ok", "3")]
    ra_audit.dedupe(rows, "Japan,USA")
    assert _cats(rows)["Game (Japan).zip"] == "ok"


def test_dedupe_ignores_other_systems_and_errors():
    rows = [_row("GB/Tetris (World).zip", "ok", "1", system="gb"), _row("GBC/Tetris (World).zip", "ok", "1", system="gbc"), _row("NES/Tetris (USA).zip", "error"), _row("NES/Tetris (Europe).zip", "error")]
    before = _cats(rows)
    ra_audit.dedupe(rows)
    assert _cats(rows) == before


# ---- .7z -------------------------------------------------------------------------------------

LISTING = """
7-Zip 26.02 (x64) : Copyright (c) 1999-2026 Igor Pavlov : 2026-06-25

Listing archive: t.7z

--
Path = t.7z
Type = 7z
Physical Size = 200

----------
Path = docs
Size = 0
Folder = +
Attributes = D drwxr-xr-x

Path = docs/readme.txt
Size = 2
Attributes = A -rw-r--r--

Path = Game [!] (USA).nes
Size = 21
Attributes = A -rw-r--r--
"""


def test_parse_7z_listing_skips_folders_and_archive_header():
    assert ra_audit.parse_7z_listing(LISTING) == ["docs/readme.txt", "Game [!] (USA).nes"]


@pytest.mark.skipif(not ra_audit.seven_zip(), reason="7-Zip not installed")
def test_hash_command_reads_7z(tmp_path):
    import subprocess

    src = tmp_path / "src"
    src.mkdir()
    (src / "readme.txt").write_text("hi")
    # '[' and '!' in the name: extracted literally, not as a wildcard
    (src / "Game [!] (USA).nes").write_bytes(b"NES\x1a" + b"\x00" * 12 + PRG)
    roms = tmp_path / "roms" / "NES"
    roms.mkdir(parents=True)
    archive = roms / "Game (USA).7z"
    subprocess.run([ra_audit.seven_zip(), "a", "-bd", "-y", str(archive), str(src / "readme.txt"), str(src / "Game [!] (USA).nes")], check=True, capture_output=True)
    subprocess.run([ra_audit.seven_zip(), "a", "-bd", "-y", str(roms / "Empty.7z"), str(src / "readme.txt")], check=True, capture_output=True)
    out = tmp_path / "h.json"
    assert ra_audit.main(["hash", str(tmp_path / "roms"), "-o", str(out)]) == 0
    entries = {e["file"]: e for e in json.loads(out.read_text())["entries"]}
    assert entries["NES/Game (USA).7z"]["md5"] == md5(PRG)
    assert entries["NES/Game (USA).7z"]["inner"] == "Game [!] (USA).nes"
    assert entries["NES/Game (USA).7z"]["system"] == "nes"
    assert entries["NES/Empty.7z"]["error"] == "no ROM inside the 7z"


def test_7z_without_7zip_is_an_error_not_a_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(ra_audit, "seven_zip", lambda: "")
    (tmp_path / "x.7z").write_bytes(b"7z")
    entry = ra_audit.hash_file(str(tmp_path / "x.7z"), "NES/x.7z")
    assert "7-Zip" in entry["error"] and not entry["md5"]


def test_unh_is_headerless_nes(tmp_path):
    roms = tmp_path / "roms" / "NES"
    roms.mkdir(parents=True)
    with zipfile.ZipFile(roms / "Game (USA).zip", "w") as zf:
        zf.writestr("Game (USA).unh", PRG)
    out = tmp_path / "h.json"
    assert ra_audit.main(["hash", str(tmp_path / "roms"), "-o", str(out)]) == 0
    entries = {e["file"]: e for e in json.loads(out.read_text())["entries"]}
    assert entries["NES/Game (USA).zip"]["system"] == "nes"
    assert entries["NES/Game (USA).zip"]["md5"] == md5(PRG)
