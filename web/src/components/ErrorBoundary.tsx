import { Component, type ErrorInfo, type ReactNode } from 'react';
import { Alert, Button, Typography } from 'antd';

interface Props {
  /** 出错时显示在标题里，便于定位是哪块崩的 */
  name?: string;
  children: ReactNode;
}

interface State {
  error: Error | null;
  stack: string;
}

/**
 * 渲染错误边界。
 *
 * 没有它时，任意一个页面在渲染期抛错会让 React 卸载**整棵树**——表现为整个
 * 应用白屏，且页面上不留任何线索（错误只在 devtools console 里）。之前就
 * 踩过一次：一个页面的子组件抛错，连带其他页面一起打不开。
 *
 * 因此每个页面单独包一层：崩了只塌这一块，其余功能照常可用，并且把错误
 * **显示在界面上**——本机自用工具，藏错误没有任何好处。
 */
export default class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null, stack: '' };

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // 保留组件栈——比 JS 调用栈更能说明是哪个组件崩的
    this.setState({ stack: info.componentStack || error.stack || '' });
    console.error('[ErrorBoundary]', this.props.name || '', error, info);
  }

  render() {
    const { error, stack } = this.state;
    if (!error) return this.props.children;

    return (
      <Alert
        type="error"
        showIcon
        style={{ margin: 16 }}
        message={`${this.props.name || '此页面'}渲染出错`}
        description={
          <div>
            <Typography.Text code copyable>
              {error.message || String(error)}
            </Typography.Text>
            {stack && (
              <Typography.Paragraph
                style={{ marginTop: 8, marginBottom: 0 }}
                ellipsis={{ rows: 6, expandable: true, symbol: '展开组件栈' }}
              >
                <pre style={{ fontSize: 11, color: '#888', whiteSpace: 'pre-wrap', margin: 0 }}>
                  {stack.trim()}
                </pre>
              </Typography.Paragraph>
            )}
            <Button
              size="small"
              style={{ marginTop: 12 }}
              onClick={() => this.setState({ error: null, stack: '' })}
            >
              重试
            </Button>
          </div>
        }
      />
    );
  }
}
