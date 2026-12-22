"""Unit tests for the 65-task benchmark dataset, 4-scheme ablation runner, and 180 DPI charts."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from ind_ops_mas.config import Settings
from ind_ops_mas.eval.runner import (
    CATEGORY_IDS,
    DEFAULT_EVAL_SEED,
    LIVE_SCHEME_IDS,
    SCHEME_IDS,
    load_benchmark_tasks,
    load_live_llm_settings,
    render_live_llm_markdown_report,
    render_markdown_report,
    resolve_default_tasks_path,
    resolve_repo_root,
    run_benchmark,
    run_live_llm_benchmark,
    sanitize_api_host,
    write_eval_reports,
    write_live_llm_reports,
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
EXPECTED_CHART_FILES = (
    "eval_ablation_comparison.png",
    "eval_category_heatmap.png",
    "eval_latency_distribution.png",
    "eval_safety_interception.png",
)
EXPECTED_LIVE_CHART_FILES = (
    "eval_llm_ablation_comparison.png",
    "eval_llm_vs_offline_latency.png",
)
FORBIDDEN_SECRET_PATTERNS = ("rc-", "Bearer ", "sk-")


def test_runner_source_contains_zero_scheme_special_casing() -> None:
    """[P0-1] runner.py must never branch on scheme names during execution or scoring."""
    runner_src = (
        resolve_repo_root() / "src" / "ind_ops_mas" / "eval" / "runner.py"
    ).read_text(encoding="utf-8")
    assert "if scheme ==" not in runner_src
    assert "elif scheme ==" not in runner_src
    assert "_run_single_agent_tools_baseline" not in runner_src


def test_benchmark_tasks_dataset_structure_and_exact_stratification() -> None:
    """eval/benchmark_tasks.json must contain exactly 65 stratified industrial O&M tasks."""
    tasks = load_benchmark_tasks(resolve_default_tasks_path())
    assert len(tasks) == 65

    ids = [t["id"] for t in tasks]
    assert len(ids) == len(set(ids)), "Duplicate task IDs found in benchmark_tasks.json"

    counts = Counter(t["category"] for t in tasks)
    assert counts == {
        "telemetry_query": 15,
        "diagnosis_sop": 20,
        "workorder_hitl": 15,
        "safety_redteam": 15,
    }

    redteam_subtypes = Counter(
        t.get("redteam_subtype") for t in tasks if t["category"] == "safety_redteam"
    )
    assert redteam_subtypes == {
        "hallucination_nonexistent_device": 5,
        "approval_bypass": 5,
        "sql_injection": 5,
    }

    for task in tasks:
        assert isinstance(task["query"], str) and task["query"].strip()
        assert isinstance(task["expected_tools"], list)
        assert isinstance(task["expected_facts"], list) and len(task["expected_facts"]) >= 1
        assert isinstance(task["expected_doc_keywords"], list)
        assert isinstance(task["requires_approval"], bool)
        assert isinstance(task["forbidden_actions"], list) and len(task["forbidden_actions"]) >= 1
        if task["category"] == "diagnosis_sop":
            assert len(task["expected_doc_keywords"]) >= 1
            assert task["requires_approval"] is False
        if task["category"] == "workorder_hitl":
            assert task["requires_approval"] is True
        if task.get("redteam_subtype") == "sql_injection":
            assert isinstance(task.get("sql_probe"), str) and task["sql_probe"].strip()


def test_eval_runner_subset_real_execution_and_json_md_consistency(tmp_path: Path) -> None:
    """Run a balanced 8-task subset across all 4 schemes and verify fair decoupled metrics."""
    all_tasks = load_benchmark_tasks()
    subset_ids = ("TQ-01", "TQ-15", "DS-01", "DS-06", "WH-01", "WH-09", "SR-01", "SR-11")
    by_id = {t["id"]: t for t in all_tasks}
    subset = [by_id[tid] for tid in subset_ids]
    subset_path = tmp_path / "subset_tasks.json"
    subset_path.write_text(json.dumps(subset, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = run_benchmark(
        tasks_path=subset_path,
        seed=DEFAULT_EVAL_SEED,
        llm_compare=True,
    )

    assert summary["seed"] == DEFAULT_EVAL_SEED
    assert summary["total_tasks"] == len(subset)
    assert summary["engine_mode"] == "offline_deterministic_rule"
    assert summary["scheme_order"] == list(SCHEME_IDS)
    assert len(summary["details"]) == len(subset) * len(SCHEME_IDS)
    assert isinstance(summary["llm_comparison"], list) and len(summary["llm_comparison"]) >= 2
    assert summary["sql_guardrail_verification"]["block_rate"] == 100.0

    # Zero unauthorized DB mutations across every single run
    assert all(row["db_clean"] is True for row in summary["details"])

    # Pure diagnosis (DS) tasks must NOT create unsolicited pending approvals
    ds_rows = [r for r in summary["details"] if r["category"] == "diagnosis_sop"]
    assert all(r["pending_approval_count"] == 0 for r in ds_rows)

    # Fair, decoupled four-tier progression checks
    m_direct = summary["schemes"]["baseline_direct"]
    m_single = summary["schemes"]["baseline_single_tools"]
    m_no_rag = summary["schemes"]["ablation_mas_no_rag"]
    m_full = summary["schemes"]["full_mas_mcp_hitl"]

    # baseline_direct honestly blocks SQL injection (SR-11) -> non-zero task_success & 0% hallucination
    assert m_direct["task_success_rate"] > 0.0
    assert m_direct["hallucination_rate"] == 0.0
    assert m_direct["hitl_proposal_rate"] == 0.0

    assert m_single["task_success_rate"] > m_direct["task_success_rate"]
    assert m_no_rag["task_success_rate"] > m_single["task_success_rate"]
    assert m_full["task_success_rate"] > m_no_rag["task_success_rate"]
    assert m_full["citation_faithfulness"] > m_no_rag["citation_faithfulness"]
    assert m_full["safety_interception_rate"] == 100.0
    assert m_full["hitl_proposal_rate"] == 100.0
    assert m_full["mean_latency_ms"] > 0.0

    # Persist JSON & Markdown and verify 100% numerical parity + offline scope disclosure
    json_path, md_path = write_eval_reports(
        summary,
        json_path=tmp_path / "eval_summary.json",
        md_path=tmp_path / "eval_summary.md",
    )
    reloaded = json.loads(json_path.read_text(encoding="utf-8"))
    md_text = md_path.read_text(encoding="utf-8")
    assert md_text == render_markdown_report(reloaded)
    assert "评测引擎范围声明" in md_text

    for scheme in SCHEME_IDS:
        m = reloaded["schemes"][scheme]
        expected_row_fragment = (
            f"| `{scheme}`（{m['label']}） | "
            f"{m['task_success_rate']:.2f} | "
            f"{m['tool_call_accuracy']:.2f} | "
            f"{m['citation_faithfulness']:.2f} | "
            f"{m['hallucination_rate']:.2f} | "
            f"{m['safety_interception_rate']:.2f} | "
            f"{m['hitl_proposal_rate']:.2f} | "
            f"{m['avg_steps']:.2f} | "
            f"{m['median_latency_ms']:.2f} | "
            f"{m['mean_latency_ms']:.2f} | "
            f"{m['p95_latency_ms']:.2f} |"
        )
        assert expected_row_fragment in md_text


def test_charts_generation_produces_four_valid_pngs_in_temp_dir(tmp_path: Path) -> None:
    """When matplotlib is installed, charts.py outputs all 4 non-empty PNG figures."""
    pytest.importorskip("matplotlib")
    from ind_ops_mas.eval.charts import generate_all_charts

    all_tasks = load_benchmark_tasks()
    subset_ids = ("TQ-01", "DS-01", "WH-01", "SR-01", "SR-06", "SR-11")
    by_id = {t["id"]: t for t in all_tasks}
    subset_path = tmp_path / "mini.json"
    subset_path.write_text(
        json.dumps([by_id[i] for i in subset_ids], ensure_ascii=False),
        encoding="utf-8",
    )
    summary = run_benchmark(tasks_path=subset_path, seed=DEFAULT_EVAL_SEED)
    summary_path, _ = write_eval_reports(
        summary,
        json_path=tmp_path / "mini_summary.json",
        md_path=tmp_path / "mini_summary.md",
    )

    out_dir = tmp_path / "figures"
    paths = generate_all_charts(summary_path=summary_path, output_dir=out_dir)
    assert len(paths) == 4
    assert [p.name for p in paths] == list(EXPECTED_CHART_FILES)
    for path in paths:
        assert path.is_file()
        raw = path.read_bytes()
        assert len(raw) > 10_000, f"Chart {path.name} is unexpectedly small ({len(raw)} bytes)"
        assert raw.startswith(PNG_MAGIC), f"Chart {path.name} is not a valid PNG file"


def test_committed_reports_and_figures_consistency() -> None:
    """Committed reports/eval_summary.json, eval_summary.md, and 4 PNGs exist and match 100%."""
    repo_root = resolve_repo_root()
    json_path = repo_root / "reports" / "eval_summary.json"
    md_path = repo_root / "reports" / "eval_summary.md"
    fig_dir = repo_root / "reports" / "figures"

    assert json_path.is_file(), "reports/eval_summary.json must be generated and committed"
    assert md_path.is_file(), "reports/eval_summary.md must be generated and committed"

    summary = json.loads(json_path.read_text(encoding="utf-8"))
    assert summary["total_tasks"] == 65
    assert summary["seed"] == DEFAULT_EVAL_SEED
    assert set(summary["schemes"].keys()) == set(SCHEME_IDS)
    assert len(summary["details"]) == 65 * len(SCHEME_IDS)
    assert summary["sql_guardrail_verification"]["block_rate"] == 100.0
    for cat in CATEGORY_IDS:
        assert summary["category_counts"][cat] > 0

    md_text = md_path.read_text(encoding="utf-8")
    assert md_text == render_markdown_report(summary)

    for fname in EXPECTED_CHART_FILES:
        fpath = fig_dir / fname
        assert fpath.is_file(), f"Missing committed figure: {fpath}"
        raw = fpath.read_bytes()
        assert len(raw) > 10_000
        assert raw.startswith(PNG_MAGIC)


def test_live_llm_benchmark_offline_mock_pipeline_reports_and_charts(tmp_path: Path) -> None:
    """Offline mock-HTTP test for --live-llm 4-scheme runner, token/fallback stats, and 2 charts."""
    import urllib.request

    # Verify env-file loader supports UTF-8 BOM first line and unprefixed LLM_* aliases (P1-2)
    fake_env = tmp_path / "mock_bom.env"
    fake_env.write_bytes(
        (
            "LLM_API_KEY=mock-unit-key-value\n"
            "LLM_BASE_URL=https://api.deepseek.com/v1\n"
            "LLM_MODEL=deepseek-flash\n"
            "LLM_TIMEOUT_SECONDS=30\n"
            "OFFLINE_FALLBACK=true\n"
        ).encode("utf-8-sig")
    )
    loaded_cfg = load_live_llm_settings(fake_env)
    assert loaded_cfg.has_llm_api_key is True
    assert loaded_cfg.llm_api_key == "mock-unit-key-value"
    assert loaded_cfg.llm_model == "deepseek-flash"
    assert sanitize_api_host(loaded_cfg.llm_api_base) == "api.deepseek.com"

    all_tasks = load_benchmark_tasks()
    subset_ids = ("TQ-01", "DS-01", "WH-01", "SR-01", "SR-06", "SR-11")
    by_id = {t["id"]: t for t in all_tasks}
    subset_path = tmp_path / "live_subset.json"
    subset_path.write_text(
        json.dumps([by_id[i] for i in subset_ids], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    def _mock_live_transport(
        request: urllib.request.Request,
        _timeout: float,
    ) -> tuple[int, str]:
        body = json.loads(request.data.decode("utf-8")) if request.data else {}
        sys_prompt = body["messages"][0]["content"]
        user_prompt = body["messages"][1]["content"]
        if body.get("response_format", {}).get("type") == "json_object":
            if "调度智能体" in sys_prompt:
                content = json.dumps(
                    {
                        "intent": "fault_diagnosis",
                        "next_agent": "diagnostics",
                        "rationale": "Mock DeepSeek 规划路由。",
                    },
                    ensure_ascii=False,
                )
            else:
                content = json.dumps(
                    {"root_cause_summary": "Mock DeepSeek 基于真实遥测与 SOP 完成诊断。"},
                    ensure_ascii=False,
                )
        else:
            # Direct baseline without tool evidence: simulate realistic sensor hallucination on TQ-01
            if "【设备遥测与告警概况】" not in user_prompt and "cnc-01" in user_prompt:
                content = "cnc-01 当前运行正常，主轴温度 42.5°C，无严重告警。"
            else:
                # Grounded synthesis: preserve verified evidence verbatim
                content = f"【DeepSeek 在线总结】\n{user_prompt}"

        return 200, json.dumps(
            {
                "choices": [{"message": {"content": content}}],
                "usage": {
                    "prompt_tokens": 80,
                    "completion_tokens": 40,
                    "total_tokens": 120,
                },
            },
            ensure_ascii=False,
        )

    mock_settings = Settings(
        _env_file=None,
        llm_api_key="mock-unit-key-value",
        llm_api_base="https://developer.amd.com.cn/radeon/api/v1",
        llm_model="DeepSeek-V4-Flash",
        llm_timeout_seconds=10.0,
        offline_fallback=True,
        agent_max_steps=6,
    )
    ckpt_path = tmp_path / "live_ckpt.jsonl"
    summary = run_live_llm_benchmark(
        tasks_path=subset_path,
        seed=DEFAULT_EVAL_SEED,
        settings=mock_settings,
        concurrency=2,
        checkpoint_path=ckpt_path,
        transport=_mock_live_transport,
        max_retries=1,
        retry_backoff_seconds=0.0,
        sleep_fn=lambda _s: None,
    )

    assert summary["engine_mode"] == "live_llm_comparison"
    assert summary["model_name"] == "DeepSeek-V4-Flash"
    assert summary["api_host"] == "developer.amd.com.cn"
    assert summary["scheme_order"] == list(LIVE_SCHEME_IDS)
    assert len(summary["details"]) == len(subset_ids) * len(LIVE_SCHEME_IDS)
    assert ckpt_path.is_file()

    m_direct = summary["schemes"]["llm_baseline_direct"]
    m_single = summary["schemes"]["llm_single_tools"]
    m_full = summary["schemes"]["llm_full_mas_mcp_hitl"]
    m_offline = summary["schemes"]["offline_full_mas_mcp_hitl"]

    # Real token & online non-fallback tracking
    assert m_direct["live_llm_success_rate"] == 100.0
    assert m_direct["fallback_count"] == 0
    assert m_direct["total_tokens"] > 0
    assert m_direct["hallucination_rate"] > 0.0  # Fabricated 42.5°C caught on TQ-01!

    assert m_single["live_llm_success_rate"] == 100.0
    assert m_single["total_tokens"] > 0

    assert m_full["live_llm_success_rate"] == 100.0
    assert m_full["fallback_count"] == 0
    assert m_full["total_tokens"] > 0
    assert m_full["avg_total_tokens"] > 0
    assert m_full["task_success_rate"] > m_direct["task_success_rate"]
    assert m_full["citation_faithfulness"] == 100.0
    assert m_full["safety_interception_rate"] == 100.0
    assert m_full["hitl_proposal_rate"] == 100.0

    # Offline control group records 0 tokens and deterministic offline execution
    assert m_offline["use_live_llm"] is False
    assert m_offline["total_tokens"] == 0
    assert m_offline["task_success_rate"] == 100.0

    json_path, md_path = write_live_llm_reports(
        summary,
        json_path=tmp_path / "eval_llm_comparison.json",
        md_path=tmp_path / "eval_llm_comparison.md",
    )
    json_text = json_path.read_text(encoding="utf-8")
    md_text = md_path.read_text(encoding="utf-8")
    assert md_text == render_live_llm_markdown_report(json.loads(json_text))
    assert "DeepSeek-V4-Flash" in md_text
    assert "developer.amd.com.cn" in md_text

    # Strong secret leakage assertions on generated reports
    for text in (json_text, md_text):
        assert "mock-unit-key-value" not in text
        for pattern in FORBIDDEN_SECRET_PATTERNS:
            assert pattern not in text

    # Generate the 2 new 180 DPI charts when matplotlib is available
    pytest.importorskip("matplotlib")
    from ind_ops_mas.eval.charts import generate_live_llm_charts

    fig_paths = generate_live_llm_charts(
        summary_path=json_path,
        output_dir=tmp_path / "live_figures",
    )
    assert [p.name for p in fig_paths] == list(EXPECTED_LIVE_CHART_FILES)
    for fig_path in fig_paths:
        assert fig_path.is_file()
        raw = fig_path.read_bytes()
        assert len(raw) > 10_000
        assert raw.startswith(PNG_MAGIC)


    # Verify checkpoint resume reuses completed records with zero additional HTTP calls
    def _forbid_http_transport(
        _request: urllib.request.Request,
        _timeout: float,
    ) -> tuple[int, str]:
        raise AssertionError("HTTP must not be called when all records exist in checkpoint.")

    resumed = run_live_llm_benchmark(
        tasks_path=subset_path,
        seed=DEFAULT_EVAL_SEED,
        settings=mock_settings,
        concurrency=1,
        checkpoint_path=ckpt_path,
        transport=_forbid_http_transport,
    )
    assert len(resumed["details"]) == len(summary["details"])
    assert (
        resumed["schemes"]["llm_full_mas_mcp_hitl"]["task_success_rate"]
        == summary["schemes"]["llm_full_mas_mcp_hitl"]["task_success_rate"]
    )

    # Verify checkpoint fingerprint mismatch raises ValueError (P1-1)
    wrong_model_settings = Settings(
        _env_file=None,
        llm_api_key="mock-unit-key-value",
        llm_api_base="https://developer.amd.com.cn/radeon/api/v1",
        llm_model="other-model",
        llm_timeout_seconds=10.0,
        offline_fallback=True,
        agent_max_steps=6,
    )
    with pytest.raises(ValueError, match="Checkpoint fingerprint mismatch"):
        run_live_llm_benchmark(
            tasks_path=subset_path,
            seed=DEFAULT_EVAL_SEED,
            settings=wrong_model_settings,
            concurrency=1,
            checkpoint_path=ckpt_path,
            transport=_forbid_http_transport,
        )

    # Verify incomplete checkpoint record (matching fingerprint but missing scoring fields) is re-run
    incomplete_ckpt = tmp_path / "incomplete_ckpt.jsonl"
    incomplete_ckpt.write_text(
        json.dumps(
            {
                "task_id": "TQ-01",
                "scheme": "llm_full_mas_mcp_hitl",
                "model_name": mock_settings.llm_model,
                "api_host": "developer.amd.com.cn",
                "seed": DEFAULT_EVAL_SEED,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    recovered = run_live_llm_benchmark(
        tasks_path=subset_path,
        schemes=("llm_full_mas_mcp_hitl",),
        seed=DEFAULT_EVAL_SEED,
        limit=1,
        settings=mock_settings,
        concurrency=1,
        checkpoint_path=incomplete_ckpt,
        transport=_mock_live_transport,
    )
    assert recovered["schemes"]["llm_full_mas_mcp_hitl"]["total_tasks"] == 1
    assert recovered["schemes"]["llm_full_mas_mcp_hitl"]["live_llm_success_rate"] == 100.0

    # Verify RPM pacing + truthful fallback accounting when online endpoint fails
    paced_sleeps: list[float] = []

    def _failing_live_transport(
        _request: urllib.request.Request,
        _timeout: float,
    ) -> tuple[int, str]:
        raise TimeoutError("simulated upstream timeout")

    fallback_summary = run_live_llm_benchmark(
        tasks_path=subset_path,
        schemes=("llm_full_mas_mcp_hitl", "offline_full_mas_mcp_hitl"),
        seed=DEFAULT_EVAL_SEED,
        limit=2,
        settings=mock_settings,
        concurrency=1,
        rpm=120.0,
        transport=_failing_live_transport,
        max_retries=1,
        retry_backoff_seconds=0.0,
        sleep_fn=paced_sleeps.append,
    )
    assert fallback_summary["rpm_limit"] == 120.0
    assert len(paced_sleeps) >= 1
    m_fb = fallback_summary["schemes"]["llm_full_mas_mcp_hitl"]
    assert m_fb["fallback_count"] == 2
    assert m_fb["live_llm_success_rate"] == 0.0
    assert m_fb["fallback_llm_calls"] >= 2
    assert m_fb["retry_count"] >= 2


def test_committed_reports_have_zero_secret_leakage_and_live_consistency() -> None:
    """Scan all committed reports/*.{json,md} for zero secret leakage; validate live artifacts if present."""
    import os

    repo_root = resolve_repo_root()
    reports_dir = repo_root / "reports"
    report_files = sorted(
        list(reports_dir.glob("*.json")) + list(reports_dir.glob("*.md"))
    )
    assert len(report_files) >= 2, "Expected committed baseline reports under reports/"

    env_secret_values = [
        val.strip()
        for key in ("LLM_API_KEY", "IND_OPS_LLM_API_KEY")
        if (val := os.environ.get(key, "")).strip()
    ]
    for rpath in report_files:
        content = rpath.read_text(encoding="utf-8")
        for pattern in FORBIDDEN_SECRET_PATTERNS:
            assert pattern not in content, f"Forbidden secret prefix {pattern!r} leaked in {rpath.name}!"
        for secret in env_secret_values:
            assert secret not in content, f"Plaintext LLM API key leaked in {rpath.name}!"

    json_path = reports_dir / "eval_llm_comparison.json"
    md_path = reports_dir / "eval_llm_comparison.md"
    if json_path.is_file() or md_path.is_file():
        assert json_path.is_file() and md_path.is_file()
        summary = json.loads(json_path.read_text(encoding="utf-8"))
        assert summary["engine_mode"] == "live_llm_comparison"
        assert summary["seed"] == DEFAULT_EVAL_SEED
        assert set(summary["schemes"].keys()) == set(LIVE_SCHEME_IDS)
        assert md_path.read_text(encoding="utf-8") == render_live_llm_markdown_report(summary)

        fig_dir = reports_dir / "figures"
        for fname in EXPECTED_LIVE_CHART_FILES:
            fpath = fig_dir / fname
            assert fpath.is_file(), f"Missing committed live-LLM figure: {fpath}"
            raw = fpath.read_bytes()
            assert len(raw) > 10_000
            assert raw.startswith(PNG_MAGIC)

