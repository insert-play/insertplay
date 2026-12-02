export interface StorageRemoteGame {
  id: string;
  name: string;
  state: string;
  bytesTotal: number;
  installPath: string;
}

export interface StorageFolder {
  nFolderIndex: number;
  strFolderPath: string;
  strDriveName: string;
  nCapacity: number;
  nFreeSpace: number;
  nUsedSize: number;
  nAppSize: number;
  nDLCSize: number;
  nWorkshopSize: number;
  nStagedSize: number;
  nShaderSize: number;
  vecApps: StorageApp[];
  [key: string]: unknown;
}

export interface StorageApp {
  nAppID: number;
  strAppName: string;
  strSortAs?: string;
  rtLastPlayed?: number;
  nUsedSize: number;
  nAppSize: number;
  nDLCSize: number;
  nWorkshopSize: number;
  nStagedSize: number;
  nShaderSize: number;
  [key: string]: unknown;
}

export interface StorageModel {
  folder: StorageFolder;
  insertPlayBytes: number;
  appids: Set<number>;
  appCount: number;
}

function normalizePath(path: string): string {
  return path.replace(/\\/g, "/").replace(/\/+$/g, "") || "/";
}

function below(path: string, root: string): boolean {
  const child = normalizePath(path);
  const parent = normalizePath(root);
  return parent === "/" ? child.startsWith("/") : child === parent || child.startsWith(`${parent}/`);
}

/** Immutable, defensive view model for the internal Steam Storage drive. Physical-card
 * games and anything not installed below Steam's own internal device are excluded. */
export function storageModel(
  folder: StorageFolder,
  games: ReadonlyArray<StorageRemoteGame>,
  appids: ReadonlyMap<string, number>,
  cardGuids: ReadonlySet<string>,
): StorageModel {
  if (
    Number(folder.nFolderIndex) !== 0 ||
    !folder.strDriveName ||
    !Array.isArray(folder.vecApps)
  ) {
    return { folder, insertPlayBytes: 0, appids: new Set(), appCount: 0 };
  }

  const nativeApps = folder.vecApps.filter((app) => app.__insertplayStorage !== true);
  const nativeIds = new Set(nativeApps.map((app) => app.nAppID));
  const eligible: StorageApp[] = [];
  const eligibleIds = new Set<number>();
  for (const game of games) {
    const appid = appids.get(game.id);
    const bytes = Math.max(0, Math.floor(Number(game.bytesTotal) || 0));
    if (
      game.state !== "installed" ||
      cardGuids.has(game.id) ||
      appid === undefined ||
      appid <= 0 ||
      bytes <= 0 ||
      !below(game.installPath, folder.strDriveName) ||
      nativeIds.has(appid) ||
      eligibleIds.has(appid)
    ) continue;
    eligibleIds.add(appid);
    eligible.push({
      nAppID: appid,
      strAppName: game.name,
      strSortAs: game.name,
      rtLastPlayed: 0,
      nUsedSize: bytes,
      nAppSize: bytes,
      nDLCSize: 0,
      nWorkshopSize: 0,
      nStagedSize: 0,
      nShaderSize: 0,
      __insertplayStorage: true,
    });
  }

  const requested = eligible.reduce((sum, app) => sum + app.nUsedSize, 0);
  const residual = Math.max(
    0,
    Number(folder.nCapacity) - Number(folder.nFreeSpace) - Number(folder.nUsedSize) - Number(folder.nStagedSize),
  );
  const insertPlayBytes = Math.min(requested, residual);
  return {
    folder: { ...folder, vecApps: [...nativeApps, ...eligible] },
    insertPlayBytes,
    appids: eligibleIds,
    appCount: eligible.length,
  };
}

export function interceptStorageUninstall(
  appid: number,
  button: unknown,
  eligible: ReadonlySet<number>,
  onUninstall: ((appid: number) => void) | undefined,
): boolean {
  if (button !== 3 || !eligible.has(appid) || !onUninstall) return false;
  onUninstall(appid);
  return true;
}

/** Only Move/Options is suppressed for InsertPlay rows. Directional buttons and OK must
 * always reach Steam's native gamepad handler so the focus tree keeps working. */
export function storageButtonPassesThrough(button: unknown): boolean {
  return button !== 4;
}
