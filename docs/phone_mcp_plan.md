# Albedo Phone Use MCP（Redmi Note 13 Pro / HyperOS / Android 16）实施方案

> 本文档面向接手实施的 AI / 开发者，包含完整的硬件前置准备、架构设计、MCP 协议约定、安全护栏、文件清单与验收步骤。实施前无需猜测 Albedo 现有规范，可直接按本方案落地。

---

## 0. 实施状态与对本文的更正（2026-11-28 前置实验后）

> 真机前置实验已在本机（Windows）完成，原始记录见 §6。开发 `phone_mcp.py` 之前先读本节，再读 §3。

**进度**

| 阶段 | 状态 |
| :--- | :--- |
| 手机端 adb 可做的前置（连通、无线调试、注入权限、动画、ADBKeyboard、息屏/唤醒） | ✅ 已完成并验证（§6.2、§6.3、§6.5） |
| 本机 Python 调试环境（`uiautomator2` 3.7.1 等） | ✅ 已完成并验证（§6.4） |
| 手机端仅能人工做的项 | ⏳ 仅剩「80% 充电保护」「清理隐私账号」（§6.7） |
| `phone_mcp.py` / `Dockerfile.phone` / `docker-compose.yml` / 单测 | ✅ 已完成并通过（`mcp/test_phone_mcp.py` 6/6 全绿） |
| 服务器 `192.168.2.181` 侧部署（`albedo-phone` 容器、`adb_keys`、`config.yaml`、`MEMORY.md`） | ✅ 已部署并验证 |

**对原文的更正（以实验为准）**

1. **§2.2.3**：当前 `ADBKeyboard.apk`（仓库 commit `d7b2728`，versionName 2.0，targetSdk 33）**不需要** `--bypass-low-target-sdk-block`，普通 `adb install -r` 即可。
2. **§3.2 mDNS 兜底只对方式 B 有效**：`adb tcpip 5555` 模式下 `adb mdns services` 输出为空，不要指望它找回 tcpip 设备；tcpip 模式的恢复手段只有重新 `adb connect <PHONE_IP>:5555`。
3. **§2.1.3 静态 DHCP 非必须**：当前直接使用 `192.168.2.53:5555`，详见 §6.6。
4. **锁屏状态判断**：`locksettings get-disabled` 与 `dumpsys trust` 的 `deviceLocked` 在 HyperOS 上**不可信**（密码已关闭仍返回 `false` / `0`）。判断锁屏用 `dumpsys window` 中的 `mDreamingLockscreen`。
5. **验证 ADBKeyboard 输入**：`Broadcast completed: result=0` 只表示系统收下了广播，不代表文字已写入，必须回读输入框 `text`；`ADB_INPUT_TEXT` 的 extra 名是 `msg`（不是 `text`）。
6. **不要执行 `python -m uiautomator2 init`**（原文已说明，此处再次强调），`u2.connect()` 直接可用。

---

## 1. 背景与现状（已验证）

- **项目仓库**：`/mnt/d/Code/albedo`（Go 编写，单一事件循环，MCP 客户端位于 `internal/mcp/client.go`）
- **部署服务器**：`192.168.2.181`（CentOS Stream 10 虚拟机，4 vCPU / 39G RAM / 无 `/dev/kvm` / 无 `binderfs`），部署目录 `/root/albedo`
- **已有端口规划（均绑定 `127.0.0.1`）**：
  - `8930`：Albedo Webhook Sensor
  - `8931`：`albedo-browser`（Browser Use MCP，`mcp/browser_mcp.py`）
  - `8932`：`albedo-hermes-mcp.service`（宿主机 Hermes MCP，`mcp/hermes_mcp.py`）
  - **`8933`（本次分配）**：**`albedo-phone`（Phone Use MCP，`mcp/phone_mcp.py`）**
- **Albedo 原生 MCP 能力（无需改动 Go 核心即可直接享用）**：
  - `internal/mcp/client.go` 已原生支持 Streamable HTTP（`POST /mcp`，JSON-RPC 2.0）；
  - 已原生解析 MCP `{"type": "image", "data": "<base64>", "mimeType": "image/jpeg"}` 图片块，自动落盘至 `~/mcp_media/` 并直接送入多模态视觉模型，同时把本地路径提示给月白以便 `send_message(images=[...])` 发到 QQ 群；
  - 每次 `tools/call` 会自动注入不可伪造的可信请求头：`X-Albedo-Master`（`"1"`/`"0"`）、`X-Albedo-Channel`、`X-Albedo-Actor`（参考 `mcp/hermes_mcp.py` 的鉴权写法）。
- **目标真机**：**Redmi Note 13 Pro**（Android 16 / HyperOS，1220×2712，Type-C，原生支持 Android 无线调试与 80% 充电保护）。

---

## 2. 阶段一：Redmi Note 13 Pro 手机端准备（需人工操作一次）

### 2.1 手机设置清单（小米 HyperOS + Android 16 实操要点）
1. **清理隐私、锁屏与电池保护**：
   - 退出个人微信、支付宝、银行、主手机号等隐私账号；
   - `设置 → 指纹、人脸与密码`：将锁屏密码设为 **关闭/无**（让月白亮屏即可操作）；
   - `设置 → 省电与电池 → 电池保护`：开启 **80% 充电上限保护**（适合长期插电运行）。
2. **开启开发者选项与小米必开三件套**：
   - `设置 → 我的设备 → 全部参数与信息`：连续点击 **「OS 版本」7 次**；
   - 返回 `设置 → 更多设置 → 开发者选项`，打开：
     - **USB 调试** = 开
     - **USB 安装** = 开
     - **USB 调试（安全设置）** = **必须打开**（不开的话小米会拦截一切自动化点击/滑动并报 `INJECT_EVENTS` 权限拒绝）；
       - *国行小米提示*：首次拨动「USB 调试（安全设置）」和「USB 安装」时，HyperOS 会要求登录小米账号并插一张 SIM 卡做一次校验；**借主手机 SIM 卡插 1 分钟把开关打开后再拔出即可，开关会保持生效**；
     - 关闭 **「监控 ADB 安装应用」**（如有）；
     - 窗口 / 过渡 / 动画程序时长缩放 = **关闭**（加快操作响应）。
3. **固定局域网 IP**：
   - 连上与 `192.168.2.181` 同局域网的 Wi-Fi，在路由器为该手机绑定静态 DHCP IP（记为 `<PHONE_IP>`）。
     - ⚠️ 2026-11-28 实测**非必须**，当前直接使用 `192.168.2.53`，见 §6.6。
4. **开启无线调试（两种方式任选其一）**：
   - **方式 A（最省心，固定 `5555` 端口，推荐）**：用普通 Type-C 线插电脑一次，执行 `adb tcpip 5555` 后拔线；只要手机不重启，端口永远固定为 `<PHONE_IP>:5555`（Wi-Fi 重连也不会变端口）。
   - **方式 B（纯免数据线，原生无线调试）**：在开发者选项打开 **「无线调试」** → 点击 **「使用配对码配对设备」**，直接在 `192.168.2.181` 执行 `adb pair <PHONE_IP>:<配对端口> <6位配对码>`，再 `adb connect <PHONE_IP>:<连接端口>`。
     - *注意*：方式 B 在 Wi-Fi 断开重连或重启后 `<连接端口>` 会随机变化，因此 `phone_mcp.py` 需内置 `adb mdns services`（`_adb-tls-connect._tcp`）自动发现重连兜底。
     - ⚠️ 2026-11-28 实测：`adb tcpip 5555` 模式下 `adb mdns services` **为空**，该兜底仅对方式 B 有意义；tcpip 模式只需 `adb connect <PHONE_IP>:5555`，见 §6.6。

### 2.2 首次服务器授权与中文输入法安装
1. 在 `192.168.2.181` 创建持久化 ADB 密钥目录 `/root/albedo/data/adb_keys`（挂载至容器 `/root/.android`，防止重建容器丢失配对与 RSA 授权）；
2. 容器/宿主机使用 **新版 `adb`（platform-tools ≥ 34 / 1.0.41）**，保证支持 `adb pair`、`adb mdns` 与 `--bypass-low-target-sdk-block`；
3. 安装中文输入法 **ADBKeyboard**（解决原生 `adb shell input text` 不支持中文的问题）：
   - **Android 14–16 必加参数**（旧版 `ADBKeyboard.apk` 的 `targetSdk < 23`，不加参数会报 `INSTALL_FAILED_DEPRECATED_SDK_VERSION`）：
     ```bash
     adb install --bypass-low-target-sdk-block -r ADBKeyboard.apk
     adb shell ime enable com.android.adbkeyboard/.AdbIME
     adb shell ime set com.android.adbkeyboard/.AdbIME
     ```
   - ⚠️ 2026-11-28 实测：上游 APK 已是 targetSdk 33，**不需要** `--bypass-low-target-sdk-block`；APK 校验值与安装记录见 §6.3。
   - 验收：`adb shell am broadcast -a ADB_INPUT_B64 --es msg "$(printf '月白测试' | base64 -w0)"`（需先聚焦一个输入框；`result=0` 不代表写入成功，要回读输入框文字）
   - 在手机 `设置 → 应用设置 → 应用管理 → ADB Keyboard` 将省电策略设为 **无限制**。
4. **`uiautomator2` 版本要求（Android 16 关键！）**：
   - 必须安装 **`uiautomator2>=3.2.0`**（v3.x 已彻底移除旧版易在 Android 15/16 上失效的 `atx-agent` 后台守护进程，改由 `u2.jar` 直接通过 ADB 运行，**不要**执行已废弃的 `python -m uiautomator2 init`）。

---

## 3. 阶段二：`phone-mcp` 服务设计

### 3.1 新增与修改文件清单
| 文件 | 用途 |
| :--- | :--- |
| `mcp/phone_mcp.py` | 独立 Phone Use MCP 服务端（参考 `mcp/browser_mcp.py` 的 Starlette Streamable HTTP + JSON-RPC 2.0 架构） |
| `Dockerfile.phone` | 轻量镜像（新版 `adb` / `platform-tools` + `uiautomator2>=3.2.0`、`adbutils`、`pillow`、`starlette`、`uvicorn`） |
| `docker-compose.yml` | 新增 `phone-mcp` 服务（`container_name: albedo-phone`，`network_mode: host`，挂载 `./data/adb_keys:/root/.android`） |
| `mcp/test_phone_mcp.py` | 单元测试（控件树裁剪、包名黑名单、权限分层、mDNS 解析、Base64 文本编码、JSON-RPC 协议） |
| `/root/albedo/.env`（仅服务器） | 注入 `ALBEDO_PHONE_ADB_TARGET=<PHONE_IP>:5555`（或留空启用 mDNS 自动发现）、`ALBEDO_PHONE_MCP_TOKEN=<随机32字节hex>` |
| `/root/albedo/data/yuebai/config.yaml`（仅服务器） | `mcp_servers` 新增 `phone` 条目（`url: http://127.0.0.1:8933/mcp` + Bearer Header） |
| `/root/albedo/data/yuebai/MEMORY.md`（仅服务器） | 简短记录月白有一台自己的 Redmi Note 13 Pro 手机，空闲或被拜托时可以用 `phone_*` 刷一刷 |

### 3.2 连接与稳定性机制
- **主引擎**：`uiautomator2>=3.2.0`（通过 `adbutils` 连接手机，直接走 `u2.jar` 实现快速抓取控件树与截屏，兼容 Android 16）；
- **自动重连与 mDNS 兜底**：
  - 每次调用前检查设备在线状态，断连时先尝试 `adb connect <PHONE_ADB_TARGET>`（超时 5s）；
  - 若固定端口连接失败，自动扫描 `adb mdns services` 中同 IP 的 `_adb-tls-connect._tcp` 端点并重连（兼容免线原生无线调试端口漂移）；
  - 仍离线时返回清晰可读提示（如 `"手机暂时离线，请检查 Wi-Fi 或重新开启无线调试"`），绝不让进程崩溃；
  - 若 `uiautomator2` 截图或点击异常，自动降级到 `adb shell screencap -p` / `adb shell input tap`。
- **闲置自动息屏（防烧屏 & 省电）**：
  - 默认 `PHONE_IDLE_SLEEP_SECONDS=300`（5 分钟无工具调用自动发送 `KEYCODE_SLEEP` / `223` 息屏）；
  - 收到任意新工具调用时自动检测亮屏状态，息屏则先 `KEYCODE_WAKEUP`（`224`）+ 短等待后再执行。
- **全局串行锁**：使用 `asyncio.Lock()` 保证同一时间只执行一个手机动作，避免并发点击错乱。

### 3.3 MCP 工具集（共 8 个，Albedo 注册后自动带 `phone_` 前缀）

参考 `mcp/browser_mcp.py` 的「**结构化 ref 快照 + 视觉截屏双通道**」模式，避免纯 VLM 盲猜坐标：

1. **`screen`**（参数：`include_image: bool = true`, `max_refs: int = 80`）
   - 抓取 `dump_hierarchy()` XML，过滤掉不可见/零尺寸/屏幕外节点；
   - 保留可点击（`clickable`）、可编辑（`editable`/`EditText`）、可滚动（`scrollable`）及带有效 `text`/`content-desc` 的节点，分配 `[e1]...[eN]` 并缓存 `(ref -> center_x, center_y, bounds, class, text)`；
   - 同时抓取屏幕截图，用 Pillow 等比缩放到宽度 **≤ 540px**、转为 **JPEG（quality=72）**（约 30–60KB，省视觉 Token），作为 MCP `image` content block 与文本快照一起返回。
2. **`tap`**（参数：`ref?: str`, `x?: int`, `y?: int`, `long_press?: bool = false`, `wait_ms?: int = 1000`, `include_image?: bool = true`）
   - 优先按 `ref` 查缓存中心坐标点击，也支持绝对坐标兜底；等待 `wait_ms` 后返回最新 `screen`。
3. **`swipe`**（参数：`direction?: "up"|"down"|"left"|"right"`, `x1/y1/x2/y2?: int`, `distance?: float = 0.6`, `duration_ms?: int = 350`, `include_image?: bool = true`）
   - 刷信息流 / 翻短视频 / 下拉刷新，完成后返回最新 `screen`。
4. **`type`**（参数：`text: str`, `ref?: str`, `clear?: bool = false`, `enter?: bool = false`）
   - 如传 `ref` 先点击聚焦；`clear=true` 先发 `ADB_CLEAR_TEXT`；通过 `ADBKeyboard` 的 `ADB_INPUT_B64` 广播写入完整 UTF-8 中文/Emoji；`enter=true` 追加 `KEYCODE_ENTER`（`66`）。
5. **`key`**（参数：`name: "back"|"home"|"recents"|"enter"|"wake"|"sleep"|"volume_up"|"volume_down"`）
   - 发送对应 Android KeyEvent。
6. **`app`**（参数：`action: "list"|"open"|"stop"|"current"`, `query?: str`）
   - `list`：列出已安装的第三方 App（包名 + 常用别名映射，排除黑名单）；
   - `open`：支持按常见中文名（如 `B站`、`小红书`、`微博`、`知乎`、`网易云`、`酷安`、`TapTap`）或包名启动，严格校验黑名单；
   - `stop`：`am force-stop <pkg>`（同样校验黑名单）；
   - `current`：返回当前前台包名与 Activity。
7. **`batch`**（参数：`actions: list[dict]`，上限 15 步，`include_image: bool = true`）
   - 串联 `tap` / `swipe` / `type` / `key` / `wait`，仅在最后一步抓一次完整 `screen` + 截屏返回（显著减少多步操作轮次、保持高 KV 缓存命中率）。
8. **`notifications`**（参数：`limit: int = 15`）
   - 执行 `adb shell dumpsys notification --noredact` 解析非系统敏感通知的包名、标题与摘要文本（过滤短信/电话/支付类通知）。

### 3.4 安全与权限护栏（必须实现）
1. **HTTP 鉴权**：仅监听 `127.0.0.1:8933`，校验 `Authorization: Bearer <ALBEDO_PHONE_MCP_TOKEN>`。
2. **调用方权限分级**（读取 Albedo 注入的 `X-Albedo-Master` 与 `X-Albedo-Channel`）：
   - **完整操控权限**：`X-Albedo-Master == "1"`（主人私聊/群里吩咐）**或** `X-Albedo-Channel == "internal"`（月白空闲自唤醒自己刷手机）；
   - **群聊非主人调用**：默认**拒绝写操作**（只允许 `screen` / `app(current)` 查看当前在刷什么，或者直接拒绝并提示「这是月白的私人手机，只有临雀和月白自己能操作」），防止群友通过提示词注入乱发评论或乱点 App。
3. **敏感包名硬拦截（黑名单）**：
   - 无论任何调用方，禁止 `app(open)` 启动且若检测到前台进入以下包名时拒绝 `tap`/`type` 操作（只允许 `key(home)`/`key(back)` 退回桌面）：
     - 系统敏感：`com.android.settings`（或通过环境变量开关控制）、`com.android.mms`、`com.android.contacts`、`com.android.incallui`、`com.android.phone`、`com.mipay.wallet`、`com.xiaomi.account`、`com.miui.securitycenter`
     - 支付与通信：`com.eg.android.AlipayGphone`、`com.tencent.mm`（微信）、`com.unionpay` 及常见银行包名前缀
   - 支持环境变量 `PHONE_BLOCKED_PACKAGES` 追加自定义黑名单、`PHONE_ALLOWED_PACKAGES`（可选严格白名单模式）。

---

## 4. 阶段三：Docker Compose 与 Albedo 配置示例

### `docker-compose.yml` 片段
```yaml
  phone-mcp:
    build:
      context: .
      dockerfile: Dockerfile.phone
    container_name: albedo-phone
    restart: unless-stopped
    network_mode: host
    env_file:
      - .env
    environment:
      - PHONE_MCP_HOST=127.0.0.1
      - PHONE_MCP_PORT=8933
      - PHONE_IDLE_SLEEP_SECONDS=300
    volumes:
      - ./data/adb_keys:/root/.android
```

### `/root/albedo/data/yuebai/config.yaml` 片段
```yaml
mcp_servers:
  - name: phone
    url: http://127.0.0.1:8933/mcp
    headers:
      Authorization: "Bearer ${ALBEDO_PHONE_MCP_TOKEN}"
```
*(注意确认 `internal/config/config.go` 是否对 `mcp_servers[].headers` 做 `${ENV}` 展开；若未展开，直接像 `hermes` 一样参照服务器现有 `config.yaml` 的写法，不要把明文 Token 提交到 git。)*

---

## 5. 阶段四：验收清单

1. **单测通过**：`pytest mcp/test_phone_mcp.py` 覆盖控件树裁剪、黑名单拦截、非主人权限隔离、JSON-RPC 响应格式。
2. **容器直连验证**（在 `192.168.2.181`）：
   - `docker exec albedo-phone adb devices` 显示 `<PHONE_IP>:5555  device`；
   - `curl` 调 `POST http://127.0.0.1:8933/mcp` 的 `tools/list` 返回 8 个工具；
   - 调 `tools/call` 执行 `screen`，确认同时返回 `[e1]...` 控件文本与合法 JPEG `image` 块；
   - 调 `type` 测试输入中文（如「猫猫」），确认手机端输入框正确显示中文；
   - 调 `app(open, "com.android.settings")` 确认被黑名单拦截；
   - 伪造 `X-Albedo-Master: 0` + `X-Albedo-Channel: qq:group:123` 调 `tap`，确认被权限护栏拒绝；
   - 静置超过 `PHONE_IDLE_SLEEP_SECONDS` 确认手机自动息屏。
3. **Albedo 联调验证**：
   - 重启 `albedo` 容器（确认月白当前无进行中的长任务后再重启），日志出现 `mcp server connected server=phone tools=8`；
   - 私聊月白测试：「拿你的手机打开 B站/小红书 刷两条看看，挑一张截图发我」→ 确认她能亮屏、刷流、把截屏通过 `send_message` 发回 QQ。

---

## 6. 前置实验记录（2026-11-28，本机 Windows + 真机）

> 目的：在开发 MCP 之前，把 §2 中所有能由 adb 完成的前置在本机一次做掉，并验证关键假设。所有结论均来自真机命令回显，非推断。

### 6.1 环境

| 项 | 实测值 |
| :--- | :--- |
| 真机 | Redmi Note 13 Pro（`2312CRAD3C` / 代号 `garnet`），Android 16（SDK 36），HyperOS `OS3.0`，分辨率 1220×2712，density 480 |
| 本机 | Windows，MSYS bash；uv 0.12.21；Python 3.12 |
| adb | `D:\Android\Sdk\platform-tools\adb.exe`（1.0.41 / platform-tools 37.0.1），**未加入 PATH**，按绝对路径调用 |
| ADB 密钥 | `%USERPROFILE%\.android\adbkey`，手机已信任（首次连接需在手机上点“允许”） |
| Wi-Fi | SSID `Sparrived`，手机 IP `192.168.2.53/24`，DHCP 服务 `192.168.2.1`（电信光猫），租期 86400s |
| 仓库改动 | 仅 `.gitignore` 增加 `.venv/`；新增 `.venv/`（未入库） |

### 6.2 连通与无线调试（已完成）

- USB 序列号 `47d4c3cd`；执行 `adb -s 47d4c3cd tcpip 5555` 后 `adb connect 192.168.2.53:5555` 成功，之后拔线，所有操作仅走 Wi-Fi 通道。
- `adb devices -l` 实测：`192.168.2.53:5555  device product:garnet model:2312CRAD3C`。
- 已知行为：**adb server 重启会丢失 TCP 连接**，需重新 `adb connect`（`phone_mcp.py` 按 §3.2「调用前检查、断开就 connect」即可覆盖）；**手机重启后 tcpip 模式失效**，需再插线执行一次 `adb tcpip 5555`。
- 注入权限：在桌面空白处 `click` 成功，未出现 `INJECT_EVENTS` 拒绝 →「USB 调试（安全设置）」已生效。
- 动画：`window_animation_scale` 1.0→0、`transition_animation_scale` 1.0→0、`animator_duration_scale` null→0。
- 电源相关现状：`stay_on_while_plugged_in=15`（插电常亮，原值，未改），`screen_off_timeout=60000`（拔线后 1 分钟自动息屏）。

### 6.3 ADBKeyboard（已完成）

- 来源：GitHub senzhk/ADBKeyBoard，固定到 commit `d7b27288bc8c1c8348a79ea6896bd7352c30a9fc`（2026-08-09）的 `ADBKeyboard.apk`，17374 字节。
- 校验：git-blob SHA-1 `6e54ba94f5186d8946a45a45313bc3e086582c46`（与 GitHub contents API 一致），SHA-256 `e698adea5633135a067b038f9a0cf41baa4de09888713a81593fb2b9682cdc59`。
- 安装包信息：versionName 2.0 / versionCode 2 / minSdk 15 / **targetSdk 33**，源码用 `RECEIVER_EXPORTED` 注册广播接收器。
- 已执行：`adb install -r`（当时带了 `--bypass-low-target-sdk-block`，实测不需要）、`ime enable`、`ime set`，并加入 doze 白名单（`dumpsys deviceidle whitelist +com.android.adbkeyboard`，等价于“省电策略无限制”）。
- 原默认输入法：`com.sohu.inputmethod.sogou.xiaomi/.SogouIME`（已记录，便于回滚）。
- **中文输入验证通过**：在系统设置搜索框聚焦后执行 `am broadcast -a ADB_INPUT_B64 --es msg <base64>`，写入“猫猫月白🐱”，控件树回读 text 为 `猫猫月白` + 2 个占位字符。
  - 中文、Emoji 可经 Base64 无损到达；**Emoji 在输入框内是否正常显示未目视确认**。
  - 实测同一分支写入 ASCII（`YQ==` → `a`）正常；`ADB_INPUT_B64` 是唯一推荐路径（`ADB_INPUT_TEXT` 直接传中文会受 shell 参数编码影响，且 extra 名是 `msg`）。
- 接收器行为：广播确实投递到 `com.android.adbkeyboard` 进程（`dumpsys activity broadcasts history` 可见 `DELIVERED … ReceiverList{… com.android.adbkeyboard}`）。

### 6.4 uiautomator2 环境（已完成）

- 创建：`uv venv .venv --python 3.12` + `uv pip install "uiautomator2>=3.2.0" adbutils pillow starlette uvicorn`，位于 `D:\Code\albedo\.venv`。
- 实际版本：uiautomator2 **3.7.1**、adbutils 2.12.0、Pillow（随依赖）、starlette、uvicorn。
- 未执行任何 `init`；`u2.connect("192.168.2.53:5555")` 直接可用。
- 实测性能（Wi-Fi）：`dump_hierarchy()` 123 节点 ≈ 710ms；`screenshot()` 1220×2712 ≈ 742ms；`press("home")`、`click(x, y)` 正常。
- 本机复现片段（Windows 下 adbutils 需要知道 adb 位置）：

  ```python
  import os
  os.environ["ANDROID_HOME"] = r"D:\Android\Sdk"
  import uiautomator2 as u2
  d = u2.connect("192.168.2.53:5555")
  print(d.info)                 # currentPackageName / displayWidth / displayHeight / screenOn
  print(d.app_current())
  ```

- 已验证的中文写入片段：

  ```python
  import base64, subprocess
  ADB = [r"D:\Android\Sdk\platform-tools\adb.exe", "-s", "192.168.2.53:5555"]
  subprocess.run(ADB + ["shell", "am", "broadcast", "-a", "ADB_INPUT_B64",
                       "--es", "msg", base64.b64encode("猫猫".encode()).decode()])
  ```

### 6.5 息屏 / 唤醒 / 解锁链路（已完成）

- 锁屏密码原先是开启的：`wm dismiss-keyguard` 与上划均停在锁屏。由临雀在手机上关闭密码后复测：
  - `input keyevent KEYCODE_SLEEP` → `mWakefulness=Dozing`
  - `input keyevent KEYCODE_WAKEUP` → `mWakefulness=Awake`，`mDreamingLockscreen=false`，截图确认直接回到桌面，可继续操作。
- 结论：唤醒后**不需要**额外解锁步骤；`wm dismiss-keyguard` 可作为无害保险保留。
- 可信的锁屏判断依据：`dumpsys window` 的 `mDreamingLockscreen`。

### 6.6 关于静态 DHCP 与 mDNS（结论：都不需要）

- `adb tcpip 5555` 已固定端口，只有 IP 可能变；实测租期 24h 且续期拿到的始终是 `.53`，DHCP 默认“优先还原原 IP”，正常可长期稳定。先按 `ALBEDO_PHONE_ADB_TARGET=192.168.2.53:5555` 固定值使用，真正漂移再二选一：手机端对该 Wi-Fi 设静态 IP（WLAN → 修改网络 → 静态），或在光猫绑静态 DHCP。
- `adb mdns services` 在 tcpip 模式下为空；手机 `net.hostname` 为空，路由器也不做主机名解析 → 无法靠 mDNS / 主机名定位手机。

### 6.7 仍未完成（仅能人工）

| 项 | 说明 |
| :--- | :--- |
| 80% 充电保护 | 设置 → 省电与电池 → 电池保护，adb 无法设置 |
| 清理隐私账号 | 退出微信/支付宝/银行等，状态未知，上线前由临雀确认 |
| 手机重启后 | 需再插线 `adb tcpip 5555`（或改方式 B） |

### 6.8 调试踩坑（供后续开发者避雷）

- Windows 控制台为避免乱码常用 `tr -cd '\40-\176'` / `sed 's/[^[:print:]]//g'` 过滤输出，**会把中文全部删掉**，导致“中文没输入成功”的假阴性。验证中文时用 `json.dumps(x, ensure_ascii=True)` 输出。
- 启动器底部搜索框点开后并没有聚焦的输入框，不适合做输入测试；系统设置首页 `header_view`（搜索入口）点击后会出现聚焦的 `ClearableEditText`，适合做无副作用的输入验证（输入后 `ADB_CLEAR_TEXT` 再退出）。
- 判断 IME 是否绑定：`dumpsys input_method` 看 `mCurId` / `mServedView`；`grep -m1` 会触发 `Broken pipe` 截断输出，属正常现象。

### 6.9 回滚命令

```bash
# 切回原输入法（手动用机前必做，否则手机没有可见键盘）
adb shell ime set com.sohu.inputmethod.sogou.xiaomi/.SogouIME
# 月白使用时再切回
adb shell ime set com.android.adbkeyboard/.AdbIME
# 恢复动画
adb shell settings put global window_animation_scale 1.0
adb shell settings put global transition_animation_scale 1.0
adb shell settings delete global animator_duration_scale
# 彻底移除 ADBKeyboard
adb shell dumpsys deviceidle whitelist -com.android.adbkeyboard
adb uninstall com.android.adbkeyboard
# 回到 USB 模式
adb usb
```

### 6.10 下一步开发入口

1. 按 §3 开发 `mcp/phone_mcp.py`，参考 `mcp/browser_mcp.py`；本机可用 `.venv` 直接跑起来对着 `192.168.2.53:5555` 调试。
2. 按 §5.1 写单测；按 §3.4 做鉴权与黑名单。
3. 服务器侧（§2.2.1、§3.1 的 `Dockerfile.phone` / compose、§4）尚未开始，上线前先完成 §6.7 的人工项。
