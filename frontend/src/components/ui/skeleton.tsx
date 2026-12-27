import { cn } from "../../lib/utils";

export function Skeleton({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      className={cn(
        "animate-pulse rounded-[16px] border border-[var(--border)] bg-[var(--surface-subtle)]",
        className,
      )}
      {...props}
    />
  );
}
