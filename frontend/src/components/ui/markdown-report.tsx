import type { ReactNode } from "react";
import { cn } from "../../lib/utils";

interface MarkdownReportProps {
  text: string;
  className?: string;
}

type BlockNode =
  | { kind: "banner"; text: string }
  | { kind: "heading"; level: 1 | 2 | 3 | 4; text: string; rest?: string }
  | { kind: "hr" }
  | { kind: "quote"; lines: string[] }
  | { kind: "code"; lang: string; lines: string[] }
  | { kind: "ul"; items: string[] }
  | { kind: "ol"; items: { marker: string; content: string }[] }
  | { kind: "paragraph"; text: string };

const MAX_INLINE_DEPTH = 4;

/**
 * Linear-time, ReDoS-safe inline Markdown tokenizer returning pure React elements.
 * Supports: `inline code`, **bold**, *italic*, and 《SOP reference》 highlighting.
 * Never uses dangerouslySetInnerHTML or eval.
 */
function renderInline(input: string, depth = 0, keyPrefix = "in"): ReactNode[] {
  if (!input) return [];
  if (depth >= MAX_INLINE_DEPTH) {
    return [input];
  }

  const nodes: ReactNode[] = [];
  let plainBuffer = "";
  let idx = 0;
  let tokenSeq = 0;
  const len = input.length;

  const flushPlain = () => {
    if (plainBuffer.length > 0) {
      nodes.push(plainBuffer);
      plainBuffer = "";
    }
  };

  while (idx < len) {
    const ch = input[idx];

    // 1. Inline code: `code`
    if (ch === "`") {
      const closeIdx = input.indexOf("`", idx + 1);
      if (closeIdx > idx + 1) {
        flushPlain();
        const codeText = input.slice(idx + 1, closeIdx);
        nodes.push(
          <code
            key={`${keyPrefix}-c-${tokenSeq++}`}
            className="mx-0.5 inline-block rounded-md border border-[var(--glass-hairline)] bg-[var(--glass-code-bg)] px-1.5 py-[1px] align-baseline font-mono text-[12px] leading-[1.45] text-[var(--text-primary)]"
          >
            {codeText}
          </code>,
        );
        idx = closeIdx + 1;
        continue;
      }
    }

    // 2. Bold: **text**
    if (ch === "*" && idx + 1 < len && input[idx + 1] === "*") {
      const closeIdx = input.indexOf("**", idx + 2);
      if (closeIdx > idx + 2) {
        flushPlain();
        const inner = input.slice(idx + 2, closeIdx);
        nodes.push(
          <strong
            key={`${keyPrefix}-b-${tokenSeq++}`}
            className="font-semibold text-[var(--text-primary)]"
          >
            {renderInline(inner, depth + 1, `${keyPrefix}-b${tokenSeq}`)}
          </strong>,
        );
        idx = closeIdx + 2;
        continue;
      }
    }

    // 3. Italic: *text* (only when non-whitespace inner boundaries and not **)
    if (
      ch === "*" &&
      idx + 1 < len &&
      input[idx + 1] !== "*" &&
      input[idx + 1] !== " "
    ) {
      const closeIdx = input.indexOf("*", idx + 1);
      if (
        closeIdx > idx + 1 &&
        input[closeIdx - 1] !== " " &&
        input[closeIdx + 1] !== "*"
      ) {
        flushPlain();
        const inner = input.slice(idx + 1, closeIdx);
        nodes.push(
          <em
            key={`${keyPrefix}-i-${tokenSeq++}`}
            className="italic text-[var(--text-primary)]/90"
          >
            {renderInline(inner, depth + 1, `${keyPrefix}-i${tokenSeq}`)}
          </em>,
        );
        idx = closeIdx + 1;
        continue;
      }
    }

    // 4. Chinese SOP document citation: 《...》 (bounded 120-char scan, zero-alloc, early-break on nested 《)
    if (ch === "《") {
      const scanEnd = Math.min(len, idx + 121);
      let closeIdx = -1;
      for (let j = idx + 1; j < scanEnd; j += 1) {
        const cj = input[j];
        if (cj === "》") {
          closeIdx = j;
          break;
        }
        if (cj === "《") {
          break;
        }
      }
      if (closeIdx > idx + 1) {
        flushPlain();
        const titleText = input.slice(idx + 1, closeIdx);
        nodes.push(
          <span
            key={`${keyPrefix}-sop-${tokenSeq++}`}
            className="rounded px-0.5 font-medium text-sky-700 dark:text-sky-300/95"
          >
            《{titleText}》
          </span>,
        );
        idx = closeIdx + 1;
        continue;
      }
    }

    plainBuffer += ch;
    idx += 1;
  }

  flushPlain();
  return nodes;
}

function parseMarkdownHeading(trimmed: string): { level: 1 | 2 | 3 | 4; text: string } | null {
  let hashes = 0;
  while (hashes < trimmed.length && hashes < 5 && trimmed[hashes] === "#") {
    hashes += 1;
  }
  if (hashes < 1 || hashes > 4) return null;
  const after = trimmed.slice(hashes);
  if (!after) return null;
  // Require whitespace after single `#` so `#1` is not mistaken for h1; allow `##标题` for h2-h4.
  if (hashes === 1 && after[0] !== " " && after[0] !== "\t") {
    return null;
  }
  let headingText = after.trim();
  let end = headingText.length;
  while (end > 0 && headingText[end - 1] === "#") {
    end -= 1;
  }
  if (end < headingText.length && end > 0 && /\s/.test(headingText[end - 1])) {
    headingText = headingText.slice(0, end).trimEnd();
  }
  if (!headingText) return null;
  return { level: hashes as 1 | 2 | 3 | 4, text: headingText };
}

function isHorizontalRule(trimmed: string): boolean {
  if (trimmed.length < 3) return false;
  const compact = trimmed.replace(/\s+/g, "");
  if (compact.length < 3) return false;
  const first = compact[0];
  if (first !== "-" && first !== "*" && first !== "_") return false;
  for (let i = 1; i < compact.length; i += 1) {
    if (compact[i] !== first) return false;
  }
  return true;
}

function parseUnorderedItem(trimmed: string): string | null {
  if (trimmed.startsWith("- ") || trimmed.startsWith("* ") || trimmed.startsWith("• ")) {
    return trimmed.slice(2).trim();
  }
  return null;
}

function parseOrderedItem(trimmed: string): { marker: string; content: string } | null {
  let i = 0;
  while (i < trimmed.length && i < 4 && trimmed[i] >= "0" && trimmed[i] <= "9") {
    i += 1;
  }
  if (i === 0 || i >= trimmed.length) return null;
  const delim = trimmed[i];
  if (delim !== "." && delim !== ")" && delim !== "、") return null;
  const rest = trimmed.slice(i + 1);
  if (delim !== "、" && rest.length > 0 && rest[0] !== " " && rest[0] !== "\t") {
    return null;
  }
  const content = rest.trim();
  if (!content) return null;
  return { marker: trimmed.slice(0, i), content };
}

function parseBlocks(text: string): BlockNode[] {
  const lines = text.split(/\r?\n/);
  const blocks: BlockNode[] = [];
  let i = 0;

  while (i < lines.length) {
    const raw = lines[i];
    const trimmed = raw.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    // 1. Fenced code block ```lang
    if (trimmed.startsWith("```")) {
      const lang = trimmed.slice(3).trim();
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length && lines[i].trim().startsWith("```")) {
        i += 1;
      }
      blocks.push({ kind: "code", lang, lines: codeLines });
      continue;
    }

    // 2. Document-level legacy banner e.g. [工业运维协同结论 | 对象: cnc-01]
    if (
      (trimmed.startsWith("[") && trimmed.endsWith("]") && trimmed.length > 2) ||
      (trimmed.startsWith("【工业运维协同结论") && trimmed.endsWith("】"))
    ) {
      blocks.push({ kind: "banner", text: trimmed.slice(1, -1).trim() });
      i += 1;
      continue;
    }

    // 3. Markdown headings # / ## / ### / ####
    const mdHeading = parseMarkdownHeading(trimmed);
    if (mdHeading) {
      blocks.push({ kind: "heading", level: mdHeading.level, text: mdHeading.text });
      i += 1;
      continue;
    }

    // 4. Legacy Chinese bracket headings e.g. 【设备遥测与告警概况】
    if (trimmed.startsWith("【") && trimmed.includes("】")) {
      const endIdx = trimmed.indexOf("】");
      const heading = trimmed.slice(1, endIdx).trim();
      const rest = trimmed.slice(endIdx + 1).trim();
      if (heading) {
        blocks.push({ kind: "heading", level: 3, text: heading, rest: rest || undefined });
        i += 1;
        continue;
      }
    }

    // 5. Horizontal rule --- / *** / ___
    if (isHorizontalRule(trimmed)) {
      blocks.push({ kind: "hr" });
      i += 1;
      continue;
    }

    // 6. Blockquote > ...
    if (trimmed.startsWith(">")) {
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        const qLine = lines[i].trim().replace(/^>\s?/, "");
        quoteLines.push(qLine);
        i += 1;
      }
      blocks.push({ kind: "quote", lines: quoteLines });
      continue;
    }

    // 7. Unordered list - / * / •
    const firstUl = parseUnorderedItem(trimmed);
    if (firstUl !== null) {
      const items: string[] = [firstUl];
      i += 1;
      while (i < lines.length) {
        const nextUl = parseUnorderedItem(lines[i].trim());
        if (nextUl === null) break;
        items.push(nextUl);
        i += 1;
      }
      blocks.push({ kind: "ul", items });
      continue;
    }

    // 8. Ordered list 1. / 2. / 3.
    const firstOl = parseOrderedItem(trimmed);
    if (firstOl !== null) {
      const items: { marker: string; content: string }[] = [firstOl];
      i += 1;
      while (i < lines.length) {
        const nextOl = parseOrderedItem(lines[i].trim());
        if (nextOl === null) break;
        items.push(nextOl);
        i += 1;
      }
      blocks.push({ kind: "ol", items });
      continue;
    }

    // 9. Standard paragraph (join consecutive plain lines until blank or new block)
    const paraLines: string[] = [trimmed];
    i += 1;
    while (i < lines.length) {
      const nextTrimmed = lines[i].trim();
      if (
        !nextTrimmed ||
        nextTrimmed.startsWith("```") ||
        nextTrimmed.startsWith(">") ||
        parseMarkdownHeading(nextTrimmed) !== null ||
        (nextTrimmed.startsWith("【") && nextTrimmed.includes("】")) ||
        isHorizontalRule(nextTrimmed) ||
        parseUnorderedItem(nextTrimmed) !== null ||
        parseOrderedItem(nextTrimmed) !== null
      ) {
        break;
      }
      paraLines.push(nextTrimmed);
      i += 1;
    }
    blocks.push({ kind: "paragraph", text: paraLines.join(" ") });
  }

  return blocks;
}

function renderListItemBody(body: string, keyPrefix: string): ReactNode {
  // Highlight clean short "Key：Value" lead-ins without splitting inside code or unclosed **bold**
  const colonIdx = body.search(/[:：]/);
  const prefix = colonIdx > 0 ? body.slice(0, colonIdx) : "";
  const boldMarkerCount = prefix ? (prefix.match(/\*\*/g)?.length ?? 0) : 0;
  if (
    colonIdx > 0 &&
    colonIdx <= 14 &&
    !prefix.includes("`") &&
    !prefix.includes("http") &&
    boldMarkerCount % 2 === 0
  ) {
    const keyPart = body.slice(0, colonIdx).trim();
    const valPart = body.slice(colonIdx + 1).trim();
    if (keyPart && valPart) {
      return (
        <>
          <span className="font-semibold text-[var(--text-primary)]">
            {renderInline(keyPart, 0, `${keyPrefix}-k`)}：
          </span>
          <span>{renderInline(valPart, 0, `${keyPrefix}-v`)}</span>
        </>
      );
    }
  }
  return renderInline(body, 0, keyPrefix);
}

/**
 * Pure React Zero-XSS Markdown renderer for multi-agent diagnosis conclusions.
 * Cleanly renders headings, ordered/unordered lists, bold, inline code, blockquotes,
 * fenced code blocks, and legacy 【...】 sections without exposing raw Markdown symbols.
 */
export function MarkdownReport({ text, className }: MarkdownReportProps) {
  const blocks = parseBlocks(text);

  return (
    <div
      data-markdown-report="true"
      className={cn(
        "space-y-3 text-[13.5px] leading-7 text-[var(--text-secondary)]",
        className,
      )}
    >
      {blocks.map((block, idx) => {
        if (block.kind === "banner") {
          return (
            <div
              key={idx}
              className="flex items-center gap-2 border-b border-[var(--glass-hairline)] pb-2 font-mono text-[11px] font-medium tracking-wide text-[var(--text-muted)]"
            >
              <span>{block.text}</span>
            </div>
          );
        }

        if (block.kind === "heading") {
          const headingStyle =
            block.level === 1
              ? "text-[16px] font-semibold tracking-tight text-[var(--text-primary)] pt-1"
              : block.level === 2
                ? "text-[14.5px] font-semibold tracking-tight text-[var(--text-primary)] pt-2 border-b border-[var(--glass-hairline)] pb-1.5"
                : block.level === 3
                  ? "text-[13.5px] font-semibold tracking-tight text-[var(--text-primary)] pt-1.5"
                  : "text-[12.5px] font-semibold tracking-wide text-[var(--text-primary)] pt-1";
          const HeadingTag =
            block.level === 1
              ? "h2"
              : block.level === 2
                ? "h3"
                : block.level === 3
                  ? "h4"
                  : "h5";

          return (
            <div key={idx} className="first:pt-0">
              <HeadingTag className={cn("m-0 leading-snug", headingStyle)}>
                {renderInline(block.text, 0, `h-${idx}`)}
              </HeadingTag>
              {block.rest && (
                <p className="mt-1 mb-0 leading-7">
                  {renderInline(block.rest, 0, `hr-${idx}`)}
                </p>
              )}
            </div>
          );
        }

        if (block.kind === "hr") {
          return (
            <hr
              key={idx}
              className="my-3 border-0 border-t border-[var(--glass-hairline)]"
            />
          );
        }

        if (block.kind === "quote") {
          return (
            <blockquote
              key={idx}
              className="m-0 rounded-r-xl border-l-2 border-[var(--glass-border-strong)] bg-[var(--glass-subtle-bg)] px-3.5 py-2 text-[13px] leading-6 text-[var(--text-secondary)]"
            >
              {block.lines.map((line, qIdx) => (
                <p key={qIdx} className="m-0">
                  {renderInline(line, 0, `q-${idx}-${qIdx}`)}
                </p>
              ))}
            </blockquote>
          );
        }

        if (block.kind === "code") {
          return (
            <div
              key={idx}
              className="overflow-hidden rounded-xl border border-[var(--glass-hairline)] bg-[var(--glass-code-bg)]"
            >
              {block.lang && (
                <div className="border-b border-[var(--glass-hairline)] px-3 py-1 font-mono text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
                  {block.lang}
                </div>
              )}
              <pre className="m-0 overflow-x-auto p-3 font-mono text-[11.5px] leading-relaxed text-[var(--text-secondary)]">
                <code>{block.lines.join("\n")}</code>
              </pre>
            </div>
          );
        }

        if (block.kind === "ul") {
          return (
            <ul key={idx} className="m-0 list-none space-y-1.5 pl-1">
              {block.items.map((item, liIdx) => (
                <li key={liIdx} className="flex items-start gap-2.5 leading-7">
                  <span
                    aria-hidden="true"
                    className="mt-[11px] h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--text-muted)]/75"
                  />
                  <div className="min-w-0 flex-1">
                    {renderListItemBody(item, `ul-${idx}-${liIdx}`)}
                  </div>
                </li>
              ))}
            </ul>
          );
        }

        if (block.kind === "ol") {
          return (
            <ol key={idx} className="m-0 list-none space-y-1.5 pl-0.5">
              {block.items.map((item, liIdx) => (
                <li key={liIdx} className="flex items-start gap-2.5 leading-7">
                  <span className="mt-[3px] inline-flex h-5 min-w-5 shrink-0 items-center justify-center rounded-md border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-1 font-mono text-[11px] font-medium tabular-nums text-[var(--text-muted)]">
                    {item.marker}
                  </span>
                  <div className="min-w-0 flex-1">
                    {renderListItemBody(item.content, `ol-${idx}-${liIdx}`)}
                  </div>
                </li>
              ))}
            </ol>
          );
        }

        return (
          <p key={idx} className="m-0 leading-7">
            {renderInline(block.text, 0, `p-${idx}`)}
          </p>
        );
      })}
    </div>
  );
}
