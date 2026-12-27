"""Folder paths and names. The server is the only place that normalizes and compares them.

Clients send real paths as they are. A path with a drive letter ignores letter case, as
Windows does; any other path does not.
"""

from __future__ import annotations

import re
import unicodedata

_DRIVE = re.compile(r"[A-Za-z]:(?:/|$)")


def nfc(value: str) -> str:
    """macOS may hand out decomposed names, which look the same but compare as different."""

    return unicodedata.normalize("NFC", value)


def normalize(path: str) -> str | None:
    """With ``/`` between the elements and none at the end; None when it is not absolute."""

    path = nfc(path).replace("\\", "/")
    if _DRIVE.match(path):
        head = ""
    elif path.startswith("/"):
        head = "//" if path.startswith("//") else "/"  # "//": a Windows network share
    else:
        return None
    return head + "/".join(element for element in path.split("/") if element)


def elements(path: str) -> list[str]:
    """What is compared: never the text, or ``/a/b`` would contain ``/a/bc``."""

    path = path.lower() if _DRIVE.match(path) else path
    return [element for element in path.split("/") if element]


def contains(outer: str, inner: str) -> bool:
    """Is ``inner`` the folder ``outer`` or below it? Both are normalized."""

    wanted = elements(outer)
    return elements(inner)[: len(wanted)] == wanted


def name(path: str | None) -> str | None:
    """The last element of a normalized path; None for the root of a file system."""

    last = (path or "").rpartition("/")[2]
    return None if not last or _DRIVE.match(last) else last


def is_named(path: str | None, wanted: str) -> bool:
    """Is ``wanted`` the name of the folder at this path?"""

    found = name(path)
    if path is None or found is None:
        return False
    return found.lower() == wanted.lower() if _DRIVE.match(path) else found == wanted
