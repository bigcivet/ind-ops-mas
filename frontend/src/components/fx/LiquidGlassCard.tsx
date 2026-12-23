import * as React from "react";
import { motion, useMotionTemplate, useMotionValue, useReducedMotion, useSpring } from "motion/react";
import { cn } from "../../lib/utils";
import { BorderBeam, type BeamTone } from "./BorderBeam";

export type GlassTone = "default" | "blue" | "emerald" | "amber" | "danger" | "violet";

const TONE_TINTS: Record<GlassTone, string> = {
  default: "",
  blue: "after:bg-gradient-to-br after:from-sky-500/[0.08] after:via-transparent after:to-indigo-500/[0.05]",
  emerald: "after:bg-gradient-to-br after:from-emerald-500/[0.09] after:via-transparent after:to-cyan-500/[0.04]",
  amber: "after:bg-gradient-to-br after:from-amber-500/[0.11] after:via-transparent after:to-orange-500/[0.05]",
  danger: "after:bg-gradient-to-br after:from-rose-500/[0.11] after:via-transparent after:to-orange-500/[0.04]",
  violet: "after:bg-gradient-to-br after:from-violet-500/[0.09] after:via-transparent after:to-sky-500/[0.05]",
};

export interface LiquidGlassCardProps
  extends Omit<
    React.HTMLAttributes<HTMLDivElement>,
    "onAnimationStart" | "onDrag" | "onDragStart" | "onDragEnd"
  > {
  elevated?: boolean;
  spotlight?: boolean;
  tilt?: boolean;
  beam?: boolean;
  beamTone?: BeamTone;
  beamDuration?: number;
  tone?: GlassTone;
}

export function LiquidGlassCard({
  className,
  children,
  elevated = false,
  spotlight = true,
  tilt = false,
  beam = false,
  beamTone = "blue",
  beamDuration = 6.5,
  tone = "default",
  onMouseMove,
  onMouseLeave,
  ...props
}: LiquidGlassCardProps) {
  const prefersReduced = useReducedMotion();
  const mouseX = useMotionValue(-300);
  const mouseY = useMotionValue(-300);
  const rotateXRaw = useMotionValue(0);
  const rotateYRaw = useMotionValue(0);

  const rotateX = useSpring(rotateXRaw, { stiffness: 260, damping: 24 });
  const rotateY = useSpring(rotateYRaw, { stiffness: 260, damping: 24 });

  const spotlightBg = useMotionTemplate`radial-gradient(280px circle at ${mouseX}px ${mouseY}px, var(--spotlight-color), transparent 72%)`;

  const handlePointerMove = (e: React.MouseEvent<HTMLDivElement>) => {
    onMouseMove?.(e);
    if (prefersReduced || (!spotlight && !tilt)) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;
    mouseX.set(x);
    mouseY.set(y);
    if (tilt && rect.width > 0 && rect.height > 0) {
      const nx = (x / rect.width - 0.5) * 2;
      const ny = (y / rect.height - 0.5) * 2;
      rotateXRaw.set(-ny * 2.2);
      rotateYRaw.set(nx * 2.2);
    }
  };

  const handlePointerLeave = (e: React.MouseEvent<HTMLDivElement>) => {
    onMouseLeave?.(e);
    mouseX.set(-300);
    mouseY.set(-300);
    rotateXRaw.set(0);
    rotateYRaw.set(0);
  };

  return (
    <motion.div
      onMouseMove={handlePointerMove}
      onMouseLeave={handlePointerLeave}
      style={
        tilt && !prefersReduced
          ? {
              rotateX,
              rotateY,
              transformPerspective: 1000,
              transformStyle: "preserve-3d",
            }
          : undefined
      }
      className={cn(
        elevated ? "liquid-glass-elevated" : "liquid-glass",
        "liquid-glass-rim rounded-[24px] transition-shadow duration-200",
        tone !== "default" &&
          "after:pointer-events-none after:absolute after:inset-0 after:rounded-[inherit] after:content-['']",
        TONE_TINTS[tone],
        className,
      )}
      {...props}
    >
      {/* Refractive mouse-tracking spotlight layer */}
      {spotlight && !prefersReduced && (
        <motion.div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 rounded-[inherit] opacity-0 transition-opacity duration-300 group-hover:opacity-100 hover:opacity-100"
          style={{ background: spotlightBg }}
        />
      )}

      {/* Optional luminous rotating BorderBeam */}
      {beam && <BorderBeam tone={beamTone} duration={beamDuration} />}

      <div className="relative z-10 h-full">{children}</div>
    </motion.div>
  );
}
