"""Which user is at the other end of a local (Unix) socket.

The kernel recorded it when the connection was made, so the peer cannot claim
to be someone else. A socket's file mode says who may connect; this says who
did. It is a second check beside a link's key, never instead of it. Whatever
cannot be answered is a refusal: another kind of socket, a peer already gone,
a system without the question (Windows).
"""
from __future__ import annotations

import os
import socket
import struct
import sys
from typing import Tuple

# <sys/un.h>, <sys/ucred.h> on macOS: struct xucred {version, uid, ngroups, groups[16]}. Python names neither.
_SOL_LOCAL, _LOCAL_PEERCRED, _XUCRED_VERSION = 0, 1, 0
_XUCRED = struct.Struct("@IIh2x16I")
# <sys/socket.h> on Linux: struct ucred {pid, uid, gid}.
_SO_PEERCRED = getattr(socket, "SO_PEERCRED", 17)
_UCRED = struct.Struct("@iII")


class PeerRefused(PermissionError):
    """The other end is not this user, or the system does not say who it is."""


def _ask(sock: socket.socket, level: int, option: int, layout: struct.Struct) -> Tuple[int, ...]:
    if sock.family != getattr(socket, "AF_UNIX", None):
        raise PeerRefused("not a local socket")
    try:
        return layout.unpack(sock.getsockopt(level, option, layout.size))
    except (OSError, struct.error) as exc:
        raise PeerRefused(f"the system does not say who is connected ({exc})") from exc


def peer_uid(sock: socket.socket) -> int:
    """The user at the other end of *sock*; PeerRefused when that is not known."""
    if sys.platform == "darwin":
        version, uid, *_ = _ask(sock, _SOL_LOCAL, _LOCAL_PEERCRED, _XUCRED)
        if version != _XUCRED_VERSION:
            raise PeerRefused(f"xucred version {version}")
        return uid
    if sys.platform.startswith("linux"):
        return _ask(sock, socket.SOL_SOCKET, _SO_PEERCRED, _UCRED)[1]
    raise PeerRefused(f"no peer check on {sys.platform}")


def require_same_user(sock: socket.socket) -> None:
    """PeerRefused unless the other end is run by the user this process is."""
    uid = peer_uid(sock)
    if uid != os.getuid():
        raise PeerRefused(f"connected by user {uid}, not {os.getuid()}")
