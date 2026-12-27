import { useState } from 'react';
import { Card, Input, Button, Alert, Typography, Tabs, Form } from 'antd';
import { LockOutlined, UserOutlined, KeyOutlined } from '@ant-design/icons';
import { setToken, login, register, resetPassword } from '../api/client';

const { Title, Paragraph } = Typography;

type Mode = 'login' | 'register' | 'reset';

export default function LoginPage() {
  const [mode, setMode] = useState<Mode>('login');
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const onLogin = async (vals: { username: string; password: string }) => {
    setLoading(true);
    setError(null);
    try {
      const { token } = await login(vals.username.trim(), vals.password);
      setToken(token);
      window.location.reload();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  };

  const onRegister = async (vals: {
    username: string; password: string; confirm: string; invite: string;
  }) => {
    setLoading(true);
    setError(null);
    try {
      const { token } = await register(vals.username.trim(), vals.password, vals.invite.trim());
      setToken(token);
      window.location.reload();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  };

  const onReset = async (vals: {
    username: string; password: string; confirm: string; invite: string;
  }) => {
    setLoading(true);
    setError(null);
    try {
      // 重置成功即下发新会话，直接登录，省去再输一次
      const { token } = await resetPassword(vals.username.trim(), vals.invite.trim(), vals.password);
      setToken(token);
      window.location.reload();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div style={{ minHeight: '100vh', display: 'flex', alignItems: 'center',
                  justifyContent: 'center', background: '#f0f2f5', padding: 16 }}>
      <Card style={{ width: '100%', maxWidth: 400 }}>
        <Title level={3} style={{ marginTop: 0, textAlign: 'center' }}>
          <LockOutlined /> 量化交易平台
        </Title>

        <Tabs
          activeKey={mode}
          onChange={(k) => { setMode(k as Mode); setError(null); }}
          centered
          items={[
            {
              key: 'login',
              label: '登录',
              children: (
                <Form layout="vertical" onFinish={onLogin} requiredMark={false}>
                  <Form.Item name="username" rules={[{ required: true, message: '请输入用户名' }]}>
                    <Input prefix={<UserOutlined />} placeholder="用户名" autoFocus />
                  </Form.Item>
                  <Form.Item name="password" rules={[{ required: true, message: '请输入密码' }]}>
                    <Input.Password prefix={<LockOutlined />} placeholder="密码" />
                  </Form.Item>
                  <Button type="primary" htmlType="submit" block loading={loading}>
                    登录
                  </Button>
                </Form>
              ),
            },
            {
              key: 'register',
              label: '注册',
              children: (
                <Form layout="vertical" onFinish={onRegister} requiredMark={false}>
                  <Form.Item name="username" rules={[
                    { required: true, message: '请输入用户名' },
                    { min: 3, max: 32, message: '用户名 3-32 字符' },
                    { pattern: /^[A-Za-z0-9_-]+$/, message: '只能用字母/数字/下划线/连字符' },
                  ]}>
                    <Input prefix={<UserOutlined />} placeholder="用户名（3-32 字符）" />
                  </Form.Item>
                  <Form.Item name="password" rules={[
                    { required: true, message: '请输入密码' },
                    { min: 6, message: '密码至少 6 位' },
                  ]}>
                    <Input.Password prefix={<LockOutlined />} placeholder="密码（≥6 位）" />
                  </Form.Item>
                  <Form.Item name="confirm" dependencies={['password']} rules={[
                    { required: true, message: '请再次输入密码' },
                    ({ getFieldValue }) => ({
                      validator: (_, v) =>
                        !v || getFieldValue('password') === v
                          ? Promise.resolve()
                          : Promise.reject(new Error('两次密码不一致')),
                    }),
                  ]}>
                    <Input.Password prefix={<LockOutlined />} placeholder="确认密码" />
                  </Form.Item>
                  <Form.Item name="invite" rules={[{ required: true, message: '请输入邀请码' }]}>
                    <Input prefix={<KeyOutlined />} placeholder="邀请码" />
                  </Form.Item>
                  <Button type="primary" htmlType="submit" block loading={loading}>
                    注册并登录
                  </Button>
                </Form>
              ),
            },
            {
              key: 'reset',
              label: '忘记密码',
              children: (
                <Form layout="vertical" onFinish={onReset} requiredMark={false}>
                  <Form.Item name="username" rules={[{ required: true, message: '请输入用户名' }]}>
                    <Input prefix={<UserOutlined />} placeholder="用户名" />
                  </Form.Item>
                  <Form.Item name="password" rules={[
                    { required: true, message: '请输入新密码' },
                    { min: 6, message: '密码至少 6 位' },
                  ]}>
                    <Input.Password prefix={<LockOutlined />} placeholder="新密码（≥6 位）" />
                  </Form.Item>
                  <Form.Item name="confirm" dependencies={['password']} rules={[
                    { required: true, message: '请再次输入新密码' },
                    ({ getFieldValue }) => ({
                      validator: (_, v) =>
                        !v || getFieldValue('password') === v
                          ? Promise.resolve()
                          : Promise.reject(new Error('两次密码不一致')),
                    }),
                  ]}>
                    <Input.Password prefix={<LockOutlined />} placeholder="确认新密码" />
                  </Form.Item>
                  <Form.Item name="invite" rules={[{ required: true, message: '请输入邀请码' }]}>
                    <Input prefix={<KeyOutlined />} placeholder="邀请码（准入凭证）" />
                  </Form.Item>
                  <Button type="primary" htmlType="submit" block loading={loading}>
                    重置密码并登录
                  </Button>
                </Form>
              ),
            },
          ]}
        />

        {error && <Alert type="error" message={error} style={{ marginTop: 12 }} showIcon />}

        <Paragraph type="secondary" style={{ textAlign: 'center', marginTop: 16, marginBottom: 0, fontSize: 12 }}>
          {mode === 'login'
            ? '请使用账号密码登录'
            : '邀请码见服务器 scripts/.quant_invite（安装时会打印）'}
        </Paragraph>
      </Card>
    </div>
  );
}
