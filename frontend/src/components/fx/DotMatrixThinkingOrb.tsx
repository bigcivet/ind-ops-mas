import { useEffect, useRef } from "react";
import { useReducedMotion } from "motion/react";
import { useTheme } from "../../context/ThemeContext";
import { cn } from "../../lib/utils";

interface DotMatrixThinkingOrbProps {
  active?: boolean;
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
  size = 76,
  className,
}: DotMatrixThinkingOrbProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const { theme } = useTheme();
  const prefersReduced = useReducedMotion();
  const activeRef = useRef(active);
  const themeRef = useRef(theme);

  activeRef.current = active;
  themeRef.current = theme;

  useEffect(() => {
    if (size <= 0) return;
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

    const drawFrame = () => {
      const isDark = themeRef.current === "dark";
      const isActive = activeRef.current;
      const cx = size / 2;
      const cy = size / 2;
      const baseR = size * 0.37;

      ctx.clearRect(0, 0, size, size);

      const cosY = Math.cos(angleY);
      const sinY = Math.sin(angleY);
      const cosX = Math.cos(angleX);
      const sinX = Math.sin(angleX);

      // Project & depth-sort dots (back to front)
      const projected = SPHERE_POINTS.map((p) => {
        // Subtle radial breathing / nebula swirl while actively reasoning
        const breathe = isActive
          ? 1 + 0.14 * Math.sin(t * 3.1 + p.phase)
          : 1 + 0.025 * Math.sin(t * 1.1 + p.phase);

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
        // Depth in [0, 1] from back to front
        const depth = Math.min(1, Math.max(0, (pt.z + 1.25) / 2.5));
        const sx = cx + pt.x * baseR;
        const sy = cy + pt.y * baseR;
        const dotR = (isActive ? 0.95 : 0.85) + depth * (isActive ? 1.35 : 1.15);
        const alpha = 0.12 + depth * depth * (isActive ? 0.86 : 0.78);

        ctx.beginPath();
        ctx.arc(sx, sy, dotR, 0, Math.PI * 2);
        if (isDark) {
          ctx.fillStyle = isActive
            ? `rgba(${Math.round(215 + depth * 40)}, ${Math.round(230 + depth * 25)}, 255, ${alpha.toFixed(3)})`
            : `rgba(244, 244, 248, ${alpha.toFixed(3)})`;
        } else {
          ctx.fillStyle = isActive
            ? `rgba(24, 56, 130, ${alpha.toFixed(3)})`
            : `rgba(29, 29, 31, ${(alpha * 0.88).toFixed(3)})`;
        }
        ctx.fill();
      }
    };

    if (prefersReduced) {
      drawFrame();
      return;
    }

    const tick = () => {
      const isActive = activeRef.current;
      t += isActive ? 0.032 : 0.012;
      angleY += isActive ? 0.022 : 0.0065;
      angleX = 0.32 + Math.sin(t * 0.65) * (isActive ? 0.24 : 0.08);
      drawFrame();
      rafId = window.requestAnimationFrame(tick);
    };

    rafId = window.requestAnimationFrame(tick);
    return () => {
      if (rafId) window.cancelAnimationFrame(rafId);
    };
  }, [prefersReduced, size, theme]);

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
