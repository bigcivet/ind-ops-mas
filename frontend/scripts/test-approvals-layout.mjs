import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const approvalsPath = path.resolve(__dirname, "../src/components/ApprovalsView.tsx");
const source = fs.readFileSync(approvalsPath, "utf8");

function extractBlock(text, startPattern, endPattern) {
  const startMatch = text.match(startPattern);
  assert.ok(startMatch, `Start pattern not found: ${startPattern}`);
  const startIdx = startMatch.index;
  const rest = text.slice(startIdx);
  const endMatch = rest.match(endPattern);
  assert.ok(endMatch, `End pattern not found: ${endPattern}`);
  return rest.slice(0, endMatch.index + endMatch[0].length);
}

// 1. Top <header> must be 100% role-invariant and free of archive toggle / invisible placeholder
const headerBlock = extractBlock(source, /<header\b[^>]*>/, /<\/header>/);
assert.match(headerBlock, /data-approvals-section-switch="true"/);
assert.match(headerBlock, /label:\s*"待审批"/);
assert.match(headerBlock, /label:\s*"维修工单"/);
assert.doesNotMatch(
  headerBlock,
  /data-approval-archive-toggle|查看已归档|\binvisible\b|userRole|isAdmin/,
  "Top <header> must not contain role-dependent nodes, archive toggle, or invisible placeholders",
);
assert.match(
  headerBlock,
  /setActiveSection\(sec\.id\);\s*if\s*\(showArchived\)\s*\{\s*setShowArchived\(false\);\s*\}/,
  "Clicking top 待审批 or 维修工单 tab must exit archived view",
);

// 2. Approvals secondary toolbar houses the admin-only archive chip with count badge
const approvalsToolbar = extractBlock(
  source,
  /data-approvals-toolbar="true"/,
  /\{\/\* Admin-only Archived Mode Status Banner \*\/\}/,
);
assert.match(approvalsToolbar, /\{isAdmin\s*&&\s*\(/);
assert.match(approvalsToolbar, /data-approval-archive-toggle="true"/);
assert.match(approvalsToolbar, /data-approval-archived-count="true"/);

// 3. Workorders toolbar must not include archive toggle or invisible placeholders
const workordersToolbar = extractBlock(
  source,
  /data-workorders-toolbar="true"/,
  /\{\!hasLoadedOnce && loading && allWorkorders\.length === 0/,
);
assert.doesNotMatch(
  workordersToolbar,
  /data-approval-archive-toggle|\binvisible\b/,
  "Workorders toolbar must remain free of archive controls or placeholders",
);

// 4. Archived banner with 返回当前审批 button and role-reset effect exist
assert.match(source, /data-approvals-archived-banner="true"/);
assert.match(source, /data-approval-archive-back="true"/);
assert.match(source, /返回当前审批/);
assert.match(
  source,
  /if\s*\(!isAdmin\)\s*\{[\s\S]*?setShowArchived\(false\);[\s\S]*?setArchivedApprovals\(\[\]\);[\s\S]*?setArchiveDialog\(null\);/,
  "Switching away from admin role must reset archived view state and close archive dialog",
);

// 5. Card footer enforces strict 2-end hierarchy and RBAC + HITL guards
const footerBlock = extractBlock(
  source,
  /\{\/\* Clean 2-End Hairline Footer Bar:/,
  /<\/motion\.article>/,
);
assert.match(footerBlock, /!isViewingArchived && isPending \?/);
assert.match(footerBlock, /data-approval-reject-btn=\{item\.approval_id\}/);
assert.match(footerBlock, /data-approval-approve-btn=\{item\.approval_id\}/);
assert.match(footerBlock, /isAdmin && !isViewingArchived && !isPending \?/);
assert.match(footerBlock, /data-approval-archive-btn=\{item\.approval_id\}/);
assert.match(footerBlock, /isAdmin && isViewingArchived \?/);
assert.match(footerBlock, /data-approval-restore-btn=\{item\.approval_id\}/);
assert.match(footerBlock, /item\.status !== "pending" && \(\s*<RippleButton[\s\S]*?data-approval-delete-btn=\{item\.approval_id\}/);

// 6. Admin archive / restore / delete actions retain confirmation dialog & RBAC guard
assert.match(source, /open=\{isAdmin && archiveDialog !== null\}/);
assert.match(source, /data-approval-archive-dialog="true"/);
assert.match(source, /data-approval-archive-confirm-btn="true"/);

console.log("PASS: approvals archive layout & RBAC invariants");
