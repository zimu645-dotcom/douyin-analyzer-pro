# -*- coding: utf-8 -*-
"""阶段一：关键词搜索。

只调用 search_cdp.crawl（适配器），产出原始 rows；每命中一页接口就发
search_progress，结束发 search_done。不做筛选、不做评论。
"""
import time

from kw import clip, ensure_collect_path
from kw.context import StageResult

STAGE = "search"


def run(ctx):
    ctx.stage_start(STAGE, f"搜索「{ctx.keyword}」")
    opts = ctx.options
    limit = int(opts.get("limit") or 80)
    sort = opts.get("sort") or "relevance"
    duration = opts.get("duration") or "all"      # all|under1|1to5|over5
    publish = opts.get("publish") or "all"        # all|day|week|half_year
    ctx.log("info", f"① 搜索「{ctx.keyword}」（数量 {limit}，排序 {sort}）", STAGE)

    ensure_collect_path()
    try:
        import search_cdp
    except Exception as e:
        err = f"search_cdp 加载失败: {type(e).__name__}: {clip(e)}"
        ctx.log("error", err, STAGE)
        ctx.emit.error_event(STAGE, "搜索模块加载失败", err)
        ctx.stage_failed(STAGE, err)
        return StageResult(False, error=err)

    counter = {"page": 0}

    def on_page(count):
        """每命中一页：发 search_progress + 刷新状态文件"""
        counter["page"] += 1
        page = counter["page"]
        ctx.emit.emit("search_progress", count=int(count), page=page)
        pct = min(95.0, (int(count) / max(limit, 1)) * 100.0)
        ctx.progress(STAGE, pct, message=f"搜索已命中 {count} 条（第 {page} 页）",
                     counters={"count": int(count), "page": page})

    t0 = time.time()

    def _crawl():
        return search_cdp.crawl(ctx.keyword, limit=limit, mode="batch",
                                sort=sort, on_page=on_page)

    try:
        res = _crawl()
    except Exception as e:
        err = f"{type(e).__name__}: {clip(e)}"
        ctx.log("error", f"搜索异常: {err}", STAGE)
        ctx.emit.error_event(STAGE, "搜索异常", err)
        ctx.stage_failed(STAGE, err)
        return StageResult(False, error=err)

    # ---- 502 网关：自动等待重试，不用人盯 ----
    if not res.get("ok") and res.get("blocked") == "gateway":
        try:
            wait_min = max(1, int((ctx.options or {}).get("search_wait_minutes") or 0))
        except Exception:
            wait_min = 0
        interval = 120                      # 每 2 分钟试一次
        rounds = max(0, wait_min * 60 // interval)
        for i in range(1, rounds + 1):
            if ctx.check_cancel():
                ctx.log("warn", "已取消等待", STAGE)
                break
            left = wait_min - (i - 1) * (interval // 60)
            ctx.log("warn", f"抖音搜索接口 502（网关错误），{interval} 秒后自动重试 "
                            f"[{i}/{rounds}]，最长等 {wait_min} 分钟", STAGE)
            ctx.progress(STAGE, 5.0,
                         message=f"抖音网关 502，等待恢复… 第 {i}/{rounds} 次重试（约剩 {left} 分钟）")
            # 分片睡眠，保证能及时响应停止
            slept = 0
            while slept < interval and not ctx.check_cancel():
                time.sleep(5)
                slept += 5
            if ctx.check_cancel():
                break
            try:
                res = _crawl()
            except Exception as e:
                ctx.log("warn", f"重试异常: {clip(e)}", STAGE)
                continue
            if res.get("ok"):
                ctx.log("ok", "网关已恢复，继续采集", STAGE)
                break
            if res.get("blocked") != "gateway":
                break

    elapsed = round(time.time() - t0, 1)
    if not res.get("ok"):
        err = clip(res.get("error") or "搜索失败")
        ctx.log("error", f"搜索失败: {err}", STAGE)
        ctx.emit.error_event(STAGE, "搜索失败", err)
        ctx.stage_failed(STAGE, err)
        return StageResult(False, {"elapsed": elapsed}, err)

    rows = res.get("rows") or []

    # ---- 本地后过滤：时长 / 发布时间 ----
    # 抖音搜索页不认 URL 里的 filter_duration，点 UI 又不稳定，
    # 但每条结果都带 duration_sec / create_ts，本地过滤最可靠。
    before_n = len(rows)
    if duration and duration != "all":
        def _dur_ok(v):
            d = v.get("duration_sec") or 0
            if duration == "under1":
                return 0 < d <= 60
            if duration == "1to5":
                return 60 < d <= 300
            if duration == "over5":
                return d > 300
            return True
        rows = [v for v in rows if _dur_ok(v)]
        ctx.log("info", f"   时长筛选（{duration}）：{before_n} → {len(rows)} 条", STAGE)

    if publish and publish != "all":
        import time as _t
        span = {"day": 86400, "week": 7 * 86400, "half_year": 180 * 86400}.get(publish, 0)
        if span:
            cutoff = _t.time() - span
            b2 = len(rows)
            rows = [v for v in rows if (v.get("create_ts") or 0) >= cutoff]
            ctx.log("info", f"   发布时间筛选（{publish}）：{b2} → {len(rows)} 条", STAGE)
    # 搜索阶段先按点赞降序（筛选阶段再按 include 词过滤）
    rows.sort(key=lambda x: x.get("like") or 0, reverse=True)
    ctx.emit.emit("search_done", total=len(rows), elapsed=elapsed)
    ctx.bump(searched=len(rows))
    ctx.stage_done(STAGE, f"搜索完成：{len(rows)} 条 / {elapsed}s",
                   counters={"count": len(rows)})
    ctx.log("ok", f"   搜索完成 {len(rows)} 条，耗时 {elapsed}s", STAGE)
    return StageResult(True, {"searched": len(rows), "elapsed": elapsed}, data=rows)
