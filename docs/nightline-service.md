# 月白夜行线：单群试运行

默认关闭；这份说明不是上线记录。按一个人格、一个群、一年运行一组服务。首选专属 HTTPS 子域，不与有不受信任脚本的站点共享凭证域。下文域名和账号仅为示例。

**内测默认仅主人私聊。** 主机器人从 `napcat.master_id` 识别本人，服务端 `ALBEDO_ANNUAL_PREVIEW_USER` 必须填同一账号，群号仅用于确定数据来源和核验成员。群内指令不回执、不发票，不影响日常聊天。下表的群入口只在将来明确开放时可用：主机器人和服务分别配置 `ALBEDO_ANNUAL_PUBLIC=1`，并从服务端移除内测账号限制。内测使用独立库、独立人格和已过去的截止及开放时间，不能混用正式票据、队列和会话。

## 单指令生成与领票

| 发起位置 | 指令 | 动作 |
|---|---|---|
| 内测本人私聊，正式开放后也可在活动群使用 | `/年度报告` | 首次入队，进行中提示进度，失败可重试；已就绪且开放则直接私发同一张永久车票。没有其他指令、删除或重做入口。 |

活动发布前明确告知使用本群本人发言、数据截止、永久持票可读、无自助删除。`ALBEDO_ANNUAL_AI=1` 时发起即用 AI 故事版，须事先告知筛选片段、时间与统计会交给配置模型及上游；不追溯改变已生成报告。关闭则为本地规则版。不要将内测授权延伸至其他成员。

主程序根据已启用的年报配置注册回环 `/internal/mcp`（无需再配第二个 MCP），仅 `annual_info`、`annual_guide` 和 `annual_status`，通过可信频道与触发者标头查询，不接受指定账号、不会生成或签票。内测仅本人私聊可查。`/internal/notification` 仅供机器人在线时每 5 秒领取一条待私发结果，先核验活动范围，再核验收件人群成员身份，不走聊天模型。

只认发送者 ID，不接受代领；发完整指令，不加 @。群内只发固定回执，私聊失败不回退群链接。私聊严格指令通过 NapCat `get_group_member_info` 核验，其他私聊仍走原白名单。机器人入口每人至多一个在途请求、合计最多 16 个，超出丢弃，稍后重发。不要把内部地址、凭证、链接或响应正文写入模型、网关和代理日志。

```text
QQ → Albedo NapCat 专用入口 → 127.0.0.1:8941/internal/command → PG
       ↳ 私聊永久车票               worker ← PG → 只读旧档与 SQLite 快照
浏览器 → HTTPS /2026/ → 127.0.0.1:8942 → 点按 POST exchange → Cookie → report
```

## 渐进迁移边界

- `migrate` 顺序执行 [001](../scripts/nightline/001.sql)、[002](../scripts/nightline/002.sql)、[003](../scripts/nightline/003.sql)。升级已有永久票版本只需新增 `notify_pending`，默认 false，不补推历史成品。先迁移再升级 bot 与 worker，最后更新 Albedo；不要重写已签车票。`reports` 唯一键是人格、年份、群、账号。
- 可独立建库，也可作为 `albedo` 库内受严格权限隔离的 `nightline` schema 运行（由 `postgres` 拥有 schema 与表，撤销 `PUBLIC` 对 `public`/`nightline` schema 权限，禁止 `albedo_app`/`albedo_ro` 访问 `nightline`、同时禁止 `nightline` 访问 `public`）。由表所有者执行迁移；运行角色只需目标数据库 CONNECT、`nightline` schema USAGE、`reports` 的 SELECT/INSERT/UPDATE/DELETE 和 `sessions` 的 SELECT/INSERT/DELETE。生产凭证由运维注入；不要复用其他应用 owner。限制网络来源，跨机使用 `sslmode=verify-full` 和可信 CA。报告含私人正文、账号、统计和可还原的永久票，限制备份读取、日志采样和留存周期。
- 现有 `SiriusPulse JSONL + Albedo SQLite` 仅由 worker 通过 [collect](../scripts/annual.py) 读取。下一阶段另做聊天表迁移：先按群、用户、时间、平台 ID 建对应关系，影子读取比较每人逐日计数和抽样原话，处理迁移重复和撤回，再切换读取源；暂不改聊天写入。

## 首次部署（Linux、仓库根目录）

1. 先 `export NIGHTLINE_PRIVATE_DIR=/srv/nightline-private`，使用**仓库、机器人 data 挂载和站点之外**的绝对路径，上级目录仅服务账号可读。将目标群经授权、清除已撤回及排除项后的 `<群号>.jsonl` 放入其 `source/archive/`；将与截止时刻匹配的 SQLite **一致性快照**放在其 `source/state.db`，从在线库用 SQLite backup API 制作，不能只复制运行中的主文件。快照必须覆盖最终截止，准备好再启动 worker。不要把整个机器人 home 挂进去。
2. 在 `$NIGHTLINE_PRIVATE_DIR/service.env` 设置下列变量，权限 0600。不要实际使用占位值。测试预览须单独用测试数据库和合成档案，切勿在正式预约后变更人格、截止、群或年份。

```dotenv
ALBEDO_ANNUAL_DSN=postgresql://ROLE:PASSWORD@127.0.0.1:5432/DB
ALBEDO_ANNUAL_PERSONA=yuebai
ALBEDO_ANNUAL_GROUP=123456
ALBEDO_ANNUAL_PREVIEW_USER=12345678
ALBEDO_ANNUAL_YEAR=2026
ALBEDO_ANNUAL_ORIGIN=https://nightline.example.org
ALBEDO_ANNUAL_AI=0
# 以下为默认值；如需更改，请显式带时区，开放不早于截止。
ALBEDO_ANNUAL_CUTOFF=2026-12-31T23:59:59.999999+08:00
ALBEDO_ANNUAL_OPENS=2027-01-01T00:00:00+08:00
```

3. `$NIGHTLINE_PRIVATE_DIR/bot.env` 仅放 `ALBEDO_ANNUAL_TOKEN`（至少 32 字符的独立高熵 ASCII 凭证，0600），不要给 web 端。主机器人容器单独注入同名 token、相同 `ALBEDO_ANNUAL_GROUP` 及 `ALBEDO_ANNUAL_INTERNAL_URL=http://127.0.0.1:8941`，**不注入 DSN**。现有主 Compose 的其他服务也会读取根 `.env`，不要把年报密钥写进这个共享文件。需使用包含新 NapCat 入口的 Albedo 二进制，并确认目标群在其允许范围内。
4. AI 默认关闭。开启前核查 AMKR 模型及其上游、留存和参与条款；在 worker 唯一挂载的 `source/llm.yaml` 放可通过 Albedo 配置校验的最小配置（独立推理密钥，勿带机器人控制凭证），设置 `ALBEDO_ANNUAL_AI=1` 后同步重启年报 bot 和 worker。AI 审核失败不降级；无候选时只生成统计。禁止将预览中的本人同意推广到其他人。

### AI 写稿的人格与称呼

- Worker 必须能在 `ALBEDO_ANNUAL_SOUL`（Compose 默认 `/source/SOUL.md`）读取本人格的只读文件。可单独绑定实际 SOUL 文件，勿挂整个机器人目录。只使用月白自述、性格、朋友相处方式与说话习惯，跳过真实世界、工具和全局 MEMORY；人格标题不匹配或缺必要字段时停止写稿，不默默改用通用语气。更换挂载源文件后重建 worker。
- 可选同目录 `readers.json`，仅给经管理员核验的用户补称呼。按人格→年份字符串→群号字符串→账号字符串四层索引，例如 `{"yuebai":{"2026":{"123456":{"12345678":{"name":"小星"}}}}}`。`creator:true` 只允许由管理员核对机器人主人 ID 与人格关系条目后配置，群昵称、用户自称不作为凭证。普通成员不读取专属关系段。
- 只可在对应账号下配置已人工核阅、明确称呼该人的 `examples`（最多五条，字段 `channel`、`role`、`actor`、`time`、`text`，取自同群 `qq` 消息、`assistant`、`self`，时间必须带时区）。无可归属内容就省略。口吻样本会交给创作模型作风格参考，不能当作某条消息的回复或用户经历，不显示在报告里。请事先向参与者说明范围并保护这些文件，勿入库或发布为静态资源。
- 策划、正文、统计短评、回信、事实修订读取同一人格；审稿只收到核实身份、入选证据、统计和稿件，不注入角色或口吻样本。已完成的报告不会被自动重写。离线对照稿可在原模型命令中增加 `--soul <路径> --persona <人格标识>`；纯统计和人工编辑无需该文件。

```sh
# 先用 compose config --quiet 验证，不打印解析后的凭证
docker compose -p nightline -f compose.annual.yml --profile setup config --quiet
docker compose -p nightline -f compose.annual.yml --profile setup build migrate
docker compose -p nightline -f compose.annual.yml --profile setup run --rm migrate
# 如以迁移角色初始化，此处切换 service.env 到运行角色并完成最小授权
docker compose -p nightline -f compose.annual.yml up -d web bot
# 快照就绪后
docker compose -p nightline -f compose.annual.yml up -d worker
```

不用容器时安装 `scripts/nightline/requirements.txt`（Python 3.11+），从 scripts 目录分别执行 `python -m nightline.service migrate`、`bot`、`web`、`worker`，环境变量同上；另为 worker 指定 `ALBEDO_ANNUAL_ARCHIVE`、`ALBEDO_ANNUAL_SQLITE`，AI 时另需 `ALBEDO_ANNUAL_BRIDGE` 和 `ALBEDO_ANNUAL_CONFIG`，桥接由根目录 `go build -o annual-llm ./cmd/annual-llm` 构建。

## HTTPS 与隐私

仅转发 web，保留完整 URI。示例为同机 Nginx 的 HTTPS server 内部片段；若经隧道，只穿透 8942，不暴露 8941 或原机器人 webhook。对兑换端配置速率限制，关闭访问正文、Cookie 和请求体日志，不引入第三方脚本。

```nginx
location ^~ /2026/ {
    proxy_pass http://127.0.0.1:8942;
    proxy_set_header Host $host;
    proxy_cache off;
    access_log off;
}
```

私聊链接会自动填入票码并清除地址栏片段；也可粘贴 43 位票码、`#ticket=…` 或同站同年完整链接，点击验票或按回车才同源 POST。成功后只进入本站 `report`。**每份报告一张永久车票，任何持票人均可反复查看全文**，并非 QQ OAuth。各设备独立获得 2 小时 Secure/HttpOnly 会话，过期后重开原票即可。退群不会自动撤票；删除报告会撤销车票和所有会话，但无法收回已打开的页面、已发送上游请求或备份。仅带版本摘要的美术和脚本可公开缓存，个人 HTML 禁缓存。

## 可选：公共图片直连

仅为 web 注入 `ALBEDO_ANNUAL_IMAGE_ORIGIN=https://nightline-img.sparrived.xyz:18443`。图片站只发布 `annual.online_assets()` 中的 `/<年>/assets/<版本>/img/*.webp`，只读，不代理业务端口。必须配置 `Access-Control-Allow-Origin` 为实际年报 HTTPS 源。构建变更时先把新版本图片同步到图片站，再更新 Web，保留旧版本供回滚。不要给仅一个地址做了端口映射的主机绑定所有网卡。

候车室和年报使用小图探测，超时或失败后该标签页一分钟内用原站；单张失败亦使用同源副本。浏览器只向直连站发送公共图片请求，不发送 Cookie 和来源地址。正文、兑换、脚本和样式仍走原域。清空环境变量并重建 web 即回退。家中若路由器不支持 NAT 回环，应在局域网 DNS 将图片域名单独解析到 12998 的 LAN 地址；不要用裸 IP 替代 HTTPS 域名。DDNS 跟踪公网地址，内网监听地址和端口映射仍需固定。

竖屏手机（宽度不超过 600 CSS 像素）优先使用 `compact-` 图。验票后的封面只取当前方向的窗景和列车长图层，检票后按站点预取背景、月白头像、角色和纪念卡。更新 Web 时须发布同版 `images.js`、样式、脚本和全部图片，不重新生成旧报告。长对白和信纸按可用高度拆为可点读的子页，过大字体等极端情况下允许页内滚动，滑动不换站。

## 运行与验收

- 截止后才开始生成，不保证零点同时就绪。默认一个 worker 串行，每人重新读取一次旧档。任务用 `SKIP LOCKED` 抢占，生成期间不持有数据库事务；15 分钟超时可接管，连续 3 次超时标为失败。完成状态和待私发标记同事务提交。领取通知时原子清除标记，只尝试一次，不保证送达；若进程在领走通知后断开或 QQ 拒收，重发 `/年度报告` 可取原票。失败只提示重试，不推送中间进度。
- 试发前实测普通群友私聊权限、QQ 保留 fragment、手机浏览器、链接预览、重领以及代理缓存。检查首末消息、日计数、私信与模型脱敏边界。未实现自动同步平台撤回、完整人工内容审核或历史原库在线切换；先小范围自愿测试。
- 回滚：先撤主机器人三个环境变量并恢复旧版本，再关闭入口反代，执行 `docker compose -p nightline -f compose.annual.yml down`。不删除 PG 表。恢复前可在维护窗口清空尚有效的票据、会话；备份恢复需重放删除清单，防止已退出报告重新出现。
- 本地测试：`go test ./...`；从根目录 `python -B -m unittest discover -s scripts -p 'test_annual.py'`、`test_yearbook_browser.py`。安装服务依赖并只给**临时空 PG**设置 `ANNUAL_TEST_DSN` 后，执行 `python -B scripts/test_nightline.py`。测试会创建 schema、表和随机测试人格，清理测试行，不移除表。不要指向线上库。
