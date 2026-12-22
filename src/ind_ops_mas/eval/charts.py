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

from ind_ops_mas.eval.runner import CATEGORY_IDS, CATEGORY_LABELS, SCHEME_IDS, resolve_repo_root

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

# Academic high-contrast colorblind-friendly palette + distinct hatch textures
_PALETTE: Final[tuple[str, ...]] = ("#4C72B0", "#DD8452", "#55A868", "#C44E52")
_HATCHES: Final[tuple[str, ...]] = ("", "//", "..", "xx")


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
        description="Generate 180 DPI Chinese thesis figures from reports/eval_summary.json."
    )
    parser.add_argument(
        "--input",
        default=None,
        help="Path to eval_summary.json (default: reports/eval_summary.json).",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Output directory for PNG charts (default: reports/figures).",
    )
    args = parser.parse_args(argv)

    paths = generate_all_charts(summary_path=args.input, output_dir=args.output_dir)
    for path in paths:
        print(f"[eval.charts] Generated {path} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
