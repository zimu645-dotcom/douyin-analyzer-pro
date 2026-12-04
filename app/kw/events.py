# -*- coding: utf-8 -*-
"""事件总线：按 docs/ui-contract.md 的格式追加写事件。

- <BASE>/data/events.jsonl   SSE 事件流，每行 {seq, ts, type, ...}
- <BASE>/data/kw_log.jsonl   纯日志，每行 {ts, level, msg}

线程安全（单把 RLock 管两个句柄）、行缓冲、每次写完 flush、
进程退出 atexit 兜底 flush，seq 从已有文件末尾续接，保证 SSE 的
Last-Event-ID 判断不会因为父子进程交替写而回退。
"""
import os
import sys
import json
import time
import atexit
import threading

_APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _APP not in sys.path:
    sys.path.insert(0, _APP)

import paths

DATA_DIR = paths.DATA_DIR
EVENTS_FILE = os.path.join(DATA_DIR, "events.jsonl")
LOG_FILE = os.path.join(DATA_DIR, "kw_log.jsonl")

LEVELS = ("info", "ok", "warn", "error")
STAGE_STATUS = ("start", "progress", "done", "error")

_seq_lock = threading.Lock()
# 全局唯一 seq 来源：进程内自增；跨进程用文件末尾 seq 续号。
# _state["size"] 记录“上次对齐时 events.jsonl 的大小”，只有文件被别的进程写长时才重读尾部。
_state = {"seq": 0, "size": -1, "ready": False}


def _last_seq(path):
    """读文件最后一条事件的 seq；文件不存在/损坏返回 0"""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 8192))
            tail = f.read().decode("utf-8", "replace")
        for line in reversed(tail.splitlines()):
            line = line.strip()
            if not line:
                continue
            try:
                return int(json.loads(line).get("seq") or 0)
            except Exception:
                continue
    except Exception:
        pass
    return 0


def next_seq(path=None):
    """分配下一个全局 seq。

    - 进程内：加锁自增，绝不重复
    - 跨进程：文件被其他进程写长时，重读末尾 seq 并取 max，保证单调不回退
    - 首次调用：读文件最后一行作为起点（自检）
    """
    p = path or EVENTS_FILE
    with _seq_lock:
        try:
            size = os.path.getsize(p)
        except OSError:
            size = 0
        if (not _state["ready"]) or size != _state["size"]:
            file_seq = _last_seq(p)
            if not _state["ready"]:
                # 首次对齐：如果文件刚被轮转过（events.jsonl.1），接着它的末尾续号，
                # 避免 seq 从 1 重新开始把 SSE 客户端卡住
                file_seq = max(file_seq, _last_seq(p + ".1"))
            _state["seq"] = max(_state["seq"], file_seq)
            _state["size"] = size
            _state["ready"] = True
        _state["seq"] += 1
        return _state["seq"]


def _after_write(path=None):
    """自己刚写完：同步文件大小，避免下次分配时白读一遍尾部"""
    p = path or EVENTS_FILE
    with _seq_lock:
        try:
            _state["size"] = os.path.getsize(p)
        except OSError:
            _state["size"] = -1


class Emitter:
    """线程安全的事件发射器：一个实例对应一次运行，也可长期复用"""

    def __init__(self, echo=False, base=None):
        self.echo = echo
        self._lock = threading.RLock()
        self._efh = None
        self._lfh = None
        self._closed = False
        self._dir = os.path.join(base, "data") if base else DATA_DIR
        self._events = os.path.join(self._dir, "events.jsonl")
        self._logs = os.path.join(self._dir, "kw_log.jsonl")
        try:
            os.makedirs(self._dir, exist_ok=True)
        except Exception:
            pass
        atexit.register(self.close)

    # ---------------- 底层写入 ----------------
    def _open(self):
        # 行缓冲（buffering=1）+ 显式 flush，保证 SSE 端立刻可见
        if self._efh is None:
            self._efh = open(self._events, "a", encoding="utf-8", buffering=1)
        if self._lfh is None:
            self._lfh = open(self._logs, "a", encoding="utf-8", buffering=1)

    def emit(self, type, **payload):
        """追加一条事件，自动补 seq / ts；返回写出的完整事件"""
        with self._lock:
            self._open()
            ev = {"type": type}
            ev.update(payload)
            ev["seq"] = next_seq()
            ev["ts"] = round(time.time(), 3)
            try:
                self._efh.write(json.dumps(ev, ensure_ascii=False) + "\n")
                self._efh.flush()
                _after_write()
            except Exception:
                pass
            if self.echo:
                try:
                    from kw import clip
                    print(f"  [ev] {type} {clip(json.dumps(payload, ensure_ascii=False), 120)}",
                          flush=True)
                except Exception:
                    pass
            return ev

    def log(self, level, msg, stage=""):
        """写 type=log 事件 + kw_log.jsonl（日志面板直接消费）"""
        level = level if level in LEVELS else "info"
        msg = "" if msg is None else str(msg)
        ev = self.emit("log", level=level, msg=msg, stage=stage or "")
        with self._lock:
            try:
                self._open()
                self._lfh.write(json.dumps({"ts": ev["ts"], "level": level, "msg": msg},
                                           ensure_ascii=False) + "\n")
                self._lfh.flush()
            except Exception:
                pass
        if self.echo:
            try:
                print(f"  [{level}] {msg}", flush=True)
            except Exception:
                pass
        return ev

    def info(self, msg, stage=""):
        return self.log("info", msg, stage)

    def ok(self, msg, stage=""):
        return self.log("ok", msg, stage)

    def warn(self, msg, stage=""):
        return self.log("warn", msg, stage)

    def error(self, msg, stage=""):
        return self.log("error", msg, stage)

    # ---------------- 便捷事件 ----------------
    def stage(self, name, status, percent=None, msg="", counters=None):
        """阶段事件：stage ∈ search|filter|comments|decompose|done，status ∈ start|progress|done|error"""
        payload = {"stage": name, "status": status, "msg": msg or ""}
        if percent is not None:
            payload["percent"] = round(float(percent), 1)
        if counters:
            payload["counters"] = dict(counters)
        return self.emit("stage", **payload)

    def run_start(self, keyword, options=None):
        return self.emit("run_start", keyword=keyword, options=dict(options or {}))

    def done(self, **counters):
        return self.emit("run_done", **counters)

    def error_event(self, stage, message, detail=""):
        return self.emit("error", stage=stage, message=message, detail=str(detail)[:200])

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for fh in (self._efh, self._lfh):
                try:
                    if fh:
                        fh.flush()
                        fh.close()
                except Exception:
                    pass
            self._efh = None
            self._lfh = None


_default = None
_default_lock = threading.Lock()


def get():
    """进程级默认 emitter（不需要自定义时直接用）"""
    global _default
    with _default_lock:
        if _default is None:
            _default = Emitter()
        return _default


def read_logs(limit=500):
    """读 kw_log.jsonl 末尾 limit 条，供 GET /api/kw/logs 使用"""
    items = []
    try:
        with open(LOG_FILE, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 1024 * 1024))
            tail = f.read().decode("utf-8", "replace")
        for line in tail.splitlines()[-int(limit or 500):]:
            line = line.strip()
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except Exception:
                continue
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return items
