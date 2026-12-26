import * as React from "react";
import { useReducedMotion } from "motion/react";
import { cn } from "../../lib/utils";

/**
 * Zero-rerender pointer tracking for Apple-grade specular surface & 1px anodized rim refraction.
 * Writes --spot-x / --spot-y / --spot-opacity directly to the DOM element style.
 */
export function useAppleSpotlight<T extends HTMLElement>() {
  const prefersReduced = useReducedMotion();
  const rafRef = React.useRef<number | null>(null);
  const pendingRef = React.useRef<{ el: T; x: number; y: number } | null>(null);
  const rectCacheRef = React.useRef<{ el: T; left: number; top: number; ts: number } | null>(
    null,
  );

  React.useEffect(() => {
    const invalidateCache = () => {
      rectCacheRef.current = null;
    };
    window.addEventListener("scroll", invalidateCache, { passive: true, capture: true });
    window.addEventListener("resize", invalidateCache, { passive: true });
    return () => {
      window.removeEventListener("scroll", invalidateCache, true);
      window.removeEventListener("resize", invalidateCache);
      if (rafRef.current !== null) {
        window.cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      pendingRef.current = null;
      rectCacheRef.current = null;
    };
  }, []);

  const handlePointerMove = React.useCallback(
    (e: React.PointerEvent<T>) => {
      if (prefersReduced || e.pointerType === "touch") return;
      const el = e.currentTarget;
      const now = e.timeStamp;
      let cache = rectCacheRef.current;
      // Refresh bounding rect only on target change, scroll/resize invalidation, or >250ms staleness
      if (!cache || cache.el !== el || now - cache.ts > 250) {
        const rect = el.getBoundingClientRect();
        cache = { el, left: rect.left, top: rect.top, ts: now };
        rectCacheRef.current = cache;
      }
      pendingRef.current = {
        el,
        x: e.clientX - cache.left,
        y: e.clientY - cache.top,
      };
      if (rafRef.current === null) {
        rafRef.current = window.requestAnimationFrame(() => {
          rafRef.current = null;
          const next = pendingRef.current;
          if (!next || !next.el.isConnected) return;
          next.el.style.setProperty("--spot-x", `${next.x.toFixed(1)}px`);
          next.el.style.setProperty("--spot-y", `${next.y.toFixed(1)}px`);
          next.el.style.setProperty("--spot-opacity", "1");
        });
      }
    },
    [prefersReduced],
  );

  const handlePointerLeave = React.useCallback((e: React.PointerEvent<T>) => {
    if (rectCacheRef.current?.el === e.currentTarget) {
      rectCacheRef.current = null;
    }
    if (pendingRef.current?.el === e.currentTarget) {
      if (rafRef.current !== null) {
        window.cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      pendingRef.current = null;
    }
    e.currentTarget.style.setProperty("--spot-opacity", "0");
  }, []);

  return {
    onPointerMove: handlePointerMove,
    onPointerLeave: handlePointerLeave,
  };
}

export interface AppleSurfaceProps extends React.HTMLAttributes<HTMLDivElement> {
  as?: "div" | "section" | "article";
  /** Disable specular rim/surface tracking when needed (e.g., disabled cards). */
  spotlight?: boolean;
}

export const AppleSurface = React.forwardRef<HTMLDivElement, AppleSurfaceProps>(
  (
    {
      as = "div",
      spotlight = true,
      className,
      onPointerMove,
      onPointerLeave,
      children,
      ...props
    },
    ref,
  ) => {
    const { onPointerMove: spotMove, onPointerLeave: spotLeave } =
      useAppleSpotlight<HTMLDivElement>();

    const mergedPointerMove = React.useCallback(
      (e: React.PointerEvent<HTMLDivElement>) => {
        if (spotlight) spotMove(e);
        onPointerMove?.(e);
      },
      [onPointerMove, spotMove, spotlight],
    );

    const mergedPointerLeave = React.useCallback(
      (e: React.PointerEvent<HTMLDivElement>) => {
        if (spotlight) spotLeave(e);
        onPointerLeave?.(e);
      },
      [onPointerLeave, spotLeave, spotlight],
    );

    const Tag = as;

    return (
      <Tag
        ref={ref}
        data-apple-surface="true"
        onPointerMove={mergedPointerMove}
        onPointerLeave={mergedPointerLeave}
        className={cn(spotlight && "apple-surface", className)}
        {...props}
      >
        {children}
      </Tag>
    );
  },
);
AppleSurface.displayName = "AppleSurface";
