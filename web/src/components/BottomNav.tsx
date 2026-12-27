import type { ReactNode } from 'react';

export interface BottomNavItem {
  key: string;
  icon: ReactNode;
  label: string;
}

interface Props {
  items: BottomNavItem[];
  activeKey: string;
  onChange: (key: string) => void;
}

/** 移动端底部固定 Tab 栏。仅在窄屏渲染（由调用方按断点控制）。 */
export default function BottomNav({ items, activeKey, onChange }: Props) {
  return (
    <nav
      style={{
        position: 'fixed',
        bottom: 0,
        left: 0,
        right: 0,
        display: 'flex',
        background: '#fff',
        borderTop: '1px solid #f0f0f0',
        boxShadow: '0 -2px 8px rgba(0, 0, 0, 0.06)',
        zIndex: 100,
        paddingBottom: 'env(safe-area-inset-bottom)',
      }}
    >
      {items.map((it) => {
        const active = it.key === activeKey;
        return (
          <button
            key={it.key}
            type="button"
            onClick={() => onChange(it.key)}
            style={{
              flex: 1,
              height: 56,
              border: 'none',
              background: 'none',
              cursor: 'pointer',
              display: 'flex',
              flexDirection: 'column',
              alignItems: 'center',
              justifyContent: 'center',
              gap: 2,
              padding: 0,
              color: active ? '#1677ff' : '#8c8c8c',
              fontSize: 11,
            }}
          >
            <span style={{ fontSize: 20, lineHeight: 1 }}>{it.icon}</span>
            <span>{it.label}</span>
          </button>
        );
      })}
    </nav>
  );
}
