import { useTheme } from "../../context/ThemeContext";

export function AmbientMeshBackground() {
  const { theme } = useTheme();
  const isDark = theme === "dark";

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none fixed inset-0 -z-10 overflow-hidden select-none"
    >
      {/* Pure Apple Charcoal Dark / Pearl Light Base */}
      <div
        className="absolute inset-0 transition-colors duration-300"
        style={{
          background: isDark
            ? "radial-gradient(ellipse 80% 50% at 50% -10%, rgba(255, 255, 255, 0.035), transparent 62%), #09090b"
            : "radial-gradient(ellipse 80% 45% at 50% -10%, rgba(255, 255, 255, 0.9), transparent 60%), #f5f5f7",
        }}
      />
    </div>
  );
}
