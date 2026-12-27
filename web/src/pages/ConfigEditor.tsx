import { useState } from 'react';
import { Button, Input, InputNumber, Slider, Switch, Alert } from 'antd';
import { createConfig } from '../api/client';
import type { ParamMeta } from '../api/client';

interface Props {
  strategyId: string;
  strategyVersion: number;
  paramsSchema: ParamMeta[];
  initialValues?: Record<string, number | boolean>;
  onSaved: () => void;
}

export default function ConfigEditor({ strategyId, strategyVersion, paramsSchema, initialValues, onSaved }: Props) {
  const [configName, setConfigName] = useState('');
  const [note, setNote] = useState('');
  const [values, setValues] = useState<Record<string, number | boolean>>(() => {
    if (initialValues) return { ...initialValues };
    const defaults: Record<string, number | boolean> = {};
    paramsSchema.forEach((p) => { defaults[p.arg] = p.default; });
    return defaults;
  });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const updateValue = (arg: string, val: number | boolean) => {
    setValues((prev) => ({ ...prev, [arg]: val }));
  };

  const hasValidationError = paramsSchema.some((p) => {
    const v = values[p.arg];
    if (typeof v === 'number') {
      if (p.min !== undefined && v < p.min) return true;
      if (p.max !== undefined && v > p.max) return true;
    }
    return false;
  });

  const handleSave = async () => {
    if (!configName.trim()) {
      setError('请输入配置名称');
      return;
    }
    setSaving(true);
    setError('');
    try {
      await createConfig(strategyId, {
        strategy_version: strategyVersion,
        config_name: configName.trim(),
        params: values as Record<string, number | boolean>,
        note: note.trim(),
      });
      onSaved();
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : '保存失败';
      setError(msg);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div>
      <div style={{ marginBottom: 16 }}>
        <label>配置名称</label>
        <Input
          value={configName}
          onChange={(e) => setConfigName(e.target.value)}
          placeholder="例如：稳健版、激进版"
          style={{ marginTop: 4 }}
        />
      </div>

      {paramsSchema.map((p) => (
        <div key={p.arg} style={{ marginBottom: 16 }}>
          <label>{p.label}: {String(values[p.arg])}</label>
          {p.type === 'bool' ? (
            <div style={{ marginTop: 4 }}>
              <Switch
                checked={values[p.arg] as boolean}
                onChange={(v) => updateValue(p.arg, v)}
              />
            </div>
          ) : p.ui_type === 'slider' || (p.min !== undefined && p.max !== undefined) ? (
            <Slider
              min={p.min}
              max={p.max}
              step={p.step ?? (p.type === 'int' ? 1 : 0.01)}
              value={values[p.arg] as number}
              onChange={(v) => updateValue(p.arg, v)}
            />
          ) : (
            <InputNumber
              value={values[p.arg] as number}
              onChange={(v) => v !== null && updateValue(p.arg, v)}
              step={p.step ?? (p.type === 'int' ? 1 : 0.001)}
              min={p.min}
              max={p.max}
              style={{ width: '100%', marginTop: 4 }}
            />
          )}
        </div>
      ))}

      <div style={{ marginBottom: 16 }}>
        <label>备注（可选）</label>
        <Input.TextArea
          value={note}
          onChange={(e) => setNote(e.target.value)}
          rows={2}
          placeholder="本次参数调整的原因"
          style={{ marginTop: 4 }}
        />
      </div>

      {error && <Alert title={error} type="error" showIcon style={{ marginBottom: 16 }} />}

      <Button
        type="primary"
        onClick={handleSave}
        loading={saving}
        disabled={hasValidationError || !configName.trim()}
      >
        保存配置
      </Button>
    </div>
  );
}
