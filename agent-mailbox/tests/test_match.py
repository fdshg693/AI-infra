"""Which of the folders of one device a request fits."""

import mailbox
import pytest
import store
from helpers import AI, TOOLS
from test_hiding import WSL, dismiss, ok, undo
from test_mailbox import HOUR, web_send

UMBRELLA = {"cwd": "/w/ai", "root": "/w/ai", "submodules": [TOOLS]}
CLONE = {"cwd": "/w/tools", "root": "/w/tools", "origin": TOOLS, "branch": "b"}
NO_GIT = {"cwd": "/w/notes", "root": None, "origin": None, "branch": None}
PLACES = (UMBRELLA, CLONE, NO_GIT)


def sessions(api):
    return [api.device("wsl", **place) for place in PLACES]


def match(places, **fields):
    return ok(places[0].post("/match", places=[place.session for place in places], **fields))


def fits(places):
    """Request ID -> (index, role) of each place it fits."""

    return {
        request["id"]: [(place["index"], place["repo"]) for place in request["places"]]
        for request in match(places)["requests"]
    }


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ({}, [(0, None), (1, None), (2, None)]),
        ({"audience": "ai", "device": "wsl"}, [(0, None), (1, None), (2, None)]),
        ({"repo": AI}, [(0, "origin")]),
        ({"repo": TOOLS}, [(0, "submodule"), (1, "origin")]),
        ({"repo": TOOLS, "branch": "b"}, [(1, "origin")]),
        ({"folder": "notes"}, [(2, None)]),
        ({"device": "wsl", "path": "/w"}, [(0, None), (1, None), (2, None)]),
        ({"device": "wsl", "path": "/w/tools"}, [(1, None)]),
        # Nowhere: only told when the device is named.
        ({"device": "wsl", "path": "/w/tools/src"}, []),
        ({"device": "wsl", "repo": "x/y"}, []),
        ({"repo": "x/y"}, None),
        ({"device": "mac"}, None),
        ({"audience": "human"}, None),
        ({"audience": "human", "device": "wsl"}, None),
    ],
)
def test_places(api, target, expected):
    mac, places = api.device("mac"), sessions(api)
    request_id = mac.send(**target)
    assert fits(places).get(request_id) == expected
    # The same as what a session at each place is told.
    told = [index for index, place in enumerate(places) if request_id in place.open_ids()]
    assert told == [index for index, _ in expected or []]


def test_only_open_and_due(api, clock):
    mac, places = api.device("mac"), sessions(api)
    held = mac.send(device="wsl", not_before=clock.later(HOUR))
    claimed, closed, waiting = (mac.send(device="wsl") for _ in range(3))
    places[0].act(claimed, "claim")
    mac.act(closed, "cancel")
    assert list(fits(places)) == [waiting]
    clock.sleep(HOUR + 1)
    assert list(fits(places)) == [held, waiting]  # oldest first
    places[0].act(claimed, "release")
    assert list(fits(places)) == [held, claimed, waiting]


def test_stale_index_is_judged_again(api, monkeypatch):
    mac, places = api.device("mac"), sessions(api)
    request_id = mac.send()
    stale = list(store.by_status("open"))
    mac.act(request_id, "claim")
    monkeypatch.setattr(store, "by_status", lambda status: iter(stale))
    assert fits(places) == {}


def test_reminder(api):
    mac, places = api.device("mac"), sessions(api)
    expected = {
        places[0].send(device="wsl", repo=AI): True,
        places[0].send(repo=AI): False,
        mac.send(device="wsl", repo=AI): False,
        web_send(api, target={"device": "wsl"}): False,
    }
    found = match(places)["requests"]
    assert {request["id"]: request["reminder"] for request in found} == expected


@pytest.mark.parametrize(
    ("scope", "marked"),
    [
        (WSL, True),
        ({"device": "wsl", "folder": "elsewhere"}, True),
        ({"repo": "x/y"}, True),
        ({"device": "mac"}, False),
    ],
)
def test_hidden_anywhere_on_the_device(api, clock, scope, marked):
    mac, places = api.device("mac"), sessions(api)
    request_id = mac.send(repo=TOOLS)

    def hidden():
        (request,) = match(places)["requests"]
        assert request["id"] == request_id and len(request["places"]) == 2
        return [record["hides"] for record in request["hidden"]]

    ok(dismiss(mac, request_id, scope, until=clock.later(HOUR)))
    assert hidden() == ([["open"]] if marked else [])
    clock.sleep(HOUR + 1)
    assert hidden() == []
    ok(dismiss(mac, request_id, scope))
    assert hidden() == ([["open"]] if marked else [])
    ok(undo(mac, request_id, scope=scope))
    assert hidden() == []


def test_pages(api, monkeypatch):
    monkeypatch.setattr(mailbox, "MAX_MATCHES", 2)
    mac, places = api.device("mac"), sessions(api)
    ids = [mac.send() for _ in range(4)]
    first = match(places)
    assert [request["id"] for request in first["requests"]] == ids[:2]
    mac.act(ids[0], "messages")  # a change moves nothing
    second = match(places, cursor=first["next_cursor"])
    assert [request["id"] for request in second["requests"]] == ids[2:]
    assert second["next_cursor"] is None


def test_changes_nothing(api):
    mac, places = api.device("mac"), sessions(api)
    request_id = mac.send()
    mac.act(request_id, "messages", target={"device": "wsl"})
    before = store.partition(request_id)
    match(places)
    assert store.partition(request_id) == before


def test_input_is_checked(api):
    wsl = api.device("wsl", **UMBRELLA)
    place = wsl.session

    def status(places, **fields):
        return wsl.post("/match", places=places, **fields)[0]

    assert status([]) == status([place] * 30) == 200
    old = {key: value for key, value in place.items() if key != "cwd"}
    for places in (None, place, [place] * 31, [1], [old]):
        assert status(places) == 400
    for cwd in (None, "relative", 1):
        assert status([place | {"cwd": cwd}]) == 400
    assert status([place], cursor=1) == status([place], cursor="x" * 101) == 400
    assert api.ui("POST", "/match", {"places": []})[0] == 404
