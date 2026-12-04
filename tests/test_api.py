# -*- coding: utf-8 -*-
"""HTTP 契约测试（黑盒）：直连本机 FastAPI 服务 http://127.0.0.1:8321。

对照文档：docs/ui-contract.md 第三节「HTTP 接口」。

设计原则（很重要，别改坏）：
- **只读为主**：不会触发真实采集。`POST /api/kw/start` 只在「关键词为空」时调用
  （服务端在 spawn 之前就返回 400，不会起 worker）。
- 服务没起 → 相关用例 skip（模块里用 SERVICE_SKIP 标记），保证
  `python -m pytest tests/ -v` 在任何时候都能跑完。
- 断言只看「结构与类型」，不锁死条数：数据随时在采集，数量一直在变。
- 不打印配置里的密钥，失败信息只带字段名。

可调环境变量：
    KW_BASE_URL          服务地址，默认 http://127.0.0.1:8321
    KW_HTTP_TIMEOUT      单次请求超时秒数，默认 8
    KW_ALLOW_START_PROBE=1  显式允许用 HTTP 探测 409（会真的起一次采集，默认关闭）
"""
import json
import os
import socket
import urllib.error
import urllib.request

import pytest

BASE_URL = os.environ.get("KW_BASE_URL", "http://127.0.0.1:8321").rstrip("/")
TIMEOUT = float(os.environ.get("KW_HTTP_TIMEOUT", "8"))


def _service_up(url=BASE_URL, timeout=0.5):
    """TCP 探测：端口连得上就算服务在跑"""
    from urllib.parse import urlparse

    u = urlparse(url)
    host = u.hostname or "127.0.0.1"
    port = u.port or (443 if u.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


SERVICE_UP = _service_up()

# 服务没起时，所有吃 HTTP 的用例统一跳过
SERVICE_SKIP = pytest.mark.skipif(
    not SERVICE_UP,
    reason=f"服务未启动：{BASE_URL} 连不上（先跑 start.bat / python app/main.py）",
)

# 契约 3.3 定义的数据字段（少字段前端表格会空列）
VIDEO_FIELDS = ("aweme_id", "title", "author", "author_fans", "like", "comment",
                "collect", "share", "publish_time", "duration_sec", "url", "hashtags")
COMMENT_FIELDS = ("cid", "parent_cid", "level", "aweme_id", "text", "like",
                  "publish_time", "nickname", "uid", "sec_uid")
REPORT_FIELDS = ("aweme_id", "title", "author", "like", "comment", "duration_sec",
                 "has_speech", "summary", "chars", "ok", "finished_at")


def api(path, payload=None, method=None):
    """极简 HTTP 客户端：返回 (status, data)，data 能解析成 JSON 就解析。

    不走任何第三方库（urllib 就够），服务端返回非 JSON 时把原文带回，
    方便在断言失败时直接看到 detail。
    """
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        BASE_URL + path,
        data=body,
        method=method or ("POST" if body is not None else "GET"),
    )
    if body is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    req.add_header("Accept", "application/json")

    ctype = ""
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read()
            status = resp.status
            ctype = resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        raw = e.read()
        status = e.code
        ctype = (e.headers or {}).get("Content-Type", "")

    text = raw.decode("utf-8", "replace")
    if "json" in ctype.lower() or text.strip().startswith(("{", "[")):
        try:
            return status, json.loads(text)
        except json.JSONDecodeError:
            pass
    return status, text


def get_state():
    """读一次 /api/kw/state，返回 dict（顺带做最基本的结构校验）"""
    status, data = api("/api/kw/state")
    assert status == 200, f"/api/kw/state 状态码 {status}"
    assert isinstance(data, dict), f"/api/kw/state 返回不是对象: {type(data).__name__}"
    return data


# ---------------------------------------------------------------- 健康检查

@SERVICE_SKIP
class TestHealth:
    """/api/config 与 /api/kw/state：能起来 + 结构合法"""

    def test_config_returns_200(self):
        status, data = api("/api/config")
        assert status == 200, f"/api/config 状态码 {status}"
        assert isinstance(data, dict) and data, "/api/config 返回空对象"
        # 契约 3.4：完整配置。前端设置页按这四个块渲染
        for block in ("rewrite", "vision", "asr", "feishu"):
            assert block in data, f"/api/config 缺少配置块 {block}"
            assert isinstance(data[block], dict), f"/api/config.{block} 不是对象"
        primary = data["rewrite"].get("primary") or {}
        for field in ("provider", "base_url", "model", "key"):
            assert field in primary, f"/api/config.rewrite.primary 缺少字段 {field}"

    def test_state_returns_200_and_shape(self):
        st = get_state()
        # 契约 3.2 列出的字段一个都不能少
        for key in ("state", "run_id", "keyword", "options", "started_at",
                    "finished_at", "counters", "message"):
            assert key in st, f"/api/kw/state 缺少字段 {key}"
        assert st["state"] in ("idle", "running", "done", "error"), \
            f"state 取值非法: {st['state']!r}"
        assert isinstance(st["options"], dict), "options 不是对象"
        assert isinstance(st["keyword"], str), "keyword 不是字符串"
        assert isinstance(st["message"], str), "message 不是字符串"
        counters = st["counters"]
        assert isinstance(counters, dict), "counters 不是对象"
        for k in ("searched", "filtered", "comments", "decomposed", "failed"):
            assert k in counters, f"counters 缺少字段 {k}"
            assert isinstance(counters[k], int), f"counters.{k} 不是整数"

    def test_state_field_consistency(self):
        """running 必须有 run_id/keyword；done/error 必须已写 finished_at"""
        st = get_state()
        if st["state"] == "running":
            assert st["run_id"], "running 状态却没有 run_id"
            assert st["started_at"], "running 状态却没有 started_at"
        if st["state"] in ("done", "error"):
            assert st["finished_at"], f"{st['state']} 状态却没有 finished_at"


# ---------------------------------------------------------------- 数据契约

@SERVICE_SKIP
class TestDataContract:
    """/api/kw/videos|comments|reports|logs|report/{id}：空数据也要正常返回"""

    def test_videos_shape(self):
        status, data = api("/api/kw/videos")
        assert status == 200, f"/api/kw/videos 状态码 {status}"
        assert isinstance(data, dict) and data.get("ok") is True, "缺少 ok=true"
        items = data.get("items")
        assert isinstance(items, list), "items 不是数组"
        # 空数据也必须有 items 键（前端直接 .map，不给就白屏）
        for it in items[:5]:
            assert isinstance(it, dict), "items 元素不是对象"
            for field in VIDEO_FIELDS:
                assert field in it, f"视频条目缺少字段 {field}"

    def test_comments_shape_and_paging(self):
        status, data = api("/api/kw/comments?offset=0&limit=5")
        assert status == 200, f"/api/kw/comments 状态码 {status}"
        assert isinstance(data, dict) and data.get("ok") is True, "缺少 ok=true"
        assert isinstance(data.get("total"), int), "total 不是整数"
        items = data.get("items")
        assert isinstance(items, list), "items 不是数组"
        assert len(items) <= 5, f"limit=5 却返回 {len(items)} 条"
        for it in items[:5]:
            for field in COMMENT_FIELDS:
                assert field in it, f"评论条目缺少字段 {field}"

    def test_comments_filter_by_aweme_id(self):
        """按视频过滤：返回的每一条都必须是这个 aweme_id"""
        _, all_ = api("/api/kw/comments?offset=0&limit=200")
        assert isinstance(all_.get("items"), list)
        if not all_["items"]:
            pytest.skip("当前没有评论数据（还没跑过带评论的采集）")
        aid = all_["items"][0].get("aweme_id")
        if not aid:
            pytest.skip("评论数据里 aweme_id 为空，跳过过滤校验")
        status, data = api(f"/api/kw/comments?aweme_id={aid}&offset=0&limit=50")
        assert status == 200 and data.get("ok") is True
        assert data["total"] >= 1, f"按 {aid} 过滤后 total={data['total']}"
        bad = [c for c in data["items"] if c.get("aweme_id") != aid]
        assert not bad, f"过滤失效：返回了 {len(bad)} 条其它视频的评论"

    def test_comments_empty_result_is_ok(self):
        """查一个不存在的 aweme_id：必须是 200 + 空数组，不是 500/404"""
        status, data = api("/api/kw/comments?aweme_id=__pytest_none__&offset=0&limit=10")
        assert status == 200, f"空结果应返回 200，实际 {status}"
        assert data.get("ok") is True
        assert data.get("total") == 0, f"不存在的视频却有 {data.get('total')} 条评论"
        assert data.get("items") == []

    def test_reports_shape(self):
        status, data = api("/api/kw/reports")
        assert status == 200, f"/api/kw/reports 状态码 {status}"
        assert isinstance(data, dict) and data.get("ok") is True, "缺少 ok=true"
        items = data.get("items")
        assert isinstance(items, list), "items 不是数组"
        for it in items[:5]:
            for field in REPORT_FIELDS:
                assert field in it, f"报告摘要缺少字段 {field}"

    def test_report_detail_or_404(self):
        """有报告就校验详情结构；一条都没有时校验 404 语义"""
        _, lst = api("/api/kw/reports")
        items = lst.get("items") or []
        if items:
            aid = items[0].get("aweme_id")
            assert aid, "报告摘要里 aweme_id 为空"
            status, rep = api(f"/api/kw/report/{aid}")
            assert status == 200, f"/api/kw/report/{aid} 状态码 {status}"
            assert isinstance(rep, dict), "报告详情不是对象"
            for key in ("meta", "transcript", "segments", "analysis", "has_speech"):
                assert key in rep, f"报告详情缺少字段 {key}"
            assert isinstance(rep["meta"], dict), "meta 不是对象"
            assert isinstance(rep["segments"], list), "segments 不是数组"
        else:
            status, rep = api("/api/kw/report/__pytest_none__")
            assert status == 404, f"不存在的报告应返回 404，实际 {status}"

    def test_logs_shape(self):
        status, data = api("/api/kw/logs?limit=20")
        assert status == 200, f"/api/kw/logs 状态码 {status}"
        assert isinstance(data, dict) and data.get("ok") is True, "缺少 ok=true"
        items = data.get("items")
        assert isinstance(items, list), "items 不是数组"
        assert len(items) <= 20, f"limit=20 却返回 {len(items)} 条"
        for it in items[:20]:
            for field in ("ts", "level", "msg"):
                assert field in it, f"日志条目缺少字段 {field}"
            assert isinstance(it["ts"], (int, float)), "日志 ts 不是数字"
            assert it["level"] in ("info", "ok", "warn", "error"), \
                f"日志 level 非法: {it['level']!r}"


# ---------------------------------------------------------------- 启动校验

@SERVICE_SKIP
class TestStartValidation:
    """POST /api/kw/start 的参数校验与互斥"""

    @pytest.mark.parametrize("keyword", ["", "   ", "\t\n"])
    def test_start_rejects_empty_keyword(self, keyword):
        """空关键词 → 400（服务端在 spawn 之前就拦掉，不会起采集进程）"""
        status, data = api("/api/kw/start", {"keyword": keyword})
        assert status == 400, f"空关键词应返回 400，实际 {status}"
        assert isinstance(data, dict) and data.get("ok") is False, "400 也必须返回 ok=false"
        assert data.get("error"), "400 必须带 error 文案给前端展示"

    def test_start_conflict_when_running(self):
        """已有任务 → 409。

        安全前提：这个探测会**真的启动一次采集**（关键词合法时），
        所以默认关闭；要验证请先确认「当前确实有任务在跑」再显式打开：
            $env:KW_ALLOW_START_PROBE=1
        """
        if os.environ.get("KW_ALLOW_START_PROBE") != "1":
            pytest.skip("409 探测可能真的起一次采集，默认关闭（进程内版本见 test_start_conflict_unit）")
        st = get_state()
        if st.get("state") != "running":
            pytest.skip("当前没有运行中的任务，无法稳定复现 409")
        status, data = api("/api/kw/start", {"keyword": "__pytest_conflict__"})
        assert status == 409, f"已有任务时应返回 409，实际 {status}"
        assert data.get("ok") is False


def test_start_conflict_unit(monkeypatch):
    """409 分支的进程内验证：不启动进程、不写状态文件。

    kw.api._start 的顺序是「先校验关键词 → 再判断 kw_alive() → 409」，
    把 kw_alive 打桩成 True 就能稳定命中 409，比 HTTP 探测安全得多。
    """
    kw_api = pytest.importorskip("kw.api", reason="kw/api.py 未就绪，跳过 409 单测")
    tasks = pytest.importorskip("tasks", reason="tasks.py 未就绪，跳过 409 单测")
    monkeypatch.setattr(tasks, "kw_alive", lambda: True)
    resp = kw_api._start("__pytest_placeholder__", {"include": []})
    assert getattr(resp, "status_code", None) == 409, "已有任务时 _start 应返回 409"
    body = json.loads(resp.body.decode("utf-8"))
    assert body.get("ok") is False
    assert body.get("error")


# ---------------------------------------------------------------- 停止

@SERVICE_SKIP
class TestStop:
    def test_stop_returns_ok(self):
        """POST /api/kw/stop → {"ok": true}

        只在 idle 时验证：on 运行中的任务会被真的打断，done/error 会被
        当前实现覆盖成 idle（见 docs/testing.md「待修问题」P2）。
        """
        st = get_state()
        if st.get("state") != "idle":
            pytest.skip(f"当前 state={st.get('state')}，为避免打断采集/覆盖状态，仅 idle 时验证 stop")
        status, data = api("/api/kw/stop", {})
        assert status == 200, f"/api/kw/stop 状态码 {status}"
        assert isinstance(data, dict) and data.get("ok") is True, "stop 必须返回 ok=true"
