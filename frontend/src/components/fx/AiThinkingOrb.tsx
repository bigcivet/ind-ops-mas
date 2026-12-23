import { useEffect, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import { Sparkles } from "lucide-react";
import { cn } from "../../lib/utils";

const THINKING_STAGES = [
  "Coordinator 正在解析运维意图并规划协同路径…",
  "Diagnostics 正在读取设备实时遥测与检索 SOP 知识库…",
  "Operations 正在校验受控写权限与人工审批护栏…",
  "多智能体正在聚合根因证据与文献出处…",
];

interface AiThinkingOrbProps {
  active: boolean;
  className?: string;
}

export function AiThinkingOrb({ active, className }: AiThinkingOrbProps) {
  const [stageIdx, setStageIdx] = useState(0);

  useEffect(() => {
    if (!active) {
      setStageIdx(0);
      return;
    }
    const timer = window.setInterval(() => {
      setStageIdx((prev) => (prev + 1) % THINKING_STAGES.length);
    }, 1850);
    return () => window.clearInterval(timer);
  }, [active]);

  return (
    <div className={cn("flex items-center gap-3.5", className)}>
      <motion.div
        animate={{ scale: active ? 1.05 : 1 }}
        transition={{ duration: 0.22, ease: [0.22, 1, 0.36, 1] }}
        className="relative flex h-11 w-11 shrink-0 items-center justify-center"
      >
        {active && (
          <motion.span
            aria-hidden="true"
            initial={{ scale: 0.9, opacity: 0.5 }}
            animate={{ scale: 1.75, opacity: 0 }}
            transition={{ duration: 1.8, repeat: Infinity, ease: "easeOut" }}
            className="absolute inset-0 rounded-full border border-sky-400/55"
          />
        )}

        <div
          aria-hidden="true"
          className={cn(
            "absolute inset-0 rounded-full p-[1.5px]",
            active ? "animate-orb-spin-fast" : "animate-orb-spin-slow",
          )}
          style={{
            background:
              "conic-gradient(from 40deg, #38bdf8 0%, #6366f1 45%, #38bdf8 100%)",
          }}
        >
          <div className="h-full w-full rounded-full bg-slate-900/90" />
        </div>

        <div
          aria-hidden="true"
          className={cn(
            "absolute inset-[4px] rounded-full opacity-90",
            active ? "animate-orb-spin-reverse" : "animate-orb-spin-slow",
          )}
          style={{
            background:
              "radial-gradient(circle at 30% 25%, rgba(255,255,255,0.75) 0%, rgba(56,189,248,0.6) 35%, rgba(79,70,229,0.75) 75%, rgba(15,23,42,0.9) 100%)",
          }}
        />

        <Sparkles className="relative z-10 h-4 w-4 text-white drop-shadow-sm" />
      </motion.div>

      {active && (
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2 text-xs font-medium text-sky-600 dark:text-sky-300">
            <span className="h-1.5 w-1.5 rounded-full bg-sky-400 animate-pulse" />
            <span>多智能体协同推理中</span>
          </div>
          <div className="relative mt-0.5 h-5 overflow-hidden">
            <AnimatePresence mode="wait">
              <motion.p
                key={stageIdx}
                initial={{ opacity: 0, y: 6 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -6 }}
                transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
                className="m-0 truncate text-xs text-[var(--text-secondary)]"
              >
                {THINKING_STAGES[stageIdx]}
              </motion.p>
            </AnimatePresence>
          </div>
        </div>
      )}
    </div>
  );
}
