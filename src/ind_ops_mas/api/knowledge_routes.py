"""Dynamic SOP knowledge base REST API routes with RBAC, multi-format upload & live search."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path as FilePath
from typing import Annotated, Any, cast
from uuid import uuid4

from fastapi import APIRouter, Depends, Path, Query, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from starlette.datastructures import UploadFile as StarletteUploadFile

from ind_ops_mas.api.auth import AuthContext, resolve_auth_context
from ind_ops_mas.api.runtime import ApiRuntime, ApiServiceError
from ind_ops_mas.contracts.api import (
    KnowledgeChunkItem,
    KnowledgeDocDeleteResponse,
    KnowledgeDocDetailResponse,
    KnowledgeDocListResponse,
    KnowledgeDocSummary,
    KnowledgeDocUpdateRequest,
    KnowledgeFileFormat,
    KnowledgeScopeType,
    KnowledgeSearchRequest,
    KnowledgeTextCreateRequest,
)
from ind_ops_mas.contracts.common import DEVICE_ID_PATTERN, LINE_ID_PATTERN, utc_now
from ind_ops_mas.contracts.mcp_tools import (
    McpServerName,
    SearchSopDocsInput,
    SearchSopDocsOutput,
)
from ind_ops_mas.db.models import AuditLog, Device, ProductionLine, SopChunk, SopDocument
from ind_ops_mas.knowledge.parser import (
    MAX_UPLOAD_BYTES,
    DocumentParseError,
    format_scope_label,
    parse_document_bytes,
    sanitize_filename,
    split_into_chunks,
)
from ind_ops_mas.mcp_servers.knowledge_mcp import (
    BuiltinSopDocumentView,
    KnowledgeMcpService,
    load_builtin_sop_document_views,
    resolve_default_sop_dir,
)
from ind_ops_mas.security import UserRole

knowledge_router = APIRouter(tags=["knowledge"])

_ADMIN_ONLY: tuple[UserRole, ...] = (UserRole.ADMIN,)
_ADMIN_OR_OPERATOR: tuple[UserRole, ...] = (UserRole.ADMIN, UserRole.OPERATOR)
_DEVICE_ID_RE = re.compile(DEVICE_ID_PATTERN)
_LINE_ID_RE = re.compile(LINE_ID_PATTERN)
_UPLOAD_READ_CHUNK = 64 * 1024
_UPLOAD_CONTENT_LENGTH_CEILING = MAX_UPLOAD_BYTES + 1024 * 1024
_VALID_SCOPE_TYPES: frozenset[str] = frozenset({"device", "device_type", "line", "global"})


def _guard_upload_request(request: Request) -> AuthContext:
    """Enforce auth/RBAC and Content-Length cap BEFORE Starlette parses multipart form data."""
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_OR_OPERATOR)
    raw_content_length = request.headers.get("content-length")
    if raw_content_length is not None:
        try:
            declared_length = int(raw_content_length.strip())
        except ValueError:
            declared_length = None
        if declared_length is not None and declared_length > _UPLOAD_CONTENT_LENGTH_CEILING:
            raise ApiServiceError(
                413,
                "PAYLOAD_TOO_LARGE",
                "上传文件超过 10 MB 大小上限，请压缩或拆分后重新上传。",
                detail={
                    "max_bytes": MAX_UPLOAD_BYTES,
                    "content_length": declared_length,
                },
            )
    return auth_ctx


def _get_runtime(request: Request) -> ApiRuntime:
    runtime: ApiRuntime = request.app.state.runtime
    return runtime


def _require_knowledge_mcp_enabled(runtime: ApiRuntime) -> None:
    if not runtime.mcp_manager.is_enabled(McpServerName.KNOWLEDGE):
        raise ApiServiceError(
            503,
            "MCP_SERVER_DISABLED",
            "MCP server 'knowledge-mcp' is currently disabled via hot-plug toggle.",
            detail={"server_name": McpServerName.KNOWLEDGE.value, "enabled": False},
        )


def _get_knowledge_service(runtime: ApiRuntime) -> KnowledgeMcpService | None:
    raw_gateway = getattr(runtime.mcp_manager, "raw_gateway", None)
    if raw_gateway is not None:
        svc = getattr(raw_gateway, "knowledge", None)
        if isinstance(svc, KnowledgeMcpService):
            return svc
    return None


def _resolve_sop_dir(runtime: ApiRuntime) -> FilePath:
    svc = _get_knowledge_service(runtime)
    if svc is not None:
        return svc.sop_dir
    return resolve_default_sop_dir()


def _reload_runtime_knowledge_index(runtime: ApiRuntime) -> None:
    raw_gateway = getattr(runtime.mcp_manager, "raw_gateway", None)
    if raw_gateway is not None:
        reload_fn = getattr(raw_gateway, "reload_knowledge_index", None)
        if callable(reload_fn):
            reload_fn()
            return
    svc = _get_knowledge_service(runtime)
    if svc is not None:
        svc.reload_index()


def _normalize_optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def _validate_and_normalize_scope(
    session: Session,
    *,
    scope_type: KnowledgeScopeType,
    device_id: str | None,
    device_type: str | None,
    line_id: str | None,
) -> tuple[str | None, str | None, str | None]:
    """Validate scope fields and target existence in DB, clearing irrelevant fields."""
    norm_dev = _normalize_optional_str(device_id)
    norm_dtype = _normalize_optional_str(device_type)
    norm_line = _normalize_optional_str(line_id)

    if scope_type == "device":
        if norm_dev is None:
            raise ApiServiceError(
                422,
                "VALIDATION_ERROR",
                "当 scope_type='device' 时必须指定 device_id。",
                detail={"field": "device_id", "scope_type": scope_type},
            )
        if not _DEVICE_ID_RE.fullmatch(norm_dev):
            raise ApiServiceError(
                422,
                "VALIDATION_ERROR",
                f"无效的 device_id 格式：'{norm_dev}'。",
                detail={"field": "device_id", "device_id": norm_dev},
            )
        dev = session.scalar(select(Device).where(Device.device_id == norm_dev))
        if dev is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"目标设备 '{norm_dev}' 不存在，无法绑定专属手册。",
                detail={"device_id": norm_dev},
            )
        return dev.device_id, None, None

    if scope_type == "line":
        if norm_line is None:
            raise ApiServiceError(
                422,
                "VALIDATION_ERROR",
                "当 scope_type='line' 时必须指定 line_id。",
                detail={"field": "line_id", "scope_type": scope_type},
            )
        if not _LINE_ID_RE.fullmatch(norm_line):
            raise ApiServiceError(
                422,
                "VALIDATION_ERROR",
                f"无效的 line_id 格式：'{norm_line}'。",
                detail={"field": "line_id", "line_id": norm_line},
            )
        line = session.scalar(select(ProductionLine).where(ProductionLine.line_id == norm_line))
        if line is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"目标产线 '{norm_line}' 不存在，无法绑定产线手册。",
                detail={"line_id": norm_line},
            )
        return None, None, line.line_id

    if scope_type == "device_type":
        if norm_dtype is None:
            raise ApiServiceError(
                422,
                "VALIDATION_ERROR",
                "当 scope_type='device_type' 时必须指定 device_type。",
                detail={"field": "device_type", "scope_type": scope_type},
            )
        if len(norm_dtype) > 64:
            raise ApiServiceError(
                422,
                "VALIDATION_ERROR",
                "device_type 长度不能超过 64 字符。",
                detail={"field": "device_type"},
            )
        return None, norm_dtype, None

    # scope_type == "global"
    return None, None, None


def _split_keywords_str(raw: str) -> list[str]:
    if not raw or not raw.strip():
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def _doc_to_summary(doc: SopDocument) -> KnowledgeDocSummary:
    fmt = cast(KnowledgeFileFormat, doc.file_format)
    scope = cast(KnowledgeScopeType, doc.scope_type)
    return KnowledgeDocSummary(
        doc_id=doc.doc_id,
        title=doc.title,
        filename=doc.filename,
        file_format=fmt,
        scope_type=scope,
        device_id=doc.device_id,
        device_type=doc.device_type,
        line_id=doc.line_id,
        scope_label=format_scope_label(
            scope,
            device_id=doc.device_id,
            device_type=doc.device_type,
            line_id=doc.line_id,
            is_builtin=False,
        ),
        description=doc.description or "",
        chunk_count=int(doc.chunk_count or 0),
        char_count=int(doc.char_count or 0),
        is_active=bool(doc.is_active),
        is_builtin=False,
        uploaded_by=doc.uploaded_by or "system",
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


def _builtin_to_summary(view: BuiltinSopDocumentView) -> KnowledgeDocSummary:
    return KnowledgeDocSummary(
        doc_id=view.doc_id,
        title=view.title,
        filename=view.filename,
        file_format="md",
        scope_type="global",
        device_id=None,
        device_type=None,
        line_id=None,
        scope_label=format_scope_label("global", is_builtin=True),
        description=view.description,
        chunk_count=view.chunk_count,
        char_count=view.char_count,
        is_active=True,
        is_builtin=True,
        uploaded_by="system",
        created_at=view.created_at,
        updated_at=view.updated_at,
    )


def _record_kb_audit(
    session: Session,
    *,
    tool_name: str,
    caller_agent: str,
    arguments: dict[str, Any],
    ok: bool = True,
    error_message: str | None = None,
    latency_ms: float = 0.0,
) -> None:
    session.add(
        AuditLog(
            trace_id=f"trace-kb-{uuid4().hex[:10]}",
            server_name="knowledge-api",
            caller_agent=caller_agent,
            tool_name=tool_name,
            arguments_json=json.dumps(arguments, ensure_ascii=False, default=str),
            ok=ok,
            error_message=error_message,
            latency_ms=max(0.0, round(latency_ms, 3)),
            created_at=utc_now(),
        )
    )


def _persist_document_and_chunks(
    session: Session,
    *,
    title: str,
    filename: str,
    file_format: KnowledgeFileFormat,
    scope_type: KnowledgeScopeType,
    device_id: str | None,
    device_type: str | None,
    line_id: str | None,
    description: str,
    content_text: str,
    uploaded_by: str,
) -> SopDocument:
    parsed_chunks = split_into_chunks(content_text, title)
    if not parsed_chunks:
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            "未能从文档中切分出有效知识片段，请检查文档正文内容。",
        )

    doc_id = f"sop-{uuid4().hex[:10]}"
    now = utc_now()
    doc = SopDocument(
        doc_id=doc_id,
        title=title[:200],
        filename=filename[:255],
        file_format=file_format,
        scope_type=scope_type,
        device_id=device_id,
        device_type=device_type,
        line_id=line_id,
        description=description[:1000],
        content_text=content_text,
        chunk_count=len(parsed_chunks),
        char_count=len(content_text),
        is_active=True,
        uploaded_by=uploaded_by,
        created_at=now,
        updated_at=now,
    )
    session.add(doc)
    session.flush()

    chunk_rows = [
        SopChunk(
            chunk_id=f"{doc_id}#c{ch.chunk_index + 1:02d}",
            doc_id=doc_id,
            chunk_index=ch.chunk_index,
            section_title=ch.section_title[:200],
            content=ch.content,
            keywords=",".join(ch.keywords),
            char_count=ch.char_count,
        )
        for ch in parsed_chunks
    ]
    session.add_all(chunk_rows)
    return doc


# ---------------------------------------------------------------------------
# 1. List & Inspect SOP Knowledge Documents
# ---------------------------------------------------------------------------


@knowledge_router.get("/api/knowledge/docs", response_model=KnowledgeDocListResponse)
def list_knowledge_docs(
    request: Request,
    scope_type: KnowledgeScopeType | None = None,
    device_id: Annotated[str | None, Query(pattern=DEVICE_ID_PATTERN)] = None,
    line_id: Annotated[str | None, Query(pattern=LINE_ID_PATTERN)] = None,
    device_type: Annotated[str | None, Query(max_length=64)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    include_builtin: bool = True,
) -> KnowledgeDocListResponse:
    runtime = _get_runtime(request)
    resolve_auth_context(request)

    q_lower = q.strip().lower() if q and q.strip() else None
    norm_dev = _normalize_optional_str(device_id)
    norm_line = _normalize_optional_str(line_id)
    norm_dtype = _normalize_optional_str(device_type)

    items: list[KnowledgeDocSummary] = []

    with runtime.session_factory() as session:
        stmt = select(SopDocument).order_by(SopDocument.updated_at.desc(), SopDocument.doc_id)
        if scope_type is not None:
            stmt = stmt.where(SopDocument.scope_type == scope_type)
        if norm_dev is not None:
            stmt = stmt.where(SopDocument.device_id == norm_dev)
        if norm_line is not None:
            stmt = stmt.where(SopDocument.line_id == norm_line)
        if norm_dtype is not None:
            stmt = stmt.where(SopDocument.device_type == norm_dtype)

        for doc in session.scalars(stmt).all():
            summary = _doc_to_summary(doc)
            if q_lower and not (
                q_lower in summary.title.lower()
                or q_lower in summary.filename.lower()
                or q_lower in summary.description.lower()
            ):
                continue
            items.append(summary)

    if (
        include_builtin
        and norm_dev is None
        and norm_line is None
        and norm_dtype is None
        and (scope_type is None or scope_type == "global")
    ):
        for view in load_builtin_sop_document_views(_resolve_sop_dir(runtime)):
            summary = _builtin_to_summary(view)
            if q_lower and not (
                q_lower in summary.title.lower()
                or q_lower in summary.filename.lower()
                or q_lower in summary.description.lower()
            ):
                continue
            items.append(summary)

    builtin_count = sum(1 for item in items if item.is_builtin)
    custom_count = len(items) - builtin_count
    active_chunks = sum(item.chunk_count for item in items if item.is_active)

    return KnowledgeDocListResponse(
        total=len(items),
        builtin_count=builtin_count,
        custom_count=custom_count,
        active_chunks=active_chunks,
        items=items,
    )


@knowledge_router.get("/api/knowledge/docs/{doc_id}", response_model=KnowledgeDocDetailResponse)
def get_knowledge_doc(
    request: Request,
    doc_id: Annotated[str, Path(min_length=2, max_length=128)],
) -> KnowledgeDocDetailResponse:
    runtime = _get_runtime(request)
    resolve_auth_context(request)

    if "/" in doc_id or "\\" in doc_id or ".." in doc_id:
        raise ApiServiceError(
            404,
            "RESOURCE_NOT_FOUND",
            f"SOP document '{doc_id}' not found.",
            detail={"doc_id": doc_id},
        )

    if doc_id.startswith("builtin:"):
        for view in load_builtin_sop_document_views(_resolve_sop_dir(runtime)):
            if view.doc_id == doc_id:
                summary = _builtin_to_summary(view)
                return KnowledgeDocDetailResponse(
                    **summary.model_dump(),
                    content_text=view.content_text,
                    chunks=[
                        KnowledgeChunkItem(
                            chunk_id=ch["chunk_id"],
                            chunk_index=ch["chunk_index"],
                            section_title=ch["section_title"],
                            content=ch["content"],
                            keywords=list(ch["keywords"]),
                            char_count=ch["char_count"],
                        )
                        for ch in view.chunks
                    ],
                )
        raise ApiServiceError(
            404,
            "RESOURCE_NOT_FOUND",
            f"Built-in SOP document '{doc_id}' not found.",
            detail={"doc_id": doc_id},
        )

    with runtime.session_factory() as session:
        doc = session.scalar(
            select(SopDocument)
            .options(selectinload(SopDocument.chunks))
            .where(SopDocument.doc_id == doc_id)
        )
        if doc is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"SOP document '{doc_id}' not found.",
                detail={"doc_id": doc_id},
            )
        summary = _doc_to_summary(doc)
        chunks = [
            KnowledgeChunkItem(
                chunk_id=ch.chunk_id,
                chunk_index=ch.chunk_index,
                section_title=ch.section_title,
                content=ch.content,
                keywords=_split_keywords_str(ch.keywords),
                char_count=ch.char_count,
            )
            for ch in doc.chunks
        ]
        return KnowledgeDocDetailResponse(
            **summary.model_dump(),
            content_text=doc.content_text,
            chunks=chunks,
        )


# ---------------------------------------------------------------------------
# 2. Upload File / Create Text SOP Manual (Admin & Operator)
# ---------------------------------------------------------------------------


@knowledge_router.post(
    "/api/knowledge/docs/upload",
    response_model=KnowledgeDocSummary,
    status_code=status.HTTP_201_CREATED,
)
async def upload_knowledge_doc(
    request: Request,
    auth_ctx: Annotated[AuthContext, Depends(_guard_upload_request)],
) -> KnowledgeDocSummary:
    t0 = time.perf_counter()
    runtime = _get_runtime(request)
    uploaded_by = auth_ctx.user.username if auth_ctx.user is not None else "system"

    try:
        form = await request.form()
    except Exception as exc:
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            "上传表单格式无效，请使用 multipart/form-data 提交文件。",
        ) from exc

    try:
        raw_file = form.get("file")
        if not isinstance(raw_file, StarletteUploadFile):
            raise ApiServiceError(
                422,
                "VALIDATION_ERROR",
                "缺少必填的上传文件字段 'file'。",
                detail={"field": "file"},
            )

        def _form_str(name: str, default: str | None = None) -> str | None:
            val = form.get(name)
            if val is None or isinstance(val, StarletteUploadFile):
                return default
            return str(val)

        title = _form_str("title")
        raw_scope_type = (_form_str("scope_type", "global") or "global").strip()
        if raw_scope_type not in _VALID_SCOPE_TYPES:
            raise ApiServiceError(
                422,
                "VALIDATION_ERROR",
                f"无效的作用域类型 '{raw_scope_type}'，仅支持 device / device_type / line / global。",
                detail={"field": "scope_type", "scope_type": raw_scope_type},
            )
        scope_type = cast(KnowledgeScopeType, raw_scope_type)
        device_id = _form_str("device_id")
        device_type = _form_str("device_type")
        line_id = _form_str("line_id")
        description = _form_str("description", "") or ""
        upload_filename = raw_file.filename or ""

        # Stream-read upload with strict size ceiling (+1 byte sentinel) to prevent memory exhaustion
        chunks_buf: list[bytes] = []
        total_bytes = 0
        while True:
            buf = await raw_file.read(_UPLOAD_READ_CHUNK)
            if not buf:
                break
            total_bytes += len(buf)
            if total_bytes > MAX_UPLOAD_BYTES:
                raise ApiServiceError(
                    413,
                    "PAYLOAD_TOO_LARGE",
                    "上传文件超过 10 MB 大小上限，请压缩或拆分后重新上传。",
                    detail={"max_bytes": MAX_UPLOAD_BYTES},
                )
            chunks_buf.append(buf)
        raw_bytes = b"".join(chunks_buf)
    finally:
        await form.close()

    try:
        parsed = parse_document_bytes(upload_filename, raw_bytes)
    except DocumentParseError as exc:
        raise ApiServiceError(
            exc.status_code,
            exc.error_code,
            exc.message,
        ) from exc

    resolved_title = _normalize_optional_str(title) or parsed.title
    if len(resolved_title) < 2 or len(resolved_title) > 200:
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            "手册标题长度必须在 2 至 200 个字符之间。",
            detail={"field": "title"},
        )

    cleaned_desc = (description or "").strip()[:1000]

    with runtime.session_factory() as session:
        norm_dev, norm_dtype, norm_line = _validate_and_normalize_scope(
            session,
            scope_type=scope_type,
            device_id=device_id,
            device_type=device_type,
            line_id=line_id,
        )
        doc = _persist_document_and_chunks(
            session,
            title=resolved_title,
            filename=parsed.filename,
            file_format=parsed.file_format,
            scope_type=scope_type,
            device_id=norm_dev,
            device_type=norm_dtype,
            line_id=norm_line,
            description=cleaned_desc,
            content_text=parsed.content_text,
            uploaded_by=uploaded_by,
        )
        _record_kb_audit(
            session,
            tool_name="upload_sop_doc",
            caller_agent=uploaded_by,
            arguments={
                "doc_id": doc.doc_id,
                "filename": doc.filename,
                "file_format": doc.file_format,
                "scope_type": doc.scope_type,
                "device_id": doc.device_id,
                "device_type": doc.device_type,
                "line_id": doc.line_id,
                "chunk_count": doc.chunk_count,
            },
            ok=True,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )
        session.commit()
        summary = _doc_to_summary(doc)

    _reload_runtime_knowledge_index(runtime)
    return summary


@knowledge_router.post(
    "/api/knowledge/docs/text",
    response_model=KnowledgeDocSummary,
    status_code=status.HTTP_201_CREATED,
)
def create_knowledge_doc_text(
    request: Request,
    payload: KnowledgeTextCreateRequest,
) -> KnowledgeDocSummary:
    t0 = time.perf_counter()
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_OR_OPERATOR)
    uploaded_by = auth_ctx.user.username if auth_ctx.user is not None else "system"

    if "\x00" in payload.content or "\x00" in payload.title:
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            "手册标题或正文包含非法 NUL 字节，已拒绝保存。",
            detail={"field": "content"},
        )

    content_cleaned = payload.content.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not content_cleaned:
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            "手册正文内容不能为空白。",
            detail={"field": "content"},
        )

    safe_filename = sanitize_filename(f"{payload.title}.{payload.file_format}")

    with runtime.session_factory() as session:
        norm_dev, norm_dtype, norm_line = _validate_and_normalize_scope(
            session,
            scope_type=payload.scope_type,
            device_id=payload.device_id,
            device_type=payload.device_type,
            line_id=payload.line_id,
        )
        doc = _persist_document_and_chunks(
            session,
            title=payload.title,
            filename=safe_filename,
            file_format=payload.file_format,
            scope_type=payload.scope_type,
            device_id=norm_dev,
            device_type=norm_dtype,
            line_id=norm_line,
            description=payload.description,
            content_text=content_cleaned,
            uploaded_by=uploaded_by,
        )
        _record_kb_audit(
            session,
            tool_name="create_sop_doc_text",
            caller_agent=uploaded_by,
            arguments={
                "doc_id": doc.doc_id,
                "title": doc.title,
                "file_format": doc.file_format,
                "scope_type": doc.scope_type,
                "device_id": doc.device_id,
                "device_type": doc.device_type,
                "line_id": doc.line_id,
                "chunk_count": doc.chunk_count,
            },
            ok=True,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )
        session.commit()
        summary = _doc_to_summary(doc)

    _reload_runtime_knowledge_index(runtime)
    return summary


# ---------------------------------------------------------------------------
# 3. Update & Delete SOP Document (RBAC + Builtin Protection)
# ---------------------------------------------------------------------------


@knowledge_router.patch(
    "/api/knowledge/docs/{doc_id}",
    response_model=KnowledgeDocSummary,
)
def update_knowledge_doc(
    request: Request,
    doc_id: Annotated[str, Path(min_length=2, max_length=128)],
    payload: KnowledgeDocUpdateRequest,
) -> KnowledgeDocSummary:
    t0 = time.perf_counter()
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_OR_OPERATOR)
    actor = auth_ctx.user.username if auth_ctx.user is not None else "system"

    if doc_id.startswith("builtin:"):
        raise ApiServiceError(
            409,
            "CONFLICT",
            "内置预置 SOP 手册为只读资产，不可修改或停用。",
            detail={"doc_id": doc_id, "is_builtin": True},
        )

    with runtime.session_factory() as session:
        doc = session.scalar(select(SopDocument).where(SopDocument.doc_id == doc_id))
        if doc is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"SOP document '{doc_id}' not found.",
                detail={"doc_id": doc_id},
            )

        fields_set = payload.model_fields_set
        next_scope = cast(
            KnowledgeScopeType,
            payload.scope_type if payload.scope_type is not None else doc.scope_type,
        )
        next_dev = payload.device_id if "device_id" in fields_set else doc.device_id
        next_dtype = payload.device_type if "device_type" in fields_set else doc.device_type
        next_line = payload.line_id if "line_id" in fields_set else doc.line_id

        norm_dev, norm_dtype, norm_line = _validate_and_normalize_scope(
            session,
            scope_type=next_scope,
            device_id=next_dev,
            device_type=next_dtype,
            line_id=next_line,
        )

        if payload.title is not None:
            doc.title = payload.title
        if payload.description is not None:
            doc.description = payload.description
        doc.scope_type = next_scope
        doc.device_id = norm_dev
        doc.device_type = norm_dtype
        doc.line_id = norm_line
        if payload.is_active is not None:
            doc.is_active = payload.is_active
        doc.updated_at = utc_now()

        _record_kb_audit(
            session,
            tool_name="update_sop_doc",
            caller_agent=actor,
            arguments={
                "doc_id": doc.doc_id,
                "scope_type": doc.scope_type,
                "device_id": doc.device_id,
                "device_type": doc.device_type,
                "line_id": doc.line_id,
                "is_active": doc.is_active,
            },
            ok=True,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )
        session.commit()
        summary = _doc_to_summary(doc)

    _reload_runtime_knowledge_index(runtime)
    return summary


@knowledge_router.delete(
    "/api/knowledge/docs/{doc_id}",
    response_model=KnowledgeDocDeleteResponse,
)
def delete_knowledge_doc(
    request: Request,
    doc_id: Annotated[str, Path(min_length=2, max_length=128)],
) -> KnowledgeDocDeleteResponse:
    t0 = time.perf_counter()
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request, required_roles=_ADMIN_ONLY)
    actor = auth_ctx.user.username if auth_ctx.user is not None else "system"

    if doc_id.startswith("builtin:"):
        raise ApiServiceError(
            409,
            "CONFLICT",
            "内置预置 SOP 手册为只读资产，不可删除。",
            detail={"doc_id": doc_id, "is_builtin": True},
        )

    with runtime.session_factory() as session:
        doc = session.scalar(select(SopDocument).where(SopDocument.doc_id == doc_id))
        if doc is None:
            raise ApiServiceError(
                404,
                "RESOURCE_NOT_FOUND",
                f"SOP document '{doc_id}' not found.",
                detail={"doc_id": doc_id},
            )
        title = doc.title
        session.delete(doc)
        _record_kb_audit(
            session,
            tool_name="delete_sop_doc",
            caller_agent=actor,
            arguments={"doc_id": doc_id, "title": title},
            ok=True,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )
        session.commit()

    _reload_runtime_knowledge_index(runtime)
    return KnowledgeDocDeleteResponse(ok=True, deleted_doc_id=doc_id)


# ---------------------------------------------------------------------------
# 4. Live Scoped Retrieval Sandbox (Backed by knowledge-mcp)
# ---------------------------------------------------------------------------


@knowledge_router.post("/api/knowledge/search", response_model=SearchSopDocsOutput)
def search_knowledge_docs(
    request: Request,
    payload: KnowledgeSearchRequest,
) -> SearchSopDocsOutput:
    runtime = _get_runtime(request)
    auth_ctx = resolve_auth_context(request)
    _require_knowledge_mcp_enabled(runtime)

    if not payload.query.strip():
        raise ApiServiceError(
            422,
            "VALIDATION_ERROR",
            "检索关键词不能为空白。",
            detail={"field": "query"},
        )

    resolved_dev = _normalize_optional_str(payload.device_id)
    resolved_dtype = _normalize_optional_str(payload.device_type)
    resolved_line = _normalize_optional_str(payload.line_id)

    if resolved_dev and (resolved_dtype is None or resolved_line is None):
        with runtime.session_factory() as session:
            dev = session.scalar(select(Device).where(Device.device_id == resolved_dev))
            if dev is not None:
                if resolved_dtype is None:
                    resolved_dtype = dev.device_type
                if resolved_line is None:
                    resolved_line = dev.line_id

    search_input = SearchSopDocsInput(
        query=payload.query.strip(),
        top_k=payload.top_k,
        device_id=resolved_dev,
        device_type=resolved_dtype,
        line_id=resolved_line,
    )

    caller = auth_ctx.user.username if auth_ctx.user is not None else "knowledge-sandbox"
    raw_gateway = getattr(runtime.mcp_manager, "raw_gateway", None)
    if raw_gateway is not None and hasattr(raw_gateway, "call_tool"):
        envelope = raw_gateway.call_tool(
            "search_sop_docs",
            search_input,
            server_name=McpServerName.KNOWLEDGE,
            caller_agent=caller,
        )
        if not envelope.ok or envelope.data is None:
            raise ApiServiceError(
                500,
                "KNOWLEDGE_SEARCH_FAILED",
                envelope.error or "Knowledge retrieval failed.",
            )
        return cast(SearchSopDocsOutput, envelope.data)

    # Fallback if a custom lightweight McpManager was injected in tests
    svc = KnowledgeMcpService(
        sop_dir=_resolve_sop_dir(runtime),
        session_factory=runtime.session_factory,
    )
    return svc.search_sop_docs(search_input)


__all__ = ["knowledge_router"]
