import { useEffect, useState } from 'react';

// 移动端断点：< 768px（与 antd md 一致）。
const MOBILE_QUERY = '(max-width: 767px)';

/**
 * 是否为移动端视口。基于 matchMedia，初值同步取自当前窗口，避免首屏闪烁；
 * 监听 change 事件以响应旋屏/窗口缩放。
 */
export function useIsMobile(): boolean {
  const [isMobile, setIsMobile] = useState(
    () => typeof window !== 'undefined' && window.matchMedia(MOBILE_QUERY).matches,
  );

  useEffect(() => {
    const mq = window.matchMedia(MOBILE_QUERY);
    const handler = (e: MediaQueryListEvent) => setIsMobile(e.matches);
    mq.addEventListener('change', handler);
    setIsMobile(mq.matches);
    return () => mq.removeEventListener('change', handler);
  }, []);

  return isMobile;
}
