import { Component } from 'react'
import { IconAlertTriangle } from '@tabler/icons-react'

// A rendering bug in one view must not blank the whole shop. Show a way back
// instead: try the view again, or reload the page.
export class ErrorBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { failure: null, resetKey: props.resetKey }
  }

  static getDerivedStateFromError(failure) {
    return { failure }
  }

  // Moving to another tab is a fresh start for the view that failed.
  static getDerivedStateFromProps(props, state) {
    return props.resetKey === state.resetKey ? null : { failure: null, resetKey: props.resetKey }
  }

  componentDidCatch(failure, info) {
    console.error('Shared shop view crashed', failure, info?.componentStack)
  }

  render() {
    if (!this.state.failure) return this.props.children
    return <div className="crash-panel" role="alert">
      <span className="empty-icon"><IconAlertTriangle size={28} stroke={1.5} /></span>
      <h3>Something went wrong here</h3>
      <p>Your basket and any saved changes are safe with Ocado.</p>
      <div className="crash-actions">
        <button type="button" className="button button-primary" onClick={() => this.setState({ failure: null })}>Try again</button>
        <button type="button" className="button button-outline" onClick={() => window.location.reload()}>Reload the page</button>
      </div>
    </div>
  }
}
