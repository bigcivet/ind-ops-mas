"""Read-only knowledge-mcp server with pure-local hybrid BM25 + n-gram TF-IDF retrieval."""

from __future__ import annotations

import math
import re
import time
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from ind_ops_mas.contracts.mcp_tools import (
    McpToolEnvelope,
    SearchSopDocsInput,
    SearchSopDocsOutput,
    SopDocChunk,
)

_HEADING_RE: Final[re.Pattern[str]] = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
_ASCII_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)*", re.IGNORECASE)
_CJK_RUN_RE: Final[re.Pattern[str]] = re.compile(r"[\u4e00-\u9fff]+")

_CJK_STOP_CHARS: Final[frozenset[str]] = frozenset(
    "的了和与在是有不也请对将把被及或等中为于到上下来出内后前可应需须若当如"
)

_KNOWN_DEVICE_TYPES: Final[tuple[str, ...]] = (
    "cnc_machine",
    "hydraulic_pump",
    "induction_motor",
    "air_compressor",
    "welding_robot",
    "conveyor_drive",
)

# Domain synonym expansion for Chinese/English industrial fault terminology
_SYNONYM_EXPANSIONS: Final[dict[str, tuple[str, ...]]] = {
    "overheat": ("过温", "温升", "高温", "温度", "冷却"),
    "over_temperature": ("过温", "温升", "高温", "温度", "冷却"),
    "高温": ("过温", "温升", "温度"),
    "过温": ("温升", "高温", "温度", "油冷"),
    "bearing_vibration": ("轴承", "振动", "点蚀", "对中", "润滑"),
    "high_vibration": ("振动", "轴承", "联轴器", "动平衡"),
    "震动": ("振动", "轴承"),
    "overcurrent": ("过流", "电流", "变频器", "绕组", "oc-01", "oc-02"),
    "过流": ("电流", "变频器", "绕组", "过载"),
    "rpm_drop": ("失速", "低转速", "转速", "打滑", "编码器", "传动"),
    "掉速": ("失速", "低转速", "转速", "打滑"),
    "失速": ("低转速", "转速", "堵转", "打滑"),
    "comm_loss": ("离线", "通信", "心跳", "mqtt", "网关", "safe-01"),
    "断网": ("离线", "通信", "心跳", "mqtt"),
    "离线": ("通信", "心跳", "offline", "comm_loss"),
    "loto": ("挂牌", "上锁", "停机", "能源隔离", "零能量"),
    "挂牌": ("loto", "上锁", "停机", "隔离"),
    "停机": ("loto", "挂牌", "上锁", "审批", "急停"),
    "空压机": ("螺杆", "排气", "油气分离器", "comp-01", "air_compressor"),
    "液压泵": ("气蚀", "吸油", "滤芯", "pump-01", "hydraulic_pump"),
}


def resolve_default_sop_dir() -> Path:
    """Locate the repository ``data/sop_docs`` directory reliably across CWDs."""
    candidates = (
        Path.cwd() / "data" / "sop_docs",
        Path(__file__).resolve().parents[3] / "data" / "sop_docs",
    )
    for path in candidates:
        if path.exists() and path.is_dir():
            return path
    return candidates[1]


def _tokenize_hybrid(text: str) -> list[str]:
    """Tokenize mixed Chinese/English technical text into ASCII terms + CJK unigrams/bigrams."""
    lowered = text.lower()
    tokens: list[str] = []

    # 1. English words, fault codes (e-101, oc-02, loto), device IDs (cnc-01)
    for match in _ASCII_TOKEN_RE.finditer(lowered):
        tok = match.group(0)
        tokens.append(tok)
        if "-" in tok or "_" in tok:
            for part in re.split(r"[-_]+", tok):
                if len(part) >= 2:
                    tokens.append(part)

    # 2. CJK bigrams (high precision) + non-stopword unigrams (high recall)
    for match in _CJK_RUN_RE.finditer(lowered):
        run = match.group(0)
        for ch in run:
            if ch not in _CJK_STOP_CHARS:
                tokens.append(ch)
        for i in range(len(run) - 1):
            tokens.append(run[i : i + 2])

    return tokens


def _expand_query_tokens(query: str) -> list[str]:
    base_tokens = _tokenize_hybrid(query)
    lowered = query.lower()
    extras: list[str] = []
    for key, synonyms in _SYNONYM_EXPANSIONS.items():
        if key in lowered:
            for syn in synonyms:
                extras.extend(_tokenize_hybrid(syn))
    return base_tokens + extras


@dataclass(frozen=True)
class _IndexedChunk:
    doc_name: str
    doc_title: str
    section: str
    body: str
    device_types: frozenset[str]
    tokens: tuple[str, ...]
    tf: Counter[str]
    length: int


def _parse_markdown_file(path: Path) -> list[_IndexedChunk]:
    raw_text = path.read_text(encoding="utf-8")
    lines = raw_text.splitlines()

    doc_title = path.stem
    doc_device_types: set[str] = set()
    lowered_doc = raw_text.lower()
    for dtype in _KNOWN_DEVICE_TYPES:
        if dtype in lowered_doc:
            doc_device_types.add(dtype)

    chunks: list[_IndexedChunk] = []
    current_h2 = ""
    current_section = ""
    buffer: list[str] = []

    def _flush() -> None:
        nonlocal buffer
        body = "\n".join(buffer).strip()
        buffer = []
        if not body:
            return
        section_name = (current_section or doc_title).strip()[:200]
        # Give section heading and doc title boosted representation in token bag
        weighted_text = f"{doc_title}\n{section_name}\n{section_name}\n{body}"
        tokens = _tokenize_hybrid(weighted_text)
        if not tokens:
            return
        local_dtypes = set(doc_device_types)
        body_lower = f"{section_name}\n{body}".lower()
        for dtype in _KNOWN_DEVICE_TYPES:
            if dtype in body_lower:
                local_dtypes.add(dtype)

        chunks.append(
            _IndexedChunk(
                doc_name=path.name,
                doc_title=doc_title,
                section=section_name,
                body=body,
                device_types=frozenset(local_dtypes),
                tokens=tuple(tokens),
                tf=Counter(tokens),
                length=len(tokens),
            )
        )

    for line in lines:
        match = _HEADING_RE.match(line)
        if match:
            level = len(match.group(1))
            title = match.group(2).strip()
            if level == 1:
                _flush()
                doc_title = title
                current_h2 = ""
                current_section = title
            elif level == 2:
                _flush()
                current_h2 = title
                current_section = title
            else:
                _flush()
                current_section = f"{current_h2} / {title}" if current_h2 else title
        else:
            buffer.append(line)

    _flush()
    return chunks


def _extract_excerpt(body: str, query_tokens: set[str], max_len: int = 600) -> str:
    cleaned = re.sub(r"\n{3,}", "\n\n", body).strip()
    if len(cleaned) <= max_len:
        return cleaned

    paragraphs = [p.strip() for p in cleaned.split("\n\n") if p.strip()]
    if not paragraphs:
        return cleaned[:max_len].strip()

    scored_paras: list[tuple[int, int, str]] = []
    for idx, para in enumerate(paragraphs):
        para_tokens = set(_tokenize_hybrid(para))
        overlap = len(para_tokens & query_tokens)
        scored_paras.append((overlap, -idx, para))
    scored_paras.sort(reverse=True)

    selected: list[str] = []
    total_len = 0
    for _overlap, _neg_idx, para in scored_paras:
        if total_len + len(para) + 2 > max_len and selected:
            break
        selected.append(para)
        total_len += len(para) + 2

    excerpt = "\n\n".join(selected).strip()
    return excerpt[:max_len].strip()


class KnowledgeMcpService:
    """Pure-local hybrid RAG retrieval service backing ``knowledge-mcp``."""

    def __init__(self, sop_dir: str | Path | None = None) -> None:
        self._sop_dir = Path(sop_dir) if sop_dir is not None else resolve_default_sop_dir()
        self._chunks: list[_IndexedChunk] = []
        self._df: Counter[str] = Counter()
        self._idf: dict[str, float] = {}
        self._avg_dl: float = 1.0
        self._tfidf_vectors: list[dict[str, float]] = []
        self._tfidf_norms: list[float] = []
        self.reload_index()

    @property
    def sop_dir(self) -> Path:
        """Directory containing Markdown SOP knowledge base files."""
        return self._sop_dir

    @property
    def chunk_count(self) -> int:
        """Number of indexed SOP chunks currently loaded."""
        return len(self._chunks)

    def reload_index(self) -> int:
        """Parse all ``*.md`` files under ``sop_dir`` and rebuild BM25 + TF-IDF indexes."""
        chunks: list[_IndexedChunk] = []
        if self._sop_dir.exists() and self._sop_dir.is_dir():
            base_dir = self._sop_dir.resolve()
            for md_file in sorted(self._sop_dir.glob("*.md")):
                resolved_file = md_file.resolve()
                if not resolved_file.is_relative_to(base_dir) or not resolved_file.is_file():
                    continue
                chunks.extend(_parse_markdown_file(resolved_file))

        self._chunks = chunks
        n_docs = len(chunks)
        if n_docs == 0:
            self._df = Counter()
            self._idf = {}
            self._avg_dl = 1.0
            self._tfidf_vectors = []
            self._tfidf_norms = []
            return 0

        df: Counter[str] = Counter()
        for chunk in chunks:
            for term in chunk.tf:
                df[term] += 1

        self._df = df
        self._avg_dl = sum(c.length for c in chunks) / n_docs
        self._idf = {
            term: math.log((n_docs + 1.0) / (freq + 1.0)) + 1.0 for term, freq in df.items()
        }

        vectors: list[dict[str, float]] = []
        norms: list[float] = []
        for chunk in chunks:
            vec: dict[str, float] = {}
            norm_sq = 0.0
            for term, count in chunk.tf.items():
                weight = (1.0 + math.log(count)) * self._idf[term]
                vec[term] = weight
                norm_sq += weight * weight
            vectors.append(vec)
            norms.append(math.sqrt(norm_sq) if norm_sq > 0.0 else 1.0)

        self._tfidf_vectors = vectors
        self._tfidf_norms = norms
        return n_docs

    def search_sop_docs(
        self,
        payload: SearchSopDocsInput | Mapping[str, Any],
    ) -> SearchSopDocsOutput:
        """Hybrid BM25 + TF-IDF cosine search over industrial SOP Markdown chunks."""
        req = (
            payload
            if isinstance(payload, SearchSopDocsInput)
            else SearchSopDocsInput.model_validate(dict(payload))
        )
        if not self._chunks:
            return SearchSopDocsOutput(query=req.query, results=[], total=0)

        query_tokens = _expand_query_tokens(req.query)
        if not query_tokens:
            return SearchSopDocsOutput(query=req.query, results=[], total=0)

        query_tf = Counter(query_tokens)
        query_token_set = set(query_tokens)
        n_docs = len(self._chunks)

        # Build normalized query TF-IDF vector
        q_vec: dict[str, float] = {}
        q_norm_sq = 0.0
        for term, count in query_tf.items():
            idf = self._idf.get(term, math.log(n_docs + 1.0) + 1.0)
            w = (1.0 + math.log(count)) * idf
            q_vec[term] = w
            q_norm_sq += w * w
        q_norm = math.sqrt(q_norm_sq) if q_norm_sq > 0.0 else 1.0

        k1 = 1.5
        b = 0.75
        req_dtype = req.device_type.strip().lower() if req.device_type else None

        scored: list[tuple[float, _IndexedChunk]] = []
        for idx, chunk in enumerate(self._chunks):
            # 1. BM25 score
            bm25 = 0.0
            dl_norm = 1.0 - b + b * (chunk.length / self._avg_dl)
            for term, q_count in query_tf.items():
                freq = chunk.tf.get(term, 0)
                if freq == 0:
                    continue
                df = self._df[term]
                bm25_idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                tf_part = (freq * (k1 + 1.0)) / (freq + k1 * dl_norm)
                bm25 += bm25_idf * tf_part * (1.0 + 0.15 * min(3, q_count - 1))

            # 2. TF-IDF cosine similarity
            doc_vec = self._tfidf_vectors[idx]
            dot = sum(q_w * doc_vec[t] for t, q_w in q_vec.items() if t in doc_vec)
            cosine = dot / (q_norm * self._tfidf_norms[idx]) if dot > 0.0 else 0.0

            if bm25 <= 0.0 and cosine <= 0.0:
                continue

            norm_bm25 = bm25 / (bm25 + 6.0)
            # Hybrid fusion in [0.0, 1.0]
            hybrid = 0.55 * norm_bm25 + 0.45 * min(1.0, cosine * 1.45)

            # Bonus for exact section-title lexical match
            section_tokens = set(_tokenize_hybrid(chunk.section))
            if section_tokens and (section_tokens & query_token_set):
                sec_ratio = len(section_tokens & query_token_set) / max(1, len(section_tokens))
                hybrid += 0.14 * min(1.0, sec_ratio * 2.0)

            # Device-type affinity adjustment when caller specifies device_type
            if req_dtype:
                if req_dtype in chunk.device_types:
                    hybrid += 0.12
                elif chunk.device_types:
                    hybrid *= 0.80

            final_score = round(max(0.0, min(1.0, hybrid)), 4)
            if final_score > 0.0:
                scored.append((final_score, chunk))

        scored.sort(key=lambda item: (-item[0], item[1].doc_name, item[1].section))
        top_hits = scored[: req.top_k]

        results = [
            SopDocChunk(
                doc_name=chunk.doc_name,
                section=chunk.section,
                score=score,
                excerpt=_extract_excerpt(chunk.body, query_token_set),
            )
            for score, chunk in top_hits
        ]
        return SearchSopDocsOutput(query=req.query, results=results, total=len(results))


def build_knowledge_mcp_server(service: KnowledgeMcpService) -> Any:
    """Register ``knowledge-mcp`` tools on a standard ``FastMCP`` server if ``mcp`` is installed."""
    try:
        from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]
    except ImportError:
        return None

    mcp = FastMCP("knowledge-mcp")

    @mcp.tool()
    def search_sop_docs(
        query: str,
        top_k: int = 3,
        device_type: str | None = None,
    ) -> dict[str, Any]:
        start = time.perf_counter()
        try:
            data = service.search_sop_docs(
                SearchSopDocsInput(query=query, top_k=top_k, device_type=device_type)
            )
            return McpToolEnvelope(
                ok=True,
                tool="search_sop_docs",
                data=data,
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")
        except Exception as exc:  # noqa: BLE001 - MCP tool boundary returns error envelope
            return McpToolEnvelope(
                ok=False,
                tool="search_sop_docs",
                error=str(exc),
                latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            ).model_dump(mode="json")

    return mcp


__all__ = [
    "KnowledgeMcpService",
    "build_knowledge_mcp_server",
    "resolve_default_sop_dir",
]
