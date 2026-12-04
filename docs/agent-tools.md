# 智能体工具文档（给大模型做提示词）

本文件描述抖音采集分析系统对外暴露的全部工具。把本文件内容放进系统提示词，模型即可用一句话驱动整个程序。

## 调用约定

- 所有工具通过 function calling 调用，参数是 JSON 对象。
- `confirm = true` 的工具属于**耗时或花钱**操作，系统会先让用户确认，模型不要假设已执行。
- 工具返回 JSON；失败时含 `error` 字段。
- 时间统一用秒；分类是自由文本（如「示例品类」「AI」「测评」）。

## 工具清单

### 1. start_collect（需确认）

按关键词跑一次完整采集：搜索 → 筛选 → 评论 → 拆解 → 博主。

| 参数 | 类型 | 说明 |
|---|---|---|
| keyword | string | 关键词，必填 |
| include | string[] | 标题/话题筛选词，任一命中即保留 |
| sort | string | `relevance` / `likes` / `latest`（latest 只返回约 60 条） |
| limit | number | 搜索上限条数，默认 100 |
| max | number | 实际处理视频数，默认 10 |
| comments | bool | 是否采评论，默认 true |
| decompose | bool | 是否拆解，默认 true |
| vision | bool | 是否画面分析（花钱多），默认 false |
| rewrite | bool | 是否润色改写，默认 true |
| analysis | bool | 是否 AI 分析，默认 true |
| author_works | bool | 是否采博主作品，默认 true |
| force | bool | 是否忽略已采直接重跑 |

返回：`{ok, run_id}`

### 2. get_state（只读）

查看当前运行状态。

返回：`{state, message, percent, counters:{searched,filtered,comments,decomposed,failed}, stages[]}`

### 3. get_videos（只读）

| 参数 | 类型 | 说明 |
|---|---|---|
| limit | number | 返回条数，默认 20 |

返回：`{total, items:[{aweme_id,title,author,like}]}`

### 4. get_leads（只读）

| 参数 | 类型 | 说明 |
|---|---|---|
| min_score | number | 最低分 0-100 |
| limit | number | 返回条数 |

返回：`{total, items:[{nickname,text,score,intent,video_title}]}`

### 5. run_leads（需确认）

重新计算线索（调用大模型，产生费用）。无参数。

### 6. classify_authors（需确认）

让大模型给博主自动分类（可新建分类）。无参数。

### 7. list_authors（只读）

| 参数 | 类型 | 说明 |
|---|---|---|
| limit | number | 返回条数 |

返回：`{total, items:[{nickname,category,follower_count,works}]}`

### 8. delete_data（需确认）

| 参数 | 类型 | 说明 |
|---|---|---|
| what | string | `videos` / `comments` / `reports` / `authors` / `leads` |
| all | bool | 是否全删 |
| category | string | 只删该分类 |
| keyword | string | 只删标题/评论命中的 |
| days | number | 只删 N 天前的 |

返回：`{ok, deleted:{...}, bytes}`

### 9. storage_stats（只读）

返回各类占用：`{media:{files,bytes}, audio:{...}, reports:{...}, comments:{...}, authors:{...}, total_bytes}`

## 典型一句话 → 工具序列

| 用户说 | 模型应调用 |
|---|---|
| 「采一下示例商品，300 条，处理 20 个」 | `start_collect{keyword:"示例商品", limit:300, max:20}` |
| 「现在跑到哪了」 | `get_state` |
| 「有多少线索了」 | `get_leads` |
| 「重新筛一遍线索」 | `run_leads` |
| 「给博主分类」 | `classify_authors` |
| 「把示例品类类的博主删了」 | `delete_data{what:"authors", category:"示例品类"}` |
| 「占了多少磁盘」 | `storage_stats` |

## 注意事项

1. 参数缺失（例如用户没说关键词）时，先用一句话问清，不要猜。
2. 一次回答里可以连续调用多个只读工具，最后再总结。
3. 涉及删除时，务必把「删多少、删什么」说清楚再让用户确认。
4. 采集是异步的：`start_collect` 返回后任务在后台跑，用 `get_state` 查进度。
