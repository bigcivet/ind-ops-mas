import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import {
  AlertTriangle,
  Check,
  ChevronDown,
  Factory,
  Search,
  Trash2,
  X,
} from "lucide-react";
import {
  computeFloatingCoords,
  isTriggerOutsideViewport,
  type FloatingCoords,
} from "../../lib/floating";
import {
  filterLinesByQuery,
  shouldUseLineCombobox,
  sortLinesAlertFirst,
  type LineSummaryItem,
} from "../../lib/lineDeviceLayout";
import { APPLE_POPOVER_TRANSITION, APPLE_SPRING } from "../../lib/motion";
import { cn } from "../../lib/utils";

interface SmartLineSelectorProps {
  lines: LineSummaryItem[];
  value: string;
  onChange: (lineId: string) => void;
  totalDevices: number;
  totalOnline: number;
  totalAlerts: number;
  /**
   * "auto": <= 4 lines render single-line liquid-glass segmented pills; > 4 lines render compact "All" + searchable combobox
   * "combobox": always render single-line "All" + searchable combobox (used for AssetIngestView < lg mobile bar)
   */
  mode?: "auto" | "combobox";
  /** Unique layoutId prefix for the segmented pill motion spring */
  pillLayoutId?: string;
  /** Optional admin-only delete handler shown inside combobox rows */
  canDelete?: boolean;
  onRequestDeleteLine?: (line: LineSummaryItem) => void;
  /** Test/data hook prefix */
  testScope?: string;
  className?: string;
}

const MAX_POPOVER_HEIGHT = 340;
const MIN_POPOVER_WIDTH = 300;

export function SmartLineSelector({
  lines,
  value,
  onChange,
  totalDevices,
  totalOnline,
  totalAlerts,
  mode = "auto",
  pillLayoutId = "smart-line-filter-pill",
  canDelete = false,
  onRequestDeleteLine,
  testScope = "monitor",
  className,
}: SmartLineSelectorProps) {
  const prefersReduced = useReducedMotion();
  const useCombobox = mode === "combobox" || shouldUseLineCombobox(lines.length);

  const [open, setOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [coords, setCoords] = useState<FloatingCoords | null>(null);
  const [activeIndex, setActiveIndex] = useState<number>(0);

  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const optionRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const focusRafRef = useRef<number | null>(null);
  const listboxId = useId();

  // Sort alerting lines first for both combobox dropdown and predictable priority
  const sortedLines = useMemo(() => sortLinesAlertFirst(lines), [lines]);

  // For <= 4 segmented mode, keep stable lexicographical order so pills don't jump unexpectedly during live updates
  const segmentedLines = useMemo(
    () => [...lines].sort((a, b) => a.line_id.localeCompare(b.line_id)),
    [lines],
  );

  const filteredLines = useMemo(
    () => filterLinesByQuery(sortedLines, searchQuery),
    [sortedLines, searchQuery],
  );

  const selectedLine = useMemo(
    () => lines.find((line) => line.line_id === value) ?? null,
    [lines, value],
  );

  const totalAlertingLineCount = useMemo(
    () => lines.filter((l) => l.alert_count > 0 || l.fault_count > 0).length,
    [lines],
  );

  const showAllRow = !searchQuery.trim();
  const selectableValues = useMemo(() => {
    const items: string[] = [];
    if (showAllRow) items.push("all");
    for (const line of filteredLines) {
      items.push(line.line_id);
    }
    return items;
  }, [filteredLines, showAllRow]);

  useEffect(() => {
    return () => {
      if (focusRafRef.current !== null) {
        cancelAnimationFrame(focusRafRef.current);
        focusRafRef.current = null;
      }
    };
  }, []);

  const closePopover = useCallback((restoreFocus = false) => {
    setOpen(false);
    setSearchQuery("");
    setActiveIndex(0);
    if (focusRafRef.current !== null) {
      cancelAnimationFrame(focusRafRef.current);
      focusRafRef.current = null;
    }
    if (restoreFocus) {
      focusRafRef.current = requestAnimationFrame(() => {
        focusRafRef.current = null;
        triggerRef.current?.focus();
      });
    }
  }, []);

  // Automatically close popover if switching back to segmented mode
  useEffect(() => {
    if (!useCombobox && open) {
      closePopover(false);
    }
  }, [closePopover, open, useCombobox]);

  const updatePosition = useCallback(() => {
    const triggerEl = triggerRef.current;
    if (!triggerEl) return;
    const rect = triggerEl.getBoundingClientRect();
    if (isTriggerOutsideViewport(rect)) {
      closePopover(false);
      return;
    }
    const measuredWidth = Math.max(
      popoverRef.current?.offsetWidth || MIN_POPOVER_WIDTH,
      Math.ceil(rect.width),
    );
    const measuredHeight = popoverRef.current?.offsetHeight || 280;
    setCoords(
      computeFloatingCoords({
        triggerRect: rect,
        menuWidth: measuredWidth,
        menuHeight: measuredHeight,
        align: "left",
        gap: 8,
        viewportPadding: 10,
        maxMenuHeight: MAX_POPOVER_HEIGHT,
        minMenuWidth: MIN_POPOVER_WIDTH,
      }),
    );
  }, [closePopover]);

  const openPopover = useCallback(() => {
    setSearchQuery("");
    const currentIdx = sortedLines.findIndex((l) => l.line_id === value);
    setActiveIndex(currentIdx >= 0 ? currentIdx + 1 : 0);

    const triggerEl = triggerRef.current;
    if (triggerEl) {
      const rect = triggerEl.getBoundingClientRect();
      if (!isTriggerOutsideViewport(rect)) {
        setCoords(
          computeFloatingCoords({
            triggerRect: rect,
            menuWidth: Math.max(MIN_POPOVER_WIDTH, Math.ceil(rect.width)),
            menuHeight: 280,
            align: "left",
            gap: 8,
            viewportPadding: 10,
            maxMenuHeight: MAX_POPOVER_HEIGHT,
            minMenuWidth: MIN_POPOVER_WIDTH,
          }),
        );
      }
    }
    setOpen(true);
  }, [sortedLines, value]);

  // Bind window resize/scroll listeners and focus search input only on open
  useLayoutEffect(() => {
    if (!open) return;
    updatePosition();
    const rafId = requestAnimationFrame(() => {
      updatePosition();
      searchInputRef.current?.focus();
    });
    const handleScroll = (event: Event) => {
      if (event.target instanceof Node && popoverRef.current?.contains(event.target)) {
        return;
      }
      updatePosition();
    };
    window.addEventListener("resize", updatePosition);
    window.addEventListener("scroll", handleScroll, true);
    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener("resize", updatePosition);
      window.removeEventListener("scroll", handleScroll, true);
    };
  }, [open, updatePosition]);

  // Lightweight position refresh when filtered option count changes (no listener rebind or focus steal)
  useLayoutEffect(() => {
    if (!open) return;
    updatePosition();
  }, [open, filteredLines.length, updatePosition]);

  // Keep activeIndex in bounds when search filters options
  useEffect(() => {
    if (selectableValues.length === 0) {
      setActiveIndex(0);
    } else if (activeIndex >= selectableValues.length) {
      setActiveIndex(0);
    }
  }, [activeIndex, selectableValues.length]);

  useEffect(() => {
    if (!open) return;
    optionRefs.current[activeIndex]?.scrollIntoView({ block: "nearest" });
  }, [activeIndex, open]);

  // Outside pointer interaction and Escape key handling
  useEffect(() => {
    if (!open) return;
    const handlePointerDown = (e: PointerEvent) => {
      const target = e.target as Node | null;
      if (!target) return;
      if (
        triggerRef.current?.contains(target) ||
        popoverRef.current?.contains(target)
      ) {
        return;
      }
      closePopover(false);
    };

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closePopover(true);
      }
    };

    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [closePopover, open]);

  const handleSearchKeyDown = (e: ReactKeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (selectableValues.length > 0) {
        setActiveIndex((prev) => (prev + 1) % selectableValues.length);
      }
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      if (selectableValues.length > 0) {
        setActiveIndex(
          (prev) => (prev - 1 + selectableValues.length) % selectableValues.length,
        );
      }
    } else if (e.key === "Enter") {
      if (selectableValues.length > 0) {
        e.preventDefault();
        const chosen = selectableValues[activeIndex] ?? selectableValues[0];
        if (chosen) {
          onChange(chosen);
          closePopover(true);
        }
      }
    }
  };

  // Mode A: <= 4 lines -> Single-line Liquid Glass segmented pills (strictly no-wrap)
  if (!useCombobox) {
    return (
      <div
        data-line-selector-mode="segmented"
        data-line-selector-scope={testScope}
        className={cn("min-w-0 max-w-full", className)}
      >
        <div
          role="tablist"
          aria-label="产线筛选"
          className="inline-flex max-w-full flex-nowrap items-center gap-0.5 overflow-x-auto no-scrollbar rounded-full bg-[var(--glass-pill-bg)] p-0.5"
        >
          <button
            type="button"
            role="tab"
            aria-selected={value === "all"}
            data-monitor-line-tab="all"
            onClick={() => onChange("all")}
            className={cn(
              "relative shrink-0 whitespace-nowrap rounded-full px-2.5 py-1 text-[11px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
              value === "all"
                ? "text-[var(--text-primary)]"
                : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
            )}
          >
            {value === "all" && (
              <motion.span
                layoutId={pillLayoutId}
                transition={APPLE_SPRING}
                aria-hidden="true"
                className="liquid-pill-active pointer-events-none absolute inset-0 rounded-full"
              />
            )}
            <span className="relative z-10">全部</span>
          </button>

          {segmentedLines.map((line) => {
            const active = value === line.line_id;
            const hasAlert = line.alert_count > 0 || line.fault_count > 0;
            return (
              <button
                key={line.line_id}
                type="button"
                role="tab"
                aria-selected={active}
                title={`${line.name}（${line.device_count} 台设备${hasAlert ? ` · ${line.alert_count || line.fault_count} 告警` : ""}）`}
                data-monitor-line-tab={line.line_id}
                onClick={() => onChange(line.line_id)}
                className={cn(
                  "relative inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2.5 py-1 font-mono text-[11px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                  active
                    ? "text-[var(--text-primary)]"
                    : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                )}
              >
                {active && (
                  <motion.span
                    layoutId={pillLayoutId}
                    transition={APPLE_SPRING}
                    aria-hidden="true"
                    className="liquid-pill-active pointer-events-none absolute inset-0 rounded-full"
                  />
                )}
                <span className="relative z-10">{line.line_id}</span>
                {hasAlert && (
                  <span
                    aria-hidden="true"
                    className="relative z-10 h-1.5 w-1.5 rounded-full bg-amber-500 dark:bg-amber-400"
                  />
                )}
              </button>
            );
          })}
        </div>
      </div>
    );
  }

  // Mode B: > 4 lines (or forced combobox on narrow screens) -> Single-line "All" + Searchable Combobox
  const selectedAlertCount = selectedLine
    ? Math.max(selectedLine.alert_count, selectedLine.fault_count)
    : 0;
  const activeOptionId =
    open && selectableValues[activeIndex] !== undefined
      ? `${listboxId}-opt-${activeIndex}`
      : undefined;

  return (
    <div
      data-line-selector-mode="combobox"
      data-line-selector-scope={testScope}
      className={cn("flex w-full min-w-0 flex-nowrap items-center gap-1.5", className)}
    >
      {/* Quick "All" Pill */}
      <button
        type="button"
        aria-pressed={value === "all"}
        data-monitor-line-tab="all"
        data-line-all-btn="true"
        onClick={() => {
          onChange("all");
          if (open) closePopover(false);
        }}
        className={cn(
          "inline-flex h-8 shrink-0 items-center gap-1 whitespace-nowrap rounded-full border px-2.5 text-[11.5px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
          value === "all"
            ? "liquid-pill-active border-[var(--glass-border-strong)] text-[var(--text-primary)]"
            : "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-muted)] hover:border-[var(--glass-border-strong)] hover:text-[var(--text-primary)]",
        )}
      >
        <span>全部</span>
        <span className="font-mono text-[10.5px] tabular-nums opacity-75">
          {totalDevices}
        </span>
      </button>

      {/* Searchable Combobox Trigger + Optional 1-Click Clear */}
      <div className="relative flex min-w-0 flex-1 items-center">
        <button
          ref={triggerRef}
          type="button"
          role="combobox"
          aria-label="选择产线"
          aria-haspopup="listbox"
          aria-expanded={open}
          aria-controls={open ? listboxId : undefined}
          aria-activedescendant={activeOptionId}
          data-line-combobox-trigger="true"
          onClick={() => {
            if (open) closePopover(false);
            else openPopover();
          }}
          className={cn(
            "flex h-8 w-full min-w-0 items-center justify-between gap-2 rounded-full border px-3 text-left text-xs transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
            selectedLine
              ? "border-[var(--glass-border-strong)] bg-[var(--glass-pill-active)] text-[var(--text-primary)] pr-8"
              : "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-secondary)] hover:border-[var(--glass-border-strong)] hover:text-[var(--text-primary)]",
            open && "border-[var(--glass-border-strong)] text-[var(--text-primary)]",
          )}
        >
          <span className="flex min-w-0 flex-1 items-center gap-1.5">
            <Factory className="h-3.5 w-3.5 shrink-0 text-[var(--text-muted)]" />
            {selectedLine ? (
              <span className="truncate font-medium text-[var(--text-primary)]">
                {selectedLine.name}
              </span>
            ) : (
              <span className="truncate text-[var(--text-muted)]">
                选择产线 ({lines.length})
              </span>
            )}
          </span>

          <span className="flex shrink-0 items-center gap-1.5">
            {selectedLine ? (
              <>
                <span className="font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                  {selectedLine.device_count}台
                </span>
                {selectedAlertCount > 0 && (
                  <span
                    data-line-trigger-alert-badge="true"
                    className="inline-flex items-center gap-0.5 rounded-full bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-medium tabular-nums text-amber-700 dark:text-amber-300"
                  >
                    <AlertTriangle className="h-2.5 w-2.5" />
                    <span>{selectedAlertCount}</span>
                  </span>
                )}
              </>
            ) : (
              totalAlertingLineCount > 0 && (
                <span
                  title={`${totalAlertingLineCount} 条产线存在告警`}
                  data-line-trigger-alert-badge="true"
                  className="inline-flex items-center gap-1 rounded-full bg-amber-500/14 px-1.5 py-0.5 font-mono text-[10px] font-medium tabular-nums text-amber-700 dark:text-amber-300"
                >
                  <span className="h-1.5 w-1.5 rounded-full bg-amber-500 dark:bg-amber-400" />
                  <span>{totalAlerts > 0 ? totalAlerts : totalAlertingLineCount}</span>
                </span>
              )
            )}
            <ChevronDown
              className={cn(
                "h-3.5 w-3.5 shrink-0 text-[var(--text-muted)] transition-transform duration-150",
                open && "rotate-180",
              )}
            />
          </span>
        </button>

        {selectedLine && (
          <button
            type="button"
            aria-label="清除产线筛选回到全部"
            title="回到全部产线"
            data-line-combobox-clear="true"
            onClick={(e) => {
              e.stopPropagation();
              onChange("all");
              if (open) closePopover(false);
            }}
            className="absolute right-1.5 flex h-5 w-5 items-center justify-center rounded-full text-[var(--text-muted)] transition-colors hover:bg-[var(--surface-hover)] hover:text-[var(--text-primary)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
          >
            <X className="h-3 w-3" />
          </button>
        )}
      </div>

      {/* Portal Dropdown Popover (immune to parent overflow clipping) */}
      {typeof document !== "undefined" &&
        createPortal(
          <AnimatePresence>
            {open && coords && (
              <motion.div
                ref={popoverRef}
                data-line-combobox-popover="true"
                data-line-selector-scope={testScope}
                initial={
                  prefersReduced
                    ? { opacity: 0 }
                    : {
                        opacity: 0,
                        y: coords.side === "bottom" ? -4 : 4,
                        scale: 0.98,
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
                        scale: 0.98,
                        transition: APPLE_POPOVER_TRANSITION.exit,
                      }
                }
                style={{
                  position: "fixed",
                  left: coords.left,
                  top: coords.top,
                  bottom: coords.bottom,
                  width: coords.minWidth,
                  maxWidth: "calc(100vw - 20px)",
                  maxHeight: coords.maxHeight,
                  transformOrigin: coords.side === "bottom" ? "top left" : "bottom left",
                }}
                className="liquid-popover fixed z-50 flex flex-col overflow-hidden rounded-2xl p-2"
              >
                {/* Fuzzy Search Input */}
                <div className="relative shrink-0 pb-2">
                  <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-[var(--text-muted)]" />
                  <input
                    ref={searchInputRef}
                    type="text"
                    role="combobox"
                    aria-expanded={open}
                    aria-autocomplete="list"
                    aria-controls={listboxId}
                    aria-activedescendant={activeOptionId}
                    value={searchQuery}
                    onChange={(e) => {
                      setSearchQuery(e.target.value);
                      setActiveIndex(0);
                    }}
                    onKeyDown={handleSearchKeyDown}
                    placeholder="搜索产线名称或 ID…"
                    aria-label="搜索产线名称或 ID"
                    data-line-combobox-search="true"
                    className="h-8 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] pl-8 pr-7 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                  />
                  {searchQuery && (
                    <button
                      type="button"
                      aria-label="清空产线搜索"
                      onClick={() => {
                        setSearchQuery("");
                        searchInputRef.current?.focus();
                      }}
                      className="absolute right-2 top-2 flex h-4 w-4 items-center justify-center rounded-full text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  )}
                </div>

                {/* Scrollable Line Options */}
                <div
                  id={listboxId}
                  role="listbox"
                  aria-label="产线列表"
                  className="min-h-0 flex-1 space-y-0.5 overflow-y-auto pr-0.5"
                >
                  {showAllRow && (
                    <button
                      ref={(el) => {
                        optionRefs.current[0] = el;
                      }}
                      id={`${listboxId}-opt-0`}
                      type="button"
                      role="option"
                      aria-selected={value === "all"}
                      data-line-option="all"
                      onMouseEnter={() => setActiveIndex(0)}
                      onClick={() => {
                        onChange("all");
                        closePopover(true);
                      }}
                      className={cn(
                        "flex w-full items-center justify-between gap-2 rounded-xl px-2.5 py-2 text-left text-xs transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                        value === "all"
                          ? "bg-[var(--surface-hover)] text-[var(--text-primary)]"
                          : activeIndex === 0
                            ? "bg-[var(--glass-subtle-bg)] text-[var(--text-primary)]"
                            : "text-[var(--text-secondary)] hover:bg-[var(--glass-subtle-bg)] hover:text-[var(--text-primary)]",
                      )}
                    >
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5 font-medium text-[var(--text-primary)]">
                          <span>全部产线</span>
                          <span className="font-mono text-[10.5px] font-normal tabular-nums text-[var(--text-muted)]">
                            {lines.length} 条
                          </span>
                        </div>
                        <div className="mt-0.5 flex items-center gap-2 font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                          <span>设备 {totalDevices}</span>
                          <span className="text-emerald-600 dark:text-emerald-400">
                            在线 {totalOnline}
                          </span>
                          {totalAlerts > 0 && (
                            <span className="text-amber-600 dark:text-amber-400">
                              告警 {totalAlerts}
                            </span>
                          )}
                        </div>
                      </div>
                      {value === "all" && (
                        <Check className="h-3.5 w-3.5 shrink-0 text-[var(--text-primary)]" />
                      )}
                    </button>
                  )}

                  {filteredLines.length === 0 ? (
                    <div className="py-6 text-center text-xs text-[var(--text-muted)]">
                      未找到匹配「{searchQuery}」的产线
                    </div>
                  ) : (
                    filteredLines.map((line, idx) => {
                      const optionIndex = showAllRow ? idx + 1 : idx;
                      const isSelected = value === line.line_id;
                      const isHighlighted = activeIndex === optionIndex;
                      const alertBadgeCount = Math.max(line.alert_count, line.fault_count);
                      const hasAlert = alertBadgeCount > 0;

                      return (
                        <div
                          key={line.line_id}
                          className="group flex items-center gap-1"
                        >
                          <button
                            ref={(el) => {
                              optionRefs.current[optionIndex] = el;
                            }}
                            id={`${listboxId}-opt-${optionIndex}`}
                            type="button"
                            role="option"
                            aria-selected={isSelected}
                            data-line-option={line.line_id}
                            data-line-has-alert={hasAlert ? "true" : "false"}
                            onMouseEnter={() => setActiveIndex(optionIndex)}
                            onClick={() => {
                              onChange(line.line_id);
                              closePopover(true);
                            }}
                            className={cn(
                              "flex min-w-0 flex-1 items-center justify-between gap-2 rounded-xl px-2.5 py-2 text-left text-xs transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                              isSelected
                                ? "bg-[var(--surface-hover)] text-[var(--text-primary)]"
                                : isHighlighted
                                  ? "bg-[var(--glass-subtle-bg)] text-[var(--text-primary)]"
                                  : "text-[var(--text-secondary)] hover:bg-[var(--glass-subtle-bg)] hover:text-[var(--text-primary)]",
                            )}
                          >
                            <div className="min-w-0 flex-1">
                              <div className="flex items-center gap-1.5">
                                {hasAlert && (
                                  <span
                                    aria-hidden="true"
                                    className="h-1.5 w-1.5 shrink-0 rounded-full bg-amber-500 dark:bg-amber-400"
                                  />
                                )}
                                <span className="truncate font-medium text-[var(--text-primary)]">
                                  {line.name}
                                </span>
                                <span className="shrink-0 font-mono text-[10.5px] text-[var(--text-muted)]">
                                  {line.line_id}
                                </span>
                              </div>
                              <div className="mt-0.5 flex flex-wrap items-center gap-2 font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                                <span>设备 {line.device_count}</span>
                                <span className="text-emerald-600 dark:text-emerald-400">
                                  在线 {line.online_count}
                                </span>
                                <span
                                  className={cn(
                                    hasAlert
                                      ? "font-medium text-amber-600 dark:text-amber-400"
                                      : "text-[var(--text-muted)]",
                                  )}
                                >
                                  告警 {line.alert_count}
                                </span>
                              </div>
                            </div>

                            {isSelected && (
                              <Check className="h-3.5 w-3.5 shrink-0 text-[var(--text-primary)]" />
                            )}
                          </button>

                          {canDelete && onRequestDeleteLine && (
                            <button
                              type="button"
                              aria-label={`删除产线 ${line.line_id}`}
                              data-line-option-delete={line.line_id}
                              onClick={(e) => {
                                e.stopPropagation();
                                closePopover(false);
                                onRequestDeleteLine(line);
                              }}
                              className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-[var(--text-muted)] transition-colors hover:bg-rose-500/10 hover:text-rose-500 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>
              </motion.div>
            )}
          </AnimatePresence>,
          document.body,
        )}
    </div>
  );
}
