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
        <div className="flex min-h-screen items-center justify-center bg-[var(--bg)] p-6">
          <div className="claude-card max-w-md p-7 text-center">
            <div className="mx-auto flex h-11 w-11 items-center justify-center rounded-xl border border-[var(--fault-border)] bg-[var(--fault-soft)] text-[var(--fault)]">
              <AlertTriangle className="h-5 w-5" />
            </div>
            <h2 className="mt-4 font-serif-display text-[22px] text-[var(--text)]">
              控制台渲染遇到异常
            </h2>
            <p className="mt-2 text-xs leading-relaxed text-[var(--text-muted)]">
              {this.state.message}
            </p>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="claude-btn-primary mt-5 h-9 px-5 text-xs"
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
