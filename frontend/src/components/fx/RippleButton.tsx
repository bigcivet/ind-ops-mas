import * as React from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "../../lib/utils";

const rippleButtonVariants = cva(
  "group relative inline-flex items-center justify-center gap-1.5 overflow-hidden whitespace-nowrap font-medium select-none cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500/80 focus-visible:ring-offset-1 focus-visible:ring-offset-transparent disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-45 transition-colors duration-150",
  {
    variants: {
      variant: {
        primary:
          "rounded-lg bg-[#0071e3] dark:bg-[#0a84ff] text-white border border-white/15 shadow-[inset_0_1px_0_rgba(255,255,255,0.22),0_4px_14px_-4px_rgba(0,113,227,0.45)] hover:bg-[#0077ed] dark:hover:bg-[#2393ff]",
        glass:
          "rounded-lg bg-[var(--glass-pill-bg)] backdrop-blur-md text-[var(--text-primary)] border border-[var(--glass-border)] hover:border-[var(--glass-border-strong)] hover:bg-black/[0.04] dark:hover:bg-white/[0.09]",
        approve:
          "rounded-lg bg-emerald-600 text-white border border-white/15 shadow-[inset_0_1px_0_rgba(255,255,255,0.2)] hover:bg-emerald-500",
        reject:
          "rounded-lg bg-[var(--semantic-danger-soft)] text-rose-700 dark:text-rose-300 border border-[var(--semantic-danger-border)] hover:bg-rose-500/20",
        danger:
          "rounded-lg bg-rose-600 text-white border border-white/15 hover:bg-rose-500",
        ghost:
          "rounded-lg bg-transparent text-[var(--text-secondary)] hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)]",
      },
      size: {
        xs: "h-7 px-2.5 text-[11px]",
        sm: "h-8 px-3 text-xs",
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
        whileTap={prefersReduced ? undefined : { scale: 0.97 }}
        transition={{ duration: 0.14, ease: [0.22, 1, 0.36, 1] }}
        onClick={handleClick}
        className={cn(rippleButtonVariants({ variant, size }), className)}
        {...props}
      >
        <AnimatePresence>
          {ripples.map((r) => (
            <motion.span
              key={r.id}
              aria-hidden="true"
              initial={{ opacity: 0.32, scale: 0 }}
              animate={{ opacity: 0, scale: 1 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.4, ease: [0.22, 1, 0.36, 1] }}
              style={{
                left: r.x - r.size / 2,
                top: r.y - r.size / 2,
                width: r.size,
                height: r.size,
              }}
              className="pointer-events-none absolute rounded-full bg-white/35"
            />
          ))}
        </AnimatePresence>

        <span className="relative z-10 inline-flex items-center gap-1.5">{children}</span>
      </motion.button>
    );
  },
);
RippleButton.displayName = "RippleButton";
