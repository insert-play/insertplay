// InsertPlay remote-library allocation in Steam's native /settings/storage route (#100).
// Steam's component names are minified, so the render types are identified only by measured
// source shapes. A changed shape leaves the original element untouched and logs once.

import { logAdd } from "./backend";
import { Children, cloneElement, createElement, isValidElement, memo, useSyncExternalStore } from "react";
import {
  StorageFolder,
  StorageModel,
  StorageRemoteGame,
  interceptStorageUninstall,
  storageButtonPassesThrough,
  storageModel,
} from "./storage-model";
import { currentPath } from "./steam";

const INSERTPLAY_COLOR = "#a66cff";
const PATCH_CHECK_MS = 1500;

type AnyElement = any;
export interface StorageHandlers {
  uninstall(appid: number): void;
}

interface StorageSnapshot {
  games: ReadonlyArray<StorageRemoteGame>;
  appids: ReadonlyMap<string, number>;
  cardGuids: ReadonlySet<string>;
}

let active = false;
let handlers: StorageHandlers | null = null;
let snapshot: StorageSnapshot = { games: [], appids: new Map(), cardGuids: new Set() };
let version = 0;
const listeners = new Set<() => void>();
const getVersion = () => version;
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => listeners.delete(listener);
};
const found = new Set<string>();
let patchTimer: ReturnType<typeof setTimeout> | null = null;

const reported = new Set<string>();
function reportOnce(what: string, err: unknown): void {
  const detail = err instanceof Error ? err.message : String(err);
  const key = `${what}: ${detail}`;
  if (reported.has(key)) return;
  reported.add(key);
  void logAdd("error", `storage patch: ${key}`).catch(() => undefined);
}

function modelFor(folder: StorageFolder): StorageModel {
  return storageModel(folder, snapshot.games, snapshot.appids, snapshot.cardGuids);
}

function useStorageVersion(): void {
  useSyncExternalStore(subscribe, getVersion, getVersion);
}

/** Latest immutable remote/library registry snapshot. Re-renders the matched Steam parts in
 * place, so the Storage route updates without leaving and re-entering it. */
export function setStorageLibrary(
  games: ReadonlyArray<StorageRemoteGame>,
  appids: ReadonlyMap<string, number>,
  cardGuids: ReadonlySet<string>,
): void {
  snapshot = { games: [...games], appids: new Map(appids), cardGuids: new Set(cardGuids) };
  version++;
  for (const listener of listeners) listener();
}

const ours = new WeakSet<object>();
const componentCache = new Map<any, any>();
const rowComponentCache = new Map<any, any>();

type ComponentKind = "generic" | "settings" | "frame" | "bridge" | "chart" | "inventory" | "row";
function componentKind(type: (...args: any[]) => any): ComponentKind {
  const source = String(type);
  if (source.includes("BHasCurrentUser") && source.includes("Settings_Title")) return "settings";
  if (source.includes("bInPagedSettingsDialog") && source.includes("OnInstallFolderChanges")) return "frame";
  if (source.includes("?.folder") && source.includes("?.drive") && source.length < 400) return "bridge";
  // "DriveUsageOther" until the client of 2026-11; "ContentManagement_UsedByOther" since 2026-12-16
  if ((source.includes("DriveUsageOther") || source.includes("ContentManagement_UsedByOther")) && source.includes("nFreeSpace")) return "chart";
  if (source.includes("ContentManagement_Items") && source.includes("rowRenderer")) return "inventory";
  if (source.includes("ContentManagement_UninstallButton") && source.includes("onButtonDown")) return "row";
  return "generic";
}

function formatBytes(bytes: number): string {
  if (bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit++;
  }
  const digits = unit >= 3 ? 2 : value >= 10 ? 1 : 2;
  return `${value.toLocaleString("pt-BR", { maximumFractionDigits: digits })} ${units[unit]}`;
}

function elementChildren(element: AnyElement): AnyElement[] {
  return Children.toArray(element?.props?.children as any);
}

/** Add a segment before Steam's yellow residual and one matching legend item. If Steam's
 * direct chart shape changes, throw so the caller can return the untouched render. */
function addInsertPlayChart(
  original: AnyElement,
  bytes: number,
  capacity: number,
  nativeResidual: number,
): AnyElement {
  if (!isValidElement(original) || bytes <= 0 || capacity <= 0) return original;
  const root = original as any;
  const rootChildren = elementChildren(root);
  if (rootChildren.length < 3) throw new Error("chart root not found");
  const bar = rootChildren.find(
    (child: any) => isValidElement(child) && elementChildren(child).some((item: any) => typeof item?.props?.style?.width === "string"),
  ) as any;
  const labels = rootChildren.find(
    (child: any) => child !== bar && isValidElement(child) && elementChildren(child).some(
      (item: any) => isValidElement(item) && elementChildren(item).length >= 3,
    ),
  ) as any;
  if (!bar || !labels) throw new Error("chart bars or labels not found");
  const barChildren = elementChildren(bar);
  const barTemplate = barChildren.find((child: any) => isValidElement(child) && typeof (child as any).props?.style?.width === "string") as any;
  const labelChildren = elementChildren(labels);
  const labelTemplate = labelChildren.find((child: any) => isValidElement(child) && elementChildren(child).length >= 3) as any;
  if (!barTemplate || !labelTemplate) throw new Error("chart item shape not found");

  const width = `${(bytes * 100) / capacity}%`;
  const ownBar = cloneElement(barTemplate, {
    key: "insertplay-storage-segment",
    className: `${barTemplate.props.className ?? ""} InsertPlayStorageSegment`,
    style: { ...barTemplate.props.style, width, backgroundColor: INSERTPLAY_COLOR },
  });
  const at = barChildren.length > 0 ? barChildren.length - 1 : 0; // Steam's residual is last.
  const residualBar = barChildren[at] as any;
  if (!isValidElement(residualBar) || typeof (residualBar as any).props?.style?.width !== "string") {
    throw new Error("residual bar shape not found");
  }
  const residualAfter = Math.max(0, nativeResidual - bytes);
  const patchedResidualBar = cloneElement(residualBar as any, {
    style: { ...(residualBar as any).props.style, width: `${residualAfter * 100 / capacity}%` },
  });
  const patchedBar = cloneElement(bar, {}, [...barChildren.slice(0, at), ownBar, patchedResidualBar]);

  const labelParts = elementChildren(labelTemplate);
  const dot = cloneElement(labelParts[0] as any, {
    className: `${(labelParts[0] as any)?.props?.className ?? ""} InsertPlayStorageDot`,
    style: { ...(labelParts[0] as any)?.props?.style, backgroundColor: INSERTPLAY_COLOR },
  });
  const text = cloneElement(labelParts[1] as any, {}, "InsertPlay");
  const amount = cloneElement(labelParts[2] as any, {}, formatBytes(bytes));
  const ownLabel = cloneElement(labelTemplate, { key: "insertplay-storage-label" }, [dot, text, amount]);
  if (labelChildren.length < 2) throw new Error("residual label not found");
  const residualLabelIndex = labelChildren.length - 2; // residual immediately before free space
  const residualLabel = labelChildren[residualLabelIndex] as any;
  const residualParts = elementChildren(residualLabel);
  if (residualParts.length < 3) throw new Error("residual label amount not found");
  // the amount is the last part: since the client of 2026-12-16 an info icon precedes it
  const amountAt = residualParts.length - 1;
  const patchedResidualLabel = cloneElement(
    residualLabel,
    {},
    [...residualParts.slice(0, amountAt), cloneElement(residualParts[amountAt] as any, {}, formatBytes(residualAfter))],
  );
  const patchedLabels = cloneElement(labels, {}, [
    ...labelChildren.slice(0, residualLabelIndex),
    patchedResidualLabel,
    ...labelChildren.slice(residualLabelIndex + 1),
    ownLabel,
  ]);
  return cloneElement(root, {}, rootChildren.map((child) => child === bar ? patchedBar : child === labels ? patchedLabels : child));
}

function rewriteElement(node: any, predicate: (element: any) => boolean, rewrite: (element: any) => any): any {
  if (!isValidElement(node)) return Array.isArray(node) ? node.map((item) => rewriteElement(item, predicate, rewrite)) : node;
  const element = node as any;
  const children = element.props?.children;
  const changed = rewriteElement(children, predicate, rewrite);
  const next = changed === children ? element : cloneElement(element, {}, changed);
  return predicate(next) ? rewrite(next) : next;
}

function patchRow(original: AnyElement, appid: number, eligible: ReadonlySet<number>): AnyElement {
  return rewriteElement(
    original,
    (element) => Number(element?.props?.["data-appid"]) === appid,
    (element) => {
      const old = element.props.onButtonDown;
      const map = { ...(element.props.actionDescriptionMap ?? {}) };
      map[3] = "Desinstalar";
      delete map[4];
      return cloneElement(element, {
        actionDescriptionMap: map,
        onButtonDown: (event: any) => {
          const button = Number(event?.detail?.button);
          if (interceptStorageUninstall(appid, button, eligible, handlers?.uninstall)) {
            event?.stopPropagation?.();
            return;
          }
          if (!storageButtonPassesThrough(button)) {
            event?.stopPropagation?.();
            return;
          }
          old?.(event);
        },
      });
    },
  );
}

function patchInventoryRenderers(original: AnyElement): AnyElement {
  return rewriteElement(
    original,
    (element) => typeof element?.props?.rowRenderer === "function" || typeof element?.props?.children === "function",
    (element) => {
      const rowRenderer = element.props.rowRenderer;
      const renderChildren = element.props.children;
      const next: any = {};
      if (typeof rowRenderer === "function") {
        next.key = "insertplay-storage-grid";
        next.rowRenderer = (args: any) => {
          const row = rowRenderer(args) as AnyElement;
          const rowProps = row?.props as any;
          if (!isValidElement(row) || typeof row.type !== "function" || row.type.prototype?.isReactComponent || !rowProps?.app?.nAppID || !rowProps?.folder) {
            return row;
          }
          const appid = Number(rowProps.app.nAppID);
          if (!modelFor(rowProps.folder).appids.has(appid)) return row;
          let wrapped = rowComponentCache.get(row.type);
          if (!wrapped) {
            const inner = row.type as any;
            wrapped = (rowProps: any) => renderWrapped(inner, "row", rowProps);
            ours.add(wrapped);
            rowComponentCache.set(inner, wrapped);
          }
          return createElement(wrapped, { ...rowProps, key: row.key });
        };
      }
      if (typeof renderChildren === "function") {
        next.children = (args: any) => patchInventoryRenderers(renderChildren(args));
      }
      return cloneElement(element, next);
    },
  );
}

function renderWrapped(inner: (props: any) => any, kind: ComponentKind, props: any): AnyElement {
  if (kind !== "generic") useStorageVersion();
  if (!active) return inner(props);
  if (currentPath() === "/settings/storage") scheduleShapeCheck();

  if (kind === "chart") {
    const backend = props?.backend;
    const folder = backend?.folder as StorageFolder | undefined;
    if (!folder) return inner(props);
    const model = modelFor(folder);
    const original = inner(props);
    try {
      found.add("chart");
      const capacity = Number(folder.nCapacity);
      const nativeResidual = Math.max(
        0,
        capacity - Number(folder.nFreeSpace) - Number(folder.nUsedSize) - Number(folder.nStagedSize),
      );
      return addInsertPlayChart(original, model.insertPlayBytes, capacity, nativeResidual);
    } catch (err) {
      reportOnce("patch not found", err);
      return original;
    }
  }

  if (kind === "inventory") {
    const folder = props?.folder as StorageFolder | undefined;
    if (!folder) return inner(props);
    const model = modelFor(folder);
    try {
      found.add("inventory");
      return patchInventoryRenderers(inner({ ...props, folder: model.folder }));
    } catch (err) {
      reportOnce("patch not found", err);
      return inner(props);
    }
  }

  if (kind === "row") {
    const original = inner(props);
    const appid = Number(props?.app?.nAppID);
    const folder = props?.folder as StorageFolder | undefined;
    if (!folder || !appid) return original;
    const eligible = modelFor(folder).appids;
    if (!eligible.has(appid)) return original;
    try {
      found.add("row");
      return patchRow(original, appid, eligible);
    } catch (err) {
      reportOnce("patch not found", err);
      return original;
    }
  }

  const original = inner(props);
  return kind === "settings" ? patchSettingsPages(original) : (kind === "frame" || kind === "bridge") ? instrument(original) : original;
}

function wrapComponent(type: any): any {
  if (ours.has(type) || typeof type !== "function" || type.prototype?.isReactComponent) return type;
  let wrapped = componentCache.get(type);
  if (!wrapped) {
    const kind = componentKind(type);
    wrapped = (props: any) => renderWrapped(type, kind, props);
    ours.add(wrapped);
    componentCache.set(type, wrapped);
  }
  return wrapped;
}

function wrapMemo(value: any): any {
  let wrapped = componentCache.get(value);
  if (!wrapped) {
    const inner = value.type;
    const kind = typeof inner === "function" ? componentKind(inner) : "generic";
    if (kind === "generic") return value;
    wrapped = memo((props: any) => renderWrapped(inner, kind, props), value.compare);
    ours.add(wrapped);
    componentCache.set(value, wrapped);
  }
  return wrapped;
}

/** Traverse React children only to find the measured Storage frame/chart/list components;
 * unrelated Settings components are never replaced, avoiding a growing wrapper tree. */
function instrument(node: any): any {
  if (!active) return node;
  if (Array.isArray(node)) return node.map(instrument);
  if (!isValidElement(node)) return node;
  const element = node as any;
  const type = element.type;
  const kind = type?.$$typeof && typeof type.type === "function"
    ? componentKind(type.type)
    : typeof type === "function"
      ? componentKind(type)
      : "generic";
  if (kind !== "generic") {
    if (type?.$$typeof && typeof type.type === "function") {
      return createElement(wrapMemo(type), { ...element.props, key: element.key });
    }
    if (typeof type === "function" && !ours.has(type) && !type.prototype?.isReactComponent) {
      return createElement(wrapComponent(type), { ...element.props, key: element.key });
    }
  }
  const children = element.props?.children;
  if (children === undefined) return element;
  const next = instrument(children);
  return next === children ? element : cloneElement(element, {}, next);
}

const storagePageCache = new Map<any, any>();
function wrapStoragePage(type: any): any {
  if (typeof type !== "function" || type.prototype?.isReactComponent) return type;
  let wrapped = storagePageCache.get(type);
  if (!wrapped) {
    wrapped = (props: any) => instrument(type(props));
    ours.add(wrapped);
    storagePageCache.set(type, wrapped);
  }
  return wrapped;
}

function patchSettingsPages(node: any): any {
  if (!active) return node;
  if (Array.isArray(node)) return node.map(patchSettingsPages);
  if (!isValidElement(node)) return node;
  const element = node as any;
  const pages = element.props?.pages;
  if (Array.isArray(pages)) {
    let changed = false;
    const nextPages = pages.map((page: any) => {
      if (page?.route !== "/settings/storage" || !isValidElement(page.content)) return page;
      const content = page.content as any;
      const nextType = wrapStoragePage(content.type);
      if (nextType === content.type) return page;
      changed = true;
      return { ...page, content: createElement(nextType, { ...content.props, key: content.key }) };
    });
    return cloneElement(element, changed ? { pages: nextPages } : {});
  }
  const children = element.props?.children;
  if (children === undefined) return element;
  const next = patchSettingsPages(children);
  return next === children ? element : cloneElement(element, {}, next);
}

function StorageRoute({ __insertplayInner, ...props }: any) {
  let original: any = null;
   try {
     if (!active) return __insertplayInner(props);
    original = __insertplayInner(props);
     return instrument(original);
   } catch (err) {
     reportOnce("patch not found", err);
     return original;
   }
 }

function scheduleShapeCheck(): void {
  if (patchTimer) return;
  patchTimer = setTimeout(() => {
    patchTimer = null;
    if (!active || (found.has("chart") && found.has("inventory"))) return;
    reportOnce("patch not found", new Error("Storage chart/list component shape changed"));
  }, PATCH_CHECK_MS);
}

/** Fail-open route patch. Steam's tree is returned as-is on every unsupported shape. */
export function patchStorage(tree: any): any {
  if (!active) return tree;
  try {
    const top = tree?.children ?? tree;
    if (!top) return tree;
    if (typeof top.type !== "function" || top.type.prototype?.isReactComponent) {
      reportOnce("patch not found", new Error("unexpected Settings route component"));
      return tree;
    }
    const patched = createElement(StorageRoute, { ...top.props, key: top.key, __insertplayInner: top.type });
    if (top.type === StorageRoute || ours.has(top.type)) return tree;
    if (top === tree) return patched;
    tree.children = patched;
    return tree;
  } catch (err) {
    reportOnce("patch not found", err);
    return tree;
  }
}

export function installStorage(h: StorageHandlers): void {
  active = true;
  handlers = h;
  found.clear();
}

export function stopStorage(): void {
  active = false;
  handlers = null;
  snapshot = { games: [], appids: new Map(), cardGuids: new Set() };
  if (patchTimer) clearTimeout(patchTimer);
  patchTimer = null;
  componentCache.clear();
  storagePageCache.clear();
  rowComponentCache.clear();
  listeners.clear();
  found.clear();
}
