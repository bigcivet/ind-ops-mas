import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "../../lib/utils";

const badgeVariants = cva(
  "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium leading-tight whitespace-nowrap backdrop-blur-md transition-colors",
  {
    variants: {
      variant: {
        neutral:
          "bg-[var(--glass-pill-bg)] text-[var(--text-secondary)] border-[var(--glass-border)]",
        info: "bg-[var(--accent-blue-soft)] text-sky-700 dark:text-sky-300 border-[var(--accent-blue-border)]",
        ok: "bg-[var(--semantic-ok-soft)] text-emerald-700 dark:text-emerald-300 border-[var(--semantic-ok-border)]",
        warn: "bg-[var(--semantic-warn-soft)] text-amber-700 dark:text-amber-300 border-[var(--semantic-warn-border)]",
        danger:
          "bg-[var(--semantic-danger-soft)] text-rose-700 dark:text-rose-300 border-[var(--semantic-danger-border)]",
        violet:
          "bg-violet-500/14 text-violet-700 dark:text-violet-300 border-violet-400/35",
        cyan: "bg-cyan-500/14 text-cyan-700 dark:text-cyan-300 border-cyan-400/35",
        mono: "font-mono tabular-nums bg-[var(--glass-pill-bg)] text-[var(--text-primary)] border-[var(--glass-border)]",
      },
    },
    defaultVariants: {
      variant: "neutral",
    },
  },
);

export interface BadgeProps
  extends React.HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

export function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant }), className)} {...props} />;
}
