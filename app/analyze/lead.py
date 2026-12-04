# -*- coding: utf-8 -*-
"""评论线索筛选：从评论里找出「表达真实需求」的人。
只输出报告和待审核话术草稿，**不发送任何内容**。

用法：
  python app/analyze/lead.py --input out/douyin_comments_full.json --out out
"""
import os
import sys
import json
import re
import argparse
import datetime
from collections import Counter

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# 意图规则：命中即归类。(关键词, 意图, 权重)
RULES = [
    (("怎么做", "怎么弄", "怎么制作", "如何做", "教程", "教我", "求教", "求教程", "讲解一下"), "求教程", 0.85),
    (("什么软件", "什么工具", "用的什么", "哪个软件", "什么模型", "哪个模型", "什么ai", "用什么做"), "求工具", 0.95),
    (("多少钱", "价格", "收费", "怎么卖", "报价", "费用"), "询价", 0.90),
    (("接单", "合作", "私信我", "联系我", "带带", "求带", "收徒", "拜师", "带我一个"), "求合作", 0.90),
    (("我也想", "一直想", "想做", "想学", "能不能教", "可以教吗"), "学习意愿", 0.65),
    (("做不好", "不会做", "搞不定", "太难了", "学不会", "没思路"), "痛点自述", 0.60),
    (("我要", "我想要", "哪里买", "求链接", "有没有链接"), "购买意图", 0.80),
]

# 排除：纯情绪/玩梗/表情
NOISE = re.compile(r"^[\s\[\]（）()0-9\W]*$")

# 剧情讨论语境：出现这些词说明是在聊故事里的价格/成本，不是真实购买需求
STORY_CONTEXT = ("成本", "本钱", "一斤", "鸡蛋", "炒面", "算账", "算成本", "挣多少",
                 "押金", "租金", "租车", "份卖", "赚多少", "不跑", "剧情", "剧中",
                 "这集", "第几集", "段子", "编剧", "演得", "演技")


def is_story_talk(text):
    t = text or ""
    hits = [w for w in STORY_CONTEXT if w in t]
    return len(hits) >= 1, hits


def classify(text):
    """返回 (意图, 权重, 命中词)"""
    t = text or ""
    for kws, intent, w in RULES:
        for k in kws:
            if k in t:
                return intent, w, k
    return "", 0.0, ""


def is_question(text):
    t = text or ""
    return t.rstrip().endswith(("？", "?")) or any(w in t for w in ("吗", "怎么", "多少", "什么", "哪里"))


def score_lead(c, intent_w):
    """线索分：意图 45% + 互动 20% + 提问 15% + 时效 20%"""
    like = c.get("like") or 0
    interaction = min(like / 50.0, 1.0)               # 50 赞封顶
    question = 1.0 if is_question(c.get("text")) else 0.0
    # 时效：30 天内满分，90 天衰减到 0.3
    recency = 0.5
    pt = c.get("publish_time") or ""
    try:
        dt = datetime.datetime.fromisoformat(pt)
        days = (datetime.datetime.now().astimezone() - dt).days
        recency = 1.0 if days <= 30 else max(0.3, 1.0 - (days - 30) / 90 * 0.7)
    except Exception:
        pass
    return round(100 * (0.45 * intent_w + 0.20 * interaction + 0.15 * question + 0.20 * recency), 1)


def draft_reply(intent, nickname):
    """按意图生成话术草稿（人工审核后才可能发送）"""
    m = {
        "求教程": "我们最近整理了完整流程，可以先把关键步骤发你参考",
        "求工具": "用的都是现成工具，我把名称和用途整理一下发你",
        "询价": "具体看需求范围，我先把明细发你对比一下",
        "求合作": "可以聊聊，我这边主要做 AI 漫剧的内容制作",
        "学习意愿": "入门不难，关键是流程顺序，我可以给你个上手路径",
        "痛点自述": "这个问题挺常见，多数是流程顺序没对，我可以具体说下",
        "购买意图": "有的，我把链接和使用说明一起发你",
    }
    return m.get(intent, "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", default="out")
    ap.add_argument("--min-score", type=float, default=55)
    a = ap.parse_args()

    rows = json.load(open(a.input, encoding="utf-8"))
    print(f"输入评论 {len(rows)} 条\n")

    leads, noise, other = [], 0, 0
    intent_stat = Counter()

    for c in rows:
        text = (c.get("text") or "").strip()
        if not text or NOISE.match(text) or len(text) < 4:
            noise += 1
            continue
        intent, w, kw = classify(text)
        if not intent:
            other += 1
            continue
        # 剧情讨论降权：聊故事里的价格/成本，不算真实需求
        story, shits = is_story_talk(text)
        if story:
            w *= 0.15
            intent = intent + "(剧情讨论)"
        intent_stat[intent] += 1
        s = score_lead(c, w)
        if s < 20:
            other += 1
            continue
        leads.append({
            "score": s,
            "intent": intent,
            "hit": kw,
            "text": text[:120],
            "like": c.get("like"),
            "publish_time": c.get("publish_time"),
            "nickname": c.get("nickname"),
            "uid": c.get("uid"),
            "cid": c.get("cid"),
            "aweme_id": c.get("aweme_id"),
            "level": c.get("level"),
            "draft_reply": draft_reply(intent, c.get("nickname")),
        })

    leads.sort(key=lambda x: x["score"], reverse=True)
    hot = [x for x in leads if x["score"] >= a.min_score]

    print(f"分层结果:")
    print(f"  有效线索   : {len(leads)} 条（命中意图关键词）")
    print(f"  其中高价值 : {len(hot)} 条（≥{a.min_score} 分）")
    print(f"  无意图评论 : {other} 条")
    print(f"  纯表情/无效: {noise} 条")
    print(f"\n意图分布: {dict(intent_stat) or '无'}")

    if hot:
        print(f"\n=== 高价值线索（前 10）===")
        for l in hot[:10]:
            print(f"  {l['score']:>5}分 [{l['intent']}] 赞{l['like']} {l['nickname']}")
            print(f"         {l['text'][:60]}")
            print(f"         建议话术: {l['draft_reply']}")
    else:
        print("\n=== 没有高价值线索 ===")
        print("说明：这批评论里没有人在表达需求（大多数是剧情讨论/情绪表达）。")

    os.makedirs(a.out, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_json = os.path.join(a.out, f"leads_{ts}.json")
    out_md = os.path.join(a.out, f"leads_{ts}.md")

    with open(out_json, "w", encoding="utf-8") as f:
        json.dump({"generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                   "total_comments": len(rows), "leads": leads,
                   "note": "仅筛选与话术草稿，未发送任何内容"}, f, ensure_ascii=False, indent=1)

    lines = [f"# 评论线索报告（{datetime.datetime.now():%Y-%m-%d %H:%M}）", "",
             f"- 评论总数：{len(rows)}",
             f"- 有效线索：{len(leads)}（高价值 {len(hot)}）",
             f"- 意图分布：{dict(intent_stat) or '无'}", "",
             "> 本报告只做筛选，**没有发送任何消息**。", "",
             "| 分数 | 意图 | 赞 | 用户 | 评论 | 建议话术 |",
             "|---|---|---|---|---|---|"]
    for l in leads[:50]:
        lines.append(f"| {l['score']} | {l['intent']} | {l['like']} | {l['nickname']} | "
                     f"{l['text'][:40].replace('|','/')} | {l['draft_reply']} |")
    with open(out_md, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    print(f"\n输出:\n  {out_json}\n  {out_md}")


if __name__ == "__main__":
    sys.exit(main())
