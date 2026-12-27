/**
 * Whitelisted, non-sensitive URL query parameter synchronization.
 *
 * Security invariant:
 * - Strictly permits only known, non-sensitive UI navigation & filter keys.
 * - Never reads, writes, or forwards tokens, passwords, secrets, or free-text credentials.
 * - Uses history.replaceState so filter changes never pollute browser Back history.
 */

export type UrlTabId =
  | "home"
  | "monitor"
  | "approvals"
  | "assets"
  | "knowledge"
  | "mcp"
  | "users"
  | "audit-logs";

const VALID_TABS: ReadonlySet<string> = new Set<UrlTabId>([
  "home",
  "monitor",
  "approvals",
  "assets",
  "knowledge",
  "mcp",
  "users",
  "audit-logs",
]);

const SAFE_ID_PATTERN = /^[a-zA-Z0-9_-]{1,64}$/;

const TAB_SCOPED_PARAM_KEYS: Record<UrlTabId, readonly string[]> = {
  home: [],
  monitor: ["line", "status", "density"],
  approvals: ["section", "filter"],
  assets: ["line", "protocol", "status"],
  knowledge: [],
  mcp: [],
  users: [],
  "audit-logs": [],
};

const ALL_WHITELISTED_KEYS: ReadonlySet<string> = new Set([
  "tab",
  "line",
  "status",
  "density",
  "section",
  "filter",
  "protocol",
]);

function getSearchParams(): URLSearchParams | null {
  if (typeof window === "undefined" || !window.location) return null;
  try {
    return new URLSearchParams(window.location.search);
  } catch {
    return null;
  }
}

function replaceSearchParams(params: URLSearchParams): void {
  if (typeof window === "undefined" || !window.history?.replaceState || !window.location) {
    return;
  }
  const query = params.toString();
  const nextUrl = `${window.location.pathname}${query ? `?${query}` : ""}${window.location.hash || ""}`;
  const currentUrl = `${window.location.pathname}${window.location.search}${window.location.hash || ""}`;
  if (nextUrl !== currentUrl) {
    window.history.replaceState(null, "", nextUrl);
  }
}

export function readTabFromUrl(): UrlTabId {
  const params = getSearchParams();
  if (!params) return "home";
  const raw = params.get("tab")?.trim() ?? "";
  if (VALID_TABS.has(raw)) {
    return raw as UrlTabId;
  }
  return "home";
}

export function readEnumParam<T extends string>(
  key: string,
  allowed: readonly T[],
  fallback: T,
): T {
  if (!ALL_WHITELISTED_KEYS.has(key)) return fallback;
  const params = getSearchParams();
  if (!params) return fallback;
  const raw = params.get(key)?.trim();
  if (raw && (allowed as readonly string[]).includes(raw)) {
    return raw as T;
  }
  return fallback;
}

export function readSafeLineParam(fallback = "all"): string {
  const params = getSearchParams();
  if (!params) return fallback;
  const raw = params.get("line")?.trim();
  if (!raw || raw === "all") return "all";
  return SAFE_ID_PATTERN.test(raw) ? raw : fallback;
}

export type MonitorViewMode = "table" | "cards";

/**
 * Reads the monitor view density param with default table-first display,
 * while staying backwards-compatible with legacy "compact" and "standard" bookmarks.
 */
export function readMonitorDensityParam(
  fallback: MonitorViewMode = "table",
): MonitorViewMode {
  const raw = readEnumParam<"table" | "cards" | "compact" | "standard">(
    "density",
    ["table", "cards", "compact", "standard"],
    fallback,
  );
  if (raw === "cards" || raw === "standard") return "cards";
  if (raw === "table" || raw === "compact") return "table";
  return fallback;
}

/**
 * Sync the active top-level tab to URL, pruning any parameters that do not belong
 * to that tab (and never retaining unknown/sensitive parameters).
 */
export function syncTabToUrl(tab: UrlTabId): void {
  const current = getSearchParams();
  if (!current) return;

  const next = new URLSearchParams();
  if (tab !== "home") {
    next.set("tab", tab);
  }

  const allowedForTab = TAB_SCOPED_PARAM_KEYS[tab] ?? [];
  for (const key of allowedForTab) {
    const val = current.get(key)?.trim();
    if (!val) continue;
    if (key === "line" && !SAFE_ID_PATTERN.test(val)) continue;
    next.set(key, val);
  }

  replaceSearchParams(next);
}

/**
 * Sync whitelisted, non-sensitive filter parameters for a specific active tab.
 * Passing null/undefined/empty/default values omits the param to keep URLs clean.
 */
export function syncScopedUrlParams(
  tab: UrlTabId,
  values: Record<string, string | null | undefined>,
): void {
  const current = getSearchParams();
  if (!current) return;

  // Only update URL when this tab is the active URL tab (or home default)
  const currentTab = readTabFromUrl();
  if (currentTab !== tab) return;

  const allowedKeys = new Set(TAB_SCOPED_PARAM_KEYS[tab] ?? []);
  const next = new URLSearchParams();
  if (tab !== "home") {
    next.set("tab", tab);
  }

  for (const key of allowedKeys) {
    const hasOverride = Object.prototype.hasOwnProperty.call(values, key);
    const raw = hasOverride ? values[key] : current.get(key);
    const val = raw?.trim();
    if (!val) continue;
    if (key === "line" && (val === "all" || !SAFE_ID_PATTERN.test(val))) continue;
    next.set(key, val);
  }

  replaceSearchParams(next);
}

/**
 * Clear all URL query parameters (e.g. on logout or session reset).
 */
export function clearUrlState(): void {
  replaceSearchParams(new URLSearchParams());
}
