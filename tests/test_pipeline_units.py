# -*- coding: utf-8 -*-
"""纯函数单测：筛选匹配 / 评论去重 / 时间格式化。

约束：
- 不联网、不开浏览器、不写项目 data/（要落盘时用 tmp_path + monkeypatch 改路径）；
- 被测模块还没建好（同事正在重写 app/kw/）就 importorskip 跳过，不阻塞其它用例；
- 只测「输入 → 输出」确定的函数，不测流程、不测网络。

对照：docs/ui-contract.md（字段名与事件负载）。
"""
import datetime
import json
import re

import pytest

# 契约 3.3 的视频字段（filter.to_item 必须原样产出这些键）
VIDEO_FIELDS = ("aweme_id", "title", "author", "author_sec_uid", "author_fans", "like", "comment",
                "collect", "share", "publish_time", "duration_sec", "url", "hashtags")


def _import_or_skip(name):
    """模块未就绪就跳过：重写期间 app/kw 可能暂时不存在"""
    return pytest.importorskip(name, reason=f"{name} 未就绪（可能正在重写），跳过对应用例")


# ---------------------------------------------------------------- 假上下文（不碰真实 IO）

class _FakeStore:
    """只记录落盘调用，不写文件"""

    def __init__(self):
        self.calls = []

    def write_videos(self, items, terms=None, keyword="", run_id=None, filtered=None):
        rec = {"items": list(items), "terms": list(terms or []), "keyword": keyword,
               "run_id": run_id, "filtered": filtered}
        self.calls.append(rec)
        return dict(rec, ok=True)


class _FakeEmit:
    """只记录事件，不写 events.jsonl"""

    def __init__(self):
        self.events = []

    def emit(self, type, **payload):
        ev = {"type": type}
        ev.update(payload)
        self.events.append(ev)
        return ev


class _FakeCtx:
    """filter.run 只用到这几个属性，够用即可（不 import 真实 RunContext，避免副作用）"""

    def __init__(self, rows, options):
        self.results = {"search": rows}
        self.options = dict(options)
        self.keyword = "占位关键词"
        self.run_id = "20261203_000000"
        self.store = _FakeStore()
        self.emit = _FakeEmit()
        self.counters = {"searched": len(rows), "filtered": 0, "comments": 0,
                         "decomposed": 0, "failed": 0}
        self.logs = []
        self.stage_calls = []

    def stage_start(self, stage, msg=""):
        self.stage_calls.append((stage, "start", msg))

    def stage_done(self, stage, msg="", counters=None):
        self.stage_calls.append((stage, "done", counters))

    def log(self, level, msg, stage=""):
        self.logs.append((level, msg, stage))

    def bump(self, **kw):
        for k, v in kw.items():
            if k in self.counters:
                self.counters[k] = int(v)
        return self.counters


# ---------------------------------------------------------------- 1. 筛选匹配

class TestFilterTerms:
    """kw/stages/filter.py::split_terms —— 筛选词解析"""

    def test_splits_by_space_and_comma(self):
        f = _import_or_skip("kw.stages.filter")
        assert f.split_terms("示例商品 示例品类,示例品类") == ["示例商品", "示例品类", "示例品类"]
        # 顿号不参与分隔（当前实现只切空白/中英文逗号），词会被保留为「示例品类、」
        assert f.split_terms("示例商品，示例品类、") == ["示例商品", "示例品类、"]

    def test_splits_chinese_comma_and_whitespace(self):
        f = _import_or_skip("kw.stages.filter")
        assert f.split_terms("示例商品，示例品类") == ["示例商品", "示例品类"]
        assert f.split_terms("  示例商品 \n\t 示例品类  ") == ["示例商品", "示例品类"]

    def test_accepts_list_and_flattens(self):
        f = _import_or_skip("kw.stages.filter")
        assert f.split_terms(["示例商品", " 示例品类 "]) == ["示例商品", "示例品类"]
        # 嵌套/混合类型也要摊平（前端可能把数组塞进数组）
        assert f.split_terms([["示例商品 示例品类"], "示例品类"]) == ["示例商品", "示例品类", "示例品类"]

    @pytest.mark.parametrize("value", [None, "", "   ", [], [""], [None, "  "]])
    def test_empty_inputs_return_empty_list(self, value):
        f = _import_or_skip("kw.stages.filter")
        assert f.split_terms(value) == []


class TestFilterItem:
    """kw/stages/filter.py::to_item —— 搜索原始行 → 契约视频字段"""

    def test_maps_all_contract_fields(self):
        f = _import_or_skip("kw.stages.filter")
        item = f.to_item({
            "aweme_id": 7123456789012345678,          # 接口偶尔给 int
            "title": "示例商品开箱 #示例商品 #示例品类",
            "author_name": "示例品牌老粗布",
            "author_fans": 12000,
            "like": 2630, "comment": 35, "collect": 88, "share": 12,
            "publish_time": "2026-12-01 10:00",
            "duration_sec": 70.9,
            "video_url": "https://www.douyin.com/video/7123456789012345678",
        })
        assert set(item) == set(VIDEO_FIELDS), "字段集合与契约不一致"
        assert item["aweme_id"] == "7123456789012345678", "aweme_id 必须转成字符串"
        assert item["author"] == "示例品牌老粗布"
        assert item["duration_sec"] == 70.9
        assert item["url"].endswith("/7123456789012345678")
        # 没给 hashtags 时从标题里抠 #标签
        assert item["hashtags"] == ["示例商品", "示例品类"]

    def test_prefers_explicit_hashtags_and_url(self):
        f = _import_or_skip("kw.stages.filter")
        item = f.to_item({"aweme_id": "1", "title": "无标签标题",
                          "hashtags": ["示例品类"], "url": "https://example.com/v/1"})
        assert item["hashtags"] == ["示例品类"], "显式 hashtags 应优先于标题解析"
        assert item["url"] == "https://example.com/v/1", "没有 video_url 时回退 url"

    def test_blank_row_does_not_crash(self):
        f = _import_or_skip("kw.stages.filter")
        item = f.to_item({})
        assert item["aweme_id"] == "" and item["title"] == ""
        assert item["hashtags"] == []


class TestFilterRun:
    """kw/stages/filter.py::run —— 按筛选词过滤 + 截断 + 发事件（用假 ctx，零 IO）"""

    def test_keeps_only_titles_matching_terms(self):
        f = _import_or_skip("kw.stages.filter")
        rows = [
            {"aweme_id": "1", "title": "示例商品开箱"},
            {"aweme_id": "2", "title": "完全不相关的视频"},
            {"aweme_id": "3", "title": "床上示例商品推荐"},
        ]
        ctx = _FakeCtx(rows, {"include": ["示例商品"], "max": 5})
        res = f.run(ctx)

        assert res.ok is True
        assert [i["aweme_id"] for i in res.data] == ["1", "3"]
        assert ctx.counters["filtered"] == 2
        assert ctx.stage_calls[0][:2] == ("filter", "start")
        assert ctx.stage_calls[-1][:2] == ("filter", "done")
        assert ctx.store.calls[0]["filtered"] == 2
        assert ctx.store.calls[0]["terms"] == ["示例商品"]

    def test_emits_videos_event_for_frontend(self):
        f = _import_or_skip("kw.stages.filter")
        ctx = _FakeCtx([{"aweme_id": "1", "title": "示例商品"}], {"include": ["示例商品"], "max": 9})
        f.run(ctx)
        assert [e["type"] for e in ctx.emit.events] == ["videos"]
        ev = ctx.emit.events[0]
        assert ev["filtered"] == 1 and ev["terms"] == ["示例商品"]
        assert isinstance(ev["items"], list) and ev["items"][0]["aweme_id"] == "1"

    def test_without_terms_takes_top_max(self):
        f = _import_or_skip("kw.stages.filter")
        rows = [{"aweme_id": str(i), "title": f"视频{i}"} for i in range(5)]
        ctx = _FakeCtx(rows, {"include": [], "max": 2})
        res = f.run(ctx)
        assert [i["aweme_id"] for i in res.data] == ["0", "1"], "未设筛选词时取前 max 条且保持顺序"

    def test_max_zero_falls_back_to_default(self):
        f = _import_or_skip("kw.stages.filter")
        rows = [{"aweme_id": "1", "title": "a"}, {"aweme_id": "2", "title": "b"}]
        res = f.run(_FakeCtx(rows, {"include": [], "max": 0}))
        # max 传 0（非法值）时按默认 10 处理，绝不能把列表截成空
        assert len(res.data) == 2

    def test_drops_rows_without_aweme_id(self):
        f = _import_or_skip("kw.stages.filter")
        rows = [{"title": "没有 id 的脏数据"}, {"aweme_id": "9", "title": "正常的"}]
        res = f.run(_FakeCtx(rows, {"include": [], "max": 10}))
        assert [i["aweme_id"] for i in res.data] == ["9"]


# ---------------------------------------------------------------- 2. 评论去重

class TestCommentDedup:
    """comment_api.crawl_comments 的去重：同一 cid 只保留第一次出现

    用打桩替换签名（node_sign）与网络（net.get_json），完全不联网。
    """

    @staticmethod
    def _page(cids, has_more=False, cursor=None):
        comments = []
        for cid in cids:
            comments.append({
                "cid": cid, "text": f"  文本{cid}  ", "digg_count": "3",
                "user": {"nickname": f"用户{cid}", "uid": f"u{cid}", "sec_uid": f"s{cid}"},
                "create_time": 1700000000,
            })
        page = {"comments": comments, "has_more": has_more}
        if cursor is not None:
            page["cursor"] = cursor
        return page

    def _stub(self, monkeypatch, CA, pages):
        """把签名与 HTTP 全部打桩，pages 依次返回"""
        calls = {"sign": 0, "get": 0}

        def fake_sign(url, uifid=""):
            calls["sign"] += 1
            return True, "a_bogus_placeholder", ""

        def fake_get_json(url, cookie, referer="", timeout=30, **kw):
            calls["get"] += 1
            if not pages:
                return {"comments": [], "has_more": False}, ""
            return pages.pop(0), ""

        monkeypatch.setattr(CA, "node_sign", fake_sign)
        monkeypatch.setattr(CA.net, "get_json", fake_get_json)
        return calls

    def test_duplicate_cids_are_collapsed(self, monkeypatch):
        CA = _import_or_skip("comment_api")
        pages = [
            self._page(["a", "b", "a"], has_more=True, cursor=20),   # 页内重复 a
            self._page(["b", "c"], has_more=False),                  # 跨页重复 b
        ]
        self._stub(monkeypatch, CA, pages)
        res = CA.crawl_comments("7000000000000000001", "ck=1", "uifid",
                                max_comments=100, count=20, min_delay=0, max_delay=0)

        assert [c["cid"] for c in res["comments"]] == ["a", "b", "c"], "去重后应保持首次出现顺序"
        assert res["total"] == 3
        assert res["pages"] == 2
        assert res["stop"] == "no_more"

    def test_normalizes_fields(self, monkeypatch):
        CA = _import_or_skip("comment_api")
        self._stub(monkeypatch, CA, [self._page(["x"], has_more=False)])
        res = CA.crawl_comments("7000000000000000002", "ck=1", "uifid",
                                max_comments=10, min_delay=0, max_delay=0)
        c = res["comments"][0]
        assert c["text"] == "文本x", "文本要去首尾空白"
        assert c["like"] == 3, "digg_count 字符串要转 int"
        assert c["level"] == 1 and c["parent_cid"] == ""
        assert re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$", c["publish_time"])

    def test_skips_rows_without_cid(self, monkeypatch):
        CA = _import_or_skip("comment_api")
        page = {"comments": [{"text": "没有 cid"}, {"cid": "ok", "text": "正常"}],
                "has_more": False}
        self._stub(monkeypatch, CA, [page])
        res = CA.crawl_comments("7000000000000000003", "ck=1", "uifid",
                                max_comments=10, min_delay=0, max_delay=0)
        assert [c["cid"] for c in res["comments"]] == ["ok"]

    def test_empty_page_stops_cleanly(self, monkeypatch):
        CA = _import_or_skip("comment_api")
        self._stub(monkeypatch, CA, [{"comments": [], "has_more": True}])
        res = CA.crawl_comments("7000000000000000004", "ck=1", "uifid",
                                max_comments=10, min_delay=0, max_delay=0)
        assert res["comments"] == [] and res["stop"] == "empty"


class TestCommentStore:
    """kw/store.py::append_comments / read_comments —— 落盘与查询（写到 tmp_path）"""

    def test_append_read_and_paginate(self, monkeypatch, tmp_path):
        store = _import_or_skip("kw.store")
        monkeypatch.setattr(store, "COMMENTS_FILE", str(tmp_path / "kw_comments.jsonl"))

        rows = [
            {"cid": "a", "parent_cid": "", "level": 1, "aweme_id": "1", "text": "甲",
             "like": 1, "publish_time": "2026-12-01T10:00:00+08:00",
             "nickname": "n", "uid": "u", "sec_uid": "s"},
            {"cid": "b", "parent_cid": "", "level": 1, "aweme_id": "1", "text": "乙",
             "like": 2, "publish_time": "", "nickname": "n", "uid": "u", "sec_uid": "s"},
            {"cid": "c", "parent_cid": "a", "level": 2, "aweme_id": "2", "text": "丙",
             "like": 3, "publish_time": "", "nickname": "n", "uid": "u", "sec_uid": "s"},
        ]
        assert store.append_comments(rows) == 3

        total, page = store.read_comments(None, 0, 2)
        assert total == 3, "total 应是全部条数，不是当前页条数"
        assert [c["cid"] for c in page] == ["a", "b"]
        assert set(page[0]) == set(store.COMMENT_FIELDS), "只返回契约字段"

        total, page = store.read_comments("1", 0, 200)
        assert total == 2 and {c["aweme_id"] for c in page} == {"1"}

        total, page = store.read_comments(None, 2, 200)
        assert total == 3 and [c["cid"] for c in page] == ["c"]

        assert store.comment_aweme_ids() == {"1", "2"}, "幂等判断依据：已抓过的 aweme_id 集合"

    def test_append_empty_is_noop(self, monkeypatch, tmp_path):
        store = _import_or_skip("kw.store")
        monkeypatch.setattr(store, "COMMENTS_FILE", str(tmp_path / "kw_comments.jsonl"))
        assert store.append_comments([]) == 0
        total, page = store.read_comments()
        assert total == 0 and page == []

    def test_read_missing_file_returns_empty(self, monkeypatch, tmp_path):
        store = _import_or_skip("kw.store")
        monkeypatch.setattr(store, "COMMENTS_FILE", str(tmp_path / "nope.jsonl"))
        total, page = store.read_comments()
        assert total == 0 and page == []


# ---------------------------------------------------------------- 3. 时间格式化

class TestTimeFormat:
    """时间格式化：时间戳 → ISO、秒 → mm:ss"""

    @pytest.mark.parametrize("sec", [1700000000, 1767225600, 1764668400])
    def test_ts_matches_local_isoformat(self, sec):
        CA = _import_or_skip("comment_api")
        expected = datetime.datetime.fromtimestamp(sec).astimezone().isoformat(timespec="seconds")
        assert CA._ts(sec) == expected

    @pytest.mark.parametrize("bad", [None, "", "abc", 0, True, [], {}])
    def test_ts_invalid_returns_empty(self, bad):
        """类型不对/为 0 一律空串，绝不抛异常（脏数据不能带崩整条流水线）"""
        CA = _import_or_skip("comment_api")
        assert CA._ts(bad) == ""

    @pytest.mark.parametrize("sec,expected", [
        (0, "00:00"),
        (None, "00:00"),
        (-5, "00:00"),
        (59.9, "00:59"),
        (65, "01:05"),
        (600, "10:00"),
        (3599, "59:59"),
        (3600, "60:00"),
        ("90", "01:30"),
    ])
    def test_fmt_ts_mm_ss(self, sec, expected):
        exporters = _import_or_skip("core.exporters")   # app/core/exporters.py
        assert exporters._fmt_ts(sec) == expected

    def test_overall_percent_weights(self):
        """阶段加权进度：search 20 / filter 5 / comments 35 / decompose 40"""
        st = _import_or_skip("kw.state")
        assert st.overall_percent([]) == 0.0
        assert st.overall_percent([{"name": "search", "percent": 100}]) == 20.0
        assert st.overall_percent([{"name": "filter", "percent": 100}]) == 5.0
        from kw import WEIGHTS as W
        assert st.overall_percent([{"name": "comments", "percent": 50}]) == pytest.approx(W["comments"] / 2)
        assert st.overall_percent([{"name": "decompose", "percent": 100}]) == W["decompose"]
        assert st.overall_percent([{"name": "未知阶段", "percent": 100}]) == 0.0
        # 全部完成：实现把上限从 99.9 调成 100.0（重写期间变过），两者都算合理，
        # 只保证「不会超 100、也不会完成度倒退」
        full = st.overall_percent([{"name": n, "percent": 100} for n in
                                   ("search", "filter", "comments", "decompose", "authors")])
        assert 99.9 <= full <= 100.0, f"全部完成时进度异常: {full}"

    def test_now_iso_and_run_id_formats(self):
        kw = _import_or_skip("kw")
        iso = kw.now_iso()
        assert re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$", iso)
        assert datetime.datetime.fromisoformat(iso).tzinfo is not None, "必须带时区"
        assert re.match(r"^\d{8}_\d{6}$", kw.new_run_id()), "run_id 形如 20261203_140000"

    def test_clip_truncates_without_losing_text(self):
        kw = _import_or_skip("kw")
        assert kw.clip(None) == ""
        assert kw.clip("错误\n换行") == "错误 换行", "换行压成空格，别吞内容"
        assert kw.clip("x" * 300, 10) == "x" * 10
        long_text = kw.clip("y" * 300)
        assert len(long_text) == 200 and long_text == "y" * 200


# ---------------------------------------------------------------- 事件负载形状（纯函数级）

def test_event_emitter_shape(tmp_path):
    """Emitter 写出的事件必须自带 seq/ts/type（写到 tmp_path，不碰真实 events.jsonl）"""
    events_mod = _import_or_skip("kw.events")
    em = events_mod.Emitter(base=str(tmp_path))
    try:
        ev1 = em.emit("log", level="info", msg="占位", stage="search")
        ev2 = em.log("warn", "第二条")
    finally:
        em.close()

    assert isinstance(ev1["seq"], int) and isinstance(ev2["seq"], int)
    assert ev2["seq"] > ev1["seq"], "同进程内 seq 必须递增"
    assert ev2["ts"] >= ev1["ts"]
    assert ev1["type"] == "log" and ev2["type"] == "log"

    path = tmp_path / "data" / "events.jsonl"
    assert path.exists(), "事件应落盘到 <base>/data/events.jsonl"
    lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert [x["type"] for x in lines] == ["log", "log"]
    assert (tmp_path / "data" / "kw_log.jsonl").exists(), "log 事件还应同步写 kw_log.jsonl"
