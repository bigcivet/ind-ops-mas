import * as React from "react";
import { motion, useMotionTemplate, useMotionValue, useReducedMotion } from "motion/react";
import { cn } from "../../lib/utils";
import { BorderBeam, type BeamTone } from "./BorderBeam";

export interface LiquidGlassCardProps
  extends Omit<
    React.HTMLAttributes<HTMLDivElement>,
    "onAnimationStart" | "onDrag" | "onDragStart" | "onDragEnd"
  > {
  elevated?: boolean;
  spotlight?: boolean;
  beam?: boolean;
  beamTone?: BeamTone;
  beamDuration?: number;
}

export function LiquidGlassCard({
  className,
  children,
  elevated = false,
  spotlight = true,
  beam = false,
  beamTone = "blue",
  beamDuration = 7.5,
  onMouseMove,
  onMouseLeave,
  ...props
}: LiquidGlassCardProps) {
  const prefersReduced = useReducedMotion();
  const mouseX = useMotionValue(-320);
  const mouseY = useMotionValue(-320);

  const spotlightBg = useMotionTemplate`radial-gradient(260px circle at ${mouseX}px ${mouseY}px, var(--spotlight-color), transparent 72%)`;

  const handlePointerMove = (e: React.MouseEvent<HTMLDivElement>) => {
    onMouseMove?.(e);
    if (prefersReduced || !spotlight) return;
    const rect = e.currentTarget.getBoundingClientRect();
    mouseX.set(e.clientX - rect.left);
    mouseY.set(e.clientY - rect.top);
  };

  const handlePointerLeave = (e: React.MouseEvent<HTMLDivElement>) => {
    onMouseLeave?.(e);
    mouseX.set(-320);
    mouseY.set(-320);
  };

  return (
    <motion.div
      onMouseMove={handlePointerMove}
      onMouseLeave={handlePointerLeave}
      className={cn(
        elevated ? "liquid-glass-elevated" : "liquid-glass",
        "liquid-glass-rim rounded-2xl transition-colors duration-200",
        className,
      )}
      {...props}
    >
      {spotlight && !prefersReduced && (
        <motion.div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 rounded-[inherit]"
          style={{ background: spotlightBg }}
        />
      )}

      {beam && <BorderBeam tone={beamTone} duration={beamDuration} />}

      <div className="relative z-10 h-full">{children}</div>
    </motion.div>
  );
}
