# tools/

Helper tools for the machine you develop on (Windows). They are not part of the plugin and are not shipped in the release zip. The tools that talk to the Steam Deck / Steam Machine live in [`../scripts/`](../scripts) (see [`../docs/development.md`](../docs/development.md)).

## Configuration

Settings that change from one machine to another live in `tools/.env`, which is **not versioned** (it is in `.gitignore`). The versioned template is [`.env.example`](.env.example).

```powershell
Copy-Item tools\.env.example tools\.env
notepad tools\.env
```

Each variable is explained in the template, with the PowerShell command that finds its value. Lines are `KEY=VALUE`; `#` starts a comment. A command-line parameter always overrides the `.env` value.

## wsl-disk.ps1: use a Linux-formatted USB disk from Windows

Mounts a USB disk formatted with a Linux filesystem (ext4, btrfs, ...) through WSL2 and gives it its **own drive letter**, so Explorer shows only that disk. It was written to evaluate ext4 for the Remote Library server's data disk (see [`../docs/remote-library.md`](../docs/remote-library.md)): Windows cannot read ext4 natively, and this makes plugging the disk into the PC for a bulk copy practical.

```powershell
.\tools\wsl-disk.ps1 mount      # one UAC prompt; the disk appears as a drive letter (default: first free from X)
.\tools\wsl-disk.ps1 status     # disk found? letter? keep-alive running? real free space
.\tools\wsl-disk.ps1 unmount    # one UAC prompt; afterwards it is safe to unplug
```

Run it from a normal (non-admin) PowerShell. Add `-ReadWrite` (or `WSL_DISK_READWRITE=true`) to mount read-write; the default is read-only.

### Requirements

- Windows 11 with WSL2 and one Linux distro installed (`wsl -l -v`).
- **Developer Mode** on (Settings > System > For developers), so the symlink can be created without admin.
- The disk's filesystem must be supported by the WSL kernel (ext4 is; check others with `wsl -- cat /proc/filesystems`).
- The disk must be an **external USB data disk**. The script refuses internal and system disks.

### How it works

1. `wsl --mount \\.\PHYSICALDRIVE<n> --partition <p> --type <fs> --name <name>` attaches and mounts the partition inside WSL at `/mnt/wsl/<name>`. This is the only step that needs admin, so the script re-launches itself elevated just for it. The disk is found by serial number, because the drive number changes between plugs.
2. A hidden `sleep infinity` keeps the distro alive. Without it WSL idles the distro out and the mount disappears.
3. A directory symlink `%LOCALAPPDATA%\wsl-disk\<name>` points to `\\wsl.localhost\<distro>\mnt\wsl\<name>`, and `subst` turns that link into a drive letter.

Why the symlink and `subst`: `net use` only accepts the distro **root** (`\\wsl.localhost\<distro>`, error 64 on subfolders). Mapping that root would put the whole distro (and its virtual disk) behind the letter, with its free space instead of the disk's. This way the letter contains only the disk.

### Things to know

- **The letter is per session.** `subst` letters disappear on reboot or logoff. Run `mount` again.
- **The drive icon looks "disconnected".** Cosmetic: Explorer treats the letter as a network drive because the link target is a `\\wsl.localhost` path. The contents open normally.
- **Free space in Explorer is the real disk's**; `status` and `mount` also print `df` from inside Linux.
- **Safety:** the script only removes the letter and the link it created itself, never another drive's letter, and refuses to delete a real folder that happens to have the link's name. It never formats or writes to the disk.
- Apps running as administrator do not see `subst` letters (Windows behaviour).
- Always unmount before unplugging. If `unmount` fails, close Explorer windows and programs that have the drive open and try again.
- Do not look for the disk at `/mnt/<name>` (not `/mnt/wsl/<name>`): a plain `mount` run from a `wsl` command lands in a mount namespace that `\\wsl.localhost` does not see, so the folder looks empty.

### Status

Exercised end to end: `mount`, `status` and `unmount` on a btrfs SSD (read-only), and ext4 read-write on 1 TB and 2 TB USB HDDs, including formatting (`mkfs.ext4` run inside WSL on the attached disk) and a ~180 GiB `rsync` from inside WSL. See [server/README.md](../server/README.md#moving-the-library-to-another-disk-ntfs-to-ext4) for the copy and speed notes.

- **Writing through the letter is slow**: `\\wsl.localhost` (9P) costs ~6 ms per file and has no flush. For big copies run `rsync` inside WSL against `/mnt/wsl/<name>`; use the letter to browse.
- **If a disk shows I/O retries, try a USB port of the CPU's controller** (usually the rear ones) instead of a chipset port.
- **Several disks**: change the serial in `.env`; the script refuses anything that is not a USB disk or that holds Windows.
- **Known bug**: `unmount` can print "Safe to unplug" even when detaching failed. Run `status` and check the disk is gone before pulling the cable.

## ra-audit/ra_audit.py: which ROMs RetroAchievements recognises

RetroAchievements (RA) identifies a game by a hash of the ROM file, not by its name: a ROM whose dump RA does not know gets no achievements, even if the game has them. This tool lists, for a ROM folder, which ROMs RA recognises and which don't, and can then remove the ones you don't want. It is meant to be run again whenever the ROM collection changes.

Standard library only (plus the `7z` command for `.7z` files); the hashing step also runs on SteamOS's `python3`. It does not touch the plugin.

### Setup

Put your RA user and Web API key (retroachievements.org > Settings > Keys) in `tools/.env`:

```
RA_USER=YourUser
RA_API_KEY=...
```

### On a Deck/Machine card (the usual way)

```powershell
node scripts/deck.mjs ra-audit                 # finds /run/media/deck/*/steamapps/common/RetroArch/roms
node scripts/deck.mjs ra-audit "/run/media/deck/<card>/roms" --label mycard   # another folder
node scripts/deck.mjs ra-audit-delete          # dry run: what would be removed
node scripts/deck.mjs ra-audit-delete --yes    # removes them (needs --confirm-prod on the Machine)
```

`ra-audit` sends the script to the device, hashes there (about 8 minutes for 1,100 zipped ROMs on an SD card; nothing goes over Wi-Fi but the hashes), brings `hashes.json` back and writes the report in `out/ra-audit/<label>/` (label = card label by default). It changes nothing on the device. `--refresh` ignores the 7-day cache of RA's lists (`out/ra-audit/cache/`).

### Anywhere else

```bash
python tools/ra-audit/ra_audit.py hash <roms dir> -o hashes.json
python tools/ra-audit/ra_audit.py report hashes.json -o out/ra-audit/mine [--dedupe] [--prefer-regions USA,World,Europe,Brazil,Japan]
python tools/ra-audit/ra_audit.py delete out/ra-audit/mine/unsupported.txt --root <roms dir> [--playlists <RetroArch playlists dir>] [--yes]
```

### Report

`report.md` (summary per system and one table per category), `report.csv` (one row per ROM) and `unsupported.txt` (everything that is not `ok`). Categories:

| Category | Meaning | What to do |
|---|---|---|
| `ok` | RA recognises the dump and the game has achievements | keep |
| `wrong-dump` | the title matches an RA game with achievements, but not this file | get one of the dumps in the "Dumps RA accepts" column (file name and labels as RA lists them), or remove |
| `no-achievements` | RA knows the dump, but nobody made achievements yet | keep if you like the game; it may get a set later |
| `unsupported` | RA has nothing for the title (often translations, hacks or obscure releases) | remove, or look for the game under another name on retroachievements.org |
| `error` | the file could not be read (broken zip, unknown extension) | check by hand; commented out in `unsupported.txt`, never deleted unless you uncomment it |
| `duplicate` | with `--dedupe`: another copy of a game that stays | delete (it is in the list) |
| `possible-duplicate` | with `--dedupe`: same title as a ROM that stays, not proven by hash | review; it is in the list commented out |

The title match for `wrong-dump` is by name (No-Intro tags and `, The` ignored), so a game RA lists under another name lands in `unsupported`: look it up on the site before deleting.

`unsupported.txt` is the delete list: **edit it before deleting** (remove the lines you want to keep, e.g. the `no-achievements` ones). `delete` refuses the whole list if any line is outside the root or missing, rewrites the `.lpl` playlists without the removed entries (keeping a `.lpl.bak`), and never touches saves or states.

### Duplicates (`--dedupe`)

`--dedupe` (on `report`, or `deck.mjs ra-audit --dedupe`) also looks for extra copies of the same game, per system (GB and GBC never mix):

- **`duplicate`**, proven: the same MD5 twice, or two files RA matched **by hash** to the same RA game (RA puts the regions and revisions of a game under one id, and sequels under different ids).
- **`possible-duplicate`**, only suspected: the same title once the No-Intro tags are removed (`(USA)`, `(Rev 1)`, `[T-En by X]`), when at least one of the files was not matched by hash. It goes to `unsupported.txt` **commented out** (`# ` in front): remove the `# ` to delete it. Measured case: `Super Mario Bros. 2 (Japan)` is The Lost Levels, a different game from the USA one with the same name.
- Sequels are never duplicates: titles are compared exactly and keep their numbers (`Contra` / `Contra 2` / `Contra III`, `Mega Man X` / `X2`). The same rule keeps the `wrong-dump` title match from linking a sequel to the original.

The copy that stays is, in order: the best category (`ok`, `no-achievements`, `wrong-dump`, `unsupported`); a final release over a beta, prototype or demo; the region earliest in `--prefer-regions` (default `USA,World,Europe,Brazil,Japan`; an English translation `[T-En…]` or `(En)` counts as the first); the highest revision; then the file name. The CSV says which file stays (`duplicate_of`) and why (`reason`).

### Thumbnails from RA's images

RetroArch finds a game's thumbnail by its **name** in the playlist and downloads it from libretro-thumbnails, so a game whose name doesn't match that server has no picture. `ra-thumbnails` fills those gaps with RetroAchievements' images (box art → `Named_Boxarts`, in-game screenshot → `Named_Snaps`, title screen → `Named_Titles` with `--titles`), linking each playlist entry to the RA game **by the ROM's hash**:

```powershell
node scripts/deck.mjs ra-thumbnails --label retroarch            # dry run: what would be created
node scripts/deck.mjs ra-thumbnails --label retroarch --yes      # sends them (needs --confirm-prod on the Machine)
```

It uses the `hashes.json` of the last `ra-audit` of that card (run `ra-audit` again if ROMs changed), reads the playlists and the list of existing thumbnails from the device, downloads the images **on the PC** (the key never goes to the device; the images come from `media.retroachievements.org` without it) and sends only the new PNGs, as one tar unpacked into `<RetroArch>/thumbnails/`. It refuses to send while a game is running.

- **Only games RA recognises by hash** (`ok` and `no-achievements`). A `wrong-dump` never gets an image: its link to RA is by title and can point to another game (Super Mario Bros. 2 Japan vs USA).
- **Only what's missing**, unless `--replace`. A thumbnail counts as existing under any name RetroArch would show for the entry, so an existing picture is never shadowed.
- **One file, one game.** RetroArch shows a file for every entry whose names match it. When two entries would share a file name and are different dumps or games (e.g. a recognised `Tetris (World)` and a wrong-dump one), nothing is written there (`name-conflict`); entries of the same RA game share one file (`same-file`).
- History and favorites playlists (`content_*.lpl`) are left out: RetroArch takes their thumbnail folder from the content's folder. A `db_name` that is not a plain folder name is reported as `invalid` and never followed.
- **Names follow RetroArch** (`gfx/gfx_thumbnail_path.c`): folder = the entry's `db_name` without `.lpl`; file = the label with `&*/:`` ` ``"<>?\|` replaced by `_`, plus `.png`. RetroArch tries the content file name, then the label, then the label up to ` (`. `--replace` writes over the one it actually shows.
- RA's box art is smaller than libretro's (about 230×320): a little soft on a large TV. Games without an image on RA (RA's generic `/Images/000002.png`) are listed as `ra-no-image`.
- Report: `out/ra-audit/<label>/thumbnails.csv`, one row per entry and kind: `created`, `replaced`, `kept`, `same-file`, `ra-no-image`, `not-recognised` (RA doesn't know the dump), `not-hashed` (the ROM is not in `hashes.json`), `name-conflict` or `invalid`.
- The card is the one in that label's `hashes.json` (printed as `card:`). `ra-audit` refuses to reuse a label folder for another card: `retroarch` and `Retroarch` are the same folder on Windows, so give the second one its own `--label`.
- Cost: one `API_GetGame` call per game that needs an image (1 s apart, cached 7 days in `out/ra-audit/cache/`) plus its images (cached in `cache/media/`). Measured on the 8 GB card (1,030 entries): 73 without box art and 75 without a screenshot; RA recognised 42 and 46 of them by hash, 88 PNGs, 6.5 MB.

Without `deck.mjs`, on a local RetroArch:

```bash
python tools/ra-audit/ra_audit.py thumbnails hashes.json --playlists <RetroArch>/playlists --thumbnails <RetroArch>/thumbnails [--replace] [--titles]
```

### Hash rules

Ported from rcheevos (`rc_hash.c`): whole-file MD5 for Game Boy / Color / Advance, Mega Drive, Master System and Game Gear; NES/FDS without the 16-byte header (`.unh` is headerless, so its whole file is hashed); SNES without a 512-byte copier header; N64 converted to big-endian (`.z64`) first; Nintendo DS hashes header + ARM9 + ARM7 + icon/title. In a `.zip` or `.7z`, the first entry with a ROM extension is hashed, which is what RetroArch loads. `.7z` needs the 7-Zip command line (`7z`, `7zz` or `7za` on the PATH, or `C:\Program Files\7-Zip\7z.exe`); SteamOS ships `/usr/bin/7z`. Without it, each `.7z` is reported as `error`. Systems are chosen by the ROM's extension (`.bin` and `.md` by the folder name, so a `README.md` is not taken for a Mega Drive ROM). Other systems (PlayStation, CD-based consoles, arcade) are not supported yet.
