# 项目 Bug 与安全审计报告

> 审计范围：`app/collect/*`、`app/analyze/*`、工作区文件与 git 暴露面
> 审计方式：静态扫描 + 语法编译 + 逐文件逻辑走查
> 结论：**功能无致命缺陷**；审计发现的 P0/P1 与主要 P2 已于 2026-12-03 修复，回归通过。

---

## 修复状态（2026-12-03）

| 编号 | 问题 | 状态 | 修复方式 |
|---|---|---|---|
| P0-1 | 私钥+cookie 明文落盘未忽略 | ✅ 已修 | `.gitignore` 加 `vendor/` |
| P0-2 | `out/` 含 PII 未忽略 | ✅ 已修 | `.gitignore` 加 `out/` |
| P0-3 | 单次网络失败中断整批 | ✅ 已修 | 新增 `net.py`，网络类错误重试 2 次（3s/8s 退避） |
| P1-1 | `create_time` 类型无保护 | ✅ 已修 | 统一走 `_num()` / `_ts()` |
| P1-2 | 请求头不统一 | ✅ 已修 | 所有请求走 `net.headers()`，统一带 `x-tt-argus` |
| P1-3 | cursor 判断有坑 | ✅ 已修 | 改为 `j["cursor"] if "cursor" in j else ...` |
| P2-1 | 文件句柄泄漏 | ✅ 已修 | 签名器的 `open` 改 `with` |
| P2-2 | 推荐流多刷 2 轮 | ✅ 已修 | 连续 2 轮无新增才停 |
| P3-1 | 死代码 `fetch_page` | ✅ 已删 | — |
| P2-3 | 触达状态无锁 | ⏳ 待修 | 建议加单实例检测 |
| P2-4 | `ego.launch` 进程回收 | ⏳ 待修 | 建议记录 pid + 超时 terminate |
| P3-2/P3-3 | 未用 import / 端口硬编码 | ⏳ 待修 | 低优先级 |

### 回归验证结果

| 模块 | 结果 |
|---|---|
| 评论（含楼中楼） | 42 主 + 16 回复 = **58 条**，与页面一致 |
| 视频详情 | 1/1 成功，含 3 个下载地址 |
| 热搜榜 | 49 条正常 |
| 推荐流 | 6 条正常 |
| `git check-ignore` | vendor / out / browser **全部命中** |

---



## 总览

| 级别 | 数量 | 影响 |
|---|---|---|
| 🔴 P0 严重 | 3 | 凭证泄露 / 整批任务中断 |
| 🟠 P1 高 | 3 | 数据错误 / 崩溃 |
| 🟡 P2 中 | 4 | 稳定性、资源泄漏 |
| 🔵 P3 低 | 3 | 代码质量 |

---

## 🔴 P0：必须立即修

### P0-1 私钥 + 登录 cookie 明文落盘，且未被 git 忽略

**位置**：`vendor/mafqla-douyin-api-42987a1/lib/reverse/websign_env.json`（12.9 KB）

**内容**：
```
✔ ec_privateKey（ECDSA P-256 私钥）
✔ BEGIN PRIVATE（PEM 明文）
✔ cookie（完整登录态，7.5KB）
```

**风险**：
`git status` 显示 `vendor/` 是未跟踪目录，而 `.gitignore` 里**没有排除它**。只要执行一次 `git add .`，私钥和你的抖音登录态就会被提交进仓库。

**修复**：
```gitignore
vendor/
out/
```
并把这个 json 移到 `data/`（已被忽略），或者改成运行时从浏览器现取不落盘。

---

### P0-2 `out/` 目录未忽略，含个人身份信息

**位置**：`out/` 下 4 个文件含 `nickname` + `uid`

```
authors_profile_20261202_183132.jsonl
authors_profile_20261202_183618.jsonl
authors_profile_20261202_195424.jsonl
comments_api_20261202_202155.jsonl
```

**风险**：同上，`git add .` 会把用户昵称、uid 一起提交。

**修复**：`.gitignore` 加 `out/`。

> 补充纠正：我最初怀疑 `out/probe_login_default.json` 泄露了 cookie **值**，复核后确认**只存了 cookie 的名称列表，没有值**。这条不成立。

---

### P0-3 单次网络失败 = 整批中断，没有重试

**位置**：
- `comment_api.py:123-125`
- `detail.py:96-97`
- `discover.py:76-77`

**代码**：
```python
except Exception as e:
    stop = f"request_error:{str(e)[:60]}"
    break          # ← 一次超时，整个视频的评论采集直接结束
```

**影响**：
采 10 个视频的评论，第 3 个超时 → 后面的全不采了。虽然已采的会写盘，但**任务算失败**。

**修复**：只对网络类错误重试 1-2 次（指数退避 3s/8s），风控类错误不重试。

---

## 🟠 P1：高，会导致数据错误或崩溃

### P1-1 `create_time` 类型无保护

**位置**：`comment_api.py:161`、`comment_api.py:220`、`comment.py:90`

```python
"publish_time": (datetime.datetime.fromtimestamp(c["create_time"])
                 if c.get("create_time") else "")
```

**问题**：`fromtimestamp` 只接受数字。如果接口返回字符串（历史上出现过），这里抛 `TypeError`，而它**不在 try 块内**，会直接中断整个函数。

**修复**：统一走 `num()` 转 int，None 则留空。

---

### P1-2 请求头不统一（缺 `x-tt-argus`）

**位置**：`comment_api.py`、`discover.py` 的请求里没有 `x-tt-argus: 1`
（`detail.py` 有）

**问题**：现在 comment 接口不校验这个头，所以能跑。但 detail 已经证明**同一套网关会校验**。哪天 comment 也开启校验，现在这批代码立刻全 403。

**修复**：抽一个公共 `headers()` 函数，所有 `/aweme/v1/web/*` 统一带。

---

### P1-3 cursor 回退逻辑有坑

**位置**：`comment_api.py:175`

```python
cursor = j.get("cursor") or (cursor + count)
```

**问题**：如果服务器合法返回 `cursor = 0`（int 0 是 falsy），会被误判成"没有 cursor"，改用 `cursor + count` → 可能重复拉同一页。

**修复**：
```python
cursor = j["cursor"] if "cursor" in j else cursor + count
```

---

## 🟡 P2：中，稳定性与资源

### P2-1 文件句柄泄漏

**位置**：`comment_api.py:59`、`signer.py:37`

```python
stdin=open(tmp, "r", encoding="utf-8")     # 打开后没关
```

**影响**：每签一次名泄漏一个句柄。采 1000 条评论 = 1000+ 次签名 → 可能耗尽（Windows 默认约 8192）。

**修复**：`with open(...) as f: subprocess.run(stdin=f)`。

---

### P2-2 推荐流可能多刷 2 轮

**位置**：`discover.py:176`

```python
if added == 0 and r >= 2:
    break
```

**问题**：前两轮即使全是重复数据也会继续刷，多打 2 次请求。

**修复**：改成连续 2 次无新增就停。

---

### P2-3 触达状态文件无并发保护

**位置**：`outreach.py:41-56`（`load_state` / `save_state`）

**问题**：同时跑两个进程，后写的会覆盖前面的配额计数 → 可能超额发送。

**修复**：加文件锁，或在 `main()` 开头检测是否已有实例在跑。

---

### P2-4 `ego.launch()` 不回收进程

**位置**：`ego.py:60-77`

**问题**：`subprocess.Popen` 启动后不记录 pid。如果 CDP 起不来，会留下一个"半死"的 ego 进程占着 profile，下次启动报 profile 被占用。

**修复**：记录 pid，超时未就绪时 `terminate()`。

---

## 🔵 P3：代码质量

### P3-1 死代码

| 位置 | 问题 |
|---|---|
| `comment_api.py:92` | `fetch_page()` 从未被调用，且里面有 `{VID}` 这个**不存在的变量**，一调用就 `NameError` |
| `search.py`（490 行） | 已被 `search_cdp.py` 完全取代，0 处引用 |
| `search_cdp.py:280` | `crawl()` 的 `interval` 参数定义了但从未使用 |

### P3-2 未使用 import

`signer.py` 里的 `sys`

### P3-3 硬编码端口

`9333` 在 `ego.py`、`comment_api.py`、`detail.py`、`discover.py`、`author.py` 各写了一遍，改端口要改五处。

**修复**：提到 `app/collect/config.py` 或环境变量 `DOUYIN_CDP_PORT`。

---

## 修复优先级建议

```
立刻（10 分钟）
  ① .gitignore 加 vendor/ 和 out/
  ② 删掉 comment_api.py 的 fetch_page 死函数

今天（1 小时）
  ③ 加网络重试（3 次，指数退避）
  ④ create_time 类型保护
  ⑤ 统一 headers（含 x-tt-argus）
  ⑥ cursor 判断改 if "cursor" in j

本周（半天）
  ⑦ 文件句柄改 with
  ⑧ 触达加单实例锁
  ⑨ ego.launch 进程回收
  ⑩ 删 search.py 死代码
```

---

## 没发现问题的部分（确认过）

| 检查项 | 结论 |
|---|---|
| SQL 注入 | 无（不用数据库） |
| 命令注入 | 无（`subprocess` 全部用 list 形式，无 `shell=True`） |
| 路径穿越 | 无（文件名做了 `re.sub` 过滤） |
| 明文密码 | 无（只有 cookie，且未写日志） |
| 反序列化风险 | 无（只 `json.loads` 自己的数据） |
| 语法错误 | 11 个模块全部 `py_compile` 通过 |
