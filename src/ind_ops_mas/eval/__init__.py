"""Automated 65-task industrial O&M ablation benchmark and 180 DPI thesis chart generator."""

from __future__ import annotations

from typing import Any

__all__ = [
    "CATEGORY_IDS",
    "CATEGORY_LABELS",
    "DEFAULT_EVAL_SEED",
    "SCHEME_IDS",
    "SCHEME_LABELS",
    "load_benchmark_tasks",
    "render_markdown_report",
    "run_benchmark",
    "write_eval_reports",
]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from ind_ops_mas.eval import runner

        return getattr(runner, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
