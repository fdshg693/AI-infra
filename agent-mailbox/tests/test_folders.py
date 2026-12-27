"""Targets by folder, and telling two folders of one device apart."""

import unicodedata

import folders
import pytest
from helpers import AI, new_id
from test_mailbox import last_message

REPO = "github.com/fdshg693/ai"
A = {"cwd": "/w/a/src", "root": "/w/a"}
B = {"cwd": "/w/b", "root": "/w/b"}
NO_GIT = {"origin": None, "branch": None}


def reaches(sender, session, **target):
    return sender.send(**target) in session.open_ids()


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/a/b/", "/a/b"),
        ("/a//b", "/a/b"),
        ("/", "/"),
        ("C:\\Work\\Repo\\", "C:/Work/Repo"),
        ("C:\\", "C:"),
        ("\\\\server\\share", "//server/share"),
        ("a/b", None),
        ("~/a", None),
        ("C:a", None),
        ("", None),
    ],
)
def test_normalize(path, expected):
    assert folders.normalize(path) == expected


@pytest.mark.parametrize(
    ("path", "expected"), [("/a/b", "b"), ("/", None), ("C:", None), ("C:/x", "x"), (None, None)]
)
def test_name(path, expected):
    assert folders.name(path) == expected


@pytest.mark.parametrize(
    ("cwd", "root", "target", "expected"),
    [
        ("/w/a/src", "/w/a", {"folder": "a"}, True),
        ("/w/a/src", "/w/a", {"folder": "src"}, True),
        ("/w/a/src", "/w/a", {"folder": "w"}, False),
        ("/w/a", None, {"folder": "a"}, True),
        ("/w/a", None, {"folder": "A"}, False),
        ("C:\\W\\Repo", None, {"folder": "repo"}, True),
        ("/w/a", None, {"path": "/w/a"}, True),
        ("/w/a", None, {"path": "/w/a/"}, True),
        ("/w/a/src", "/w/a", {"path": "/w/a"}, True),
        ("/w/ab", None, {"path": "/w/a"}, False),
        ("/w", None, {"path": "/w/a"}, False),
        ("/w/a", None, {"path": "/"}, True),
        ("/w/a", None, {"path": "/W/a"}, False),
        ("c:\\w\\repo\\src", None, {"path": "C:/W/Repo"}, True),
        ("/w/a", None, {"folder": "a", "path": "/x"}, False),
        # The place is known not to be a folder.
        (None, None, {"folder": "a"}, False),
        (None, None, {"path": "/w/a"}, False),
        (None, None, {}, True),
        ("not/absolute", None, {"path": "/w/a"}, False),
    ],
)
def test_folder_conditions(api, cwd, root, target, expected):
    here = api.device("mac", cwd=cwd, root=root)
    assert reaches(api.device("wsl"), here, device="mac", **target) is expected


def test_folder_is_one_condition_among_others(api):
    here = api.device("mac", **A)
    assert not reaches(here, here, folder="a", branch="other")
    assert not reaches(here, api.device("wsl", **A), device="mac", folder="a")
    assert not reaches(here, here, folder="a", audience="human")


def test_old_client_is_told_whatever_the_folder(api):
    old, new = api.device("mac"), api.device("mac", **A)
    assert reaches(new, old, device="mac", folder="b", path="/w/b")
    assert not reaches(new, old, device="mac", folder="b", branch="other")


def test_unicode_forms_are_the_same(api):
    composed = "ガイド"
    decomposed = unicodedata.normalize("NFD", composed)
    assert composed != decomposed
    here = api.device("mac", cwd=f"/w/{decomposed}", root=None)
    assert reaches(here, here, folder=composed)
    there = api.device("mac", cwd=f"/w/{composed}", root=None)
    assert reaches(here, there, folder=decomposed)
    assert reaches(here, there, device="mac", path=f"/w/{decomposed}")


@pytest.mark.parametrize(
    "target",
    [
        {"folder": "a/b"},
        {"folder": "a\\b"},
        {"folder": ".."},
        {"folder": ""},
        {"folder": 1},
        {"path": "/w/a"},  # no device
        {"device": "mac", "path": "w/a"},
        {"device": "mac", "path": "/w/../a"},
        {"device": "mac", "path": "/w/./a"},
        {"device": "mac", "path": "C:\\w\\.."},
    ],
)
def test_bad_folder_targets_are_refused(api, target):
    mac = api.device("mac")
    fields = {"id": new_id(), "title": "t", "body": "b", "target": target}
    status, payload = mac.post("/requests", **fields)
    assert (status, payload["error"]["code"]) == (400, "invalid")


def test_only_the_folder_name_is_recorded(api):
    git, plain = api.device("mac", **A), api.device("mac", cwd="/w/a/src", root=None)
    old = api.device("mac")
    recorded = []
    for session in (git, plain, old):
        sender = session.get(f"/requests/{session.send()}")[1]["request"]["sender"]
        assert "/w" not in str(sender)
        recorded.append(sender["folder"])
    assert recorded == ["a", "src", None]


def test_folder_is_addressed_only_without_a_repository(api):
    wsl = api.device("wsl")
    plain, git = api.device("mac", cwd="/w/a", root=None, **NO_GIT), api.device("mac", **A)
    other = api.device("mac", cwd="/w/b", root=None, **NO_GIT)
    expected = {"device": "mac", "folder": "a", "audience": "ai"}
    asked = plain.send(device="wsl")
    wsl.act(asked, "messages")
    assert last_message(api, asked)["target"] == expected
    assert (plain.reply_kinds(), other.reply_kinds()) == (["reply"], [])
    # The same for a claimer.
    claimed = wsl.send(device="mac")
    plain.act(claimed, "claim")
    wsl.act(claimed, "messages")
    assert last_message(api, claimed)["target"] == expected
    asked = git.send(device="wsl")
    wsl.act(asked, "messages")
    assert last_message(api, asked)["target"] == {"device": "mac", "repo": REPO, "audience": "ai"}


@pytest.mark.parametrize("claimed", [True, False])
@pytest.mark.parametrize("git", [True, False])
def test_two_folders_with_the_same_repository_and_branch(api, git, claimed):
    place = {} if git else NO_GIT
    a, b = api.device("mac", **A, **place), api.device("mac", **B, **place)
    request_id = a.send(device="mac", folder="b")
    assert (a.open_ids(), b.open_ids()) == ([], [request_id])
    if claimed:
        b.act(request_id, "claim")
    b.act(request_id, "done")  # to the sender, not a report by the sender
    target = last_message(api, request_id)["target"]
    assert target["device"] == "mac"
    assert target.get("folder") == (None if git else "a")
    assert a.reply_kinds() == ["done"]


def test_sender_closes_a_claim_of_another_folder(api):
    a, b = api.device("mac", **A, **NO_GIT), api.device("mac", **B, **NO_GIT)
    request_id = a.send()
    b.act(request_id, "claim")
    a.act(request_id, "done")
    assert (a.reply_kinds(), b.reply_kinds()) == ([], ["done"])


def test_reply_from_another_clone_is_not_taken_for_an_own_one(api):
    sender = api.device("mac", branch="feature", **A)
    writer = api.device("mac", **B)
    request_id = sender.send()
    writer.act(request_id, "claim")
    writer.act(request_id, "messages")
    # The sender has switched to the branch of the writer since.
    assert api.device("mac", **A).reply_kinds() == ["reply"]
    assert writer.reply_kinds() == []
    assert api.device("mac").reply_kinds() == []  # an old client: as before


def test_updated_cli_with_an_old_hook_still_gets_the_reply(api):
    a, b = api.device("mac", **A), api.device("mac", **B)
    request_id = a.send()
    b.act(request_id, "claim")
    a.act(request_id, "messages")
    assert b.reply_kinds() == api.device("mac").reply_kinds() == ["reply"]


def test_claim_without_a_repository_is_shown_in_its_folder(api):
    a, b = api.device("mac", **A, **NO_GIT), api.device("mac", **B, **NO_GIT)
    old = api.device("mac", **NO_GIT)

    def shown(claimer):
        request_id = claimer.send()
        claimer.act(request_id, "claim")
        found = [
            request_id in [request["id"] for request in session.inbox()["claimed"]]
            for session in (a, b, old)
        ]
        claimer.act(request_id, "done")
        return found

    assert shown(a) == [True, False, True]
    assert shown(old) == [True, True, True]


@pytest.mark.parametrize(
    ("target", "told"),
    [
        ({}, []),
        ({"folder": "a"}, []),
        ({"path": "/w/a"}, []),
        ({"path": "/w"}, []),
        ({"folder": "b"}, ["done"]),
    ],
)
def test_reminder_by_folder(api, target, told):
    a = api.device("mac", **A)
    done_by = api.device("mac", **(B if target.get("folder") == "b" else A), agent="codex")
    request_id = a.send(device="mac", repo=AI, **target)
    done_by.act(request_id, "claim")
    done_by.act(request_id, "done")
    assert a.reply_kinds() == told


@pytest.mark.parametrize(
    ("claimer", "again", "expected"),
    [(A, A, True), (A, B, False), ({}, A, True), (A, {}, True)],
)
def test_maybe_self_compares_folders(api, claimer, again, expected):
    request_id = api.device("mac", **claimer).send()
    api.device("mac", **claimer).act(request_id, "claim")
    status, payload = api.device("mac", **again).act(request_id, "claim")
    assert (status, payload["maybe_self"]) == (409, expected)


def test_list_by_branch_and_folder(api):
    a = api.device("mac", **A)
    b = api.device("wsl", branch="feature", **B)
    sent, received = a.send(), b.send(folder="a")

    def listed(**query):
        status, payload = a.get("/requests", **query)
        assert status == 200, payload
        return [request["id"] for request in payload["requests"]]

    assert listed(folder="a") == [received, sent]
    assert listed(folder="b") == listed(branch="feature") == [received]
    assert listed(branch="main") == [sent]
    assert listed(folder="a", branch="main") == [sent]
    assert listed(folder="c") == []
    a.act(received, "claim")
    assert listed(branch="main") == [received, sent]
    assert a.get("/requests", folder="a/b")[0] == 400
    assert a.get("/requests", branch="x" * 256)[0] == 400
