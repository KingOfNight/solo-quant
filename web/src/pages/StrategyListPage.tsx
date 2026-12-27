import { useEffect, useState } from 'react';
import { Card, Tag, Spin, Empty, Button } from 'antd';
import { ReloadOutlined } from '@ant-design/icons';
import { getStrategies, scanStrategies } from '../api/client';
import type { StrategyMeta } from '../api/client';

interface Props {
  onSelect: (strategyId: string) => void;
}

export default function StrategyListPage({ onSelect }: Props) {
  const [strategies, setStrategies] = useState<StrategyMeta[]>([]);
  const [loading, setLoading] = useState(true);
  const [scanning, setScanning] = useState(false);

  const load = () => {
    setLoading(true);
    getStrategies().then(setStrategies).finally(() => setLoading(false));
  };

  useEffect(load, []);

  const handleScan = async () => {
    setScanning(true);
    try {
      await scanStrategies();
      load();
    } finally {
      setScanning(false);
    }
  };

  if (loading) return <Spin />;

  if (strategies.length === 0) {
    return (
      <Empty description="暂无策略，请在 em-backtrader/backtests/ 目录中添加策略文件">
        <Button onClick={handleScan} loading={scanning}>扫描策略目录</Button>
      </Empty>
    );
  }

  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 16 }}>
        <h3 style={{ margin: 0 }}>策略库</h3>
        <Button icon={<ReloadOutlined />} onClick={handleScan} loading={scanning}>重新扫描</Button>
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))', gap: 16 }}>
        {strategies.map((s) => (
          <Card
            key={s.id}
            hoverable
            onClick={() => onSelect(s.id)}
            title={s.label}
            extra={<Tag color={s.status === 'active' ? 'green' : 'default'}>v{s.latest_version}</Tag>}
          >
            <p style={{ color: '#888', margin: 0 }}>
              {s.params.length} 个可调参数 · ID: {s.id}
            </p>
          </Card>
        ))}
      </div>
    </div>
  );
}
