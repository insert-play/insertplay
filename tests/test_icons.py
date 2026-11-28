import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "py_modules"))

from insertplay_decky import icons  # noqa: E402

GUID = "0f8fad5b-d9cb-469f-a165-70867728950e"


def vdf(entries):
    """Binary `shortcuts.vdf`, in the format Steam writes."""

    def string(key, value):
        return b"\x01" + key.encode() + b"\x00" + value.encode() + b"\x00"

    out = b"\x00shortcuts\x00"
    for index, entry in enumerate(entries):
        appid, icon = entry[:2]
        launch = entry[2] if len(entry) > 2 else ""
        out += b"\x00" + str(index).encode() + b"\x00"
        out += b"\x02appid\x00" + struct.pack("<i", struct.unpack("<i", struct.pack("<I", appid))[0])
        out += string("AppName", f"app {index}") + string("icon", icon) + string("LaunchOptions", launch)
        out += b"\x00tags\x00\x08"
        out += b"\x07LastPlayTime\x00" + struct.pack("<Q", 0)
        out += b"\x08"
    return out + b"\x08\x08"


def test_account_id_and_vdf_path():
    assert icons.account_id("76561198068701803") == 108436075
    path = icons.shortcuts_vdf("/steam", "76561198068701803")
    assert path == os.path.join("/steam", "userdata", "108436075", "config", "shortcuts.vdf")
    with pytest.raises(ValueError):
        icons.account_id("12")


def test_shortcut_icons_reads_appid_and_icon(tmp_path):
    path = tmp_path / "shortcuts.vdf"
    path.write_bytes(vdf([(2483608115, ""), (4175769179, "/grid/4175769179_icon.png")]))
    assert icons.shortcut_icons(str(path)) == {2483608115: "", 4175769179: "/grid/4175769179_icon.png"}


def test_target_path_keeps_same_content_and_renames_new_content(tmp_path):
    src = tmp_path / "icon.PNG"
    src.write_bytes(b"one")
    first = icons.target_path("", str(src), GUID, str(tmp_path), now=lambda: 1.0)
    assert os.path.dirname(first) == str(tmp_path) and first.endswith(".png")
    assert os.path.basename(first).startswith(f"{GUID}-{icons.content_hash(str(src))}-")
    open(first, "wb").close()
    # same content already applied: the current path, nothing to do
    assert icons.target_path(first, str(src), GUID, str(tmp_path), now=lambda: 2.0) == first
    # an old-format copy (no generation) with the same content also counts
    legacy = f"{tmp_path}/{GUID}-{icons.content_hash(str(src))}.png"
    open(legacy, "wb").close()
    assert icons.target_path(legacy, str(src), GUID, str(tmp_path)) == legacy
    src.write_bytes(b"two")
    second = icons.target_path(first, str(src), GUID, str(tmp_path), now=lambda: 2.0)
    assert second != first


def test_target_path_back_to_old_content_gets_a_new_path(tmp_path):
    """A → B → A: Steam doesn't reread a path already loaded in the session (PR #18 review)."""
    src = tmp_path / "icon.png"
    src.write_bytes(b"A")
    a = icons.target_path("", str(src), GUID, str(tmp_path), now=lambda: 1.0)
    src.write_bytes(b"B")
    b = icons.target_path(a, str(src), GUID, str(tmp_path), now=lambda: 2.0)
    src.write_bytes(b"A")
    again = icons.target_path(b, str(src), GUID, str(tmp_path), now=lambda: 3.0)
    assert len({a, b, again}) == 3


def test_target_path_skips_an_existing_file(tmp_path):
    src = tmp_path / "icon.png"
    src.write_bytes(b"A")
    taken = icons.target_path("", str(src), GUID, str(tmp_path), now=lambda: 1.0)
    open(taken, "wb").close()
    assert icons.target_path("", str(src), GUID, str(tmp_path), now=lambda: 1.0) != taken


@pytest.mark.parametrize(
    "current, expected",
    [
        (None, True),  # shortcut just created, not in shortcuts.vdf yet
        ("", True),  # no icon
        ("/icons/old.png", True),  # old version written by the plugin
        ("/icons/new.png", True),  # VDF points at an own file, but the copy is missing
        ("/home/deck/.local/share/Steam/userdata/1/config/grid/7_icon.png", False),  # the user's
        ("/run/media/deck/Card/icon.png", False),
    ],
)
def test_plan_only_replaces_missing_or_own_icons(current, expected):
    assert icons.plan(current, "/icons/new.png", "/icons") is expected


def test_plan_repairs_a_referenced_icon_whose_file_is_missing(tmp_path):
    target = tmp_path / "icons" / "new.png"
    target.parent.mkdir()
    assert icons.plan(str(target), str(target), str(target.parent)) is True
    target.write_bytes(b"png")
    assert icons.plan(str(target), str(target), str(target.parent)) is False


def test_target_path_replaces_a_missing_referenced_copy(tmp_path):
    source = tmp_path / "source.png"
    source.write_bytes(b"A")
    icons_dir = tmp_path / "icons"
    icons_dir.mkdir()
    current = str(icons_dir / f"{GUID}-ca978112ca1b-deadbeef.png")
    assert icons.target_path(current, str(source), GUID, str(icons_dir), now=lambda: 1.0) != current


def test_stage_copies_once(tmp_path):
    src = tmp_path / "icon.png"
    src.write_bytes(b"png")
    target = tmp_path / "icons" / "x.png"
    icons.stage(str(src), str(target))
    assert target.read_bytes() == b"png"
    src.write_bytes(b"changed")
    icons.stage(str(src), str(target))
    assert target.read_bytes() == b"png"
    assert os.listdir(tmp_path / "icons") == ["x.png"]


def test_referenced_icons_reads_every_account(tmp_path):
    for account, icon in (("1", "/icons/a.png"), ("2", "/icons/b.png")):
        config = tmp_path / "userdata" / account / "config"
        config.mkdir(parents=True)
        (config / "shortcuts.vdf").write_bytes(vdf([(2483608115, icon), (4175769179, "")]))
    expected = {os.path.normpath("/icons/a.png"), os.path.normpath("/icons/b.png")}
    assert icons.referenced_icons(str(tmp_path)) == expected


def test_referenced_icons_raises_on_a_broken_vdf(tmp_path):
    config = tmp_path / "userdata" / "1" / "config"
    config.mkdir(parents=True)
    (config / "shortcuts.vdf").write_bytes(b"\x09garbage")
    with pytest.raises(Exception):
        icons.referenced_icons(str(tmp_path))


def test_prune_keeps_only_paths_in_use(tmp_path):
    for name in ("a.png", "b.png", "c.png.tmp"):
        (tmp_path / name).write_bytes(b"x")
    removed = icons.prune(str(tmp_path), {str(tmp_path / "a.png")})
    assert sorted(removed) == ["b.png", "c.png.tmp"]
    assert os.listdir(tmp_path) == ["a.png"]


def test_prune_without_folder_is_noop(tmp_path):
    assert icons.prune(str(tmp_path / "missing"), set()) == []


def test_plugin_shortcuts_and_duplicates_are_grouped_by_guid(tmp_path):
    path = tmp_path / "shortcuts.vdf"
    options = f"/run/media/card/insertplay-start.sh --guid {GUID}"
    path.write_bytes(vdf([(2483608115, "", options), (4175769179, "", options), (3000000000, "", "--guid other")]))
    grouped = icons.plugin_shortcuts(str(path))
    assert [item["appid"] for item in grouped[GUID]] == [2483608115, 4175769179]
    keep = {GUID: {"appid": 4175769179}}
    assert icons.duplicate_shortcuts(str(path), keep) == [2483608115]
