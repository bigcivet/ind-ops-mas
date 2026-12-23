import { CheckCircle2, Compass, SearchCheck, Wrench } from "lucide-react";
import { cn } from "../../lib/utils";
import type { AgentRole, AgentStepTrace } from "../../types/api";

const NODE_STYLE: Record<
  AgentRole,
  {
    short: string;
    en: string;
    icon: typeof Compass;
    iconColor: string;
  }
> = {
  coordinator: {
    short: "调度",
    en: "Coordinator",
    icon: Compass,
    iconColor: "text-sky-600 dark:text-sky-400",
  },
  diagnostics: {
    short: "诊断",
    en: "Diagnostics",
    icon: SearchCheck,
    iconColor: "text-indigo-600 dark:text-indigo-400",
  },
  operations: {
    short: "运维执行",
    en: "Operations",
    icon: Wrench,
    iconColor: "text-emerald-600 dark:text-emerald-400",
  },
};

function SubtleBeamArrow() {
  return (
    <div aria-hidden="true" className="flex w-5 sm:w-7 shrink-0 items-center justify-center">
      <svg viewBox="0 0 48 14" className="h-3.5 w-full overflow-visible">
        <line
          x1="0"
          y1="7"
          x2="41"
          y2="7"
          stroke="currentColor"
          strokeOpacity="0.22"
          strokeWidth="1.5"
          strokeLinecap="round"
          className="text-[var(--text-muted)]"
        />
        <line
          x1="0"
          y1="7"
          x2="41"
          y2="7"
          stroke="#0a84ff"
          strokeOpacity="0.65"
          strokeWidth="1.5"
          strokeDasharray="10 54"
          strokeLinecap="round"
          className="animate-beam-flow"
        />
        <path
          d="M38 3.5 L44 7 L38 10.5"
          fill="none"
          stroke="currentColor"
          strokeOpacity="0.45"
          strokeWidth="1.4"
          strokeLinecap="round"
          strokeLinejoin="round"
          className="text-[var(--text-muted)]"
        />
      </svg>
    </div>
  );
}

interface AnimatedBeamFlowProps {
  route: AgentStepTrace[];
  className?: string;
}

export function AnimatedBeamFlow({ route, className }: AnimatedBeamFlowProps) {
  return (
    <div
      className={cn(
        "rounded-xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-3.5 py-2.5",
        className,
      )}
    >
      <div className="flex flex-wrap items-center gap-y-2">
        {route.map((step) => {
          const st = NODE_STYLE[step.agent];
          const Icon = st.icon;
          return (
            <div key={step.step_index} className="flex items-center">
              <div className="flex items-center gap-2 rounded-lg border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-2.5 py-1.5">
                <Icon className={cn("h-3.5 w-3.5 shrink-0", st.iconColor)} />
                <div className="leading-tight">
                  <div className="flex items-center gap-1 text-[11px] font-medium text-[var(--text-primary)]">
                    <span className="font-mono text-[10px] text-[var(--text-muted)]">
                      #{step.step_index}
                    </span>
                    <span>{st.short}</span>
                  </div>
                  <div className="font-mono text-[9.5px] tabular-nums text-[var(--text-muted)]">
                    {Number.isFinite(step.latency_ms)
                      ? `${step.latency_ms.toFixed(0)} ms`
                      : "—"}
                  </div>
                </div>
              </div>
              <SubtleBeamArrow />
            </div>
          );
        })}

        <div className="flex items-center gap-1.5 rounded-lg border border-[var(--semantic-ok-border)] bg-[var(--semantic-ok-soft)] px-2.5 py-1.5 text-emerald-700 dark:text-emerald-300">
          <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
          <div className="leading-tight">
            <div className="text-[11px] font-medium">汇总收口</div>
            <div className="font-mono text-[9.5px] opacity-80">Synthesis</div>
          </div>
        </div>
      </div>
    </div>
  );
}
