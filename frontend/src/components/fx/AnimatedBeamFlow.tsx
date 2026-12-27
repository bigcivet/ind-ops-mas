import { cn } from "../../lib/utils";
import type { AgentRole, AgentStepTrace } from "../../types/api";

const ROLE_DOT_COLOR: Record<AgentRole, { label: string; en: string; color: string }> = {
  coordinator: {
    label: "调度",
    en: "Coordinator",
    color: "var(--accent)",
  },
  diagnostics: {
    label: "诊断",
    en: "Diagnostics",
    color: "var(--warn)",
  },
  operations: {
    label: "运维执行",
    en: "Operations",
    color: "var(--text-muted)",
  },
};

interface AnimatedBeamFlowProps {
  route: AgentStepTrace[];
  className?: string;
}

export function AnimatedBeamFlow({ route, className }: AnimatedBeamFlowProps) {
  return (
    <div
      className={cn(
        "flex flex-wrap items-center gap-3 rounded-xl border border-[var(--border)] bg-[var(--glass-subtle-bg)] px-3.5 py-2.5 text-xs",
        className,
      )}
    >
      {route.map((step, idx) => {
        const meta = ROLE_DOT_COLOR[step.agent];
        return (
          <div key={step.step_index} className="inline-flex items-center gap-2">
            <span
              className="h-2 w-2 shrink-0 rounded-full"
              style={{ backgroundColor: meta.color }}
            />
            <span className="font-medium text-[var(--text)]">
              #{step.step_index} {meta.label}
            </span>
            <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
              {Number.isFinite(step.latency_ms) ? `${step.latency_ms.toFixed(0)} ms` : "—"}
            </span>
            {idx < route.length - 1 && (
              <span className="text-[var(--border-strong)]" aria-hidden="true">
                →
              </span>
            )}
          </div>
        );
      })}
    </div>
  );
}
