import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "../../lib/utils";

const badgeVariants = cva(
  "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium leading-tight whitespace-nowrap transition-colors",
  {
    variants: {
      variant: {
        neutral:
          "bg-[var(--glass-subtle-bg)] text-[var(--text-secondary)] border-[var(--border)]",
        info: "bg-[var(--accent-soft)] text-[var(--accent)] border-[var(--accent-border)]",
        ok: "bg-[var(--ok-soft)] text-[var(--ok)] border-[var(--ok-border)]",
        warn: "bg-[var(--warn-soft)] text-[var(--warn)] border-[var(--warn-border)]",
        danger:
          "bg-[var(--fault-soft)] text-[var(--fault)] border-[var(--fault-border)]",
        violet:
          "bg-[var(--glass-subtle-bg)] text-[var(--text-secondary)] border-[var(--border)]",
        cyan: "bg-[var(--glass-subtle-bg)] text-[var(--text-secondary)] border-[var(--border)]",
        mono: "font-mono tabular-nums bg-[var(--glass-subtle-bg)] text-[var(--text)] border-[var(--border)]",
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
