"""The shortcut's launch line with the save sync wrapper (docs/remote-library.md#launch-hook).

    exe:      /bin/bash
    options:  "<wrapper>" <key> "<game folder>" -- "/bin/bash" <the card's options>

The card and its manifest stay as they are: only the shortcut's options change.
"""
import os

UNSAFE = ('"', "$", "`", "\\", "\n", "\r")
SHELLS = ("bash", "sh")


def wrap(exe: str, options: str, key: str, root: str, wrapper: str):
    """(exe, options) with the wrapper in front, or None when the line can't be wrapped
    safely (an exe that is not a shell, or a path Steam's quoting can't carry)."""
    if not exe or not os.path.isabs(exe) or os.path.basename(exe) not in SHELLS:
        return None
    if any(c in s for s in (root, wrapper, exe) for c in UNSAFE):
        return None
    return exe, f'"{wrapper}" {key} "{root}" -- "{exe}" {options}'.rstrip()


def steam_wrap(options: str, key: str, root: str, wrapper: str):
    """Injects the wrapper before Steam's native `%command%`; reversible by `steam_unwrap`.

    With no explicit `%command%`, the user's text is treated as normal arguments after the
    command, matching Steam's usual replacement behavior. Environment/command prefixes with
    `%command%` stay before the wrapper.
    """
    if not key or not key.startswith("steam-") or not key[6:].isdigit():
        return None
    if any(c in s for s in (root, wrapper) for c in UNSAFE):
        return None
    fragment = f'"{wrapper}" {key} "{root}" --'
    if fragment in options:
        return options
    if "%command%" in options:
        return options.replace("%command%", f"{fragment} %command%", 1)
    trailing = options.strip()
    return f"INSERTPLAY_SAVE_COMMAND=1 {fragment} %command%" + (f" {trailing}" if trailing else "")


def steam_unwrap(options: str, key: str, root: str, wrapper: str):
    """Removes only this exact InsertPlay wrapper fragment, preserving later user edits."""
    if not key or not key.startswith("steam-") or any(c in s for s in (root, wrapper) for c in UNSAFE):
        return options
    fragment = f'"{wrapper}" {key} "{root}" --'
    implicit = f"INSERTPLAY_SAVE_COMMAND=1 {fragment} %command%"
    if implicit in options:
        return options.replace(implicit, "", 1).lstrip()
    explicit = f"{fragment} %command%"
    return options.replace(explicit, "%command%", 1) if explicit in options else options
