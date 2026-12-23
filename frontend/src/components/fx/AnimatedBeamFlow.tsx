import { CheckCircle2, Compass, SearchCheck, Wrench } from "lucide-react";
import { cn } from "../../lib/utils";
import type { AgentRole, AgentStepTrace } from "../../types/api";

const NODE_STYLE: Record<
  AgentRole,
  {
    short: string;
    en: string;
    icon: typeof Compass;
    glow: string;
    ring: string;
    beam: string;
  }
> = {
  coordinator: {
    short: "调度智能体",
    en: "Coordinator",
    icon: Compass,
    glow: "from-sky-500/25 via-blue-500/15 to-transparent",
    ring: "border-sky-400/45 text-sky-600 dark:text-sky-300",
    beam: "#38bdf8",
  },
  diagnostics: {
    short: "诊断智能体",
    en: "Diagnostics",
    icon: SearchCheck,
    glow: "from-violet-500/25 via-indigo-500/15 to-transparent",
    ring: "border-violet-400/45 text-violet-600 dark:text-violet-300",
    beam: "#818cf8",
  },
  operations: {
    short: "运维执行",
    en: "Operations",
    icon: Wrench,
    glow: "from-emerald-500/25 via-teal-500/15 to-transparent",
    ring: "border-emerald-400/45 text-emerald-600 dark:text-emerald-300",
    beam: "#34d399",
  },
};

function BeamConnector({ color }: { color: string }) {
  const gradId = `beam-grad-${color.replace("#", "")}`;
  return (
    <div
      aria-hidden="true"
      className="flex items-center justify-center w-6 sm:w-7 shrink-0"
    >
      <svg viewBox="0 0 64 16" className="h-4 w-full overflow-visible">
        <defs>
          <linearGradient id={gradId} x1="0%" y1="0%" x2="100%" y2="0%">
            <stop offset="0%" stopColor={color} stopOpacity="0.2" />
            <stop offset="55%" stopColor={color} stopOpacity="0.95" />
            <stop offset="100%" stopColor="#ffffff" stopOpacity="0.95" />
          </linearGradient>
        </defs>
        {/* Base glass track */}
        <line
          x1="0"
          y1="8"
          x2="56"
          y2="8"
          stroke={color}
          strokeOpacity="0.25"
          strokeWidth="2"
          strokeLinecap="round"
        />
        {/* Animated traveling light pulse */}
        <line
          x1="0"
          y1="8"
          x2="56"
          y2="8"
          stroke={`url(#${gradId})`}
          strokeWidth="2.5"
          strokeDasharray="16 48"
          strokeLinecap="round"
          className="animate-beam-flow"
        />
        {/* Arrow chevron */}
        <path
          d="M52 4 L59 8 L52 12"
          fill="none"
          stroke={color}
          strokeWidth="1.8"
          strokeLinecap="round"
          strokeLinejoin="round"
          opacity="0.9"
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
        "rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] px-4 py-3.5 backdrop-blur-xl",
        className,
      )}
    >
      <div className="flex flex-wrap items-center gap-y-3">
        {route.map((step) => {
          const st = NODE_STYLE[step.agent];
          const Icon = st.icon;
          return (
            <div key={step.step_index} className="flex items-center">
              <div
                className={cn(
                  "relative flex items-center gap-2 rounded-2xl border bg-gradient-to-br px-2.5 py-1.5 backdrop-blur-md shadow-[inset_0_1px_0.5px_rgba(255,255,255,0.3)]",
                  st.glow,
                  st.ring,
                )}
              >
                <div className="flex h-6 w-6 shrink-0 items-center justify-center rounded-lg bg-white/15 dark:bg-white/10">
                  <Icon className="h-3.5 w-3.5" />
                </div>
                <div className="leading-tight">
                  <div className="flex items-center gap-1 text-[11px] font-semibold text-[var(--text-primary)]">
                    <span className="font-mono text-[10px] opacity-70">
                      #{step.step_index}
                    </span>
                    <span>{st.short}</span>
                  </div>
                  <div className="mt-0.5 flex items-center gap-1 font-mono text-[9.5px] tabular-nums text-[var(--text-muted)]">
                    <span>{st.en}</span>
                    <span>·</span>
                    <span>{step.latency_ms.toFixed(0)}ms</span>
                  </div>
                </div>
              </div>
              <BeamConnector color={st.beam} />
            </div>
          );
        })}

        {/* Final Synthesis Node */}
        <div className="flex items-center gap-1.5 rounded-2xl border border-emerald-400/45 bg-gradient-to-br from-emerald-500/20 via-teal-500/10 to-transparent px-2.5 py-1.5 text-emerald-700 dark:text-emerald-300 shadow-[inset_0_1px_0.5px_rgba(255,255,255,0.3)]">
          <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
          <div className="leading-tight">
            <div className="text-[11px] font-semibold text-[var(--text-primary)]">
              汇总收口
            </div>
            <div className="font-mono text-[9.5px] opacity-80">Synthesis</div>
          </div>
        </div>
      </div>
    </div>
  );
}
