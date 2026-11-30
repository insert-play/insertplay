"""Reading the card's manifest and identity.

Placeholder `{SD_ROOT}`, artwork with fallback and `--guid` appended to the launch
options. Read-only: the plugin never writes the manifest or the identity; cards are
prepared by hand (docs/card-format.md, card-template/).
"""
import json
import os
import re

from .cards import LEGACY_DIR, manifest_path

IDENTITY_NAME = "shortcut-identity.json"
GUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
SD_ROOT = "{SD_ROOT}"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

# Kinds Steam accepts in SetCustomArtworkForApp. The icon is separate: Steam
# stores only its path (SetShortcutIcon), so it is copied to the SSD (icons.py).
ARTWORK_KINDS = ("capsule", "hero", "logo", "horizontal")


class CardError(Exception):
    pass


def _read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        raise CardError(f"could not read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise CardError(f"{path} is not a JSON object")
    return data


def _get(data: dict, key: str):
    """Keys are case-insensitive, as in the cards the legacy CLI wrote: `appName` and `AppName` both work."""
    if key in data:
        return data[key]
    lowered = key.lower()
    for k, v in data.items():
        if k.lower() == lowered:
            return v
    return None


def resolve_placeholder(value: str, sd_root: str) -> str:
    return (value or "").replace(SD_ROOT, sd_root)


def read_guid(mount: str) -> str:
    for path in (os.path.join(mount, IDENTITY_NAME), os.path.join(mount, LEGACY_DIR, IDENTITY_NAME)):
        if os.path.isfile(path):
            guid = str(_get(_read_json(path), "guid") or "").strip()
            if not GUID_RE.match(guid):
                raise CardError(f"invalid guid in {path}: {guid!r}")
            return guid.lower()
    raise CardError(f"{IDENTITY_NAME} not found; see docs/card-format.md in the InsertPlay repository")


def _artwork_path(mount: str, value, kind: str):
    if value:
        replaced = resolve_placeholder(str(value), mount).strip()
        path = replaced if os.path.isabs(replaced) else os.path.join(mount, replaced)
        if os.path.isfile(path):
            return os.path.normpath(path)
    for fallback in (os.path.join(mount, "steam-artwork", f"{kind}.png"),
                     os.path.join(mount, LEGACY_DIR, "steam-artwork", f"{kind}.png")):
        if os.path.isfile(fallback):
            return os.path.normpath(fallback)
    return None


def _slug(value):
    """`platform` and `emulator`: a short lowercase word, or `None`. The known values are
    in docs/card-format.md; an unknown one is kept, since the plugin only displays it."""
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    return value if SLUG_RE.match(value) else None


def _game_id(value):
    """RetroAchievements GameID: integer > 0. `true` and "5613" are not accepted."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


COMPATIBILITY_VALUES = ("unknown", "playable", "approved")


def _compatibility(value):
    """Compatibility value authored by the game owner; bad/old metadata is unknown."""
    return value if isinstance(value, str) and value in COMPATIBILITY_VALUES else "unknown"


# Subsets per card: more than this is surely a mistake, and each one is one RA request.
MAX_SUBSETS = 10


def _subset_ids(value, game_id: int) -> list:
    """RetroAchievements subsets (issue #30): each one is its own RA game whose
    `ParentGameID` is the card's game, shown as one more achievement set in Steam. RA has no
    endpoint from a game to its subsets, so the card lists them. Invalid items, repeats and
    the main GameID itself are dropped; the order is kept (it is the order of the sets)."""
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        sid = _game_id(item)
        if sid and sid != game_id and sid not in out:
            out.append(sid)
    return out[:MAX_SUBSETS]


def read_game(data: dict):
    """Optional `game` block (issue #24): which game and emulator the card holds. An
    invalid value becomes `None` without refusing the card: the shortcut still works."""
    game = _get(data, "game")
    if not isinstance(game, dict):
        return None
    ra = _get(game, "retroAchievements")
    game_id = _game_id(_get(ra, "gameId")) if isinstance(ra, dict) else None
    achievements = None
    if game_id:
        achievements = {"gameId": game_id}
        subsets = _subset_ids(_get(ra, "subsetGameIds"), game_id)
        if subsets:
            achievements["subsetGameIds"] = subsets
    return {
        "platform": _slug(_get(game, "platform")),
        "emulator": _slug(_get(game, "emulator")),
        "retroAchievements": achievements,
        "deckCompatibility": _compatibility(_get(game, "deckCompatibility")),
        "machineCompatibility": _compatibility(_get(game, "machineCompatibility")),
    }


def load_card(mount: str) -> dict:
    """Everything the frontend needs to create or update this card's shortcut."""
    path = manifest_path(mount)
    if not path:
        raise CardError(f"manifest not found in {mount}")
    data = _read_json(path)
    shortcut = _get(data, "shortcut")
    if not isinstance(shortcut, dict):
        raise CardError(f"{path} has no 'shortcut' object")
    app_name = str(_get(shortcut, "appName") or "").strip()
    launch = _get(shortcut, "launch")
    if not app_name or not isinstance(launch, dict) or not _get(launch, "exe"):
        raise CardError(f"{path} needs shortcut.appName and shortcut.launch.exe")

    guid = read_guid(mount)
    args = resolve_placeholder(str(_get(launch, "args") or ""), mount).strip()
    launch_options = f"{args} --guid {guid}" if args else f"--guid {guid}"
    artwork_def = _get(shortcut, "artwork") or {}
    artwork = {}
    for kind in ARTWORK_KINDS:
        found = _artwork_path(mount, _get(artwork_def, kind) if isinstance(artwork_def, dict) else None, kind)
        if found:
            artwork[kind] = found
    icon = _artwork_path(mount, _get(artwork_def, "icon") if isinstance(artwork_def, dict) else None, "icon")

    return {
        "guid": guid,
        "appName": app_name,
        "exe": resolve_placeholder(str(_get(launch, "exe")), mount),
        "startDir": resolve_placeholder(str(_get(launch, "startDir") or mount), mount),
        "launchOptions": launch_options,
        "artwork": artwork,
        "icon": icon,
        "game": read_game(data),
    }
