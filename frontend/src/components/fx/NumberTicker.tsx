import { useEffect, useState } from "react";
import { useReducedMotion, useSpring } from "motion/react";
import { cn } from "../../lib/utils";

interface NumberTickerProps {
  value: number;
  decimals?: number;
  prefix?: string;
  suffix?: string;
  className?: string;
}

export function NumberTicker({
  value,
  decimals = 0,
  prefix = "",
  suffix = "",
  className,
}: NumberTickerProps) {
  const safeValue = Number.isFinite(value) ? value : 0;
  const prefersReduced = useReducedMotion();
  const spring = useSpring(safeValue, { stiffness: 150, damping: 24, mass: 0.6 });
  const [display, setDisplay] = useState<string>(() => safeValue.toFixed(decimals));

  useEffect(() => {
    if (prefersReduced) {
      setDisplay(safeValue.toFixed(decimals));
      return;
    }
    spring.set(safeValue);
  }, [decimals, prefersReduced, safeValue, spring]);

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
