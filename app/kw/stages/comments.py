# -*- coding: utf-8 -*-
"""阶段三：评论 + 楼中楼采集。

只调 comment_api 适配器；每页发 comment_progress，每个视频发
comment_start / comment_done。已抓过的 aweme_id 默认跳过（force 可覆盖）。
"""
import time
import random

from kw import clip, ensure_collect_path
from kw.context import StageResult

STAGE = "comments"


def _progress_pct(index, total, pages, expect):
    """阶段内百分比：视频序号占大头，页数占小头"""
    base = (index - 1) / max(total, 1)
    inner = min(0.9, pages / 20.0) if not expect else min(0.9, pages * 20.0 / max(expect, 20))
    return round(min(99.0, (base + inner / max(total, 1)) * 100.0), 1)


def run(ctx):
    ctx.stage_start(STAGE, "抓取评论")
    picked = ctx.results.get("filter") or []
    if not picked:
        ctx.stage_done(STAGE, "没有视频，跳过评论")
        return StageResult(True, {"comments": 0}, data=[])

    ensure_collect_path()
    try:
        import comment_api as CA
    except Exception as e:
        err = f"comment_api 加载失败: {type(e).__name__}: {clip(e)}"
        ctx.log("error", err, STAGE)
        ctx.emit.error_event(STAGE, "评论模块加载失败", err)
        ctx.stage_failed(STAGE, err)
        return StageResult(False, error=err)

    ctx.log("info", f"③ 抓评论（{len(picked)} 个视频，含楼中楼）", STAGE)
    try:
        ck, uifid, n = CA.get_session_from_browser()
        ctx.log("info", f"   会话就绪：{n} 个 cookie，uifid={'有' if uifid else '无'}", STAGE)
    except Exception as e:
        err = f"取登录态失败: {type(e).__name__}: {clip(e)}"
        ctx.log("error", err, STAGE)
        ctx.emit.error_event(STAGE, "取登录态失败", err)
        ctx.stage_failed(STAGE, err)
        return StageResult(False, error=err)

    existing = ctx.store.comment_index()
    already = {} if ctx.force else existing
    if already:
        ctx.log("info", f"   已有评论数据的视频 {len(already)} 个，将跳过（force 可覆盖）", STAGE)

    total = len(picked)
    got_all = 0

    # 多视频并发：默认 2 路（评论接口比搜索敏感，别开太大）
    try:
        conc = max(1, min(4, int((ctx.options or {}).get("comment_concurrency") or 2)))
    except Exception:
        conc = 2
    _limit = 2000
    try:
        _limit = max(100, int((ctx.options or {}).get("comment_limit") or 2000))
    except Exception:
        pass

    import threading
    lock = threading.Lock()
    state = {"done": 0, "failed": 0}

    def _report(idx, vid, pages, got_delta, expect):
        with lock:
            st = dict(state)
        pct = min(99.0, (st["done"] + st["failed"]) / max(total, 1) * 100.0)
        ctx.progress(STAGE, pct,
                     message=f"[{idx}/{total}] {vid} 第 {pages} 页，累计 {got_delta} 条")

    def _one(idx, v):
        nonlocal got_all
        vid = str(v.get("aweme_id") or "")
        if not vid or ctx.check_cancel():
            return
        expect = v.get("comment") or 0

        if vid in already:
            n = already[vid]
            ctx.emit.emit("comment_start", aweme_id=vid, index=idx, total=total, expect=expect)
            ctx.emit.emit("comment_done", aweme_id=vid, top=0, replies=0,
                          total=n, elapsed=0, skipped=True)
            with lock:
                got_all += n
                state["done"] += 1
                g = got_all
            ctx.bump(comments=g)
            ctx.log("info", f"   [{idx}/{total}] {vid} 已有 {n} 条评论，跳过（force 可覆盖）", STAGE)
            return

        if ctx.force and vid in existing:
            ctx.store.drop_comments(vid)

        ctx.emit.emit("comment_start", aweme_id=vid, index=idx, total=total, expect=expect)
        ctx.log("info", f"   [{idx}/{total}] {vid} 官方 {expect} 条", STAGE)

        def on_page(pages, got, _vid=vid, _i=idx, _e=expect):
            ctx.emit.emit("comment_progress", aweme_id=_vid, pages=pages, got=got)
            _report(_i, _vid, pages, got, _e)

        t0 = time.time()
        try:
            res = CA.crawl_comments(vid, ck, uifid, max_comments=_limit, count=50,
                                    with_replies=True, on_page=on_page)
        except Exception as e:
            err = f"{type(e).__name__}: {clip(e)}"
            with lock:
                state["failed"] += 1
                f = state["failed"]
            ctx.bump(failed=f)
            ctx.log("error", f"   {vid} 评论异常: {err}", STAGE)
            ctx.emit.error_event(STAGE, f"{vid} 评论异常", err)
            return

        items = res.get("comments") or []
        top_n = len(items)
        reply_n = 0

        # ---- 楼中楼：并行抓 + 实时进度（之前串行且无输出，看起来像卡死）----
        need = [c for c in list(items) if (c.get("reply_total") or 0) > 0]
        if ctx.force is False and len(need) > 800:
            need = need[:800]          # 上限保护：1 万条评论时别无限拉长
        if need:
            ctx.log("info", f"   {vid} 开始抓楼中楼：{len(need)} 个父评论", STAGE)
            done = {"n": 0}

            def _rep(c):
                if ctx.check_cancel():
                    return None
                try:
                    return CA.fetch_replies(vid, c["cid"], ck, uifid, expect=c["reply_total"]) or []
                except Exception:
                    return None

            from concurrent.futures import ThreadPoolExecutor, as_completed
            with ThreadPoolExecutor(max_workers=min(6, len(need))) as rex:
                futs = [rex.submit(_rep, c) for c in need]
                for fut in as_completed(futs):
                    got = fut.result()
                    done["n"] += 1
                    if got:
                        items.extend(got)
                        reply_n += len(got)
                    if done["n"] % 20 == 0 or done["n"] == len(need):
                        ctx.progress(STAGE, min(99.0, 99.0),
                                     message=f"{vid} 楼中楼 {done['n']}/{len(need)}，已得 {reply_n} 条")
                        ctx.emit.emit("comment_progress", aweme_id=vid,
                                      pages=done["n"], got=reply_n)
            ctx.log("ok", f"   {vid} 楼中楼完成 {done['n']} 个父评论，{reply_n} 条回复", STAGE)

        written = ctx.store.append_comments(items)
        elapsed = round(time.time() - t0, 1)
        with lock:
            got_all += written
            state["done"] += 1
            g = got_all
            d = state["done"]
        ctx.bump(comments=g)
        ctx.emit.emit("comment_done", aweme_id=vid, top=top_n, replies=reply_n,
                      total=len(items), elapsed=elapsed)
        ctx.progress(STAGE, min(99.0, d / max(total, 1) * 100.0),
                     message=f"[{idx}/{total}] {vid} 评论 {len(items)} 条（主 {top_n} / 楼 {reply_n}）",
                     counters={"comments": g})
        ctx.log("ok", f"   {vid} 主评论 {top_n} + 楼中楼 {reply_n} = {len(items)} 条（{elapsed}s）", STAGE)
        time.sleep(random.uniform(0.8, 1.8))

    ctx.log("info", f"   并发 {conc} 路处理 {total} 个视频", STAGE)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=conc) as ex:
        futs = [ex.submit(_one, i, v) for i, v in enumerate(picked, 1)]
        for f in futs:
            try:
                f.result()
            except Exception as e:
                ctx.log("error", f"   评论线程异常: {clip(e)}", STAGE)

    ctx.stage_done(STAGE, f"评论完成：{got_all} 条", counters={"comments": got_all})
    ctx.log("ok", f"   评论合计 {got_all} 条", STAGE)
    return StageResult(True, {"comments": got_all}, data={"comments": got_all})
