import plotlyFactory from 'react-plotly.js/factory';
import Plotly from 'plotly.js-dist-min';

/**
 * 全站唯一的 Plotly 组件来源。**不要写 `import Plot from 'react-plotly.js'`。**
 *
 * 两个坑，都踩过：
 *
 * 1. `react-plotly.js` 是纯 CJS 包（package.json 只有 main，没有 module/exports），
 *    Vite 的 interop 会把默认导入解析成 `{ default: Component }` **对象**。把对象
 *    当组件渲染 → React #130 "Element type is invalid... got: object" → 整页白屏。
 *    下面的 `.default || factory` 就是为消化这层 interop。
 *
 * 2. 顶层入口的 peer 依赖是**完整版** `plotly.js`（~4MB），而本项目用的是
 *    `plotly.js-dist-min`。走顶层导入会把两份 plotly 一起打进 bundle。
 *    factory 模式让我们显式注入 dist-min，只打一份。
 *
 * 这段 interop 代码原先在几个图表组件里各抄了一份，其中一处抄错就白屏了。
 * 收敛到这里，新增图表直接 `import Plot from './plotly'` 即可。
 */
const createPlotlyComponent =
  (plotlyFactory as unknown as { default: typeof plotlyFactory }).default || plotlyFactory;

const Plot = createPlotlyComponent(Plotly);

export default Plot;
