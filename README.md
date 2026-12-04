# 🎬 抖音视频拆解分析系统 Pro

关键词 → 搜索 → 筛选 → 评论 → 拆解 → 线索 → 博主分析，一条龙。
还带一个 **AI 智能体**：一句话就能驱动整个流程。

> 纯本地运行，数据不出机器。仅用于学习与研究。

---

## 目录

- [能做什么](#能做什么)
- [快速开始](#快速开始)
- [界面导览](#界面导览)
- [采集流程详解](#采集流程详解)
- [AI 智能体](#ai-智能体)
- [数据存储与清理](#数据存储与清理)
- [API 一览](#api-一览)
- [项目结构](#项目结构)
- [常见问题](#常见问题)

---

## 能做什么

### 📥 采集

| 能力 | 说明 |
|---|---|
| 关键词搜索 | 支持相关度 / 最多点赞 / 最新三种排序，上限可到 300+ 条 |
| 多词筛选 | 标题 + 话题标签一起匹配，任一命中即保留，按命中数排序 |
| 发布/时长筛选 | 一天内~半年内、1分钟内~5分钟以上 |
| 评论采集 | 每页 50 条（抖音上限），自动展开楼中楼，多视频并发 |
| 视频拆解 | 云端转写 + AI 结构分析 + 可选画面理解 |
| 博主信息 | 粉丝/获赞/作品数/简介 + 最多 50 条作品 |
| 博主分类 | 大模型自动判断赛道，可自由新建分类 |

### 🔍 分析

- **画面理解**：按 fps 抽帧理解整段视频，输出结构/镜头/花字/图示/可复用要点，带**绝对时间轴**
- **逐段改写**：把口播稿按语义分段润色，保留原文对照
- **评论线索**：从评论里挑出真实购买意向，评分 + 意图 + 建议回复

### 🤖 智能体

右侧对话框，直接说人话：

```
采一下示例商品，搜索 300 条，处理 20 个
现在跑到哪了
有多少线索
把示例品类类的博主分类
```

---

## 快速开始

### 环境要求

- Windows 10/11
- Python 3.10+
- Node.js（评论签名用，`node --version` 能跑即可）
- ego (lite) 浏览器（Chromium 内核，提供登录态）

### 安装

```bat
git clone https://github.com/<your-username>/douyin-analyzer-pro.git
cd douyin-analyzer-pro
pip install -r requirements.txt
```

把 `ffmpeg.exe` 放到项目根目录（音视频处理需要，约 100 MB，不进仓库）。

### 登录抖音

```bat
python app\collect\ego.py launch
```

弹出浏览器窗口后扫码登录。登录态存在 `browser\ego-profile`，下次不用重复扫码。

> ⚠️ 不要双击 ego 图标启动。手动打开的实例没有 CDP 端口，程序接管不了，
> 会出现"两个浏览器"的情况。始终用上面这条命令启动。

### 启动服务

```bat
start.bat
```

浏览器自动打开 <http://127.0.0.1:8321>

### 配置模型

进「设置」页填四个引擎的 Key：

| 引擎 | 用途 | 推荐 |
|---|---|---|
| DeepSeek | 改写、结构化分析 | `deepseek-chat` |
| MiMo | 画面理解、兜底 | `mimo-v2.6-flash` |
| 硅基流动 | 语音转写 | `FunAudioLLM/SenseVoiceSmall` |
| 飞书 | 结果写入多维表格（可选） | — |

模型名点「获取模型」会拉厂商的真实列表，不用手填。

---

## 界面导览

左侧六个入口：

```
采集台   关键词、筛选词、排序、上限、处理条数、各类开关
数据     视频 / 评论 / 报告 三个标签，分类筛选 + 筛选删除
博主     资料 + 作品列表 + AI 分类 + 按分类筛选
线索     从评论里挑出的潜在客户，可按分类/评分筛选
日志     实时流，级别着色
设置     模型 / 飞书 / 账号
```

右上角三个状态点：事件流连接、运行状态、账号。
右下角绿色圆球 = **AI 助手**。

---

## 采集流程详解

```
关键词
  ↓
① 搜索      分页抓取（每页 20），翻到上限或抖音说"没有了"
  ↓
② 筛选      标题+话题匹配，按命中词数→点赞排序，取前 N 个
  ↓
③④⑤ 并行   ┌ 评论（多视频并发，楼中楼并行展开）
            ├ 拆解（视频级并发，ASR ∥ 画面）
            └ 博主（资料 + 作品 + 自动分类）
  ↓
完成        计数器汇总，报告落盘
```

### 并发参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `concurrency` | 3 | 同时拆解几个视频 |
| `comment_concurrency` | 2 | 同时抓几个视频的评论 |
| `comment_limit` | 2000 | 单个视频最多抓多少条评论 |
| `vision.parallel` | 5 | 画面分析分段并发 |
| `vision.fps` | 1 | 每秒抽几帧（0.1–10） |
| `author_works_limit` | 50 | 每个博主抓多少作品 |

### 关于"搜索上限"

抖音三种排序能拿到的量差别很大：

| 排序 | 实际上限 |
|---|---|
| 相关度 | 能翻满设定值（300 也能） |
| 最多点赞 | 能翻满 |
| **最新** | **约 60 条**，抖音就这么多 |

界面上「最新」按钮已标注「约60条」。

---

## AI 智能体

### 用法

点右下角圆球 → 输入人话 → 回车。

费时/费钱的操作（开始采集、重算线索、分类、删除）会先弹**确认卡片**，你点「确认执行」才真跑。

### 工具列表

| 工具 | 作用 | 需确认 |
|---|---|---|
| `start_collect` | 按关键词跑完整采集 | ✅ |
| `get_state` | 查进度与计数 | — |
| `get_videos` | 查已采视频 | — |
| `get_leads` | 查线索 | — |
| `run_leads` | 重算线索（花钱） | ✅ |
| `classify_authors` | 博主分类（花钱） | ✅ |
| `list_authors` | 查博主列表 | — |
| `delete_data` | 删数据 | ✅ |
| `storage_stats` | 查磁盘占用 | — |

完整参数说明见 [docs/agent-tools.md](docs/agent-tools.md) —— 这份文档本身就是给大模型的提示词。

### 接口

```
POST /api/kw/agent           {text, history} → {reply, actions, need_confirm?}
POST /api/kw/agent/confirm   {tool, args}
GET  /api/kw/agent/tools     工具清单
```

---

## 数据存储与清理

### 目录

```
data/
├── config.json         模型密钥（已 gitignore）
├── kw_videos.json      本次筛选结果
├── kw_video_index.json 长期视频索引（id → 标题），线索页靠它显示标题
├── kw_comments.jsonl   评论（一行一条）
├── kw_authors.json     博主资料 + 作品 + 分类
├── kw_leads.json       线索缓存
└── kw_state.json       运行状态

out/
├── decompose/          拆解报告 JSON + MD
├── media/              视频（分析完自动删除）
└── audio/              音频（分析完自动删除）
```

### 媒体自动清理

拆解最后一步会删掉该视频的 `mp4` 和 `m4a`，只留报告和数据。
两个 out 目录（`out/media` 和 `app/out/media`）都会扫。

### 手动清理

每个模块都有「筛选删除」，支持按 **时间 / 分类 / 关键词** 组合删除：

| 模块 | 位置 |
|---|---|
| 视频 | 数据页 → 筛选删除 |
| 评论 | 数据页 → 评论标签 → 筛选删除 |
| 报告 | 数据页 → 报告标签 → 筛选删除 |
| 博主 | 博主页 → 筛选删除 |
| 线索 | 线索页 → 筛选删除（连带清评论） |
| 全部 | 数据页 → 清空全部数据 |

⚠️ 删除不可恢复，删除前会弹预览数量。

---

## API 一览

### 采集

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/kw/start` | 启动采集 |
| POST | `/api/kw/stop` | 停止 |
| GET | `/api/kw/state` | 运行状态 |
| GET | `/api/kw/videos` | 视频列表 |
| GET | `/api/kw/comments` | 评论分页 |
| GET | `/api/kw/reports` | 报告列表 |
| GET | `/api/kw/report/{id}` | 报告详情 |
| GET | `/api/events` | SSE 事件流 |

### 线索与博主

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/kw/leads` | 线索列表（`?refresh=1` 重算） |
| POST | `/api/kw/leads/run` | 重算 |
| GET | `/api/kw/leads/videos` | 视频清单（含分类与评论数） |
| GET | `/api/kw/authors` | 博主（`?scope=run` 只看本次） |
| POST | `/api/kw/authors/classify` | AI 分类 |
| POST | `/api/kw/authors/works` | 按需抓更多作品 |

### 数据管理

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/kw/cats` | 分类映射 |
| GET | `/api/kw/storage/stats` | 占用统计 |
| GET | `/api/kw/storage/files` | 可删文件列表 |
| POST | `/api/kw/delete` | 按模块删 |
| POST | `/api/kw/clear` | 清空全部 |

---

## 项目结构

```
app/
├── main.py              FastAPI 入口（54 个路由）
├── config.py            配置读写与默认值
├── accounts.py          多账号管理
├── tasks.py             子进程任务管理
├── ffmpeg_tool.py       ffmpeg 定位（打包后兼容）
├── collect/             采集层
│   ├── ego.py           CDP 接管真实浏览器
│   ├── search_cdp.py    关键词搜索（翻页/筛选/重试）
│   ├── comment_api.py   评论 + 楼中楼（纯 HTTP）
│   ├── detail.py        视频详情 / 博主资料 / 作品列表
│   ├── locate.py        在抖音页面里定位某条评论
│   └── decompose.py     单视频拆解编排
├── core/                核心能力
│   ├── vision.py        画面理解（分段 + 合并 + 总结）
│   ├── vision_schema.py 结构化 schema 与跨段去重
│   ├── llm.py           改写 / 分析 / 润色
│   ├── asr.py           语音转写
│   ├── feishu.py        多维表格导出
│   └── douyin.py        下载与签名
├── kw/                  业务编排
│   ├── runner.py        阶段编排（搜索→筛选→三路并行）
│   ├── stages/          各阶段实现
│   ├── leads.py         评论线索两段式筛选
│   ├── classify.py      博主自动分类
│   ├── agent.py         智能体工具层
│   ├── storage.py       存储统计与清理
│   ├── deleter.py       按条件删除
│   └── api.py           业务接口
└── web/index.html       单文件前端（无 CDN，5700 行）

docs/                    文档（agent-tools.md 等）
tests/                   68 项测试
vendor/mc/douyin.js      评论签名（15 KB）
```

---

## 开发

```bat
python -m pytest tests -q          :: 68 passed
python app\collect\ego.py status   :: 看 CDP 是否在线
python app\collect\ego.py login    :: 打开抖音并轮询登录
```

前端是单文件 `app/web/index.html`，改完刷新即可，无需构建。

---

## 常见问题

### 搜索报 502 Bad Gateway

抖音侧网关故障（`kngx` 是字节的网关）。判断方法：手动打开 `douyin.com` 首页能开、`/search/xxx` 502，就是服务端问题。

处理：等 3–5 分钟；换关键词；换账号；关代理。

### 「最新」排序只能搜到 60 条

抖音限制，不是程序问题。要更多请用「相关度」或「最多点赞」。

### 开了两个 ego 浏览器

手动双击图标启动的 ego 没有 CDP 端口，程序认不到，会再起一个。
**始终用** `python app\collect\ego.py launch` 启动。

### 画面分析很慢

调低 `vision.fps`（1 → 0.5），或加大 `vision.parallel`。确认「思考模式」是关闭状态——开启会让耗时翻倍。

### 博主作品只抓到 18 条

部分账号的抖音作品列表本身在 18 条处就返回 `has_more=false`，不是 bug。

---

## 免责声明

本项目仅供**学习与研究**使用。请遵守目标平台的用户协议与相关法律法规，不要用于商业采集或侵犯他人权益。使用产生的一切后果由使用者自行承担。
