# -*- coding: utf-8 -*-
"""关键词采集流水线（薄壳）。

真正的逻辑已拆到 app/kw/：
    kw.runner    编排器（search → filter → comments → decompose → summary）
    kw.stages.*  四个阶段
    kw.events    事件总线（data/events.jsonl / data/kw_log.jsonl）
    kw.state     状态机（data/kw_state.json）
    kw.store     落盘（kw_videos.json / kw_comments.jsonl / out/decompose）

这里只保留原有函数签名与 CLI，方便脚本和老调用方继续用：
    python app/collect/pipeline.py --keyword 示例品牌 --include 示例商品 --max 10
"""
import os
import sys
import re
import json
import argparse

_HERE = os.path.dirname(os.path.abspath(__file__))
_APP = os.path.dirname(_HERE)
sys.path.insert(0, _HERE)
sys.path.insert(0, _APP)
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def _split_terms(s):
    """'示例商品 示例品类,示例品类' → ['示例商品','示例品类','示例品类']（保留给老调用方）"""
    if isinstance(s, (list, tuple)):
        out = []
        for x in s:
            out.extend(_split_terms(x))
        return out
    return [p.strip() for p in re.split(r"[,，\s]+", s or "") if p.strip()]


def run(keyword, include="", limit=80, max_videos=10, do_comments=True,
        do_decompose=True, sort="relevance", vision=False, on_progress=None,
        out_dir=None, emit=None, opts=None):
    """跑完整流程，返回与旧版同构的结果字典"""
    from kw import runner

    options = {
        "include": include if isinstance(include, (list, tuple)) else _split_terms(include),
        "limit": int(limit or 80),
        "max": int(max_videos or 10),
        "comments": bool(do_comments),
        "decompose": bool(do_decompose),
        "sort": sort or "relevance",
        "vision": bool(vision),
    }
    options.update(opts or {})
    r = runner.run(keyword, options, emit=emit, on_progress=on_progress,
                   run_id=options.get("run_id"))
    # 兼容旧字段
    r.setdefault("include", options["include"])
    r["comment_file"] = os.path.join(_APP, "..", "data", "kw_comments.jsonl")
    r["comment_file"] = os.path.normpath(r["comment_file"])
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keyword", required=True)
    ap.add_argument("--include", default="", help="标题筛选词，空格或逗号分隔")
    ap.add_argument("--limit", type=int, default=80)
    ap.add_argument("--max", type=int, default=10, help="最多处理几个视频")
    ap.add_argument("--sort", default="likes", choices=["relevance", "likes", "latest"])
    ap.add_argument("--no-comments", action="store_true")
    ap.add_argument("--no-decompose", action="store_true")
    ap.add_argument("--vision", action="store_true")
    ap.add_argument("--out", default="out", help="兼容参数，报告固定写 <BASE>/out/decompose")
    a = ap.parse_args()

    r = run(a.keyword, a.include, a.limit, a.max,
            do_comments=not a.no_comments, do_decompose=not a.no_decompose,
            sort=a.sort, vision=a.vision, out_dir=a.out)
    print(json.dumps({k: v for k, v in r.items() if k != "videos"},
                     ensure_ascii=False, indent=1))
    return 0 if r.get("ok") else 3


if __name__ == "__main__":
    sys.exit(main())
