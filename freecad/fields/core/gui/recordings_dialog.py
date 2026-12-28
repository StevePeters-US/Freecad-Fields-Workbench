# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""The Recordings dialog: the saved recordings, their notes, and Replay.

Non-modal, one instance (`show_dialog`). Replay hands the work to
`core/session/replay.py` and shows its result when `on_done` fires.
"""
import html
import os
import shutil

from PySide import QtCore, QtGui, QtWidgets

from freecad.fields.core import fld_logger
from freecad.fields.core.session import recordings
from freecad.fields.ui_helpers import (
    QT_TRANSLATE_NOOP, rich_tooltip, set_param_key, show_question_dialog)

translate = QtWidgets.QApplication.translate

_instance = None
# A sketch row's file, or the Sketches row's folder (Open Folder opens it).
_PATH_ROLE = QtCore.Qt.UserRole + 1


def _replay():
    """The replay module, imported when first used (it is not needed to list recordings)."""
    from freecad.fields.core.session import replay
    return replay


def _plain(text):
    """`text` as a tooltip that shows it as it is: Qt would render HTML in a recording made by
    someone else, and load the pictures it names."""
    return f"<qt>{html.escape(text)}</qt>" if "<" in text else text


def format_duration(seconds):
    """'m:ss' for a length in seconds."""
    total = int(round(seconds))
    return f"{total // 60}:{total % 60:02d}"


def report_text(report):
    """The one-line result shown after a replay, from the report dict."""
    div = report.get("divergence")
    result = report.get("result")
    if result == "divergence" and div:
        return translate(
            "RecordingsDialog", "Diverged at step {seq} ({kind}): expected {expected}, found {found}"
        ).format(seq=div.get("seq"), kind=div.get("kind"),
                 expected=div.get("expected"), found=div.get("found"))
    if result == "note":
        return translate("RecordingsDialog", "Stopped at note {n}").format(n=report.get("until_note"))
    if result == "stopped":
        return translate("RecordingsDialog", "Replay stopped")
    if result == "error":
        return translate("RecordingsDialog", "Replay failed: {detail}").format(
            detail=(div or {}).get("detail", "see the Report view"))
    return translate("RecordingsDialog", "Replay finished: no divergence")


class RecordingsDialog(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(translate("RecordingsDialog", "Recordings"))
        self.setObjectName("fldRecordingsDialog")
        self.resize(640, 420)
        self._records = []
        self._stop_ns = [None]        # note number per stop-at combo index (None = no stop)

        self._tree = QtWidgets.QTreeWidget()
        self._tree.setColumnCount(4)
        self._tree.setHeaderLabels([
            translate("RecordingsDialog", "Recording"), translate("RecordingsDialog", "Length"),
            translate("RecordingsDialog", "Steps"), translate("RecordingsDialog", "Notes")])
        self._tree.currentItemChanged.connect(self._on_selection)

        self._stop_at = QtWidgets.QComboBox()
        set_param_key(self._stop_at, "recordings_stop_at")
        self._stop_at.setToolTip(rich_tooltip("RecordingsDialog", QT_TRANSLATE_NOOP(
            "RecordingsDialog",
            "Stops the replay before the chosen note.\nNone plays to the end.")))

        self._replay_btn = self._button(
            translate("RecordingsDialog", "Replay"), "recordings_replay", self._on_replay,
            QT_TRANSLATE_NOOP("RecordingsDialog", "Replays the selected recording in a new document.\n"
                              "Stops at the first difference from what was recorded."))
        self._delete_btn = self._button(
            translate("RecordingsDialog", "Delete"), "recordings_delete", self._on_delete,
            QT_TRANSLATE_NOOP("RecordingsDialog", "Deletes the selected recording's folder."))
        self._folder_btn = self._button(
            translate("RecordingsDialog", "Open Folder"), "recordings_open_folder", self._on_open_folder,
            QT_TRANSLATE_NOOP("RecordingsDialog", "Opens the selected recording's folder."))
        self._report_btn = self._button(
            translate("RecordingsDialog", "Open Report"), "recordings_open_report", self._on_open_report,
            QT_TRANSLATE_NOOP("RecordingsDialog", "Opens the newest replay report of the selected recording."))
        self._close_btn = self._button(
            translate("RecordingsDialog", "Close"), "recordings_close", self.close,
            QT_TRANSLATE_NOOP("RecordingsDialog", "Closes this window."))

        self._result = QtWidgets.QLabel("")
        self._result.setWordWrap(True)
        self._result.setTextFormat(QtCore.Qt.PlainText)     # it shows text from the recording

        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel(translate("RecordingsDialog", "Stop at note")))
        row.addWidget(self._stop_at)
        row.addWidget(self._replay_btn)
        row.addStretch()
        row.addWidget(self._delete_btn)
        row.addWidget(self._folder_btn)
        row.addWidget(self._report_btn)
        row.addWidget(self._close_btn)

        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(self._tree)
        layout.addLayout(row)
        layout.addWidget(self._result)

        self.refresh()

    def _button(self, text, key, slot, tooltip):
        button = QtWidgets.QPushButton(text)
        set_param_key(button, key)
        button.setToolTip(rich_tooltip("RecordingsDialog", tooltip))
        button.clicked.connect(slot)
        return button

    # -- list ------------------------------------------------------------------------

    def refresh(self):
        """Re-read the recordings folder and rebuild the tree."""
        self._records = recordings.list_recordings()
        self._tree.clear()
        for index, rec in enumerate(self._records):
            self._tree.addTopLevelItem(self._recording_item(index, rec))
        standalone = self._standalone_sketches_item()
        if standalone is not None:
            self._tree.addTopLevelItem(standalone)
        self._fill_stop_at(None)
        self._update_buttons()

    def _recording_item(self, index, rec):
        if rec["error"]:
            item = QtWidgets.QTreeWidgetItem([rec["folder"], "", "", ""])
            item.setToolTip(0, _plain(rec["error"]))
            item.setData(0, QtCore.Qt.UserRole, index)
            return item
        item = QtWidgets.QTreeWidgetItem([
            rec["created"].replace("T", " ") or rec["folder"],
            format_duration(rec["duration_s"]), str(rec["steps"]), str(len(rec["notes"]))])
        item.setToolTip(0, _plain(rec["path"]))
        item.setData(0, QtCore.Qt.UserRole, index)
        for note in rec["notes"]:
            first_line = note["text"].splitlines()[0] if note["text"].strip() else ""
            child = QtWidgets.QTreeWidgetItem([f"{note['n']}: {first_line}", "", "", ""])
            child.setToolTip(0, _plain(note["screenshot"] or ""))
            child.setData(0, QtCore.Qt.UserRole, index)
            item.addChild(child)
        for sketch in rec.get("sketches", []):
            item.addChild(self._sketch_item(sketch, index))
        return item

    def _sketch_item(self, sketch, index):
        """A "Sketch n: k changes" row; Open Folder on it opens the file."""
        text = (translate("RecordingsDialog", "Sketch {n}: {k} change") if sketch["changes"] == 1
                else translate("RecordingsDialog", "Sketch {n}: {k} changes"))
        child = QtWidgets.QTreeWidgetItem([text.format(
            n=sketch["n"], k=sketch["changes"]), "", "", ""])
        child.setToolTip(0, _plain(sketch["path"]))
        child.setData(0, QtCore.Qt.UserRole, index)
        child.setData(0, _PATH_ROLE, sketch["path"])
        return child

    def _standalone_sketches_item(self):
        """The "Sketches" top row for sketches saved while not recording, or None when none."""
        folder = recordings.sketches_dir()
        sketches = recordings.list_sketches(folder)
        if not sketches:
            return None
        item = QtWidgets.QTreeWidgetItem([translate("RecordingsDialog", "Sketches"), "", "", ""])
        item.setToolTip(0, folder)
        item.setData(0, _PATH_ROLE, folder)
        for sketch in sketches:
            item.addChild(self._sketch_item(sketch, None))
        return item

    def _selected_path(self):
        """What Open Folder opens: a sketch row's file, the Sketches row's folder, else the
        selected recording's folder; None when nothing is selected."""
        item = self._tree.currentItem()
        path = item.data(0, _PATH_ROLE) if item is not None else None
        if path:
            return path
        rec = self._selected()
        return rec["path"] if rec is not None else None

    def _selected(self):
        """The selected recording's dict (a note row counts as its recording), or None."""
        item = self._tree.currentItem()
        if item is None:
            return None
        index = item.data(0, QtCore.Qt.UserRole)
        if index is None or not 0 <= index < len(self._records):
            return None
        return self._records[index]

    def _fill_stop_at(self, rec):
        self._stop_at.clear()
        self._stop_ns = [None]
        self._stop_at.addItem(translate("RecordingsDialog", "None"))
        for note in (rec["notes"] if rec else []):
            self._stop_ns.append(note["n"])
            text = note["text"].strip()
            first_line = text.splitlines()[0][:30] if text else ""
            self._stop_at.addItem(f"{note['n']}: {first_line}")

    def _on_selection(self, *_):
        self._fill_stop_at(self._selected())
        self._update_buttons()

    def _update_buttons(self):
        rec = self._selected()
        running = self._replay_running()
        readable = rec is not None and not rec["error"]
        self._replay_btn.setEnabled(readable and not running)
        self._delete_btn.setEnabled(rec is not None and not running)
        self._folder_btn.setEnabled(self._selected_path() is not None)
        self._report_btn.setEnabled(rec is not None and recordings.latest_report(rec["path"]) is not None)
        self._stop_at.setEnabled(readable)

    def _replay_running(self):
        try:
            return bool(_replay().is_running())
        except Exception as e:
            fld_logger.error(f"[Session] replay state unavailable: {e}")
            return False

    # -- buttons ---------------------------------------------------------------------

    def _on_replay(self, *_):
        rec = self._selected()
        if rec is None or rec["error"]:
            return
        until = self._stop_ns[self._stop_at.currentIndex()] if self._stop_at.currentIndex() >= 0 else None
        path = rec["path"]
        self._result.setText(translate("RecordingsDialog", "Replaying…"))
        try:
            started = _replay().start(path, until, lambda report: self._on_done(path, report))
        except Exception as e:
            fld_logger.error(f"[Session] replay did not start: {e}")
            started = False
        if not started:
            self._result.setText(translate("RecordingsDialog", "Replay did not start: see the Report view."))
        self._update_buttons()

    def _on_done(self, path, report):
        try:
            self._result.setText(report_text(report))
            self._update_buttons()
        except Exception as e:
            fld_logger.error(f"[Session] replay result not shown: {e}")

    def _on_delete(self, *_):
        rec = self._selected()
        if rec is None:
            return
        if not show_question_dialog(
                self, translate("RecordingsDialog", "Delete recording"),
                translate("RecordingsDialog", "Delete this recording and its notes? This cannot be undone.")):
            return
        try:
            shutil.rmtree(rec["path"])
        except OSError as e:
            fld_logger.error(f"[Session] could not delete {rec['path']}: {e}")
            self._result.setText(translate("RecordingsDialog", "Could not delete the recording: see the Report view."))
        self.refresh()

    def _on_open_folder(self, *_):
        path = self._selected_path()
        if path is not None:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))

    def _on_open_report(self, *_):
        rec = self._selected()
        report = recordings.latest_report(rec["path"]) if rec is not None else None
        if report is not None:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(report))

    def showEvent(self, event):
        self.refresh()
        super().showEvent(event)


def show_dialog(parent=None):
    """Open the Recordings dialog, or bring the open one to the front."""
    global _instance
    if _instance is None:
        _instance = RecordingsDialog(parent)
    _instance.show()
    _instance.raise_()
    _instance.activateWindow()
    return _instance
