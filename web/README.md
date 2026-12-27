# Web 前端

React + TypeScript + Vite，界面用 Ant Design，图表用 Plotly。

```bash
npm install
npm run dev       # http://localhost:5173，/api 代理到 http://localhost:8000
npm run build     # 产物在 dist/，后端会直接托管
npm run lint
```

接口调用集中在 `src/api/client.ts`，页面在 `src/pages/`。
