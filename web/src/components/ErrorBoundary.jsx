import React from 'react'

export default class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props)
    this.state = { error: null, info: null }
  }

  static getDerivedStateFromError(error) {
    return { error }
  }

  componentDidCatch(error, info) {
    this.setState({ info })
    // 保留到控制台，方便排查
    console.error('[ErrorBoundary]', error, info)
  }

  render() {
    const { error, info } = this.state
    if (!error) return this.props.children
    return (
      <div className="panel" style={{ margin: 16 }}>
        <h2 style={{ color: '#f87171' }}>页面渲染出错</h2>
        <p className="hint">这个区块崩溃了，但左侧导航和其它页面仍然可用。</p>
        <pre className="log" style={{ maxHeight: 260 }}>
{String(error && (error.stack || error.message || error))}
        </pre>
        {info?.componentStack && (
          <pre className="log" style={{ maxHeight: 200 }}>
{info.componentStack}
          </pre>
        )}
        <button onClick={() => this.setState({ error: null, info: null })}>重试</button>
      </div>
    )
  }
}
