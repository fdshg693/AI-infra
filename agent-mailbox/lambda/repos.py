"""Repository names. The server is the only place that normalizes them.

Clients send the ``origin`` URL as it is (without credentials), so the CLI and the
hooks cannot disagree about ``https`` / ``ssh`` / ``.git`` / letter case.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

_SCP = re.compile(r"(?:[^@/\s]+@)?([^:/\s@]{2,}):(?!//)(.+)")
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")
_SEGMENT = re.compile(r"[\w.~+-]+")
_HOST_ALIASES = {"ssh.github.com": "github.com", "www.github.com": "github.com"}
_SCHEMES = ("https", "http", "ssh", "git", "git+ssh")


def normalize(value: str) -> str | None:
    """``host/owner/name`` in lower case; None when it does not name a remote repository.

    ``owner/name`` means github.com. Local paths and ``file:`` URLs give None.
    """

    value = value.strip()
    if "://" in value:
        try:
            parts = urlsplit(value)
            host = parts.hostname or ""
        except ValueError:
            return None
        if parts.scheme.lower() not in _SCHEMES:
            return None
        path = parts.path
    elif match := _SCP.fullmatch(value):
        host, path = match.groups()
    else:
        first, _, path = value.partition("/")
        if not first or first.startswith((".", "~")) or "\\" in value:
            return None
        if "." in first:
            host = first
        elif path and "/" not in path.strip("/"):
            host, path = "github.com", value  # GitHub owners cannot contain a dot
        else:
            return None

    host = host.lower()
    host = _HOST_ALIASES.get(host, host)
    path = path.strip("/")
    path = path.removesuffix(".git").rstrip("/").lower()
    segments = path.split("/")
    if not _HOST.fullmatch(host) or any(
        not _SEGMENT.fullmatch(segment) or segment in (".", "..") for segment in segments
    ):
        return None
    return f"{host}/{path}"
