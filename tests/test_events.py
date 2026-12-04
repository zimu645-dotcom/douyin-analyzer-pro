# -*- coding: utf-8 -*-
"""事件流契约测试：`data/events.jsonl`。

对照 docs/ui-contract.md 第二节「事件流」：
- 每行一个 JSON，必须有 `seq`(int) / `ts`(number) / `type`(非空 str)
- `seq` 单调递增（前端 SSE 用 Last-Event-ID 过滤，回退就丢事件）
- `type` 必须落在契约定义集合内；未知类型只 warn 不 fail
  （契约要求前端「未知类型忽略」，后端灰度期间难免出现新类型）

已知情况（详见 docs/testing.md「待修问题」P1）：
`app/tasks.py::_write_event` 也往同一个 events.jsonl 写 `status_update`，
它用自己的 seq 计数器，会让**全文件** seq 出现回退。
因此这里的硬断言只覆盖「契约内事件」这条流；全文件严格模式默认关闭，
需要时用 `KW_STRICT_SEQ=1` 打开。
"""
import json
import os
import re
import warnings
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EVENTS_FILE = ROOT / "data" / "events.jsonl"
DOC = ROOT / "docs" / "ui-contract.md"

# 与 docs/ui-contract.md 第二节表格保持一致（test_contract_doc_matches_types 会校验同步）
CONTRACT_TYPES = {
    "run_start", "log", "stage",
    "search_progress", "search_done", "videos",
    "comment_start", "comment_progress", "comment_done",
    "video_stage", "video_done", "video_error",
    "run_done", "error",
}

# 老任务系统（app/tasks.py::_write_event）写的类型：不在契约里，属于已知遗留
LEGACY_TYPES = {"status_update"}

# 契约枚举
LOG_LEVELS = {"info", "ok", "warn", "error"}
STAGE_NAMES = {"search", "filter", "comments", "decompose", "done"}
# 契约（docs/ui-contract.md）里的 status 取值；progress 已按实际实现补进文档
DOC_STAGE_STATUS = {"start", "progress", "done", "error"}


def read_events(path=EVENTS_FILE):
    """读事件文件 → ([(行号, 事件), ...], [(行号, 错误, 片段), ...], 是否丢掉残行)

    采集任务随时在追加写，文件末尾可能是半行；丢掉不影响结构判断。
    文件不存在或为空直接 skip：没有事件 ≠ 事件格式错。
    """
    if not path.exists():
        pytest.skip(f"{path.name} 不存在（本目录还没跑过关键词采集）")
    raw = path.read_bytes()
    if not raw.strip():
        pytest.skip(f"{path.name} 是空文件（采集刚启动或还没写事件）")

    text = raw.decode("utf-8", "replace")
    lines = text.splitlines()
    truncated = False
    if lines and not text.endswith("\n"):
        # 最后一行可能正在写；能解析就留下，解析不了就丢弃
        try:
            json.loads(lines[-1])
        except json.JSONDecodeError:
            lines = lines[:-1]
            truncated = True

    events, bad = [], []
    for no, line in enumerate(lines, 1):
        line = line.strip()
        if not line:
            continue
        try:
            events.append((no, json.loads(line)))
        except json.JSONDecodeError as e:
            bad.append((no, str(e), line[:80]))
    return events, bad, truncated


# ---------------------------------------------------------------- 结构

def test_every_line_is_valid_json():
    """每行必须是合法 JSON（半行不算，尾部残行已被 read_events 丢弃）"""
    _, bad, _ = read_events()
    assert not bad, "存在无法解析的行：\n" + "\n".join(
        f"  第 {no} 行: {err} | {snip}" for no, err, snip in bad[:10])


def test_every_event_has_seq_ts_type():
    """必填字段：seq 整数、ts 数字、type 非空字符串"""
    events, _, _ = read_events()
    offenders = []
    for no, ev in events:
        if not isinstance(ev, dict):
            offenders.append((no, "不是 JSON 对象"))
            continue
        seq, ts, typ = ev.get("seq"), ev.get("ts"), ev.get("type")
        if isinstance(seq, bool) or not isinstance(seq, int):
            offenders.append((no, f"seq 不是整数: {seq!r}"))
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            offenders.append((no, f"ts 不是数字: {ts!r}"))
        elif ts <= 0:
            offenders.append((no, f"ts 不是正数: {ts!r}"))
        if not isinstance(typ, str) or not typ.strip():
            offenders.append((no, f"type 为空或非字符串: {typ!r}"))
    assert not offenders, "字段不合法的行：\n" + "\n".join(
        f"  第 {no} 行: {why}" for no, why in offenders[:10])


def test_ts_is_second_scale_epoch():
    """ts 是「秒」级 epoch（10 位左右），不是毫秒

    写成毫秒的话前端 new Date(ts*1000) 会跑到几万年以后，日志时间全乱。
    """
    events, _, _ = read_events()
    weird = [(no, ev.get("ts")) for no, ev in events
             if isinstance(ev.get("ts"), (int, float)) and not (1e9 < float(ev["ts"]) < 1e11)]
    assert not weird, f"ts 不像秒级时间戳：{weird[:5]}"


# ---------------------------------------------------------------- seq 单调

def test_seq_increasing_within_contract_events():
    """契约事件的 seq 必须严格递增（这是前端 Last-Event-ID 的基础）"""
    events, _, _ = read_events()
    seqs = [(no, ev.get("seq")) for no, ev in events
            if isinstance(ev, dict) and ev.get("type") in CONTRACT_TYPES]
    if len(seqs) < 2:
        pytest.skip("契约事件不足 2 条，无法判断单调性")

    bad = []
    for (prev_no, prev), (cur_no, cur) in zip(seqs, seqs[1:]):
        if not (isinstance(prev, int) and isinstance(cur, int)):
            continue
        if cur <= prev:
            bad.append((prev_no, prev, cur_no, cur))
    assert not bad, "契约事件 seq 出现回退/重复：\n" + "\n".join(
        f"  第 {a} 行 seq={p} → 第 {b} 行 seq={c}" for a, p, b, c in bad[:10])


def test_seq_whole_file_strict_mode():
    """全文件严格模式（默认跳过）：把 legacy 混写也当失败

    打开方式：$env:KW_STRICT_SEQ=1; python -m pytest tests/test_events.py -v
    """
    if os.environ.get("KW_STRICT_SEQ") != "1":
        pytest.skip("全文件 seq 受 legacy status_update 混写影响，默认只跑契约流校验"
                    "（详见 docs/testing.md P1）")
    events, _, _ = read_events()
    seqs = [(no, ev.get("seq")) for no, ev in events if isinstance(ev, dict)]
    bad = [(a, p, b, c) for (a, p), (b, c) in zip(seqs, seqs[1:])
           if isinstance(p, int) and isinstance(c, int) and c <= p]
    assert not bad, "全文件 seq 非单调：\n" + "\n".join(
        f"  第 {a} 行 seq={p} → 第 {b} 行 seq={c}" for a, p, b, c in bad[:10])


def test_legacy_events_interleaved_only_warn():
    """legacy 类型混写：只提醒，不判失败（已知问题，定位见 docs/testing.md）"""
    events, _, _ = read_events()
    legacy = [(no, ev.get("seq")) for no, ev in events
              if isinstance(ev, dict) and ev.get("type") in LEGACY_TYPES]
    if legacy:
        warnings.warn(
            f"events.jsonl 混入 {len(legacy)} 条 legacy 事件 "
            f"{sorted(LEGACY_TYPES)}（首条在第 {legacy[0][0]} 行，seq={legacy[0][1]}）："
            "它与 kw.events 共用同一文件但各有 seq 计数器，会让 SSE 的 Last-Event-ID 判断回退，"
            "详见 docs/testing.md P1",
            stacklevel=1,
        )


# ---------------------------------------------------------------- 类型集合

def test_types_within_contract_unknown_only_warn():
    """未知类型只 warn 不 fail：前端契约要求「未知类型忽略而不是报错」"""
    events, _, _ = read_events()
    seen = {ev.get("type") for _, ev in events if isinstance(ev, dict)}
    unknown = {t for t in seen if t and t not in CONTRACT_TYPES}
    if unknown:
        warnings.warn(
            f"检测到契约外事件类型 {sorted(unknown)}；"
            "已知遗留为 status_update（app/tasks.py 双写），其余需确认是否契约漏写",
            stacklevel=1,
        )
    # 至少要有一条契约内事件，否则说明新事件流根本没在写
    if not (seen & CONTRACT_TYPES):
        warnings.warn(f"events.jsonl 里没有任何契约内事件类型，只有 {sorted(seen)}", stacklevel=1)


def test_contract_doc_matches_types():
    """契约文档与测试里的类型集合必须一致（防止文档改了测试没跟上）"""
    if not DOC.exists():
        pytest.skip("docs/ui-contract.md 不存在")
    text = DOC.read_text(encoding="utf-8")
    start = text.find("## 二")
    end = text.find("## 三")
    if start < 0:
        pytest.skip("docs/ui-contract.md 找不到「## 二、事件流」小节")
    block = text[start:end if end > start else len(text)]

    doc_types = set()
    for line in block.splitlines():
        m = re.match(r"^\|\s*`([a-z_]+)`\s*\|", line.strip())
        if m:
            doc_types.add(m.group(1))

    assert doc_types, "从 ui-contract.md 的表格里没解析出任何事件类型"
    assert doc_types == CONTRACT_TYPES, (
        f"契约文档与测试集合不一致：文档多 {sorted(doc_types - CONTRACT_TYPES)}，"
        f"测试多 {sorted(CONTRACT_TYPES - doc_types)}"
    )


# ---------------------------------------------------------------- 负载枚举（软校验）

def test_payload_enums_soft():
    """已知类型的负载枚举做软校验：不合规只 warn，不阻断灰度"""
    events, _, _ = read_events()
    bad_level, bad_stage, bad_status = [], [], []
    for no, ev in events:
        if not isinstance(ev, dict):
            continue
        typ = ev.get("type")
        if typ == "log" and ev.get("level") not in LOG_LEVELS:
            bad_level.append((no, ev.get("level")))
        elif typ == "stage":
            if ev.get("stage") not in STAGE_NAMES:
                bad_stage.append((no, ev.get("stage")))
            if ev.get("status") not in DOC_STAGE_STATUS:
                bad_status.append((no, ev.get("status")))
    if bad_level:
        warnings.warn(f"log 事件的 level 不在 {sorted(LOG_LEVELS)}：{bad_level[:5]}", stacklevel=1)
    if bad_stage:
        warnings.warn(f"stage 事件的 stage 不在 {sorted(STAGE_NAMES)}：{bad_stage[:5]}", stacklevel=1)
    if bad_status:
        warnings.warn(
            f"stage 事件的 status 不在契约 {sorted(DOC_STAGE_STATUS)}：{bad_status[:5]}；"
            "其中 progress 是代码实际在发、契约漏写的取值（见 docs/testing.md P3）",
            stacklevel=1,
        )
