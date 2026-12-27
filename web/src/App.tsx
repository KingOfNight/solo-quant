import { useEffect, useState } from 'react';
import { Button, ConfigProvider, Layout, Menu, Spin, theme } from 'antd';
import { BarChartOutlined, ThunderboltOutlined,
  FundOutlined, HistoryOutlined, LogoutOutlined, UserOutlined,
  BellOutlined, RadarChartOutlined } from '@ant-design/icons';
import DataPage from './pages/DataPage';
import LivePage from './pages/LivePage';
import StrategyListPage from './pages/StrategyListPage';
import RunningStrategiesPage from './pages/RunningStrategiesPage';
import StrategyDetailPage from './pages/StrategyDetailPage';
import BacktestHistoryPage from './pages/BacktestHistoryPage';
import LoginPage from './pages/LoginPage';
import BottomNav from './components/BottomNav';
import ErrorBoundary from './components/ErrorBoundary';
import NotifySettings from './components/NotifySettings';
import { useIsMobile } from './hooks/useResponsive';
import { clearToken, getToken, getMe, logout } from './api/client';

const { Header, Content } = Layout;

const menuItems = [
  { key: 'data', icon: <BarChartOutlined />, label: '数据' },
  { key: 'strategy', icon: <FundOutlined />, label: '策略' },
  { key: 'running', icon: <RadarChartOutlined />, label: '运行中' },
  { key: 'history', icon: <HistoryOutlined />, label: '回测历史' },
  { key: 'live', icon: <ThunderboltOutlined />, label: '实盘' },
];

function App() {
  const isMobile = useIsMobile();
  const [authState, setAuthState] = useState<'loading' | 'unauth' | 'authed'>('loading');
  const [username, setUsername] = useState<string>('');
  const [activeTab, setActiveTab] = useState('data');
  const [selectedStrategyId, setSelectedStrategyId] = useState<string | null>(null);
  // 推送开关放 Header 弹窗而非新增标签页：移动端 BottomNav 已有 5 项，再加会挤
  const [notifyOpen, setNotifyOpen] = useState(false);

  useEffect(() => {
    const token = getToken();
    if (!token) {
      setAuthState('unauth');
      return;
    }
    getMe().then((me) => {
      if (!me) {
        clearToken();
        setAuthState('unauth');
      } else {
        setUsername(me.username);
        setAuthState('authed');
      }
      // 没有 catch 时，任何异常都会让 authState 永远停在 loading——界面是一个
      // 转不停的圈，看起来和白屏一样，却查不出原因
    }).catch(() => setAuthState('unauth'));
  }, []);

  const handleLogout = async () => {
    await logout();
    clearToken();
    window.location.reload();
  };

  if (authState === 'loading') {
    return (
      <div style={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Spin size="large" />
      </div>
    );
  }
  if (authState === 'unauth') {
    return <LoginPage />;
  }

  const handleStrategySelect = (strategyId: string) => {
    setSelectedStrategyId(strategyId);
  };

  const handleBackToList = () => {
    setSelectedStrategyId(null);
  };

  const handleTabChange = (key: string) => {
    setActiveTab(key);
    if (key === 'strategy') {
      setSelectedStrategyId(null);
    }
  };

  return (
    <ConfigProvider theme={{ algorithm: theme.defaultAlgorithm }}>
      <Layout style={{ minHeight: '100vh' }}>
        <Header style={{ display: 'flex', alignItems: 'center', padding: isMobile ? '0 12px' : '0 24px' }}>
          <div style={{ color: '#fff', fontSize: isMobile ? 16 : 18, fontWeight: 'bold', marginRight: isMobile ? 'auto' : 40 }}>
            量化交易平台
          </div>
          {!isMobile && (
            <Menu
              theme="dark"
              mode="horizontal"
              selectedKeys={[activeTab]}
              items={menuItems}
              onClick={({ key }) => handleTabChange(key)}
              style={{ flex: 1, minWidth: 0 }}
            />
          )}
          {username && !isMobile && (
            <span style={{ color: 'rgba(255,255,255,0.85)', marginRight: 12 }}>
              <UserOutlined /> {username}
            </span>
          )}
          <Button
            type="text"
            icon={<BellOutlined />}
            onClick={() => setNotifyOpen(true)}
            style={{ color: '#fff' }}
            title="推送设置"
          >
            {isMobile ? '' : '推送'}
          </Button>
          <Button
            type="text"
            icon={<LogoutOutlined />}
            onClick={handleLogout}
            style={{ color: '#fff' }}
          >
            {isMobile ? '' : '退出'}
          </Button>
        </Header>
        <Content
          style={{
            padding: isMobile ? 12 : '24px 48px',
            paddingBottom: isMobile ? 'calc(64px + env(safe-area-inset-bottom))' : 24,
          }}
        >
          {/* 按页隔离渲染错误：某一页崩了不该把整个应用（含实盘页）打成白屏。
              key 绑 activeTab —— 切走再切回等于自动重试。 */}
          <ErrorBoundary
            key={activeTab}
            name={menuItems.find((m) => m.key === activeTab)?.label}
          >
            {activeTab === 'data' && <DataPage />}
            {activeTab === 'strategy' && (
              selectedStrategyId ? (
                <StrategyDetailPage
                  strategyId={selectedStrategyId}
                  onBack={handleBackToList}
                />
              ) : (
                <StrategyListPage onSelect={handleStrategySelect} />
              )
            )}
            {activeTab === 'running' && <RunningStrategiesPage />}
            {activeTab === 'history' && <BacktestHistoryPage />}
            {activeTab === 'live' && <LivePage />}
          </ErrorBoundary>
        </Content>
        <NotifySettings open={notifyOpen} onClose={() => setNotifyOpen(false)} />
        {isMobile && (
          <BottomNav items={menuItems} activeKey={activeTab} onChange={handleTabChange} />
        )}
      </Layout>
    </ConfigProvider>
  );
}

export default App;
