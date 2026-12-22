import React from "react";

interface Props {
  children: React.ReactNode;
  title?: string;
  fullscreen?: boolean;
  onReset?: () => void;
  resetLabel?: string;
}

interface State {
  error: Error | null;
  copied: boolean;
}

export class ErrorBoundary extends React.Component<Props, State> {
  state: State = { error: null, copied: false };

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error, copied: false };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo): void {
    console.error("[boCut ErrorBoundary]", error, info?.componentStack);
  }

  private handleCopy = () => {
    const err = this.state.error;
    if (!err) return;
    const text = [err.name, err.message, err.stack].filter(Boolean).join("\n");
    try {
      void navigator.clipboard
        ?.writeText(text)
        .then(() => this.setState({ copied: true }))
        .catch(() => undefined);
    } catch {
      // ignore clipboard restrictions
    }
  };

  private handleReset = () => {
    this.setState({ error: null, copied: false });
    this.props.onReset?.();
  };

  render(): React.ReactNode {
    const { error, copied } = this.state;
    if (!error) return this.props.children;

    return (
      <div
        className={
          this.props.fullscreen
            ? "h-full min-h-0 w-full bg-[#09090B] text-[#F3F4F6] flex items-center justify-center p-6"
            : "fixed inset-0 z-50 bg-black/80 text-[#F3F4F6] flex items-center justify-center p-6"
        }
      >
        <div className="w-full max-w-md rounded-2xl bg-[#111113] border border-white/[0.1] p-5 space-y-3 shadow-2xl">
          <div className="text-sm font-medium text-[#F3F4F6]">
            {this.props.title || "Произошла ошибка интерфейса"}
          </div>
          <div className="p-3 rounded-xl bg-[#09090B] border border-white/[0.08] text-[13px] text-red-300 font-mono break-words max-h-40 overflow-y-auto">
            {error.message || String(error)}
          </div>
          <div className="flex items-center justify-end gap-2 pt-1">
            <button
              type="button"
              onClick={this.handleCopy}
              className="px-3 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[13px] text-[#D1D5DB]"
            >
              {copied ? "Скопировано" : "Скопировать ошибку"}
            </button>
            <button
              type="button"
              onClick={this.handleReset}
              className="px-3 py-1.5 rounded-lg bg-[#F4F4F5] hover:bg-white text-[13px] font-medium text-[#09090B]"
            >
              {this.props.resetLabel || "Закрыть / Сбросить"}
            </button>
          </div>
        </div>
      </div>
    );
  }
}
