import type { Transition } from "motion/react";

/**
 * Apple WWDC / macOS / VisionOS / Emil Kowalski restrained physical motion constants.
 * All transitions target GPU-composited properties only (transform, opacity).
 */
export const APPLE_EASE = [0.22, 1, 0.36, 1] as const;
export const APPLE_EASE_EXIT = [0.32, 0, 0.67, 0] as const;

export const APPLE_SPRING = {
  type: "spring",
  stiffness: 460,
  damping: 34,
  mass: 0.68,
} as const satisfies Transition;

export const APPLE_SPRING_GENTLE = {
  type: "spring",
  stiffness: 340,
  damping: 30,
  mass: 0.78,
} as const satisfies Transition;

export const APPLE_PRESS_TAP = {
  scale: 0.975,
} as const;

export const APPLE_VIEW_TRANSITION = {
  enter: {
    duration: 0.18,
    ease: APPLE_EASE,
  },
  exit: {
    duration: 0.1,
    ease: APPLE_EASE_EXIT,
  },
} as const;

export const APPLE_POPOVER_TRANSITION = {
  enter: {
    duration: 0.15,
    ease: APPLE_EASE,
  },
  exit: {
    duration: 0.1,
    ease: APPLE_EASE_EXIT,
  },
} as const;

/**
 * Computes a short, crisp staggered entrance delay capped so long lists
 * finish well within 0.25s total.
 */
export function appleStaggerDelay(index: number, stepSeconds = 0.02, maxItems = 6): number {
  const clamped = Math.max(0, Math.min(index, maxItems));
  return clamped * stepSeconds;
}
