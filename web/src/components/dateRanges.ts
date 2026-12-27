import dayjs from 'dayjs';
import type { Dayjs } from 'dayjs';

export type DateRange = [Dayjs, Dayjs];

export interface RangePreset {
  label: string;
  value: () => DateRange;
}

// 预设 value 用函数，点击时按当下计算
const rangeOf = (n: number, unit: 'day' | 'month' | 'year') =>
  (): DateRange => [dayjs().subtract(n, unit), dayjs()];

// 数据页：默认最近一周
export const DATA_DEFAULT_RANGE = rangeOf(7, 'day');
export const DATA_RANGE_PRESETS: RangePreset[] = [
  { label: '近一周', value: rangeOf(7, 'day') },
  { label: '近一月', value: rangeOf(1, 'month') },
  { label: '近三月', value: rangeOf(3, 'month') },
  { label: '近半年', value: rangeOf(6, 'month') },
  { label: '近一年', value: rangeOf(1, 'year') },
];

// 回测：默认最近两年
export const BACKTEST_DEFAULT_RANGE = rangeOf(2, 'year');
export const BACKTEST_RANGE_PRESETS: RangePreset[] = [
  { label: '近三月', value: rangeOf(3, 'month') },
  { label: '近半年', value: rangeOf(6, 'month') },
  { label: '近一年', value: rangeOf(1, 'year') },
  { label: '近两年', value: rangeOf(2, 'year') },
  { label: '近三年', value: rangeOf(3, 'year') },
  { label: '近五年', value: rangeOf(5, 'year') },
];
