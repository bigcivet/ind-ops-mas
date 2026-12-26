import "@fontsource-variable/inter";
import "@fontsource/jetbrains-mono/latin-400.css";
import "@fontsource/jetbrains-mono/latin-500.css";
import "@fontsource/jetbrains-mono/latin-600.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { MotionConfig } from "motion/react";
import { App } from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { TooltipProvider } from "./components/ui/tooltip";
import { ThemeProvider } from "./context/ThemeContext";
import "./styles.css";

let bannerPrinted = false;
if (!bannerPrinted) {
  bannerPrinted = true;
  console.info(
    "%cRan Ji & Neon · 2026%c ind-ops-mas\n%cWritten by Ran Ji & Neon · 2026 — Where silicon intelligence meets the pulse of steel.",
    "background:#111113;color:#fff;border-radius:7px;padding:5px 9px;font-weight:600",
    "background:#dbe5ef;color:#34465a;border-radius:7px;padding:5px 9px;font-weight:600",
    "color:#85858d;font-style:italic;line-height:2",
  );
}

const rootEl = document.getElementById("root");
if (!rootEl) {
  throw new Error("Root element #root not found");
}

createRoot(rootEl).render(
  <StrictMode>
    <ErrorBoundary>
      <ThemeProvider>
        <MotionConfig reducedMotion="user">
          <TooltipProvider delayDuration={240}>
            <App />
          </TooltipProvider>
        </MotionConfig>
      </ThemeProvider>
    </ErrorBoundary>
  </StrictMode>,
);
