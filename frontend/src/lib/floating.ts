export type FloatingSide = "bottom" | "top";

export interface FloatingCoords {
  left: number;
  top?: number;
  bottom?: number;
  side: FloatingSide;
  maxHeight: number;
  minWidth: number;
}

export interface ComputeFloatingOptions {
  triggerRect: DOMRect;
  menuWidth: number;
  menuHeight: number;
  align: "left" | "right";
  gap?: number;
  viewportPadding?: number;
  maxMenuHeight?: number;
  minMenuWidth?: number;
}

export function isTriggerOutsideViewport(rect: DOMRect): boolean {
  if (typeof window === "undefined") return false;
  return (
    rect.width === 0 ||
    rect.height === 0 ||
    rect.bottom < 0 ||
    rect.top > window.innerHeight ||
    rect.right < 0 ||
    rect.left > window.innerWidth
  );
}

export function computeFloatingCoords({
  triggerRect,
  menuWidth,
  menuHeight,
  align,
  gap = 8,
  viewportPadding = 8,
  maxMenuHeight = 260,
  minMenuWidth = 176,
}: ComputeFloatingOptions): FloatingCoords {
  const vw = window.innerWidth;
  const vh = window.innerHeight;

  const maxAllowedWidth = Math.max(120, vw - viewportPadding * 2);
  const effectiveMinWidth = Math.min(
    Math.max(minMenuWidth, Math.ceil(triggerRect.width)),
    maxAllowedWidth,
  );
  const effectiveWidth = Math.min(
    Math.max(menuWidth, effectiveMinWidth),
    maxAllowedWidth,
  );

  const spaceBelow = vh - triggerRect.bottom - gap - viewportPadding;
  const spaceAbove = triggerRect.top - gap - viewportPadding;

  const neededHeight = Math.min(menuHeight, maxMenuHeight);
  const side: FloatingSide =
    spaceBelow >= neededHeight || spaceBelow >= spaceAbove ? "bottom" : "top";

  const availableVertical = side === "bottom" ? spaceBelow : spaceAbove;
  const maxHeight = Math.max(
    112,
    Math.min(maxMenuHeight, Math.floor(Math.max(availableVertical, 112))),
  );

  const rawLeft =
    align === "right" ? triggerRect.right - effectiveWidth : triggerRect.left;
  const left = Math.round(
    Math.max(
      viewportPadding,
      Math.min(rawLeft, vw - effectiveWidth - viewportPadding),
    ),
  );

  if (side === "bottom") {
    return {
      left,
      top: Math.round(triggerRect.bottom + gap),
      side,
      maxHeight,
      minWidth: effectiveMinWidth,
    };
  }

  return {
    left,
    bottom: Math.round(vh - triggerRect.top + gap),
    side,
    maxHeight,
    minWidth: effectiveMinWidth,
  };
}
