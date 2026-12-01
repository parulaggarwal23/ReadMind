import { Component } from "react";

// DEV-13: a rendering error in one tab used to unmount the whole app (white page). Now only that
// panel shows what failed, with "Try again"; the tabs and the rest of the app keep working.
export default class ErrorBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    // eslint-disable-next-line no-console
    console.error(`[ReadMind] ${this.props.name || "panel"} crashed`, error, info?.componentStack);
  }

  componentDidUpdate(prev) {
    if (prev.resetKey !== this.props.resetKey && this.state.error) this.setState({ error: null });
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="card crash-card" role="alert" data-testid="error-boundary">
        <strong>This part of the page hit an error and was stopped.</strong>
        <p className="muted">
          The rest of ReadMind still works. This usually means the server sent data this version of the UI
          does not understand (for example during a deploy).
        </p>
        <pre className="crash-detail">{String(this.state.error?.message || this.state.error)}</pre>
        <button type="button" className="primary" onClick={() => this.setState({ error: null })}>
          Try again
        </button>
      </div>
    );
  }
}
