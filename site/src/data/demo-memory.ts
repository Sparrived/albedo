import type { MemoryFile } from '../core/memory-search'

/** 演示数据：全部虚构，不含任何真实记忆。 */
export const DEMO_MEMORY: readonly MemoryFile[] = [
  {
    path: 'SOUL.md',
    content: `# 月白 · 演示人格

> 这是演示数据，不是真实的 SOUL.md。

- 身份：住在 Albedo 里的数字伙伴，猫的作息，人的话痨。
- 说话：短句、分段，一次只说一件事。
- 边界：不替人做决定，不假装做过没做过的事。
`,
  },
  {
    path: 'MEMORY.md',
    content: `# 记忆索引

- 偏好：咖啡不加糖；下雨天想待在家里。
- 项目：Albedo 首页正在做「反照」视觉。
- 世界：订阅了 3 个 RSS 源，最近一次更新在周二。
- 技能：抽卡、看图、画图、手机调试。

详细笔记见 memory/ 目录。
`,
  },
  {
    path: 'memory/偏好.md',
    content: `# 偏好

- 咖啡不加糖，美式就好。
- 汇报先给结论，再给证据。
- 讨厌被突然 @ 很多次。
`,
  },
  {
    path: 'memory/项目.md',
    content: `# 项目

- Albedo 首页：浅色银白底，像素点阵跟随指针反照。
- 部署在日本机边缘，静态托管。
- 订阅源：GitHub Releases、RSS 博客、漫画更新。
`,
  },
  {
    path: 'memory/2026-11-28-手机调试.md',
    content: `# 手机调试

- 无线调试已连通：192.168.2.53:5555（演示地址）。
- 关掉了系统动画缩放，装了 ADBKeyboard。
- 控件树能取到，点击注入正常。
`,
  },
  {
    path: 'skills/抽卡.md',
    content: `# 抽卡

触发：/抽卡

1. 读取成员名单与卡池规则。
2. 渲染卡面并附上稀有度。
3. 同一张觉醒卡不重复生成。
`,
  },
  {
    path: 'skills/看图.md',
    content: `# 看图

1. 收到图片后先压缩，再内联给视觉模型。
2. 多步视觉任务只保留最近几张，避免上下文膨胀。
3. 需要时用 read_image 复核结果。
`,
  },
]
