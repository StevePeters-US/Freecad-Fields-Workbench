# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Cache for compiled compute programs, keyed by GLSL source text or key string.

Extracted from FldSceneVoxelRenderer. Every method must be
called from inside a GL context: `get` may compile, and eviction destroys a
program.
"""
import os
import time
from freecad.fields.core import fld_logger


#: A generated shader longer than this (characters) is compiled without copying its functions.
LONG_SOURCE = 40000
#: One longer than this is compiled so to begin with, and when it is used again as usual too, beside
#: FreeCAD's own thread: a bake is two to seven times as quick with that one, which took 3 s to come
#: under a held brush.
MIDDLING_SOURCE = 20000
#: Longer than this it stays with the first: the driver would be at it for minutes.
LONGEST_SOURCE = 200000
#: Programs started ahead of their use (`start`) that are kept waiting, at most.
MOST_BEGUN = 8


def quick_to_compile(src, longer_than=None):
    """`src` with a hint to NVIDIA's compiler (others skip it) when it is long: a shape of a few
    dozen pieces took it over 30 s, with FreeCAD standing still, against 4. It runs somewhat
    slower, which a bake that is over in milliseconds doesn't show. Not for a shader whose
    threads share memory: the march, compiled so, draws nothing."""
    if len(src) < (LONG_SOURCE if longer_than is None else longer_than) or "\nshared " in src:
        return src
    first, rest = src.split("\n", 1)
    return f"{first}\n#pragma optionNV(inline none)\n#pragma optionNV(unroll none)\n{rest}"


class ComputeProgramCache:
    def __init__(self, max_entries=8, dump_name="cage_shader_debug.glsl", quick=True):
        self._quick = quick     # `quick_to_compile` the long ones
        self._progs = {}        # glsl source -> GLProgram
        self._lru = []          # sources, least-recently-used first
        self._max = max_entries
        self._dump_name = dump_name
        self._hasty = {}        # cache_key -> source of a quickly compiled program used once so far
        self._better = {}       # cache_key -> GLProgram that takes the place of a quick one when done
        self._begun = {}        # cache_key -> GLProgram the driver is still compiling
        self._failed = {}       # cache_key -> error message string
        self.compile_s = 0.0    # seconds `get` has waited for the compiler, in all

    def _forget_oldest(self):
        key = next(iter(self._begun))
        self._begun.pop(key).destroy()
        if key in self._better:
            self._better.pop(key).destroy()

    def warm(self, src):
        """Have the driver make the program for `src`, which is about to be needed, beside this thread: a
        long one quickly, and as usual after that."""
        from freecad.fields.core.gl.gl_program import GLProgram
        if src in self._hasty:
            del self._hasty[src]
            self._better[src] = GLProgram()
            self._better[src].begin_compute(src)
            return
        if src in self._progs or src in self._failed or src in self._begun or len(src) > LONGEST_SOURCE:
            return
        while len(self._begun) >= MOST_BEGUN:
            self._forget_oldest()
        text = quick_to_compile(src, MIDDLING_SOURCE) if self._quick else src
        prog = self._begun[src] = GLProgram()
        prog.begin_compute(text)
        if text != src:
            self._better[src] = GLProgram()
            self._better[src].begin_compute(src)

    def start(self, src, key):
        """True when `get` won't have to wait for the compiler. A new program is started, and
        the driver compiles it beside this thread; ask again."""
        from freecad.fields.core.gl.gl_program import GLProgram
        if key in self._progs or key in self._failed:
            return True
        prog = self._begun.get(key)
        if prog is None:
            while len(self._begun) >= MOST_BEGUN:
                self._forget_oldest()
            prog = self._begun[key] = GLProgram()
            prog.begin_compute(quick_to_compile(src) if self._quick else src)
        return prog.ready()

    def get(self, src, key=None, protected=None):
        """The program for this source or structural key, compiling only if new.

        `key` defaults to `src`. `protected` is the program currently bound;
        eviction must never destroy it.
        """
        from freecad.fields.core.gl.gl_program import GLProgram

        cache_key = key if key is not None else src
        if cache_key in self._failed:
            raise RuntimeError(self._failed[cache_key])

        hit = self._progs.get(cache_key)
        if hit is not None:
            self._lru.remove(cache_key)
            self._lru.append(cache_key)
            if cache_key in self._hasty:
                better = self._better[cache_key] = GLProgram()
                better.begin_compute(self._hasty.pop(cache_key))
            if cache_key in self._better:
                hit = self._take_better(cache_key, hit, protected)
            fld_logger.render_debug(
                f"SceneRayMarch: program cache HIT (key len={len(cache_key) if hasattr(cache_key, '__len__') else 1}, "
                f"{len(self._progs)} cached)")
            return hit

        t_gpu_start = time.perf_counter()
        # Dump source beside log file for post-hang inspection when render debug is on
        if fld_logger.is_debug_enabled("render"):
            try:
                dump_dir = os.path.dirname(fld_logger.get_log_path())
                dump_path = os.path.join(dump_dir, self._dump_name)
                with open(dump_path, "w") as _f:
                    _f.write(src)
            except Exception as e:
                fld_logger.render_debug(f"ComputeProgramCache: Failed to dump shader source: {e}")
        prog = self._begun.pop(cache_key, None)
        if prog is not None and cache_key in self._better and self._better[cache_key].ready():
            prog.destroy()
            prog = self._better.pop(cache_key)
        try:
            if prog is not None:
                prog.finish_compute()
            else:
                prog = GLProgram()
                text = quick_to_compile(src, MIDDLING_SOURCE) if self._quick else src
                prog.compile_compute(text)
                if text != src and len(src) <= LONGEST_SOURCE and cache_key not in self._better:
                    self._hasty[cache_key] = src
        except RuntimeError as e:
            self._failed[cache_key] = str(e)
            raise
        t_gpu_total = time.perf_counter() - t_gpu_start
        self.compile_s += t_gpu_total
        _msg = (f"SceneRayMarch: GPU compile_compute MISS done in "
                f"{t_gpu_total*1000:.2f}ms (source len={len(src)})")
        if t_gpu_total > 0.05:
            fld_logger.debug(_msg)
        else:
            fld_logger.render_debug(_msg)

        self._progs[cache_key] = prog
        self._lru.append(cache_key)
        while len(self._lru) > self._max:
            # Never evict the protected program: it stays tracked so destroy_all frees it.
            victim = next((i for i, k in enumerate(self._lru)
                           if self._progs.get(k) is not protected), None)
            if victim is None:
                break
            old = self._lru.pop(victim)
            dead = self._progs.pop(old, None)
            self._hasty.pop(old, None)
            better = self._better.pop(old, None)
            if better is not None:
                better.destroy()
            if dead is not None:
                try:
                    dead.destroy()
                except Exception as e:
                    fld_logger.render_debug(
                        f"SceneRayMarch: evicting cached compute program failed: {e}")
        return prog

    def _take_better(self, key, quick, protected):
        """The program for `key` from now on: the one compiled as usual once that is done, else `quick`."""
        if quick is protected or not self._better[key].ready():
            return quick
        better = self._better.pop(key)
        try:
            better.finish_compute()
        except RuntimeError as e:
            fld_logger.debug(f"ComputeProgramCache: kept the quickly compiled program: {e}")
            return quick
        self._progs[key] = better
        quick.destroy()
        return better

    def is_failed(self, src, key=None):
        """True if this source or structural key previously failed compilation."""
        cache_key = key if key is not None else src
        return cache_key in self._failed

    def discard(self, src, key=None):
        """Forget a source or key (used after its compile raised). Does not destroy."""
        cache_key = key if key is not None else src
        self._failed.pop(cache_key, None)
        self._progs.pop(cache_key, None)
        self._better.pop(cache_key, None)
        self._hasty.pop(cache_key, None)
        if cache_key in self._lru:
            self._lru.remove(cache_key)

    def destroy_all(self):
        """Destroy every cached program. GL context required."""
        for prog in [*self._progs.values(), *self._begun.values(), *self._better.values()]:
            try:
                prog.destroy()
            except Exception as e:
                fld_logger.render_debug(f"ComputeProgramCache.destroy_all failed: {e}")
        self._progs.clear()
        self._begun.clear()
        self._better.clear()
        self._hasty.clear()
        self._lru.clear()
        self._failed.clear()

    def __len__(self):
        return len(self._progs)
