# 运行手册（Runbook）

> 适用：抖音关键词采集 + 视频拆解系统（Python 3.12 + FastAPI，端口 `127.0.0.1:8321`）
> 读者：要在本机跑采集、排查失败的人。所有命令默认**在项目根目录**执行（`start.bat` 所在目录）。

---

## 0. 一页流程

```
起服务 → 确认已登录 → 发起采集（UI/HTTP/CLI 三选一）→ 盯日志与阶段进度 → 看结果 → 停止或等它跑完
```

每一步都有对应的落地文件，出问题先看第 4 节「日志与状态在哪」，再查第 5 节对照表。

---

## 1. 环境与前置

| 依赖 | 用途 | 自检命令 |
|---|---|---|
| Python 3.12 + `requirements.txt` | 服务本体 | `python -V`、`pip install -r requirements.txt` |
| Node（≥18） | 本地算 `a_bogus` 签名（`vendor/mafqla-douyin-api-42987a1/lib/runtime/sign_cli.js`） | `node -v` |
| ffmpeg | 视频下载/抽帧 | 起服务时控制台会打印 `ffmpeg_tool.describe()` 的结果 |
| 抖音登录态 | 搜索页与评论接口都认 cookie | `accounts/<账号名>/profile` 存在且是最近扫码的 |
| 模型 Key | 转写 / 改写分析 / 画面理解 | 设置页填写，或 `GET /api/models?provider=rewrite_primary` 能列出模型 |

> 首次部署：`pip install -r requirements.txt && python -m playwright install chromium`。

---

## 2. 启动 / 停止服务

**启动（推荐）**

```powershell
.\start.bat            # 内部：chcp 65001 && python app\main.py
```

等价于：

```powershell
python app\main.py
```

**验证起来了**

```powershell
Invoke-RestMethod http://127.0.0.1:8321/api/config | Select-Object -ExpandProperty rewrite
Invoke-RestMethod http://127.0.0.1:8321/api/kw/state | ConvertTo-Json -Depth 4
```

浏览器打开 <http://127.0.0.1:8321>。

**停止服务**：回到启动它的控制台按 `Ctrl+C`（uvicorn 单进程）。
别用「关窗口」以外的强杀方式，`data/app.log` 可能丢最后几行缓冲。

**端口被占用**（`OSError: [WinError 10048]`）：

```powershell
netstat -ano | findstr :8321
tasklist /FI "PID eq <上面查到的PID>"
taskkill /PID <PID> /T /F
```

---

## 3. 登录（首次 / 登录失效后）

```powershell
.\login.bat                                   # 交互式：输入账号名（回车=default）后开扫码窗口
python app\login_worker.py <账号名>            # 指定账号
python app\login_worker.py <账号名> --force    # 先清掉该账号的旧 cookie，强制重新扫码
```

- 会弹一个 headed 浏览器，**扫码**登录，登录态写到 `accounts/<账号名>/profile`。
- 登录窗口最长等 60 秒；超时重来。
- 换账号后**必须重取会话**：搜索的 cookie 与评论的签名都取自同一个 live 会话，混用会变成「空响应 / 签名失败」。
- 多账号：`GET /api/accounts` 看当前 active，`POST /api/accounts/switch {"name":"..."}` 切换。

---

## 4. 跑一次采集

### 4.1 界面（正常路径）

1. 顶部输入关键词（必填）。
2. 筛选词标签：回车添加；留空表示不按标题筛选。
3. 排序 / 数量滑块（`limit` 抓多少条，`max` 最多处理几个视频）。
4. 六个开关：评论（含楼中楼）/ 拆解 / 画面 / 改写 / 分析。
5. `Enter` 开始，`Esc` 停止。

### 4.2 HTTP（脚本 / 排查时用）

```powershell
$body = @{
  keyword   = "示例品牌"
  include   = @("示例商品", "示例品类")
  sort      = "likes"
  limit     = 60
  max       = 3
  comments  = $true
  decompose = $true
  vision    = $false
  rewrite   = $true
  analysis  = $true
} | ConvertTo-Json

# 注意：PowerShell 5 直接用 -Body $body 会按本地编码发中文 → 关键词乱码，必须转成 UTF-8 字节
Invoke-RestMethod -Uri "http://127.0.0.1:8321/api/kw/start" -Method Post `
  -ContentType "application/json; charset=utf-8" `
  -Body ([Text.Encoding]::UTF8.GetBytes($body))
```

返回 `{"ok": true, "run_id": "20261203_140000"}`；已有任务在跑时返回 `409 {"ok": false, "error": "已有任务在运行"}`。

停止：

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8321/api/kw/stop" -Method Post
```

> ⚠️ 空闲（idle/done/error）时点停止也会把状态改写成 `idle` 并追加一条 `run_done(cancelled=true)`，
> 排查历史状态时别误点。详见 `docs/testing.md`「待修问题 P2」。

### 4.3 CLI（不起服务，直接跑一遍）

```powershell
python app\collect\pipeline.py --keyword 示例品牌 --include "示例商品 示例品类" --limit 60 --max 3
```

- 结果 JSON 打到 stdout；退出码 `0` = 成功，`3` = 失败。
- 与界面**互斥**：CLI 跑的时候界面再点开始会拿到 409（反之亦然），别同时开两份，容易触发风控。

### 4.4 跑完之后看什么

| 想看 | 位置 / 接口 |
|---|---|
| 视频表格 | `GET /api/kw/videos` → `items[]` |
| 评论 | `GET /api/kw/comments?aweme_id=&offset=0&limit=200` |
| 拆解报告列表 | `GET /api/kw/reports` |
| 单条报告全文 | `GET /api/kw/report/{aweme_id}` |
| 报告文件 | `out/decompose/{aweme_id}.json` / `.md` |

---

## 5. 日志与状态在哪

| 文件 / 接口 | 内容 | 说明 |
|---|---|---|
| `data/app.log` | 服务 + worker 的完整 stdout，含 traceback | **排查首选**，`log.setup()` 写的 |
| `data/kw_log.jsonl` | 结构化日志 `{ts, level, msg}` | `GET /api/kw/logs?limit=500` 读的就是它 |
| `data/events.jsonl` | SSE 事件流 `{seq, ts, type, ...}` | 前端日志面板/进度条的数据源；**新任务启动会清空** |
| `data/kw_state.json` | 状态机（state / run_id / stage / percent / counters / stages） | `GET /api/kw/state` 读它 |
| `data/kw_videos.json` | 筛选后的视频 | 原子写（tmp + replace） |
| `data/kw_comments.jsonl` | 评论（含楼中楼，一行一条） | 追加写 |
| `data/status.json`、`data/live.json` | 单视频任务系统的状态 | 与关键词采集不是同一套，别混看 |
| `out/decompose/` | 拆解报告 `{aweme_id}.json/.md` | 也兼容 `app/out/decompose/`（历史 CLI 产物） |

常用命令：

```powershell
Get-Content data\app.log -Tail 80 -Wait                       # 跟着看
Select-String -Path data\app.log -Pattern "Traceback|失败|error" | Select-Object -Last 20
Get-Content data\kw_log.jsonl -Tail 30
Get-Content data\events.jsonl -Tail 5
Invoke-RestMethod "http://127.0.0.1:8321/api/kw/logs?limit=50" | ConvertTo-Json -Depth 5
Invoke-RestMethod "http://127.0.0.1:8321/api/kw/state"        | ConvertTo-Json -Depth 5
```

判断任务是否真的在跑（状态可能卡在 running）：

```powershell
Invoke-RestMethod "http://127.0.0.1:8321/api/kw/state" | Select-Object state, percent
(Get-Content data\kw_state.json -Raw | ConvertFrom-Json) | Select-Object state, pid
tasklist /FI "PID eq <pid>"        # 进程不在 = 已经挂了，状态是残留
```

---

## 6. 常见错误对照表

> 定位列写的是「先看哪、搜什么关键词」，处置列是可以直接执行的动作。
> 错误原文都会进 `data/app.log` 与 `data/kw_log.jsonl`，日志面板能看到同一句话。

| # | 现象（日志/界面原文） | 定位 | 处置 |
|---|---|---|---|
| 1 | **验证码**：搜索一开始就失败，`被拦截 captcha: ...`；浏览器打开抖音要滑块 | `data/events.jsonl` 里 `type=error`（`stage=search`，`message=搜索失败`）；`app.log` 搜 `captcha`；`kw_log.jsonl` 里 `level=error` | 1) **立刻停任务**，别连续重试（越试越冷）；2) `login.bat` 重新扫码换会话；3) 把 `limit` 调小（≤60）、`max` ≤3、排序用 `relevance`；4) 确认没有并发跑第二份采集；5) 等 30–60 分钟再试 |
| 2 | **登录失效**：`登录态不存在，请先登录账号`；或搜索 `被拦截 login_wall: 需要登录`；评论阶段 `stop=request_failed:http_401:...` | `app.log` 搜 `登录态`；`GET /api/accounts` 看 active 账号；`accounts/<名字>/profile` 是否存在 | 1) `python app\login_worker.py <账号名> --force` 重新扫码；2) 确认 active 账号就是刚登录的那个（`POST /api/accounts/switch`）；3) 先只跑 `comments=false, decompose=false` 验证搜索通了再全开 |
| 3 | **签名失败**：评论区 `stop=sign_failed:{...}`；日志出现 `评论异常` | `kw_log.jsonl` 搜 `sign_failed`；手工验签（见下） | 1) `node -v` 确认 Node 可用；2) 确认 `vendor/mafqla-douyin-api-42987a1/lib/runtime/sign_cli.js` 存在且没被改；3) **cookie 和 uifid 必须来自同一个会话**（换账号后重取）；4) 不要手改 UA/TLS 指纹，`net.py` 已统一 |
| 4 | **空响应**：`request_failed:empty_body`、`not_json:...`，该视频 0 条评论 | `app.log` 搜 `empty_body`；对比同一次运行其它视频是否正常 | HTTP 200 但 body 为空 = 签名/cookie 不配对被网关静默拒绝，**重试无意义**：1) 重新登录拿新会话；2) 换个 `aweme_id` 验证是普遍还是个例；3) 个例就跳过（`force=false` 时已抓过的自动跳过） |
| 5 | **飞书 402**：`飞书API错误 (402)`；`获取token失败`；`创建字段失败（请检查 base:table:update 权限并发布）` | `GET /api/feishu/test`；`app.log` 搜 `飞书` | 1) 设置页确认 `app_id / app_secret / app_token / table_id`（直接粘表格链接会自动解析）；2) 飞书开放平台给应用开 `bitable` 读写 + `base:table:update` 权限，并**发布版本**（不发布不生效）；3) 把多维表格加应用为协作者（可编辑）；4) 重新 `GET /api/feishu/test` |
| 6 | **API 无余额**：`LLM 调用失败（所有引擎）: ... HTTP 402 ... Insufficient Balance`；`转写接口错误 HTTP 402`；`HTTP 402: ...` | `app.log` 搜 `402`；`GET /api/models?provider=rewrite_primary` 能列模型说明 key 本身有效 | 1) 主引擎充值；2) 或在设置页把 fallback（MiMo）配好，`llm.py` 会自动兜底；3) 只想拿数据不要 AI 结果时，把 `decompose/rewrite/analysis` 关掉；4) 转写 402 → 硅基流动账户余额 |
| 7 | **409 已有任务在运行**：点开始没反应，控制台 409 | `GET /api/kw/state` 看 `state`；`Task Manager` 里有没有残留 `python app\worker_main.py keyword ...` | 1) 等它跑完；2) 真要打断就 `POST /api/kw/stop`；3) worker 残留：`taskkill /PID <pid> /T /F`，再 `POST /api/kw/stop` 复位状态 |
| 8 | **状态卡在 running**（没进度、`percent` 不动） | `data/kw_state.json` 的 `pid` → `tasklist /FI "PID eq <pid>"`；`app.log` 尾部有没有 traceback | worker 已死但状态没落盘时，`GET /api/kw/state` 会返回 `state=error`（只改返回值）；直接 `POST /api/kw/stop` 复位，再重开一单 |

### 手工验签（排 3 号问题用）

```powershell
$payload = '{"url":"https://www.douyin.com/aweme/v1/web/comment/list/?aweme_id=1&cursor=0&count=20&item_type=0","uifid":"","method":"GET","body":""}'
$payload | node vendor\mafqla-douyin-api-42987a1\lib\runtime\sign_cli.js
```

正常输出一行 `__SIGN_RESULT__{"ok":true,"a_bogus":"..."}`；输出 `ok:false` 或报错 = 签名侧的问题（Node/vendor/环境）。

---

## 7. 收尾与清理

- `data/events.jsonl`：每次 `tasks.spawn()` 都会被删掉重建（见 `docs/testing.md` P4）。要留证据先 `Copy-Item data\events.jsonl data\events_$(Get-Date -Format yyyyMMdd_HHmmss).jsonl`。
- `data/app.log`：只追加不轮转，长期跑会变大；排查完可手工归档。
- `data/kw_comments.jsonl`：一直追加；同一视频已抓过会被跳过（`force=true` 才重抓）。要重抓就删掉对应行或清空文件。
- 账号目录 `accounts/<账号名>/` 不要随手删，删了等于退出登录。
