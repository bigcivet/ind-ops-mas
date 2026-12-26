import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const appPath = path.resolve(__dirname, "../src/App.tsx");
const stylesPath = path.resolve(__dirname, "../src/styles.css");

const appSource = fs.readFileSync(appPath, "utf8");
const stylesSource = fs.readFileSync(stylesPath, "utf8");

function extractBetween(text, startPattern, endPattern) {
  const startMatch = text.match(startPattern);
  assert.ok(startMatch, `Start pattern not found: ${startPattern}`);
  const startIdx = startMatch.index;
  const rest = text.slice(startIdx);
  const endMatch = rest.match(endPattern);
  assert.ok(endMatch, `End pattern not found: ${endPattern}`);
  return rest.slice(0, endMatch.index + endMatch[0].length);
}

// 1. Top nav active pill uses one unified Apple Liquid Glass style across all 4 entries
assert.match(
  appSource,
  /const\s+TOP_NAV_ACTIVE_PILL_CLASS\s*=/,
  "App.tsx must define a shared TOP_NAV_ACTIVE_PILL_CLASS constant",
);

const topNavBlock = extractBetween(
  appSource,
  /<nav[\s\S]*?aria-label="主导航"/,
  /<\/nav>/,
);

// 2. Both primary nav items and platform config trigger render self-closing apple-nav-pill (no bottom highlight dot/streak)
const navPillTags = [
  ...topNavBlock.matchAll(
    /<motion\.span\b[^>]*layoutId="apple-nav-pill"[^>]*\/>/g,
  ),
];
assert.equal(
  navPillTags.length,
  2,
  "Top navigation must have exactly 2 self-closing apple-nav-pill instances (primary entries + 平台配置)",
);

for (const match of navPillTags) {
  assert.match(
    match[0],
    /className=\{TOP_NAV_ACTIVE_PILL_CLASS\}/,
    "Each top nav active pill must use TOP_NAV_ACTIVE_PILL_CLASS",
  );
  assert.match(
    match[0],
    /aria-hidden="true"/,
    "Each top nav active pill must remain decorative (aria-hidden='true')",
  );
}

assert.doesNotMatch(
  topNavBlock,
  /-bottom-\[1px\]|via-\[var\(--text-primary\)\]|bg-gradient-to-r/,
  "Top navigation must not contain bottom highlight dot/streak decorations",
);

// 3. Focus-visible rings and tab ARIA semantics remain intact on top nav entries
const tabButtons = [...topNavBlock.matchAll(/<button\b[\s\S]*?<\/button>/g)];
assert.equal(
  tabButtons.length,
  2,
  "Top navigation must contain primary tab button template and 平台配置 trigger button",
);
for (const btn of tabButtons) {
  assert.match(btn[0], /role="tab"/);
  assert.match(btn[0], /aria-selected=/);
  assert.match(btn[0], /focus-visible:outline-none/);
  assert.match(btn[0], /focus-visible:ring-2/);
}

// 4. Secondary subnav and mobile dock active pills also remain self-closing without bottom dots
const subnavPillMatch = appSource.match(
  /<motion\.span\b[^>]*layoutId="apple-config-subnav-pill"[^>]*\/>/g,
);
assert.equal(
  subnavPillMatch?.length ?? 0,
  1,
  "Secondary config subnav active pill must be self-closing",
);

const mobileDockPillMatches = appSource.match(
  /<motion\.span\b[^>]*layoutId="apple-mobile-dock-pill"[^>]*\/>/g,
);
assert.equal(
  mobileDockPillMatches?.length ?? 0,
  2,
  "Mobile dock active pills must both be self-closing",
);

assert.doesNotMatch(
  stylesSource,
  /\.liquid-pill-active::(?:before|after)/,
  "liquid-pill-active must not attach pseudo-element highlight dots",
);

console.log("PASS: top nav active pill is clean, unified, accessible, and free of bottom highlight dots");
