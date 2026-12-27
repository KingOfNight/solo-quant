import { useEffect, useState } from 'react';
import { Alert, Drawer, Modal, Spin, Switch, Typography, message } from 'antd';
import { getNotifyFlags, setNotifyFlag, type NotifyFlags } from '../api/client';
import { useIsMobile } from '../hooks/useResponsive';

const { Text } = Typography;

interface Props {
  open: boolean;
  onClose: () => void;
}

/** Telegram 推送开关。移动端用 Drawer（底部抽屉更好按），桌面端用 Modal。 */
export default function NotifySettings({ open, onClose }: Props) {
  const isMobile = useIsMobile();
  const [flags, setFlags] = useState<NotifyFlags | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  // 逐项 pending：一次只该锁住正在切的那个开关，整体禁用会让人以为界面卡死
  const [pending, setPending] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setLoading(true);
    setError('');
    getNotifyFlags()
      .then(setFlags)
      .catch(() => setError('读取开关失败，请确认后端已启动'))
      .finally(() => setLoading(false));
  }, [open]);

  const toggle = async (key: string, enabled: boolean) => {
    setPending(key);
    // 乐观更新：开关立刻响应，失败再回滚——否则每次点击要等一个来回才动
    setFlags((prev) => (prev ? { ...prev, [key]: { ...prev[key], enabled } } : prev));
    try {
      setFlags(await setNotifyFlag(key, enabled));
      message.success(`${flags?.[key]?.label ?? key} 已${enabled ? '开启' : '关闭'}`);
    } catch {
      setFlags((prev) => (prev ? { ...prev, [key]: { ...prev[key], enabled: !enabled } } : prev));
      message.error('保存失败，开关未生效');
    } finally {
      setPending(null);
    }
  };

  const body = (
    <>
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 16 }}
        message="关闭后调度器仍会照常算信号并写日志，只是不再推送到 Telegram。"
      />
      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 16 }} />}
      {loading && !flags ? (
        <div style={{ textAlign: 'center', padding: 24 }}><Spin /></div>
      ) : (
        Object.entries(flags ?? {}).map(([key, f]) => (
          <div
            key={key}
            style={{
              display: 'flex', alignItems: 'center', justifyContent: 'space-between',
              padding: '12px 0', borderBottom: '1px solid rgba(128,128,128,0.15)',
            }}
          >
            <div style={{ marginRight: 12 }}>
              <div>{f.label}</div>
              <Text type="secondary" style={{ fontSize: 12 }}>{key}</Text>
            </div>
            <Switch
              checked={f.enabled}
              loading={pending === key}
              onChange={(v) => toggle(key, v)}
            />
          </div>
        ))
      )}
    </>
  );

  return isMobile ? (
    <Drawer title="推送设置" placement="bottom" height="auto" open={open} onClose={onClose}>
      {body}
    </Drawer>
  ) : (
    <Modal title="推送设置" open={open} onCancel={onClose} footer={null} width={480}>
      {body}
    </Modal>
  );
}
