"""Who is at the other end of a local socket, by the kernel's word and not the peer's."""
from __future__ import annotations

import os
import socket
import struct
import sys

import pytest

from backend.core import socket_peer as sp

here = pytest.mark.skipif(not (sys.platform == "darwin" or sys.platform.startswith("linux")),
                          reason="no peer check on this system")


class Told:
    """A socket whose kernel answers *raw*."""
    family = getattr(socket, "AF_UNIX", 1)

    def __init__(self, raw):
        self.raw, self.asked = raw, None

    def getsockopt(self, *asked):
        self.asked = asked
        if isinstance(self.raw, Exception):
            raise self.raw
        return self.raw


@here
def test_both_ends_of_a_real_connection_are_this_user():
    ours, theirs = socket.socketpair(socket.AF_UNIX)
    with ours, theirs:
        assert sp.peer_uid(ours) == sp.peer_uid(theirs) == os.getuid()
        sp.require_same_user(ours)


@here
def test_a_socket_on_the_network_has_no_such_peer():
    with socket.socket(socket.AF_INET) as net, pytest.raises(sp.PeerRefused, match="local"):
        sp.peer_uid(net)


@pytest.mark.parametrize("platform, raw", [
    ("darwin", struct.pack("@IIh2x16I", 0, 4242, 1, *[20] * 16)),
    ("linux", struct.pack("@iII", 77, 4242, 20))])
def test_the_user_is_read_from_the_kernels_answer(monkeypatch, platform, raw):
    monkeypatch.setattr(sp.sys, "platform", platform)
    told = Told(raw)
    assert sp.peer_uid(told) == 4242 and told.asked[2] == len(raw)


@pytest.mark.parametrize("platform", ["darwin", "linux"])
@pytest.mark.parametrize("raw", [b"", b"\0" * 7, OSError(57, "not connected")])
def test_no_answer_is_a_refusal(monkeypatch, platform, raw):
    monkeypatch.setattr(sp.sys, "platform", platform)
    with pytest.raises(sp.PeerRefused):
        sp.peer_uid(Told(raw))


def test_an_answer_of_another_version_is_a_refusal(monkeypatch):
    monkeypatch.setattr(sp.sys, "platform", "darwin")
    with pytest.raises(sp.PeerRefused, match="version"):
        sp.peer_uid(Told(struct.pack("@IIh2x16I", 1, 4242, 1, *[20] * 16)))


def test_another_user_is_refused_and_so_is_root(monkeypatch):
    monkeypatch.setattr(sp.os, "getuid", lambda: 501, raising=False)
    for uid in (502, 0):
        monkeypatch.setattr(sp, "peer_uid", lambda _sock, uid=uid: uid)
        with pytest.raises(sp.PeerRefused, match=str(uid)):
            sp.require_same_user(object())
    monkeypatch.setattr(sp, "peer_uid", lambda _sock: 501)
    sp.require_same_user(object())


def test_a_system_without_the_check_refuses(monkeypatch):
    monkeypatch.setattr(sp.sys, "platform", "win32")
    with pytest.raises(sp.PeerRefused, match="win32"):
        sp.peer_uid(Told(b""))
