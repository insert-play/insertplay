// SD card badge on the capsule of games that are on the inserted card: shortcuts created
// by InsertPlay and Steam games installed in a library on the card.
//
// Second place that touches Steam internals. Kept out of steam.ts because it breaks for
// a different reason: here we depend on the library DOM, not on methods. If Valve changes
// the DOM, the badges disappear and nothing else is affected; hence everything is in try/catch.
//
// Adapted from decky-nonsteam-sync (src/steam-badges.tsx),
// Copyright (c) 2026, JoseArkadio — BSD 3-Clause. Measurements from there that hold here:
// - the visible library lives in a CEF window other than SharedJSContext, where the
//   plugin runs; we find the window via DFL.getGamepadNavigationTrees();
// - Steam remounts the cards when the list scrolls, so a MutationObserver puts the
//   badges back;
// - on the Steam Machine (3840×2160), redrawing on every mutation froze the UI, which
//   restarted in a loop (SIGTRAP every ~80 s). Fix: one pass per frame and
//   geometry read only after all writes.

import type { PlatformBadge } from "./platform-model";
import { PLATFORM_ICON_PATHS } from "./platform-icons";

declare const DFL: any;

const CLASS = "insertplay-badge";
const COMPAT_CLASS = "insertplay-compatibility-badge";
const PLATFORM_CLASS = "insertplay-platform-badge";
const STYLE_ID = "insertplay-badge-style";
const CAPSULES = 'div[role="gridcell"], div[role="listitem"]';

export type Compatibility = "unknown" | "playable" | "approved";
export type CompatibilityPlatform = "deck" | "machine";

let appids = new Set<string>();
let compatibility = new Map<string, Compatibility>();
let compatibilityPlatform: CompatibilityPlatform | null = null;
/** Platform of an appid: the badge, `null` for none, `undefined` while it is being read
 *  (the lookup redraws when it arrives). `null` = platform badges off (setting). */
export type PlatformLookup = (appid: number) => PlatformBadge | null | undefined;
let platformLookup: PlatformLookup | null = null;
let doc: Document | null = null;
let observer: MutationObserver | null = null;
let frame = 0;
/** After stopBadges, nothing draws again. A refresh already on its way (RPC in
 *  flight, flow.ts queue) would recreate the observer and badges next to those of the
 *  next plugin load. Each load brings a fresh module, so the flag never resets. */
let stopped = false;

/** Drawn here, not copied from Font Awesome (which requires attribution): body with the
 *  top-left corner cut off and four contacts. */
const ICON =
  '<svg viewBox="0 0 24 24" aria-hidden="true">' +
  '<path fill="currentColor" d="M9 2h8.5A2.5 2.5 0 0 1 20 4.5v15a2.5 2.5 0 0 1-2.5 2.5h-11A2.5 2.5 0 0 1 4 19.5V7z"/>' +
  '<path fill="rgba(0,0,0,.55)" d="M9.5 4.5h1.5v4H9.5zM12 4.5h1.5v4H12zM14.5 4.5H16v4h-1.5zM17 4.5h1.2v4H17z"/>' +
  "</svg>";

const COMPAT_ICONS: Record<Compatibility, string> = {
  approved:
    '<svg class="insertplay-compat-state" viewBox="0 0 20 20" aria-hidden="true" fill="none"><path fill-rule="evenodd" clip-rule="evenodd" d="M10 19C14.9706 19 19 14.9706 19 10C19 5.02944 14.9706 1 10 1C5.02944 1 1 5.02944 1 10C1 14.9706 5.02944 19 10 19ZM8.33342 11.9222L14.4945 5.76667L16.4556 7.72779L8.33342 15.8556L3.26675 10.7833L5.22786 8.82223L8.33342 11.9222Z" fill="currentColor"/></svg>',
  playable:
    '<svg class="insertplay-compat-state" viewBox="0 0 20 20" aria-hidden="true" fill="none"><path fill-rule="evenodd" clip-rule="evenodd" d="M10 19C14.9706 19 19 14.9706 19 10C19 5.02944 14.9706 1 10 1C5.02944 1 1 5.02944 1 10C1 14.9706 5.02944 19 10 19ZM8.61079 9.44444V15H11.3886V9.44444H8.61079ZM9.07372 8.05245C9.34781 8.23558 9.67004 8.33333 9.99967 8.33333C10.4417 8.33333 10.8656 8.15774 11.1782 7.84518C11.4907 7.53262 11.6663 7.10869 11.6663 6.66667C11.6663 6.33703 11.5686 6.0148 11.3855 5.74072C11.2023 5.46663 10.942 5.25301 10.6375 5.12687C10.3329 5.00072 9.99783 4.96771 9.67452 5.03202C9.35122 5.09633 9.05425 5.25507 8.82116 5.48815C8.58808 5.72124 8.42934 6.01821 8.36503 6.34152C8.30072 6.66482 8.33373 6.99993 8.45988 7.30447C8.58602 7.60902 8.79964 7.86931 9.07372 8.05245Z" fill="currentColor"/></svg>',
  unknown:
    '<svg class="insertplay-compat-state" viewBox="0 0 20 20" aria-hidden="true" fill="none"><path fill-rule="evenodd" clip-rule="evenodd" d="M10 19C14.9706 19 19 14.9706 19 10C19 5.02944 14.9706 1 10 1C5.02944 1 1 5.02944 1 10C1 14.9706 5.02944 19 10 19ZM6.9 7.4a3.1 3.1 0 1 1 4.2 2.9c-.85.35-1.1.8-1.1 1.7H8.3c0-1.55.55-2.55 1.8-3.1a1.35 1.35 0 1 0-1.45-2.2c-.24.22-.4.55-.42.7H6.9Zm1.45 6.45h2.1v2.1h-2.1v-2.1Z" fill="currentColor"/></svg>',
};

/** Device symbols measured in Steam's native optimized-games capsule marker. */
const DEVICE_ICONS: Record<CompatibilityPlatform, string> = {
  deck: '<svg class="insertplay-compat-device" viewBox="0 0 20 20" aria-hidden="true" fill="none"><path opacity=".9" fill-rule="evenodd" clip-rule="evenodd" d="M7.77715 4.30197C10.9241 4.30197 13.4752 6.85305 13.4752 9.99997C13.4752 13.1469 10.9241 15.698 7.77715 15.698V18.8889C12.6864 18.8889 16.666 14.9092 16.666 9.99997C16.666 5.09078 12.6864 1.11108 7.77715 1.11108V4.30197ZM7.77756 13.8889C9.92533 13.8889 11.6664 12.1477 11.6664 9.99997C11.6664 7.8522 9.92533 6.11108 7.77756 6.11108C5.62979 6.11108 3.88867 7.8522 3.88867 9.99997C3.88867 12.1477 5.62979 13.8889 7.77756 13.8889Z" fill="currentColor"/></svg>',
  machine: '<svg class="insertplay-compat-device" viewBox="0 0 20 20" aria-hidden="true" fill="none"><path opacity=".9" fill-rule="evenodd" clip-rule="evenodd" d="M12.9072 9.9993C12.9072 8.39355 11.6052 7.0918 9.99936 7.0918C8.39358 7.09184 7.09186 8.39358 7.0918 9.9993C7.0918 11.555 8.31347 12.8254 9.84978 12.9034L9.99936 12.9072C11.5551 12.9072 12.8256 11.6852 12.9034 10.1489L12.9072 9.9993Z" fill="currentColor"/><path opacity=".9" fill-rule="evenodd" clip-rule="evenodd" d="M16.7002 3C16.8658 3.00006 16.9999 3.13429 17 3.2998V16.7002C16.9999 16.8658 16.8658 16.9999 16.7002 17H3.2998C3.13431 16.9999 3.0001 16.8657 3 16.7002V3.2998C3.00014 3.13435 3.13435 3.00014 3.2998 3H16.7002ZM10 5.51953C7.52551 5.51953 5.51953 7.52551 5.51953 10C5.51953 12.4745 7.52551 14.4805 10 14.4805C12.4745 14.4805 14.4805 12.4745 14.4805 10C14.4805 7.52551 12.4745 5.51953 10 5.51953Z" fill="currentColor"/></svg>',
};

function bigPictureDocument(): Document | null {
  try {
    for (const tree of DFL?.getGamepadNavigationTrees?.() ?? []) {
      const candidate: Document | undefined = tree?.m_window?.document;
      if (candidate?.querySelector(CAPSULES)) return candidate;
    }
  } catch {
    // no DFL or window closed: no badge until the next trigger
  }
  return null;
}

/** appid of the card: `data-id` (measured on the Deck: the home screen exposes it on every card),
 *  then the React props, finally the capsule URL. The URL comes last because store
 *  capsules use a hash in the path, without the appid. */
function appidOf(capsule: Element): string | null {
  const dataId = capsule.getAttribute("data-id");
  if (dataId && !dataId.startsWith("placeholder")) return dataId;
  try {
    for (const el of [capsule, ...Array.from(capsule.querySelectorAll("*"))]) {
      const key = Object.keys(el).find((k) => k.startsWith("__reactProps$"));
      const props = key ? (el as any)[key] : null;
      const found = props?.appid ?? props?.app?.appid ?? props?.overview?.appid ?? props?.children?.props?.app?.appid;
      if (found) return String(found);
    }
  } catch {
    // the props shape changed: the image is what is left
  }
  const src = capsule.querySelector("img")?.getAttribute("src") ?? "";
  return src.match(/\/(?:assets|customimages)\/(\d+)/)?.[1] ?? null;
}

function insertStyle(d: Document): void {
  if (d.getElementById(STYLE_ID)) return;
  const style = d.createElement("style");
  style.id = STYLE_ID;
  // Same look as decky-nonsteam-badges (nearly transparent background with blur): if both
  // plugins are installed, the badges do not clash. The blur was not the cause of the
  // freeze on the Steam Machine; the cause was redrawing on every mutation.
  // LEFT corner: measured on the Deck, on the focused card Steam draws the status icons
  // in the bottom-right corner, over the badge. The left one stays free, and it is also not
  // the default corner of decky-nonsteam-badges (bottom right).
  // The platform badge (#108) sits top-left; when the SD badge moves up to that corner
  // (`data-pos="top"`), the platform badge moves to its right: a sibling selector, so the SD
  // badge is always inserted before it (a `:has` over the whole library cost more per change).
  style.textContent = `.${CLASS}{position:absolute;left:6px;display:flex;padding:4px;border-radius:5px;
    background:#0000002e;backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);
    color:#e9e9e9;z-index:9999;pointer-events:none;line-height:0}
    .${CLASS}[data-pos="bottom"]{bottom:6px}
    .${CLASS}[data-pos="top"]{top:6px}
    .${CLASS} svg{width:clamp(20px,1.6vw,32px);height:clamp(20px,1.6vw,32px)}
    .${COMPAT_CLASS}{display:flex;align-items:center;flex:none;position:absolute;right:6px;bottom:6px;width:max-content;padding:2px;
      border-radius:20px;background:rgba(0,0,0,.7);color:#dcdedf;z-index:9999;pointer-events:none;line-height:0}
    .${COMPAT_CLASS}[data-state="approved"] .insertplay-compat-state{color:#59bf40}
    .${COMPAT_CLASS}[data-state="playable"] .insertplay-compat-state{color:#ffc82c}
    .${COMPAT_CLASS}[data-state="unknown"] .insertplay-compat-state{color:#dcdedf}
    .${COMPAT_CLASS} .insertplay-compat-device,.${COMPAT_CLASS} .insertplay-compat-state{width:20px;height:20px}
    .${PLATFORM_CLASS}{display:flex;align-items:center;gap:3px;position:absolute;left:6px;top:6px;height:20px;
      padding:2px 7px;box-sizing:content-box;border-radius:20px;background:rgba(0,0,0,.7);color:#dcdedf;
      opacity:.95;z-index:9999;pointer-events:none;line-height:0}
    .${PLATFORM_CLASS} svg{flex:none;opacity:.9}
    .${PLATFORM_CLASS} span{font:800 11px/1 "Motiva Sans",Arial,sans-serif;letter-spacing:.02em}
    .${CLASS}[data-pos="top"] ~ .${PLATFORM_CLASS}{left:calc(6px + clamp(20px,1.6vw,32px) + 8px + 4px)}`;
  d.head?.appendChild(style);
}

/** One pass over the visible cards. Returns how many badges are in the document. */
function markAll(d: Document): number {
  const badges: HTMLElement[] = [];
  const capsules = Array.from(d.querySelectorAll(CAPSULES));
  for (const capsule of capsules) {
    const appid = appidOf(capsule);
    const existing = capsule.querySelector<HTMLElement>(`.${CLASS}`);
    if (!appid || !appids.has(appid)) {
      existing?.remove();
      continue;
    }
    // The target is the container of the capsule IMAGE, not the card. Measured against the
    // reference on the Deck home screen: the card includes the title space and extends ~27 px
    // past the visible area, while the capsule stays fully in view.
    const img = capsule.querySelector("img");
    const target = (img?.parentElement ?? capsule) as HTMLElement;
    if (existing && existing.parentElement === target && existing.dataset.appid === appid) {
      badges.push(existing);
      continue;
    }
    existing?.remove();
    if (getComputedStyle(target).position === "static") target.style.position = "relative";
    const badge = d.createElement("div");
    badge.className = CLASS;
    badge.dataset.appid = appid;
    badge.dataset.pos = "bottom";
    badge.innerHTML = ICON;
    target.insertBefore(badge, target.querySelector(`:scope > .${PLATFORM_CLASS}`));
    badges.push(badge);
  }

  let compatibilityCount = 0;
  const names: Record<Compatibility, string> = {
    approved: "aprovado",
    playable: "jogável",
    unknown: "desconhecido",
  };
  for (const capsule of capsules) {
    const appid = appidOf(capsule);
    const existing = capsule.querySelector<HTMLElement>(`.${COMPAT_CLASS}`);
    const state = appid ? compatibility.get(appid) : undefined;
    const selected = capsule.matches(".gpfocuswithin") || Boolean(capsule.querySelector(".gpfocuswithin"));
    if (!appid || !state || !selected) {
      existing?.remove();
      continue;
    }
    const img = capsule.querySelector("img");
    const target = (img?.parentElement ?? capsule) as HTMLElement;
    if (existing && existing.parentElement === target && existing.dataset.appid === appid && existing.dataset.state === state) {
      compatibilityCount += 1;
      continue;
    }
    existing?.remove();
    if (getComputedStyle(target).position === "static") target.style.position = "relative";
    const badge = d.createElement("div");
    badge.className = COMPAT_CLASS;
    badge.dataset.appid = appid;
    badge.dataset.state = state;
    badge.dataset.platform = compatibilityPlatform ?? "deck";
    badge.title = `Compatibilidade com Steam ${compatibilityPlatform === "machine" ? "Machine" : "Deck"}: ${names[state]}`;
    badge.setAttribute("aria-label", badge.title);
    badge.innerHTML = DEVICE_ICONS[compatibilityPlatform ?? "deck"] + COMPAT_ICONS[state];
    target.appendChild(badge);
    compatibilityCount += 1;
  }
  // Platform (issue #108): selected card only, like the compatibility badge, top-left.
  let platformCount = 0;
  for (const capsule of capsules) {
    const existing = capsule.querySelector<HTMLElement>(`.${PLATFORM_CLASS}`);
    const selected = capsule.matches(".gpfocuswithin") || Boolean(capsule.querySelector(".gpfocuswithin"));
    const appid = selected && platformLookup ? appidOf(capsule) : null;
    // `undefined` (still reading) keeps whatever is there until the lookup redraws
    const platform = appid ? platformLookup?.(Number(appid)) : null;
    if (platform === undefined) continue;
    if (!appid || !platform) {
      existing?.remove();
      continue;
    }
    const img = capsule.querySelector("img");
    const target = (img?.parentElement ?? capsule) as HTMLElement;
    if (existing && existing.parentElement === target && existing.dataset.appid === appid && existing.dataset.platform === platform.id) {
      platformCount += 1;
      continue;
    }
    existing?.remove();
    if (getComputedStyle(target).position === "static") target.style.position = "relative";
    const badge = d.createElement("div");
    badge.className = PLATFORM_CLASS;
    badge.dataset.appid = appid;
    badge.dataset.platform = platform.id;
    badge.title = `Plataforma: ${platform.name}`;
    badge.setAttribute("aria-label", badge.title);
    badge.innerHTML = platformMarkup(d, platform);
    target.appendChild(badge);
    platformCount += 1;
  }
  // Geometry only after all writes: interleaving "insert badge / read rect" forces
  // a layout recalculation per badge. That is what froze the Steam Machine.
  // Measures the CAPSULE, not the badge: that way the right corner comes out of the same
  // math for new and reused badges, whether currently at the bottom or the top.
  const clips = new Map<Element, DOMRect>();
  const positions: Array<[HTMLElement, string]> = [];
  for (const badge of badges) {
    const clip = badge.closest("[class*=ReactVirtualized]");
    let pos = "bottom";
    if (clip && badge.parentElement) {
      let rect = clips.get(clip);
      if (!rect) {
        rect = clip.getBoundingClientRect();
        clips.set(clip, rect);
      }
      // 6 px = badge distance from the edge (CSS above)
      if (badge.parentElement.getBoundingClientRect().bottom - 6 > rect.bottom) pos = "top";
    }
    positions.push([badge, pos]);
  }
  // bottom corner clipped (home screen): the badge moves up to the top corner
  for (const [badge, pos] of positions) if (badge.dataset.pos !== pos) badge.dataset.pos = pos;
  return badges.length + compatibilityCount + platformCount;
}

/** Icon viewBox cropped to the drawing, by icon name. Simple Icons draw every logo inside
 *  0 0 24 24, so a wordmark (Wii U) would be a thin strip; cropped, it fills the height and
 *  the width follows. Measured once per icon with getBBox, the first time it is shown. */
const viewBoxes = new Map<string, { box: string; ratio: number }>();
function viewBoxOf(d: Document, icon: string, paths: string[]): { box: string; ratio: number } {
  const known = viewBoxes.get(icon);
  if (known) return known;
  const NS = "http://www.w3.org/2000/svg";
  const probe = d.createElementNS(NS, "svg");
  probe.setAttribute("style", "position:absolute;left:-9999px;top:0;width:24px;height:24px");
  for (const path of paths) {
    const el = d.createElementNS(NS, "path");
    el.setAttribute("d", path);
    probe.appendChild(el);
  }
  d.body.appendChild(probe);
  let measured = { box: "0 0 24 24", ratio: 1 };
  try {
    const b = probe.getBBox();
    if (b.width > 0 && b.height > 0) {
      measured = { box: [b.x, b.y, b.width, b.height].map((n) => n.toFixed(2)).join(" "), ratio: b.width / b.height };
    }
  } finally {
    probe.remove();
  }
  viewBoxes.set(icon, measured);
  return measured;
}

function platformMarkup(d: Document, platform: PlatformBadge): string {
  const paths = PLATFORM_ICON_PATHS[platform.icon] ?? [];
  const { box, ratio } = viewBoxOf(d, platform.icon, paths);
  const height = platform.height;
  const width = Math.min(54, Math.max(height, height * ratio));
  const svg =
    `<svg viewBox="${box}" style="width:${width.toFixed(1)}px;height:${height}px" aria-hidden="true">` +
    paths.map((path) => `<path fill="currentColor" d="${path}"/>`).join("") +
    "</svg>";
  return svg + (platform.suffix ? `<span>${platform.suffix}</span>` : "");
}

function attach(d: Document): void {
  if (doc === d && observer) return;
  detach();
  doc = d;
  // Steam mutates the DOM in bursts: the observer only schedules, and the pass runs once
  // per frame. Nobody would see the badge before the next frame anyway.
  observer = new MutationObserver(() => {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      try {
        markAll(d);
      } catch {
        // a failing pass must not take down the observer
      }
    });
  });
  observer.observe(d.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["class"] });
}

function detach(): void {
  observer?.disconnect();
  observer = null;
  if (frame) cancelAnimationFrame(frame);
  frame = 0;
  try {
    doc?.querySelectorAll(`.${CLASS}, .${COMPAT_CLASS}, .${PLATFORM_CLASS}`).forEach((b) => b.remove());
    doc?.getElementById(STYLE_ID)?.remove();
  } catch {
    // the window may already be closed
  }
  doc = null;
}

/** Without a library window (Steam starting, or the route trigger ran before the
 *  cards existed), retries every second for up to a minute. Each new trigger
 *  restarts the count. */
const RETRY_MS = 1000;
const RETRY_LIMIT = 60;
let retry: ReturnType<typeof setTimeout> | null = null;
let retries = 0;

function scheduleRetry(): void {
  if (retry || retries >= RETRY_LIMIT) return;
  retries += 1;
  retry = setTimeout(() => {
    retry = null;
    draw();
  }, RETRY_MS);
}

function draw(): number {
  if (stopped) return 0;
  try {
    const d = bigPictureDocument();
    if (!d) {
      scheduleRetry();
      return 0;
    }
    retries = 0;
    attach(d);
    insertStyle(d);
    return markAll(d);
  } catch {
    return 0;
  }
}

/** Replaces the set of badged games and redraws. Without an argument, just redraws with the
 *  current set (navigation trigger). Returns how many badges are on screen, or 0 if the
 *  library window is not open. */
export function showBadges(ids?: Iterable<number>): number {
  if (stopped) return 0;
  if (ids) appids = new Set(Array.from(ids, String));
  retries = 0;
  return draw();
}

/** Replaces the compatibility states shown on remote-library shortcuts. */
export function showCompatibility(entries: Iterable<readonly [number, Compatibility]>, platform: CompatibilityPlatform): number {
  if (stopped) return 0;
  compatibility = new Map(Array.from(entries, ([appid, state]) => [String(appid), state]));
  compatibilityPlatform = platform;
  retries = 0;
  return draw();
}

/** Turns the platform badges on with `lookup`, or off with `null`, and redraws. */
export function showPlatforms(lookup: PlatformLookup | null): number {
  if (stopped) return 0;
  platformLookup = lookup;
  retries = 0;
  return draw();
}

/** Removes badges, style and observer. Without this, the observer and style survive a
 *  plugin reload in the library document. */
export function stopBadges(): void {
  stopped = true;
  if (retry) clearTimeout(retry);
  retry = null;
  detach();
  appids = new Set();
  compatibility = new Map();
  compatibilityPlatform = null;
  platformLookup = null;
}
