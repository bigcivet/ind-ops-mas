"""Comprehensive tests for PR #13: Dynamic SOP Knowledge Base, multi-format parsing,
3-tier scoped retrieval, 0s hot reload, multi-agent citations, RBAC, and SQLite migration.
"""

from __future__ import annotations

import io
import sqlite3
import struct
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import inspect, select

from ind_ops_mas.api import create_app
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts import (
    CollaborationResponse,
    KnowledgeDocDeleteResponse,
    KnowledgeDocDetailResponse,
    KnowledgeDocListResponse,
    KnowledgeDocSummary,
    LoginResponse,
    SearchSopDocsOutput,
)
from ind_ops_mas.db import (
    AuditLog,
    Device,
    SopChunk,
    SopDocument,
    TelemetryRecord,
    get_session_factory,
    init_db,
)
from ind_ops_mas.knowledge import (
    DocumentParseError,
    parse_document_bytes,
    sanitize_filename,
    split_into_chunks,
)


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def _make_settings(*, auth_required: bool = False) -> Settings:
    return Settings(
        _env_file=None,
        llm_api_key="",
        offline_fallback=True,
        live_telemetry=False,
        embedded_mqtt_broker=False,
        auth_required=auth_required,
    )


def _login_headers(client: TestClient, username: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    parsed = LoginResponse.model_validate(resp.json())
    return {"Authorization": f"Bearer {parsed.token}"}


def _build_real_text_pdf_bytes(pages: list[str]) -> bytes:
    """Programmatically construct a valid multi-page text PDF using pypdf."""
    writer = PdfWriter()
    for text in pages:
        page = writer.add_blank_page(width=595, height=842)
        font_dict = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = writer._add_object(font_dict)
        resources = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
            }
        )
        page[NameObject("/Resources")] = resources

        lines = text.splitlines()
        stream_ops = ["BT", "/F1 12 Tf", "72 760 Td", "16 TL"]
        for idx, line in enumerate(lines):
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            if idx == 0:
                stream_ops.append(f"({escaped}) Tj")
            else:
                stream_ops.append(f"T* ({escaped}) Tj")
        stream_ops.append("ET")
        content_stream = DecodedStreamObject()
        content_stream.set_data("\n".join(stream_ops).encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(content_stream)

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _build_blank_pdf_bytes(page_count: int = 1) -> bytes:
    """Construct a valid PDF with blank pages (simulating scanned image-only PDF)."""
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=595, height=842)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _build_encrypted_pdf_bytes() -> bytes:
    """Construct a password-protected PDF using pypdf."""
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    writer.encrypt("secret-factory-pass")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _build_real_docx_bytes(
    *,
    document_xml: str | None = None,
    extra_entries: dict[str, bytes] | None = None,
) -> bytes:
    """Programmatically construct a valid standard OOXML .docx archive."""
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    doc_xml = document_xml or (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        "<w:p><w:pPr><w:pStyle w:val=\"Heading1\"/></w:pPr>"
        "<w:r><w:t>定制 CNC-01 电主轴专项维修手册</w:t></w:r></w:p>"
        "<w:p><w:pPr><w:pStyle w:val=\"Heading2\"/></w:pPr>"
        "<w:r><w:t>1.2 故障码 ERR-DOCX-4040 处理规程</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>当主轴编码器触发 ERR-DOCX-4040 报警时，先执行 LOTO 断电，再清洗光栅读数头并复测间隙 0.15mm。</w:t></w:r></w:p>"
        "<w:tbl>"
        "<w:tr>"
        "<w:tc><w:p><w:r><w:t>故障代码</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>排查动作</w:t></w:r></w:p></w:tc>"
        "</w:tr>"
        "<w:tr>"
        "<w:tc><w:p><w:r><w:t>ERR-DOCX-4040</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>检查光栅读数头与屏蔽线接地</w:t></w:r></w:p></w:tc>"
        "</w:tr>"
        "</w:tbl>"
        "</w:body>"
        "</w:document>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        zf.writestr("_rels/.rels", rels.encode("utf-8"))
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))
        if extra_entries:
            for name, payload in extra_entries.items():
                zf.writestr(name, payload)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1. Multi-format Parser, Smart Chunker & Security Guardrails Unit Tests
# ---------------------------------------------------------------------------


def test_parser_supports_pdf_docx_md_txt_and_gbk_encoding() -> None:
    # 1. Real PDF (2 pages)
    pdf_bytes = _build_real_text_pdf_bytes(
        [
            "CNC-01 Spindle Manual Page 1\nFault Code ERR-PDF-7788: Coolant valve stuck.",
            "Page 2 Calibration\nReset coolant actuator V-12 and verify flow >= 18 L/min.",
        ]
    )
    parsed_pdf = parse_document_bytes("cnc01_spindle_manual.pdf", pdf_bytes)
    assert parsed_pdf.file_format == "pdf"
    assert parsed_pdf.page_count == 2
    assert "## 第 1 页" in parsed_pdf.content_text
    assert "## 第 2 页" in parsed_pdf.content_text
    assert "ERR-PDF-7788" in parsed_pdf.content_text
    assert "V-12" in parsed_pdf.content_text

    pdf_chunks = split_into_chunks(parsed_pdf.content_text, parsed_pdf.title)
    assert len(pdf_chunks) >= 2
    assert any("ERR-PDF-7788" in ch.content for ch in pdf_chunks)
    assert any("ERR-PDF-7788" in ch.keywords for ch in pdf_chunks)

    # 2. Real DOCX (headings + paragraph + table)
    docx_bytes = _build_real_docx_bytes()
    parsed_docx = parse_document_bytes("cnc_docx_manual.docx", docx_bytes)
    assert parsed_docx.file_format == "docx"
    assert "# 定制 CNC-01 电主轴专项维修手册" in parsed_docx.content_text
    assert "## 1.2 故障码 ERR-DOCX-4040 处理规程" in parsed_docx.content_text
    assert "| 故障代码 | 排查动作 |" in parsed_docx.content_text
    assert "ERR-DOCX-4040" in parsed_docx.content_text

    docx_chunks = split_into_chunks(parsed_docx.content_text, parsed_docx.title)
    assert len(docx_chunks) >= 1
    assert any("1.2 故障码 ERR-DOCX-4040 处理规程" in ch.section_title for ch in docx_chunks)

    # 3. Markdown (UTF-8 with BOM)
    md_text = (
        "# 液压泵专属排查指南\n\n"
        "## 第一章 吸油口排查\n"
        "出现 ERR-PUMP-2201 时检查吸油滤芯压差与法兰密封圈。\n\n"
        "【应急处置】\n"
        "若油温高于 78°C，立即降载并申请停机检修。"
    )
    parsed_md = parse_document_bytes("pump_sop.md", md_text.encode("utf-8-sig"))
    assert parsed_md.file_format == "md"
    md_chunks = split_into_chunks(parsed_md.content_text, parsed_md.title)
    assert len(md_chunks) >= 2
    assert any("ERR-PUMP-2201" in ch.keywords for ch in md_chunks)

    # 4. TXT (GB18030 / GBK encoded legacy industrial doc)
    gbk_text = "第1章 电机绕组检测\r\n故障码 ERR-MTR-3005 提示相间绝缘偏低，需使用 1000V 兆欧表复测。\r\n"
    parsed_txt = parse_document_bytes("legacy_motor.txt", gbk_text.encode("gb18030"))
    assert parsed_txt.file_format == "txt"
    assert "ERR-MTR-3005" in parsed_txt.content_text
    assert "\r" not in parsed_txt.content_text


def test_parser_security_guardrails_zip_bomb_xxe_pdf_edge_cases_and_path_traversal() -> None:
    # 1. Path traversal filename sanitization
    assert sanitize_filename("../../evil.md") == "evil.md"
    assert sanitize_filename(r"..\..\Windows\System32\manual..test.pdf") == "manual_test.pdf"
    assert sanitize_filename("../../../etc/passwd.txt") == "passwd.txt"

    # 2. Disallowed extensions
    for bad_name in ("malware.exe", "page.html", "script.js", "archive.zip"):
        with pytest.raises(DocumentParseError) as exc_info:
            parse_document_bytes(bad_name, b"hello")
        assert exc_info.value.status_code == 422

    # 3. Oversized file (> 10 MB) -> 413
    oversized = b"A" * (10 * 1024 * 1024 + 1)
    with pytest.raises(DocumentParseError) as size_exc:
        parse_document_bytes("huge.txt", oversized)
    assert size_exc.value.status_code == 413

    # 4. High-compression Zip Bomb DOCX (small compressed payload, > 25 MB uncompressed)
    bomb_payload = b"0" * (26 * 1024 * 1024)
    zip_bomb_docx = _build_real_docx_bytes(extra_entries={"word/media/bomb.bin": bomb_payload})
    assert len(zip_bomb_docx) < 1024 * 1024  # compressed size well under 10 MB
    with pytest.raises(DocumentParseError, match="25 MB"):
        parse_document_bytes("bomb.docx", zip_bomb_docx)

    # 5. XXE DOCTYPE / ENTITY declaration inside DOCX XML
    xxe_xml = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>&xxe;</w:t></w:r></w:p></w:body></w:document>"
    )
    with pytest.raises(DocumentParseError, match="DTD/ENTITY"):
        parse_document_bytes("xxe.docx", _build_real_docx_bytes(document_xml=xxe_xml))

    # 6. Blank/scanned image-only PDF -> clear Chinese 422 message
    with pytest.raises(DocumentParseError, match="未提取到可选中文本"):
        parse_document_bytes("scanned.pdf", _build_blank_pdf_bytes(2))

    # 7. Encrypted PDF -> 422
    with pytest.raises(DocumentParseError, match="加密"):
        parse_document_bytes("locked.pdf", _build_encrypted_pdf_bytes())

    # 8. Corrupted PDF -> 422
    with pytest.raises(DocumentParseError, match="损坏"):
        parse_document_bytes("corrupt.pdf", b"%PDF-1.4\nnot-a-valid-pdf-stream")

    # 9. PDF exceeding 200 pages -> 422
    with pytest.raises(DocumentParseError, match="200"):
        parse_document_bytes("too_many_pages.pdf", _build_blank_pdf_bytes(201))


def test_smart_chunker_preserves_fault_codes_with_overlap() -> None:
    long_body = (
        "# 超长故障手册\n\n"
        "## 2.1 复杂联锁排查\n\n"
        + "主轴伺服系统在高频切削工况下可能触发 ERR-LONG-8899 报警，需要依次核查伺服母线电压、制动电阻温升、编码器屏蔽层接地及冷却液流量。" * 18
    )
    chunks = split_into_chunks(long_body, "超长故障手册", max_chars=400, overlap=60)
    assert len(chunks) >= 3
    for ch in chunks:
        assert ch.char_count == len(ch.content)
        # Never slice right through the middle of ERR-LONG-8899
        assert "ERR-LONG-" not in ch.content or "ERR-LONG-8899" in ch.content


# ---------------------------------------------------------------------------
# 2. 3-Tier Scope Isolation, 0s Hot Reload & Multi-Format Upload API Tests
# ---------------------------------------------------------------------------


def test_api_upload_all_formats_three_tier_scope_isolation_and_hot_reload(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "kb_scope.db"),
        settings=_make_settings(auth_required=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        # 0. List initially shows all 6 built-in SOP manuals
        init_list = KnowledgeDocListResponse.model_validate(
            client.get("/api/knowledge/docs").json()
        )
        assert init_list.builtin_count == 6
        assert init_list.custom_count == 0
        assert init_list.total == 6
        assert init_list.active_chunks >= 18
        assert all(item.is_builtin for item in init_list.items)

        # Preview a built-in manual detail
        builtin_detail = KnowledgeDocDetailResponse.model_validate(
            client.get("/api/knowledge/docs/builtin:cnc_spindle_maintenance_sop.md").json()
        )
        assert builtin_detail.is_builtin is True
        assert len(builtin_detail.chunks) >= 3

        # 1. Upload device-exclusive manual (.md with path-traversal filename) for cnc-01
        cnc_md = (
            "# CNC-01 专属故障代码手册\n\n"
            "## 1.1 故障码 ERR-CNC-9999 处理流程\n"
            "当 cnc-01 触发专属故障码 ERR-CNC-9999（电主轴前轴承压电传感器漂移）时，"
            "必须先核对油雾润滑压力表，再用专用校准仪执行零点校准 CAL-CNC-01。\n"
        )
        up_cnc = client.post(
            "/api/knowledge/docs/upload",
            files={"file": ("../../evil_cnc01_manual.md", cnc_md.encode("utf-8"), "text/markdown")},
            data={
                "title": "CNC-01 电主轴专属手册",
                "scope_type": "device",
                "device_id": "cnc-01",
                "description": "仅适用于 cnc-01 机台",
            },
        )
        assert up_cnc.status_code == 201, up_cnc.text
        cnc_doc = KnowledgeDocSummary.model_validate(up_cnc.json())
        assert cnc_doc.doc_id.startswith("sop-")
        assert cnc_doc.filename == "evil_cnc01_manual.md"  # path traversal stripped
        assert cnc_doc.scope_type == "device"
        assert cnc_doc.device_id == "cnc-01"
        assert cnc_doc.scope_label == "设备专属 · cnc-01"
        assert cnc_doc.is_builtin is False
        assert cnc_doc.chunk_count >= 1

        # 2. Upload line-scoped PDF manual for line-a
        line_a_pdf = _build_real_text_pdf_bytes(
            [
                (
                    "Line-A Coolant Manifold Guide\n"
                    "Fault Code ERR-LINEA-5555: Central manifold pressure drop below 0.45 MPa.\n"
                    "Inspect Line-A booster valve BV-01 and bleed trapped air."
                )
            ]
        )
        up_line = client.post(
            "/api/knowledge/docs/upload",
            files={"file": ("line_a_guide.pdf", line_a_pdf, "application/pdf")},
            data={
                "title": "A产线集中冷却管网手册",
                "scope_type": "line",
                "line_id": "line-a",
            },
        )
        assert up_line.status_code == 201, up_line.text
        line_doc = KnowledgeDocSummary.model_validate(up_line.json())
        assert line_doc.file_format == "pdf"
        assert line_doc.scope_type == "line"
        assert line_doc.line_id == "line-a"

        # 3. Upload device_type-scoped DOCX manual for cnc_machine
        up_docx = client.post(
            "/api/knowledge/docs/upload",
            files={"file": ("cnc_type_manual.docx", _build_real_docx_bytes(), "application/octet-stream")},
            data={
                "title": "CNC机型通用编码器手册",
                "scope_type": "device_type",
                "device_type": "cnc_machine",
            },
        )
        assert up_docx.status_code == 201, up_docx.text
        docx_doc = KnowledgeDocSummary.model_validate(up_docx.json())
        assert docx_doc.file_format == "docx"
        assert docx_doc.scope_type == "device_type"
        assert docx_doc.device_type == "cnc_machine"

        # 4. Create global manual via JSON /api/knowledge/docs/text (also mentioning shared keyword)
        text_resp = client.post(
            "/api/knowledge/docs/text",
            json={
                "title": "全厂通用共享校准规范",
                "content": (
                    "# 全厂共享校准规范\n\n"
                    "## 通用零点校准 CAL-CNC-01\n"
                    "全厂所有设备执行 CAL-CNC-01 通用校验时需填写点检记录表。"
                ),
                "file_format": "md",
                "scope_type": "global",
                "description": "全厂通用校验规范",
            },
        )
        assert text_resp.status_code == 201, text_resp.text
        global_doc = KnowledgeDocSummary.model_validate(text_resp.json())
        assert global_doc.scope_type == "global"
        assert global_doc.scope_label == "全厂通用"

        # --- HARD ANTI-CROSS-TALK ASSERTIONS ---

        # A. Searching ERR-CNC-9999 with device_id=cnc-01 MUST hit #1
        res_cnc = SearchSopDocsOutput.model_validate(
            client.post(
                "/api/knowledge/search",
                json={"query": "ERR-CNC-9999 压电传感器漂移", "device_id": "cnc-01", "top_k": 5},
            ).json()
        )
        assert res_cnc.total >= 1
        assert res_cnc.results[0].doc_id == cnc_doc.doc_id
        assert res_cnc.results[0].scope_type == "device"
        assert res_cnc.results[0].scope_label == "设备专属 · cnc-01"
        assert res_cnc.results[0].is_builtin is False
        assert "ERR-CNC-9999" in res_cnc.results[0].excerpt

        # B. Searching ERR-CNC-9999 with device_id=pump-01 MUST NEVER return cnc-01's manual!
        res_pump = SearchSopDocsOutput.model_validate(
            client.post(
                "/api/knowledge/search",
                json={"query": "ERR-CNC-9999", "device_id": "pump-01", "top_k": 5},
            ).json()
        )
        assert all(hit.doc_id != cnc_doc.doc_id for hit in res_pump.results)
        assert all("ERR-CNC-9999" not in hit.excerpt for hit in res_pump.results)

        # C. Global search (no device_id) MUST NOT leak device-exclusive manual
        res_global = SearchSopDocsOutput.model_validate(
            client.post(
                "/api/knowledge/search",
                json={"query": "ERR-CNC-9999", "top_k": 5},
            ).json()
        )
        assert all(hit.doc_id != cnc_doc.doc_id for hit in res_global.results)

        # D. Line-scoped manual hits line-a devices (auto-resolved from cnc-01), NEVER line-b (comp-01)
        res_line_a = SearchSopDocsOutput.model_validate(
            client.post(
                "/api/knowledge/search",
                json={"query": "ERR-LINEA-5555 BV-01", "device_id": "cnc-01", "top_k": 5},
            ).json()
        )
        assert res_line_a.total >= 1
        assert res_line_a.results[0].doc_id == line_doc.doc_id

        res_line_b = SearchSopDocsOutput.model_validate(
            client.post(
                "/api/knowledge/search",
                json={"query": "ERR-LINEA-5555 BV-01", "device_id": "comp-01", "top_k": 5},
            ).json()
        )
        assert all(hit.doc_id != line_doc.doc_id for hit in res_line_b.results)

        # E. Device-type manual hits cnc_machine (cnc-01), NEVER hydraulic_pump (pump-01)
        res_dtype_ok = SearchSopDocsOutput.model_validate(
            client.post(
                "/api/knowledge/search",
                json={"query": "ERR-DOCX-4040 光栅读数头", "device_id": "cnc-01", "top_k": 5},
            ).json()
        )
        assert res_dtype_ok.total >= 1
        assert res_dtype_ok.results[0].doc_id == docx_doc.doc_id

        res_dtype_other = SearchSopDocsOutput.model_validate(
            client.post(
                "/api/knowledge/search",
                json={"query": "ERR-DOCX-4040 光栅读数头", "device_id": "pump-01", "top_k": 5},
            ).json()
        )
        assert all(hit.doc_id != docx_doc.doc_id for hit in res_dtype_other.results)

        # F. Scope priority: device-exclusive manual outranks global manual on shared token CAL-CNC-01
        res_prio = SearchSopDocsOutput.model_validate(
            client.post(
                "/api/knowledge/search",
                json={"query": "CAL-CNC-01 零点校准", "device_id": "cnc-01", "top_k": 5},
            ).json()
        )
        assert len(res_prio.results) >= 2
        assert res_prio.results[0].doc_id == cnc_doc.doc_id
        assert any(r.doc_id == global_doc.doc_id for r in res_prio.results[1:])

        # --- 0-SECOND HOT RELOAD ON DISABLE / RE-ENABLE / DELETE ---

        # Disable cnc_doc -> immediately disappears from retrieval
        patch_off = client.patch(
            f"/api/knowledge/docs/{cnc_doc.doc_id}",
            json={"is_active": False},
        )
        assert patch_off.status_code == 200
        assert patch_off.json()["is_active"] is False

        res_after_disable = SearchSopDocsOutput.model_validate(
            client.post(
                "/api/knowledge/search",
                json={"query": "ERR-CNC-9999", "device_id": "cnc-01", "top_k": 5},
            ).json()
        )
        assert all(hit.doc_id != cnc_doc.doc_id for hit in res_after_disable.results)

        # Re-enable -> immediately returns to #1
        patch_on = client.patch(
            f"/api/knowledge/docs/{cnc_doc.doc_id}",
            json={"is_active": True},
        )
        assert patch_on.status_code == 200
        res_after_enable = SearchSopDocsOutput.model_validate(
            client.post(
                "/api/knowledge/search",
                json={"query": "ERR-CNC-9999", "device_id": "cnc-01", "top_k": 5},
            ).json()
        )
        assert res_after_enable.total >= 1
        assert res_after_enable.results[0].doc_id == cnc_doc.doc_id

        # Delete -> immediately gone from search AND sop_chunks cascaded in SQLite
        del_resp = client.delete(f"/api/knowledge/docs/{cnc_doc.doc_id}")
        assert del_resp.status_code == 200
        assert KnowledgeDocDeleteResponse.model_validate(del_resp.json()).deleted_doc_id == cnc_doc.doc_id

        res_after_delete = SearchSopDocsOutput.model_validate(
            client.post(
                "/api/knowledge/search",
                json={"query": "ERR-CNC-9999", "device_id": "cnc-01", "top_k": 5},
            ).json()
        )
        assert all(hit.doc_id != cnc_doc.doc_id for hit in res_after_delete.results)

        with app.state.runtime.session_factory() as session:
            rem_chunks = list(
                session.scalars(select(SopChunk).where(SopChunk.doc_id == cnc_doc.doc_id)).all()
            )
            assert rem_chunks == []

        # List filtering verification (scope_type, line_id, q, include_builtin=false)
        filtered_line = KnowledgeDocListResponse.model_validate(
            client.get("/api/knowledge/docs", params={"line_id": "line-a"}).json()
        )
        assert filtered_line.total == 1
        assert filtered_line.items[0].doc_id == line_doc.doc_id

        filtered_custom = KnowledgeDocListResponse.model_validate(
            client.get("/api/knowledge/docs", params={"include_builtin": "false", "q": "编码器"}).json()
        )
        assert filtered_custom.total == 1
        assert filtered_custom.items[0].doc_id == docx_doc.doc_id


# ---------------------------------------------------------------------------
# 3. End-to-End Multi-Agent Diagnosis Citation & Hot-Plug 503 Degradation
# ---------------------------------------------------------------------------


def test_e2e_multi_agent_diagnosis_cites_uploaded_custom_manual_and_respects_hotplug(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "kb_agent_e2e.db"),
        settings=_make_settings(auth_required=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        # 1. Create a brand-new custom industrial machine
        create_dev = client.post(
            "/api/devices",
            json={
                "device_id": "extruder-01",
                "name": "双螺杆挤出机 01",
                "line_id": "line-a",
                "device_type": "plastic_extruder",
                "protocol": "http",
                "simulator_enabled": False,
                "temp_threshold": 180.0,
                "vibration_threshold": 6.0,
                "current_threshold": 60.0,
            },
        )
        assert create_dev.status_code == 201, create_dev.text

        # 2. Upload an exclusive SOP manual for extruder-01
        ext_manual = (
            "# 双螺杆挤出机 01 专属维护手册\n\n"
            "## 3.4 故障码 ERR-EXT-8848 模头过温处置\n"
            "当 extruder-01 触发 ERR-EXT-8848 模头超温报警时，应优先检查温控固态继电器 SSR-09 触点粘连，"
            "并复测热电偶 K-04 回路阻值，确认异常后更换 SSR-09 模块。\n"
        )
        up_resp = client.post(
            "/api/knowledge/docs/upload",
            files={"file": ("extruder_01_sop.md", ext_manual.encode("utf-8"), "text/markdown")},
            data={
                "title": "双螺杆挤出机01专属手册",
                "scope_type": "device",
                "device_id": "extruder-01",
            },
        )
        assert up_resp.status_code == 201, up_resp.text
        ext_doc = KnowledgeDocSummary.model_validate(up_resp.json())

        # 3. Run multi-agent diagnosis on extruder-01 -> MUST cite uploaded manual!
        collab_resp = client.post(
            "/api/agents/collaborate",
            json={
                "query": "请诊断 extruder-01 报错 ERR-EXT-8848 模头过温的根因和处置步骤",
                "device_id": "extruder-01",
                "mode": "multi_agent",
                "max_steps": 6,
                "allow_offline_fallback": True,
            },
        )
        assert collab_resp.status_code == 200, collab_resp.text
        collab = CollaborationResponse.model_validate(collab_resp.json())
        assert len(collab.citations) >= 1
        top_cite = collab.citations[0]
        assert top_cite.doc_id == ext_doc.doc_id
        assert top_cite.doc_name == "双螺杆挤出机01专属手册"
        assert top_cite.scope_type == "device"
        assert top_cite.is_builtin is False
        assert "双螺杆挤出机01专属手册" in collab.final_answer
        assert "SSR-09" in collab.final_answer

        # 4. Run multi-agent diagnosis on pump-01 with same query -> MUST NOT leak extruder-01 manual!
        pump_resp = client.post(
            "/api/agents/collaborate",
            json={
                "query": "诊断 pump-01 异常，核查 ERR-EXT-8848 与振动原因",
                "device_id": "pump-01",
                "mode": "multi_agent",
                "max_steps": 6,
                "allow_offline_fallback": True,
            },
        )
        assert pump_resp.status_code == 200, pump_resp.text
        pump_collab = CollaborationResponse.model_validate(pump_resp.json())
        assert all(c.doc_id != ext_doc.doc_id for c in pump_collab.citations)
        assert "SSR-09" not in pump_collab.final_answer

        # 5. Hot-plug disable knowledge-mcp -> /api/knowledge/search returns 503 MCP_SERVER_DISABLED
        #    and /api/agents/collaborate degrades gracefully without crashing!
        toggle_off = client.post(
            "/api/mcp/servers/knowledge-mcp/toggle",
            json={"enabled": False},
        )
        assert toggle_off.status_code == 200

        search_503 = client.post(
            "/api/knowledge/search",
            json={"query": "ERR-EXT-8848", "device_id": "extruder-01"},
        )
        assert search_503.status_code == 503
        assert search_503.json()["error_code"] == "MCP_SERVER_DISABLED"

        degraded_collab = client.post(
            "/api/agents/collaborate",
            json={
                "query": "诊断 extruder-01 报错 ERR-EXT-8848",
                "device_id": "extruder-01",
                "mode": "multi_agent",
            },
        )
        assert degraded_collab.status_code == 200
        degraded_parsed = CollaborationResponse.model_validate(degraded_collab.json())
        assert degraded_parsed.citations == []


# ---------------------------------------------------------------------------
# 4. RBAC Permission Matrix, Builtin Protection, Scope Validation & Audit Logs
# ---------------------------------------------------------------------------


def test_knowledge_api_rbac_matrix_builtin_409_and_validation_errors(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "kb_rbac.db"),
        settings=_make_settings(auth_required=True),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        # Unauthenticated blocked with 401
        assert client.get("/api/knowledge/docs").status_code == 401
        assert client.post("/api/knowledge/search", json={"query": "主轴"}).status_code == 401

        viewer_hdrs = _login_headers(client, "viewer", "viewer123")
        op_hdrs = _login_headers(client, "operator", "operator123")
        admin_hdrs = _login_headers(client, "admin", "admin123")

        # 1. VIEWER: read + search allowed; upload / text / patch / delete all 403
        assert client.get("/api/knowledge/docs", headers=viewer_hdrs).status_code == 200
        assert (
            client.get(
                "/api/knowledge/docs/builtin:cnc_spindle_maintenance_sop.md",
                headers=viewer_hdrs,
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/knowledge/search",
                json={"query": "主轴过温"},
                headers=viewer_hdrs,
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/knowledge/docs/upload",
                files={"file": ("v.txt", b"viewer content test", "text/plain")},
                data={"scope_type": "global"},
                headers=viewer_hdrs,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/knowledge/docs/text",
                json={"title": "Viewer Doc", "content": "禁止写入"},
                headers=viewer_hdrs,
            ).status_code
            == 403
        )
        assert (
            client.patch(
                "/api/knowledge/docs/builtin:cnc_spindle_maintenance_sop.md",
                json={"is_active": False},
                headers=viewer_hdrs,
            ).status_code
            == 403
        )
        assert (
            client.delete(
                "/api/knowledge/docs/builtin:cnc_spindle_maintenance_sop.md",
                headers=viewer_hdrs,
            ).status_code
            == 403
        )

        # 2. OPERATOR: upload + text + patch allowed; delete returns 403
        op_create = client.post(
            "/api/knowledge/docs/text",
            json={
                "title": "操作员录入的液压泵手记",
                "content": "## 2.1 滤芯压差排查\n发现压差表红区时立即更换回油滤芯 F-02。",
                "file_format": "md",
                "scope_type": "device",
                "device_id": "pump-01",
            },
            headers=op_hdrs,
        )
        assert op_create.status_code == 201, op_create.text
        op_doc = KnowledgeDocSummary.model_validate(op_create.json())
        assert op_doc.uploaded_by == "operator"

        op_patch = client.patch(
            f"/api/knowledge/docs/{op_doc.doc_id}",
            json={"description": "经班组复核更新", "is_active": False},
            headers=op_hdrs,
        )
        assert op_patch.status_code == 200
        assert op_patch.json()["is_active"] is False

        # Operator cannot delete -> 403
        assert (
            client.delete(f"/api/knowledge/docs/{op_doc.doc_id}", headers=op_hdrs).status_code
            == 403
        )

        # Built-in manual modification by operator or admin -> 409 Conflict
        assert (
            client.patch(
                "/api/knowledge/docs/builtin:cnc_spindle_maintenance_sop.md",
                json={"title": "尝试篡改内置手册"},
                headers=op_hdrs,
            ).status_code
            == 409
        )
        assert (
            client.delete(
                "/api/knowledge/docs/builtin:cnc_spindle_maintenance_sop.md",
                headers=admin_hdrs,
            ).status_code
            == 409
        )

        # 3. Scope FK & security validation via HTTP API
        # Non-existent device_id -> 404
        assert (
            client.post(
                "/api/knowledge/docs/text",
                json={
                    "title": "未知设备手册",
                    "content": "测试内容",
                    "scope_type": "device",
                    "device_id": "ghost-99",
                },
                headers=op_hdrs,
            ).status_code
            == 404
        )
        # Non-existent line_id -> 404
        assert (
            client.post(
                "/api/knowledge/docs/text",
                json={
                    "title": "未知产线手册",
                    "content": "测试内容",
                    "scope_type": "line",
                    "line_id": "line-unknown",
                },
                headers=op_hdrs,
            ).status_code
            == 404
        )
        # Missing device_id when scope_type='device' -> 422
        assert (
            client.post(
                "/api/knowledge/docs/text",
                json={
                    "title": "缺少设备ID",
                    "content": "测试内容",
                    "scope_type": "device",
                },
                headers=op_hdrs,
            ).status_code
            == 422
        )
        # Disallowed file extension via multipart -> 422
        assert (
            client.post(
                "/api/knowledge/docs/upload",
                files={"file": ("shell.exe", b"MZ...", "application/octet-stream")},
                data={"scope_type": "global"},
                headers=op_hdrs,
            ).status_code
            == 422
        )
        # Oversized upload via multipart (> 10 MB) -> 413
        assert (
            client.post(
                "/api/knowledge/docs/upload",
                files={"file": ("giant.txt", b"X" * (10 * 1024 * 1024 + 16), "text/plain")},
                data={"scope_type": "global"},
                headers=op_hdrs,
            ).status_code
            == 413
        )
        # Zip Bomb DOCX via multipart -> 422
        bomb_docx = _build_real_docx_bytes(extra_entries={"word/media/big.bin": b"0" * (26 * 1024 * 1024)})
        bomb_resp = client.post(
            "/api/knowledge/docs/upload",
            files={"file": ("bomb.docx", bomb_docx, "application/octet-stream")},
            data={"scope_type": "global"},
            headers=op_hdrs,
        )
        assert bomb_resp.status_code == 422
        # Scanned blank PDF via multipart -> 422 with clear Chinese hint
        blank_pdf_resp = client.post(
            "/api/knowledge/docs/upload",
            files={"file": ("scan.pdf", _build_blank_pdf_bytes(1), "application/pdf")},
            data={"scope_type": "global"},
            headers=op_hdrs,
        )
        assert blank_pdf_resp.status_code == 422
        assert "未提取到可选中文本" in blank_pdf_resp.json()["message"]

        # Scope transition PATCH: device -> line clears device_id and validates line_id
        rebind = client.patch(
            f"/api/knowledge/docs/{op_doc.doc_id}",
            json={"scope_type": "line", "line_id": "line-a"},
            headers=op_hdrs,
        )
        assert rebind.status_code == 200, rebind.text
        rebound = KnowledgeDocSummary.model_validate(rebind.json())
        assert rebound.scope_type == "line"
        assert rebound.line_id == "line-a"
        assert rebound.device_id is None
        assert rebound.scope_label == "产线专属 · line-a"

        # 4. ADMIN: can delete custom manual -> 200
        del_r = client.delete(f"/api/knowledge/docs/{op_doc.doc_id}", headers=admin_hdrs)
        assert del_r.status_code == 200

        # 5. Verify append-only audit_logs recorded KB operations with real actors
        with app.state.runtime.session_factory() as session:
            kb_audits = list(
                session.scalars(
                    select(AuditLog)
                    .where(AuditLog.server_name == "knowledge-api")
                    .order_by(AuditLog.id)
                ).all()
            )
            tools_and_actors = [(a.tool_name, a.caller_agent) for a in kb_audits]
            assert ("create_sop_doc_text", "operator") in tools_and_actors
            assert ("update_sop_doc", "operator") in tools_and_actors
            assert ("delete_sop_doc", "admin") in tools_and_actors


# ---------------------------------------------------------------------------
# 5. Legacy SQLite Lossless Auto-Migration Test
# ---------------------------------------------------------------------------


def test_legacy_sqlite_auto_migration_adds_sop_tables_without_data_loss(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_pre_pr13.db"

    # Build a legacy SQLite database without sop_documents / sop_chunks
    conn = sqlite3.connect(db_file)
    try:
        conn.executescript(
            """
            CREATE TABLE devices (
                device_id VARCHAR(64) PRIMARY KEY,
                name VARCHAR(128) NOT NULL,
                line_id VARCHAR(64) NOT NULL,
                device_type VARCHAR(64) NOT NULL,
                status VARCHAR(32) NOT NULL,
                temp_threshold FLOAT NOT NULL,
                vibration_threshold FLOAT NOT NULL,
                current_threshold FLOAT NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );
            CREATE TABLE telemetry_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id VARCHAR(64) NOT NULL,
                ts DATETIME NOT NULL,
                temperature FLOAT NOT NULL,
                vibration FLOAT NOT NULL,
                current FLOAT NOT NULL,
                rpm FLOAT NOT NULL,
                health_score FLOAT NOT NULL,
                is_anomaly BOOLEAN NOT NULL
            );
            INSERT INTO devices VALUES (
                'legacy-cnc-01', '历史 CNC 机台', 'line-legacy', 'cnc_machine',
                'running', 75.0, 6.0, 38.0,
                '2026-12-01T00:00:00+00:00', '2026-12-01T00:00:00+00:00'
            );
            INSERT INTO telemetry_records (device_id, ts, temperature, vibration, current, rpm, health_score, is_anomaly)
            VALUES ('legacy-cnc-01', '2026-12-01T01:00:00+00:00', 64.5, 3.1, 24.0, 2900.0, 94.0, 0);
            """
        )
        conn.commit()
    finally:
        conn.close()

    # Run init_db() migration twice to verify idempotency
    engine = init_db(_sqlite_url(db_file))
    try:
        engine2 = init_db(_sqlite_url(db_file))
        engine2.dispose()

        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert {"sop_documents", "sop_chunks"}.issubset(tables)

        doc_cols = {c["name"] for c in inspector.get_columns("sop_documents")}
        assert {
            "doc_id",
            "title",
            "filename",
            "file_format",
            "scope_type",
            "device_id",
            "device_type",
            "line_id",
            "description",
            "content_text",
            "chunk_count",
            "char_count",
            "is_active",
            "uploaded_by",
            "created_at",
            "updated_at",
        }.issubset(doc_cols)

        chunk_cols = {c["name"] for c in inspector.get_columns("sop_chunks")}
        assert {
            "chunk_id",
            "doc_id",
            "chunk_index",
            "section_title",
            "content",
            "keywords",
            "char_count",
        }.issubset(chunk_cols)

        sf = get_session_factory(engine)
        with sf() as session:
            # Legacy device & telemetry data preserved with zero loss
            legacy_dev = session.scalar(select(Device).where(Device.device_id == "legacy-cnc-01"))
            assert legacy_dev is not None
            assert legacy_dev.name == "历史 CNC 机台"
            tel_rows = list(
                session.scalars(
                    select(TelemetryRecord).where(TelemetryRecord.device_id == "legacy-cnc-01")
                ).all()
            )
            assert len(tel_rows) == 1
            assert tel_rows[0].temperature == 64.5

            # New sop_documents + sop_chunks FK cascade works immediately
            doc = SopDocument(
                doc_id="sop-mig0000001",
                title="迁移后测试手册",
                filename="mig.md",
                file_format="md",
                scope_type="device",
                device_id="legacy-cnc-01",
                content_text="测试正文",
                chunk_count=1,
                char_count=4,
            )
            session.add(doc)
            session.flush()
            session.add(
                SopChunk(
                    chunk_id="sop-mig0000001#c01",
                    doc_id="sop-mig0000001",
                    chunk_index=0,
                    section_title="测试章节",
                    content="测试正文",
                    keywords="测试",
                    char_count=4,
                )
            )
            session.commit()

            session.delete(doc)
            session.commit()
            assert (
                session.scalar(select(SopChunk).where(SopChunk.doc_id == "sop-mig0000001")) is None
            )
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 6. Red-Team Regression Suite (PR #13 Review P0-1, P0-2, P1-1, P2-1, P2-2)
# ---------------------------------------------------------------------------


def _build_forged_header_zip_bomb_docx() -> bytes:
    """Build a DOCX whose word/document.xml decompresses to >25 MB but lies as 10 bytes in ZIP headers."""
    # Highly compressible XML payload > 25 MB
    huge_xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b"<w:body><w:p><w:r><w:t>"
        + (b"A" * (26 * 1024 * 1024))
        + b"</w:t></w:r></w:p></w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", huge_xml)

    raw = bytearray(buf.getvalue())
    # Patch uncompressed size field to 10 bytes in both Local File Header (offset +22)
    # and Central Directory Header (offset +24) so info.file_size lies about the real size.
    lfh_idx = raw.find(b"PK\x03\x04")
    cdh_idx = raw.find(b"PK\x01\x02")
    assert lfh_idx != -1 and cdh_idx != -1
    raw[lfh_idx + 22 : lfh_idx + 26] = struct.pack("<I", 10)
    raw[cdh_idx + 24 : cdh_idx + 28] = struct.pack("<I", 10)
    return bytes(raw)


def _build_corrupted_deflate_docx() -> bytes:
    """Build a valid DOCX archive and corrupt the compressed DEFLATE payload of word/document.xml."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "word/document.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>" + ("故障排查说明 " * 80) + "</w:t></w:r></w:p></w:body>"
                "</w:document>"
            ).encode("utf-8"),
        )
    raw = bytearray(buf.getvalue())
    # Locate end of local file header for word/document.xml and overwrite compressed stream bytes
    lfh_idx = raw.find(b"PK\x03\x04")
    name_len = struct.unpack("<H", raw[lfh_idx + 26 : lfh_idx + 28])[0]
    extra_len = struct.unpack("<H", raw[lfh_idx + 28 : lfh_idx + 30])[0]
    data_start = lfh_idx + 30 + name_len + extra_len
    for offset in range(data_start, min(data_start + 32, len(raw))):
        raw[offset] ^= 0xFF
    return bytes(raw)


def _build_encrypted_flag_docx() -> bytes:
    """Build a DOCX archive with the ZipCrypto encryption flag bit (0x0001) set."""
    raw = bytearray(_build_real_docx_bytes())
    target = b"word/document.xml"
    # Flip bit 0 of general purpose bit flag in every header referencing word/document.xml
    pos = 0
    while True:
        idx = raw.find(b"PK\x03\x04", pos)
        if idx == -1:
            break
        name_len = struct.unpack("<H", raw[idx + 26 : idx + 28])[0]
        fname = bytes(raw[idx + 30 : idx + 30 + name_len])
        if fname == target:
            flag = struct.unpack("<H", raw[idx + 6 : idx + 8])[0]
            raw[idx + 6 : idx + 8] = struct.pack("<H", flag | 0x0001)
        pos = idx + 4

    pos = 0
    while True:
        idx = raw.find(b"PK\x01\x02", pos)
        if idx == -1:
            break
        name_len = struct.unpack("<H", raw[idx + 28 : idx + 30])[0]
        fname = bytes(raw[idx + 46 : idx + 46 + name_len])
        if fname == target:
            flag = struct.unpack("<H", raw[idx + 8 : idx + 10])[0]
            raw[idx + 8 : idx + 10] = struct.pack("<H", flag | 0x0001)
        pos = idx + 4
    return bytes(raw)


def _build_deeply_nested_sdt_docx(depth: int = 1200) -> bytes:
    """Build a DOCX with 1200 levels of nested <w:sdt><w:sdtContent> elements."""
    xml_text = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        + "<w:sdt><w:sdtContent>" * depth
        + "<w:p><w:r><w:t>deeply nested manual</w:t></w:r></w:p>"
        + "</w:sdtContent></w:sdt>" * depth
        + "</w:body></w:document>"
    )
    return _build_real_docx_bytes(document_xml=xml_text)


def _build_raw_xml_docx(xml_bytes: bytes) -> bytes:
    """Package arbitrary raw XML bytes as word/document.xml inside a valid ZIP."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", xml_bytes)
    return buf.getvalue()


def test_red_team_p0_1_malformed_docx_variants_return_422_never_500(tmp_path: Path) -> None:
    """All 4 P0-1 malformed DOCX classes must return HTTP 422 (zero 500s, zero DB writes)."""
    app = create_app(
        db_url=_sqlite_url(tmp_path / "redteam_p0_1.db"),
        settings=_make_settings(auth_required=False),
        mount_frontend=False,
    )
    malformed_cases: list[tuple[str, bytes, str | None]] = [
        ("forged_bomb.docx", _build_forged_header_zip_bomb_docx(), None),
        ("corrupt_deflate.docx", _build_corrupted_deflate_docx(), "损坏"),
        ("encrypted.docx", _build_encrypted_flag_docx(), "加密"),
        ("nested_1200.docx", _build_deeply_nested_sdt_docx(1200), "嵌套"),
    ]

    with TestClient(app, raise_server_exceptions=False) as client:
        for fname, payload, expected_substr in malformed_cases:
            # Direct parser check
            with pytest.raises(DocumentParseError) as exc_info:
                parse_document_bytes(fname, payload)
            assert exc_info.value.status_code == 422
            if expected_substr is not None:
                assert expected_substr in exc_info.value.message

            # End-to-end HTTP upload check
            resp = client.post(
                "/api/knowledge/docs/upload",
                files={"file": (fname, payload, "application/octet-stream")},
                data={"scope_type": "global"},
            )
            assert resp.status_code == 422, f"{fname} returned {resp.status_code}: {resp.text}"
            if expected_substr is not None:
                assert expected_substr in resp.json()["message"]

        # Verify zero custom documents were persisted
        with app.state.runtime.session_factory() as session:
            assert list(session.scalars(select(SopDocument)).all()) == []


def test_red_team_p0_2_expat_lexical_dtd_blocks_padding_and_utf16_bypasses(tmp_path: Path) -> None:
    """P0-2: >4096B comment padding, UTF-16 DTD, and UTF-16 entity amplification all return 422."""
    app = create_app(
        db_url=_sqlite_url(tmp_path / "redteam_p0_2.db"),
        settings=_make_settings(auth_required=False),
        mount_frontend=False,
    )

    padded_dtd = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b"<!--" + (b"X" * 6000) + b"-->"
        b'<!DOCTYPE foo [<!ENTITY secret "LEAKED_VAL">]>'
        b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b"<w:body><w:p><w:r><w:t>&secret;</w:t></w:r></w:p></w:body></w:document>"
    )
    utf16_dtd = (
        '<?xml version="1.0" encoding="utf-16"?>'
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>&xxe;</w:t></w:r></w:p></w:body></w:document>"
    ).encode("utf-16")
    utf16_entity_amp = (
        '<?xml version="1.0" encoding="utf-16"?>'
        '<!DOCTYPE lolz ['
        '<!ENTITY l0 "AAAAAAAAAAAAAAAA">'
        '<!ENTITY l1 "&l0;&l0;&l0;&l0;&l0;&l0;&l0;&l0;">'
        '<!ENTITY l2 "&l1;&l1;&l1;&l1;&l1;&l1;&l1;&l1;">'
        "]>"
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>&l2;</w:t></w:r></w:p></w:body></w:document>"
    ).encode("utf-16-be")

    dtd_cases = [
        ("padded_dtd.docx", _build_raw_xml_docx(padded_dtd)),
        ("utf16_dtd.docx", _build_raw_xml_docx(utf16_dtd)),
        ("utf16_amp.docx", _build_raw_xml_docx(utf16_entity_amp)),
    ]

    with TestClient(app, raise_server_exceptions=False) as client:
        for fname, docx_bytes in dtd_cases:
            resp = client.post(
                "/api/knowledge/docs/upload",
                files={"file": (fname, docx_bytes, "application/octet-stream")},
                data={"scope_type": "global"},
            )
            assert resp.status_code == 422, f"{fname} returned {resp.status_code}: {resp.text}"
            assert "DTD/ENTITY" in resp.json()["message"]

        # Zero rows persisted, zero entity expansion
        with app.state.runtime.session_factory() as session:
            assert list(session.scalars(select(SopDocument)).all()) == []


def test_red_team_p1_1_pre_multipart_auth_content_length_and_p2_nul_guards(
    tmp_path: Path,
) -> None:
    """P1-1: auth/RBAC and oversized Content-Length rejected BEFORE multipart parsing; P2: NUL 422."""
    app = create_app(
        db_url=_sqlite_url(tmp_path / "redteam_p1_p2.db"),
        settings=_make_settings(auth_required=True),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        # 1. P1-1: Unauthenticated upload with NO multipart body -> 401 (NOT 422 missing file!)
        unauth_resp = client.post(
            "/api/knowledge/docs/upload",
            content=b"not-even-multipart",
            headers={"Content-Type": "text/plain"},
        )
        assert unauth_resp.status_code == 401

        viewer_hdrs = _login_headers(client, "viewer", "viewer123")
        op_hdrs = _login_headers(client, "operator", "operator123")

        # 2. P1-1: Viewer upload with NO multipart body -> 403 (NOT 422!)
        viewer_resp = client.post(
            "/api/knowledge/docs/upload",
            content=b"not-even-multipart",
            headers={**viewer_hdrs, "Content-Type": "text/plain"},
        )
        assert viewer_resp.status_code == 403

        # 3. P1-1: Oversized Content-Length header rejected immediately with 413 before form parse
        oversized_cl_resp = client.post(
            "/api/knowledge/docs/upload",
            content=b"tiny",
            headers={
                **op_hdrs,
                "Content-Type": "multipart/form-data; boundary=abc",
                "Content-Length": str(20 * 1024 * 1024),
            },
        )
        assert oversized_cl_resp.status_code == 413
        assert oversized_cl_resp.json()["error_code"] == "PAYLOAD_TOO_LARGE"

        # 4. P2-1: NUL byte in POST /api/knowledge/docs/text content -> 422
        nul_text_resp = client.post(
            "/api/knowledge/docs/text",
            json={
                "title": "含NUL字节文本测试",
                "content": "正常开头\x00注入内容",
                "scope_type": "global",
            },
            headers=op_hdrs,
        )
        assert nul_text_resp.status_code == 422
        assert "NUL" in nul_text_resp.json()["message"]

        # 5. P2-2: NUL byte in filename explicitly rejected by sanitize_filename, parser & upload API -> 422
        with pytest.raises(DocumentParseError, match="NUL"):
            sanitize_filename("evil\x00.md")
        with pytest.raises(DocumentParseError, match="NUL"):
            parse_document_bytes("evil\x00.md", b"# valid md content")

        raw_nul_multipart = (
            b"--bound123\r\n"
            b'Content-Disposition: form-data; name="file"; filename="evil\x00.md"\r\n'
            b"Content-Type: text/markdown\r\n\r\n"
            b"# valid md content\r\n"
            b"--bound123--\r\n"
        )
        nul_fname_resp = client.post(
            "/api/knowledge/docs/upload",
            content=raw_nul_multipart,
            headers={**op_hdrs, "Content-Type": "multipart/form-data; boundary=bound123"},
        )
        assert nul_fname_resp.status_code == 422
        assert "NUL" in nul_fname_resp.json()["message"]
