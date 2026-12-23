# Eureka 内网运维台

React、TypeScript、Vite 和 Ant Design。Ant Design 提供表格、过滤器、排版及状态展示；此工具不需要 React 的服务端框架或独立 Node 服务。Vite 仅在构建阶段使用，产物由 Eureka API 在 `/admin/` 提供。权限由同源后端处理；页面不存储登录令牌、不写入线上数据、不回放请求。

```sh
npm ci
npm run build
```

默认查看近 24 小时，可切换 7/30 天。列表每页只取 25 条，详情按需加载。请求都指向 `/admin/api/`；记录时间用北京时间展示。模型未报告 token 和未知业务终态不会被展示为 0 或成功；P95 以 API 提供的实际测量范围为准。使用真实 API 和权限配置测试；仓库不附带可在生产页面切换的假数据。

构建生成的 `dist/` 及 `node_modules/` 不提交。
