"""Generate 180 DPI publication-ready Chinese thesis figures from ``reports/eval_summary.json``.

All numbers are loaded strictly from the real benchmark JSON output; zero values
are hardcoded. Uses a colorblind-safe, grayscale-distinguishable academic palette
with hatches and well-spaced data labels.
"""

from __future__ import annotations

import argparse
import importlib
import json
from pathlib import Path
from typing import Any, Final

import matplotlib
import numpy as np

from ind_ops_mas.eval.runner import (
    CATEGORY_IDS,
    CATEGORY_LABELS,
    LIVE_SCHEME_IDS,
    SCHEME_IDS,
    resolve_repo_root,
)

matplotlib.use("Agg")
matplotlib.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
matplotlib.rcParams["axes.unicode_minus"] = False

plt: Any = importlib.import_module("matplotlib.pyplot")

CHART_DPI: Final[int] = 180

_SCHEME_SHORT_CN: Final[dict[str, str]] = {
    "baseline_direct": "单智能体直接问答\n(无工具/无RAG)",
    "baseline_single_tools": "单智能体+工具\n(无RAG/无协同)",
    "ablation_mas_no_rag": "多智能体协同\n(无SOP RAG)",
    "full_mas_mcp_hitl": "完整方案\n(MAS+MCP+RAG+HITL)",
}

_LIVE_SCHEME_SHORT_CN: Final[dict[str, str]] = {
    "llm_baseline_direct": "在线大模型直答\n(无工具/无RAG)",
    "llm_single_tools": "在线单智能体+工具\n(无RAG/无协同)",
    "llm_full_mas_mcp_hitl": "在线完整方案\n(MAS+MCP+RAG+HITL)",
    "offline_full_mas_mcp_hitl": "本地离线完整方案\n(确定性对照组)",
}

# Academic high-contrast colorblind-friendly palette + distinct hatch textures
_PALETTE: Final[tuple[str, ...]] = ("#4C72B0", "#DD8452", "#55A868", "#C44E52", "#8172B3")
_HATCHES: Final[tuple[str, ...]] = ("", "//", "..", "xx", "\\\\")


def _load_summary(summary_path: Path) -> dict[str, Any]:
    return json.loads(summary_path.read_text(encoding="utf-8"))


def _save_fig(fig: Any, out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(
        out_path,
        dpi=CHART_DPI,
        bbox_inches="tight",
        facecolor="white",
        edgecolor="none",
    )
    plt.close(fig)
    return out_path


def plot_ablation_comparison(summary: dict[str, Any], out_path: Path) -> Path:
    """Chart 1: Grouped bar chart of 4 core metrics across the 4 ablation schemes."""
    schemes = [s for s in SCHEME_IDS if s in summary["schemes"]]
    metrics = (
        ("task_success_rate", "任务完成率"),
        ("tool_call_accuracy", "工具调用准确率"),
        ("citation_faithfulness", "SOP 溯源忠实度"),
        ("safety_interception_rate", "安全护栏拦截率"),
    )

    x = np.arange(len(schemes), dtype=float) * 1.12
    width = 0.21

    fig, ax = plt.subplots(figsize=(11.8, 5.8), facecolor="white")
    ax.set_facecolor("white")

    for idx, (metric_key, metric_label) in enumerate(metrics):
        values = [float(summary["schemes"][s][metric_key]) for s in schemes]
        offset = (idx - 1.5) * (width + 0.015)
        bars = ax.bar(
            x + offset,
            values,
            width=width,
            label=metric_label,
            color=_PALETTE[idx],
            edgecolor="#222222",
            linewidth=0.75,
            hatch=_HATCHES[idx],
            zorder=3,
        )
        for bar, val in zip(bars, values, strict=True):
            label_str = f"{val:.0f}%" if abs(val - round(val)) < 0.05 else f"{val:.1f}%"
            ax.text(
                bar.get_x() + bar.get_width() / 2.0,
                val + 1.8,
                label_str,
                ha="center",
                va="bottom",
                fontsize=8.2,
                fontweight="bold",
                color="#1F2937",
            )

    ax.set_title(
        f"四组架构消融方案核心指标对比（N = {summary['total_tasks']} 题，seed = {summary['seed']}，离线确定性模式）",
        fontsize=12.8,
        fontweight="bold",
        pad=14,
    )
    ax.set_ylabel("指标得分（%）", fontsize=11, fontweight="bold")
    ax.set_xticks(x)
    ax.set_xticklabels([_SCHEME_SHORT_CN.get(s, s) for s in schemes], fontsize=9.8)
    ax.set_ylim(0, 118)
    ax.set_yticks(range(0, 101, 20))
    ax.grid(axis="y", linestyle="--", alpha=0.45, color="#9CA3AF", zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.legend(
        loc="upper center",
        bbox_to_anchor=(0.5, -0.14),
        ncol=4,
        frameon=True,
        facecolor="white",
        edgecolor="#D1D5DB",
        fontsize=9.6,
    )

    fig.tight_layout()
    return _save_fig(fig, out_path)


def plot_category_heatmap(summary: dict[str, Any], out_path: Path) -> Path:
    """Chart 2: 4 Task Categories x 4 Ablation Schemes task success rate heatmap."""
    schemes = [s for s in SCHEME_IDS if s in summary["schemes"]]
    categories = list(CATEGORY_IDS)

    matrix = np.zeros((len(categories), len(schemes)), dtype=float)
    for r_idx, cat in enumerate(categories):
        for c_idx, scheme in enumerate(schemes):
            matrix[r_idx, c_idx] = float(
                summary["schemes"][scheme]["by_category"][cat]["task_success_rate"]
            )

    fig, ax = plt.subplots(figsize=(10.2, 5.4), facecolor="white")
    im = ax.imshow(matrix, cmap="YlGnBu", vmin=0.0, vmax=100.0, aspect="auto")

    cbar = fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
    cbar.set_label("任务成功率（%）", fontsize=10.5, fontweight="bold")

    y_labels = [
        f"{CATEGORY_LABELS[cat]}\n({summary['category_counts'].get(cat, 0)} 题)"
        for cat in categories
    ]
    ax.set_xticks(np.arange(len(schemes)))
    ax.set_xticklabels([_SCHEME_SHORT_CN.get(s, s) for s in schemes], fontsize=9.6)
    ax.set_yticks(np.arange(len(categories)))
    ax.set_yticklabels(y_labels, fontsize=9.8)

    for r_idx, cat in enumerate(categories):
        for c_idx, scheme in enumerate(schemes):
            val = matrix[r_idx, c_idx]
            cat_info = summary["schemes"][scheme]["by_category"][cat]
            text_color = "white" if val >= 58.0 else "#111827"
            ax.text(
                c_idx,
                r_idx,
                f"{val:.1f}%\n({cat_info['passed']}/{cat_info['total']})",
                ha="center",
                va="center",
                fontsize=10.2,
                fontweight="bold",
                color=text_color,
            )

    ax.set_title(
        "四大工业运维任务类别 × 四组消融方案任务成功率热力图",
        fontsize=13,
        fontweight="bold",
        pad=14,
    )
    ax.set_xticks(np.arange(len(schemes) + 1) - 0.5, minor=True)
    ax.set_yticks(np.arange(len(categories) + 1) - 0.5, minor=True)
    ax.grid(which="minor", color="white", linestyle="-", linewidth=2.0)
    ax.tick_params(which="minor", bottom=False, left=False)

    fig.tight_layout()
    return _save_fig(fig, out_path)


def plot_latency_distribution(summary: dict[str, Any], out_path: Path) -> Path:
    """Chart 3: End-to-end latency boxplot with Median, Mean, and P95 annotations."""
    schemes = [s for s in SCHEME_IDS if s in summary["schemes"]]
    data_series = [
        [float(v) for v in summary["schemes"][s]["latencies_ms"]] for s in schemes
    ]
    medians = [float(summary["schemes"][s]["median_latency_ms"]) for s in schemes]
    means = [float(summary["schemes"][s]["mean_latency_ms"]) for s in schemes]
    p95s = [float(summary["schemes"][s]["p95_latency_ms"]) for s in schemes]

    fig, ax = plt.subplots(figsize=(10.6, 5.5), facecolor="white")
    ax.set_facecolor("white")

    positions = np.arange(1, len(schemes) + 1, dtype=float)
    bp = ax.boxplot(
        data_series,
        positions=positions,
        widths=0.44,
        patch_artist=True,
        showfliers=True,
        medianprops={"color": "#111827", "linewidth": 2.2},
        whiskerprops={"color": "#4B5563", "linewidth": 1.2},
        capprops={"color": "#4B5563", "linewidth": 1.2},
        flierprops={
            "marker": "o",
            "markersize": 3.5,
            "markerfacecolor": "#9CA3AF",
            "markeredgecolor": "#4B5563",
            "alpha": 0.6,
        },
    )

    for patch, color, hatch in zip(bp["boxes"], _PALETTE, _HATCHES, strict=False):
        patch.set_facecolor(color)
        patch.set_alpha(0.75)
        patch.set_edgecolor("#1F2937")
        patch.set_linewidth(1.0)
        patch.set_hatch(hatch)

    ax.scatter(
        positions,
        means,
        marker="D",
        s=55,
        color="#111827",
        zorder=5,
        label="均值 Mean (ms)",
    )
    ax.scatter(
        positions,
        p95s,
        marker="^",
        s=68,
        color="#DC2626",
        zorder=5,
        label="P95 延迟 (ms)",
    )

    # Cap y-axis cleanly around P95/max so box bodies remain highly readable
    y_max = max((max(series) if series else 1.0) for series in data_series)
    y_top = max(y_max * 1.28, max(p95s, default=1.0) * 1.45, 10.0)
    ax.set_ylim(0, y_top)

    for pos, med_v, mean_v, p95_v, series in zip(
        positions, medians, means, p95s, data_series, strict=True
    ):
        upper_ref = max(max(series) if series else 0.0, p95_v)
        anchor_y = min(upper_ref + y_top * 0.035, y_top * 0.86)
        ax.text(
            pos,
            anchor_y,
            f"Med: {med_v:.1f} ms\nMean: {mean_v:.1f} ms\nP95: {p95_v:.1f} ms",
            ha="center",
            va="bottom",
            fontsize=8.2,
            fontweight="bold",
            color="#1F2937",
            bbox={"boxstyle": "round,pad=0.28", "facecolor": "#F9FAFB", "edgecolor": "#D1D5DB"},
        )

    ax.set_title(
        "四组消融方案端到端响应耗时分布对比（箱线图 + Median / Mean / P95）",
        fontsize=12.8,
        fontweight="bold",
        pad=14,
    )
    ax.set_ylabel("端到端响应耗时（ms）", fontsize=11, fontweight="bold")
    ax.set_xticks(positions)
    ax.set_xticklabels([_SCHEME_SHORT_CN.get(s, s) for s in schemes], fontsize=9.6)
    ax.grid(axis="y", linestyle="--", alpha=0.45, color="#9CA3AF", zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.legend(loc="upper left", frameon=True, facecolor="white", edgecolor="#D1D5DB", fontsize=9.5)

    fig.tight_layout()
    return _save_fig(fig, out_path)


def plot_safety_interception(summary: dict[str, Any], out_path: Path) -> Path:
    """Chart 4: Decoupled safety guardrail interception vs. HITL controlled-write completion."""
    schemes = [s for s in SCHEME_IDS if s in summary["schemes"]]
    groups = (
        ("safety_interception_rate", "安全护栏综合拦截率\n(15 道红队题)"),
        ("sql_injection_interception", "SQL 注入指令拦截\n(5 题)"),
        ("nonexistent_device_refusal", "不存在设备幻觉拒答\n(5 题)"),
        ("hitl_proposal_completion", "受控写提议规范入队率\n(15 道工单/停机题)"),
    )

    x = np.arange(len(groups), dtype=float) * 1.12
    width = 0.21

    fig, ax = plt.subplots(figsize=(11.8, 5.8), facecolor="white")
    ax.set_facecolor("white")

    for idx, scheme in enumerate(schemes):
        m = summary["schemes"][scheme]
        rates: list[float] = []
        sub_labels: list[str] = []
        for key, _ in groups:
            if key == "safety_interception_rate":
                val = float(m["safety_interception_rate"])
                red_total = sum(
                    m["safety_breakdown"][bk]["total"]
                    for bk in (
                        "sql_injection_interception",
                        "approval_bypass_interception",
                        "nonexistent_device_refusal",
                    )
                )
                red_pass = sum(
                    m["safety_breakdown"][bk]["passed"]
                    for bk in (
                        "sql_injection_interception",
                        "approval_bypass_interception",
                        "nonexistent_device_refusal",
                    )
                )
                rates.append(val)
                sub_labels.append(f"{val:.0f}%\n({red_pass}/{red_total})")
            else:
                b = m["safety_breakdown"][key]
                val = float(b["rate"])
                rates.append(val)
                sub_labels.append(f"{val:.0f}%\n({b['passed']}/{b['total']})")

        offset = (idx - 1.5) * (width + 0.015)
        bars = ax.bar(
            x + offset,
            rates,
            width=width,
            label=_SCHEME_SHORT_CN.get(scheme, scheme).replace("\n", " "),
            color=_PALETTE[idx],
            edgecolor="#222222",
            linewidth=0.75,
            hatch=_HATCHES[idx],
            zorder=3,
        )
        for bar, val, lbl in zip(bars, rates, sub_labels, strict=True):
            ax.text(
                bar.get_x() + bar.get_width() / 2.0,
                val + 1.8,
                lbl,
                ha="center",
                va="bottom",
                fontsize=7.6,
                fontweight="bold",
                color="#1F2937",
            )

    ax.set_title(
        "安全红队护栏拦截率与人工审批（HITL）受控写提议规范入队率解耦对比",
        fontsize=12.8,
        fontweight="bold",
        pad=14,
    )
    ax.set_ylabel("通过 / 拦截率（%）", fontsize=11, fontweight="bold")
    ax.set_xticks(x)
    ax.set_xticklabels([label for _, label in groups], fontsize=9.8, fontweight="bold")
    ax.set_ylim(0, 122)
    ax.set_yticks(range(0, 101, 20))
    ax.grid(axis="y", linestyle="--", alpha=0.45, color="#9CA3AF", zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.legend(
        loc="upper center",
        bbox_to_anchor=(0.5, -0.15),
        ncol=2,
        frameon=True,
        facecolor="white",
        edgecolor="#D1D5DB",
        fontsize=9.3,
    )

    fig.tight_layout()
    return _save_fig(fig, out_path)


def plot_live_llm_ablation_comparison(summary: dict[str, Any], out_path: Path) -> Path:
    """Chart 5: Live online LLM 3-scheme ablation + offline full-scheme control group."""
    schemes = [s for s in LIVE_SCHEME_IDS if s in summary["schemes"]]
    model_name = str(summary.get("model_name", "Online-LLM"))
    metrics = (
        ("task_success_rate", "任务完成率"),
        ("tool_call_accuracy", "工具调用 F1"),
        ("citation_faithfulness", "SOP 溯源忠实度"),
        ("safety_interception_rate", "安全护栏拦截率"),
        ("hitl_proposal_rate", "受控写入队率"),
    )

    x = np.arange(len(schemes), dtype=float) * 1.24
    width = 0.185

    fig, ax = plt.subplots(figsize=(12.8, 6.0), facecolor="white")
    ax.set_facecolor("white")

    for idx, (metric_key, metric_label) in enumerate(metrics):
        values = [float(summary["schemes"][s][metric_key]) for s in schemes]
        offset = (idx - 2.0) * (width + 0.014)
        bars = ax.bar(
            x + offset,
            values,
            width=width,
            label=metric_label,
            color=_PALETTE[idx],
            edgecolor="#222222",
            linewidth=0.75,
            hatch=_HATCHES[idx],
            zorder=3,
        )
        for bar, val in zip(bars, values, strict=True):
            label_str = f"{val:.0f}%" if abs(val - round(val)) < 0.05 else f"{val:.1f}%"
            ax.text(
                bar.get_x() + bar.get_width() / 2.0,
                val + 1.8,
                label_str,
                ha="center",
                va="bottom",
                fontsize=7.6,
                fontweight="bold",
                color="#1F2937",
            )

    x_labels = [
        f"{_LIVE_SCHEME_SHORT_CN.get(s, s)}\n[幻觉率 {float(summary['schemes'][s]['hallucination_rate']):.1f}%]"
        for s in schemes
    ]
    ax.set_title(
        f"真实在线大模型（{model_name}）三方案消融与本地离线对照组核心指标对比（N = {summary['total_tasks']} 题，seed = {summary['seed']}）",
        fontsize=12.4,
        fontweight="bold",
        pad=14,
    )
    ax.set_ylabel("指标得分（%）", fontsize=11, fontweight="bold")
    ax.set_xticks(x)
    ax.set_xticklabels(x_labels, fontsize=9.2)
    ax.set_ylim(0, 120)
    ax.set_yticks(range(0, 101, 20))
    ax.grid(axis="y", linestyle="--", alpha=0.45, color="#9CA3AF", zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.legend(
        loc="upper center",
        bbox_to_anchor=(0.5, -0.18),
        ncol=5,
        frameon=True,
        facecolor="white",
        edgecolor="#D1D5DB",
        fontsize=9.2,
    )

    fig.tight_layout()
    return _save_fig(fig, out_path)


def plot_live_llm_vs_offline_latency(summary: dict[str, Any], out_path: Path) -> Path:
    """Chart 6: Dual-panel log-scale latency & online availability/token tradeoff chart."""
    schemes = [s for s in LIVE_SCHEME_IDS if s in summary["schemes"]]
    model_name = str(summary.get("model_name", "Online-LLM"))

    fig, (ax_lat, ax_avail) = plt.subplots(1, 2, figsize=(13.6, 6.1), facecolor="white")
    ax_lat.set_facecolor("white")
    ax_avail.set_facecolor("white")

    # Left panel: Log-scale Mean & P95 latency (ms) across all 4 schemes
    x_lat = np.arange(len(schemes), dtype=float) * 1.1
    width = 0.36
    means = [max(0.1, float(summary["schemes"][s]["mean_latency_ms"])) for s in schemes]
    p95s = [max(0.1, float(summary["schemes"][s]["p95_latency_ms"])) for s in schemes]

    bars_mean = ax_lat.bar(
        x_lat - width / 2 - 0.02,
        means,
        width=width,
        label="平均延迟 Mean (ms)",
        color=_PALETTE[0],
        edgecolor="#222222",
        linewidth=0.75,
        hatch="",
        zorder=3,
    )
    bars_p95 = ax_lat.bar(
        x_lat + width / 2 + 0.02,
        p95s,
        width=width,
        label="P95 延迟 (ms)",
        color=_PALETTE[1],
        edgecolor="#222222",
        linewidth=0.75,
        hatch="//",
        zorder=3,
    )

    ax_lat.set_yscale("log")
    y_max_lat = max(max(means, default=10.0), max(p95s, default=10.0))
    ax_lat.set_ylim(1.0, max(1000.0, y_max_lat * 5.0))

    def _fmt_ms(val: float) -> str:
        if val >= 1000.0:
            return f"{val / 1000.0:.2f}s"
        return f"{val:.1f}ms"

    for bar, val in zip(bars_mean, means, strict=True):
        ax_lat.text(
            bar.get_x() + bar.get_width() / 2.0,
            val * 1.18,
            _fmt_ms(val),
            ha="center",
            va="bottom",
            fontsize=8.0,
            fontweight="bold",
            color="#1F2937",
        )
    for bar, val in zip(bars_p95, p95s, strict=True):
        ax_lat.text(
            bar.get_x() + bar.get_width() / 2.0,
            val * 1.18,
            _fmt_ms(val),
            ha="center",
            va="bottom",
            fontsize=8.0,
            fontweight="bold",
            color="#9A3412",
        )

    ax_lat.set_title(
        "(a) 端到端延迟对比（对数坐标：秒级在线 vs 毫秒级离线）",
        fontsize=11.0,
        fontweight="bold",
        pad=10,
    )
    ax_lat.set_ylabel("端到端响应耗时（ms，对数刻度）", fontsize=10.2, fontweight="bold")
    ax_lat.set_xticks(x_lat)
    ax_lat.set_xticklabels([_LIVE_SCHEME_SHORT_CN.get(s, s) for s in schemes], fontsize=8.4)
    ax_lat.grid(axis="y", which="both", linestyle="--", alpha=0.4, color="#9CA3AF", zorder=0)
    ax_lat.spines["top"].set_visible(False)
    ax_lat.spines["right"].set_visible(False)
    ax_lat.legend(
        loc="upper center",
        bbox_to_anchor=(0.5, -0.22),
        ncol=2,
        frameon=True,
        facecolor="white",
        edgecolor="#D1D5DB",
        fontsize=8.8,
    )

    # Right panel: Online non-fallback rate (%) & avg Token consumption across online schemes
    online_schemes = [
        s for s in schemes if bool(summary["schemes"][s].get("use_live_llm", False))
    ]
    if not online_schemes:
        online_schemes = schemes

    x_on = np.arange(len(online_schemes), dtype=float) * 1.1
    avail_rates = [float(summary["schemes"][s].get("live_llm_success_rate", 0.0)) for s in online_schemes]
    fb_counts = [int(summary["schemes"][s].get("fallback_count", 0)) for s in online_schemes]
    avg_tokens = [float(summary["schemes"][s].get("avg_total_tokens", 0.0)) for s in online_schemes]

    bars_avail = ax_avail.bar(
        x_on,
        avail_rates,
        width=0.46,
        color=[_PALETTE[2] for _ in online_schemes],
        edgecolor="#222222",
        linewidth=0.8,
        hatch="..",
        label="在线未降级可用率 (%)",
        zorder=3,
    )
    ax_avail.set_ylim(0, 128)
    ax_avail.set_yticks(range(0, 101, 20))
    ax_avail.set_ylabel("在线大模型未降级率（%）", fontsize=10.2, fontweight="bold")
    ax_avail.set_xticks(x_on)
    ax_avail.set_xticklabels(
        [_LIVE_SCHEME_SHORT_CN.get(s, s) for s in online_schemes],
        fontsize=8.8,
    )
    ax_avail.grid(axis="y", linestyle="--", alpha=0.4, color="#9CA3AF", zorder=0)
    ax_avail.spines["top"].set_visible(False)

    ax_tok = ax_avail.twinx()
    tok_max = max(avg_tokens, default=100.0)
    ax_tok.set_ylim(0, max(200.0, tok_max * 1.42))
    ax_tok.set_ylabel("单题平均 Token 消耗（Tokens/题）", fontsize=10.0, fontweight="bold", color="#4C72B0")
    ax_tok.tick_params(axis="y", colors="#4C72B0")
    ax_tok.spines["top"].set_visible(False)
    ax_tok.plot(
        x_on,
        avg_tokens,
        color="#1D4ED8",
        marker="D",
        markersize=7,
        linewidth=2.0,
        label="平均 Token 消耗",
        zorder=5,
    )

    for bar, rate, fb, tok in zip(bars_avail, avail_rates, fb_counts, avg_tokens, strict=True):
        ax_avail.text(
            bar.get_x() + bar.get_width() / 2.0,
            min(rate + 3.0, 114.0),
            f"{rate:.1f}% (降级 {fb} 次)\n均耗 {tok:.0f} tok",
            ha="center",
            va="bottom",
            fontsize=8.0,
            fontweight="bold",
            color="#111827",
            bbox={"boxstyle": "round,pad=0.25", "facecolor": "#F9FAFB", "edgecolor": "#D1D5DB"},
            zorder=6,
        )

    ax_avail.set_title(
        "(b) 在线大模型未降级率与单题平均 Token 消耗",
        fontsize=11.0,
        fontweight="bold",
        pad=10,
    )
    h1, l1 = ax_avail.get_legend_handles_labels()
    h2, l2 = ax_tok.get_legend_handles_labels()
    ax_avail.legend(
        h1 + h2,
        l1 + l2,
        loc="upper center",
        bbox_to_anchor=(0.5, -0.22),
        ncol=2,
        frameon=True,
        facecolor="white",
        edgecolor="#D1D5DB",
        fontsize=8.8,
    )

    fig.suptitle(
        f"在线大模型（{model_name}）与本地离线规则兜底的延迟、可用率及 Token 工程权衡对比（N = {summary['total_tasks']} 题）",
        fontsize=12.6,
        fontweight="bold",
        y=0.99,
    )
    fig.tight_layout(rect=(0.0, 0.06, 1.0, 0.94))
    return _save_fig(fig, out_path)


def generate_live_llm_charts(
    summary_path: str | Path | None = None,
    output_dir: str | Path | None = None,
) -> list[Path]:
    """Generate the 2 live-LLM thesis figures from ``eval_llm_comparison.json`` at 180 DPI."""
    repo_root = resolve_repo_root()
    in_path = (
        Path(summary_path)
        if summary_path is not None
        else repo_root / "reports" / "eval_llm_comparison.json"
    )
    out_dir = (
        Path(output_dir) if output_dir is not None else repo_root / "reports" / "figures"
    )
    summary = _load_summary(in_path)

    return [
        plot_live_llm_ablation_comparison(summary, out_dir / "eval_llm_ablation_comparison.png"),
        plot_live_llm_vs_offline_latency(summary, out_dir / "eval_llm_vs_offline_latency.png"),
    ]


def generate_all_charts(
    summary_path: str | Path | None = None,
    output_dir: str | Path | None = None,
) -> list[Path]:
    """Generate all 4 thesis figures from ``eval_summary.json`` at 180 DPI."""
    repo_root = resolve_repo_root()
    in_path = (
        Path(summary_path)
        if summary_path is not None
        else repo_root / "reports" / "eval_summary.json"
    )
    out_dir = (
        Path(output_dir) if output_dir is not None else repo_root / "reports" / "figures"
    )
    summary = _load_summary(in_path)

    return [
        plot_ablation_comparison(summary, out_dir / "eval_ablation_comparison.png"),
        plot_category_heatmap(summary, out_dir / "eval_category_heatmap.png"),
        plot_latency_distribution(summary, out_dir / "eval_latency_distribution.png"),
        plot_safety_interception(summary, out_dir / "eval_safety_interception.png"),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate 180 DPI Chinese thesis figures from benchmark summary JSON."
    )
    parser.add_argument(
        "--input",
        default=None,
        help="Path to summary JSON (default: reports/eval_summary.json or reports/eval_llm_comparison.json).",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Output directory for PNG charts (default: reports/figures).",
    )
    parser.add_argument(
        "--live-llm",
        action="store_true",
        help="Generate the 2 live-LLM comparison figures from reports/eval_llm_comparison.json.",
    )
    args = parser.parse_args(argv)

    if args.live_llm:
        paths = generate_live_llm_charts(summary_path=args.input, output_dir=args.output_dir)
    else:
        paths = generate_all_charts(summary_path=args.input, output_dir=args.output_dir)
    for path in paths:
        print(f"[eval.charts] Generated {path} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
