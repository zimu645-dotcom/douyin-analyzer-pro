# 新版 UI 接口契约（前后端必须严格遵守）

> 目标：关键词采集全流程可视化 + 流式输出 + 完整日志。
> 前端只依赖本文件定义的接口与事件；后端只产出本文件定义的事件。

---

## 零、架构：编排器 + 阶段模块

不把逻辑堆在一个文件里。分层如下：

```
app/kw/
  events.py     事件总线（seq/ts，events.jsonl + kw_log.jsonl）
  state.py      状态机（data/kw_state.json）
  store.py      数据落盘/查询（videos / comments / reports）
  context.py    RunContext（keyword/options/emit/store/session/cancel）
  stages/
    search.py     搜索       权重 20%
    filter.py     筛选       权重  5%
    comments.py   评论+楼中楼 权重 35%
    decompose.py  拆解       权重 40%
  runner.py     编排器（只做编排，<100 行）
  api.py        FastAPI APIRouter

app/collect/    ← 保持"适配器"角色，只管单个接口怎么调
```

**阶段接口统一**：
```python
class StageResult:
    ok: bool
    counters: dict
    error: str
    data: Any

def run(ctx: RunContext) -> StageResult
```

**流程规则**：
1. 顺序：`search → filter → comments → decompose → summary`
2. 错误隔离：某阶段失败只标记该阶段，**后续能跑的继续跑**
3. 取消：`ctx.cancel` 在每个视频/每页之间检查
4. 进度：阶段权重 search 20% / filter 5% / comments 35% / decompose 40%
5. 幂等：同一 `aweme_id` 评论已存在则跳过

---

## 一、数据目录

```
data/
  kw_state.json     当前/最近一次运行的元信息
  kw_videos.json    搜索结果（筛选后）
  kw_comments.jsonl 评论（含楼中楼，一行一条）
  events.jsonl      SSE 事件流（已有基础设施，追加写）
out/
  decompose/{aweme_id}.json/.md   拆解报告
```

---

## 二、事件流（`data/events.jsonl`，每行一个 JSON）

字段：`seq`(int) `ts`(float epoch) `type`(str) + 各自负载。

| type | 负载 | 说明 |
|---|---|---|
| `run_start` | `keyword, options{}` | 任务开始 |
| `log` | `level, msg, stage` | `level` ∈ `info\|ok\|warn\|error`；日志面板直接用 |
| `stage` | `stage, status, msg, percent?, counters?` | `stage` ∈ `search\|filter\|comments\|decompose\|done`；`status` ∈ `start\|progress\|done\|error`；`percent` 为整体进度 0-100 |
| `search_progress` | `count, page` | 搜索增量 |
| `search_done` | `total, elapsed` | 搜索完成 |
| `videos` | `items[], filtered, terms` | 筛选后的视频列表（**前端画表格用**） |
| `comment_start` | `aweme_id, index, total, expect` | 开始抓某视频评论 |
| `comment_progress` | `aweme_id, pages, got` | 评论翻页 |
| `comment_done` | `aweme_id, top, replies, total, elapsed` | 评论完成 |
| `video_stage` | `aweme_id, stage, msg` | 单视频阶段：`download\|asr\|llm\|vision` |
| `video_done` | `aweme_id, ok, summary, chars, report` | 单视频拆解完成 |
| `video_error` | `aweme_id, stage, error` | 单视频失败 |
| `run_done` | `searched, filtered, comments, decomposed, elapsed, errors` | 全流程结束 |
| `error` | `stage, message, detail` | 全局错误 |

> SSE 端点：`GET /api/events`（已存在，增量推送，支持 `Last-Event-ID`）。
> 前端必须按 `type` 分发，未知类型忽略而不是报错。

---

## 三、HTTP 接口

### 3.1 启动 / 停止

```
POST /api/kw/start
body: {
  keyword: str,                 // 必填
  include: [str],               // 标题筛选词数组，空数组=不筛
  sort: "relevance"|"likes"|"latest",
  limit: int,                   // 搜索抓多少条，默认 100
  max: int,                     // 最多处理几个视频，默认 10
  comments: bool,               // 是否抓评论（含楼中楼）
  decompose: bool,              // 是否拆解
  vision: bool,                 // 是否做画面分析
  rewrite: bool,                // 是否润色改写
  analysis: bool                // 是否 AI 分析
}
→ {"ok": true, "run_id": "20261203_140000"}
→ 409 {"ok": false, "error": "已有任务在运行"}

POST /api/kw/stop → {"ok": true}
```

### 3.2 状态

```
GET /api/kw/state
→ {
  state: "idle"|"running"|"done"|"error",
  run_id, keyword, options{},
  started_at, finished_at,
  counters: {searched, filtered, comments, decomposed, failed},
  message: str
}
```

### 3.3 数据

```
GET /api/kw/videos
→ {"ok": true, "items": [{
    aweme_id, title, author, author_fans, like, comment, collect, share,
    publish_time, duration_sec, url, hashtags[]
  }]}

GET /api/kw/comments?aweme_id=&offset=0&limit=200
→ {"ok": true, "total": int, "items": [{
    cid, parent_cid, level, aweme_id, text, like, publish_time,
    nickname, uid, sec_uid
  }]}

GET /api/kw/reports
→ {"ok": true, "items": [{
    aweme_id, title, author, like, comment, duration_sec, has_speech,
    summary, chars, ok, finished_at
  }]}

GET /api/kw/report/{aweme_id}
→ 完整报告 {meta{}, transcript, segments[], analysis{}, vision, has_speech}

GET /api/kw/logs?limit=500
→ {"ok": true, "items": [{"ts": float, "level": str, "msg": str}]}
```

### 3.4 配置（沿用现有）

```
GET  /api/config      → 完整配置（含明文 key）
POST /api/config      → 保存
GET  /api/accounts    → 账号列表
```

---

## 四、UI 必须包含（验收点）

1. **顶部控制台**：关键词输入、筛选词标签（可增删）、排序、数量滑块、六个开关（评论/楼中楼/拆解/画面/改写/分析）
2. **阶段进度条**：搜索 → 筛选 → 评论 → 拆解，每阶段有状态（等待/进行/完成/失败）
3. **实时日志**：流式追加，按级别着色（info 灰 / ok 绿 / warn 黄 / error 红），支持「只看错误」开关、自动滚动、清屏、复制
4. **数据 Tab**：
   - 视频：表格（点赞/评论/收藏/转发/时长/作者/标题/链接），可排序、可点击打开
   - 评论：按视频分组，可切换，显示主评论/楼中楼层级
   - 拆解：报告列表 + 详情（摘要、结构、亮点、可改进、文稿、画面）
5. **错误可视**：任何失败在日志、视频卡片、顶部状态三处都能看到，带错误原文
6. **设置页**：API Key（小眼睛）/ 飞书配置 / 账号

---

## 五、约束

- 纯前端：单文件 `app/web/index.html`（可内联 CSS/JS），**不引入外部 CDN 依赖**（离线可用）
- 不新增 Python 依赖
- 中文界面
- 深色高级风格：深底 + 玻璃拟态 + 细边框 + 微动效，禁止用默认蓝紫渐变堆砌
- 键盘可用：Enter 启动，Esc 停止
