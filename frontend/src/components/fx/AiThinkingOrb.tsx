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
  compact?: boolean;
  className?: string;
}

export function AiThinkingOrb({
  active,
  compact = false,
  className,
}: AiThinkingOrbProps) {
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

  const orbSize = compact ? "h-12 w-12" : active ? "h-16 w-16" : "h-14 w-14";

  return (
    <div className={cn("flex items-center gap-4", className)}>
      {/* Multi-layer optical liquid intelligence orb */}
      <motion.div
        animate={{ scale: active ? 1.06 : 1 }}
        transition={{ type: "spring", stiffness: 260, damping: 22 }}
        className={cn("relative shrink-0 flex items-center justify-center", orbSize)}
      >
        {/* Expanding sonar wave rings while thinking */}
        {active && (
          <>
            <motion.span
              aria-hidden="true"
              initial={{ scale: 0.85, opacity: 0.7 }}
              animate={{ scale: 1.85, opacity: 0 }}
              transition={{ duration: 1.9, repeat: Infinity, ease: "easeOut" }}
              className="absolute inset-0 rounded-full border border-sky-400/60"
            />
            <motion.span
              aria-hidden="true"
              initial={{ scale: 0.85, opacity: 0.55 }}
              animate={{ scale: 1.85, opacity: 0 }}
              transition={{
                duration: 1.9,
                delay: 0.9,
                repeat: Infinity,
                ease: "easeOut",
              }}
              className="absolute inset-0 rounded-full border border-violet-400/55"
            />
          </>
        )}

        {/* Ambient halo glow */}
        <div
          aria-hidden="true"
          className={cn(
            "absolute -inset-2 rounded-full blur-xl transition-opacity duration-500",
            active ? "opacity-85" : "opacity-45",
          )}
          style={{
            background:
              "conic-gradient(from 0deg, #38bdf8, #818cf8, #c084fc, #22d3ee, #38bdf8)",
          }}
        />

        {/* Rotating outer fluid aurora shell */}
        <div
          aria-hidden="true"
          className={cn(
            "absolute inset-0 rounded-full p-[2px]",
            active ? "animate-orb-spin-fast" : "animate-orb-spin-slow",
          )}
          style={{
            background:
              "conic-gradient(from 40deg, #38bdf8 0%, #6366f1 32%, #e879f9 58%, #22d3ee 82%, #38bdf8 100%)",
          }}
        >
          <div className="h-full w-full rounded-full bg-slate-950/70 dark:bg-slate-950/80 backdrop-blur-md" />
        </div>

        {/* Counter-rotating inner caustic layer */}
        <div
          aria-hidden="true"
          className={cn(
            "absolute inset-[5px] rounded-full opacity-90",
            active ? "animate-orb-spin-reverse" : "animate-orb-spin-slow",
          )}
          style={{
            background:
              "radial-gradient(circle at 30% 25%, rgba(255,255,255,0.85) 0%, rgba(56,189,248,0.65) 28%, rgba(99,102,241,0.75) 62%, rgba(15,23,42,0.85) 100%)",
            boxShadow:
              "inset 0 2px 6px rgba(255,255,255,0.65), inset 0 -4px 10px rgba(30,27,75,0.65)",
          }}
        />

        {/* Specular highlight glint + crisp icon */}
        <div className="relative z-10 flex h-full w-full items-center justify-center rounded-full">
          <Sparkles
            className={cn(
              "text-white drop-shadow-[0_1px_6px_rgba(255,255,255,0.85)] transition-transform duration-300",
              active ? "h-5 w-5 scale-110" : "h-4 w-4",
            )}
          />
        </div>
      </motion.div>

      {/* Live status text when thinking */}
      {active && (
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2 text-xs font-semibold tracking-wide text-sky-600 dark:text-sky-300">
            <span className="relative flex h-2 w-2">
              <span className="animate-pulse-ring absolute inline-flex h-full w-full rounded-full bg-sky-400" />
              <span className="relative inline-flex h-2 w-2 rounded-full bg-sky-400" />
            </span>
            <span>多智能体协同推理中</span>
          </div>
          <div className="relative mt-1 h-5 overflow-hidden">
            <AnimatePresence mode="wait">
              <motion.p
                key={stageIdx}
                initial={{ opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -8 }}
                transition={{ duration: 0.28, ease: [0.22, 1, 0.36, 1] }}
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
