# -*- coding: utf-8 -*-
"""阶段二：按 include 词筛选标题 + 截断数量，产出前端表格数据。

只做筛选/归一化/落盘，不碰网络。
"""
import re

from kw.context import StageResult

STAGE = "filter"


def split_terms(value):
    """include 可能是 ['示例商品','示例品类'] 或 '示例商品 示例品类,示例品类' → 统一成词表"""
    if not value:
        return []
    if isinstance(value, (list, tuple, set)):
        out = []
        for v in value:
            out.extend(split_terms(v))
        return out
    parts = re.split(r"[,，\s]+", str(value))
    return [p.strip() for p in parts if p.strip()]


def to_item(v):
    """搜索原始行 → 契约里的视频字段（前端画表格用）"""
    title = (v.get("title") or "").strip()
    tags = v.get("hashtags")
    if not tags:
        tags = re.findall(r"#([^#\s]+)", title)
    return {
        "aweme_id": str(v.get("aweme_id") or ""),
        "title": title,
        "author": v.get("author_name") or v.get("author") or "",
        "author_sec_uid": v.get("author_sec_uid") or "",
        "author_fans": v.get("author_fans"),
        "like": v.get("like"),
        "comment": v.get("comment"),
        "collect": v.get("collect"),
        "share": v.get("share"),
        "publish_time": v.get("publish_time") or "",
        "duration_sec": v.get("duration_sec"),
        "url": v.get("video_url") or v.get("url") or "",
        "hashtags": list(tags or []),
    }


def run(ctx):
    ctx.stage_start(STAGE, "按筛选词过滤")
    rows = ctx.results.get("search") or []
    terms = split_terms(ctx.options.get("include"))
    max_videos = max(1, int(ctx.options.get("max") or 10))

    if terms:
        # 匹配归一化：忽略空格/大小写
        def _norm(x):
            return re.sub(r"\s+", "", str(x or "")).lower()

        def _hay(v):
            """标题 + 话题标签 一起参与匹配"""
            tags = v.get("hashtags")
            if not tags:
                tags = re.findall(r"#([^#\s]+)", v.get("title") or "")
            return _norm((v.get("title") or "") + " " + " ".join(tags or []))

        norm_terms = [(t, _norm(t)) for t in terms]
        hay_cache = {id(v): _hay(v) for v in rows}

        # 逐词命中（标题或话题都算）
        hit = {t: sum(1 for v in rows if nt in hay_cache[id(v)]) for t, nt in norm_terms}

        # 每条视频命中几个词 → 作为相关度，命中多的优先，其次看点赞
        scored = []
        for v in rows:
            h = hay_cache[id(v)]
            n = sum(1 for _, nt in norm_terms if nt in h)
            if n:
                scored.append((n, v.get("like") or 0, v))
        scored.sort(key=lambda x: (-x[0], -x[1]))
        picked = [v for _, _, v in scored]
        tag_hit = {}
        for t, nt in norm_terms:
            tag_hit[t] = sum(
                1 for v in rows
                if nt in _norm(" ".join(v.get("hashtags") or
                                        re.findall(r"#([^#\s]+)", v.get("title") or ""))))
        ctx.log("info", f"② 按「{'、'.join(terms)}」筛选 → {len(picked)} 条"
                        f"（标题命中：{'、'.join(f'{k} {v}' for k, v in hit.items())}）", STAGE)
        ctx.log("info", f"   其中话题命中：{'、'.join(f'{k} {v}' for k, v in tag_hit.items())}"
                        f"；已按「命中词数 → 点赞」排序", STAGE)
        if not picked:
            # 0 命中时把样例标题打出来，用户能立刻看出差在哪
            samples = [((v.get("title") or "").strip()[:36] or "(无标题)")
                       for v in rows[:6]]
            ctx.log("warn", "   没有标题命中任何筛选词。搜索到的样例标题：", STAGE)
            for s0 in samples:
                ctx.log("warn", f"     · {s0}", STAGE)
            ctx.emit.emit("filter_empty", terms=terms, hit=hit,
                          searched=len(rows), samples=samples)
    else:
        picked = list(rows)
        ctx.log("info", f"② 未设筛选词，取点赞前 {min(max_videos, len(picked))} 条", STAGE)

    # 先把本次见到的所有视频写进长期索引（线索页要靠它显示标题）
    try:
        ctx.store.write_video_index([to_item(v) for v in picked if v.get("aweme_id")])
    except Exception:
        pass

    picked = picked[:max_videos]
    items = [to_item(v) for v in picked if v.get("aweme_id")]

    # 落盘 + 事件（前端表格直接吃 items）
    ctx.store.write_videos(items, terms=terms, keyword=ctx.keyword,
                           run_id=ctx.run_id, filtered=len(items))
    ctx.emit.emit("videos", items=items, filtered=len(items), terms=terms)
    ctx.counters["filtered"] = len(items)
    ctx.bump(filtered=len(items))
    ctx.stage_done(STAGE, f"筛选完成：{len(items)} 个视频",
                   counters={"filtered": len(items)})
    ctx.log("ok", f"   筛选后 {len(items)} 个视频", STAGE)
    return StageResult(True, {"filtered": len(items)}, data=items)
