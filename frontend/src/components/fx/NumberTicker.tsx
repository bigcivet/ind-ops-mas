import { useEffect, useRef, useState } from "react";
import { useReducedMotion, useSpring } from "motion/react";
import { cn } from "../../lib/utils";

interface NumberTickerProps {
  value: number;
  decimals?: number;
  prefix?: string;
  suffix?: string;
  /** When this key changes (e.g., switching device or metric tab), jump immediately without sliding across unrelated units. */
  resetKey?: string | number;
  className?: string;
}

export function NumberTicker({
  value,
  decimals = 0,
  prefix = "",
  suffix = "",
  resetKey,
  className,
}: NumberTickerProps) {
  const safeValue = Number.isFinite(value) ? value : 0;
  const prefersReduced = useReducedMotion();
  // ~300ms gentle damped spring for live telemetry values without overshoot jitter
  const spring = useSpring(safeValue, { stiffness: 260, damping: 28, mass: 0.55 });
  const [display, setDisplay] = useState<string>(() => safeValue.toFixed(decimals));
  const lastResetKeyRef = useRef<string | number | undefined>(resetKey);

  useEffect(() => {
    const keyChanged = lastResetKeyRef.current !== resetKey;
    lastResetKeyRef.current = resetKey;

    if (prefersReduced || keyChanged) {
      spring.jump(safeValue);
      setDisplay(safeValue.toFixed(decimals));
      return;
    }

    const current = spring.get();
    if (Math.abs(current - safeValue) < Math.pow(10, -(decimals + 2))) {
      setDisplay(safeValue.toFixed(decimals));
    }
    spring.set(safeValue);
  }, [decimals, prefersReduced, resetKey, safeValue, spring]);

  useEffect(() => {
    if (prefersReduced) return;
    return spring.on("change", (latest) => {
      if (Number.isFinite(latest)) {
        setDisplay(latest.toFixed(decimals));
      }
    });
  }, [decimals, prefersReduced, spring]);

  return (
    <span className={cn("tabular-nums", className)}>
      {prefix}
      {display}
      {suffix}
    </span>
  );
}
