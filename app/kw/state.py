# -*- coding: utf-8 -*-
"""关键词采集状态机：idle → running → done / error。

落盘 <BASE>/data/kw_state.json，供页面刷新后恢复（阶段、进度、计数）。
只做状态读写，不碰业务；写入用 tmp + os.replace 原子替换，避免半截 JSON。
"""
import os
import sys
import json
import time
import threading

_APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _APP not in sys.path:
    sys.path.insert(0, _APP)

import paths
from kw import STAGE_NAMES, WEIGHTS, now_iso

DATA_DIR = paths.DATA_DIR
STATE_FILE = os.path.join(DATA_DIR, "kw_state.json")
CANCEL_FILE = os.path.join(DATA_DIR, "kw_cancel.flag")

STATES = ("idle", "running", "done", "error")
COUNTER_KEYS = ("searched", "filtered", "comments", "decomposed", "failed")

_LOCK = threading.RLock()


def _blank():
    return {
        "state": "idle", "run_id": None, "keyword": "", "options": {},
        "started_at": None, "finished_at": None,
        "counters": {k: 0 for k in COUNTER_KEYS},
        "message": "", "stage": None, "percent": 0, "pid": None,
        "stages": [{"name": n, "status": "pending", "percent": 0, "counters": {}}
                   for n in STAGE_NAMES],
        "updated": 0,
    }


def load():
    """读状态文件，字段缺失时用默认值补齐"""
    with _LOCK:
        data = {}
        try:
            if os.path.exists(STATE_FILE):
                with open(STATE_FILE, encoding="utf-8") as f:
                    data = json.load(f)
        except Exception:
            data = {}
    st = _blank()
    if isinstance(data, dict):
        for k in st:
            if k in data and data[k] is not None:
                st[k] = data[k]
    # 计数器和阶段数组结构兜底（老文件/半写文件）
    counters = st.get("counters") or {}
    st["counters"] = {k: int(counters.get(k) or 0) for k in COUNTER_KEYS}
    stages = st.get("stages") or []
    by_name = {s.get("name"): s for s in stages if isinstance(s, dict)}
    st["stages"] = [{
        "name": n,
        "status": (by_name.get(n) or {}).get("status") or "pending",
        "percent": (by_name.get(n) or {}).get("percent") or 0,
        "counters": (by_name.get(n) or {}).get("counters") or {},
    } for n in STAGE_NAMES]
    if st.get("state") not in STATES:
        st["state"] = "idle"
    return st


def save(st):
    """原子写：先写 .tmp 再替换，避免前端读到半截"""
    st["updated"] = time.time()
    with _LOCK:
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            tmp = STATE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(st, f, ensure_ascii=False, indent=1)
            os.replace(tmp, STATE_FILE)
        except Exception:
            pass
    return st


def overall_percent(stages):
    """加权整体进度：search 20 / filter 5 / comments 35 / decompose 40"""
    total = 0.0
    for s in stages:
        w = WEIGHTS.get(s.get("name"), 0)
        total += w * float(s.get("percent") or 0) / 100.0
    return round(min(100.0, total), 1)


class StateMachine:
    """一次运行的状态机；worker 进程内独占写，主进程只读"""

    def __init__(self):
        self._lock = threading.RLock()
        self._st = load()

    def snapshot(self):
        with self._lock:
            return json.loads(json.dumps(self._st, ensure_ascii=False))

    def _save(self):
        self._st["percent"] = overall_percent(self._st.get("stages") or [])
        save(self._st)
        return self._st

    def _stage(self, name):
        for s in self._st.get("stages") or []:
            if s.get("name") == name:
                return s
        return None

    def begin(self, keyword, options, run_id, pid=None):
        """重新开始一次运行：清空计数、阶段回到 pending"""
        with self._lock:
            self._st = _blank()
            self._st.update({
                "state": "running", "keyword": keyword,
                "options": dict(options or {}), "run_id": run_id,
                "started_at": now_iso(), "message": "启动中…",
                "pid": pid or os.getpid(), "stage": None,
            })
            return self._save()

    def stage_begin(self, name):
        with self._lock:
            s = self._stage(name)
            if s:
                s["status"] = "running"
                s["percent"] = s.get("percent") or 0
            self._st["stage"] = name
            if not self._st.get("message"):
                self._st["message"] = f"{name} 进行中"
            return self._save()

    def stage_progress(self, name, percent, counters=None, message=None):
        with self._lock:
            s = self._stage(name)
            if s:
                s["status"] = "running"
                s["percent"] = round(max(0.0, min(100.0, float(percent))), 1)
                if counters:
                    s["counters"] = dict(counters)
            self._st["stage"] = name
            if message:
                self._st["message"] = message
            return self._save()

    def stage_done(self, name, counters=None):
        with self._lock:
            s = self._stage(name)
            if s:
                s["status"] = "done"
                s["percent"] = 100
                if counters:
                    s["counters"] = dict(counters)
            return self._save()

    def stage_error(self, name, error=""):
        with self._lock:
            s = self._stage(name)
            if s:
                s["status"] = "error"
                if error:
                    s["counters"] = dict(s.get("counters") or {}, error=str(error)[:200])
            return self._save()

    def counters(self, **kw):
        """累加/覆盖顶层计数"""
        with self._lock:
            for k, v in kw.items():
                if k in COUNTER_KEYS:
                    self._st["counters"][k] = int(v or 0)
            return self._save()

    def message(self, msg):
        with self._lock:
            self._st["message"] = str(msg or "")
            return self._save()

    def finish(self, state, message="", counters=None):
        with self._lock:
            self._st["state"] = state if state in STATES else "error"
            self._st["message"] = str(message or "")
            self._st["finished_at"] = now_iso()
            if self._st["state"] == "done":
                self._st["stage"] = "done"
                self._st["percent"] = 100
                for s in self._st.get("stages") or []:
                    if s.get("status") in ("running", "pending"):
                        s["status"] = "done" if s.get("status") == "running" else s.get("status")
                        s["percent"] = 100 if s["status"] == "done" else s.get("percent", 0)
            elif self._st["state"] == "error":
                for s in self._st.get("stages") or []:
                    if s.get("status") == "running":
                        s["status"] = "error"
            if counters:
                for k, v in counters.items():
                    if k in COUNTER_KEYS:
                        self._st["counters"][k] = int(v or 0)
            return self._save()


# ---------------- 模块级便捷函数（worker 收尾用） ----------------

def finish(state, message="", counters=None):
    """补一条最终状态：载入当前文件 → 更新 → 原子写回"""
    return StateMachine().finish(state, message, counters=counters)


# ---------------- 取消信号（跨进程：文件标记） ----------------

def request_cancel():
    """主进程写标记文件，worker 的阶段循环里读它"""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(CANCEL_FILE, "w", encoding="utf-8") as f:
            f.write(str(int(time.time())))
        return True
    except Exception:
        return False


def cancel_requested():
    return os.path.exists(CANCEL_FILE)


def clear_cancel():
    try:
        os.remove(CANCEL_FILE)
    except OSError:
        pass
