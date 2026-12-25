# Albedo Civ（白银纪元）归档说明

`civ`（白银纪元跨时代文明共建 MCP Sidecar）已于 **2026-12-25** 归档，不再随默认配置启动，也不再占用主对话 `eager` 工具定义和 QQ 斜杠指令前缀。

## 归档内容
- `archive/civ/mcp/civ/`：原 `mcp/civ/` 服务端源码、测试与美术图标资源
- `archive/civ/Dockerfile.civ`：原根目录 `Dockerfile.civ`（已同步更新 `COPY` 路径）
- `docker-compose.yml` 中的 `civ-mcp` 服务：已挂入 `profiles: ["archived"]`，并从 `albedo.depends_on` 移除

## 如需重新启用
1. 在 `docker-compose.yml` 所在目录执行：
   ```bash
   docker compose --profile archived up -d --build civ-mcp
   ```
2. 在 `data/yuebai/config.yaml` 的 `mcp:` 中加回 `civ` 条目（建议保持默认 `eager: false` 懒加载，避免常驻占用每轮 Token），按需恢复 `skills/civ_gm.md` 与历史 `./data/civ/` 数据目录。
3. 重启 `albedo` 主进程生效。
