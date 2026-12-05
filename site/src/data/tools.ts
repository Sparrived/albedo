export type CategoryId = 'local' | 'memory' | 'doc' | 'web' | 'qq'

export interface Category {
  id: CategoryId
  label: string
}

export interface ToolItem {
  name: string
  cat: CategoryId
  desc: string
  sample: string
}

export const CATEGORIES: readonly Category[] = [
  { id: 'local', label: '本地算力与文件' },
  { id: 'memory', label: '记忆与节律' },
  { id: 'doc', label: '文档与多模态' },
  { id: 'web', label: '互联网与订阅' },
  { id: 'qq', label: 'QQ 原生操作' },
]

export const TOOLS: readonly ToolItem[] = [
  { name: 'bash', cat: 'local', desc: '在受控的 $HOME 内运行 Python / Shell 脚本。', sample: 'bash(command="python3 analyze.py data.csv")' },
  { name: 'background_exec', cat: 'local', desc: '后台异步执行长任务，结束时以事件回调唤醒。', sample: 'background_exec(command="go test ./...", notify=true)' },
  { name: 'file_read', cat: 'local', desc: '读取 $HOME 内的文件。', sample: 'file_read(path="notes/todo.md")' },
  { name: 'file_write', cat: 'local', desc: '写入或覆盖 $HOME 内的文件。', sample: 'file_write(path="out/report.md", content="…")' },
  { name: 'file_list', cat: 'local', desc: '列出目录内容。', sample: 'file_list(path="memory")' },
  { name: 'memory_read', cat: 'memory', desc: '读取个人记忆（Markdown）。', sample: 'memory_read(path="MEMORY.md")' },
  { name: 'memory_write', cat: 'memory', desc: '写入个人记忆。', sample: 'memory_write(path="memory/偏好.md", content="…")' },
  { name: 'search_history', cat: 'memory', desc: '检索过往归档：SQLite FTS5 + 中文子串回退。', sample: 'search_history(query="咖啡")' },
  { name: 'schedule_wake', cat: 'memory', desc: '自主预约未来的唤醒时刻。', sample: 'schedule_wake(at="2026-12-06T09:30:00+08:00", note="看看订阅更新")' },
  { name: 'cancel_wake', cat: 'memory', desc: '取消已预约的唤醒。', sample: 'cancel_wake(id="wake-3")' },
  { name: 'read_document', cat: 'doc', desc: '直读 PDF / Word / Excel / PPT / Markdown / CSV / JSON。', sample: 'read_document(path="docs/spec.pdf")' },
  { name: 'read_image', cat: 'doc', desc: '识图：把图片交给多模态模型。', sample: 'read_image(path="mcp_media/shot.jpg")' },
  { name: 'generate_image', cat: 'doc', desc: '生图，可透传清晰度与分辨率。', sample: 'generate_image(prompt="银白的月光", size="1024x1024")' },
  { name: 'manage_portraits', cat: 'doc', desc: '管理人物立绘参考库，保持画风一致。', sample: 'manage_portraits(action="list")' },
  { name: 'web_search', cat: 'web', desc: '网页搜索：Tavily / SearXNG / DuckDuckGo。', sample: 'web_search(query="Go SQLite FTS5")' },
  { name: 'web_fetch', cat: 'web', desc: '抓取网页正文。', sample: 'web_fetch(url="https://example.com/post")' },
  { name: 'manage_subscriptions', cat: 'web', desc: '自主增删 RSS / Atom / GitHub Releases 订阅。', sample: 'manage_subscriptions(action="add", url="https://…/releases.atom")' },
  { name: 'browse_world_feed', cat: 'web', desc: '翻看订阅源的最新内容。', sample: 'browse_world_feed(limit=5)' },
  { name: 'qq_action', cat: 'qq', desc: '群成员、用户信息、群文件下载、历史记录、点赞。', sample: 'qq_action(action="group_files", group_id="…")' },
  { name: 'send_message', cat: 'qq', desc: '发送多模态消息：多气泡分段、图片、文件、引用、@。', sample: 'send_message(text="收到", images=["~/out/chart.png"])' },
]
