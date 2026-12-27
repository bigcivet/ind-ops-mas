import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "../../lib/utils";

const rippleButtonVariants = cva(
  "group relative inline-flex items-center justify-center gap-1.5 whitespace-nowrap font-medium select-none cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60 focus-visible:ring-offset-1 focus-visible:ring-offset-[var(--bg)] disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-45 transition-colors duration-150",
  {
    variants: {
      variant: {
        apple:
          "rounded-full bg-[var(--accent)] text-[#fffdf9] hover:bg-[var(--accent-hover)]",
        primary:
          "rounded-full bg-[var(--accent)] text-[#fffdf9] hover:bg-[var(--accent-hover)]",
        glass:
          "rounded-full bg-transparent text-[var(--text)] border border-[var(--border)] hover:border-[var(--border-strong)] hover:bg-[var(--surface-hover)]",
        approve:
          "rounded-full bg-[var(--accent)] text-[#fffdf9] hover:bg-[var(--accent-hover)]",
        reject:
          "rounded-full bg-transparent text-[var(--text-secondary)] border border-[var(--border)] hover:text-[var(--fault)] hover:border-[var(--fault-border)]",
        danger:
          "rounded-full bg-[var(--fault)] text-[#fffdf9] hover:opacity-90",
        ghost:
          "rounded-full bg-transparent text-[var(--text-secondary)] hover:bg-[var(--surface-hover)] hover:text-[var(--text)]",
      },
      size: {
        xs: "h-7 px-3 text-[12px]",
        sm: "h-8 px-4 text-[13px]",
        md: "h-9 px-4 text-[13px]",
        lg: "h-10 px-5 text-sm",
        icon: "h-8 w-8 p-0",
      },
    },
    defaultVariants: {
      variant: "glass",
      size: "md",
    },
  },
);

export interface RippleButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof rippleButtonVariants> {}

export const RippleButton = React.forwardRef<HTMLButtonElement, RippleButtonProps>(
  ({ className, variant, size, type = "button", children, ...props }, ref) => {
    return (
      <button
        ref={ref}
        type={type}
        className={cn(rippleButtonVariants({ variant, size }), className)}
        {...props}
      >
        <span className="relative z-10 inline-flex items-center gap-1.5">{children}</span>
      </button>
    );
  },
);
RippleButton.displayName = "RippleButton";
