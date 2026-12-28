# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""
Fields session recording commands, for bug reports. Sketch Tool Menu is experimental.

Record Session starts and stops a recording of what the user does in Fields
(core/session/recorder.py). The status bar shows a red "Recording" label while one is open.
"""

import FreeCADGui
from PySide import QtGui, QtWidgets

from freecad.fields.core import fld_logger
from freecad.fields.core.fld_experimental import experimental_command
from freecad.fields.core.session import recorder
from freecad.fields.ui_helpers import show_reason

COMMAND_NAME = 'Fields_SessionRecord'

_label = None  # the status-bar "Recording" label while one is shown


def _action_class():
    """QAction lives in QtGui under Qt6 and QtWidgets under Qt5."""
    return getattr(QtGui, "QAction", None) or QtWidgets.QAction


_icons = {}     # action -> (its own icon, the same in grey)


def _show_icon(action, recording):
    """The button in color while recording, in grey when not, frame included."""
    if action not in _icons:
        own = action.icon()
        image = own.pixmap(64, 64).toImage().convertToFormat(QtGui.QImage.Format_ARGB32)
        grey = image.convertToFormat(QtGui.QImage.Format_Grayscale8).convertToFormat(
            QtGui.QImage.Format_ARGB32_Premultiplied)
        painter = QtGui.QPainter(grey)      # grey has no transparency: cut it to the icon's shape
        painter.setCompositionMode(QtGui.QPainter.CompositionMode_DestinationIn)
        painter.drawImage(0, 0, image)
        painter.end()
        _icons[action] = (own, QtGui.QIcon(QtGui.QPixmap.fromImage(grey)))
    action.setIcon(_icons[action][0 if recording else 1])


def _sync_ui(saved_folder=None):
    """Make the toolbar/menu buttons and the status bar show the recorder's state.

    Args:
        saved_folder: set when a recording was just stopped; shown in the status bar.
    """
    global _label
    mw = FreeCADGui.getMainWindow()
    if mw is None:
        return
    recording = recorder.is_recording()

    actions = mw.findChildren(_action_class(), COMMAND_NAME)
    if not actions:
        fld_logger.debug("[Session] no Record Session button found; the status label still shows state")
    for action in actions:
        blocked = action.blockSignals(True)
        action.setChecked(recording)
        action.blockSignals(blocked)
        _show_icon(action, recording)

    bar = mw.statusBar()
    if recording:
        if _label is None:
            _label = QtWidgets.QLabel("● Recording")
            _label.setStyleSheet("color: #dc2626; font-weight: bold;")
            bar.addPermanentWidget(_label)
    else:
        if _label is not None:
            bar.removeWidget(_label)
            _label.deleteLater()
            _label = None
        if saved_folder:
            bar.showMessage(f"Recording saved: {saved_folder}", 8000)


def set_recording(on):
    """Start or stop recording, and show it in the window. Returns the recording's folder: the
    open one, or the one just closed; None when none was started or open."""
    if on:
        folder = recorder.start()
        _sync_ui()
    else:
        folder = recorder.stop()
        _sync_ui(saved_folder=folder)
    return folder


class CommandFldSessionRecord:
    def GetResources(self):
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
        return {
            'Pixmap':   'Fields_SessionRecord',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Record Session'),
            'ToolTip':  rich_tooltip("Fields", QT_TRANSLATE_NOOP(
                "Fields",
                "Records what you do in Fields and a copy of your document, for a bug report.\n"
                "Press it, repeat the problem, then press it again to stop.\n"
                "To send it: Recordings… → Open Folder, zip that folder and attach it to an issue.\n"
                "Issues: github.com/StevePeters-US/Freecad-Fields-Workbench/issues\n"
                "Nothing leaves this computer until you attach it.")),
            # Checkable so the button shows pressed while recording (_sync_ui sets the state).
            # FreeCAD reads the value as the state the button starts in.
            'Checkable': recorder.is_recording(),
            # Usable in the middle of a tool (FreeCAD disables other commands while a task
            # panel is open). A recording started mid-tool has the tool's preview in its start copy.
            'CmdType':  'ForEdit',
        }

    def IsActive(self):
        return True

    def Activated(self, checked=None):
        # The recorder, not the button's own toggle, decides what happens.
        set_recording(not recorder.is_recording())


NOTE_COMMAND_NAME = 'Fields_SessionNote'


class CommandFldSessionNote:
    def GetResources(self):
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
        return {
            'Pixmap':   'Fields_SessionNote',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Add Note'),
            'Accel':    'F9',
            'ToolTip':  rich_tooltip("Fields", QT_TRANSLATE_NOOP(
                "Fields",
                "Saves a typed note and a screenshot into the recording, open menu included.\n"
                "Needs a recording: press Record Session first.")),
            # FreeCAD disables every other command while a task panel is open, and every
            # Fields tool has one: without this, F9 is dead in the middle of a tool.
            'CmdType':  'ForEdit',
        }

    def IsActive(self):
        return True

    def Activated(self, checked=None):
        # While recording, the hotkey filter takes F9 first; this serves the menu click and
        # F9 when not recording. Every outcome is visible: the box opens, or a message says why not.
        if recorder.is_recording():
            from freecad.fields.core.session import notes   # heavy imports: not at workbench load
            if not notes.begin_note():
                show_reason("A note is already open." if notes.is_note_open()
                            else "Note not started: see the Report view.")
            return
        show_reason("Not recording. Press Record Session first.")


RECORDINGS_COMMAND_NAME = 'Fields_SessionRecordings'


class CommandFldSessionRecordings:
    def GetResources(self):
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
        return {
            'Pixmap':   'Fields_SessionRecordings',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Recordings…'),
            'ToolTip':  rich_tooltip("Fields", QT_TRANSLATE_NOOP(
                "Fields",
                "Lists the saved recordings and their notes.\n"
                "Replays one in a new document and reports where it differs.")),
            # Usable in the middle of a tool, like the other Session commands.
            'CmdType':  'ForEdit',
        }

    def IsActive(self):
        return True

    def Activated(self, checked=None):
        from freecad.fields.core.gui import recordings_dialog   # not at workbench load
        recordings_dialog.show_dialog(FreeCADGui.getMainWindow())


SKETCH_COMMAND_NAME = 'Fields_SessionSketchMenu'


class CommandFldSessionSketchMenu:
    def GetResources(self):
        from freecad.fields.ui_helpers import QT_TRANSLATE_NOOP, rich_tooltip
        return {
            'Pixmap':   'Fields_SessionSketchMenu',
            'MenuText': QT_TRANSLATE_NOOP("Fields", 'Sketch Tool Menu…'),
            'ToolTip':  rich_tooltip("Fields", QT_TRANSLATE_NOOP(
                "Fields",
                "Edits a copy of the last Fields menu shown, with a live pie preview.\n"
                "Saves the menu you wish for and its list of changes.")),
            # The menu to sketch is a tool's: the command must work while that tool runs.
            'CmdType':  'ForEdit',
        }

    def IsActive(self):
        return True

    def Activated(self, checked=None):
        from freecad.fields.core.gui import menu_sketch_dialog   # not at workbench load
        menu_sketch_dialog.show_dialog(FreeCADGui.getMainWindow())


FreeCADGui.addCommand(COMMAND_NAME, CommandFldSessionRecord())
FreeCADGui.addCommand(NOTE_COMMAND_NAME, CommandFldSessionNote())
FreeCADGui.addCommand(RECORDINGS_COMMAND_NAME, CommandFldSessionRecordings())
FreeCADGui.addCommand(SKETCH_COMMAND_NAME,
                      experimental_command(SKETCH_COMMAND_NAME, CommandFldSessionSketchMenu()))
