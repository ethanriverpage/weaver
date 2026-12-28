import { Component, type ReactNode } from 'react'
import { Panel } from './ui'

/** A page that fails to draw says so, and leaves the menu working. Give it a `key` that changes with the page. */
export class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null }
  static getDerivedStateFromError(error: Error) { return { error } }
  render() {
    if (!this.state.error) return this.props.children
    return <Panel title="This page broke"><div className="error-state" role="alert"><span>Your contacts are safe. The error: <code>{this.state.error.message}</code></span><button type="button" className="small" onClick={() => this.setState({ error: null })}>Try again</button></div></Panel>
  }
}
