# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""About Fields: its version, the graphics card FreeCAD runs on, and where to get help.

Copy puts the versions and the card on the clipboard for a bug report: nothing personal.
"""
import os
import platform
import xml.etree.ElementTree as ET

import FreeCAD
from PySide import QtGui, QtWidgets

from freecad.fields import ADDON_DIR, ICONS_DIR
from freecad.fields.core import fld_logger
from freecad.fields.core.gl.offscreen import graphics_card, unused_card

translate = QtWidgets.QApplication.translate

REPOSITORY = "https://github.com/StevePeters-US/Freecad-Fields-Workbench"
LINKS = (
    ("User guide", REPOSITORY + "/blob/main/docs/USER_GUIDE.md"),
    ("Report a problem", REPOSITORY + "/issues"),
    ("Support on Patreon", "https://www.patreon.com/cw/AttackPotato"),
)


def version():
    """The version in package.xml, or "unknown"."""
    try:
        root = ET.parse(os.path.join(ADDON_DIR, "package.xml")).getroot()
    except (OSError, ET.ParseError) as e:
        fld_logger.warn(f"About Fields: package.xml not read: {e}")
        return "unknown"
    return root.findtext("{*}version") or "unknown"


def facts():
    """[(name, value)] of what the dialog shows and Copy copies."""
    card, opengl = graphics_card()
    unknown = translate("AboutFields", "unknown")
    return [
        (translate("AboutFields", "Fields"), version()),
        (translate("AboutFields", "FreeCAD"), ".".join(FreeCAD.Version()[:3])),
        (translate("AboutFields", "Graphics card"), card or unknown),
        (translate("AboutFields", "OpenGL"), opengl or unknown),
        (translate("AboutFields", "System"), f"{platform.system()} {platform.release()}"),
    ], unused_card(card)


class AboutDialog(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("aboutFields")
        self.setWindowTitle(translate("AboutFields", "About Fields"))
        self._facts, spare = facts()

        outer = QtWidgets.QVBoxLayout(self)
        head = QtWidgets.QHBoxLayout()
        icon = QtWidgets.QLabel()
        icon.setPixmap(QtGui.QIcon(os.path.join(ICONS_DIR, "Fields_Workbench.svg")).pixmap(64, 64))
        head.addWidget(icon)
        title = QtWidgets.QLabel("<h2>Fields</h2>" + translate(
            "AboutFields", "Implicit modeling with signed distance fields") + "<br>© Steve Peters, CC BY-NC-SA 4.0")
        head.addWidget(title, 1)
        outer.addLayout(head)

        form = QtWidgets.QFormLayout()
        for name, value in self._facts:
            form.addRow(name + ":", QtWidgets.QLabel(value))
        outer.addLayout(form)

        self.note = ""
        if spare:
            self.note = translate(
                "AboutFields", "This computer also has an {} graphics card, which is faster on large models. "
                "To use it, right-click FreeCAD in the applications menu and choose to run it with that card."
            ).format(spare)
            note = QtWidgets.QLabel(self.note)
            note.setWordWrap(True)
            outer.addWidget(note)

        links = QtWidgets.QLabel(" · ".join(
            f'<a href="{url}">{translate("AboutFields", text)}</a>' for text, url in LINKS))
        links.setOpenExternalLinks(True)
        outer.addWidget(links)

        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        copy = buttons.addButton(translate("AboutFields", "Copy"), QtWidgets.QDialogButtonBox.ActionRole)
        copy.setObjectName("aboutFieldsCopy")
        copy.setToolTip(translate("AboutFields", "Copies the versions and the graphics card, for a bug report."))
        copy.clicked.connect(self.copy)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

    def copy(self):
        QtWidgets.QApplication.clipboard().setText("\n".join(f"{n}: {v}" for n, v in self._facts))
