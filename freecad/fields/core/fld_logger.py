# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Fields' logger: the only code that writes to FreeCAD's console and to Fields.log.

It imports
stdlib and FreeCAD only, FreeCAD optionally, and it never raises: its own failures go to
`sys.__stderr__` as `[fld_logger] ...`.
"""
import os
import sys
import threading
import time
import traceback

try:
    import FreeCAD
except ImportError:
    FreeCAD = None

_PARAM_PATH = "User parameter:BaseApp/Preferences/fields"  # == fld_prefs.PREFS_PATH; pinned by test_prefs_path

# debug() is gated by a master switch and a per-category switch. A busy category defaults
# off. An unknown category counts as on, so a typo shows rather than hides.
DEBUG_CATEGORIES = ("general", "render", "cage", "sdf", "tools", "input", "keys")
_DEBUG_CATEGORY_DEFAULTS = {
    "general": True,
    "render": False,   # very verbose
    "cage": True,
    "sdf": True,
    "tools": True,
    "input": True,
    "keys": False,     # one line per key press
}

_LOG_MAX_BYTES = 10 * 1024 * 1024
_LOG_BACKUPS = 3
_THROTTLE_TIMES_MAX = 1024  # the throttle table is cleared past this many keys

_CONSOLE_CALLS = {"LOG": "PrintLog", "INFO": "PrintMessage", "DEBUG": "PrintMessage",
                  "WARN": "PrintWarning", "ERROR": "PrintError"}

_listeners = []            # fn(level, text), called after every WARN and ERROR
_throttle_times = {}       # key -> time.monotonic() of the last emitted line
_file_lock = threading.Lock()
_debug_master = None       # cached EnableDebugLog (None = not loaded yet)
_debug_cats = None         # cached {category: bool}
_crash_log_enabled = None  # cached EnableCrashLog (None = not loaded yet)


def _raw_stderr(text):
    """Write text to the process's stderr; the one place a bare pass is allowed."""
    try:
        if sys.__stderr__ is not None:
            sys.__stderr__.write(text)
    except Exception:
        pass  # Allowed: no stderr (pythonw on Windows) leaves nowhere to report


def _report(text):
    """Report the logger's own failure."""
    _raw_stderr(f"[fld_logger] {text}\n")


def _get_bool(key, default):
    if FreeCAD is None:
        return default
    try:
        return bool(FreeCAD.ParamGet(_PARAM_PATH).GetBool(key, default))
    except Exception as exc:
        _report(f"reading {key} failed: {exc}")
        return default


def _set_bool(key, val):
    if FreeCAD is None:
        return
    try:
        FreeCAD.ParamGet(_PARAM_PATH).SetBool(key, bool(val))
    except Exception as exc:
        _report(f"writing {key} failed: {exc}")


def _ensure_cache():
    if _debug_master is None or _debug_cats is None:
        refresh_settings()


def refresh_settings():
    """Re-read every switch into the cache. The Settings dialog calls it on OK."""
    global _debug_master, _debug_cats, _crash_log_enabled
    _debug_master = get_enable_debug_log()
    _debug_cats = {cat: get_debug_category(cat) for cat in DEBUG_CATEGORIES}
    _crash_log_enabled = get_enable_crash_log()


def get_enable_debug_log():
    """Master switch for debug() and debug_throttled(); default False."""
    return _get_bool("EnableDebugLog", False)


def set_enable_debug_log(val):
    global _debug_master
    _set_bool("EnableDebugLog", val)
    _ensure_cache()
    _debug_master = bool(val)


def get_enable_crash_log():
    """Write every level to the log file; ERROR is written regardless. Default True."""
    return _get_bool("EnableCrashLog", True)


def set_enable_crash_log(val):
    global _crash_log_enabled
    _set_bool("EnableCrashLog", val)
    _ensure_cache()
    _crash_log_enabled = bool(val)


def get_debug_category(cat):
    return _get_bool(f"DebugCat_{cat}", _DEBUG_CATEGORY_DEFAULTS.get(cat, True))


def set_debug_category(cat, val):
    _set_bool(f"DebugCat_{cat}", val)
    _ensure_cache()
    _debug_cats[cat] = bool(val)


def is_debug_enabled(category="general"):
    """True while the master switch and `category` are both on. Cached: no ParamGet."""
    _ensure_cache()
    return bool(_debug_master) and bool(_debug_cats.get(category, True))


def get_log_path():
    """<UserAppData>/Fields.log, or ~/Fields.log when UserAppData can't be read."""
    try:
        return os.path.join(FreeCAD.ConfigGet("UserAppData"), "Fields.log")
    except Exception:
        return os.path.expanduser("~/Fields.log")


def _rotate_if_full(path):
    """Past _LOG_MAX_BYTES: path -> path.1 -> ... -> path.<_LOG_BACKUPS>; the oldest drops."""
    if not os.path.exists(path) or os.path.getsize(path) < _LOG_MAX_BYTES:
        return
    for i in range(_LOG_BACKUPS - 1, 0, -1):
        if os.path.exists(f"{path}.{i}"):
            os.replace(f"{path}.{i}", f"{path}.{i + 1}")
    os.replace(path, f"{path}.1")


def _console(level, lines, tag):
    for line in lines:
        text = f"{tag}{line}\n"
        try:
            if FreeCAD is None:
                _raw_stderr(text)
            else:
                getattr(FreeCAD.Console, _CONSOLE_CALLS[level])(text)
        except Exception as exc:
            _report(f"console write failed: {exc}")


def _write_file(level, lines):
    global _crash_log_enabled
    if FreeCAD is None:
        return
    if _crash_log_enabled is None:
        _crash_log_enabled = get_enable_crash_log()
    if not (_crash_log_enabled or level == "ERROR"):
        return
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        path = get_log_path()
        with _file_lock:
            folder = os.path.dirname(path)
            if folder:
                os.makedirs(folder, exist_ok=True)
            _rotate_if_full(path)
            with open(path, "a", encoding="utf-8") as f:
                for line in lines:
                    f.write(f"{stamp} [{level}] {line}\n")
    except Exception as exc:
        _report(f"log file write failed: {exc}")


def _emit(level, msg, tag=""):
    """Console, then the file, then the listeners (WARN and ERROR). Never raises."""
    try:
        text = str(msg)
        lines = text.splitlines() or [""]
        _console(level, lines, tag)
        _write_file(level, lines)
        if level in ("WARN", "ERROR"):
            for fn in list(_listeners):
                try:
                    fn(level, text)
                except Exception as exc:
                    _report(f"listener failed: {exc}")
    except Exception as exc:
        _report(f"emit failed: {exc}")


def log(msg):
    """Console.PrintLog: hidden unless the Report view shows Log messages."""
    _emit("LOG", msg)


def info(msg):
    _emit("INFO", msg)


def debug(msg, category="general"):
    """Printed only while debug logging and `category` are both on."""
    if not is_debug_enabled(category):
        return
    _emit("DEBUG", msg, f"[DEBUG:{category}] ")


def debug_throttled(key, msg, interval=0.5, category="general"):
    """As debug(), at most once per `interval` seconds for each `key`."""
    if not is_debug_enabled(category):
        return
    now = time.monotonic()
    if now - _throttle_times.get(key, float("-inf")) < interval:
        return
    if len(_throttle_times) > _THROTTLE_TIMES_MAX:
        _throttle_times.clear()
    _throttle_times[key] = now
    _emit("DEBUG", msg, f"[DEBUG:{category}] ")


def warn(msg):
    _emit("WARN", msg)


def error(msg):
    """Always written to the log file."""
    _emit("ERROR", msg)


def exception(header=""):
    """error() with the current traceback appended."""
    _emit("ERROR", f"{header}\n{traceback.format_exc()}")


def add_listener(fn):
    """Call fn(level, text) once per WARN or ERROR message, after it is printed.

    Adding the same fn twice keeps one entry. Pair with remove_listener.
    """
    if fn not in _listeners:
        _listeners.append(fn)


def remove_listener(fn):
    """Stop calling fn. Removing one never added is not an error."""
    if fn in _listeners:
        _listeners.remove(fn)


def render_debug(msg):
    """debug() in the verbose, default-off 'render' category."""
    debug(msg, category="render")


def render_debug_throttled(key, msg, interval=0.5):
    """debug_throttled() in the 'render' category."""
    debug_throttled(key, msg, interval=interval, category="render")
