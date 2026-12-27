import { DatePicker } from 'antd';
import type { CSSProperties } from 'react';
import type { DateRange, RangePreset } from './dateRanges';

const { RangePicker } = DatePicker;

interface Props {
  value: DateRange;
  onChange: (range: DateRange) => void;
  presets: RangePreset[];
  style?: CSSProperties;
}

export default function DateRangePicker({ value, onChange, presets, style }: Props) {
  return (
    <RangePicker
      value={value}
      presets={presets}
      allowClear={false}
      style={style}
      onChange={(vals) => { if (vals && vals[0] && vals[1]) onChange([vals[0], vals[1]]); }}
    />
  );
}
