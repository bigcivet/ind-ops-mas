import * as React from "react";
import { AlertTriangle, RotateCcw } from "lucide-react";

interface ErrorBoundaryState {
  hasError: boolean;
  message: string;
}

export class ErrorBoundary extends React.Component<
  { children: React.ReactNode },
  ErrorBoundaryState
> {
  constructor(props: { children: React.ReactNode }) {
    super(props);
    this.state = { hasError: false, message: "" };
  }

  static getDerivedStateFromError(error: unknown): ErrorBoundaryState {
    return {
      hasError: true,
      message: error instanceof Error ? error.message : "界面渲染出现未预期异常",
    };
  }

  override render() {
    if (this.state.hasError) {
      return (
        <div className="flex min-h-screen items-center justify-center p-6">
          <div className="liquid-glass-elevated max-w-md rounded-2xl p-7 text-center">
            <div className="mx-auto flex h-11 w-11 items-center justify-center rounded-xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] text-rose-500">
              <AlertTriangle className="h-5 w-5" />
            </div>
            <h2 className="mt-4 text-base font-semibold text-[var(--text-primary)]">
              控制台渲染遇到异常
            </h2>
            <p className="mt-2 text-xs leading-relaxed text-[var(--text-secondary)]">
              {this.state.message}
            </p>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="apple-cta-surface mt-5 inline-flex items-center gap-2 rounded-full bg-[#18181b] px-5 py-2 text-xs font-medium text-white hover:bg-[#27272a] dark:bg-white dark:text-[#09090b] dark:hover:bg-zinc-200 cursor-pointer"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              重新加载控制台
            </button>
          </div>
        </div>
      );
    }

    return this.props.children;
  }
}
