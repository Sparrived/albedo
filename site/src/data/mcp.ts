export interface McpServer {
  name: string
  file: string
  desc: string
  points: readonly string[]
  sample: string
}

/** 通过标准 MCP 接入的外部能力（mcp/ 目录，Streamable HTTP）。 */
export const MCP_SERVERS: readonly McpServer[] = [
  {
    name: 'browser',
    file: 'mcp/browser_mcp.py',
    desc: '基于 Playwright Chromium 的真实浏览器。',
    points: ['带编号的可交互元素快照', '批量操作链，另有坐标点击兜底', '持久化浏览器配置，空闲自动关闭'],
    sample: 'snapshot() → [e1] 搜索 [e2] 登录',
  },
  {
    name: 'hermes',
    file: 'mcp/hermes_mcp.py',
    desc: '宿主机运维伙伴桥接，只依赖 Python 标准库。',
    points: ['主人请求：完整协作', '其他人的请求：只读提示加安全模式', '权限只来自可信请求头，不信工具参数'],
    sample: 'dispatch(task="检查磁盘余量")',
  },
  {
    name: 'phone',
    file: 'mcp/phone_mcp.py',
    desc: 'Android 真机操作：uiautomator2 加无线 ADB。',
    points: ['双通道读屏：编号快照、文本与截图', '一次调用最多串 15 步操作', '中文输入、自动重连、敏感应用黑名单'],
    sample: 'batch(actions=[tap(ref="e3"), tap(text="确定")])',
  },
  {
    name: 'gacha',
    file: 'mcp/gacha/server.py',
    desc: '群友图鉴：抽卡、收藏、交换、升星与觉醒。',
    points: ['复用旧版 SQLite 状态机与 Pillow 卡面渲染', '只读 state.db 取成员统计与高光时刻', '卡面落盘到 $HOME，直接用 send_message 发送'],
    sample: 'gacha(action="draw")',
  },
]
