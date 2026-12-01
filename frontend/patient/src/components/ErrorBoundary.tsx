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
    console.error("Patient Portal ErrorBoundary caught:", error, info);
    if (typeof document !== "undefined") {
      document.getElementById("app-loader")?.remove();
    }
  }

  render() {
    if (!this.state.hasError) return this.props.children;
    return (
      <div className="flex min-h-screen items-center justify-center bg-alabaster-50 px-4 text-forest-950">
        <div className="w-full max-w-md rounded-3xl border border-forest-900/12 bg-white/85 p-8 text-center shadow-2xl backdrop-blur-xl">
          <p className="text-[11px] font-bold uppercase tracking-[0.26em] text-champagne-600">
            Aurelis · Vault Recovery
          </p>
          <h1 className="mt-3 font-serif text-2xl font-semibold text-forest-950">
            Something interrupted this view
          </h1>
          <p className="mt-2 text-sm leading-relaxed text-forest-600">
            {this.state.message}
          </p>
          <div className="mt-6 flex flex-wrap justify-center gap-3">
            <button
              type="button"
              onClick={() => this.setState({ hasError: false, message: "" })}
              className="min-h-[44px] rounded-full bg-forest-900 px-5 py-2.5 text-xs font-bold uppercase tracking-[0.14em] text-alabaster-50 transition hover:bg-forest-800"
            >
              Retry view
            </button>
            <a
              href="/"
              className="inline-flex min-h-[44px] items-center rounded-full border border-forest-900/15 px-5 py-2.5 text-xs font-bold uppercase tracking-[0.14em] text-forest-800 transition hover:bg-forest-900/5"
            >
              Return home
            </a>
          </div>
        </div>
      </div>
    );
  }
}
