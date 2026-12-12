import { Component, type ErrorInfo, type ReactNode } from 'react';
import { ErrorState } from '@/components/States';

interface Props {
  children: ReactNode;
  /** Changing this (e.g. the pathname) clears a previous error so navigation recovers. */
  resetKey?: string;
}
interface State {
  error: Error | null;
}

/** A crashing module must never take the shell down: show the error in place and recover on navigation. */
export class RouteErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('[ui] module crashed', error, info.componentStack);
  }

  componentDidUpdate(prev: Props) {
    if (this.state.error && prev.resetKey !== this.props.resetKey) this.setState({ error: null });
  }

  render() {
    if (this.state.error) {
      return <ErrorState title="This page failed to render" error={this.state.error} onRetry={() => this.setState({ error: null })} />;
    }
    return this.props.children;
  }
}
