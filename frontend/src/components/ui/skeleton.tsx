import { cn } from "../../lib/utils";

export function Skeleton({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      className={cn(
        "animate-pulse rounded-lg bg-[var(--surface-subtle)] border border-[var(--border-subtle)]",
        className,
      )}
      {...props}
    />
  );
}
