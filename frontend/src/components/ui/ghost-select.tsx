import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { Check, ChevronDown } from "lucide-react";
import {
  computeFloatingCoords,
  isTriggerOutsideViewport,
  type FloatingCoords,
} from "../../lib/floating";
import { APPLE_POPOVER_TRANSITION } from "../../lib/motion";
import { cn } from "../../lib/utils";

export interface GhostSelectOption {
  value: string;
  label: string;
  sublabel?: string;
}

interface GhostSelectProps {
  value: string;
  options: GhostSelectOption[];
  onChange: (value: string) => void;
  ariaLabel: string;
  align?: "left" | "right";
  className?: string;
  triggerClassName?: string;
  mono?: boolean;
  disabled?: boolean;
}

const MIN_MENU_WIDTH = 184;
const MAX_MENU_HEIGHT = 296;

export function GhostSelect({
  value,
  options,
  onChange,
  ariaLabel,
  align = "right",
  className,
  triggerClassName,
  mono = false,
  disabled = false,
}: GhostSelectProps) {
  const prefersReduced = useReducedMotion();
  const [open, setOpen] = useState(false);
  const [coords, setCoords] = useState<FloatingCoords | null>(null);
  const [activeIndex, setActiveIndex] = useState<number>(() => {
    const idx = options.findIndex((o) => o.value === value);
    return idx >= 0 ? idx : 0;
  });

  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const optionRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const listboxId = useId();

  const estimatedHeight = Math.min(
    MAX_MENU_HEIGHT,
    Math.max(48, options.length * 46 + 10),
  );

  const updatePosition = useCallback(() => {
    const triggerEl = triggerRef.current;
    if (!triggerEl) return;
    const rect = triggerEl.getBoundingClientRect();
    if (isTriggerOutsideViewport(rect)) {
      setOpen(false);
      return;
    }
    const measuredWidth = menuRef.current?.offsetWidth || MIN_MENU_WIDTH;
    const measuredHeight = menuRef.current?.offsetHeight || estimatedHeight;
    setCoords(
      computeFloatingCoords({
        triggerRect: rect,
        menuWidth: measuredWidth,
        menuHeight: measuredHeight,
        align,
        gap: 8,
        viewportPadding: 8,
        maxMenuHeight: MAX_MENU_HEIGHT,
        minMenuWidth: MIN_MENU_WIDTH,
      }),
    );
  }, [align, estimatedHeight]);

  const closeMenu = useCallback((restoreFocus = false) => {
    setOpen(false);
    if (restoreFocus) {
      requestAnimationFrame(() => {
        triggerRef.current?.focus();
      });
    }
  }, []);

  const openMenu = useCallback(
    (initialIdx?: number) => {
      if (disabled || options.length === 0) return;
      const selectedIdx = options.findIndex((o) => o.value === value);
      const nextIdx =
        typeof initialIdx === "number"
          ? Math.max(0, Math.min(initialIdx, options.length - 1))
          : selectedIdx >= 0
            ? selectedIdx
            : 0;
      setActiveIndex(nextIdx);

      const triggerEl = triggerRef.current;
      if (triggerEl) {
        const rect = triggerEl.getBoundingClientRect();
        if (!isTriggerOutsideViewport(rect)) {
          setCoords(
            computeFloatingCoords({
              triggerRect: rect,
              menuWidth: MIN_MENU_WIDTH,
              menuHeight: estimatedHeight,
              align,
              gap: 8,
              viewportPadding: 8,
              maxMenuHeight: MAX_MENU_HEIGHT,
              minMenuWidth: MIN_MENU_WIDTH,
            }),
          );
        }
      }
      setOpen(true);
    },
    [align, disabled, estimatedHeight, options, value],
  );

  // Close automatically if disabled turns true
  useEffect(() => {
    if (disabled && open) {
      setOpen(false);
    }
  }, [disabled, open]);

  // Measure actual portal dimensions right after mount and track scroll/resize
  useLayoutEffect(() => {
    if (!open) return;
    updatePosition();
    const rafId = requestAnimationFrame(updatePosition);
    window.addEventListener("resize", updatePosition);
    window.addEventListener("scroll", updatePosition, true);
    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener("resize", updatePosition);
      window.removeEventListener("scroll", updatePosition, true);
    };
  }, [open, options.length, updatePosition]);

  // Keep activeIndex within bounds if options shrink dynamically
  useEffect(() => {
    if (options.length > 0 && activeIndex >= options.length) {
      setActiveIndex(options.length - 1);
    }
  }, [activeIndex, options.length]);

  // Scroll highlighted option into view when navigating via keyboard
  useEffect(() => {
    if (!open) return;
    optionRefs.current[activeIndex]?.scrollIntoView({ block: "nearest" });
  }, [activeIndex, open]);

  // Outside click and keyboard navigation while open
  useEffect(() => {
    if (!open) return;

    const handlePointerDown = (e: MouseEvent) => {
      const target = e.target as Node | null;
      if (!target) return;
      if (
        triggerRef.current?.contains(target) ||
        menuRef.current?.contains(target)
      ) {
        return;
      }
      closeMenu(false);
    };

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closeMenu(true);
        return;
      }
      if (options.length === 0) return;

      if (e.key === "ArrowDown") {
        e.preventDefault();
        setActiveIndex((prev) => (prev + 1) % options.length);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setActiveIndex((prev) => (prev - 1 + options.length) % options.length);
      } else if (e.key === "Home") {
        e.preventDefault();
        setActiveIndex(0);
      } else if (e.key === "End") {
        e.preventDefault();
        setActiveIndex(options.length - 1);
      } else if (e.key === "Enter" || e.key === " ") {
        const activeEl = document.activeElement;
        if (
          activeEl === triggerRef.current ||
          (activeEl && menuRef.current?.contains(activeEl))
        ) {
          e.preventDefault();
          const chosen = options[activeIndex];
          if (chosen) {
            onChange(chosen.value);
          }
          closeMenu(true);
        }
      } else if (e.key === "Tab") {
        closeMenu(false);
      }
    };

    document.addEventListener("mousedown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [activeIndex, closeMenu, onChange, open, options]);

  const handleTriggerKeyDown = (e: ReactKeyboardEvent<HTMLButtonElement>) => {
    if (disabled || open) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const selectedIdx = options.findIndex((o) => o.value === value);
      if (e.key === "ArrowDown") {
        openMenu(selectedIdx >= 0 ? selectedIdx : 0);
      } else {
        openMenu(selectedIdx >= 0 ? selectedIdx : options.length - 1);
      }
    }
  };

  const active = options.find((o) => o.value === value) ?? options[0];
  const activeOptionId =
    open && options[activeIndex] ? `${listboxId}-opt-${activeIndex}` : undefined;

  const portalMenu =
    typeof document !== "undefined"
      ? createPortal(
          <AnimatePresence>
            {open && coords && (
              <motion.div
                ref={menuRef}
                id={listboxId}
                role="listbox"
                aria-label={ariaLabel}
                aria-activedescendant={activeOptionId}
                data-ghost-select-menu="true"
                data-side={coords.side}
                initial={
                  prefersReduced
                    ? { opacity: 0 }
                    : {
                        opacity: 0,
                        y: coords.side === "bottom" ? -4 : 4,
                        scale: 0.97,
                      }
                }
                animate={{
                  opacity: 1,
                  y: 0,
                  scale: 1,
                  transition: prefersReduced
                    ? { duration: 0.1 }
                    : APPLE_POPOVER_TRANSITION.enter,
                }}
                exit={
                  prefersReduced
                    ? { opacity: 0, transition: { duration: 0.08 } }
                    : {
                        opacity: 0,
                        y: coords.side === "bottom" ? -3 : 3,
                        scale: 0.97,
                        transition: APPLE_POPOVER_TRANSITION.exit,
                      }
                }
                style={{
                  position: "fixed",
                  left: coords.left,
                  top: coords.top,
                  bottom: coords.bottom,
                  minWidth: coords.minWidth,
                  maxHeight: coords.maxHeight,
                  transformOrigin:
                    coords.side === "bottom"
                      ? align === "right"
                        ? "top right"
                        : "top left"
                      : align === "right"
                        ? "bottom right"
                        : "bottom left",
                }}
                className="liquid-popover fixed z-50 overflow-y-auto rounded-xl p-1"
              >
                {options.map((opt, idx) => {
                  const selected = opt.value === value;
                  const highlighted = idx === activeIndex;
                  return (
                    <button
                      key={opt.value}
                      ref={(el) => {
                        optionRefs.current[idx] = el;
                      }}
                      id={`${listboxId}-opt-${idx}`}
                      type="button"
                      role="option"
                      tabIndex={-1}
                      aria-selected={selected}
                      data-highlighted={highlighted ? "true" : undefined}
                      onMouseEnter={() => setActiveIndex(idx)}
                      onClick={() => {
                        onChange(opt.value);
                        closeMenu(true);
                      }}
                      className={cn(
                        "flex w-full items-center justify-between gap-3 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors cursor-pointer focus:outline-none",
                        selected
                          ? "bg-[var(--surface-hover)] text-[var(--text-primary)] font-medium"
                          : highlighted
                            ? "bg-[var(--glass-subtle-bg)] text-[var(--text-primary)]"
                            : "text-[var(--text-secondary)] hover:bg-[var(--glass-subtle-bg)] hover:text-[var(--text-primary)]",
                      )}
                    >
                      <div className="min-w-0">
                        <div className={cn("truncate", mono && "font-mono tabular-nums")}>
                          {opt.label}
                        </div>
                        {opt.sublabel && (
                          <div className="truncate text-[10.5px] text-[var(--text-muted)]">
                            {opt.sublabel}
                          </div>
                        )}
                      </div>
                      {selected && (
                        <Check className="h-3.5 w-3.5 shrink-0 text-[var(--text-primary)]" />
                      )}
                    </button>
                  );
                })}
              </motion.div>
            )}
          </AnimatePresence>,
          document.body,
        )
      : null;

  return (
    <div className={cn("inline-flex shrink-0", className)}>
      <button
        ref={triggerRef}
        type="button"
        disabled={disabled}
        aria-label={ariaLabel}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listboxId : undefined}
        aria-activedescendant={activeOptionId}
        onClick={() => {
          if (open) closeMenu(false);
          else openMenu();
        }}
        onKeyDown={handleTriggerKeyDown}
        className={cn(
          "inline-flex h-8 items-center gap-1 rounded-full px-2.5 text-xs text-[var(--text-secondary)] transition-colors hover:bg-[var(--surface-hover)] hover:text-[var(--text-primary)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60 disabled:pointer-events-none disabled:opacity-45",
          open && "bg-[var(--surface-hover)] text-[var(--text-primary)]",
          mono && "font-mono tabular-nums",
          triggerClassName,
        )}
      >
        <span className="max-w-[116px] truncate">{active?.label ?? value}</span>
        <ChevronDown
          className={cn(
            "h-3 w-3 shrink-0 opacity-60 transition-transform duration-150",
            open && "rotate-180",
          )}
        />
      </button>

      {portalMenu}
    </div>
  );
}
