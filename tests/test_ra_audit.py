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
    # No-Intro / RetroArch playlist folder names (measured on the 32 GB card: 326 .md in 7z)
    assert ra_audit.system_for(".md", ["Sega - Mega Drive - Genesis", "A"]) == "genesis"
    assert ra_audit.system_for(".bin", ["Sega - Mega Drive - Genesis"]) == "genesis"
    assert ra_audit.system_for(".md", ["Nintendo - Nintendo Entertainment System"]) == ""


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


# ---- thumbnails --------------------------------------------------------------------------------

PNG = ra_audit.PNG_MAGIC + b"fake"
ROOT = "/run/media/deck/card/steamapps/common/RetroArch/roms"


def test_thumbnail_name_scrubs_retroarch_characters():
    assert ra_audit.thumbnail_name('Mario & Luigi: X? <"a"> *|`\\/ (USA)') == "Mario _ Luigi_ X_ __a__ _____ (USA)"


def test_thumbnail_names_in_retroarch_order():
    item = {"path": f"{ROOT}/GBA/m.zip#Mario & Luigi (USA) (Rev 1).gba", "label": "Mario & Luigi - Superstar Saga (USA)"}
    names, write = ra_audit.thumbnail_names(item)
    assert names == ["Mario _ Luigi (USA) (Rev 1)", "Mario _ Luigi - Superstar Saga (USA)", "Mario _ Luigi - Superstar Saga"]
    assert write == "Mario _ Luigi - Superstar Saga (USA)"
    # file name equal to the label and no " (": one name
    assert ra_audit.thumbnail_names({"path": "/r/NES/Tetris.nes", "label": "Tetris"}) == (["Tetris"], "Tetris")
    # no label: the file name inside the archive
    assert ra_audit.thumbnail_names({"path": "/r/NES/a.7z#Game (USA).nes", "label": ""}) == (["Game (USA)", "Game"], "Game (USA)")


def test_thumbnail_system_from_db_name():
    assert ra_audit.thumbnail_system({"db_name": "Nintendo - Family Computer Disk System.lpl"}, "Nintendo - Nintendo Entertainment System.lpl") == "Nintendo - Family Computer Disk System"
    assert ra_audit.thumbnail_system({"db_name": ""}, "Sega - Game Gear.lpl") == "Sega - Game Gear"
    assert ra_audit.thumbnail_system({"db_name": "Nintendo - Game Boy.lpl|Nintendo - Game Boy Color.lpl"}, "x.lpl") == "Nintendo - Game Boy"
    assert ra_audit.thumbnail_system({"db_name": "MAME 2003.lpl"}, "x.lpl") == "MAME"


def _hashes(*entries):
    return {"root": ROOT, "entries": [{"file": f, "system": s, "inner": i, "md5": m, "error": ""} for f, s, i, m in entries]}


def test_link_entry_zip_7z_relative_and_mismatch():
    hashes = _hashes(("GBA/a.zip", "gba", "a.gba", "1" * 32), ("NES/b.7z", "nes", "b.nes", "2" * 32), ("NES/c.nes", "nes", "", "3" * 32))
    by_file = {e["file"]: e for e in hashes["entries"]}
    link = lambda path, base="": ra_audit.link_entry({"path": path}, base, ROOT, by_file)  # noqa: E731
    assert link(f"{ROOT}/GBA/a.zip#a.gba")["md5"] == "1" * 32
    assert link(f"{ROOT}/NES/b.7z#b.nes")["md5"] == "2" * 32
    assert link(f"{ROOT}/NES/c.nes")["md5"] == "3" * 32
    assert link("NES/c.nes", base=ROOT)["md5"] == "3" * 32  # relative to base_content_directory
    assert link(f"{ROOT}/GBA/../NES/c.nes")["md5"] == "3" * 32
    assert link(f"{ROOT}/GBA/a.zip#other.gba") is None  # not the ROM that was hashed
    assert link(f"{ROOT}/GBA/missing.zip#x.gba") is None
    assert link("/run/media/deck/other/roms/GBA/a.zip#a.gba") is None


class ThumbApi:
    """CachedApi stand-in: game lists by console, GetGame data and images, counting calls."""

    def __init__(self, games, details):
        self.games, self.details, self.calls = games, details, []

    def game_list(self, console_id):
        self.calls.append(("list", console_id))
        return self.games.get(console_id, [])

    def game(self, game_id):
        self.calls.append(("game", game_id))
        return self.details[game_id]

    def image(self, path):
        self.calls.append(("image", path))
        return PNG + path.encode()


GBA = "Nintendo - Game Boy Advance"
BOX, SNAP = f"{GBA}/Named_Boxarts", f"{GBA}/Named_Snaps"


def _thumb_setup():
    hashes = _hashes(("GBA/ok.zip", "gba", "ok.gba", "a" * 32), ("GBA/wrong.zip", "gba", "wrong.gba", "b" * 32), ("GBA/noimg.zip", "gba", "noimg.gba", "c" * 32))
    games = {5: [
        {"ID": 10, "Title": "Ok Game", "NumAchievements": 5, "Hashes": ["a" * 32]},
        # same title as the wrong dump, with achievements: a title match must not give it an image
        {"ID": 11, "Title": "Wrong", "NumAchievements": 5, "Hashes": ["f" * 32]},
        {"ID": 12, "Title": "No Img", "NumAchievements": 0, "Hashes": ["c" * 32]},
    ]}
    details = {
        10: {"ImageBoxArt": "/Images/000100.png", "ImageIngame": "/Images/000101.png", "ImageTitle": "/Images/000102.png"},
        12: {"ImageBoxArt": "/Images/000002.png", "ImageIngame": "/Images/000200.png", "ImageTitle": ""},
    }
    item = lambda f, label: (f"{GBA}.lpl", {"path": f"{ROOT}/GBA/{f}.zip#{f}.gba", "label": label, "db_name": f"{GBA}.lpl"}, ROOT)  # noqa: E731
    playlists = [item("ok", "Ok Game (USA)"), item("wrong", "Wrong (USA)"), item("noimg", "No Img (USA)"), (f"{GBA}.lpl", {"path": f"{ROOT}/GBA/gone.zip#gone.gba", "label": "Gone"}, ROOT)]
    return hashes, playlists, ThumbApi(games, details)


def _results(rows):
    return {(r["label"], r["kind"]): r["result"] for r in rows}


def test_plan_fills_only_missing_and_never_by_title():
    hashes, playlists, api = _thumb_setup()
    kinds = ra_audit.THUMB_KINDS[:2]
    rows, files = ra_audit.plan_thumbnails(playlists, hashes, set(), api, kinds)
    assert _results(rows) == {
        ("Ok Game (USA)", "boxart"): "created", ("Ok Game (USA)", "snap"): "created",
        ("Wrong (USA)", "boxart"): "not-recognised", ("Wrong (USA)", "snap"): "not-recognised",
        ("No Img (USA)", "boxart"): "ra-no-image", ("No Img (USA)", "snap"): "created",
        ("Gone", "boxart"): "not-hashed", ("Gone", "snap"): "not-hashed",
    }
    assert files == {
        f"{BOX}/Ok Game (USA).png": PNG + b"/Images/000100.png",
        f"{SNAP}/Ok Game (USA).png": PNG + b"/Images/000101.png",
        f"{SNAP}/No Img (USA).png": PNG + b"/Images/000200.png",
    }
    assert ("game", 11) not in api.calls  # the wrong dump never reaches GetGame


def test_plan_keeps_existing_under_any_name_unless_replace():
    hashes, playlists, api = _thumb_setup()
    kinds = ra_audit.THUMB_KINDS[:2]
    # the box art exists under the short label, the snap as a .jpg under the file name
    existing = {f"{BOX}/Ok Game.png", f"{SNAP}/ok.jpg"}
    rows, files = ra_audit.plan_thumbnails(playlists[:1], hashes, existing, api, kinds)
    assert _results(rows) == {("Ok Game (USA)", "boxart"): "kept", ("Ok Game (USA)", "snap"): "kept"}
    assert files == {} and api.calls == []
    rows, files = ra_audit.plan_thumbnails(playlists[:1], hashes, existing, api, kinds, replace=True)
    assert _results(rows) == {("Ok Game (USA)", "boxart"): "replaced", ("Ok Game (USA)", "snap"): "replaced"}
    # where RetroArch looks first: the same name, as .png (tried before .jpg)
    assert set(files) == {f"{BOX}/Ok Game.png", f"{SNAP}/ok.png"}


def test_plan_titles_only_when_asked():
    hashes, playlists, api = _thumb_setup()
    rows, files = ra_audit.plan_thumbnails(playlists[:1], hashes, set(), api, ra_audit.THUMB_KINDS)
    assert f"{GBA}/Named_Titles/Ok Game (USA).png" in files


def _png_opener(calls):
    def opener(request):
        calls.append(request.full_url)
        if "API_GetGameList" in request.full_url:
            return json.dumps([{"ID": 10, "Title": "Ok Game", "NumAchievements": 5, "Hashes": ["a" * 32]}]).encode()
        if "API_GetGame.php" in request.full_url:
            return json.dumps({"Title": "Ok Game", "ImageBoxArt": "/Images/000100.png", "ImageIngame": "/Images/000101.png", "ImageTitle": "/Images/000102.png"}).encode()
        return PNG + request.full_url.encode()

    return opener


def _card_files(tmp_path):
    hashes, playlists, _ = _thumb_setup()
    (tmp_path / "h.json").write_text(json.dumps(hashes))
    pl = tmp_path / "playlists"
    pl.mkdir()
    (pl / f"{GBA}.lpl").write_text(json.dumps({"version": "1.5", "base_content_directory": ROOT, "items": [playlists[0][1]]}))
    return pl


def test_thumbnails_command_writes_folder_and_skips_existing(tmp_path, monkeypatch):
    calls = []
    real_client = ra_audit.Client
    monkeypatch.setattr(ra_audit, "Client", lambda u, k: real_client(u, k, _png_opener(calls), sleep=lambda s: None))
    monkeypatch.setenv("RA_USER", "user")
    monkeypatch.setenv("RA_API_KEY", "SECRETKEY")
    pl = _card_files(tmp_path)
    thumbs = tmp_path / "thumbnails"
    (thumbs / BOX).mkdir(parents=True)
    (thumbs / BOX / "Ok Game (USA).png").write_bytes(b"old")
    args = ["thumbnails", str(tmp_path / "h.json"), "--playlists", str(pl), "--thumbnails", str(thumbs), "--cache", str(tmp_path / "cache")]
    assert ra_audit.main(args) == 0
    assert (thumbs / BOX / "Ok Game (USA).png").read_bytes() == b"old"
    assert (thumbs / SNAP / "Ok Game (USA).png").read_bytes().startswith(ra_audit.PNG_MAGIC)
    # the image download carries no key; nothing cached carries it
    media = [c for c in calls if c.startswith(ra_audit.MEDIA_URL)]
    assert media == [ra_audit.MEDIA_URL + "/Images/000101.png"]
    for f in (tmp_path / "cache").rglob("*"):
        if f.is_file():
            assert b"SECRETKEY" not in f.read_bytes()
    report = (tmp_path / "thumbnails.csv").read_text(encoding="utf-8")
    assert "kept" in report and "created" in report and "SECRETKEY" not in report
    assert ra_audit.main(args + ["--replace"]) == 0
    assert (thumbs / BOX / "Ok Game (USA).png").read_bytes().startswith(ra_audit.PNG_MAGIC)


def test_thumbnails_command_tar_with_existing_list(tmp_path, monkeypatch):
    import tarfile

    monkeypatch.setattr(ra_audit, "Client", _real)
    monkeypatch.setenv("RA_USER", "user")
    monkeypatch.setenv("RA_API_KEY", "KEY")
    pl = _card_files(tmp_path)
    existing = tmp_path / "existing.txt"
    existing.write_text(f"./{BOX}/Ok Game (USA).png\n")
    tar = tmp_path / "new.tar"
    assert ra_audit.main(["thumbnails", str(tmp_path / "h.json"), "--playlists", str(pl), "--tar", str(tar), "--existing", str(existing), "--cache", str(tmp_path / "cache")]) == 0
    with tarfile.open(tar) as t:
        assert t.getnames() == [f"{SNAP}/Ok Game (USA).png"]
    assert ra_audit.main(["thumbnails", str(tmp_path / "h.json"), "--playlists", str(pl), "--tar", str(tar)]) == 2  # needs --existing


_REAL_CLIENT = ra_audit.Client


def _real(u, k):
    return _REAL_CLIENT(u, k, _png_opener([]), sleep=lambda s: None)


def test_media_accepts_only_image_paths_and_png():
    client = ra_audit.Client("u", "KEY", lambda r: PNG, sleep=lambda s: None)
    assert client.media("/Images/000100.png") == PNG
    for bad in ("/Images/../x.png", "https://evil/Images/1.png", "/Images/1.jpg", ""):
        with pytest.raises(ra_audit.RAError):
            client.media(bad)
    with pytest.raises(ra_audit.RAError):
        ra_audit.Client("u", "KEY", lambda r: b"<html>", sleep=lambda s: None).media("/Images/1.png")


# ---- thumbnails: review of #126 ------------------------------------------------------------


def _item(f, label, db=f"{GBA}.lpl"):
    return (f"{GBA}.lpl", {"path": f"{ROOT}/GBA/{f}.zip#{f}.gba", "label": label, "db_name": db}, ROOT)


def _dup_setup():
    hashes = _hashes(("GBA/v10.zip", "gba", "v10.gba", "a" * 32), ("GBA/v11.zip", "gba", "v11.gba", "b" * 32), ("GBA/eu.zip", "gba", "eu.gba", "d" * 32), ("GBA/other.zip", "gba", "other.gba", "e" * 32))
    games = {5: [
        {"ID": 10, "Title": "Tetris", "NumAchievements": 5, "Hashes": ["a" * 32, "d" * 32]},
        {"ID": 20, "Title": "Tetris DX", "NumAchievements": 5, "Hashes": ["e" * 32]},
    ]}
    img = {"ImageBoxArt": "/Images/000100.png", "ImageIngame": "/Images/000101.png", "ImageTitle": "/Images/000102.png"}
    return hashes, ThumbApi(games, {10: img, 20: {**img, "ImageBoxArt": "/Images/000200.png"}})


def test_same_label_wrong_dump_is_a_conflict_not_its_image():
    hashes, api = _dup_setup()
    playlists = [_item("v10", "Tetris (World)"), _item("v11", "Tetris (World)")]  # v1.1 is a wrong dump
    rows, files = ra_audit.plan_thumbnails(playlists, hashes, set(), api, ra_audit.THUMB_KINDS[:1])
    assert [r["result"] for r in rows] == ["name-conflict", "not-recognised"]
    assert files == {}


def test_same_label_same_game_writes_once_and_different_games_conflict():
    hashes, api = _dup_setup()
    rows, files = ra_audit.plan_thumbnails([_item("v10", "Tetris (World)"), _item("eu", "Tetris (World)")], hashes, set(), api, ra_audit.THUMB_KINDS[:1])
    assert [r["result"] for r in rows] == ["created", "same-file"]
    assert list(files) == [f"{BOX}/Tetris (World).png"]
    rows, files = ra_audit.plan_thumbnails([_item("v10", "Tetris (World)"), _item("other", "Tetris (World)")], hashes, set(), api, ra_audit.THUMB_KINDS[:1])
    assert [r["result"] for r in rows] == ["name-conflict", "name-conflict"] and files == {}


def test_new_file_never_shadows_what_an_entry_shows_today():
    hashes, api = _dup_setup()
    # v11's ROM is "Tetris (USA).gba" and RetroArch shows it "Tetris Classic.png" today (its
    # short label). It tries its file name first, so a new "Tetris (USA).png" written for
    # another game labelled "Tetris (USA)" would take over its picture.
    hashes["entries"][1]["inner"] = "Tetris (USA).gba"
    keep = (f"{GBA}.lpl", {"path": f"{ROOT}/GBA/v11.zip#Tetris (USA).gba", "label": "Tetris Classic (USA)", "db_name": f"{GBA}.lpl"}, ROOT)
    other = _item("other", "Tetris (USA)")
    existing = {f"{BOX}/Tetris Classic.png"}
    rows, files = ra_audit.plan_thumbnails([keep, other], hashes, existing, api, ra_audit.THUMB_KINDS[:1])
    assert [r["result"] for r in rows] == ["kept", "name-conflict"] and files == {}
    # without that entry, the same game gets its file
    rows, files = ra_audit.plan_thumbnails([other], hashes, existing, api, ra_audit.THUMB_KINDS[:1])
    assert [r["result"] for r in rows] == ["created"] and list(files) == [f"{BOX}/Tetris (USA).png"]


def test_history_and_favorites_playlists_are_skipped(tmp_path):
    for name in ("content_history.lpl", "content_favorites.lpl", f"{GBA}.lpl"):
        (tmp_path / name).write_text(json.dumps({"items": [{"path": "/r/a.gba", "label": name}]}))
    assert [p for p, _, _ in ra_audit.read_playlists(str(tmp_path))] == [f"{GBA}.lpl"]


def test_db_name_with_a_path_is_never_followed(tmp_path):
    hashes, api = _dup_setup()
    for db in ("../../x.lpl", "a/b.lpl", "..\\x.lpl", "..lpl", ".lpl"):
        assert ra_audit.thumbnail_system({"db_name": db}, "p.lpl") == "", db
    rows, files = ra_audit.plan_thumbnails([_item("v10", "Tetris (World)", db="../../x.lpl")], hashes, set(), api, ra_audit.THUMB_KINDS[:1])
    assert rows[0]["result"] == "invalid" and files == {}
    with pytest.raises(ValueError):
        ra_audit.write_thumbnails({"../../x/Named_Boxarts/a.png": PNG}, str(tmp_path / "thumbs"))
    assert not (tmp_path / "x").exists()


def test_media_has_its_own_shorter_spacing():
    sleeps, now = [], [0.0]
    client = ra_audit.Client("u", "KEY", lambda r: PNG if "Images" in r.full_url else b"[]", sleep=sleeps.append, clock=lambda: now[0])
    client.call("API_GetGameList.php", {"i": 1})
    client.media("/Images/1.png")  # another host: no wait for the API call
    client.media("/Images/2.png")
    client.call("API_GetGameList.php", {"i": 1})
    assert sleeps == [ra_audit.Client.MEDIA_INTERVAL, ra_audit.Client.MIN_INTERVAL]
