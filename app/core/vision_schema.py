# -*- coding: utf-8 -*-
"""画面分析：结构化 schema + 跨段合并去重。

解决旧提示词的 8 个毛病：
1. 每段都重写"固定机位/暖光/书架" → 视觉风格只在全片写一次
2. 时间码越界（0s 段写到 01:00，和 60s 段重叠）→ 统一相对秒数 + 段窗口裁剪
3. 段落格式不统一（有的带 一、二、三，有的不带）→ 固定 schema
4. 相对时间/绝对时间混用 → 全部输出相对该段的秒偏移，合并时再加偏移
5. 同一条结论重复 → 跨段去重
6. 修辞混进结构分析 → 结构只留 钩子/推进/收束 三段
7. 全是形容词没有量化 → 镜头切换数、花字次数、图表时刻
8. 没有全片时间轴 → 合并出 timeline
"""
import json
import re

SCHEMA_PROMPT = """你是短视频画面拆解专家。下面这条视频的第 {idx} 段，时长 {dur:.0f} 秒。

只输出 JSON（不要 Markdown、不要解释），字段严格如下：

{{
  "structure": [
    {{"part": "钩子|推进|收束", "start": 0.0, "end": 3.0, "what": "这一小段具体做了什么（不超过30字）"}}
  ],
  "shots": {{
    "type": "固定机位|手持|运镜",
    "size": "近景|中景|全景|特写",
    "cuts": 3,
    "avg_shot_sec": 20.0,
    "transitions": ["硬切", "图表转场"]
  }},
  "text_overlay": {{
    "subtitle": true,
    "keywords": [{{"t": 12.0, "text": "关键词", "style": "黄字/红字/绿底"}}],
    "charts": [{{"t": 46.0, "kind": "折线图|天平动画|思维导图|无", "topic": "图示讲的是什么"}}]
  }},
  "scene": {{
    "tone": "暖黄|冷调|中性",
    "light": "硬光|柔光|单侧光",
    "bg": "书架|纯色|户外",
    "person": "年轻男性浅色衬衫"
  }},
  "reusable": [{{"point": "可借鉴的做法（不超过25字）", "evidence_t": 46.0}}]
}}

规则：
- start/end/t/evidence_t 一律是本段的相对秒数（0 到 {dur:.0f}），不要写 00:33 这种。
- structure 最多 3 条，reusable 最多 2 条，没有就空数组。
- 只写画面能看到的，不要推测剧情和观点。
"""


def _num(v, default=0.0):
    try:
        return float(v)
    except Exception:
        return default


def parse(text, dur):
    """把模型输出解析成结构化 dict；失败返回 None"""
    if not text:
        return None
    t = text.strip()
    m = re.search(r"\{.*\}", t, re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except Exception:
        return None
    if not isinstance(d, dict):
        return None

    out = {"dur": dur, "structure": [], "shots": {}, "text_overlay": {},
           "scene": {}, "reusable": []}

    for s in (d.get("structure") or [])[:3]:
        if not isinstance(s, dict):
            continue
        a = max(0.0, min(dur, _num(s.get("start"))))
        b = max(a, min(dur, _num(s.get("end"), a)))
        out["structure"].append({"part": str(s.get("part") or "推进")[:4],
                                 "start": a, "end": b,
                                 "what": str(s.get("what") or "")[:60]})

    sh = d.get("shots") or {}
    out["shots"] = {
        "type": str(sh.get("type") or "")[:12],
        "size": str(sh.get("size") or "")[:10],
        "cuts": int(_num(sh.get("cuts"))),
        "avg_shot_sec": round(_num(sh.get("avg_shot_sec")), 1),
        "transitions": [str(x)[:10] for x in (sh.get("transitions") or [])][:4],
    }

    to = d.get("text_overlay") or {}
    kws = []
    for k in (to.get("keywords") or [])[:8]:
        if isinstance(k, dict):
            tt = max(0.0, min(dur, _num(k.get("t"))))
            kws.append({"t": tt, "text": str(k.get("text") or "")[:20],
                        "style": str(k.get("style") or "")[:10]})
    charts = []
    for c in (to.get("charts") or [])[:6]:
        if isinstance(c, dict):
            tt = max(0.0, min(dur, _num(c.get("t"))))
            charts.append({"t": tt, "kind": str(c.get("kind") or "")[:16],
                           "topic": str(c.get("topic") or "")[:40]})
    out["text_overlay"] = {"subtitle": bool(to.get("subtitle")),
                           "keywords": kws, "charts": charts}

    sc = d.get("scene") or {}
    out["scene"] = {k: str(sc.get(k) or "")[:24] for k in ("tone", "light", "bg", "person")}

    for r in (d.get("reusable") or [])[:2]:
        if isinstance(r, dict):
            out["reusable"].append({"point": str(r.get("point") or "")[:40],
                                    "t": max(0.0, min(dur, _num(r.get("evidence_t"))))})
    return out


def fmt_sec(sec):
    sec = int(max(0, sec))
    return f"{sec // 60:02d}:{sec % 60:02d}"


def to_lines(st, offset):
    """单段 → 紧凑文本（不重复风格，只写本段事实）"""
    o = offset
    lines = []
    if st.get("structure"):
        parts = []
        for s in st["structure"]:
            parts.append(f'{s["part"]} {fmt_sec(o + s["start"])}-{fmt_sec(o + s["end"])}：{s["what"]}')
        lines.append("结构｜" + "；".join(parts))
    sh = st.get("shots") or {}
    if sh:
        seg = [x for x in (sh.get("type"), sh.get("size")) if x]
        if sh.get("cuts"):
            seg.append(f'切换 {sh["cuts"]} 次')
        if sh.get("avg_shot_sec"):
            seg.append(f'平均镜头 {sh["avg_shot_sec"]}s')
        if sh.get("transitions"):
            seg.append("转场 " + "/".join(sh["transitions"]))
        if seg:
            lines.append("镜头｜" + " · ".join(seg))
    to = st.get("text_overlay") or {}
    if to.get("keywords"):
        lines.append("花字｜" + "；".join(
            f'{fmt_sec(o + k["t"])} {k["text"]}{"(" + k["style"] + ")" if k.get("style") else ""}'
            for k in to["keywords"][:6]))
    if to.get("charts"):
        lines.append("图示｜" + "；".join(
            f'{fmt_sec(o + c["t"])} {c["kind"]}·{c["topic"]}' for c in to["charts"][:4]))
    return lines


def merge(items):
    """多段结构化结果 → {summary_md, timeline, reusable}
    items: [{"time": offset, "structured": st}]
    """
    parsed = [x for x in items if x.get("structured")]
    if not parsed:
        return {"summary_md": "", "timeline": [], "reusable": []}

    # 全片场景：取出现最多的取值
    def mode(key):
        cnt = {}
        for x in parsed:
            v = ((x["structured"].get("scene") or {}).get(key) or "").strip()
            if v:
                cnt[v] = cnt.get(v, 0) + 1
        return sorted(cnt.items(), key=lambda kv: -kv[1])[0][0] if cnt else ""

    scene_line = "　".join(f"{k}：{mode(k)}" for k in ("tone", "light", "bg", "person") if mode(k))

    # 镜头统计
    cuts = sum(int((x["structured"].get("shots") or {}).get("cuts") or 0) for x in parsed)
    types = {}
    for x in parsed:
        v = ((x["structured"].get("shots") or {}).get("type") or "").strip()
        if v:
            types[v] = types.get(v, 0) + 1

    # 时间轴
    timeline = []
    for x in parsed:
        off = _num(x.get("time"))
        for s in x["structured"].get("structure") or []:
            timeline.append({"start": round(off + s["start"], 1),
                             "end": round(off + s["end"], 1),
                             "part": s["part"], "what": s["what"]})
    timeline.sort(key=lambda z: z["start"])

    # 可复用要点去重（按文本前 12 字归并）
    seen, reusable = set(), []
    for x in parsed:
        off = _num(x.get("time"))
        for r in x["structured"].get("reusable") or []:
            key = re.sub(r"\s+", "", r["point"])[:12]
            if not key or key in seen:
                continue
            seen.add(key)
            reusable.append({"point": r["point"], "t": round(off + r["t"], 1)})
    reusable = reusable[:6]

    # 汇总 markdown
    md = []
    md.append(f"共 {len(parsed)} 段，镜头切换合计 {cuts} 次"
              + (f"（{'/'.join(types.keys())}）" if types else ""))
    if scene_line:
        md.append("全片视觉｜" + scene_line)
    if timeline:
        md.append("")
        md.append("全片时间轴｜" + "　".join(
            f'{fmt_sec(t["start"])}-{fmt_sec(t["end"])} {t["part"]}' for t in timeline[:12]))
    if reusable:
        md.append("")
        md.append("可复用要点（已跨段去重）")
        for i, r in enumerate(reusable, 1):
            md.append(f'{i}. {r["point"]}（{fmt_sec(r["t"])} 实证）')
    return {"summary_md": "\n".join(md), "timeline": timeline, "reusable": reusable}
