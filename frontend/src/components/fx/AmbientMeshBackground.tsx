import { useTheme } from "../../context/ThemeContext";

export function AmbientMeshBackground() {
  const { theme } = useTheme();
  const isDark = theme === "dark";

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none fixed inset-0 -z-10 overflow-hidden select-none"
    >
      {/* Calm architectural canvas gradient */}
      <div
        className="absolute inset-0 transition-colors duration-300"
        style={{
          background: isDark
            ? "linear-gradient(180deg, #0b1120 0%, #070b14 55%, #060911 100%)"
            : "linear-gradient(180deg, #f6f8fc 0%, #eef2f8 60%, #eaEFF7 100%)",
        }}
      />

      {/* Restrained cool sapphire / glacier light field for subtle glass refraction */}
      <div
        className="animate-aurora-1 absolute -top-[22%] left-[4%] h-[50vw] max-h-[620px] w-[54vw] max-w-[700px] rounded-full will-change-transform"
        style={{
          background: isDark
            ? "radial-gradient(circle at 45% 45%, rgba(37, 99, 235, 0.18) 0%, rgba(14, 165, 233, 0.08) 48%, transparent 74%)"
            : "radial-gradient(circle at 45% 45%, rgba(56, 189, 248, 0.18) 0%, rgba(147, 197, 253, 0.1) 50%, transparent 76%)",
          filter: "blur(90px)",
        }}
      />

      <div
        className="animate-aurora-2 absolute -top-[14%] right-[2%] h-[44vw] max-h-[560px] w-[46vw] max-w-[600px] rounded-full will-change-transform"
        style={{
          background: isDark
            ? "radial-gradient(circle at 50% 50%, rgba(99, 102, 241, 0.14) 0%, rgba(6, 182, 212, 0.06) 50%, transparent 74%)"
            : "radial-gradient(circle at 50% 50%, rgba(129, 140, 248, 0.14) 0%, rgba(186, 230, 253, 0.1) 50%, transparent 76%)",
          filter: "blur(96px)",
        }}
      />

      <div
        className="animate-aurora-1 absolute bottom-[-18%] left-[28%] h-[40vw] max-h-[500px] w-[52vw] max-w-[680px] rounded-full will-change-transform"
        style={{
          background: isDark
            ? "radial-gradient(circle at 50% 50%, rgba(56, 189, 248, 0.08) 0%, transparent 70%)"
            : "radial-gradient(circle at 50% 50%, rgba(191, 219, 254, 0.16) 0%, transparent 72%)",
          filter: "blur(100px)",
        }}
      />

      {/* Subtle 1.8% fine grain prevents banding */}
      <svg
        className="absolute inset-0 h-full w-full opacity-[0.018] dark:opacity-[0.024] mix-blend-overlay"
        xmlns="http://www.w3.org/2000/svg"
      >
        <filter id="liquid-glass-noise">
          <feTurbulence
            type="fractalNoise"
            baseFrequency="0.8"
            numOctaves="2"
            stitchTiles="stitch"
          />
        </filter>
        <rect width="100%" height="100%" filter="url(#liquid-glass-noise)" />
      </svg>
    </div>
  );
}
