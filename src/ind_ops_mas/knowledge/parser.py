"""Safe multi-format SOP document parser (PDF/DOCX/MD/TXT) and structure-aware chunker."""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal
from xml.parsers import expat

ALLOWED_EXTENSIONS: Final[frozenset[str]] = frozenset({".pdf", ".docx", ".md", ".txt"})
MAX_UPLOAD_BYTES: Final[int] = 10 * 1024 * 1024  # 10 MB
MAX_DOCX_UNCOMPRESSED_BYTES: Final[int] = 25 * 1024 * 1024  # 25 MB
MAX_DOCX_ENTRIES: Final[int] = 500
MAX_DOCX_XML_DEPTH: Final[int] = 64
MAX_PDF_PAGES: Final[int] = 200
MAX_CONTENT_CHARS: Final[int] = 500_000

_DOCX_W_NS: Final[str] = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_DOCX_XML_READ_CHUNK: Final[int] = 64 * 1024

_CONTROL_CHARS_RE: Final[re.Pattern[str]] = re.compile(r"[\x00-\x1f\x7f]")
_SAFE_STEM_RE: Final[re.Pattern[str]] = re.compile(r"[^a-zA-Z0-9\u4e00-\u9fff._ -]+")
_MULTI_UNDERSCORE_RE: Final[re.Pattern[str]] = re.compile(r"[_\s]+")
_MD_HEADING_RE: Final[re.Pattern[str]] = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_CN_CHAPTER_RE: Final[re.Pattern[str]] = re.compile(
    r"^(第[一二三四五六七八九十百零\d]+[章节篇条部分](?:[\s：:.、].{0,80})?)\s*$"
)
_BRACKET_SECTION_RE: Final[re.Pattern[str]] = re.compile(r"^(【[^】]{1,60}】)\s*$")
_NUMBERED_HEADING_RE: Final[re.Pattern[str]] = re.compile(
    r"^(\d+(?:\.\d+){1,3})\s+(\S.{0,55})$"
)
_HEADING_STYLE_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:heading|标题|title)\s*([1-4])?",
    flags=re.IGNORECASE,
)
_FAULT_CODE_RE: Final[re.Pattern[str]] = re.compile(
    r"\b[A-Z]{1,6}(?:[-_][A-Z0-9]{1,8})+\b",
    flags=re.IGNORECASE,
)
_ASCII_WORD_RE: Final[re.Pattern[str]] = re.compile(
    r"[a-zA-Z0-9]+(?:[-_][a-zA-Z0-9]+)*"
)
_CJK_PHRASE_RE: Final[re.Pattern[str]] = re.compile(r"[\u4e00-\u9fff]{2,8}")
_CJK_STOP_WORDS: Final[frozenset[str]] = frozenset(
    {
        "如果",
        "需要",
        "进行",
        "检查",
        "处理",
        "建议",
        "可以",
        "应当",
        "必须",
        "以及",
        "或者",
        "设备",
        "手册",
        "规程",
        "流程",
        "以下",
        "以上",
        "说明",
        "要求",
        "情况",
        "步骤",
        "正常",
        "异常",
    }
)
_ASCII_STOP_WORDS: Final[frozenset[str]] = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "when",
        "should",
        "must",
        "are",
        "not",
        "check",
        "step",
        "page",
    }
)


class DocumentParseError(ValueError):
    """Structured error raised when an uploaded SOP document cannot be safely parsed."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 422,
        error_code: str = "VALIDATION_ERROR",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_code = error_code


@dataclass(frozen=True)
class ParsedChunk:
    """Single structured text chunk ready for SQLite storage and hybrid indexing."""

    chunk_index: int
    section_title: str
    content: str
    keywords: tuple[str, ...]
    char_count: int


@dataclass(frozen=True)
class ParsedDocument:
    """Parsed and normalized SOP document metadata + full text."""

    filename: str
    file_format: Literal["pdf", "docx", "md", "txt"]
    title: str
    content_text: str
    char_count: int
    page_count: int | None = None


def format_scope_label(
    scope_type: str,
    *,
    device_id: str | None = None,
    device_type: str | None = None,
    line_id: str | None = None,
    is_builtin: bool = False,
) -> str:
    """Return a concise human-readable Chinese scope badge label."""
    if scope_type == "device" and device_id:
        return f"设备专属 · {device_id}"
    if scope_type == "line" and line_id:
        return f"产线专属 · {line_id}"
    if scope_type == "device_type" and device_type:
        return f"机型通用 · {device_type}"
    return "全厂通用（内置）" if is_builtin else "全厂通用"


def sanitize_filename(filename: str) -> str:
    """Strip any path traversal segments and unsafe characters from an uploaded filename."""
    if not isinstance(filename, str) or not filename.strip():
        raise DocumentParseError("文件名不能为空。")
    if "\x00" in filename:
        raise DocumentParseError("文件名包含非法 NUL 字节，已拒绝处理。")

    cleaned = _CONTROL_CHARS_RE.sub("", filename).strip()
    # Split on both POSIX and Windows separators to neutralize traversal such as ../../evil.md
    parts = [part for part in re.split(r"[/\\]+", cleaned) if part and part not in (".", "..")]
    base = parts[-1] if parts else ""
    if not base:
        raise DocumentParseError("非法文件名，已拒绝处理。")

    # Neutralize any embedded '..' tokens
    base = base.replace("..", "_")
    suffix = Path(base).suffix.lower()
    stem = Path(base).stem if suffix else base
    stem = _SAFE_STEM_RE.sub("_", stem)
    stem = _MULTI_UNDERSCORE_RE.sub("_", stem).strip("._- ")
    if not stem:
        stem = "sop_document"

    max_stem_len = max(16, 180 - len(suffix))
    stem = stem[:max_stem_len].rstrip("._- ") or "sop_document"
    return f"{stem}{suffix}"


def _normalize_text(raw: str) -> str:
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    normalized = "\n".join(lines).strip()
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized


def _parse_text_bytes(data: bytes) -> str:
    if b"\x00" in data:
        raise DocumentParseError("文本文件包含非法二进制 NUL 字节，请上传有效的 UTF-8/GBK 文本。")

    for encoding in ("utf-8-sig", "gb18030", "gbk"):
        try:
            decoded = data.decode(encoding)
            return _normalize_text(decoded)
        except UnicodeDecodeError:
            continue
    raise DocumentParseError("无法识别文本文件编码（仅支持 UTF-8 或 GB18030/GBK）。")


def _wtag(local: str) -> str:
    return f"{{{_DOCX_W_NS}}}{local}"


def _extract_docx_paragraph(p_elem: ET.Element) -> str:
    style_val = ""
    p_pr = p_elem.find(_wtag("pPr"))
    if p_pr is not None:
        p_style = p_pr.find(_wtag("pStyle"))
        if p_style is not None:
            style_val = p_style.attrib.get(_wtag("val"), "")

    parts: list[str] = []
    for elem in p_elem.iter():
        tag = elem.tag
        if tag == _wtag("t") and elem.text:
            parts.append(elem.text)
        elif tag == _wtag("tab"):
            parts.append(" ")
        elif tag in (_wtag("br"), _wtag("cr")):
            parts.append("\n")

    text = "".join(parts).strip()
    if not text:
        return ""

    if style_val:
        match = _HEADING_STYLE_RE.search(style_val)
        if match:
            level = int(match.group(1)) if match.group(1) else 1
            level = max(1, min(3, level))
            single_line = re.sub(r"\s+", " ", text)
            return f"{'#' * level} {single_line}"
    return text


def _extract_docx_table(tbl_elem: ET.Element) -> str:
    rows: list[list[str]] = []
    for tr in tbl_elem.findall(_wtag("tr")):
        cells: list[str] = []
        for tc in tr.findall(_wtag("tc")):
            cell_paras: list[str] = []
            for p in tc.findall(_wtag("p")):
                p_text = _extract_docx_paragraph(p)
                if p_text:
                    # Remove markdown heading prefixes inside table cells
                    p_text = re.sub(r"^#{1,4}\s+", "", p_text)
                    cell_paras.append(p_text.replace("\n", " "))
            cell_str = " ".join(cell_paras).replace("|", "\\|").strip()
            cells.append(cell_str)
        if any(cells):
            rows.append(cells)

    if not rows:
        return ""

    col_count = max(len(r) for r in rows)
    normalized_rows = [r + [""] * (col_count - len(r)) for r in rows]
    lines = ["| " + " | ".join(normalized_rows[0]) + " |"]
    if len(normalized_rows) >= 2:
        lines.append("| " + " | ".join(["---"] * col_count) + " |")
        for row in normalized_rows[1:]:
            lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _read_zip_member_bounded(zf: zipfile.ZipFile, member_name: str, max_bytes: int) -> bytes:
    """Read a zip member with strict streaming byte cap to neutralize forged-header Zip Bombs."""
    chunks: list[bytes] = []
    total = 0
    with zf.open(member_name, "r") as stream:
        while True:
            buf = stream.read(_DOCX_XML_READ_CHUNK)
            if not buf:
                break
            total += len(buf)
            if total > max_bytes:
                raise DocumentParseError(
                    "DOCX 解压后内容超过 25 MB 安全上限（疑似压缩炸弹），已拒绝解析。"
                )
            chunks.append(buf)
    return b"".join(chunks)


def _parse_docx_xml_strict(xml_bytes: bytes) -> ET.Element:
    """Parse DOCX XML via Expat with strict lexical-level DTD/ENTITY & nesting depth blocks."""
    builder = ET.TreeBuilder()
    depth = 0

    def _reject_dtd(*_args: object, **_kwargs: object) -> None:
        raise DocumentParseError("DOCX XML 包含受限 DTD/ENTITY 声明，已由安全护栏拦截。")

    def _fmt_name(name: str) -> str:
        return f"{{{name}" if "}" in name else name

    def _start_elem(name: str, attrs: dict[str, str]) -> None:
        nonlocal depth
        depth += 1
        if depth > MAX_DOCX_XML_DEPTH:
            raise DocumentParseError(
                f"DOCX XML 嵌套层级超过安全上限（最多 {MAX_DOCX_XML_DEPTH} 层），已拒绝解析。"
            )
        mapped_attrs = {_fmt_name(k): v for k, v in attrs.items()}
        builder.start(_fmt_name(name), mapped_attrs)

    def _end_elem(name: str) -> None:
        nonlocal depth
        depth -= 1
        builder.end(_fmt_name(name))

    parser = expat.ParserCreate(namespace_separator="}")
    parser.buffer_text = True
    parser.StartDoctypeDeclHandler = _reject_dtd
    parser.EntityDeclHandler = _reject_dtd
    parser.UnparsedEntityDeclHandler = _reject_dtd
    parser.ExternalEntityRefHandler = lambda *_args: 0
    parser.StartElementHandler = _start_elem
    parser.EndElementHandler = _end_elem
    parser.CharacterDataHandler = builder.data

    try:
        parser.Parse(xml_bytes, True)
        root = builder.close()
    except DocumentParseError:
        raise
    except (expat.ExpatError, ET.ParseError, ValueError) as exc:
        raise DocumentParseError("DOCX 正文 XML 结构损坏，无法解析。") from exc

    if root is None:
        raise DocumentParseError("DOCX 正文 XML 结构为空，无法解析。")
    return root


def _parse_docx_bytes(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_DOCX_ENTRIES:
                raise DocumentParseError(
                    f"DOCX 压缩包文件条目数超过安全上限（最多 {MAX_DOCX_ENTRIES} 项），已拒绝解析。"
                )

            declared_total = 0
            for info in infos:
                if info.file_size < 0:
                    raise DocumentParseError("DOCX 压缩包元数据异常，已拒绝解析。")
                declared_total += info.file_size
                if declared_total > MAX_DOCX_UNCOMPRESSED_BYTES:
                    raise DocumentParseError(
                        "DOCX 解压后总字节数超过 25 MB 安全上限（疑似压缩炸弹），已拒绝解析。"
                    )

            if "word/document.xml" not in zf.namelist():
                raise DocumentParseError("DOCX 文件缺少 word/document.xml 正文内容，无法解析。")

            xml_bytes = _read_zip_member_bounded(
                zf,
                "word/document.xml",
                MAX_DOCX_UNCOMPRESSED_BYTES,
            )
    except DocumentParseError:
        raise
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        zlib.error,
        RuntimeError,
        EOFError,
        NotImplementedError,
        OSError,
    ) as exc:
        if "encrypted" in str(exc).lower():
            raise DocumentParseError("DOCX 文件已加密保护，请先解除密码后重新上传。") from exc
        raise DocumentParseError("DOCX 文件已损坏或压缩格式不受支持，无法解析。") from exc

    root = _parse_docx_xml_strict(xml_bytes)

    body = root.find(_wtag("body"))
    if body is None:
        raise DocumentParseError("DOCX 文件未包含正文节点（w:body），无法解析。")

    blocks: list[str] = []
    # Explicit stack traversal with strict depth cap (never recurses on deeply nested <w:sdt>)
    stack: list[tuple[ET.Element, int]] = [(body, 0)]
    while stack:
        container, cur_depth = stack.pop()
        if cur_depth > MAX_DOCX_XML_DEPTH:
            raise DocumentParseError(
                f"DOCX 节点嵌套深度超过安全上限（最多 {MAX_DOCX_XML_DEPTH} 层），已拒绝解析。"
            )
        children = list(container)
        # Process in document order by pushing deferred sub-containers appropriately
        for idx, child in enumerate(children):
            if child.tag == _wtag("p"):
                para = _extract_docx_paragraph(child)
                if para:
                    blocks.append(para)
            elif child.tag == _wtag("tbl"):
                table_md = _extract_docx_table(child)
                if table_md:
                    blocks.append(table_md)
            elif child.tag == _wtag("sdt"):
                sdt_content = child.find(_wtag("sdtContent"))
                if sdt_content is not None:
                    # Push remaining siblings first, then sdt_content on top to preserve doc order
                    remaining = children[idx + 1 :]
                    if remaining:
                        wrapper = ET.Element("_remaining")
                        wrapper.extend(remaining)
                        stack.append((wrapper, cur_depth))
                    stack.append((sdt_content, cur_depth + 1))
                    break

    text = _normalize_text("\n\n".join(blocks))
    if not text:
        raise DocumentParseError("DOCX 文档未提取到有效文本内容，请确认文档非纯图片。")
    return text


def _parse_pdf_bytes(data: bytes) -> tuple[str, int]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        raise DocumentParseError(
            "PDF 文件已损坏或格式不受支持，请确认文件完整后重试。"
        ) from exc

    if reader.is_encrypted:
        try:
            decrypted = reader.decrypt("")
        except Exception as exc:
            raise DocumentParseError(
                "该 PDF 文件已加密保护，请先解除密码后重新上传。"
            ) from exc
        if not decrypted:
            raise DocumentParseError("该 PDF 文件已加密保护，请先解除密码后重新上传。")

    try:
        page_count = len(reader.pages)
    except Exception as exc:
        raise DocumentParseError("无法读取 PDF 页面结构，请检查文件是否损坏。") from exc

    if page_count == 0:
        raise DocumentParseError("未提取到可选中文本，请上传文字版 PDF 或 Markdown/Word 手册")

    if page_count > MAX_PDF_PAGES:
        raise DocumentParseError(
            f"PDF 页数超过上限（共 {page_count} 页，最多支持 {MAX_PDF_PAGES} 页），请拆分后上传。"
        )

    page_blocks: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        try:
            raw_page_text = page.extract_text() or ""
        except Exception as exc:
            raise DocumentParseError(f"解析 PDF 第 {idx} 页时发生错误，文件可能损坏。") from exc
        cleaned_page = _normalize_text(raw_page_text)
        if cleaned_page:
            page_blocks.append(f"## 第 {idx} 页\n\n{cleaned_page}")

    combined = _normalize_text("\n\n".join(page_blocks))
    if not combined:
        raise DocumentParseError("未提取到可选中文本，请上传文字版 PDF 或 Markdown/Word 手册")
    return combined, page_count


def parse_document_bytes(filename: str, data: bytes) -> ParsedDocument:
    """Validate, sanitize, and extract normalized text from PDF, DOCX, MD, or TXT bytes."""
    if not data:
        raise DocumentParseError("上传文件内容为空，请检查后重试。")

    if len(data) > MAX_UPLOAD_BYTES:
        raise DocumentParseError(
            "上传文件超过 10 MB 大小上限，请压缩或拆分后重新上传。",
            status_code=413,
            error_code="PAYLOAD_TOO_LARGE",
        )

    safe_name = sanitize_filename(filename)
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise DocumentParseError(
            f"不支持的文件扩展名 '{ext or '(无)'}'，仅允许上传 .pdf / .docx / .md / .txt 手册。"
        )

    file_format: Literal["pdf", "docx", "md", "txt"]
    page_count: int | None = None

    if ext == ".pdf":
        file_format = "pdf"
        content_text, page_count = _parse_pdf_bytes(data)
    elif ext == ".docx":
        file_format = "docx"
        content_text = _parse_docx_bytes(data)
    elif ext == ".md":
        file_format = "md"
        content_text = _parse_text_bytes(data)
    else:
        file_format = "txt"
        content_text = _parse_text_bytes(data)

    if not content_text or not content_text.strip():
        raise DocumentParseError("文档内容为空，请上传包含有效文本的手册。")

    if len(content_text) > MAX_CONTENT_CHARS:
        raise DocumentParseError(
            f"文档解析文本超过 {MAX_CONTENT_CHARS} 字符上限，请拆分后上传。"
        )

    derived_title = Path(safe_name).stem.strip()
    if len(derived_title) < 2:
        derived_title = safe_name[:200]
    derived_title = derived_title[:200]

    return ParsedDocument(
        filename=safe_name,
        file_format=file_format,
        title=derived_title,
        content_text=content_text,
        char_count=len(content_text),
        page_count=page_count,
    )


def extract_chunk_keywords(section_title: str, content: str, *, max_keywords: int = 12) -> tuple[str, ...]:
    """Extract high-signal technical keywords (fault codes, ASCII terms, CJK domain phrases)."""
    combined = f"{section_title}\n{content}"
    keywords: list[str] = []
    seen: set[str] = set()

    def _add(term: str) -> None:
        key = term.lower()
        if not term or key in seen:
            return
        seen.add(key)
        keywords.append(term)

    # 1. Fault codes & hyphenated technical identifiers (e.g. ERR-CNC-9999, E-101, OC-02, cnc-01)
    for match in _FAULT_CODE_RE.finditer(combined):
        _add(match.group(0))
        if len(keywords) >= max_keywords:
            return tuple(keywords)

    # 2. Frequent technical ASCII terms (len >= 3) & CJK phrases (2..6 chars)
    counts: Counter[str] = Counter()
    display_map: dict[str, str] = {}

    for match in _ASCII_WORD_RE.finditer(combined):
        tok = match.group(0)
        low = tok.lower()
        if len(low) < 3 or low.isdigit() or low in _ASCII_STOP_WORDS:
            continue
        counts[low] += 2 if tok in section_title else 1
        display_map.setdefault(low, tok)

    for match in _CJK_PHRASE_RE.finditer(combined):
        phrase = match.group(0)
        if len(phrase) <= 4:
            if phrase not in _CJK_STOP_WORDS:
                counts[phrase] += 2 if phrase in section_title else 1
                display_map.setdefault(phrase, phrase)
        else:
            # Slice longer CJK runs into informative 2-4 char subphrases
            for size in (4, 2):
                for idx in range(0, len(phrase) - size + 1, 2):
                    sub = phrase[idx : idx + size]
                    if sub not in _CJK_STOP_WORDS:
                        counts[sub] += 1
                        display_map.setdefault(sub, sub)

    for key, _freq in counts.most_common(max_keywords * 3):
        _add(display_map.get(key, key))
        if len(keywords) >= max_keywords:
            break

    return tuple(keywords)


def _detect_heading(line: str) -> tuple[int, str] | None:
    """Detect Markdown, Chinese chapter, bracketed, or numbered section headings."""
    stripped = line.strip()
    if not stripped or stripped.startswith(("|", ">")):
        return None

    md_match = _MD_HEADING_RE.match(stripped)
    if md_match:
        return len(md_match.group(1)), md_match.group(2).strip()

    if len(stripped) <= 80:
        cn_match = _CN_CHAPTER_RE.match(stripped)
        if cn_match:
            return 2, cn_match.group(1).strip()

        bracket_match = _BRACKET_SECTION_RE.match(stripped)
        if bracket_match:
            return 3, bracket_match.group(1).strip()

        num_match = _NUMBERED_HEADING_RE.match(stripped)
        if num_match:
            rest = num_match.group(2).strip()
            # Exclude long prose sentences ending with full stop
            if not rest.endswith(("。", ".", "；", ";")):
                depth = num_match.group(1).count(".")
                return (2 if depth == 1 else 3), f"{num_match.group(1)} {rest}"

    return None


def _split_oversized_block(block: str, *, max_chars: int, overlap: int) -> list[str]:
    """Smoothly split an oversized block at line/sentence boundaries without breaking fault codes."""
    if len(block) <= max_chars:
        return [block]

    effective_overlap = max(0, min(overlap, max_chars // 3))
    segments: list[str] = []
    start = 0
    n = len(block)

    while start < n:
        end = min(n, start + max_chars)
        if end < n:
            window = block[start:end]
            # Prefer paragraph/line boundary, then Chinese/English sentence punctuation, then space
            split_pos = -1
            min_cut = max(1, int(max_chars * 0.45))

            for sep in ("\n\n", "\n", "。", "！", "？", "；", ". ", "! ", "? ", "; "):
                pos = window.rfind(sep)
                if pos >= min_cut:
                    split_pos = pos + len(sep)
                    break

            if split_pos == -1:
                space_pos = window.rfind(" ")
                if space_pos >= min_cut:
                    split_pos = space_pos + 1

            if split_pos == -1:
                # Avoid cutting inside an ASCII alphanumeric/hyphen fault code token
                cut = end
                while cut > start + min_cut and re.match(r"[A-Za-z0-9_-]", block[cut - 1]) and re.match(
                    r"[A-Za-z0-9_-]", block[cut]
                ):
                    cut -= 1
                split_pos = cut - start

            end = start + split_pos

        piece = block[start:end].strip()
        if piece:
            segments.append(piece)

        if end >= n:
            break

        next_start = max(start + 1, end - effective_overlap)
        # Snap overlap start forward past the middle of an ASCII token
        while (
            next_start < end
            and next_start > 0
            and re.match(r"[A-Za-z0-9_-]", block[next_start - 1])
            and re.match(r"[A-Za-z0-9_-]", block[next_start])
        ):
            next_start += 1
        start = next_start

    return segments


def _split_section_into_blocks(body: str) -> list[str]:
    """Group paragraphs while keeping Markdown tables intact as cohesive blocks."""
    raw_lines = body.split("\n")
    blocks: list[str] = []
    current: list[str] = []
    in_table = False

    def _flush() -> None:
        nonlocal current
        joined = "\n".join(current).strip()
        if joined:
            blocks.append(joined)
        current = []

    for line in raw_lines:
        stripped = line.strip()
        is_table_line = stripped.startswith("|") and stripped.endswith("|")
        if not stripped:
            _flush()
            in_table = False
            continue
        if is_table_line != in_table and current:
            _flush()
        in_table = is_table_line
        current.append(line)

    _flush()
    return blocks


def split_into_chunks(
    text: str,
    title: str,
    *,
    max_chars: int = 700,
    overlap: int = 80,
) -> list[ParsedChunk]:
    """Split a normalized SOP document into structure-aware chunks with keyword metadata."""
    normalized = _normalize_text(text)
    if not normalized:
        return []

    max_chars = max(120, max_chars)
    overlap = max(0, min(overlap, max_chars // 3))

    doc_title = (title or "未命名手册").strip()[:200]
    sections: list[tuple[str, str]] = []

    current_h1 = doc_title
    current_h2 = ""
    current_section = doc_title
    buffer: list[str] = []

    def _flush_section() -> None:
        nonlocal buffer
        body = "\n".join(buffer).strip()
        buffer = []
        if body:
            sections.append(((current_section or current_h1).strip()[:200], body))

    for line in normalized.split("\n"):
        heading = _detect_heading(line)
        if heading is not None:
            level, heading_text = heading
            _flush_section()
            if level == 1:
                current_h1 = heading_text
                current_h2 = ""
                current_section = heading_text
            elif level == 2:
                current_h2 = heading_text
                current_section = heading_text
            else:
                current_section = f"{current_h2} / {heading_text}" if current_h2 else heading_text
        else:
            buffer.append(line)

    _flush_section()

    # Handle heading-only documents cleanly
    if not sections:
        sections.append((doc_title, normalized))

    result: list[ParsedChunk] = []
    chunk_index = 0

    for section_title, body in sections:
        blocks = _split_section_into_blocks(body)
        if not blocks:
            continue

        packed: list[str] = []
        cur_parts: list[str] = []
        cur_len = 0

        for block in blocks:
            if len(block) > max_chars:
                if cur_parts:
                    packed.append("\n\n".join(cur_parts).strip())
                    cur_parts = []
                    cur_len = 0
                packed.extend(
                    _split_oversized_block(block, max_chars=max_chars, overlap=overlap)
                )
                continue

            added_len = len(block) + (2 if cur_parts else 0)
            if cur_parts and cur_len + added_len > max_chars:
                packed.append("\n\n".join(cur_parts).strip())
                cur_parts = [block]
                cur_len = len(block)
            else:
                cur_parts.append(block)
                cur_len += added_len

        if cur_parts:
            packed.append("\n\n".join(cur_parts).strip())

        for content in packed:
            if not content:
                continue
            kws = extract_chunk_keywords(section_title, content)
            result.append(
                ParsedChunk(
                    chunk_index=chunk_index,
                    section_title=section_title[:200],
                    content=content,
                    keywords=kws,
                    char_count=len(content),
                )
            )
            chunk_index += 1

    return result


__all__ = [
    "ALLOWED_EXTENSIONS",
    "MAX_CONTENT_CHARS",
    "MAX_DOCX_ENTRIES",
    "MAX_DOCX_UNCOMPRESSED_BYTES",
    "MAX_PDF_PAGES",
    "MAX_UPLOAD_BYTES",
    "DocumentParseError",
    "ParsedChunk",
    "ParsedDocument",
    "extract_chunk_keywords",
    "format_scope_label",
    "parse_document_bytes",
    "sanitize_filename",
    "split_into_chunks",
]
