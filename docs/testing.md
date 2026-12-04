# 测试说明（Testing）

> 范围：关键词采集链路（`app/kw/` + `app/collect/`）的接口契约、事件流、纯函数。
> 只在 `tests/` 与 `docs/` 下产出，**不改 `app/` 任何代码**（`app/kw/`、`app/web/index.html` 正在被并行重写）。

---

## 1. 文件清单

| 文件 | 作用 | 需要什么 |
|---|---|---|
| `tests/conftest.py` | 把 `app/`、`app/collect/` 加进 `sys.path`；暴露仓库根/数据目录；提供端口探测 | 无 |
| `tests/test_api.py` | HTTP 契约（黑盒）：健康检查、数据接口、启动校验、停止 | 服务在 `127.0.0.1:8321` 跑着 |
| `tests/test_events.py` | `data/events.jsonl` 结构与 seq 单调、事件类型集合、文档同步 | 跑过一次采集 |
| `tests/test_pipeline_units.py` | 纯函数：筛选词解析/视频字段映射/筛选执行、评论去重、时间格式化、加权进度 | 无（不联网） |

测试只用 **pytest + 标准库**（环境已装 pytest 9.2.0），没有新增第三方依赖，也没有改 `requirements.txt`。

---

## 2. 怎么跑

在项目根目录（`start.bat` 所在目录）：

```powershell
python -m pytest tests/ -v                # 全量
python -m pytest tests/ -q                # 只看结果
python -m pytest tests/test_api.py -v     # 只跑接口契约
python -m pytest tests/test_events.py -v  # 只跑事件流
python -m pytest tests/test_pipeline_units.py -v -k "dedup or fmt"
```

### 环境变量

| 变量 | 默认 | 用途 |
|---|---|---|
| `KW_BASE_URL` | `http://127.0.0.1:8321` | 换服务地址/端口 |
| `KW_HTTP_TIMEOUT` | `8` | 单次 HTTP 超时（秒） |
| `KW_ALLOW_START_PROBE=1` | 关 | 允许用 HTTP 探测「已有任务 → 409」。**打开前确认真的有任务在跑**，否则会真的起一次采集 |
| `KW_STRICT_SEQ=1` | 关 | 事件文件「全文件 seq 严格递增」模式；会把 legacy 混写也判失败（见待修 P1） |

### 结果怎么读

- 退出码 `0` = 通过；任何一个断言失败都是 `1`。
- `SKIPPED` 不是失败：说明前置条件不满足，原因会写在 skip 信息里。常见三种：
  1. **服务没起** → `test_api.py` 整组跳过（探测 `127.0.0.1:8321` TCP 连不上）；
  2. **没有数据** → `events.jsonl` 不存在/为空、还没有评论数据；
  3. **安全保护** → 409 探测、非 idle 时的 stop 验证、全文件 seq 严格模式，默认跳过。
- 噪音：本机全局装了 `pytest-asyncio`，会打一条 `asyncio_default_fixture_loop_scope` 的 DeprecationWarning，与本项目无关，想静音加 `-p no:asyncio`。
- `app/kw/` 正在被重写：模块整体缺失时，相关用例会 `pytest.importorskip` 跳过，不会让整套挂掉。

---

## 3. 覆盖矩阵

| 用例组 | 断言的东西 | 跳过条件 |
|---|---|---|
| `TestHealth` | `/api/config` 四个配置块齐全；`/api/kw/state` 契约字段、枚举、counters 为 int、running/done 的字段自洽 | 服务没起 |
| `TestDataContract` | videos/comments/reports/logs 的 `ok` 与字段集合；comments 分页（`limit` 生效）与按 `aweme_id` 过滤；不存在的视频返回 200+空；不存在的报告 404；有报告时校验详情 `meta/transcript/segments/analysis/has_speech` | 服务没起；无评论数据时过滤用例跳过 |
| `TestStartValidation` | 空/纯空白关键词 → 400 且带 `error` 文案；409 分支（进程内打桩 `tasks.kw_alive`） | 服务没起（HTTP 部分） |
| `TestStop` | `POST /api/kw/stop` → `{"ok": true}` | 服务没起；`state != idle` 时跳过（避免打断采集/覆盖状态） |
| `test_events.py` | 每行合法 JSON；`seq/ts/type` 类型；`ts` 为秒级；契约事件 seq 严格递增；未知类型只 warn；文档与代码集合同步；`log.level`/`stage.status` 软校验 | 文件不存在/为空 |
| `TestFilter*` | `split_terms` 各种分隔符与嵌套；`to_item` 字段映射/标签提取/回退；`run` 的匹配、截断、`videos` 事件、脏数据丢弃（用假 ctx，零 IO） | `kw.stages.filter` 缺失 |
| `TestCommentDedup` | `crawl_comments` 页内/跨页 cid 去重、字段归一化、无 cid 跳过、空页收尾（签名与网络全部打桩） | `comment_api` 缺失 |
| `TestCommentStore` | `append_comments` / `read_comments` 分页与过滤、`comment_aweme_ids`、字段投影（写 tmp 目录） | `kw.store` 缺失 |
| `TestTimeFormat` | `_ts` 本地 ISO / 脏数据返空；`_fmt_ts` mm:ss 边界；`overall_percent` 权重；`now_iso`/`new_run_id` 格式；`clip` 截断 | 对应模块缺失 |
| `test_event_emitter_shape` | `Emitter` 写出的 seq 自增、双文件落盘（写 tmp 目录） | `kw.events` 缺失 |

### 为什么 409 / stop 默认不全程跑

这两个动作会**改变运行中的真实任务**：

- `POST /api/kw/start` 只要关键词合法就会 spawn 一个采集 worker —— 拿它去测 409，一旦竞态（任务刚好结束）就会真的开跑一次抖音采集；
- `POST /api/kw/stop` 会打断正在跑的采集，而且在空闲时还会覆盖状态（待修 P2）。

所以：409 用**进程内打桩**（`test_start_conflict_unit`）覆盖业务分支，HTTP 版本要显式 `KW_ALLOW_START_PROBE=1`；stop 只在 `state=idle` 时验证（此时调用没有副作用）。

---

## 4. 手工验收清单（≤10 条）

跑完自动化后，按这个顺序点一遍界面（每条约 1 分钟）：

1. **离线可用**：打开 <http://127.0.0.1:8321>，断网/断外网刷新仍然正常渲染（不引 CDN）。
2. **空关键词**：不填关键词点开始 → 顶部提示「关键词不能为空」，不出现转圈。
3. **阶段进度**：正常开跑，搜索→筛选→评论→拆解 依次进入「进行中/完成」，百分比**不倒退**。
4. **刷新恢复**：运行中按 F5，状态、阶段、计数从 `/api/kw/state` 恢复，不回到空白。
5. **互斥**：运行中点开始 → 提示「已有任务在运行」（409），不会起第二个任务。
6. **停止**：运行中点停止 → 8 秒内收尾，日志出现「任务已停止」，状态变 `idle`，阶段条停在当前位置。
7. **视频表**：点赞/评论/收藏/转发/时长/作者/标题/链接齐全，点标题能打开原视频；表头排序可用。
8. **评论分组**：按视频切换，主评论 1 层、楼中楼 2 层，界面总数与 `comment_done` 事件的 `total` 一致。
9. **拆解详情**：报告列表 → 打开详情，摘要/结构/亮点/可改进/文稿/画面都在；纯音乐视频显示「未做文本分析」的原因而不是空白。
10. **错误可见**：故意把 API Key 改错再跑一单 → 同一处错误在**日志面板（红）、顶部状态、视频卡片**三处都能看到原文。

---

## 5. 待修问题

> 只记录，不修（`app/` 由另外两位同事并行重写）。每条都给了代码位置与证据，改的时候直接按行号看。

### P1（高）`data/events.jsonl` 被两套计数器双写，seq 会回退

- **位置**：`app/tasks.py::_write_event()`（第 59–71 行，模块级 `_EVENT_SEQ` 从 0 自增）与 `app/kw/events.py::_next_seq()`（第 56–62 行，从文件末条 seq 续接）。
- **现象**：老任务系统的 `status_update` 事件与 kw 的新事件写同一个文件，两套 seq 交叉。实测同一文件里出现过 `seq 2` 重复、`seq 5` 之后紧接 `seq 3` 这类回退；一次 85 行的运行片段里混入了 18 条 `status_update`（每次 `spawn()` 清空文件后是否出现，取决于 worker 有没有写状态事件，所以是间歇性的）。
- **影响**：`GET /api/events` 用 `ev.seq > Last-Event-ID` 过滤，回退的事件会被前端**静默丢弃**（进度条/日志缺口）；`status_update` 也不在 `docs/ui-contract.md` 的类型集合里。
- **建议**：legacy 事件改写到 `data/legacy_events.jsonl`，或统一用 `kw.events` 的计数器；短期前端必须「未知类型忽略」（契约已写）。
- **测试侧**：`test_events.py` 默认只对契约事件做严格断言，全文件严格模式需 `KW_STRICT_SEQ=1`。

### P2（中）`POST /api/kw/stop` 在空闲时也会改写状态

- **位置**：`app/kw/api.py::kw_stop()` 第 118–132 行，无条件调用 `_finish_stopped()`（第 135–153 行）。
- **现象**：任务已经 `done`/`error` 时点停止，状态被覆盖成 `idle`、`message` 变「已停止」，并追加一条 `run_done(cancelled=true)` + 一条 warn 日志。
- **影响**：历史状态丢失；日志里多出一次并不存在的「停止」，排查时会误导。
- **建议**：`kw_stop` 先判断「有任务在跑」（`tasks.kw_alive()` 或 `state == running`），否则直接返回 `{"ok": true}` 不做任何写入。

### P3（中）契约漏写 `stage.status = progress`

- **位置**：`docs/ui-contract.md` 事件表写 `status ∈ start|done|error`；实际 `app/kw/context.py::progress()`（第 92–102 行）发 `progress`，`app/kw/events.py::STAGE_STATUS`（第 29 行）也包含 `progress`。
- **现象**：一次正常运行里 `stage` 事件有 5 条 `status=progress`（测试的 warning summary 能直接看到）。
- **影响**：严格按契约实现的前端会把 `progress` 当异常值。
- **建议**：文档补上 `progress`。

### P4（中）起新任务会清空 `events.jsonl`，历史事件不可追溯

- **位置**：`app/tasks.py::_reset_task_files()`（第 199–206 行）删除 `status.json` / `events.jsonl` / `live.json`，而它被 `spawn()`（第 160–163 行）每次调用。
- **现象**：跑完一单再开一单，上一单的事件全没了；SSE 端的字节 offset 归零。
- **影响**：问题复现只能靠 `app.log`；关键词采集与单视频任务共用同一个事件文件，互相清场。
- **建议**：按 `run_id` 分文件（`events-<run_id>.jsonl`），或只清当前任务自己那一路。

### P5（低）`_start` 把 `run_id` 塞进 `options`

- **位置**：`app/kw/api.py` 第 71–73 行、第 80 行。
- **影响**：`/api/kw/state` 的 `options` 多一个 `run_id`；前端如果整体回填表单会多带一个字段（目前无害）。
- **建议**：`run_id` 只放顶层。

### P6（低）`/api/kw/state` 的「worker 已退出」判定不落盘

- **位置**：`app/kw/api.py::kw_get_state()` 第 156–164 行只改内存里的 `st` 再返回。
- **影响**：接口每次算出来的结果一致（不会骗人），但 `data/kw_state.json` 仍是 `running`；直接读文件的脚本/日志会以为任务还在跑。
- **建议**：判定为 error 时顺手 `kw_state.save(st)` 一次。

### P7（低）日志接口只读文件尾部 1MB

- **位置**：`app/kw/events.py::read_logs()` 第 193–214 行（`seek(size - 1MB)`）。
- **影响**：长任务早期的错误在日志面板里看不到（`data/app.log` 仍完整）。
- **建议**：文档注明，或提供 `before_ts` 往前翻页。

### 未覆盖 / 待人工验证

- 飞书导出（402/权限）、ASR / LLM / 视觉的 402 与限额：需要真实 key 与网络，本轮只做了**代码路径核对**（错误文案来自 `app/core/feishu.py`、`llm.py`、`asr.py`、`vision.py`），没有实际触发，避免产生费用。
- 前端 UI（`app/web/index.html`）正在重写，第 4 节的 10 条手工验收需在 UI 定稿后再走一遍。
- 真实抖音接口的行为（验证码/风控）只能靠实跑，自动化里全部打桩。

---

## 6. 本轮执行记录

```
python -m pytest tests/ -q
69 passed, 3 skipped, 1 warning
```

跳过原因（均为设计内）：

| 用例 | 原因 |
|---|---|
| `test_start_conflict_when_running` | 409 的 HTTP 探测会真的起采集，默认关闭（进程内版 `test_start_conflict_unit` 已覆盖并通过） |
| `test_stop_returns_ok` | 验证时 `state=running/done`（有采集在跑或刚跑完），为避免打断采集、也避免把 `done` 覆盖成 `idle`（P2）跳过 |
| `test_seq_whole_file_strict_mode` | 全文件 seq 受 legacy 混写影响，默认只跑契约流校验（P1） |
