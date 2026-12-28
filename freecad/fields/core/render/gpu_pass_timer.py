# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
core/render/gpu_pass_timer.py

GPU time per render pass, from GL timer queries. Only used while the perf
profiler is on. A pass's query is read back on a LATER frame, once the driver says its
result is available, so reading it never stalls the pipeline. The results land in the
RenderProfiler as `<pass>_gpu` (pass1_gpu, pass2_gpu, ...) next to the CPU counters,
plus `frame_gpu`: the sum of every pass of one frame that ran Pass 1.
"""
import ctypes

GL_TIME_ELAPSED = 0x88BF
GL_QUERY_RESULT = 0x8866
GL_QUERY_RESULT_AVAILABLE = 0x8867

#: Frames still waiting for their results before the oldest is dropped unread. A driver
#: that never reports a result must not grow the queue (or the query pool) without end.
MAX_PENDING_FRAMES = 8


def load_query_entrypoints(loader):
    """The five query functions, from the same loader the passes use. Any missing one
    leaves the timer inactive (no query is ever issued)."""
    return {
        "glGenQueries": loader.get("glGenQueries", [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)], None),
        "glBeginQuery": loader.get("glBeginQuery", [ctypes.c_uint, ctypes.c_uint], None),
        "glEndQuery": loader.get("glEndQuery", [ctypes.c_uint], None),
        "glGetQueryObjectiv": loader.get("glGetQueryObjectiv",
                                         [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_int)], None),
        "glGetQueryObjectui64v": loader.get("glGetQueryObjectui64v",
                                            [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint64)], None),
    }


class GpuPassTimer:
    """One per GL context (the renderer drops it on detach). `begin`/`end` bracket a pass
    on the current frame; `end_frame` closes the frame; `collect` reads every finished
    frame into the profiler and recycles its queries."""

    def __init__(self, fns):
        self._fns = fns
        self.active = all(fns.get(k) for k in (
            "glGenQueries", "glBeginQuery", "glEndQuery",
            "glGetQueryObjectiv", "glGetQueryObjectui64v"))
        self._free = []        # query ids ready for reuse
        self._frame = []       # [(stage, query_id)] for the frame being recorded
        self._open = None      # (stage, query_id) between begin and end
        self._pending = []     # closed frames, oldest first

    def _new_query(self):
        if self._free:
            return self._free.pop()
        ids = (ctypes.c_uint * 1)(0)
        self._fns["glGenQueries"](1, ids)
        return int(ids[0])

    def begin(self, stage):
        if not self.active or self._open is not None:
            return
        qid = self._new_query()
        self._fns["glBeginQuery"](GL_TIME_ELAPSED, qid)
        self._open = (stage, qid)

    def end(self):
        if self._open is None:
            return
        self._fns["glEndQuery"](GL_TIME_ELAPSED)
        self._frame.append(self._open)
        self._open = None

    def end_frame(self):
        if self._open is not None:
            self.end()
        if self._frame:
            self._pending.append(self._frame)
            self._frame = []
        while len(self._pending) > MAX_PENDING_FRAMES:
            self._free.extend(q for _s, q in self._pending.pop(0))

    def _available(self, qid):
        flag = (ctypes.c_int * 1)(0)
        self._fns["glGetQueryObjectiv"](qid, GL_QUERY_RESULT_AVAILABLE, flag)
        return bool(flag[0])

    def collect(self, perf):
        """Bill every closed frame whose results are all in; stop at the first that
        isn't (results arrive in submission order)."""
        while self._pending:
            frame = self._pending[0]
            if not all(self._available(q) for _s, q in frame):
                return
            self._pending.pop(0)
            total = 0.0
            for stage, qid in frame:
                ns = (ctypes.c_uint64 * 1)(0)
                self._fns["glGetQueryObjectui64v"](qid, GL_QUERY_RESULT, ns)
                seconds = int(ns[0]) * 1e-9
                perf.add(stage, seconds)
                total += seconds
                self._free.append(qid)
            if any(stage == "pass1_gpu" for stage, _q in frame):
                perf.add("frame_gpu", total)
