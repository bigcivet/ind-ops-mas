import * as React from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "../../lib/utils";

const rippleButtonVariants = cva(
  "group relative inline-flex items-center justify-center gap-2 overflow-hidden whitespace-nowrap font-medium select-none cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-400/75 focus-visible:ring-offset-1 focus-visible:ring-offset-transparent disabled:pointer-events-none disabled:opacity-45 transition-all duration-200",
  {
    variants: {
      variant: {
        primary:
          "rounded-full bg-gradient-to-b from-sky-500 to-blue-600 text-white border border-sky-300/40 shadow-[inset_0_1px_0.5px_rgba(255,255,255,0.45),0_10px_24px_-8px_rgba(37,99,235,0.65)] hover:from-sky-400 hover:to-blue-500",
        glass:
          "rounded-full bg-[var(--glass-pill-bg)] backdrop-blur-xl text-[var(--text-primary)] border border-[var(--glass-border)] shadow-[inset_0_1px_0.5px_rgba(255,255,255,0.28)] hover:border-[var(--glass-border-strong)] hover:bg-white/[0.12] dark:hover:bg-white/[0.11]",
        approve:
          "rounded-full bg-gradient-to-b from-emerald-400 to-emerald-600 text-white border border-emerald-200/45 shadow-[inset_0_1px_0.5px_rgba(255,255,255,0.45),0_10px_24px_-8px_rgba(16,185,129,0.58)] hover:from-emerald-400 hover:to-emerald-500",
        reject:
          "rounded-full bg-[var(--semantic-danger-soft)] backdrop-blur-xl text-rose-600 dark:text-rose-300 border border-[var(--semantic-danger-border)] hover:bg-rose-500/25",
        danger:
          "rounded-full bg-gradient-to-b from-rose-500 to-red-600 text-white border border-rose-300/40 shadow-[inset_0_1px_0.5px_rgba(255,255,255,0.4),0_10px_24px_-8px_rgba(225,29,72,0.55)] hover:from-rose-400 hover:to-red-500",
        ghost:
          "rounded-full bg-transparent text-[var(--text-secondary)] hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)]",
      },
      size: {
        xs: "h-7 px-3 text-[11px]",
        sm: "h-8 px-3.5 text-xs",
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

interface RippleSpec {
  id: number;
  x: number;
  y: number;
  size: number;
}

export interface RippleButtonProps
  extends Omit<
      React.ButtonHTMLAttributes<HTMLButtonElement>,
      "onAnimationStart" | "onDrag" | "onDragStart" | "onDragEnd"
    >,
    VariantProps<typeof rippleButtonVariants> {}

export const RippleButton = React.forwardRef<HTMLButtonElement, RippleButtonProps>(
  ({ className, variant, size, type = "button", children, onClick, ...props }, ref) => {
    const prefersReduced = useReducedMotion();
    const [ripples, setRipples] = React.useState<RippleSpec[]>([]);
    const nextId = React.useRef(1);

    const handleClick = (e: React.MouseEvent<HTMLButtonElement>) => {
      if (!prefersReduced) {
        const rect = e.currentTarget.getBoundingClientRect();
        const maxDim = Math.max(rect.width, rect.height) * 2.2;
        const spec: RippleSpec = {
          id: nextId.current++,
          x: e.clientX - rect.left,
          y: e.clientY - rect.top,
          size: maxDim,
        };
        setRipples((prev) => [...prev.slice(-3), spec]);
        window.setTimeout(() => {
          setRipples((prev) => prev.filter((r) => r.id !== spec.id));
        }, 560);
      }
      onClick?.(e);
    };

    return (
      <motion.button
        ref={ref}
        type={type}
        whileTap={prefersReduced ? undefined : { scale: 0.96 }}
        transition={{ type: "spring", stiffness: 460, damping: 24 }}
        onClick={handleClick}
        className={cn(rippleButtonVariants({ variant, size }), className)}
        {...props}
      >
        {/* Hover specular light sweep */}
        <span
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 -translate-x-full bg-gradient-to-r from-transparent via-white/25 to-transparent transition-transform duration-700 ease-out group-hover:translate-x-full"
        />

        {/* Click-origin liquid ripples */}
        <AnimatePresence>
          {ripples.map((r) => (
            <motion.span
              key={r.id}
              aria-hidden="true"
              initial={{ opacity: 0.45, scale: 0 }}
              animate={{ opacity: 0, scale: 1 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.52, ease: [0.22, 1, 0.36, 1] }}
              style={{
                left: r.x - r.size / 2,
                top: r.y - r.size / 2,
                width: r.size,
                height: r.size,
              }}
              className="pointer-events-none absolute rounded-full bg-white/40"
            />
          ))}
        </AnimatePresence>

        <span className="relative z-10 inline-flex items-center gap-1.5">{children}</span>
      </motion.button>
    );
  },
);
RippleButton.displayName = "RippleButton";
