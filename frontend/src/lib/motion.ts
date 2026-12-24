import type { Transition } from "motion/react";

/**
 * Apple WWDC / macOS / VisionOS / Emil Kowalski restrained physical motion constants.
 * All transitions target GPU-composited properties only (transform, opacity, light filter).
 */
export const APPLE_EASE = [0.22, 1, 0.36, 1] as const;
export const APPLE_EASE_EXIT = [0.32, 0, 0.67, 0] as const;

export const APPLE_SPRING = {
  type: "spring",
  stiffness: 420,
  damping: 32,
  mass: 0.72,
} as const satisfies Transition;

export const APPLE_SPRING_GENTLE = {
  type: "spring",
  stiffness: 300,
  damping: 28,
  mass: 0.85,
} as const satisfies Transition;

export const APPLE_PRESS_TAP = {
  scale: 0.975,
} as const;

export const APPLE_VIEW_TRANSITION = {
  enter: {
    duration: 0.24,
    ease: APPLE_EASE,
  },
  exit: {
    duration: 0.13,
    ease: APPLE_EASE_EXIT,
  },
} as const;

export const APPLE_POPOVER_TRANSITION = {
  enter: {
    duration: 0.16,
    ease: APPLE_EASE,
  },
  exit: {
    duration: 0.11,
    ease: APPLE_EASE_EXIT,
  },
} as const;

/**
 * Computes a short, crisp staggered entrance delay capped so long lists
 * finish well within 0.35s total.
 */
export function appleStaggerDelay(index: number, stepSeconds = 0.03, maxItems = 8): number {
  const clamped = Math.max(0, Math.min(index, maxItems));
  return clamped * stepSeconds;
}
