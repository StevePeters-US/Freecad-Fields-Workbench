# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""Listing recordings: what is on disk under `recorder.recordings_dir()`, newest first.

Reads only. The Recordings dialog and scripts share it.
"""
import glob
import json
import os
import re

from freecad.fields.core import fld_logger
from freecad.fields.core.session import recorder

_SHOT_FILE = re.compile(r"note_[0-9]+\.png")


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _read_log(path):
    """(steps, duration_s) of a session.jsonl. Steps are counted as replay counts them
    (`replay.STEP_KINDS`). A line that isn't JSON (a log cut short by a crash) is skipped."""
    from freecad.fields.core.session.replay import STEP_KINDS   # replay imports Qt: not at module load
    steps = 0
    last_t = 0.0
    with open(path, encoding="utf-8") as f:
        for number, raw in enumerate(f, 1):
            raw = raw.strip()
            if not raw:
                continue
            try:
                line = json.loads(raw)
            except ValueError as e:
                fld_logger.debug(f"[Session] {path}:{number} is not JSON, skipped: {e}")
                continue
            if not isinstance(line, dict):
                continue
            if line.get("kind") in STEP_KINDS:
                steps += 1
            t = line.get("t")
            if isinstance(t, (int, float)):
                last_t = max(last_t, float(t))
    return steps, last_t / 1000.0


def _read_notes(folder):
    """[{n, text, screenshot}] from notes/note_<n>.json, by n. `screenshot` is an absolute
    path, or None when the note has none."""
    notes = []
    for path in glob.glob(os.path.join(folder, "notes", "note_*.json")):
        data = _read_json(path)
        shot = data.get("screenshot")
        if shot and not _SHOT_FILE.fullmatch(str(shot)):
            fld_logger.warn(f"[Session] {path}: screenshot name {shot!r} ignored")
            shot = None
        notes.append({
            "n": int(data["n"]),
            "text": str(data.get("text", "")),
            "screenshot": os.path.join(folder, "notes", shot) if shot else None,
        })
    return sorted(notes, key=lambda note: note["n"])


def sketches_dir():
    """Folder for menu sketches saved while not recording: `sketches/` beside `recordings/`."""
    return os.path.join(os.path.dirname(recorder.recordings_dir()), "sketches")


def list_sketches(folder):
    """[{n, path, changes (count)}] of the sketch_<n>.json files in `folder`, by n. A file
    that can't be read is logged and left out."""
    out = []
    for path in glob.glob(os.path.join(folder, "sketch_*.json")):
        name = os.path.basename(path)[len("sketch_"):-len(".json")]
        if not name.isdigit():
            continue
        try:
            changes = len(_read_json(path).get("changes") or [])
        except (OSError, ValueError, AttributeError) as e:
            fld_logger.warn(f"[Session] Sketch {path} could not be read: {e}")
            continue
        out.append({"n": int(name), "path": path, "changes": changes})
    return sorted(out, key=lambda s: s["n"])


def _describe(path):
    folder = os.path.basename(path)
    info = {"folder": folder, "path": path, "created": "", "duration_s": 0.0, "steps": 0,
            "notes": [], "sketches": [], "has_doc": False, "error": None}
    try:
        start = _read_json(os.path.join(path, "start.json"))
        info["created"] = str(start.get("created", ""))
        info["has_doc"] = os.path.exists(os.path.join(path, "start.FCStd"))
        info["steps"], info["duration_s"] = _read_log(os.path.join(path, "session.jsonl"))
        info["notes"] = _read_notes(path)
        info["sketches"] = list_sketches(os.path.join(path, "sketches"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        fld_logger.warn(f"[Session] Recording {path} could not be read: {e}")
        info["error"] = str(e)
    return info


def list_recordings(root=None):
    """Every recording under `root` (default: `recorder.recordings_dir()`), newest first.

    Each is {folder (name), path, created (ISO text), duration_s, steps (lines replay plays:
    `replay.count_steps`), notes [{n, text, screenshot}], sketches (`list_sketches`),
    has_doc, error}.
    A folder whose files can't be read is listed with `error` set to the reason.
    """
    root = root or recorder.recordings_dir()
    if not os.path.isdir(root):
        return []
    paths = [os.path.join(root, name) for name in os.listdir(root)
             if os.path.isdir(os.path.join(root, name))]
    # Folder names are timestamps, so the name sorts like the time.
    paths.sort(key=os.path.basename, reverse=True)
    return [_describe(p) for p in paths]


def latest_report(path):
    """The newest replay_<timestamp>.json in recording folder `path`, or None."""
    reports = sorted(glob.glob(os.path.join(path, "replay_*.json")))
    return reports[-1] if reports else None
