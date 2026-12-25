import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const approvalsPath = path.resolve(__dirname, "../src/components/ApprovalsView.tsx");
const clientPath = path.resolve(__dirname, "../src/api/client.ts");
const dialogPath = path.resolve(__dirname, "../src/components/ui/dialog.tsx");

const source = fs.readFileSync(approvalsPath, "utf8");
const clientSource = fs.readFileSync(clientPath, "utf8");
const dialogSource = fs.readFileSync(dialogPath, "utf8");

function extractBetween(text, startPattern, endPattern) {
  const startMatch = text.match(startPattern);
  assert.ok(startMatch, `Start pattern not found: ${startPattern}`);
  const startIdx = startMatch.index;
  const rest = text.slice(startIdx);
  const endMatch = rest.match(endPattern);
  assert.ok(endMatch, `End pattern not found: ${endPattern}`);
  return rest.slice(0, endMatch.index + endMatch[0].length);
}

// 1. Authenticated admin archive gate (P1-1): anonymous mode (currentUser === null) must not enable archive controls
assert.match(
  source,
  /const\s+canDecide\s*=\s*userRole\s*===\s*"admin"\s*\|\|\s*userRole\s*===\s*"operator"/,
  "canDecide must remain available for admin and operator roles",
);
assert.match(
  source,
  /const\s+canManageArchive\s*=\s*userRole\s*===\s*"admin"\s*&&\s*currentUser\?\.role\s*===\s*"admin"/,
  "canManageArchive must require both userRole === 'admin' and authenticated currentUser?.role === 'admin'",
);
assert.doesNotMatch(
  source,
  /\bisAdmin\b/,
  "ApprovalsView must gate archive logic on canManageArchive rather than unauthenticated isAdmin",
);

// 2. Top <header> must be 100% role-invariant and free of archive toggle / invisible placeholders
const headerBlock = extractBetween(source, /<header\b[^>]*>/, /<\/header>/);
assert.match(headerBlock, /data-approvals-section-switch="true"/);
assert.match(headerBlock, /label:\s*"待审批"/);
assert.match(headerBlock, /label:\s*"维修工单"/);
assert.doesNotMatch(
  headerBlock,
  /data-approval-archive-toggle|查看已归档|\binvisible\b|userRole|canManageArchive|currentUser/,
  "Top <header> must not contain role-dependent nodes, archive toggle, or invisible placeholders",
);
assert.match(
  headerBlock,
  /setActiveSection\(sec\.id\);[\s\S]*?if\s*\(showArchived\)\s*\{[\s\S]*?setShowArchived\(false\);[\s\S]*?\}/,
  "Clicking top 待审批 or 维修工单 tab must exit archived view",
);

// 3. Active pending counts come strictly from activeApprovals and non-canManageArchive skips archived=true fetch
const countsBlock = extractBetween(source, /const\s+counts\s*=\s*useMemo\(/, /\[\s*activeApprovals\s*\]\s*\);/);
assert.match(countsBlock, /for\s*\(\s*const\s+\w+\s+of\s+activeApprovals\s*\)/);
assert.doesNotMatch(countsBlock, /archivedApprovals/);

const loadBlock = extractBetween(source, /const\s+loadApprovals\s*=\s*useCallback\(/, /\[\s*canManageArchive\s*\]\s*\);/);
assert.match(
  loadBlock,
  /canManageArchive\s*\?\s*apiClient\.listApprovals\(\s*undefined\s*,\s*\{\s*signal:\s*controller\.signal\s*\}\s*,\s*true\s*\)\s*:\s*Promise\.resolve\(/,
  "Non-canManageArchive sessions must skip fetching archived=true approvals",
);

// 4. Role/permission downgrade & unmount cleanup resets archived state, filter, busy locks, and aborts in-flight writes (P1-2)
const cleanupEffect = extractBetween(source, /useEffect\(\(\)\s*=>\s*\{\s*if\s*\(!canManageArchive\)/, /\[\s*canManageArchive\s*\]\s*\);/);
assert.match(cleanupEffect, /archiveAbortRef\.current\?\.abort\(\)/);
assert.match(cleanupEffect, /busyArchiveIdsRef\.current\.clear\(\)/);
assert.match(cleanupEffect, /setBusyArchiveIds\(\s*new Set\(\)\s*\)/);
assert.match(cleanupEffect, /archiveSubmittingRef\.current\s*=\s*false/);
assert.match(cleanupEffect, /setArchiveSubmitting\(false\)/);
assert.match(cleanupEffect, /setShowArchived\(false\)/);
assert.match(cleanupEffect, /setArchivedStatusFilter\("all"\)/);
assert.match(cleanupEffect, /setArchivedApprovals\(\[\]\)/);
assert.match(cleanupEffect, /setArchiveDialog\(null\)/);

// 5. In-flight archive writes support AbortSignal and guard against stale closures / concurrent dialog opening
for (const method of ["archiveApproval", "restoreApproval", "deleteApproval"]) {
  const fnBlock = extractBetween(clientSource, new RegExp(`${method}\\(`), /\r?\n  \},/);
  assert.match(fnBlock, /signal\?:\s*AbortSignal/, `${method} must accept optional AbortSignal`);
  assert.match(fnBlock, /signal:\s*options\?\.signal/, `${method} must forward signal to requestJson`);
}

const openArchiveBlock = extractBetween(source, /const\s+openArchiveDialog\s*=/, /setArchiveDialog\(\{\s*item,\s*action,\s*headline\s*\}\);[\s\S]*?\};/);
assert.match(openArchiveBlock, /if\s*\(\s*!canManageArchive\s*\|\|\s*!canManageArchiveRef\.current\s*\)/);
assert.match(openArchiveBlock, /if\s*\(\s*archiveSubmitting\s*\|\|\s*archiveSubmittingRef\.current\s*\)/);

const confirmArchiveBlock = extractBetween(source, /const\s+handleConfirmArchiveAction\s*=\s*async/, /const\s+copyText\s*=/);
assert.match(confirmArchiveBlock, /archiveSubmittingRef\.current/);
assert.match(confirmArchiveBlock, /new AbortController\(\)/);
assert.match(confirmArchiveBlock, /mountedRef\.current/);
assert.match(confirmArchiveBlock, /canManageArchiveRef\.current/);
assert.match(confirmArchiveBlock, /loadApprovalsRef\.current\(false\)/);

// 6. Approvals secondary toolbar houses canManageArchive-gated archive chip with count; workorders toolbar has none
const approvalsToolbar = extractBetween(
  source,
  /data-approvals-toolbar="true"/,
  /data-approvals-archived-banner="true"/,
);
assert.match(approvalsToolbar, /\{canManageArchive\s*&&\s*\(/);
assert.match(approvalsToolbar, /data-approval-archive-toggle="true"/);
assert.match(approvalsToolbar, /data-approval-archived-count="true"/);

const workordersToolbar = extractBetween(
  source,
  /data-workorders-toolbar="true"/,
  /data-workorders-empty="true"/,
);
assert.doesNotMatch(
  workordersToolbar,
  /data-approval-archive-toggle|\binvisible\b/,
  "Workorders toolbar must remain free of archive controls or placeholders",
);

// 7. Archived banner & empty state include 返回当前审批 with focus-visible ring (P2-2)
const emptyStateBlock = extractBetween(source, /data-approvals-empty="true"/, /<\/div>\s*\)\s*:\s*\(/);
assert.match(emptyStateBlock, /返回当前审批/);
assert.match(emptyStateBlock, /focus-visible:outline-none[\s\S]*?focus-visible:ring-2/);

// 8. Card footer enforces strict 2-end hierarchy, canManageArchive gating, and archiveSubmitting disabled state
const footerBlock = extractBetween(
  source,
  /data-approval-detail-toggle=\{item\.approval_id\}/,
  /<\/motion\.article>/,
);
assert.match(footerBlock, /!isViewingArchived\s*&&\s*isPending\s*\?/);
assert.match(footerBlock, /data-approval-reject-btn=\{item\.approval_id\}/);
assert.match(footerBlock, /data-approval-approve-btn=\{item\.approval_id\}/);
assert.match(footerBlock, /canManageArchive\s*&&\s*!isViewingArchived\s*&&\s*!isPending\s*\?/);
assert.match(footerBlock, /data-approval-archive-btn=\{item\.approval_id\}/);
assert.match(footerBlock, /canManageArchive\s*&&\s*isViewingArchived\s*\?/);
assert.match(footerBlock, /data-approval-restore-btn=\{item\.approval_id\}/);
assert.match(
  footerBlock,
  /item\.status\s*!==\s*"pending"\s*&&\s*\([\s\S]*?data-approval-delete-btn=\{item\.approval_id\}/,
);
assert.match(footerBlock, /disabled=\{isArchiveBusy\s*\|\|\s*archiveSubmitting\}/);

// 9. Confirmation dialog enforces canManageArchive, delete-defaults-focus-to-cancel, and closeDisabled visual state (P2-2)
const archiveDialogBlock = extractBetween(
  source,
  /open=\{canManageArchive\s*&&\s*archiveDialog\s*!==\s*null\}/,
  /<\/Dialog>/,
);
assert.match(archiveDialogBlock, /data-approval-archive-dialog="true"/);
assert.match(archiveDialogBlock, /closeDisabled=\{archiveSubmitting\}/);
assert.match(archiveDialogBlock, /onOpenAutoFocus=\{[\s\S]*?archiveDialog\?\.action\s*===\s*"delete"[\s\S]*?archiveCancelBtnRef\.current\?\.focus\(\)/);
assert.match(archiveDialogBlock, /data-approval-archive-confirm-btn="true"/);
assert.match(archiveDialogBlock, /data-approval-archive-cancel-btn="true"/);

assert.match(dialogSource, /closeDisabled\?:\s*boolean/);
assert.match(dialogSource, /disabled=\{closeDisabled\}/);
assert.match(dialogSource, /disabled:pointer-events-none[\s\S]*?disabled:opacity-40/);

console.log("PASS: approvals archive layout, RBAC, lifecycle, and accessibility invariants");
