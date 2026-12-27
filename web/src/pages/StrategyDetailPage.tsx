import { useEffect, useRef, useState } from 'react';
import { Button, Card, Table, Tag, Spin, Descriptions, Modal, message } from 'antd';
import { ArrowLeftOutlined, PlusOutlined } from '@ant-design/icons';
import { getStrategyDetail, getConfigs } from '../api/client';
import type { StrategyDetail, StrategyConfig } from '../api/client';
import ConfigEditor from './ConfigEditor';
import BacktestPanel from '../components/BacktestPanel';
import type { BacktestPreset } from '../components/BacktestPanel';
import { useIsMobile } from '../hooks/useResponsive';

interface Props {
  strategyId: string;
  onBack: () => void;
}

export default function StrategyDetailPage({ strategyId, onBack }: Props) {
  const isMobile = useIsMobile();
  const [detail, setDetail] = useState<StrategyDetail | null>(null);
  const [configs, setConfigs] = useState<StrategyConfig[]>([]);
  const [loading, setLoading] = useState(true);
  const [showEditor, setShowEditor] = useState(false);
  const [preset, setPreset] = useState<BacktestPreset | null>(null);
  const seqRef = useRef(0);

  const load = () => {
    setLoading(true);
    Promise.all([
      getStrategyDetail(strategyId),
      getConfigs(strategyId),
    ]).then(([d, c]) => {
      setDetail(d);
      setConfigs(c);
    }).finally(() => setLoading(false));
  };

  useEffect(load, [strategyId]);

  if (loading || !detail) return <Spin />;

  const latestVersion = detail.versions.find((v) => v.status === 'active') || detail.versions[0];

  const versionColumns = [
    { title: '版本', dataIndex: 'version', key: 'version', render: (v: number) => `v${v}` },
    {
      title: '状态', dataIndex: 'status', key: 'status',
      render: (s: string) => <Tag color={s === 'active' ? 'green' : 'default'}>{s}</Tag>,
    },
    { title: '参数数量', key: 'params', render: (_: unknown, r: { params_schema: unknown[] }) => r.params_schema.length },
    { title: '变更说明', dataIndex: 'changelog', key: 'changelog', render: (v: string) => v || '-' },
    { title: '创建时间', dataIndex: 'created_at', key: 'created_at' },
  ];

  const configColumns = [
    { title: '配置名', dataIndex: 'config_name', key: 'config_name' },
    { title: '版本', dataIndex: 'config_version', key: 'config_version', render: (v: number) => `v${v}` },
    { title: '策略版本', dataIndex: 'strategy_version', key: 'strategy_version', render: (v: number) => `v${v}` },
    { title: '备注', dataIndex: 'note', key: 'note', render: (v: string) => v || '-' },
    { title: '创建时间', dataIndex: 'created_at', key: 'created_at' },
    {
      title: '操作', key: 'action',
      render: (_: unknown, r: StrategyConfig) => (
        <Button size="small" type="link" onClick={() => setPreset({ version: r.strategy_version, config: r, seq: ++seqRef.current })}>
          运行回测
        </Button>
      ),
    },
  ];

  return (
    <div>
      <Button icon={<ArrowLeftOutlined />} onClick={onBack} style={{ marginBottom: 16 }}>
        返回策略库
      </Button>

      <Descriptions title={latestVersion.name} bordered size="small" column={{ xs: 1, sm: 2, md: 3 }} style={{ marginBottom: 24 }}>
        <Descriptions.Item label="策略 ID">{strategyId}</Descriptions.Item>
        <Descriptions.Item label="最新版本">v{latestVersion.version}</Descriptions.Item>
        <Descriptions.Item label="状态">
          <Tag color={latestVersion.status === 'active' ? 'green' : 'default'}>{latestVersion.status}</Tag>
        </Descriptions.Item>
      </Descriptions>

      <Card title="代码版本" size="small" style={{ marginBottom: 16 }}>
        <Table
          dataSource={detail.versions}
          columns={versionColumns}
          rowKey="version"
          size="small"
          pagination={false}
          scroll={{ x: 'max-content' }}
        />
      </Card>

      <Card
        title="参数配置"
        size="small"
        extra={<Button icon={<PlusOutlined />} size="small" onClick={() => setShowEditor(true)}>新建配置</Button>}
      >
        {configs.length > 0 ? (
          <Table
            dataSource={configs}
            columns={configColumns}
            rowKey={(r) => `${r.config_name}-${r.config_version}`}
            size="small"
            pagination={false}
            scroll={{ x: 'max-content' }}
          />
        ) : (
          <p style={{ color: '#888', textAlign: 'center' }}>暂无配置，点击"新建配置"创建</p>
        )}
      </Card>

      <Card title="回测" size="small" style={{ marginTop: 16 }}>
        <BacktestPanel
          strategyId={strategyId}
          versions={detail.versions}
          configs={configs}
          preset={preset}
          onPresetConsumed={() => setPreset(null)}
        />
      </Card>

      <Modal
        title="新建参数配置"
        open={showEditor}
        onCancel={() => setShowEditor(false)}
        footer={null}
        width={isMobile ? '92%' : 600}
      >
        <ConfigEditor
          strategyId={strategyId}
          strategyVersion={latestVersion.version}
          paramsSchema={latestVersion.params_schema}
          onSaved={() => {
            setShowEditor(false);
            load();
            message.success('配置已保存');
          }}
        />
      </Modal>
    </div>
  );
}
