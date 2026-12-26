import { Skeleton } from "./skeleton";

interface ViewLoadingSkeletonProps {
  /** Render a full-viewport centered card skeleton (e.g. LoginView). */
  fullscreen?: boolean;
}

/**
 * Lightweight Apple Liquid Glass loading skeleton matching both dark and light
 * canvas tokens with stable height to prevent layout jump during lazy chunk load.
 */
export function ViewLoadingSkeleton({ fullscreen = false }: ViewLoadingSkeletonProps) {
  if (fullscreen) {
    return (
      <div
        data-view-loading-skeleton="fullscreen"
        aria-busy="true"
        aria-live="polite"
        className="relative flex min-h-screen items-center justify-center px-4 py-10"
      >
        <div className="liquid-glass w-full max-w-[420px] rounded-3xl p-6 sm:p-8 space-y-5">
          <div className="flex flex-col items-center gap-3">
            <Skeleton className="h-12 w-12 rounded-2xl" />
            <Skeleton className="h-5 w-44 rounded-lg" />
            <Skeleton className="h-3.5 w-56 rounded-md" />
          </div>
          <div className="space-y-3 pt-2">
            <Skeleton className="h-10 w-full rounded-xl" />
            <Skeleton className="h-10 w-full rounded-xl" />
            <Skeleton className="h-10 w-full rounded-xl" />
          </div>
        </div>
      </div>
    );
  }

  return (
    <div
      data-view-loading-skeleton="stage"
      aria-busy="true"
      aria-live="polite"
      className="min-h-[420px] space-y-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-2">
          <Skeleton className="h-5 w-40 rounded-lg" />
          <Skeleton className="h-3.5 w-64 max-w-[70vw] rounded-md" />
        </div>
        <div className="flex items-center gap-2">
          <Skeleton className="h-8 w-24 rounded-full" />
          <Skeleton className="h-8 w-20 rounded-full" />
        </div>
      </div>

      <div className="grid gap-4 md:grid-cols-3">
        <div className="liquid-glass rounded-2xl p-4 space-y-3">
          <Skeleton className="h-3.5 w-24 rounded-md" />
          <Skeleton className="h-7 w-20 rounded-lg" />
          <Skeleton className="h-3 w-36 rounded-md" />
        </div>
        <div className="liquid-glass rounded-2xl p-4 space-y-3">
          <Skeleton className="h-3.5 w-28 rounded-md" />
          <Skeleton className="h-7 w-16 rounded-lg" />
          <Skeleton className="h-3 w-32 rounded-md" />
        </div>
        <div className="liquid-glass rounded-2xl p-4 space-y-3">
          <Skeleton className="h-3.5 w-20 rounded-md" />
          <Skeleton className="h-7 w-24 rounded-lg" />
          <Skeleton className="h-3 w-40 rounded-md" />
        </div>
      </div>

      <div className="liquid-glass rounded-2xl p-5 space-y-3.5">
        <Skeleton className="h-4 w-48 rounded-md" />
        <Skeleton className="h-44 w-full rounded-xl" />
        <div className="grid gap-3 sm:grid-cols-2">
          <Skeleton className="h-12 w-full rounded-xl" />
          <Skeleton className="h-12 w-full rounded-xl" />
        </div>
      </div>
    </div>
  );
}
