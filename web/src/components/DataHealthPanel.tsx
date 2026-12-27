import { useEffect, useState } from 'react';
import { Collapse, Tag, Spin, Empty } from 'antd';
import { getDataHealth, type DataHealthItem } from '../api/client';

/** 数据健康面板：顶部摘要 chips + 折叠的问题序列清单。默认折叠，绿=全健康。 */
export default function DataHealthPanel() {
  const [items, setItems] = useState<DataHealthItem[] | null>(null);

  useEffect(() => {
    getDataHealth().then(setItems).catch(() => setItems([]));
  }, []);

  if (items === null) return <Spin size="small" style={{ marginBottom: 16 }} />;
  if (items.length === 0) return null;

  const fresh = items.filter((i) => i.status === 'fresh' && i.gap_count === 0).length;
  const stale = items.filter((i) => i.status === 'stale').length;
  const missing = items.filter((i) => i.status === 'missing').length;
  const gappy = items.filter((i) => i.gap_count > 0).length;
  const problems = items.filter((i) => i.status !== 'fresh' || i.gap_count > 0);

  const header = (
    <span style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
      <b>数据健康</b>
      <Tag color="green">新鲜 {fresh}</Tag>
      {stale > 0 && <Tag color="orange">过期 {stale}</Tag>}
      {missing > 0 && <Tag color="red">缺失 {missing}</Tag>}
      {gappy > 0 && <Tag color="volcano">缺口 {gappy}</Tag>}
    </span>
  );

  return (
    <Collapse
      size="small"
      style={{ marginBottom: 16 }}
      items={[{
        key: '1',
        label: header,
        children: problems.length === 0 ? (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="全部新鲜，无缺口" />
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            {problems.map((p) => (
              <div key={`${p.ticker}-${p.interval}`} style={{ fontSize: 13 }}>
                <Tag color={p.status === 'missing' ? 'red' : p.status === 'stale' ? 'orange' : 'default'}>
                  {p.ticker} {p.interval}
                </Tag>
                {p.status === 'missing' && <span>无数据</span>}
                {p.status === 'stale' && (
                  <span>落后 {p.stale_days} 个交易日（最新 {p.last_bar?.slice(0, 10)}）</span>
                )}
                {p.status === 'fresh' && p.gap_count > 0 && (
                  <span>最新 {p.last_bar?.slice(0, 10)}</span>
                )}
                {p.gap_count > 0 && (
                  <Tag color={p.gap_approx ? 'default' : 'volcano'} style={{ marginLeft: 6 }}>
                    缺口 {p.gap_count}{p.gap_approx ? '(近似)' : ''}
                  </Tag>
                )}
              </div>
            ))}
          </div>
        ),
      }]}
    />
  );
}
