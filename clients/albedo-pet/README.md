# Albedo Desktop Pet (`albedo-pet`)

超轻量、通用、纯 GPU 渲染（Direct2D + DirectComposition）的 Windows 桌面宠物客户端，零 WebView、零 OpenGL、零内置 Web 服务器（二进制 ~0.8–1 MB，内存 ~15–20 MB，CPU <1%）。

任何 2D 分层角色只要按统一目录格式提供 `manifest.json` + `assets/*.png` 即可直接加载，并可直连 Albedo `pet-mcp` 实现桌面双向聊天、主动搭话、换装与表情联动。

## 目录结构

```text
clients/albedo-pet/
├── Cargo.toml
├── config.example.toml
└── src/
    ├── main.rs               # 极简入口
    ├── config.rs             # 通用配置 & 角色包自动发现
    ├── manifest.rs           # 角色包 Schema（元数据、热区、换装预设、表情、图层）
    ├── math.rs               # 2D 仿射矩阵、弹簧物理、视口坐标映射
    ├── hub.rs                # 进程内状态/事件总线（无 HTTP 端口占用）
    ├── ws_client.rs          # Albedo pet-mcp 反向 WebSocket 客户端
    ├── engine/
    │   ├── mod.rs            # 通用角色物理引擎与图层可见性规则
    │   └── d2d_render.rs     # Direct2D GPU 渲染（曲线网格变形、脸型遮罩、果冻眼、连续嘴）
    └── platform/
        ├── d2d_host.rs       # D3D11 + Direct2D + DirectComposition 透明交换链与 DirectWrite 气泡
        └── win_ui.rs         # Win32 窗口、动态右键菜单、系统托盘、原生中文输入法聊天弹窗
```

## 快速制作你自己的角色包（Character Pack）

在 `albedo-pet.exe` 同级目录放入 `character/`（或在 `config.toml` 指定 `character_dir = "characters/my_char"`）：

```text
character/
├── manifest.json
└── assets/
    ├── head_base.png
    ├── eye_sclera_L.png
    ├── ...
```

`manifest.json` 支持可选的 `"meta"` 字段（省略时也会从图层几何自动推断）：

```json
{
  "meta": {
    "id": "my_char",
    "name": "你的角色名",
    "eyeAnchor": { "x": 755, "y": 463 },
    "hitboxes": {
      "head": { "x0": 560, "y0": 150, "x1": 952, "y1": 540, "particleX": 756, "particleY": 250 },
      "earL": { "x0": 520, "y0": 75, "x1": 695, "y1": 310, "particleX": 610, "particleY": 180 },
      "earR": { "x0": 817, "y0": 75, "x1": 992, "y1": 310, "particleX": 900, "particleY": 180 }
    },
    "presets": [
      { "id": "default", "label": "默认服装", "hair": "default", "outfit": "default", "proPrefix": "" },
      { "id": "casual", "label": "日常常服", "hair": "casual", "outfit": "casual", "proPrefix": "c" }
    ],
    "moods": [
      { "id": "happy", "label": "开心" },
      { "id": "cat", "label": "猫猫嘴" },
      { "id": "surprised", "label": "惊讶" },
      { "id": "neutral", "label": "平静" }
    ],
    "features": { "ears": true, "tail": true, "acc": true }
  },
  "canvas": { "width": 1512, "height": 2688 },
  "neckPivot": { "x": 756, "y": 600 },
  "waistPivot": { "x": 756, "y": 1080 },
  "layers": [ ... ],
  "proSprites": { ... }
}
```

图层 `group` 通用命名约定：
- `shared` / `common`：所有装扮共享图层
- `<preset>_hair` / `<preset>_ear` / `<preset>_acc`：跟随当前 `hair`
- `<preset>_outfit` / `<preset>_tail` / `<preset>_doll`：跟随当前 `outfit`

## OBS 透明窗口采集（无需 Web / 无需绿幕）

1. 默认已开启 `obs_window_mode = true`（也可在桌宠右键菜单随时勾选 **OBS 窗口采集可见**）。
2. 在 OBS 中添加 **来源 -> 窗口采集（Window Capture）**：
   - 窗口选择：`Albedo Pet - <角色名>`
   - 采集方式选择：**Windows 10（1903 及以上）**（WGC 自动保留 DirectComposition 透明 Alpha 通道）
   - 取消勾选「捕获光标」即可！
3. 直播时如果不希望对话气泡出现在画面里，右键勾选 **直播纯净模式（隐藏气泡）** 即可。

## 快捷键与交互

- 左键拖拽移动位置 / 滚轮缩放 / 像素级透明穿透
- 双击或反复抚摸头部：摸头互动（触发笑眼、腮红、呆毛与爱心粒子）
- 鼠标轻拂或点击耳朵热区：Q 弹抖耳
- `Enter` / `T`：打开桌面聊天框
- `1`–`9`：切换 `manifest.json` 中定义的表情
- `S`：轮换 `manifest.json` 中的装扮预设
- `P` / `E` / `B`：摸头 / 抖耳 / 果冻眨眼
