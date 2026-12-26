import { memo, useEffect, useLayoutEffect, useRef } from "react";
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

/**
 * Zero-rerender spring numeric ticker.
 * Writes interpolated frames directly to a text span ref so live telemetry ticks
 * never trigger per-frame React reconciliation across 12+ watchlist rows.
 */
export const NumberTicker = memo(function NumberTicker({
  value,
  decimals = 0,
  prefix = "",
  suffix = "",
  resetKey,
  className,
}: NumberTickerProps) {
  const safeValue = Number.isFinite(value) ? value : 0;
  const prefersReduced = useReducedMotion();
  // ~260ms crisp damped spring for live telemetry values without overshoot jitter
  const spring = useSpring(safeValue, { stiffness: 300, damping: 30, mass: 0.5 });
  const textRef = useRef<HTMLSpanElement | null>(null);
  const lastResetKeyRef = useRef<string | number | undefined>(resetKey);
  const activeResetKeyRef = useRef<string | number | undefined>(resetKey);
  const lastRenderedRef = useRef<string>(safeValue.toFixed(decimals));

  useLayoutEffect(() => {
    const changed = lastResetKeyRef.current !== resetKey;
    lastResetKeyRef.current = resetKey;
    activeResetKeyRef.current = resetKey;

    const targetText = safeValue.toFixed(decimals);
    if (prefersReduced || changed) {
      spring.jump(safeValue);
      lastRenderedRef.current = targetText;
      if (textRef.current && textRef.current.textContent !== targetText) {
        textRef.current.textContent = targetText;
      }
      return;
    }

    const current = spring.get();
    if (Math.abs(current - safeValue) < Math.pow(10, -(decimals + 2))) {
      lastRenderedRef.current = targetText;
      if (textRef.current && textRef.current.textContent !== targetText) {
        textRef.current.textContent = targetText;
      }
    }
    spring.set(safeValue);
  }, [decimals, prefersReduced, resetKey, safeValue, spring]);

  useEffect(() => {
    if (prefersReduced) return;
    const boundKey = resetKey;
    return spring.on("change", (latest) => {
      if (activeResetKeyRef.current !== boundKey) return;
      if (!Number.isFinite(latest)) return;
      const formatted = latest.toFixed(decimals);
      if (formatted === lastRenderedRef.current) return;
      lastRenderedRef.current = formatted;
      if (textRef.current) {
        textRef.current.textContent = formatted;
      }
    });
  }, [decimals, prefersReduced, resetKey, spring]);

  return (
    <span className={cn("tabular-nums", className)}>
      {prefix}
      <span ref={textRef}>{safeValue.toFixed(decimals)}</span>
      {suffix}
    </span>
  );
});
