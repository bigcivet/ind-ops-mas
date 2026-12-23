import { useTheme } from "../../context/ThemeContext";

export function AmbientMeshBackground() {
  const { theme } = useTheme();
  const isDark = theme === "dark";

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none fixed inset-0 -z-10 overflow-hidden select-none"
    >
      {/* Base directional atmospheric canvas */}
      <div
        className="absolute inset-0 transition-colors duration-500"
        style={{
          background: isDark
            ? "radial-gradient(120% 90% at 50% 0%, #0b1530 0%, #050916 55%, #03060f 100%)"
            : "radial-gradient(120% 90% at 50% 0%, #f4f8ff 0%, #eaf1fc 52%, #e4ecf8 100%)",
        }}
      />

      {/* Organic drifting Aurora light spheres refracted through upper Liquid Glass */}
      <div
        className="animate-aurora-1 absolute -top-[18%] -left-[10%] h-[58vw] max-h-[760px] w-[58vw] max-w-[760px] rounded-full will-change-transform"
        style={{
          background: isDark
            ? "radial-gradient(circle at 40% 40%, rgba(37, 99, 235, 0.42) 0%, rgba(56, 189, 248, 0.16) 45%, transparent 72%)"
            : "radial-gradient(circle at 40% 40%, rgba(56, 189, 248, 0.34) 0%, rgba(96, 165, 250, 0.18) 46%, transparent 74%)",
          filter: "blur(72px)",
        }}
      />

      <div
        className="animate-aurora-2 absolute -top-[12%] -right-[8%] h-[52vw] max-h-[680px] w-[52vw] max-w-[680px] rounded-full will-change-transform"
        style={{
          background: isDark
            ? "radial-gradient(circle at 50% 45%, rgba(6, 182, 212, 0.3) 0%, rgba(99, 102, 241, 0.18) 48%, transparent 72%)"
            : "radial-gradient(circle at 50% 45%, rgba(129, 140, 248, 0.28) 0%, rgba(56, 189, 248, 0.16) 50%, transparent 74%)",
          filter: "blur(76px)",
        }}
      />

      <div
        className="animate-aurora-3 absolute top-[36%] left-[22%] h-[48vw] max-h-[640px] w-[54vw] max-w-[740px] rounded-full will-change-transform"
        style={{
          background: isDark
            ? "radial-gradient(circle at 50% 50%, rgba(124, 58, 237, 0.24) 0%, rgba(37, 99, 235, 0.12) 48%, transparent 72%)"
            : "radial-gradient(circle at 50% 50%, rgba(167, 139, 250, 0.22) 0%, rgba(147, 197, 253, 0.15) 50%, transparent 74%)",
          filter: "blur(88px)",
        }}
      />

      <div
        className="animate-aurora-1 absolute -bottom-[18%] right-[6%] h-[42vw] max-h-[560px] w-[42vw] max-w-[560px] rounded-full will-change-transform"
        style={{
          background: isDark
            ? "radial-gradient(circle at 50% 50%, rgba(245, 158, 11, 0.14) 0%, rgba(244, 63, 94, 0.1) 46%, transparent 72%)"
            : "radial-gradient(circle at 50% 50%, rgba(251, 146, 60, 0.15) 0%, rgba(244, 114, 182, 0.1) 48%, transparent 74%)",
          filter: "blur(84px)",
        }}
      />

      {/* Subtle spatial dot coordinate matrix */}
      <div
        className="absolute inset-0"
        style={{
          backgroundImage:
            "radial-gradient(var(--dot-grid-color) 1px, transparent 1px)",
          backgroundSize: "28px 28px",
          maskImage:
            "radial-gradient(ellipse 85% 75% at 50% 35%, black 35%, transparent 100%)",
          WebkitMaskImage:
            "radial-gradient(ellipse 85% 75% at 50% 35%, black 35%, transparent 100%)",
        }}
      />

      {/* Ultra-fine 2% optical film grain via SVG feTurbulence */}
      <svg
        className="absolute inset-0 h-full w-full opacity-[0.028] dark:opacity-[0.035] mix-blend-overlay"
        xmlns="http://www.w3.org/2000/svg"
      >
        <filter id="liquid-glass-noise">
          <feTurbulence
            type="fractalNoise"
            baseFrequency="0.78"
            numOctaves="2"
            stitchTiles="stitch"
          />
        </filter>
        <rect width="100%" height="100%" filter="url(#liquid-glass-noise)" />
      </svg>
    </div>
  );
}
