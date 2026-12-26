import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "../../lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-lg text-sm font-medium transition-[transform,opacity,background-color,border-color,color] duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500/70 focus-visible:ring-offset-1 focus-visible:ring-offset-[var(--surface-canvas)] disabled:pointer-events-none disabled:opacity-50 cursor-pointer select-none active:scale-[0.98]",
  {
    variants: {
      variant: {
        default:
          "bg-[var(--surface-subtle)] text-[var(--text-primary)] border border-[var(--border-default)] hover:bg-[var(--surface-hover)] hover:border-[var(--border-strong)]",
        primary:
          "bg-blue-600 text-white border border-blue-500/80 shadow-sm shadow-blue-950/25 hover:bg-blue-500 dark:bg-blue-600 dark:hover:bg-blue-500",
        secondary:
          "bg-[var(--accent-blue-soft)] text-blue-600 dark:text-blue-400 border border-[var(--accent-blue-border)] hover:bg-blue-500/20",
        outline:
          "bg-transparent text-[var(--text-primary)] border border-[var(--border-default)] hover:bg-[var(--surface-subtle)] hover:border-[var(--border-strong)]",
        ghost:
          "bg-transparent text-[var(--text-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--text-primary)]",
        approve:
          "bg-emerald-600 text-white border border-emerald-500/80 shadow-sm shadow-emerald-950/25 hover:bg-emerald-500",
        reject:
          "bg-[var(--semantic-danger-soft)] text-red-600 dark:text-red-400 border border-[var(--semantic-danger-border)] hover:bg-red-500/20",
        destructive:
          "bg-red-600 text-white border border-red-500/80 shadow-sm hover:bg-red-500",
      },
      size: {
        sm: "h-8 px-3 text-xs rounded-md",
        md: "h-9 px-4 text-sm",
        lg: "h-10 px-5 text-sm",
        icon: "h-8 w-8 p-0",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "md",
    },
  },
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, type = "button", ...props }, ref) => {
    return (
      <button
        ref={ref}
        type={type}
        className={cn(buttonVariants({ variant, size, className }))}
        {...props}
      />
    );
  },
);
Button.displayName = "Button";
