# -*- coding: utf-8 -*-
"""RunContext：一次关键词采集运行的上下文。

把所有跨阶段需要共享的东西收在一个对象里：
    keyword / options / run_id  本次运行参数
    emit                        事件发射器
    store                       落盘层
    state                       状态机
    cancel                      取消信号（threading.Event + 跨进程标记文件）
    results                     各阶段产出的数据（search→rows, filter→picked…）
    counters                    全局计数（searched/filtered/comments/decomposed/failed）
    errors                      错误列表（最终进 run_done）
"""
import sys
import time
import threading

from kw import WEIGHTS, clip, ensure_collect_path
from kw.events import Emitter
from kw.state import StateMachine, cancel_requested, clear_cancel
from kw import store


class StageResult:
    """阶段统一返回：ok / counters / error / data"""

    __slots__ = ("ok", "counters", "error", "data")

    def __init__(self, ok=True, counters=None, error="", data=None):
        self.ok = bool(ok)
        self.counters = dict(counters or {})
        self.error = error or ""
        self.data = data

    def __repr__(self):
        return f"<StageResult ok={self.ok} counters={self.counters} error={self.error[:60]!r}>"


class RunContext:
    def __init__(self, keyword, options=None, emit=None, run_id=None,
                 on_progress=None, cancel=None):
        self.keyword = (keyword or "").strip()
        self.options = dict(options or {})
        self.run_id = run_id or self.options.get("run_id") or time.strftime("%Y%m%d_%H%M%S")
        self.emit = emit or Emitter()
        self.store = store
        self.state = StateMachine()
        self.cancel = cancel or threading.Event()
        self.on_progress = on_progress
        self.results = {}
        self.errors = []
        self.counters = {"searched": 0, "filtered": 0, "comments": 0,
                         "decomposed": 0, "failed": 0}
        self.stage_percents = {}
        self.t0 = time.time()
        self._session = None
        self._info = None
        self._lock = threading.RLock()

    # ---------------- 基础 ----------------
    @property
    def force(self):
        return bool(self.options.get("force"))

    def begin(self):
        """重置状态文件并广播 run_start"""
        clear_cancel()
        self.state.begin(self.keyword, self.options, self.run_id)
        self.state.counters(**self.counters)
        self.emit.run_start(self.keyword, self.options)
        self.log("info", f"开始关键词采集：「{self.keyword}」，run_id={self.run_id}", "search")

    def log(self, level, msg, stage=""):
        try:
            self.emit.log(level, msg, stage)
        except Exception:
            pass
        if self.on_progress and level in ("info", "ok", "warn", "error"):
            try:
                self.on_progress(str(msg)[:120])
            except Exception:
                pass

    # ---------------- 进度 ----------------
    def percent(self, stage, value):
        """更新某阶段百分比 → 加权算整体百分比"""
        v = max(0.0, min(100.0, float(value)))
        self.stage_percents[stage] = v
        total = sum(WEIGHTS.get(k, 0) * p / 100.0 for k, p in self.stage_percents.items())
        return round(min(99.9, total), 1)

    def progress(self, stage, value, message="", counters=None):
        """阶段 progress 事件 + 状态文件同步"""
        pct = self.percent(stage, value)
        try:
            self.emit.stage(stage, "progress", percent=pct, msg=message,
                            counters=counters)
            self.state.stage_progress(stage, value, counters=counters,
                                      message=message or None)
        except Exception:
            pass
        return pct

    def stage_start(self, stage, msg=""):
        self.stage_percents.setdefault(stage, 0.0)
        try:
            self.state.stage_begin(stage)
            self.emit.stage(stage, "start", percent=self.percent(stage, 0), msg=msg)
        except Exception:
            pass

    def stage_done(self, stage, msg="", counters=None):
        try:
            self.state.stage_done(stage, counters=counters)
            self.emit.stage(stage, "done", percent=self.percent(stage, 100),
                            msg=msg, counters=counters)
        except Exception:
            pass

    def stage_failed(self, stage, error):
        """阶段失败：标记 error 但由 runner 决定是否继续后续阶段"""
        err = clip(error, 200)
        try:
            self.state.stage_error(stage, err)
            self.emit.stage(stage, "error", percent=self.stage_percents.get(stage, 0),
                            msg=err, counters={"error": err})
        except Exception:
            pass
        self.errors.append(f"{stage}: {err}")

    def bump(self, **kw):
        """累加全局计数"""
        with self._lock:
            for k, v in kw.items():
                if k in self.counters:
                    self.counters[k] = int(v if v is not None else self.counters[k])
            try:
                self.state.counters(**self.counters)
            except Exception:
                pass
        return self.counters

    # ---------------- 取消 ----------------
    def check_cancel(self):
        """每页/每个视频之间调用：命中就返回 True（并置位事件）"""
        if self.cancel.is_set():
            return True
        if cancel_requested():
            self.cancel.set()
            try:
                self.log("warn", "收到停止信号，正在收尾…", "")
            except Exception:
                pass
            return True
        return False

    # ---------------- 外部资源（懒加载） ----------------
    def session(self):
        """详情采集会话（cookie）；只建一次"""
        if self._session is None:
            ensure_collect_path()
            import detail
            self._session = detail.get_session()
        return self._session

    def info(self):
        """页面/静态信息（debug 用），失败不影响主流程"""
        if self._info is None:
            try:
                self._info = {"pid": __import__("os").getpid(), "cwd": __import__("os").getcwd()}
            except Exception:
                self._info = {}
        return self._info

    # ---------------- 结束 ----------------
    def finish(self, ok, message="", cancelled=False):
        state = "done" if ok else "error"
        try:
            self.state.finish(state, message, counters=self.counters)
        except Exception:
            pass
        return state
