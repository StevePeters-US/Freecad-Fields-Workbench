# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.objects.doc_save

Tells a real save from a copy save. `Document.saveCopy` (used by the session recorder to keep
a start state) fires the same `slotStartSaveDocument` as Save and Save As, but leaves
`doc.FileName` pointing at the real file. Save observers must not treat it as a save of the
live document: they would mark unsaved data clean or rewrite the live document.
"""
import os


def _norm(path):
    return os.path.normcase(os.path.abspath(path))


def is_copy_save(doc, filename):
    """Whether a save of `doc` to `filename` is a copy (Document.saveCopy): the
    destination is not the document's own file. Paths compared normalised
    (os.path.normcase(os.path.abspath(...))). An unsaved document (no FileName)
    saved anywhere is a copy."""
    own = getattr(doc, "FileName", "") or ""
    if not own:
        return True
    return _norm(own) != _norm(filename)
