import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendDir = path.resolve(__dirname, "..");
const appPath = path.resolve(frontendDir, "src/App.tsx");
const viewLoadersPath = path.resolve(frontendDir, "src/lib/viewLoaders.ts");
const mainPath = path.resolve(frontendDir, "src/main.tsx");
const indexHtmlPath = path.resolve(frontendDir, "index.html");
const stylesPath = path.resolve(frontendDir, "src/styles.css");
const viteConfigPath = path.resolve(frontendDir, "vite.config.ts");
const distDir = path.resolve(frontendDir, "dist");

const appSource = fs.readFileSync(appPath, "utf8");
const loadersSource = fs.readFileSync(viewLoadersPath, "utf8");
const mainSource = fs.readFileSync(mainPath, "utf8");
const indexHtmlSource = fs.readFileSync(indexHtmlPath, "utf8");
const stylesSource = fs.readFileSync(stylesPath, "utf8");
const viteConfigSource = fs.readFileSync(viteConfigPath, "utf8");

// 1. Heavy non-initial views and modals must be lazy-loaded, never statically imported by App.tsx
const lazyViews = [
  "DashboardView",
  "ApprovalsView",
  "AssetIngestView",
  "KnowledgeView",
  "McpServersView",
  "UsersView",
  "AuditLogsView",
  "LoginView",
  "LlmConfigModal",
];

for (const viewName of lazyViews) {
  assert.doesNotMatch(
    appSource,
    new RegExp(`from\\s+["']\\./components/${viewName}["']`),
    `App.tsx must not statically import ${viewName}`,
  );
  assert.match(
    loadersSource,
    new RegExp(`import\\(["']\\.\\./components/${viewName}["']\\)`),
    `viewLoaders.ts must dynamically import ${viewName}`,
  );
  assert.match(
    loadersSource,
    new RegExp(`export const Lazy${viewName} = lazy\\(`),
    `viewLoaders.ts must export Lazy${viewName}`,
  );
}

// 2. App.tsx wraps lazy views in Suspense with Apple Liquid Glass skeleton & hover/focus preloading
assert.match(appSource, /<Suspense\s+fallback=\{<ViewLoadingSkeleton\s*\/>\}>/);
assert.match(appSource, /<Suspense\s+fallback=\{<ViewLoadingSkeleton\s+fullscreen\s*\/>\}>/);
assert.match(appSource, /onMouseEnter=\{\(\) => preloadTabView\(/);
assert.match(appSource, /onFocus=\{\(\) => preloadTabView\(/);
assert.match(appSource, /preloadLlmConfigModal\(\)/);
assert.match(appSource, /preloadLoginView\(\)/);
assert.match(
  appSource,
  /effectiveRole === "admin" && \(llmModalOpen \|\| llmModalMounted\)/,
  "LlmConfigModal must stay unmounted until opened so its chunk is not fetched on initial load",
);

// 2b. Preload helpers must swallow transient rejection to avoid unhandledrejection events
assert.match(
  loadersSource,
  /function\s+triggerPreload\([\s\S]*?void\s+loader\(\)\.catch\(\(\)\s*=>\s*undefined\)/,
  "viewLoaders.ts must define triggerPreload() catching transient preload rejections",
);
assert.doesNotMatch(
  loadersSource,
  /void\s+load[A-Z]\w+\(\)/,
  "viewLoaders.ts must route all preload calls through triggerPreload() instead of bare void load*()",
);
for (const loaderName of [
  "loadDashboardView",
  "loadApprovalsView",
  "loadAssetIngestView",
  "loadKnowledgeView",
  "loadMcpServersView",
  "loadUsersView",
  "loadAuditLogsView",
  "loadLlmConfigModal",
  "loadLoginView",
]) {
  assert.match(
    loadersSource,
    new RegExp(`triggerPreload\\(${loaderName}\\)`),
    `viewLoaders.ts must preload ${loaderName} via triggerPreload()`,
  );
}

// 3. No blocking external CDN font or stylesheet URLs in index.html / styles.css
for (const [label, text] of [
  ["index.html", indexHtmlSource],
  ["styles.css", stylesSource],
]) {
  assert.doesNotMatch(
    text,
    /fonts\.googleapis\.com|fonts\.gstatic\.com|cdn\.jsdelivr\.net|unpkg\.com|cdnjs\.cloudflare\.com/i,
    `${label} must not reference external CDN URLs that can block domestic first paint`,
  );
}

// 4. JetBrains Mono imports latin subsets only (avoids emitting unused cyrillic/greek/vietnamese font files)
assert.match(mainSource, /@fontsource\/jetbrains-mono\/latin-400\.css/);
assert.match(mainSource, /@fontsource\/jetbrains-mono\/latin-500\.css/);
assert.match(mainSource, /@fontsource\/jetbrains-mono\/latin-600\.css/);

// 5. Vite manualChunks separates long-lived vendor chunks & defers charts/markdown
for (const chunkName of [
  "vendor-react",
  "vendor-motion",
  "vendor-charts",
  "vendor-markdown",
  "vendor-icons",
  "vendor-ui",
]) {
  assert.match(
    viteConfigSource,
    new RegExp(`["']${chunkName}["']`),
    `vite.config.ts must define ${chunkName} manual chunk`,
  );
}
for (const dep of [
  "@reduxjs/toolkit",
  "immer",
  "react-redux",
  "redux",
  "redux-thunk",
  "reselect",
  "tiny-invariant",
  "use-sync-external-store",
  "dequal",
  "estree-util-is-identifier-name",
  "@ungap/structured-clone",
  "character-reference-invalid",
  "debug",
  "ms",
]) {
  assert.ok(
    viteConfigSource.includes(`"${dep}"`),
    `vite.config.ts manualChunks must explicitly include transitive dependency "${dep}"`,
  );
}

// 6. If dist/ has been built, verify real bundle budgets and zero eager chart/markdown preload
const distIndexPath = path.join(distDir, "index.html");
const distAssetsDir = path.join(distDir, "assets");
if (fs.existsSync(distIndexPath) && fs.existsSync(distAssetsDir)) {
  const distHtml = fs.readFileSync(distIndexPath, "utf8");
  const jsFiles = fs
    .readdirSync(distAssetsDir)
    .filter((f) => f.endsWith(".js"))
    .map((f) => ({
      name: f,
      bytes: fs.statSync(path.join(distAssetsDir, f)).size,
    }));

  // No JS chunk may exceed Vite's 500 kB warning limit
  for (const file of jsFiles) {
    assert.ok(
      file.bytes < 500 * 1024,
      `JS chunk ${file.name} (${(file.bytes / 1024).toFixed(1)} kB) exceeds 500 kB budget`,
    );
  }

  // Entry index chunk must stay compact (< 250 kB raw)
  const entryChunk = jsFiles.find((f) => f.name.startsWith("index-"));
  assert.ok(entryChunk, "Built entry index-*.js chunk must exist");
  assert.ok(
    entryChunk.bytes < 250 * 1024,
    `Entry chunk ${entryChunk.name} (${(entryChunk.bytes / 1024).toFixed(1)} kB) should stay < 250 kB raw`,
  );

  // Separate deferred vendor & view chunks must exist
  for (const prefix of [
    "vendor-react-",
    "vendor-motion-",
    "vendor-charts-",
    "vendor-markdown-",
    "DashboardView-",
    "ApprovalsView-",
    "AssetIngestView-",
    "KnowledgeView-",
    "McpServersView-",
    "LlmConfigModal-",
  ]) {
    assert.ok(
      jsFiles.some((f) => f.name.startsWith(prefix)),
      `Expected split chunk starting with ${prefix}`,
    );
  }

  // index.html MUST NOT eagerly preload charts, markdown, or lazy view chunks
  for (const forbidden of [
    "vendor-charts",
    "vendor-markdown",
    "DashboardView",
    "ApprovalsView",
    "AssetIngestView",
    "KnowledgeView",
    "McpServersView",
    "UsersView",
    "AuditLogsView",
    "LlmConfigModal",
    "LoginView",
  ]) {
    assert.ok(
      !distHtml.includes(forbidden),
      `dist/index.html must not eagerly preload deferred chunk ${forbidden}`,
    );
  }

  // Static ES import graph across dist/assets/*.js must be 100% acyclic,
  // and vendor-* chunks must NEVER reverse-import any business view or entry chunk.
  const importGraph = new Map();
  for (const file of jsFiles) {
    const code = fs.readFileSync(path.join(distAssetsDir, file.name), "utf8");
    const staticImports = [
      ...new Set(
        [...code.matchAll(/(?:from|import)\s*["']\.\/([^"']+\.js)["']/g)].map((m) => m[1]),
      ),
    ];
    importGraph.set(file.name, staticImports);

    if (file.name.startsWith("vendor-")) {
      for (const dep of staticImports) {
        assert.ok(
          dep.startsWith("vendor-"),
          `Vendor chunk ${file.name} must not reverse-import non-vendor chunk ${dep}`,
        );
      }
    }
  }

  // 3-color DFS cycle detection (0=unvisited, 1=visiting, 2=visited)
  const color = new Map();
  const stack = [];
  function dfs(node) {
    color.set(node, 1);
    stack.push(node);
    for (const next of importGraph.get(node) || []) {
      const state = color.get(next) || 0;
      if (state === 1) {
        const cycleStart = stack.indexOf(next);
        const cyclePath = [...stack.slice(cycleStart), next].join(" -> ");
        assert.fail(`Circular JS chunk import detected: ${cyclePath}`);
      }
      if (state === 0 && importGraph.has(next)) {
        dfs(next);
      }
    }
    stack.pop();
    color.set(node, 2);
  }
  for (const node of importGraph.keys()) {
    if ((color.get(node) || 0) === 0) {
      dfs(node);
    }
  }
}

console.log(
  "PASS: frontend performance & code-splitting invariants (lazy views, safe preloading, no CDN fonts, chunk budgets, acyclic graph & deferred charts/markdown)",
);
