import * as React from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { cva, type VariantProps } from "class-variance-authority";
import { APPLE_EASE, APPLE_PRESS_TAP } from "../../lib/motion";
import { cn } from "../../lib/utils";

const rippleButtonVariants = cva(
  "group relative inline-flex items-center justify-center gap-1.5 overflow-hidden whitespace-nowrap font-medium select-none cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400/80 dark:focus-visible:ring-white/60 focus-visible:ring-offset-1 focus-visible:ring-offset-transparent disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-40 transition-colors duration-150",
  {
    variants: {
      variant: {
        apple:
          "apple-cta-surface rounded-full bg-[#1d1d1f] text-white hover:bg-[#323236] dark:bg-white dark:text-[#09090b] dark:hover:bg-zinc-100",
        primary:
          "apple-cta-surface rounded-full bg-[#0071e3] dark:bg-[#0a84ff] text-white hover:bg-[#0077ed] dark:hover:bg-[#2393ff]",
        glass:
          "rounded-full bg-[var(--glass-pill-bg)] backdrop-blur-md text-[var(--text-primary)] border border-[var(--glass-border)] hover:border-[var(--glass-border-strong)] hover:bg-[var(--surface-hover)]",
        approve:
          "apple-cta-surface rounded-full bg-[#1d1d1f] text-white hover:bg-[#323236] dark:bg-white dark:text-[#09090b] dark:hover:bg-zinc-100",
        reject:
          "rounded-full bg-[var(--glass-pill-bg)] text-[var(--text-secondary)] border border-[var(--glass-border)] hover:text-rose-600 dark:hover:text-rose-400 hover:border-[var(--semantic-danger-border)]",
        danger:
          "rounded-full bg-rose-600 text-white hover:bg-rose-500",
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
    const timersRef = React.useRef<number[]>([]);

    React.useEffect(() => {
      return () => {
        for (const id of timersRef.current) {
          window.clearTimeout(id);
        }
        timersRef.current = [];
      };
    }, []);

    const handleClick = (e: React.MouseEvent<HTMLButtonElement>) => {
      if (!prefersReduced) {
        const rect = e.currentTarget.getBoundingClientRect();
        const maxDim = Math.max(rect.width, rect.height) * 2.1;
        const spec: RippleSpec = {
          id: nextId.current++,
          x: e.clientX - rect.left,
          y: e.clientY - rect.top,
          size: maxDim,
        };
        setRipples((prev) => [...prev.slice(-2), spec]);
        const timerId = window.setTimeout(() => {
          setRipples((prev) => prev.filter((r) => r.id !== spec.id));
          timersRef.current = timersRef.current.filter((t) => t !== timerId);
        }, 420);
        timersRef.current.push(timerId);
      }
      onClick?.(e);
    };

    return (
      <motion.button
        ref={ref}
        type={type}
        whileTap={prefersReduced ? undefined : APPLE_PRESS_TAP}
        transition={{ duration: 0.14, ease: APPLE_EASE }}
        onClick={handleClick}
        className={cn(rippleButtonVariants({ variant, size }), className)}
        {...props}
      >
        <AnimatePresence>
          {ripples.map((r) => (
            <motion.span
              key={r.id}
              aria-hidden="true"
              initial={{ opacity: 0.28, scale: 0 }}
              animate={{ opacity: 0, scale: 1 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.4, ease: APPLE_EASE }}
              style={{
                left: r.x - r.size / 2,
                top: r.y - r.size / 2,
                width: r.size,
                height: r.size,
              }}
              className="pointer-events-none absolute rounded-full bg-current opacity-20"
            />
          ))}
        </AnimatePresence>

        <span className="relative z-10 inline-flex items-center gap-1.5">{children}</span>
      </motion.button>
    );
  },
);
RippleButton.displayName = "RippleButton";
