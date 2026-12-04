# -*- coding: utf-8 -*-
"""评论线索筛选：两段式（规则预筛 → 大模型精判）。

第一段 规则预筛（零成本）
    复用 app/analyze/lead.py 的意图规则（RULES / classify / score_lead）给全部评论打分，
    先排掉纯表情、纯 @、字数过短、明显的同行/商家自荐，只把「有可能有需求」的人留下。
    预筛分 = 规则引擎 0~100 分 ÷ 10（即 0~10 分），阈值取 lead.min_score（默认 3）。
    规则权重 ≥0.9 的强意图词（求工具/询价/求合作）命中时直接放行，不看分数。

第二段 大模型精判（只对候选调用，按批计费）
    候选按 batch_size（默认 35，约束 30~40）打成一批，并发 concurrency（默认 3）批，
    一次调用判定整批，要模型返回 JSON 数组：
        [{"cid","is_lead","intent","need","score","reply"}]
    请求带 thinking:{"type":"disabled"}（关思考，答复立刻返回）；服务商报错就去掉该字段重试。
    JSON 解析失败重试 1 次，仍失败则该批降级为规则结果，并把原因记进 errors。

缓存
    结果写 data/kw_leads.json。评论集合（全部 cid 排序后 SHA256）没变且没有强制 refresh 时
    直接复用缓存，不重复调用模型。

约束
    只做筛选和建议话术草稿，不发送任何内容、不改评论、不碰采集流程。
"""
import os
import sys
import re
import json
import time
import hashlib
import threading
import urllib.error
import urllib.request
import importlib.util
from concurrent.futures import ThreadPoolExecutor, as_completed

_APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _APP not in sys.path:
    sys.path.insert(0, _APP)

import paths
from kw import clip, now_iso
from kw import events as kw_events
import config as appconf

BASE = paths.BASE
DATA_DIR = paths.DATA_DIR
COMMENTS_FILE = os.path.join(DATA_DIR, "kw_comments.jsonl")
LEADS_FILE = os.path.join(DATA_DIR, "kw_leads.json")

MAX_TEXT = 200          # 送进模型的单条文本上限（省 token）
MIN_CHARS = 4           # 有效字数下限：低于 4 个字的不进候选
BATCH_MIN, BATCH_MAX = 10, 50
DEFAULT_BATCH = 35
DEFAULT_CONC = 3
MAX_WORKERS = 6

# 配置兜底：正式默认值在 app/config.py 的 DEFAULT_CONFIG["lead"]，这里只防一手
DEFAULT_LEAD = {
    "provider": "deepseek",
    "base_url": "https://api.deepseek.com/chat/completions",
    "model": "deepseek-chat",
    "key": "",
    "enabled": True,
    "batch_size": DEFAULT_BATCH,
    "concurrency": DEFAULT_CONC,
    "min_score": 3,
}

# 规则意图 → 统一意图枚举（前端着色/统计只认这五个）
INTENT_MAP = {
    "求教程": "求推荐",
    "求工具": "求推荐",
    "询价": "购买",
    "求合作": "咨询",
    "学习意愿": "咨询",
    "痛点自述": "咨询",
    "购买意图": "购买",
    "求推荐": "求推荐",
    "联系方式": "咨询",
}
INTENTS = ("购买", "咨询", "求推荐", "吐槽", "围观")

# 补充意图词：app/analyze/lead.py 的 RULES 没覆盖、但确实在要买/要联系方式的说法。
# 只在 RULES 完全没命中时兜底（例如「怎么买？有电话吗？」「我真想买了」，
# 这两种 RULES 判不出来，抽样里 14 条有 2 条是真实客户）。
SUPPLEMENT = [
    (("怎么买", "在哪买", "哪里买", "哪里能买", "想买", "要买", "买一个", "买一套",
      "下单", "拍下", "来一个"), "购买意图", 0.75),
    (("什么价", "多少钱", "怎么卖", "报价", "价格", "收费", "贵不贵"), "询价", 0.80),
    (("有电话", "联系方式", "怎么联系", "加个微信", "加微信", "微信多少",
      "有链接", "链接呢", "在哪儿拍"), "联系方式", 0.75),
    (("哪个牌子", "哪种好", "哪家买", "哪家好", "求推荐", "推荐一个"), "求推荐", 0.70),
]


def _supplement_classify(text):
    """RULES 没命中时的兜底分类 → (意图, 权重, 命中词)"""
    for kws, intent, w in SUPPLEMENT:
        for k in kws:
            if k in text:
                return intent, w, k
    return "", 0.0, ""


# ---------------- 噪声/同行识别 ----------------

# 抖音表情名：[比心] [捂脸] [偷笑]
EMOJI_BRACKET = re.compile(r"\[[^\[\]]{1,10}\]")
# emoji 本体 + 变体选择符 + 零宽连接符
EMOJI_ANY = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D\u2B00-\u2BFF]")
AT_MENTION = re.compile(r"@[^\s@，,。.！!？?]{1,24}")
# 标点/空白：只用来数「有效字数」，不参与语义
PUNCT = re.compile(r"[\s,，。.!！?？~～、;；:：\"'“”‘’()（）\[\]{}<>《》/\\|_=+*&^%$#@`·…—\-]+")

# 商家自荐/同行话术：评论区里这些是来拉生意的，不是客户
SELF_PROMO = (
    "我是做", "专业做", "本店", "我们家", "小店", "工厂直销", "源头工厂", "厂家直销",
    "批发", "代发", "一件代发", "招代理", "招收学员", "收徒弟", "包教包会",
    "免费送", "免费领", "加微", "加我微", "加v", "vx", "威信", "点我主页", "看我主页",
    "供应链", "承接", "打样", "量大从优", "最低价", "代运营", "合作共赢", "真实货源",
    "厂价", "私域", "引流", "招商", "囤货", "出货",
)
# 昵称里带这些，基本是同行/商家号
NICK_PROMO = ("工厂", "厂家", "批发", "供应链", "商贸", "商行", "旗舰", "专营",
              "工作室", "招商", "代理", "货源", "定制", "服饰", "食品", "店")

# ---------------- 事件/状态 ----------------

_STATE_LOCK = threading.RLock()
_RUN_LOCK = threading.Lock()      # 全局运行锁：抢不到说明已经在跑，绝不重复跑
_STATE = {
    "state": "idle",          # idle | running | done | error
    "run_id": None,
    "progress": 0,
    "message": "",
    "errors": [],
    "started_at": None,
    "finished_at": None,
    "total_comments": 0,
    "candidates": 0,
    "judged": 0,
    "leads": 0,
    "model": "",
}


def _state_set(**kw):
    with _STATE_LOCK:
        _STATE.update(kw)
        return dict(_STATE)


def state():
    """给 /api/kw/leads/state 用：状态 + 进度 + 最近的错误"""
    with _STATE_LOCK:
        st = dict(_STATE)
        st["errors"] = list(_STATE.get("errors") or [])
    st["running"] = st.get("state") == "running"
    return st


def is_running():
    return _RUN_LOCK.locked()


def _progress(pct, message="", emit=True, **extra):
    with _STATE_LOCK:
        _STATE["progress"] = round(max(0.0, min(100.0, float(pct))), 1)
        if message:
            _STATE["message"] = str(message)
    payload = {"state": "running", "progress": round(float(pct), 1),
               "message": str(message or "")}
    payload.update({k: v for k, v in extra.items() if v is not None})
    _emit_ev(emit, "lead_progress", **payload)


def _emit_ev(enabled, type_, **payload):
    """沿用现有事件总线（kw.events 的全局 seq），不另起一条流"""
    if not enabled:
        return
    try:
        kw_events.get().emit(type_, **payload)
    except Exception:
        pass


def _log(enabled, level, msg):
    if not enabled:
        return
    try:
        kw_events.get().log(level, msg, "leads")
    except Exception:
        pass


# ---------------- 规则引擎（app/analyze/lead.py） ----------------

_ENGINE = None


def _engine():
    """懒加载规则引擎；正常走包导入，失败则按文件路径加载（打包后也适用）"""
    global _ENGINE
    if _ENGINE is not None:
        return _ENGINE
    try:
        from analyze import lead as _le
        _ENGINE = _le
        return _ENGINE
    except Exception:
        pass
    path = os.path.join(_APP, "analyze", "lead.py")
    spec = importlib.util.spec_from_file_location("kw_rule_lead", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _ENGINE = mod
    return _ENGINE


# ---------------- 文本处理 ----------------

def visible_text(text):
    """去掉表情名/emoji/@提及/标点后的可见文字，用来判纯表情和数有效字数"""
    t = EMOJI_BRACKET.sub("", text or "")
    t = AT_MENTION.sub("", t)
    t = EMOJI_ANY.sub("", t)
    t = PUNCT.sub("", t)
    return t.strip()


def _is_promo(text, nickname, strong_hit):
    """同行/商家自荐判定：命中话术直接排除；只有昵称可疑时，放过强意图的评论"""
    hits = [w for w in SELF_PROMO if w in (text or "")]
    if hits:
        return True, "商家自荐:" + hits[0]
    nick_hits = [w for w in NICK_PROMO if w in (nickname or "")]
    if nick_hits and not strong_hit:
        return True, "同行昵称:" + nick_hits[0]
    return False, ""


def prefilter(comments, min_score=3.0):
    """第一段：规则打分 + 排除噪声，返回 (候选列表, 统计)

    候选结构（内部用）：{cid, aweme_id, nickname, text, like, publish_time, uid,
                        rule_intent, rule_score(0~10), rule_hit}
    """
    eng = _engine()
    cands, stat = [], {"total": 0, "emoji": 0, "at": 0, "short": 0,
                       "promo": 0, "no_intent": 0, "low": 0, "candidates": 0}
    try:
        thr = max(0.0, float(min_score))
    except (TypeError, ValueError):
        thr = float(DEFAULT_LEAD["min_score"])

    for c in comments or []:
        stat["total"] += 1
        raw = (c.get("text") or "").strip()
        vis = visible_text(raw)

        # 纯表情 / 纯符号
        if not vis:
            stat["emoji"] += 1
            continue
        # 纯 @（去掉 @ 之后什么都不剩）
        if not AT_MENTION.sub("", raw).strip(" \t\r\n"):
            stat["at"] += 1
            continue
        # 字数过短
        if len(vis) < MIN_CHARS:
            stat["short"] += 1
            continue

        intent, weight, hit = eng.classify(raw)
        if not intent:                      # RULES 没覆盖 → 补充意图词兜底
            intent, weight, hit = _supplement_classify(raw)
        if not intent:
            stat["no_intent"] += 1
            continue

        score100 = eng.score_lead(c, weight)
        story, _sh = eng.is_story_talk(raw)
        if story:                      # 聊剧情里的价格/成本，不是真需求
            score100 *= 0.15
            intent = intent + "(剧情讨论)"
        pre = round(score100 / 10.0, 2)      # 0~10 分
        strong = weight >= 0.9 or hit in ("多少钱", "价格", "求链接", "什么软件", "哪个软件")

        promo, _why = _is_promo(raw, c.get("nickname"), strong)
        if promo:
            stat["promo"] += 1
            continue
        if pre < thr and not strong:
            stat["low"] += 1
            continue

        cands.append({
            "cid": str(c.get("cid") or ""),
            "aweme_id": str(c.get("aweme_id") or ""),
            "video_title": _title_of(str(c.get("aweme_id") or "")),
            "nickname": (c.get("nickname") or "").strip(),
            "text": raw[:MAX_TEXT],
            "like": c.get("like") or 0,
            "publish_time": c.get("publish_time") or "",
            "uid": c.get("uid") or "",
            "rule_intent": intent,
            "rule_score": pre,
            "rule_hit": hit,
            "rule_reply": eng.draft_reply(intent.split("(")[0], c.get("nickname")),
        })
    stat["candidates"] = len(cands)
    return cands, stat


# ---------------- 评论读取 / 缓存签名 ----------------

def read_all_comments(aweme_ids=None):
    """读 data/kw_comments.jsonl（一行一条），坏行跳过，不抛异常。

    aweme_ids: 只取这些视频的评论；None/空 = 全部
    """
    want = None
    if aweme_ids:
        want = {str(x) for x in aweme_ids if str(x).strip()}
    out = []
    try:
        with open(COMMENTS_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    c = json.loads(line)
                except Exception:
                    continue
                if want and str(c.get("aweme_id")) not in want:
                    continue
                out.append(c)
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return out


def signature(comments):
    """cid 集合哈希：评论没变就不重复调模型"""
    h = hashlib.sha256()
    for cid in sorted(str(c.get("cid") or "") for c in comments or []):
        h.update(cid.encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()[:32]


def read_cache():
    try:
        with open(LEADS_FILE, encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def cache_is_fresh():
    """缓存是否对应当前评论集合（cid 哈希一致即视为新鲜）"""
    cache = read_cache()
    if not cache or not cache.get("sig"):
        return False
    return cache.get("sig") == signature(read_all_comments())


def snapshot(min_score=0, aweme_ids=None):
    """读缓存 → (条数, 条目, meta)；给 GET /api/kw/leads 用"""
    cache = read_cache() or {}
    try:
        thr = float(min_score or 0)
    except (TypeError, ValueError):
        thr = 0.0
    want = None
    if aweme_ids:
        want = {str(x) for x in aweme_ids if str(x).strip()}
    items = []
    for it in (cache.get("leads") or []):
        if want and str(it.get("aweme_id")) not in want:
            continue
        try:
            if float(it.get("score") or 0) >= thr:
                items.append(it)
        except (TypeError, ValueError):
            items.append(it)
    items.sort(key=lambda x: float(x.get("score") or 0), reverse=True)
    meta = {
        "model": cache.get("model") or "",
        "computed_at": cache.get("computed_at") or "",
        "candidates": int(cache.get("candidates") or 0),
        "total_comments": int(cache.get("total_comments") or 0),
        "judged": int(cache.get("judged") or 0),
        "rejected": int(cache.get("rejected") or 0),
        "llm": bool(cache.get("llm")),
        "key_source": cache.get("key_source") or "",
        "run_id": cache.get("run_id") or "",
        "elapsed": cache.get("elapsed") or 0,
        "errors": list(cache.get("errors") or []),
        "sig": cache.get("sig") or "",
    }
    return len(items), items, meta


# ---------------- 配置 ----------------

def lead_conf():
    """读 lead 配置节；key 为空时回退到 rewrite.primary.key（仅当 provider=deepseek）"""
    cfg = appconf.load()
    c = dict(DEFAULT_LEAD)
    for k, v in (cfg.get("lead") or {}).items():
        if v is not None:
            c[k] = v

    key = (c.get("key") or "").strip()
    source = "lead"
    if not key:
        rw = (cfg.get("rewrite") or {}).get("primary") or {}
        if (rw.get("provider") or "").strip().lower() == "deepseek" and (rw.get("key") or "").strip():
            key = rw["key"].strip()
            source = "rewrite.primary"
        else:
            source = "none"
    c["key"] = key
    c["key_source"] = source

    try:
        c["batch_size"] = max(BATCH_MIN, min(BATCH_MAX, int(c.get("batch_size") or DEFAULT_BATCH)))
    except (TypeError, ValueError):
        c["batch_size"] = DEFAULT_BATCH
    try:
        c["concurrency"] = max(1, min(MAX_WORKERS, int(c.get("concurrency") or DEFAULT_CONC)))
    except (TypeError, ValueError):
        c["concurrency"] = DEFAULT_CONC
    try:
        c["min_score"] = max(0.0, float(c.get("min_score")))
    except (TypeError, ValueError):
        c["min_score"] = float(DEFAULT_LEAD["min_score"])
    c["model"] = (c.get("model") or "").strip() or DEFAULT_LEAD["model"]
    c["base_url"] = (c.get("base_url") or "").strip() or DEFAULT_LEAD["base_url"]
    c["enabled"] = bool(c.get("enabled", True))
    return c


# ---------------- 大模型精判 ----------------

SYSTEM_PROMPT = "你是抖音评论线索分析师。只输出 JSON 数组，不要解释、不要 markdown 代码块。"

USER_PROMPT = """下面是一批抖音评论（JSON 数组，每项含 cid/text/like/nickname/intent_hint）。
请逐条判断：这人是不是潜在客户——即对某产品/服务/教程表达了真实需求（想买、想找、想学、想合作、
想咨询），而不是玩梗、吐槽、围观、同行自荐、纯情绪。

硬性要求：
1. 逐条判断，一条都不能漏；cid 必须原样返回（字符串）
2. is_lead=false 也要返回，intent 照实填
3. intent 只能是：购买|咨询|求推荐|吐槽|围观
4. need：一句话说清用户真正想要什么（不超过 30 字，is_lead=false 时留空）
5. score：成交可能性 0-100，60 分以上才值得联系
6. reply：建议回复，口语化、不超过 60 字，不承诺价格、不留联系方式、不诱导私信
7. 只输出 JSON 数组，格式：
[{{"cid":"123","is_lead":true,"intent":"购买","need":"想买同款示例商品","score":82,"reply":"这款有货，我把链接发你看看"}}]

评论：
{payload}"""


def _post_json(url, key, payload, timeout=180):
    """裸 POST（不走系统代理），返回解析后的 JSON；HTTP 错误抛 HTTPError"""
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(k, None)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {key}"})
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _call_llm(conf, system, user, timeout=180, max_tokens=4096):
    """单次调用 → (ok, content 或 错误描述)。带 thinking 报错就去掉该字段重试一次。"""
    base = {"model": conf["model"], "max_tokens": max_tokens, "temperature": 0.3,
            "stream": False,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}]}
    attempts = [dict(base, thinking={"type": "disabled"}), dict(base)]
    last = ""
    for i, payload in enumerate(attempts):
        try:
            d = _post_json(conf["base_url"], conf["key"], payload, timeout=timeout)
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")
            except Exception:
                body = str(e)
            last = f"HTTP {e.code}: {clip(body, 200)}"
            # 400/422 多半是不认 thinking 字段 → 第二轮已经去掉，继续；其它错误直接再试一次
            continue
        except Exception as e:
            last = f"{type(e).__name__}: {clip(e, 160)}"
            continue
        try:
            msg = ((d.get("choices") or [{}])[0].get("message") or {})
            content = msg.get("content")
            if isinstance(content, list):
                content = "".join(x.get("text", "") for x in content if isinstance(x, dict))
            content = (content or "").strip()
            if content:
                return True, content
            last = "返回内容为空"
        except Exception as e:
            last = f"响应解析失败: {type(e).__name__}: {clip(e, 120)}"
    return False, last or "调用失败"


def _parse_items(raw):
    """从模型输出里抠出 JSON 数组 → {cid: 判定}；抠不出来抛异常"""
    s = (raw or "").strip()
    s = re.sub(r"^```(?:json|JSON)?", "", s)
    s = re.sub(r"```$", "", s).strip()
    m = re.search(r"\[.*\]", s, re.DOTALL)
    if not m:
        raise ValueError("未找到 JSON 数组")
    arr = json.loads(m.group(0))
    if not isinstance(arr, list):
        raise ValueError("返回不是数组")
    out = {}
    for it in arr:
        if not isinstance(it, dict):
            continue
        cid = str(it.get("cid") or "").strip()
        if not cid:
            continue
        out[cid] = it
    if not out:
        raise ValueError("数组里没有可用的 cid")
    return out


def _truthy(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    return str(v or "").strip().lower() in ("true", "1", "yes", "y", "是")


def _num(v, default=0.0):
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return float(default)


def judge_batch(conf, batch):
    """判一批 → (judged_map 或 None, error)；解析失败重试 1 次"""
    payload = [{"cid": c["cid"], "text": c["text"][:MAX_TEXT],
                "like": c.get("like") or 0,
                "nickname": (c.get("nickname") or "")[:20],
                "intent_hint": c.get("rule_intent") or ""} for c in batch]
    user = USER_PROMPT.replace("{payload}", json.dumps(payload, ensure_ascii=False))
    last = ""
    for attempt in range(2):
        prompt = user if attempt == 0 else (
            user + "\n\n注意：上一次返回无法解析。请只输出一个合法 JSON 数组，不要任何解释文字。")
        ok, raw = _call_llm(conf, SYSTEM_PROMPT, prompt)
        if not ok:
            last = raw
            continue
        try:
            return _parse_items(raw), ""
        except Exception as e:
            last = f"{type(e).__name__}: {clip(e, 100)} | 原文: {clip(raw, 160)}"
    return None, last


def _rule_item(c):
    """规则结果转成统一条目（模型不可用/该批降级时用）"""
    intent = INTENT_MAP.get((c.get("rule_intent") or "").split("(")[0], "咨询")
    return {
        "cid": c["cid"],
        "aweme_id": c.get("aweme_id") or "",
        "nickname": c.get("nickname") or "",
        "text": c.get("text") or "",
        "like": c.get("like") or 0,
        "uid": c.get("uid") or "",
        "publish_time": c.get("publish_time") or "",
        "intent": intent,
        "need": "",
        "score": round(float(c.get("rule_score") or 0) * 10, 1),
        "reply": c.get("rule_reply") or "",
        "source": "rule",
        "rule_intent": c.get("rule_intent") or "",
        "rule_hit": c.get("rule_hit") or "",
    }


def _llm_item(c, j):
    """模型判定转成统一条目；is_lead=false 返回 None（模型漏字段时按 score≥60 兜底）"""
    if "is_lead" in j:
        is_lead = _truthy(j.get("is_lead"))
    else:
        is_lead = _num(j.get("score"), 0) >= 60
    if not is_lead:
        return None
    intent = (j.get("intent") or "").strip()
    if intent not in INTENTS:
        intent = INTENT_MAP.get((c.get("rule_intent") or "").split("(")[0], "咨询")
    score = max(0.0, min(100.0, _num(j.get("score"), 0)))
    return {
        "cid": c["cid"],
        "aweme_id": c.get("aweme_id") or "",
        "nickname": c.get("nickname") or "",
        "text": c.get("text") or "",
        "like": c.get("like") or 0,
        "uid": c.get("uid") or "",
        "publish_time": c.get("publish_time") or "",
        "intent": intent,
        "need": clip(j.get("need") or "", 60),
        "score": round(score, 1),
        "reply": clip(j.get("reply") or "", 80) or c.get("rule_reply") or "",
        "source": "llm",
        "rule_intent": c.get("rule_intent") or "",
        "rule_hit": c.get("rule_hit") or "",
    }


# ---------------- 主流程 ----------------

_TITLE_CACHE = {}
_INDEX_CACHE = None


def _title_of(aid):
    """aweme_id → 视频标题（索引优先，缺了就用 id 占位）"""
    if not aid:
        return ""
    if aid in _TITLE_CACHE:
        return _TITLE_CACHE[aid]
    global _INDEX_CACHE
    if _INDEX_CACHE is None:
        try:
            try:
                from kw import store as _s
            except Exception:
                import store as _s
            _INDEX_CACHE = _s.read_video_index() or {}
        except Exception:
            _INDEX_CACHE = {}
    t = ((_INDEX_CACHE.get(aid) or {}).get("title") or "")
    _TITLE_CACHE[aid] = t
    return t


def run(refresh=False, min_score=None, emit=True, aweme_ids=None):
    """跑一次筛选（同步）。返回落盘的那个结果 dict。

    - refresh=False 且缓存签名一致 → 直接用缓存，不调模型
    - refresh=True → 无条件重算
    - aweme_ids: 只筛这些视频的评论；None/空 = 全部
    """
    t0 = time.time()
    conf = lead_conf()
    thr = conf["min_score"] if min_score is None else float(min_score)

    scope = sorted({str(x) for x in (aweme_ids or []) if str(x).strip()})
    comments = read_all_comments(scope or None)
    sig = signature(comments)
    cache = read_cache()

    if not refresh and cache and cache.get("sig") == sig and list(cache.get("scope") or []) == scope:
        _progress(100, "缓存命中，未调用模型", emit, candidates=cache.get("candidates"),
                  leads=len(cache.get("leads") or []))
        st = _state_set(state="done", progress=100,
                        message=f"缓存命中（{cache.get('computed_at') or ''}）",
                        total_comments=cache.get("total_comments") or len(comments),
                        candidates=cache.get("candidates") or 0,
                        leads=len(cache.get("leads") or []),
                        model=cache.get("model") or conf["model"],
                        errors=list(cache.get("errors") or []),
                        finished_at=now_iso())
        _emit_ev(emit, "lead_done", total=st["total_comments"], candidates=st["candidates"],
                 leads=st["leads"], judged=cache.get("judged") or 0,
                 elapsed=0, cached=True, errors=st["errors"])
        return dict(cache, ok=True)

    run_id = time.strftime("%Y%m%d_%H%M%S")
    errors = []
    _state_set(run_id=run_id, total_comments=len(comments), candidates=0, judged=0,
               leads=0, model=conf["model"], errors=[], started_at=now_iso(),
               finished_at=None, progress=0, message="读取评论…")
    _log(emit, "info", f"线索筛选开始：评论 {len(comments)} 条，规则预筛阈值 {thr}")
    _progress(5, f"读取评论 {len(comments)} 条", emit)

    if not comments:
        res = {"ok": True, "run_id": run_id, "computed_at": now_iso(), "model": conf["model"],
               "total_comments": 0, "candidates": 0, "judged": 0, "rejected": 0,
               "llm": False, "key_source": conf["key_source"], "sig": sig, "scope": scope,
               "leads": [], "errors": ["没有评论数据（data/kw_comments.jsonl 为空）"],
               "elapsed": round(time.time() - t0, 2)}
        _write_json(LEADS_FILE, res)
        st = _state_set(state="done", progress=100, message="没有评论数据",
                        errors=res["errors"], finished_at=now_iso())
        _emit_ev(emit, "lead_done", total=0, candidates=0, leads=0, judged=0,
                 elapsed=res["elapsed"], errors=res["errors"])
        return res

    # ---- 第一段：规则预筛 ----
    cands, stat = prefilter(comments, thr)
    _progress(40, f"规则预筛：{stat['total']} 条 → 候选 {len(cands)} 条", emit,
              candidates=len(cands))
    _log(emit, "info",
         f"规则预筛：候选 {len(cands)}（表情{stat['emoji']} @{stat['at']} 过短{stat['short']} "
         f"同行{stat['promo']} 无意向{stat['no_intent']} 低分{stat['low']}）")

    # ---- 第二段：大模型精判 ----
    llm_map, judged = {}, 0
    if not cands:
        pass
    elif not conf["enabled"]:
        errors.append("lead.enabled=false，跳过大模型精判（只用规则结果）")
    elif not conf["key"]:
        errors.append("未配置 API Key（lead.key 与 rewrite.primary.key 都为空），已降级为规则结果")
    else:
        size = conf["batch_size"]
        batches = [cands[i:i + size] for i in range(0, len(cands), size)]
        conc = conf["concurrency"]
        _progress(45, f"大模型精判：{len(batches)} 批（每批 ≤{size} 条，并发 {conc}）", emit)
        _log(emit, "info",
             f"大模型精判：{len(cands)} 条 / {len(batches)} 批，模型 {conf['model']}，"
             f"key 来源 {conf['key_source']}")
        done_n = 0
        with ThreadPoolExecutor(max_workers=conc) as ex:
            futs = {ex.submit(judge_batch, conf, b): b for b in batches}
            for fut in as_completed(futs):
                batch = futs[fut]
                try:
                    got, err = fut.result()
                except Exception as e:
                    got, err = None, f"{type(e).__name__}: {clip(e, 160)}"
                if got:
                    llm_map.update(got)
                    judged += len(got)
                else:
                    errors.append(f"第 {done_n + 1} 批降级为规则结果：{clip(err, 200)}")
                done_n += 1
                _progress(45 + 50 * done_n / max(1, len(batches)),
                          f"精判 {done_n}/{len(batches)} 批（累计判定 {judged} 条）", emit,
                          judged=judged)
                _state_set(judged=judged)

    # ---- 合并 ----
    leads, rejected = [], 0
    for c in cands:
        j = llm_map.get(c["cid"])
        if j is None:
            item = _rule_item(c)          # 没判到（模型关闭/该批降级/漏条）→ 用规则结果
        else:
            item = _llm_item(c, j)
            if item is None:
                rejected += 1
                continue
        leads.append(item)
    leads.sort(key=lambda x: float(x.get("score") or 0), reverse=True)

    res = {
        "ok": True,
        "run_id": run_id,
        "computed_at": now_iso(),
        "model": conf["model"],
        "total_comments": len(comments),
        "candidates": len(cands),
        "judged": judged,
        "rejected": rejected,
        "llm": bool(llm_map),      # 是否真的拿到了模型判定（全降级时为 False）
        "key_source": conf["key_source"],
        "sig": sig,
        "stats": stat,
        "leads": leads,
        "errors": errors,
        "elapsed": round(time.time() - t0, 2),
    }
    # 局部筛选：与已有缓存合并（按 cid 去重），避免覆盖其它视频的线索
    if scope:
        try:
            prev = read_cache() or {}
            keep = [l for l in (prev.get("leads") or [])
                    if str(l.get("aweme_id")) not in set(scope)]
            seen = {str(l.get("cid")) for l in keep}
            merged = keep + [l for l in (res.get("leads") or [])
                             if str(l.get("cid")) not in seen]
            merged.sort(key=lambda x: float(x.get("score") or 0), reverse=True)
            res["leads"] = merged
            res["mixed"] = True
        except Exception:
            pass
    try:
        _write_json(LEADS_FILE, res)
    except Exception as e:
        errors.append(f"结果落盘失败：{type(e).__name__}: {clip(e, 160)}")

    _progress(100, f"完成：候选 {len(cands)} → 线索 {len(leads)}", emit,
              candidates=len(cands), leads=len(leads))
    _state_set(state="done", progress=100,
               message=f"完成：候选 {len(cands)} → 线索 {len(leads)}",
               total_comments=len(comments), candidates=len(cands), judged=judged,
               leads=len(leads), model=conf["model"], errors=errors,
               finished_at=now_iso())
    _log(emit, "ok", f"线索筛选完成：{len(leads)} 条线索，耗时 {res['elapsed']}s")
    _emit_ev(emit, "lead_done", total=len(comments), candidates=len(cands),
             leads=len(leads), judged=judged, elapsed=res["elapsed"],
             cached=False, errors=errors)
    return res


def _run_guarded(refresh=False, min_score=None, emit=True, aweme_ids=None):
    """线程入口：抢全局锁，抢不到直接退出（避免并发重复跑）"""
    if not _RUN_LOCK.acquire(blocking=False):
        return None
    try:
        return run(refresh=refresh, min_score=min_score, emit=emit, aweme_ids=aweme_ids)
    except Exception as e:
        err = f"{type(e).__name__}: {clip(e, 200)}"
        _state_set(state="error", message=f"筛选失败: {err}",
                   errors=[err], finished_at=now_iso())
        _log(emit, "error", f"线索筛选失败: {err}")
        _emit_ev(emit, "lead_done", total=0, candidates=0, leads=0, judged=0,
                 elapsed=0, cached=False, errors=[err])
        return {"ok": False, "error": err}
    finally:
        _RUN_LOCK.release()


def start_async(refresh=False, min_score=None, emit=True, aweme_ids=None):
    """后台线程跑筛选 → True 表示已启动；False 表示已在跑（不重复起）"""
    if is_running():
        return False
    _state_set(state="running", progress=0, message="启动中…", errors=[],
               started_at=now_iso(), finished_at=None)
    t = threading.Thread(target=_run_guarded, args=(refresh, min_score, emit, aweme_ids),
                         name="kw-leads", daemon=True)
    t.start()
    return True


def ensure_fresh(emit=True):
    """缓存缺失/评论集合变了 → 后台重算；返回是否启动了新任务"""
    if is_running():
        return False
    if cache_is_fresh():
        return False
    return start_async(refresh=False, emit=emit)

_VC_CACHE = {"key": None, "val": None}


def videos_with_counts():
    """返回可筛选的视频清单：[{aweme_id, title, comments}]，按评论数降序"""
    import os as _os
    # 按评论文件 mtime + 索引 mtime 缓存，避免每次前台刷新都全量扫一遍
    try:
        k1 = _os.path.getmtime(COMMENTS_FILE)
    except Exception:
        k1 = 0
    try:
        from kw import store as _st0
        k2 = _os.path.getmtime(_st0.VIDEO_INDEX_FILE)
    except Exception:
        k2 = 0
    _key = (k1, k2)
    if _VC_CACHE["key"] == _key and _VC_CACHE["val"] is not None:
        return _VC_CACHE["val"]
    counts = {}
    for c in read_all_comments():
        vid = str(c.get("aweme_id") or "")
        if vid:
            counts[vid] = counts.get(vid, 0) + 1
    titles = {}
    try:
        with open(_os.path.join(_os.path.dirname(COMMENTS_FILE), "kw_videos.json"), encoding="utf-8") as f:
            for v in (json.load(f) or {}).get("items") or []:
                titles[str(v.get("aweme_id"))] = v.get("title") or ""
    except Exception:
        pass
    # 第二来源：长期视频索引（跨运行累积，最可靠）
    try:
        try:
            from kw import store as _store
        except Exception:
            import store as _store
        for aid, meta in (_store.read_video_index() or {}).items():
            if not titles.get(aid):
                titles[aid] = (meta or {}).get("title") or ""
    except Exception:
        pass

    # 第三来源：拆解报告（新老两个目录都扫）
    import os as _os2
    root = _os2.path.dirname(_os2.path.dirname(_os2.path.dirname(_os2.path.abspath(__file__))))
    for vid in list(counts):
        if titles.get(vid):
            continue
        for sub in (("out", "decompose"), ("app", "out", "decompose")):
            try:
                rp = _os2.path.join(root, *sub, vid + ".json")
                if _os2.path.exists(rp):
                    titles[vid] = (json.load(open(rp, encoding="utf-8")).get("meta") or {}).get("desc") or ""
                    if titles[vid]:
                        break
            except Exception:
                continue
    out = [{"aweme_id": k, "title": titles.get(k, ""), "comments": n}
           for k, n in counts.items()]
    _VC_CACHE["key"] = _key
    _VC_CACHE["val"] = out
    out.sort(key=lambda x: x["comments"], reverse=True)
    return out
