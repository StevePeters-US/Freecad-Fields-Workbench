# SPDX-License-Identifier: CC-BY-NC-SA-4.0
"""freecad.fields.core.document_paths

What a document may name on disk. A document can come from anyone, so a path or a file name
stored in it is untrusted: opening a network path on Windows sends the user's login to that
computer, and a file name with a folder in it reaches outside the document's own files.
"""
from freecad.fields.core import fld_logger

_REPORTED = set()       # refused paths already logged, so a rebuild doesn't log them again


def _share(path):
    r"""("host", "share") of a network path (`\\host\share\...` or `//host/share/...`), else None."""
    p = str(path).strip().replace("\\", "/")
    if p.startswith("/??/"):        # Windows' own long form of a path, which may name a network one
        p = "/" + p
    if not p.startswith("//"):
        return None
    return tuple((p.lstrip("/").lower().split("/") + ["", ""])[:2])


def may_open(path, doc=None) -> bool:
    """Whether the `path` stored in `doc` may be opened: any path on this computer, and a
    network one only on the share `doc` itself was opened from. A refusal is logged once."""
    share = _share(path)
    if share is None or share == _share(getattr(doc, "FileName", "") or ""):
        return True
    if path not in _REPORTED:
        _REPORTED.add(path)
        fld_logger.warn(f"'{path}' is on the network, and Fields doesn't open network files a "
                        "document names. Copy the file next to the document and choose it again.")
    return False


def is_file_key(key) -> bool:
    """Whether `key` is a plain name to build a file name from: no folder, drive or stream."""
    return (isinstance(key, str) and bool(key.strip(". "))
            and not any(c in '/\\:*?"<>|' or ord(c) < 32 for c in key))
