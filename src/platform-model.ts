// Platform badge (issue #108): which platform each library game is from, and how its badge
// looks. No imports, so `node --test` runs it as is. The drawing is in steam-badges.tsx and
// the icon paths in platform-icons.ts (generated from assets/platform-icons/).
//
// A new platform = one row below, plus an SVG in assets/platform-icons/ when no existing
// icon fits. A card whose `game.platform` is not in the table gets no badge.

export interface PlatformBadge {
  /** `game.platform` of the card, or "steam" for Steam's own games. */
  id: string;
  /** Shown in the badge's title: "Plataforma: <name>". */
  name: string;
  /** File name in assets/platform-icons/, without `.svg`. */
  icon: string;
  /** Short text after the icon: the generation of a family that shares one icon. */
  suffix: string;
  /** Icon height in px inside the 20 px badge. Tuned by eye on the Deck and on the Steam
   *  Machine: wordmarks (Wii) look heavier and boxed logos (GOG, Epic) lighter than the rest. */
  height: number;
}

type Row = Omit<PlatformBadge, "id">;
const row = (name: string, icon: string, suffix = "", height = 16): Row => ({ name, icon, suffix, height });

export const PLATFORMS: Readonly<Record<string, Row>> = {
  steam: row("Steam", "steam"),
  gog: row("GOG", "gog", "", 19),
  windows: row("Windows", "windows", "", 14),
  epic: row("Epic Games", "epic", "", 19),
  gc: row("GameCube", "gc"),
  wii: row("Wii", "wii", "", 12),
  wiiu: row("Wii U", "wiiu", "", 12),
  switch: row("Switch", "switch"),
  switch2: row("Switch 2", "switch", "2"),
  ps1: row("PlayStation", "playstation", "1"),
  ps2: row("PlayStation 2", "playstation", "2"),
  ps3: row("PlayStation 3", "playstation", "3"),
  ps5: row("PlayStation 5", "playstation", "5"),
  xbox360: row("Xbox 360", "xbox", "360"),
  xboxone: row("Xbox One", "xbox", "ONE"),
};

export function platformBadge(id: string | null | undefined): PlatformBadge | null {
  const found = id && Object.prototype.hasOwnProperty.call(PLATFORMS, id) ? PLATFORMS[id] : undefined;
  return found && id ? { id, ...found } : null;
}

/** Platform of a shortcut the plugin did not create, from its executable as Steam stores it
 *  (quoted). Only PS5 Remote Play through Asobi for now: `"…/steamapps/common/Asobi/asobideck"`. */
export function platformOfExe(exe: string | undefined): string | null {
  const path = (exe ?? "").trim().replace(/^"|"$/g, "");
  return /(^|\/)asobideck$/.test(path) ? "ps5" : null;
}

export interface PlatformLookupDeps {
  kind(appid: number): "steam" | "shortcut" | null;
  exe(appid: number): Promise<string | undefined>;
  /** A pending executable arrived: redraw. */
  changed(): void;
  now?(): number;
}

/** After a failed executable read (Steam still loading), try again only after this long. */
export const EXE_RETRY_MS = 30_000;

/** `lookup(appid)`: the badge, `null` for none, `undefined` while the executable of an unknown
 *  shortcut is being read (`changed` is called when it arrives). The plugin's own shortcuts
 *  come from `setOwn`, by source; the source registered first that knows the appid wins, even with `null`
 *  (an InsertPlay card without `game.platform` is not looked up by executable). */
export function createPlatformLookup(deps: PlatformLookupDeps) {
  const own = new Map<string, Map<number, string | null>>();
  const exes = new Map<number, string | null>();
  const failed = new Map<number, number>();
  const pending = new Set<number>();
  const now = deps.now ?? Date.now;

  function ownPlatform(appid: number): string | null | undefined {
    for (const source of own.values()) if (source.has(appid)) return source.get(appid) ?? null;
    return undefined;
  }

  function lookup(appid: number): PlatformBadge | null | undefined {
    const mine = ownPlatform(appid);
    if (mine !== undefined) return platformBadge(mine);
    const kind = deps.kind(appid);
    if (kind === "steam") return platformBadge("steam");
    if (kind !== "shortcut") return null;
    if (exes.has(appid)) return platformBadge(exes.get(appid));
    if (pending.has(appid)) return undefined;
    if (now() - (failed.get(appid) ?? -Infinity) < EXE_RETRY_MS) return null;
    pending.add(appid);
    void deps.exe(appid).then(
      (exe) => {
        pending.delete(appid);
        if (exe === undefined) failed.set(appid, now());
        else exes.set(appid, platformOfExe(exe));
        deps.changed();
      },
      () => {
        pending.delete(appid);
        failed.set(appid, now());
        deps.changed();
      },
    );
    return undefined;
  }

  return {
    lookup,
    /** Replaces one source's appid → platform map ("registry", "library"…). A source keeps
     *  the priority of its first registration. */
    setOwn(source: string, platforms: Map<number, string | null>): void {
      own.set(source, platforms);
    },
  };
}
