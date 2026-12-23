import type { CSSProperties } from "react";
import { cn } from "../../lib/utils";

export type BeamTone = "blue" | "emerald" | "amber" | "danger" | "violet";

const BEAM_PALETTE: Record<
  BeamTone,
  { from: string; via: string; to: string }
> = {
  blue: { from: "#38bdf8", via: "#6366f1", to: "#e0f2fe" },
  emerald: { from: "#34d399", via: "#06b6d4", to: "#d1fae5" },
  amber: { from: "#fbbf24", via: "#f97316", to: "#fef3c7" },
  danger: { from: "#fb7185", via: "#f43f5e", to: "#ffe4e6" },
  violet: { from: "#a78bfa", via: "#38bdf8", to: "#ede9fe" },
};

interface BorderBeamProps {
  tone?: BeamTone;
  duration?: number;
  className?: string;
}

export function BorderBeam({
  tone = "blue",
  duration = 6,
  className,
}: BorderBeamProps) {
  const palette = BEAM_PALETTE[tone];
  const style = {
    "--beam-from": palette.from,
    "--beam-via": palette.via,
    "--beam-to": palette.to,
    "--beam-duration": `${duration}s`,
  } as CSSProperties;

  return <span aria-hidden="true" style={style} className={cn("border-beam-ring", className)} />;
}
