import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "../../lib/utils";

const badgeVariants = cva(
  "inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 text-xs font-medium leading-tight whitespace-nowrap transition-colors",
  {
    variants: {
      variant: {
        neutral:
          "bg-[var(--surface-subtle)] text-[var(--text-secondary)] border-[var(--border-subtle)]",
        info: "bg-[var(--accent-blue-soft)] text-blue-600 dark:text-blue-400 border-[var(--accent-blue-border)]",
        ok: "bg-[var(--semantic-ok-soft)] text-emerald-700 dark:text-emerald-400 border-[var(--semantic-ok-border)]",
        warn: "bg-[var(--semantic-warn-soft)] text-amber-700 dark:text-amber-400 border-[var(--semantic-warn-border)]",
        danger:
          "bg-[var(--semantic-danger-soft)] text-red-700 dark:text-red-400 border-[var(--semantic-danger-border)]",
        violet:
          "bg-indigo-500/12 text-indigo-700 dark:text-indigo-300 border-indigo-500/30",
        cyan: "bg-cyan-500/12 text-cyan-700 dark:text-cyan-300 border-cyan-500/30",
        mono: "font-mono tabular-nums bg-[var(--surface-subtle)] text-[var(--text-primary)] border-[var(--border-subtle)]",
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
