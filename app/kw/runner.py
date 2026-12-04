# -*- coding: utf-8 -*-
"""编排器：只负责按顺序跑阶段、隔离错误、汇总，不含任何具体采集逻辑。

流程：search → filter → comments → decompose → summary
- 每个阶段失败只标记该阶段，后续能跑的阶段照跑（错误进 run_done.errors）
- 阶段之间检查 ctx.cancel，命中就收尾并发 run_done(cancelled=true)
"""
import time

import paths
from kw import clip
from kw.context import RunContext
from kw.stages import search, filter as filter_stage, comments, decompose, authors

STAGES = (search, filter_stage, comments, decompose)
DEFAULT_OPTIONS = {"include": [], "sort": "relevance", "limit": 100, "max": 10,
                   "comments": True, "decompose": True, "vision": False,
                   "rewrite": True, "analysis": True}


def run(keyword, options=None, emit=None, on_progress=None, run_id=None, cancel=None):
    opts = dict(DEFAULT_OPTIONS)
    opts.update(options or {})
    ctx = RunContext(keyword, opts, emit=emit, run_id=run_id,
                     on_progress=on_progress, cancel=cancel)
    ctx.begin()

    cancelled, failed_stages = False, []

    def _run_one(mod):
        """跑单个阶段，异常不外抛；返回 (stage, ok, data)"""
        if ctx.check_cancel():
            return mod.STAGE, False, None
        try:
            res = mod.run(ctx)
        except Exception as e:
            err = f"{type(e).__name__}: {clip(e)}"
            ctx.log("error", f"{mod.STAGE} 阶段异常: {err}", mod.STAGE)
            ctx.emit.error_event(mod.STAGE, f"{mod.STAGE} 阶段异常", err)
            ctx.stage_failed(mod.STAGE, err)
            return mod.STAGE, False, None
        return mod.STAGE, bool(res and res.ok), (res.data if res is not None else None)

    # ---- 1) 先跑 search + filter（串行，后者依赖前者）----
    for mod in (search, filter_stage):
        if ctx.check_cancel():
            cancelled = True
            break
        stage, ok, data = _run_one(mod)
        if not ok:
            failed_stages.append(stage)
        if data is not None:
            ctx.results[stage] = data

    # ---- 2) comments 与 decompose 并行（都只依赖 filter 结果）----
    if not cancelled and ctx.results.get("filter"):
        want_c = bool(ctx.options.get("comments"))
        want_d = bool(ctx.options.get("decompose"))
        want_a = bool(ctx.options.get("authors", True))

        tasks = []
        if want_c:
            tasks.append(comments)
        if want_d:
            tasks.append(decompose)
        if want_a:
            tasks.append(authors)

        if tasks:
            ctx.log("info", "⑤ 并行阶段：" + "、".join(t.STAGE for t in tasks), "runner")
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=len(tasks)) as ex:
                futs = [ex.submit(_run_one, t) for t in tasks]
                for fut in futs:
                    stage, ok, data = fut.result()
                    if not ok:
                        failed_stages.append(stage)
                    if data is not None:
                        ctx.results[stage] = data

    # ---- summary ----
    c = ctx.counters
    elapsed = round(time.time() - ctx.t0, 1)
    critical = "search" in failed_stages
    ok = not critical
    if ok and c["filtered"] > 0:
        want_any = bool(opts.get("comments")) or bool(opts.get("decompose"))
        if want_any:
            ok = (c["decomposed"] > 0 or c["comments"] > 0)
    if cancelled:
        msg = f"已停止：搜索 {c['searched']} · 筛选 {c['filtered']} · 评论 {c['comments']} · 拆解 {c['decomposed']}"
    else:
        msg = (f"完成：搜索 {c['searched']} · 筛选 {c['filtered']} · "
               f"评论 {c['comments']} · 拆解 {c['decomposed']}")
    ctx.emit.emit("run_done", searched=c["searched"], filtered=c["filtered"],
                  comments=c["comments"], decomposed=c["decomposed"],
                  elapsed=elapsed, errors=list(ctx.errors), cancelled=cancelled)
    ctx.emit.stage("done", "done", percent=100, msg=msg)
    ctx.log("warn" if (cancelled or not ok) else "ok", msg, "done")
    ctx.state.finish("idle" if cancelled else ("done" if ok else "error"), msg,
                     counters=c)

    result = {
        "ok": bool(ok and not cancelled), "keyword": keyword,
        "include": opts.get("include"), "run_id": ctx.run_id,
        "started_at": ctx.state.snapshot().get("started_at"),
        "finished_at": ctx.state.snapshot().get("finished_at"),
        "searched": c["searched"], "filtered": c["filtered"],
        "comments": c["comments"], "decomposed": c["decomposed"],
        "failed": c["failed"], "cancelled": cancelled,
        "errors": list(ctx.errors), "elapsed": elapsed,
        "counters": dict(c), "videos": ctx.results.get("filter") or [],
        "report_dir": str(paths.BASE) + "\\out\\decompose",
    }
    result["run_file"] = ctx.store.write_run_file(result)
    return result
