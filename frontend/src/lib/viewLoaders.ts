import { lazy } from "react";

/**
 * Memoized dynamic importers for non-initial views and modals.
 * Keeping each importer cached by promise ensures hover/focus preloading is
 * idempotent and shares the exact same module promise as React.lazy().
 */
function createCachedLoader<T>(loader: () => Promise<T>): () => Promise<T> {
  let cached: Promise<T> | null = null;
  return () => {
    if (!cached) {
      cached = loader().catch((err) => {
        cached = null;
        throw err;
      });
    }
    return cached;
  };
}

export const loadDashboardView = createCachedLoader(() =>
  import("../components/DashboardView").then((m) => ({ default: m.DashboardView })),
);

export const loadApprovalsView = createCachedLoader(() =>
  import("../components/ApprovalsView").then((m) => ({ default: m.ApprovalsView })),
);

export const loadAssetIngestView = createCachedLoader(() =>
  import("../components/AssetIngestView").then((m) => ({ default: m.AssetIngestView })),
);

export const loadKnowledgeView = createCachedLoader(() =>
  import("../components/KnowledgeView").then((m) => ({ default: m.KnowledgeView })),
);

export const loadMcpServersView = createCachedLoader(() =>
  import("../components/McpServersView").then((m) => ({ default: m.McpServersView })),
);

export const loadUsersView = createCachedLoader(() =>
  import("../components/UsersView").then((m) => ({ default: m.UsersView })),
);

export const loadAuditLogsView = createCachedLoader(() =>
  import("../components/AuditLogsView").then((m) => ({ default: m.AuditLogsView })),
);

export const loadLoginView = createCachedLoader(() =>
  import("../components/LoginView").then((m) => ({ default: m.LoginView })),
);

export const loadLlmConfigModal = createCachedLoader(() =>
  import("../components/LlmConfigModal").then((m) => ({ default: m.LlmConfigModal })),
);

export const LazyDashboardView = lazy(loadDashboardView);
export const LazyApprovalsView = lazy(loadApprovalsView);
export const LazyAssetIngestView = lazy(loadAssetIngestView);
export const LazyKnowledgeView = lazy(loadKnowledgeView);
export const LazyMcpServersView = lazy(loadMcpServersView);
export const LazyUsersView = lazy(loadUsersView);
export const LazyAuditLogsView = lazy(loadAuditLogsView);
export const LazyLoginView = lazy(loadLoginView);
export const LazyLlmConfigModal = lazy(loadLlmConfigModal);

export type PreloadableTabId =
  | "home"
  | "monitor"
  | "approvals"
  | "assets"
  | "knowledge"
  | "mcp"
  | "users"
  | "audit-logs";

function triggerPreload(loader: () => Promise<unknown>): void {
  void loader().catch(() => undefined);
}

export function preloadTabView(tabId: PreloadableTabId): void {
  switch (tabId) {
    case "monitor":
      triggerPreload(loadDashboardView);
      break;
    case "approvals":
      triggerPreload(loadApprovalsView);
      break;
    case "assets":
      triggerPreload(loadAssetIngestView);
      break;
    case "knowledge":
      triggerPreload(loadKnowledgeView);
      break;
    case "mcp":
      triggerPreload(loadMcpServersView);
      break;
    case "users":
      triggerPreload(loadUsersView);
      break;
    case "audit-logs":
      triggerPreload(loadAuditLogsView);
      break;
    case "home":
    default:
      break;
  }
}

export function preloadLlmConfigModal(): void {
  triggerPreload(loadLlmConfigModal);
}

export function preloadLoginView(): void {
  triggerPreload(loadLoginView);
}
