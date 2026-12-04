# -*- coding: utf-8 -*-
"""关键词采集子系统（编排 + 阶段 + 事件 + 状态 + 落盘）。

模块分工：
    events   事件总线（events.jsonl / kw_log.jsonl）
    state    状态机（data/kw_state.json）
    store    数据落盘与查询（videos / comments / reports）
    context  RunContext（一次运行的上下文：事件、状态、取消、进度）
    stages   四个阶段：search / filter / comments / decompose
    runner   编排器：按序执行、隔离错误、汇总
    api      FastAPI 路由

低层采集能力仍在 app/collect/（search_cdp / comment_api / decompose / detail），
本包只做适配与编排，不往它们里面塞业务逻辑。
"""
import os
import sys
import time
import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)
COLLECT_DIR = os.path.join(APP_DIR, "collect")

# 各阶段权重（总和 100），整体进度按加权计算
WEIGHTS = {"search": 20, "filter": 5, "comments": 30, "decompose": 35, "authors": 10}
STAGE_NAMES = ("search", "filter", "comments", "decompose", "authors")


def ensure_collect_path():
    """把 app/collect 放进 sys.path，方便 import search_cdp / comment_api 等"""
    if COLLECT_DIR not in sys.path:
        sys.path.insert(0, COLLECT_DIR)
    if APP_DIR not in sys.path:
        sys.path.insert(0, APP_DIR)


def clip(text, limit=200):
    """错误文本截断：保留原文前 limit 个字符，绝不吞成空"""
    if text is None:
        return ""
    if isinstance(text, (dict, list)):
        try:
            import json
            text = json.dumps(text, ensure_ascii=False)
        except Exception:
            text = str(text)
    s = str(text).replace("\r", " ").replace("\n", " ").strip()
    return s[:limit] if len(s) > limit else s


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def new_run_id():
    """run_id 形如 20261203_140000"""
    return time.strftime("%Y%m%d_%H%M%S")
