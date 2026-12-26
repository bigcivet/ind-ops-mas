import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const CHART_PACKAGES = [
  "recharts",
  "recharts-scale",
  "victory-vendor",
  "internmap",
  "decimal.js-light",
  "eventemitter3",
  "es-toolkit",
  "react-is",
  "@reduxjs/toolkit",
  "immer",
  "react-redux",
  "redux",
  "redux-thunk",
  "reselect",
  "tiny-invariant",
  "use-sync-external-store",
];

const MARKDOWN_PACKAGES = [
  "react-markdown",
  "unified",
  "property-information",
  "decode-named-character-reference",
  "comma-separated-tokens",
  "space-separated-tokens",
  "html-url-attributes",
  "markdown-table",
  "ccount",
  "devlop",
  "zwitch",
  "longest-streak",
  "trim-lines",
  "escape-string-regexp",
  "trough",
  "bail",
  "is-plain-obj",
  "extend",
  "style-to-js",
  "style-to-object",
  "inline-style-parser",
  "html-void-elements",
  "stringify-entities",
  "parse-entities",
  "is-alphabetical",
  "is-alphanumerical",
  "is-decimal",
  "is-hexadecimal",
  "dequal",
  "estree-util-is-identifier-name",
  "@ungap/structured-clone",
  "character-reference-invalid",
  "debug",
  "ms",
];

function getNodeModulePackage(id: string): string | null {
  const normalized = id.replace(/\\/g, "/");
  const idx = normalized.lastIndexOf("/node_modules/");
  if (idx === -1) return null;
  const rest = normalized.slice(idx + "/node_modules/".length);
  if (rest.startsWith("@")) {
    const parts = rest.split("/");
    return parts.length >= 2 ? `${parts[0]}/${parts[1]}` : null;
  }
  return rest.split("/")[0] || null;
}

function resolveManualChunk(id: string): string | undefined {
  const pkg = getNodeModulePackage(id);
  if (!pkg) return undefined;

  if (pkg === "react" || pkg === "react-dom" || pkg === "scheduler") {
    return "vendor-react";
  }

  if (
    pkg === "motion" ||
    pkg === "framer-motion" ||
    pkg === "motion-dom" ||
    pkg === "motion-utils"
  ) {
    return "vendor-motion";
  }

  if (pkg.startsWith("d3-") || CHART_PACKAGES.includes(pkg)) {
    return "vendor-charts";
  }

  if (
    pkg.startsWith("remark-") ||
    pkg.startsWith("rehype-") ||
    pkg.startsWith("mdast-") ||
    pkg.startsWith("micromark") ||
    pkg.startsWith("hast-") ||
    pkg.startsWith("unist-") ||
    pkg.startsWith("vfile") ||
    pkg.startsWith("character-entities") ||
    MARKDOWN_PACKAGES.includes(pkg)
  ) {
    return "vendor-markdown";
  }

  if (pkg === "lucide-react") {
    return "vendor-icons";
  }

  if (
    pkg === "sonner" ||
    pkg === "clsx" ||
    pkg === "tailwind-merge" ||
    pkg === "class-variance-authority"
  ) {
    return "vendor-ui";
  }

  return undefined;
}

export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    rollupOptions: {
      output: {
        manualChunks: resolveManualChunk,
      },
    },
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
});
