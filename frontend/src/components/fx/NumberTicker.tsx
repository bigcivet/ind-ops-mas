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
  const prefersReduced = useReducedMotion();
  const spring = useSpring(value, { stiffness: 120, damping: 20, mass: 0.65 });
  const [display, setDisplay] = useState<string>(() => value.toFixed(decimals));

  useEffect(() => {
    if (prefersReduced) {
      setDisplay(value.toFixed(decimals));
      return;
    }
    spring.set(value);
  }, [decimals, prefersReduced, spring, value]);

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
