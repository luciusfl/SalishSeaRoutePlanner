"""For every test case: no network; and the boat the expected answers are for (the_boat).

Unlike tools/selftest.py, which asks the real charts and tide tables, these cases bring their own
input, so they give the same answer every time and need no server.
"""
import socket

import pytest

from tools import boat


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    connect = socket.socket.connect

    def refuse(*a, **k):
        raise AssertionError("a test case asked the network: give it its input instead")

    def only_here(self, address):                 # tools/replay.py's server on this computer
        return connect(self, address) if address[0] == "127.0.0.1" else refuse()
    monkeypatch.setattr(socket.socket, "connect", only_here)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.fixture
def the_boat():
    """Draft 6 ft, air draft 65 ft; 17 ft on course lines, 10 ft at anchor, 12 ft in a narrow pass."""
    b = boat.chosen("Tartan 4100")
    assert (b.draft_ft, b.air_draft_ft, b.min_depth_ft, b.anchor_depth_ft, b.pass_depth_ft) == (6, 65, 17, 10, 12)
    return b
