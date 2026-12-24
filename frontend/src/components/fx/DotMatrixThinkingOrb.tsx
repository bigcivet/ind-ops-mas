import { useEffect, useRef } from "react";
import { useReducedMotion } from "motion/react";
import { useTheme } from "../../context/ThemeContext";
import { cn } from "../../lib/utils";

interface DotMatrixThinkingOrbProps {
  active?: boolean;
  thinking?: boolean;
  focused?: boolean;
  interactive?: boolean;
  size?: number;
  className?: string;
}

interface SpherePoint {
  x: number;
  y: number;
  z: number;
  phase: number;
}

const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5));

function buildFibonacciSphere(count: number): SpherePoint[] {
  const pts: SpherePoint[] = [];
  for (let i = 0; i < count; i++) {
    const y = 1 - (i / (count - 1)) * 2;
    const radiusAtY = Math.sqrt(Math.max(0, 1 - y * y));
    const theta = GOLDEN_ANGLE * i;
    pts.push({
      x: Math.cos(theta) * radiusAtY,
      y,
      z: Math.sin(theta) * radiusAtY,
      phase: (i * 0.37) % (Math.PI * 2),
    });
  }
  return pts;
}

const SPHERE_POINTS = buildFibonacciSphere(118);

export function DotMatrixThinkingOrb({
  active = false,
  thinking = false,
  focused = false,
  interactive = true,
  size = 76,
  className,
}: DotMatrixThinkingOrbProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const { theme } = useTheme();
  const prefersReduced = useReducedMotion();

  const isThinking = Boolean(active || thinking);
  const thinkingRef = useRef(isThinking);
  const focusedRef = useRef(focused);
  const themeRef = useRef(theme);

  thinkingRef.current = isThinking;
  focusedRef.current = focused;
  themeRef.current = theme;

  useEffect(() => {
    if (!Number.isFinite(size) || size <= 0) return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = size * dpr;
    canvas.height = size * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    let rafId = 0;
    let angleY = 0.45;
    let angleX = 0.32;
    let t = 0;

    // Smoothly damped state (zero React setState)
    let pointerActive = false;
    let lastClientX = 0;
    let lastClientY = 0;
    let cachedCenterX = 0;
    let cachedCenterY = 0;
    let cachedSpan = 260;
    let boundsDirty = true;

    let targetPtrX = 0;
    let targetPtrY = 0;
    let targetHover = 0;
    let ptrX = 0;
    let ptrY = 0;
    let hoverStrength = 0;
    let speedMix = thinkingRef.current ? 1 : focusedRef.current ? 0.4 : 0;
    let pulseEnergy = thinkingRef.current ? 1 : focusedRef.current ? 0.35 : 0;

    const refreshBounds = () => {
      const rect = canvas.getBoundingClientRect();
      cachedCenterX = rect.left + rect.width / 2;
      cachedCenterY = rect.top + rect.height / 2;
      cachedSpan = Math.max(240, Math.min(window.innerWidth, window.innerHeight) * 0.48);
      boundsDirty = false;
    };

    const markBoundsDirty = () => {
      boundsDirty = true;
    };

    const handlePointerMove = (e: PointerEvent) => {
      if (e.pointerType === "touch") return;
      lastClientX = e.clientX;
      lastClientY = e.clientY;
      pointerActive = true;
    };

    const handlePointerLeave = () => {
      pointerActive = false;
      targetPtrX = 0;
      targetPtrY = 0;
      targetHover = 0;
    };

    const drawFrame = () => {
      const isDark = themeRef.current === "dark";
      const cx = size / 2;
      const cy = size / 2;
      const baseR = size * 0.37;

      ctx.clearRect(0, 0, size, size);

      // Subtle concentric optical breathing halo when thinking or focused
      if (pulseEnergy > 0.04) {
        const wave = 0.5 + 0.5 * Math.sin(t * 2.4);
        const haloR = baseR * (1.14 + wave * 0.14 * pulseEnergy);
        const grad = ctx.createRadialGradient(cx, cy, baseR * 0.25, cx, cy, haloR);
        if (isDark) {
          grad.addColorStop(0, `rgba(220, 234, 255, ${(0.09 * pulseEnergy).toFixed(3)})`);
          grad.addColorStop(0.6, `rgba(186, 214, 255, ${(0.045 * pulseEnergy).toFixed(3)})`);
          grad.addColorStop(1, "rgba(255, 255, 255, 0)");
        } else {
          grad.addColorStop(0, `rgba(24, 56, 130, ${(0.07 * pulseEnergy).toFixed(3)})`);
          grad.addColorStop(0.6, `rgba(29, 29, 31, ${(0.03 * pulseEnergy).toFixed(3)})`);
          grad.addColorStop(1, "rgba(29, 29, 31, 0)");
        }
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.arc(cx, cy, haloR, 0, Math.PI * 2);
        ctx.fill();
      }

      const effAngleY = angleY + ptrX * 0.46;
      const effAngleX = angleX - ptrY * 0.34;
      const cosY = Math.cos(effAngleY);
      const sinY = Math.sin(effAngleY);
      const cosX = Math.cos(effAngleX);
      const sinX = Math.sin(effAngleX);

      // Project & depth-sort dots (back to front)
      const projected = SPHERE_POINTS.map((p) => {
        const calmBreathe = 0.025 * Math.sin(t * 1.15 + p.phase);
        const activeWave =
          pulseEnergy *
          (0.095 * Math.sin(t * 3.1 + p.phase) +
            0.055 * Math.sin(t * 2.6 - p.y * 2.6));
        const breathe = 1 + calmBreathe + activeWave;

        const px = p.x * breathe;
        const py = p.y * breathe;
        const pz = p.z * breathe;

        // Rotate Y then X
        const x1 = px * cosY - pz * sinY;
        const z1 = px * sinY + pz * cosY;
        const y2 = py * cosX - z1 * sinX;
        const z2 = py * sinX + z1 * cosX;

        return { x: x1, y: y2, z: z2 };
      });

      projected.sort((a, b) => a.z - b.z);

      for (const pt of projected) {
        const depth = Math.min(1, Math.max(0, (pt.z + 1.25) / 2.5));
        const sx = cx + pt.x * baseR;
        const sy = cy + pt.y * baseR;

        // Localized specular highlight on dots aligned with cursor direction
        const ptrAlign =
          hoverStrength > 0.01
            ? Math.max(0, pt.x * ptrX + pt.y * ptrY) * hoverStrength * depth
            : 0;

        const dotR =
          0.85 +
          pulseEnergy * 0.14 +
          depth * (1.15 + pulseEnergy * 0.22) +
          ptrAlign * 0.38;

        const baseAlpha = 0.12 + depth * depth * (0.78 + pulseEnergy * 0.1);
        const alpha = Math.min(1, baseAlpha + ptrAlign * 0.24);

        ctx.beginPath();
        ctx.arc(sx, sy, dotR, 0, Math.PI * 2);
        if (isDark) {
          const coolShift = pulseEnergy * 0.85 + ptrAlign * 0.45;
          const r = Math.round(244 - coolShift * (28 - depth * 36));
          const g = Math.round(244 - coolShift * (12 - depth * 22));
          const b = Math.min(255, Math.round(248 + coolShift * 14));
          ctx.fillStyle = `rgba(${Math.min(255, r)}, ${Math.min(255, g)}, ${b}, ${alpha.toFixed(3)})`;
        } else {
          const tintMix = Math.min(1, pulseEnergy * 0.85 + ptrAlign * 0.35);
          const r = Math.round(29 - tintMix * 5);
          const g = Math.round(29 + tintMix * 27);
          const b = Math.round(31 + tintMix * 99);
          ctx.fillStyle = `rgba(${r}, ${g}, ${b}, ${(alpha * (0.88 + tintMix * 0.1)).toFixed(3)})`;
        }
        ctx.fill();
      }
    };

    if (prefersReduced) {
      drawFrame();
      return;
    }

    if (interactive) {
      refreshBounds();
      window.addEventListener("pointermove", handlePointerMove, { passive: true });
      document.addEventListener("pointerleave", handlePointerLeave);
      window.addEventListener("blur", handlePointerLeave);
      window.addEventListener("resize", markBoundsDirty, { passive: true });
      window.addEventListener("scroll", markBoundsDirty, { passive: true, capture: true });
    }

    const tick = () => {
      if (interactive && pointerActive) {
        if (boundsDirty) refreshBounds();
        const dx = (lastClientX - cachedCenterX) / cachedSpan;
        const dy = (lastClientY - cachedCenterY) / cachedSpan;
        targetPtrX = Math.max(-1, Math.min(1, dx));
        targetPtrY = Math.max(-1, Math.min(1, dy));
        const dist = Math.hypot(dx, dy);
        targetHover = Math.max(0, Math.min(1, 1 - dist * 0.55));
      }

      const targetSpeed = thinkingRef.current ? 1 : focusedRef.current ? 0.42 : 0;
      const targetPulse = thinkingRef.current ? 1 : focusedRef.current ? 0.38 : 0;

      // Damped Apple-smooth exponential interpolation
      speedMix += (targetSpeed - speedMix) * 0.065;
      pulseEnergy += (targetPulse - pulseEnergy) * 0.065;
      ptrX += (targetPtrX - ptrX) * 0.075;
      ptrY += (targetPtrY - ptrY) * 0.075;
      hoverStrength += (targetHover - hoverStrength) * 0.075;

      t += 0.012 + speedMix * 0.022;
      angleY += 0.0062 + speedMix * 0.017;
      angleX = 0.32 + Math.sin(t * 0.65) * (0.08 + speedMix * 0.16);

      drawFrame();
      rafId = window.requestAnimationFrame(tick);
    };

    rafId = window.requestAnimationFrame(tick);
    return () => {
      if (rafId) window.cancelAnimationFrame(rafId);
      if (interactive) {
        window.removeEventListener("pointermove", handlePointerMove);
        document.removeEventListener("pointerleave", handlePointerLeave);
        window.removeEventListener("blur", handlePointerLeave);
        window.removeEventListener("resize", markBoundsDirty);
        window.removeEventListener("scroll", markBoundsDirty, true);
      }
    };
  }, [interactive, prefersReduced, size, theme]);

  return (
    <canvas
      ref={canvasRef}
      width={size}
      height={size}
      style={{ width: size, height: size }}
      aria-hidden="true"
      className={cn("block shrink-0 select-none", className)}
    />
  );
}
