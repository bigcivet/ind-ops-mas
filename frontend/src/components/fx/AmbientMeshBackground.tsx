import { useTheme } from "../../context/ThemeContext";

export function AmbientMeshBackground() {
  const { theme } = useTheme();
  const isDark = theme === "dark";

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none fixed inset-0 -z-10 overflow-hidden select-none"
    >
      {/* Restrained static Apple ambient light field (zero idle animation cost) */}
      <div
        className="absolute inset-0 transition-colors duration-300"
        style={{
          background: isDark
            ? "radial-gradient(ellipse 80% 50% at 50% -10%, rgba(255, 255, 255, 0.044), transparent 62%), radial-gradient(ellipse 52% 36% at 84% 8%, rgba(56, 189, 248, 0.024), transparent 65%), #09090b"
            : "radial-gradient(ellipse 80% 48% at 50% -10%, rgba(255, 255, 255, 0.94), transparent 62%), radial-gradient(ellipse 50% 34% at 84% 6%, rgba(14, 165, 233, 0.032), transparent 65%), #f5f5f7",
        }}
      />
    </div>
  );
}
