import { Component, type ErrorInfo, type ReactNode } from "react";

interface Props {
  children: ReactNode;
}

interface State {
  hasError: boolean;
  message: string;
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { hasError: false, message: "" };

  static getDerivedStateFromError(error: Error): State {
    return { hasError: true, message: error?.message || "Unexpected rendering error" };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error("Doctor Portal ErrorBoundary caught:", error, info);
    if (typeof document !== "undefined") {
      document.getElementById("app-loader")?.remove();
    }
  }

  render() {
    if (!this.state.hasError) return this.props.children;
    return (
      <div className="flex min-h-screen items-center justify-center bg-forest-950 px-4 text-alabaster">
        <div className="w-full max-w-md rounded-3xl border border-white/12 bg-forest-900/90 p-8 text-center shadow-2xl backdrop-blur-xl">
          <p className="text-[11px] font-bold uppercase tracking-[0.26em] text-gold">
            Aurelis · Clinical Recovery
          </p>
          <h1 className="mt-3 font-display text-2xl font-medium text-alabaster">
            Something interrupted this console
          </h1>
          <p className="mt-2 text-sm leading-relaxed text-sage">{this.state.message}</p>
          <div className="mt-6 flex flex-wrap justify-center gap-3">
            <button
              type="button"
              onClick={() => this.setState({ hasError: false, message: "" })}
              className="btn-gold min-h-[44px] px-5 py-2.5 text-xs uppercase tracking-[0.14em]"
            >
              Retry console
            </button>
            <a
              href="/"
              className="btn-ghost min-h-[44px] px-5 py-2.5 text-xs uppercase tracking-[0.14em]"
            >
              Return home
            </a>
          </div>
        </div>
      </div>
    );
  }
}
