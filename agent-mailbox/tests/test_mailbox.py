import json

import mailbox
import pytest
import store
from botocore.exceptions import ClientError
from helpers import AI, TOOLS, new_id


def status_of(api, request_id):
    return api.ui("GET", f"/requests/{request_id}")[1]["request"]["status"]


def kinds(api, request_id):
    messages = api.ui("GET", f"/requests/{request_id}")[1]["messages"]
    return [message["kind"] for message in messages]


def web_send(api, **fields):
    body = {"id": new_id(), "title": "title", "body": "body"} | fields
    status, payload = api.ui("POST", "/requests", body)
    assert status == 200, payload
    return payload["request"]["id"]


def ui_act(api, request_id, action, **fields):
    body = {"message_id": new_id(), "body": "x"} | fields
    status, payload = api.ui("POST", f"/requests/{request_id}/{action}", body)
    assert status == 200, payload
    return payload["request"]


def ui_read(api, request_id, *message_ids):
    return api.ui("POST", f"/requests/{request_id}/read", {"message_ids": message_ids})[1]["read"]


def last_message(api, request_id):
    return api.ui("GET", f"/requests/{request_id}")[1]["messages"][-1]


# --- targets ----------------------------------------------------------------------------


def test_target_conditions_must_all_match(api):
    mac, wsl = api.device("mac"), api.device("wsl", branch="feature")
    elsewhere = api.device("wsl", origin=None, branch=None)
    sessions = (mac, wsl, elsewhere)

    def reached(**target):
        request_id = mac.send(**target)
        found = [request_id in session.open_ids() for session in sessions]
        assert api.ui("DELETE", f"/requests/{request_id}")[0] == 200
        return found

    assert reached() == [True, True, True]
    assert reached(repo="fdshg693/ai") == [True, True, False]
    assert reached(device="wsl") == [False, True, True]
    assert reached(branch="feature") == [False, True, False]
    assert reached(repo="fdshg693/ai", device="wsl", branch="main") == [False, False, False]
    assert reached(repo="other/repo") == [False, False, False]


def test_submodule_request_reaches_the_umbrella(api):
    umbrella = api.device("mac", submodules=[TOOLS, "/local/only"])
    inside = api.device("mac", origin=TOOLS)
    request_id = api.device("wsl").send(repo="fdshg693/AI-tools")
    assert umbrella.open_ids() == inside.open_ids() == [request_id]
    claimer = umbrella.act(request_id, "claim")[1]["request"]["claimer"]
    assert claimer["repo"] == "github.com/fdshg693/ai-tools"
    # Follow-ups reach both, and moving into the submodule does not block the report.
    api.device("wsl").act(request_id, "messages")
    assert umbrella.reply_kinds() == inside.reply_kinds() == ["reply"]
    assert inside.act(request_id, "done")[0] == 200


def test_unknown_target_device_is_refused(api):
    mac = api.device("mac")
    body = {"id": new_id(), "title": "t", "body": "b"}
    assert mac.post("/requests", **body, target={"device": "typo"})[0] == 400
    assert mac.post("/requests", **body, target={"divice": "mac"})[0] == 400
    api.ui("POST", "/devices", {"name": "old"})
    api.ui("POST", "/devices/old/revoke")
    assert mac.post("/requests", **body, target={"device": "old"})[0] == 400


# --- transitions ------------------------------------------------------------------------

SETUP = {
    "open": [],
    "claimed": ["claim"],
    "done": ["claim", "done"],
    "declined": ["claim", "decline"],
    "cancelled": ["cancel"],
}
ALLOWED = {
    ("open", "claim"): "claimed",
    ("open", "done"): "done",
    ("open", "decline"): "declined",
    ("open", "cancel"): "cancelled",
    ("claimed", "release"): "open",
    ("claimed", "done"): "done",
    ("claimed", "decline"): "declined",
    ("claimed", "cancel"): "cancelled",
    ("done", "reopen"): "claimed",
    ("declined", "reopen"): "claimed",
}


@pytest.mark.parametrize("state", SETUP)
@pytest.mark.parametrize("action", ["claim", "release", "done", "decline", "cancel", "reopen"])
def test_transitions(api, state, action):
    mac = api.device("mac")
    request_id = mac.send()
    for step in SETUP[state]:
        assert mac.act(request_id, step)[0] == 200
    assert status_of(api, request_id) == state
    status, payload = mac.act(request_id, action)
    if expected := ALLOWED.get((state, action)):
        assert (status, payload["request"]["status"]) == (200, expected)
    else:
        assert status == 409
    assert status_of(api, request_id) == ALLOWED.get((state, action), state)


def test_reopen_without_a_claimer_goes_back_to_open(api):
    mac = api.device("mac")
    request_id = mac.send()
    mac.act(request_id, "decline")
    assert mac.act(request_id, "reopen")[1]["request"]["status"] == "open"


def test_report_needs_a_body(api):
    mac = api.device("mac")
    request_id = mac.send()
    assert mac.act(request_id, "decline", body=" ")[0] == 400
    mac.act(request_id, "claim")
    assert mac.act(request_id, "done", body="")[0] == 400
    assert mac.act(request_id, "release", body="")[0] == 200


def test_any_device_can_act(api):
    """The target decides who is told, not who may act."""

    mac, wsl, win = api.device("mac"), api.device("wsl"), api.device("win")
    request_id = mac.send(device="wsl")
    assert win.act(request_id, "claim")[0] == 200
    assert wsl.act(request_id, "claim")[0] == 409  # a claim is a state, not a permission
    for action in ("release", "claim", "done", "reopen", "decline", "reopen", "cancel"):
        assert mac.act(request_id, action)[0] == 200, action
    assert status_of(api, request_id) == "cancelled"
    assert api.ui("POST", f"/requests/{request_id}/claim", {"claim_id": new_id()})[0] == 404
    other = mac.send(device="wsl")
    assert win.act(other, "done")[0] == 200  # straight from open, like the UI
    assert last_message(api, other)["target"] == MAC


def test_claim_outside_the_addressed_repository(api):
    mac = api.device("mac")
    elsewhere = api.device("wsl", origin=TOOLS)
    request_id = mac.send(repo="fdshg693/AI")
    claimer = elsewhere.act(request_id, "claim")[1]["request"]["claimer"]
    # Recorded under the repository it was claimed from, which keeps showing it.
    assert claimer["repo"] == "github.com/fdshg693/ai-tools"
    assert elsewhere.inbox()["claimed"][0]["id"] == request_id
    assert api.device("wsl").inbox()["claimed"] == []


# --- races and resends ------------------------------------------------------------------


def test_simultaneous_claims_have_one_winner(api, monkeypatch):
    mac, wsl = api.device("mac"), api.device("wsl", branch="other")
    request_id = mac.send()
    commit = store.commit

    def late(*arguments):
        # wsl claims between the read and the write of mac.
        monkeypatch.setattr(store, "commit", commit)
        assert wsl.act(request_id, "claim")[0] == 200
        return commit(*arguments)

    monkeypatch.setattr(store, "commit", late)
    status, payload = mac.act(request_id, "claim")
    assert (status, payload["error"]["code"]) == (409, "already_claimed")
    claimer = payload["claimer"]
    assert (claimer["device"], claimer["branch"]) == ("wsl", "other") and claimer["claimed_at"]
    assert payload["maybe_self"] is False
    assert kinds(api, request_id) == ["claimed"]


def test_resent_claim_succeeds_and_another_session_loses(api):
    mac = api.device("mac")
    request_id, claim_id = mac.send(), new_id()
    assert mac.act(request_id, "claim", message_id=claim_id)[0] == 200
    assert mac.act(request_id, "claim", message_id=claim_id)[0] == 200
    status, payload = mac.act(request_id, "claim")
    assert (status, payload["maybe_self"]) == (409, True)
    assert kinds(api, request_id) == ["claimed"]
    mac.act(request_id, "release")
    assert mac.act(request_id, "claim", message_id=claim_id)[0] == 409


def test_resends_do_not_duplicate(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request = {"id": new_id(), "title": "t", "body": "b"}
    assert mac.post("/requests", **request)[1] == mac.post("/requests", **request)[1]
    assert wsl.post("/requests", **request)[0] == 409
    wsl.act(request["id"], "claim")
    for action in ("messages", "done"):
        message_id = new_id()
        for _ in range(2):
            assert wsl.act(request["id"], action, message_id=message_id)[0] == 200
        assert mac.act(request["id"], "messages", message_id=message_id)[0] == 409
    assert kinds(api, request["id"]) == ["claimed", "reply", "done"]
    assert mac.reply_kinds() == ["done"]


def test_reply_between_read_and_write_is_kept(api, monkeypatch):
    mac = api.device("mac")
    request_id = mac.send()
    commit = store.commit

    def late(*arguments):
        monkeypatch.setattr(store, "commit", commit)
        mac.act(request_id, "messages")
        return commit(*arguments)

    monkeypatch.setattr(store, "commit", late)
    assert mac.act(request_id, "messages")[1]["request"]["message_count"] == 2
    assert kinds(api, request_id) == ["reply", "reply"]


def test_endless_conflict_gives_up(api, monkeypatch):
    mac = api.device("mac")
    request_id = mac.send()

    def conflict(*_):
        raise store.Conflict

    monkeypatch.setattr(store, "commit", conflict)
    assert mac.act(request_id, "claim")[0] == 503


# --- who is told ------------------------------------------------------------------------


def web_unread(api, request_id):
    requests = api.ui("GET", "/requests")[1]["requests"]
    return next(request["unread"] for request in requests if request["id"] == request_id)


def test_thread_between_two_devices(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    wsl.act(request_id, "claim")
    assert mac.reply_kinds() == wsl.reply_kinds() == []  # a claim is only history
    assert [request["id"] for request in wsl.inbox()["claimed"]] == [request_id]
    assert mac.inbox()["claimed"] == []
    wsl.act(request_id, "messages", "question")
    assert (mac.reply_kinds(), wsl.reply_kinds()) == (["reply"], [])
    mac.act(request_id, "messages", "answer")
    assert wsl.inbox()["replies"][0]["messages"][0]["preview"] == "answer"
    wsl.act(request_id, "done")
    mac.act(request_id, "reopen", "one more")
    # Only the last message is unread, and only for the one it is addressed to.
    assert (mac.reply_kinds(), wsl.reply_kinds()) == ([], ["reopened"])
    wsl.act(request_id, "done")
    assert (mac.reply_kinds(), wsl.reply_kinds()) == (["done"], [])
    # Only the sender's repository is told.
    assert api.device("mac", origin=TOOLS).reply_kinds() == []
    assert web_unread(api, request_id) is False


def test_human_request(api):
    mac = api.device("mac")
    request_id = web_send(api)
    assert web_unread(api, request_id) is False
    mac.act(request_id, "claim")
    assert web_unread(api, request_id) is False
    mac.act(request_id, "messages")
    assert web_unread(api, request_id) is True
    ids = [m["id"] for m in api.ui("GET", f"/requests/{request_id}")[1]["messages"]]
    assert api.ui("POST", f"/requests/{request_id}/read", {"message_ids": ids})[1] == {"read": 1}
    assert web_unread(api, request_id) is False
    ui_act(api, request_id, "messages")
    assert mac.reply_kinds() == ["reply"]
    ui_act(api, request_id, "release")
    assert (mac.reply_kinds(), mac.open_ids()) == ([], [request_id])
    assert web_unread(api, request_id) is False


def test_worktrees_of_one_repository(api):
    a, b = api.device("mac", branch="a"), api.device("mac", branch="b")
    other = api.device("mac", branch="c")
    request_id = a.send(branch="b")
    b.act(request_id, "claim")
    b.act(request_id, "messages")
    assert (a.reply_kinds(), b.reply_kinds(), other.reply_kinds()) == (["reply"], [], ["reply"])
    a.act(request_id, "messages")
    assert b.reply_kinds() == ["reply"]
    assert a.reply_kinds() == []


def test_same_branch_on_both_sides_is_shown(api):
    mac = api.device("mac")
    request_id = mac.send()
    mac.act(request_id, "claim")
    mac.act(request_id, "messages")
    assert mac.reply_kinds() == ["reply"]


def test_sender_closes_a_claim_of_another_worktree(api):
    a, b = api.device("mac", branch="a"), api.device("mac", branch="b")
    request_id = a.send()
    b.act(request_id, "claim")
    a.act(request_id, "done", "finished it myself")
    assert (a.reply_kinds(), b.reply_kinds()) == ([], ["done"])


def test_writer_on_a_third_branch_is_not_told(api):
    a, b = api.device("mac", branch="a"), api.device("mac", branch="b")
    request_id = a.send()
    b.act(request_id, "claim")
    moved = api.device("mac", branch="new")
    moved.act(request_id, "messages")
    assert (a.reply_kinds(), b.reply_kinds(), moved.reply_kinds()) == (["reply"], ["reply"], [])


def test_two_repositories_on_one_device(api):
    umbrella, tools = api.device("mac"), api.device("mac", origin=TOOLS)
    request_id = umbrella.send(repo="fdshg693/AI-tools")
    tools.act(request_id, "claim")
    tools.act(request_id, "messages")
    assert (umbrella.reply_kinds(), tools.reply_kinds()) == (["reply"], [])


def test_sender_outside_git_is_told_anywhere_on_the_device(api):
    nowhere = api.device("mac", origin=None, branch=None)
    request_id = nowhere.send()
    api.device("wsl").act(request_id, "decline", "no")
    assert nowhere.reply_kinds() == api.device("mac").reply_kinds() == ["declined"]


# --- who is addressed -------------------------------------------------------------------

REPO = "github.com/fdshg693/ai"
MAC = {"device": "mac", "repo": REPO, "audience": "ai"}
WSL = {"device": "wsl", "repo": REPO, "audience": "ai"}
HUMAN = {"audience": "human"}
ASKED = {"repo": REPO}  # the target of the request itself


@pytest.mark.parametrize(
    ("sender", "writer", "claimed", "action", "expected"),
    [
        ("mac", "wsl", False, "messages", MAC),
        ("mac", "wsl", True, "messages", MAC),
        ("mac", "win", True, "messages", MAC),
        ("mac", "ui", True, "messages", MAC),
        ("ui", "wsl", True, "messages", HUMAN),
        ("mac", "mac", True, "messages", WSL),
        ("mac", "mac", False, "messages", ASKED),
        ("ui", "ui", True, "messages", WSL),
        ("ui", "ui", False, "messages", ASKED),
        ("mac", "wsl", True, "done", MAC),
        ("mac", "mac", True, "done", WSL),
        ("mac", "win", True, "done", MAC),
        ("mac", "win", False, "done", MAC),
        ("mac", "mac", True, "decline", WSL),
        ("mac", "win", True, "decline", MAC),
        ("mac", "win", False, "decline", MAC),
        ("mac", "ui", True, "done", MAC),
        ("mac", "ui", False, "done", MAC),
        ("ui", "wsl", True, "done", HUMAN),
        ("ui", "ui", True, "done", WSL),
        ("ui", "ui", False, "done", None),
        ("mac", "wsl", False, "decline", MAC),
        ("mac", "mac", False, "decline", None),
        ("ui", "ui", True, "decline", WSL),
        ("mac", "mac", True, "cancel", WSL),
        ("mac", "mac", False, "cancel", None),
        ("mac", "ui", True, "cancel", WSL),
        ("mac", "ui", False, "cancel", MAC),
        ("ui", "ui", False, "cancel", None),
    ],
)
def test_default_target(api, sender, writer, claimed, action, expected):
    devices = {name: api.device(name) for name in ("mac", "wsl", "win")}
    target = {"repo": "fdshg693/AI"}
    if sender == "ui":
        request_id = web_send(api, target=target)
    else:
        request_id = devices[sender].send(**target)
    if claimed:
        devices["wsl"].act(request_id, "claim")
    if writer == "ui":
        ui_act(api, request_id, action)
    else:
        assert devices[writer].act(request_id, action)[0] == 200
    assert last_message(api, request_id)["target"] == expected
    told = {name for name, device in devices.items() if device.reply_kinds()}
    if expected == ASKED:
        assert told == set(devices) - {writer}
    else:
        assert told == ({expected["device"]} if expected and "device" in expected else set())
    assert web_unread(api, request_id) is (expected == HUMAN)


@pytest.mark.parametrize("by_ui", [True, False])
def test_reopen_tells_the_claimer_or_waits_again(api, by_ui):
    mac, wsl = api.device("mac"), api.device("wsl")

    def reopen(request_id):
        if by_ui:
            return ui_act(api, request_id, "reopen")
        return mac.act(request_id, "reopen")[1]["request"]

    claimed, declined = mac.send(), mac.send(device="wsl")
    wsl.act(claimed, "claim")
    wsl.act(claimed, "done")
    wsl.act(declined, "decline")
    assert reopen(claimed)["status"] == "claimed"
    assert last_message(api, claimed)["target"] == WSL
    assert wsl.reply_kinds() == ["reopened"]
    assert reopen(declined)["status"] == "open"
    assert last_message(api, declined)["target"] == {"device": "wsl"}
    assert (wsl.open_ids(), wsl.reply_kinds()) == ([declined], ["reopened"])
    assert mac.reply_kinds() == []


@pytest.mark.parametrize("audience", ["human", "ai", None])
def test_audience_decides_who_is_told(api, audience):
    mac, wsl = api.device("mac"), api.device("wsl")
    target = {"device": "wsl"} | ({"audience": audience} if audience else {})
    request_id = mac.send(**target)
    assert wsl.open_ids() == ([] if audience == "human" else [request_id])
    assert web_unread(api, request_id) is False
    assert mac.act(request_id, "messages", target=target)[0] == 200
    assert wsl.reply_kinds() == ([] if audience == "human" else ["reply"])
    assert web_unread(api, request_id) is (audience == "human")
    listed = api.ui("GET", "/requests")[1]["requests"][0]
    assert listed["target"] == last_message(api, request_id)["target"] == target
    # The audience is not a permission.
    assert wsl.act(request_id, "claim")[0] == 200


def test_human_completes_an_open_request(api):
    mac = api.device("mac")
    request_id = mac.send(device="mac", repo=AI, audience="human")
    assert ui_act(api, request_id, "done")["status"] == "done"
    assert mac.reply_kinds() == ["done"]
    assert ui_act(api, request_id, "reopen")["status"] == "open"


def test_three_environments(api):
    mac, wsl, win = api.device("mac"), api.device("wsl"), api.device("win")

    def told():
        return [bool(device.reply_kinds()) for device in (mac, wsl, win)]

    request_id = mac.send(device="win")
    win.act(request_id, "claim")
    win.act(request_id, "messages", target={"device": "wsl"})
    assert told() == [False, True, False]
    (message,) = wsl.inbox()["replies"][0]["messages"]
    assert message["target"] == {"device": "wsl"}
    assert wsl.act(request_id, "claim")[0] == 409
    wsl.act(request_id, "messages")
    assert told() == [True, False, False]
    wsl.act(request_id, "messages", target={"device": "win"})
    assert told() == [False, False, True]
    win.act(request_id, "done")
    assert told() == [True, False, False]


def test_release_hands_over(api):
    mac, wsl, win = api.device("mac"), api.device("wsl"), api.device("win")
    request_id = mac.send(device="win", branch="main", repo=AI)
    win.act(request_id, "claim")
    win.act(request_id, "messages")
    win.act(request_id, "release", target={"device": "wsl"})
    assert (win.open_ids(), wsl.open_ids()) == ([], [request_id])
    assert mac.reply_kinds() == wsl.reply_kinds() == []
    assert last_message(api, request_id)["target"] == {"device": "wsl"}
    wsl.act(request_id, "claim")
    wsl.act(request_id, "release")
    assert wsl.open_ids() == [request_id]  # without a target it stays


def test_open_request_stays_whatever_is_said(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send(device="wsl")
    wsl.act(request_id, "messages", "question")
    assert (mac.reply_kinds(), wsl.open_ids()) == (["reply"], [request_id])
    wsl.act(request_id, "claim")
    assert mac.reply_kinds() == ["reply"]  # the question survives the claim
    wsl.act(request_id, "release")
    ui_act(api, request_id, "messages", target=HUMAN)
    assert (mac.reply_kinds(), wsl.open_ids()) == ([], [request_id])


def test_question_between_worktrees_before_the_claim(api):
    a, b = api.device("mac", branch="a"), api.device("mac", branch="b")
    request_id = a.send(branch="b")
    b.act(request_id, "messages", "question")
    assert (a.reply_kinds(), b.reply_kinds()) == (["reply"], [])
    a.act(request_id, "messages", "answer")
    assert (a.reply_kinds(), b.reply_kinds()) == ([], ["reply"])


def test_own_branch_is_hidden_only_on_the_own_device(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    mac.act(request_id, "messages")
    assert (mac.reply_kinds(), wsl.reply_kinds()) == ([], ["reply"])
    mac.act(request_id, "messages", target={"device": "mac"})
    assert (mac.reply_kinds(), wsl.reply_kinds()) == (["reply"], [])


def test_target_of_a_message_is_checked(api):
    mac = api.device("mac")
    request_id, message_id = mac.send(), new_id()
    for target in ({"device": "typo"}, {"audience": "x"}, {"audience": ["ai"]}, {"for": "ai"}):
        assert mac.act(request_id, "messages", target=target)[0] == 400
    for action in ("claim", "cancel", "reopen"):
        assert mac.act(request_id, action, target={"device": "mac"})[0] == 400
    api.ui("POST", "/devices", {"name": "old"})
    old = {"device": "old"}
    assert mac.act(request_id, "messages", message_id=message_id, target=old)[0] == 200
    api.ui("POST", "/devices/old/revoke")
    assert mac.act(request_id, "messages", target=old)[0] == 400
    # A resend succeeds before its target is looked at.
    assert mac.act(request_id, "messages", message_id=message_id, target=old)[0] == 200
    assert kinds(api, request_id) == ["reply"]


def test_report_reaches_a_revoked_sender(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    wsl.act(request_id, "claim")
    api.ui("POST", "/devices/mac/revoke")
    assert wsl.act(request_id, "done")[0] == 200


# --- the time from which an AI is told --------------------------------------------------

HOUR = 3600


def test_reminder(api, clock):
    mac = api.device("mac", branch="today")
    request_id = mac.send(device="mac", repo=AI, audience="ai", not_before=clock.later(HOUR))
    assert mac.open_ids() == []
    detail = mac.get(f"/requests/{request_id}")[1]["request"]
    listed = mac.get("/requests")[1]["requests"][0]
    assert detail["not_before"] == listed["not_before"] > detail["created_at"]
    assert detail["not_before"].endswith("Z")
    clock.now += HOUR
    newer = mac.send()
    clock.now += 1
    tomorrow = api.device("mac", branch="tomorrow")
    assert set(tomorrow.open_ids()) == {request_id, newer}
    tomorrow.act(request_id, "claim")
    assert tomorrow.inbox()["claimed"][0]["id"] == request_id
    # Put off, then done: nobody gets a report of their own reminder.
    tomorrow.act(request_id, "release", not_before=clock.later(HOUR))
    assert tomorrow.open_ids() == [newer]
    later = mac.send()
    clock.now += HOUR
    assert tomorrow.open_ids() == [request_id, later, newer]  # by the time it was told
    tomorrow.act(request_id, "claim")
    tomorrow.act(request_id, "release")
    assert tomorrow.inbox()["open"][0]["not_before"] is None
    tomorrow.act(request_id, "claim")
    tomorrow.act(request_id, "done")
    assert mac.reply_kinds() == tomorrow.reply_kinds() == []


def test_everything_can_be_done_ahead_of_time(api, clock):
    mac = api.device("mac")
    claimed, declined, deleted, edited = (mac.send(not_before=clock.later(HOUR)) for _ in range(4))
    assert mac.act(claimed, "claim")[0] == mac.act(declined, "decline")[0] == 200
    assert [request["id"] for request in mac.inbox()["claimed"]] == [claimed]
    assert api.ui("DELETE", f"/requests/{deleted}")[0] == 200
    path = f"/requests/{edited}"
    assert api.ui("PATCH", path, {"version": 1, "title": "new"})[0] == 200
    assert mac.open_ids() == []  # the time is kept when it is not given
    status, payload = api.ui("PATCH", path, {"version": 2, "not_before": None})
    assert (status, payload["request"]["not_before"]) == (200, None)
    assert mac.open_ids() == [edited]


@pytest.mark.parametrize("writer", ["mac", "ui", "win"])
def test_addition_to_a_held_request_waits_too(api, clock, writer):
    mac, wsl, win = api.device("mac"), api.device("wsl"), api.device("win")
    request_id, message_id = mac.send(device="wsl", not_before=clock.later(HOUR)), new_id()
    target = {"device": "wsl"}
    if writer == "ui":
        ui_act(api, request_id, "messages", message_id=message_id, target=target)
    else:
        session = {"mac": mac, "win": win}[writer]
        assert session.act(request_id, "messages", message_id=message_id, target=target)[0] == 200
    assert wsl.reply_kinds() == wsl.open_ids() == []
    path = f"/requests/{request_id}/read"
    assert wsl.post(path, message_ids=[message_id])[1] == {"read": 0}
    edit = {"version": 1, "not_before": clock.later(2 * HOUR)}
    assert api.ui("PATCH", f"/requests/{request_id}", edit)[0] == 200
    clock.now += 1.5 * HOUR
    assert wsl.reply_kinds() == []  # the edited time counts
    clock.now += HOUR
    assert (wsl.reply_kinds(), wsl.open_ids()) == (["reply"], [request_id])
    assert wsl.post(path, message_ids=[message_id])[1] == {"read": 1}


def test_question_about_a_held_request_reaches_the_human(api, clock):
    request_id = web_send(api, not_before=clock.later(HOUR))
    api.device("mac").act(request_id, "messages")
    assert web_unread(api, request_id) is True
    assert ui_read(api, request_id, last_message(api, request_id)["id"]) == 1


@pytest.mark.parametrize("audience", ["human", "ai"])
def test_reply_with_a_time(api, clock, audience):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id, message_id = mac.send(), new_id()
    wsl.act(request_id, "claim")
    fields = {"target": {"audience": audience}, "not_before": clock.later(HOUR)}
    wsl.act(request_id, "messages", message_id=message_id, **fields)

    def unread():
        return web_unread(api, request_id) if audience == "human" else bool(mac.reply_kinds())

    def read():
        if audience == "human":
            return ui_read(api, request_id, message_id)
        return mac.post(f"/requests/{request_id}/read", message_ids=[message_id])[1]["read"]

    assert (unread(), read()) == (False, 0)
    detail = api.ui("GET", f"/requests/{request_id}")[1]
    assert detail["request"]["not_before"] is None  # the request keeps its own time
    expected = detail["messages"][-1]["not_before"]
    assert expected
    clock.now += HOUR
    assert unread() is True
    if audience == "ai":
        assert mac.inbox()["replies"][0]["messages"][0]["not_before"] == expected
    assert (read(), unread()) == (1, False)


def test_index_that_lags_behind_is_not_believed(api, monkeypatch):
    mac = api.device("mac")
    request_id = mac.send()
    stale = list(store.by_status("open"))
    mac.act(request_id, "claim")
    monkeypatch.setattr(store, "by_status", lambda status: stale if status == "open" else [])
    assert mac.open_ids() == []


def test_times_are_checked(api):
    mac = api.device("mac")
    request_id = mac.send()

    def stored(value):
        status, _ = mac.act(request_id, "messages", not_before=value)
        return last_message(api, request_id)["not_before"] if status == 200 else status

    assert stored("2020-01-01T09:00:00+09:00") == "2020-01-01T00:00:00.000000Z"
    assert stored("2030-01-01T00:00Z") == "2030-01-01T00:00:00.000000Z"
    for value in ("2030-01-01T00:00", "tomorrow", "", 1, "0001-01-01T00:00+09:00"):
        assert stored(value) == 400
    for action in ("claim", "done", "decline", "cancel", "reopen"):
        assert mac.act(request_id, action, not_before="2030-01-01T00:00Z")[0] == 400


# --- reading ----------------------------------------------------------------------------


def test_read_only_what_was_shown_to_this_session(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    wsl.act(request_id, "claim")
    shown, later = new_id(), new_id()
    wsl.act(request_id, "messages", message_id=shown)
    wsl.act(request_id, "messages", message_id=later)
    path = f"/requests/{request_id}/read"
    assert api.device("mac", origin=TOOLS).post(path, message_ids=[shown])[1] == {"read": 0}
    assert wsl.post(path, message_ids=[shown])[1] == {"read": 0}
    assert mac.post(path, message_ids=[shown])[1] == {"read": 0}  # replaced by the later one
    assert ui_read(api, request_id, later) == 0  # looking in the UI is not reading for the AI
    (reply,) = mac.inbox()["replies"]
    assert [message["id"] for message in reply["messages"]] == [later]
    assert mac.post(path, message_ids=[shown, later])[1] == {"read": 1}
    assert mac.reply_kinds() == []


def test_message_written_while_reading_stays_unread(api, monkeypatch):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id, shown = mac.send(), new_id()
    wsl.act(request_id, "messages", message_id=shown)
    delete_notice = store.delete_notice

    def late(notice):
        wsl.act(request_id, "messages", "next")
        return delete_notice(notice)

    monkeypatch.setattr(store, "delete_notice", late)
    assert mac.post(f"/requests/{request_id}/read", message_ids=[shown])[1] == {"read": 0}
    assert mac.inbox()["replies"][0]["messages"][0]["preview"] == "next"


@pytest.mark.parametrize(("failures", "expected"), [(2, 200), (99, 503)])
def test_single_changes_survive_a_transaction(api, monkeypatch, failures, expected):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id, shown = mac.send(), new_id()
    wsl.act(request_id, "messages", message_id=shown)
    delete_item, left = store.client.delete_item, [failures]

    def conflicting(**arguments):
        if left[0]:
            left[0] -= 1
            error = {"Error": {"Code": "TransactionConflictException"}}
            raise ClientError(error, "DeleteItem")
        return delete_item(**arguments)

    monkeypatch.setattr(store.client, "delete_item", conflicting)
    assert mac.post(f"/requests/{request_id}/read", message_ids=[shown])[0] == expected


# --- editing, deleting, listing ---------------------------------------------------------


def test_edit(api):
    mac = api.device("mac")
    request_id = web_send(api)
    path = f"/requests/{request_id}"
    status, payload = api.ui("PATCH", path, {"version": 1, "title": "new", "target": {}})
    assert (status, payload["request"]["title"], payload["request"]["body"]) == (200, "new", "body")
    status, payload = api.ui("PATCH", path, {"version": 1, "title": "older"})
    assert (status, payload["error"]["code"]) == (409, "version_conflict")
    assert payload["request"]["title"] == "new"
    assert api.ui("PATCH", path, {"version": 2})[0] == 400
    # A reply does not invalidate an edit in progress, a claim does.
    mac.act(request_id, "messages")
    assert api.ui("PATCH", path, {"version": 2, "body": "later"})[0] == 200
    assert mac.inbox()["open"][0]["preview"] == "later"
    # Any state may be edited, but the time only while it is open.
    mac.act(request_id, "claim")
    status, payload = api.ui("PATCH", path, {"version": 4, "not_before": None})
    assert (status, payload["error"]["code"]) == (409, "invalid_state")
    status, payload = api.ui("PATCH", path, {"version": 4, "title": "x", "target": {}})
    assert (status, payload["request"]["status"]) == (200, "claimed")
    mac.act(request_id, "done")
    status, payload = api.ui("PATCH", path, {"version": 6, "body": "closed"})
    assert (status, payload["request"]["status"]) == (200, "done")
    assert payload["request"]["expires_at"] == store.get_request(request_id)["expires_at"]
    assert mac.api.raw("PATCH", f"/api/device{path}", {}, mac.headers())[0] == 405


def test_delete_leaves_nothing(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    wsl.act(request_id, "claim")
    wsl.act(request_id, "messages")
    for _ in range(2):
        assert api.ui("DELETE", f"/requests/{request_id}")[0] == 200
    assert store.partition(request_id) == []
    assert mac.inbox()["replies"] == []
    assert mac.get(f"/requests/{request_id}")[0] == 404
    assert mac.act(request_id, "messages")[0] == 404


def message_path(request_id, message_id):
    return f"/requests/{request_id}/messages/{message_id}"


def version_of(api, request_id):
    return api.ui("GET", f"/requests/{request_id}")[1]["request"]["version"]


def edit_message(api, request_id, message_id, **changes):
    body = {"version": version_of(api, request_id)} | changes
    return api.ui("PATCH", message_path(request_id, message_id), body)


def delete_message(api, request_id, message_id):
    body = {"version": version_of(api, request_id)}
    return api.ui("DELETE", message_path(request_id, message_id), body)


def test_edit_message(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    wsl.act(request_id, "claim")
    question = new_id()
    wsl.act(request_id, "messages", "question", message_id=question)
    version = version_of(api, request_id)
    status, payload = edit_message(api, request_id, question, body="better question")
    assert status == 200, payload
    assert payload["request"]["version"] == version + 1
    assert payload["message"]["edited_at"]
    detail = api.ui("GET", f"/requests/{request_id}")[1]
    assert detail["messages"][-1]["body"] == "better question"
    assert detail["messages"][-1]["edited_at"]
    assert detail["notice_message_id"] == question
    # The notice follows the body and stays unread.
    assert mac.inbox()["replies"][0]["messages"][0]["preview"] == "better question"
    # An old version is refused with the latest request.
    path = message_path(request_id, question)
    status, payload = api.ui("PATCH", path, {"version": version, "body": "x"})
    assert (status, payload["error"]["code"]) == (409, "version_conflict")
    assert payload["request"]["version"] == version + 1
    assert api.ui("PATCH", message_path(request_id, new_id()), {"version": version + 1})[0] == 400
    status, payload = edit_message(api, request_id, new_id(), body="x")
    assert (status, payload["error"]["code"]) == (404, "not_found")
    assert mac.api.raw("PATCH", f"/api/device{path}", {}, mac.headers())[0] == 404


def test_edited_message_kinds(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    claim = new_id()
    wsl.act(request_id, "claim", message_id=claim)
    status, payload = edit_message(api, request_id, claim, target={"audience": "human"})
    assert (status, payload["error"]["code"]) == (400, "invalid")
    assert edit_message(api, request_id, claim, body="taking it")[0] == 200
    report = new_id()
    wsl.act(request_id, "done", message_id=report)
    assert edit_message(api, request_id, report, not_before=None)[0] == 400
    assert edit_message(api, request_id, report, target=None)[0] == 400
    assert edit_message(api, request_id, report, target={"device": "nowhere"})[0] == 400
    # The message keeps the expiry of the closed request.
    assert edit_message(api, request_id, report, body="all done")[0] == 200
    assert len(expiries(request_id)) == 1


def test_readdressed_last_message_is_told_again(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    wsl.act(request_id, "claim")
    question = new_id()
    wsl.act(request_id, "messages", "question", message_id=question)
    mac.inbox()
    assert ui_read(api, request_id, question) == 0  # it is for mac, not the UI
    mac.post(f"/requests/{request_id}/read", message_ids=[question])
    assert mac.reply_kinds() == []
    status, _ = edit_message(api, request_id, question, target={"audience": "human"})
    assert status == 200
    assert mac.reply_kinds() == []
    assert web_unread(api, request_id) is True
    status, _ = edit_message(api, request_id, question, target={"device": "mac"})
    assert (status, mac.reply_kinds(), web_unread(api, request_id)) == (200, ["reply"], False)
    # A message before the last one is a correction of the record.
    wsl.act(request_id, "messages", "more", target={"audience": "human"})
    assert edit_message(api, request_id, question, target={"device": "wsl"})[0] == 200
    assert (mac.reply_kinds(), wsl.reply_kinds()) == ([], [])
    assert web_unread(api, request_id) is True


def test_edited_body_of_a_read_notice_stays_read(api, monkeypatch):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    question = new_id()
    wsl.act(request_id, "messages", "question", message_id=question)
    original = store.partition

    def read_in_between(request_id):
        items = original(request_id)
        monkeypatch.setattr(store, "partition", original)
        mac.post(f"/requests/{request_id}/read", message_ids=[question])
        return items

    monkeypatch.setattr(store, "partition", read_in_between)
    assert edit_message(api, request_id, question, body="changed")[0] == 200
    assert mac.reply_kinds() == []
    assert last_message(api, request_id)["body"] == "changed"


def test_delete_message(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    claim = new_id()
    wsl.act(request_id, "claim", message_id=claim)
    question, report = new_id(), new_id()
    wsl.act(request_id, "messages", "question", message_id=question)
    # The current claim cannot go: a resent claim is told by it.
    status, payload = delete_message(api, request_id, claim)
    assert (status, payload["error"]["code"]) == (409, "invalid_state")
    status, payload = delete_message(api, request_id, question)
    assert (status, payload["deleted"]) == (200, question)
    assert payload["request"]["message_count"] == 1
    assert kinds(api, request_id) == ["claimed"]
    # Its notice goes with it, and the one before is not made unread again.
    assert mac.reply_kinds() == []
    assert api.ui("GET", f"/requests/{request_id}")[1]["notice_message_id"] is None
    assert delete_message(api, request_id, question)[0] == 404
    # Deleting a report does not take the state back.
    wsl.act(request_id, "done", message_id=report)
    assert delete_message(api, request_id, report)[0] == 200
    assert status_of(api, request_id) == "done"
    # A released claim is history and may go.
    mac.act(request_id, "reopen")
    wsl.act(request_id, "release")
    assert delete_message(api, request_id, claim)[0] == 200
    status, payload = api.ui("DELETE", message_path(request_id, new_id()), {"version": 0})
    assert (status, payload["error"]["code"]) == (409, "version_conflict")


def test_deleting_an_older_message_keeps_the_notice(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    first, second = new_id(), new_id()
    wsl.act(request_id, "messages", "one", message_id=first)
    wsl.act(request_id, "messages", "two", message_id=second)
    assert delete_message(api, request_id, first)[0] == 200
    assert mac.inbox()["replies"][0]["messages"][0]["id"] == second


def test_list_pages_across_statuses(api):
    mac = api.device("mac")
    ids = [mac.send() for _ in range(5)]
    mac.act(ids[0], "claim")
    mac.act(ids[2], "decline")
    expected = [ids[2], ids[0], ids[4], ids[3], ids[1]]
    found, cursor = [], ""
    while cursor is not None:
        page = mac.get("/requests", limit="2", cursor=cursor)[1]
        found += [request["id"] for request in page["requests"]]
        cursor = page["next_cursor"]
    assert found == expected
    assert "unread" not in page["requests"][0]
    listed = mac.get("/requests", status="claimed,declined")[1]["requests"]
    assert [request["id"] for request in listed] == [ids[2], ids[0]]


def test_list_filters(api):
    mac, wsl = api.device("mac"), api.device("wsl", origin=TOOLS)
    sent, received = mac.send(), wsl.send(repo=AI, device="mac")

    def listed(**query):
        return [request["id"] for request in api.ui("GET", "/requests", query=query)[1]["requests"]]

    assert listed(device="mac") == [received, sent]
    assert listed(device="wsl") == [received]
    assert listed(repo="fdshg693/AI-tools") == [received]
    for query in ({"status": "x"}, {"limit": "0"}, {"limit": "x"}, {"repo": "x"}):
        assert api.ui("GET", "/requests", query=query)[0] == 400


def test_inbox_is_cut_but_counted(api, monkeypatch):
    monkeypatch.setattr(mailbox, "MAX_INBOX", 2)
    mac = api.device("mac")
    ids = [mac.send() for _ in range(3)]
    found = mac.inbox()
    assert [request["id"] for request in found["open"]] == [ids[2], ids[1]]
    assert found["open_total"] == 3


# --- expiry -----------------------------------------------------------------------------


def expiries(request_id):
    return {item.get("expires_at") for item in store.partition(request_id)}


def test_expiry_follows_the_request(api, clock):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    wsl.act(request_id, "claim")
    wsl.act(request_id, "messages")
    assert expiries(request_id) == {None}
    wsl.act(request_id, "done")
    mac.act(request_id, "messages", "thanks")
    (closed,) = expiries(request_id)
    assert closed > clock.now + 89 * 86_400
    mac.act(request_id, "reopen")
    assert expiries(request_id) == {None}
    wsl.act(request_id, "done")
    clock.now += 91 * 86_400
    # TTL deletes late: the items are still there, but nobody sees them.
    assert store.partition(request_id)
    assert mac.get(f"/requests/{request_id}")[0] == 404
    assert mac.get("/requests")[1]["requests"] == []
    assert mac.inbox()["replies"] == []
    assert mac.act(request_id, "reopen")[0] == 404


def test_resend_finishes_an_interrupted_close(api, monkeypatch):
    mac = api.device("mac")
    request_id, message_id = mac.send(), new_id()
    mac.act(request_id, "claim")
    sync = store.sync_expiry

    def fail(_):
        raise RuntimeError

    monkeypatch.setattr(store, "sync_expiry", fail)
    assert mac.act(request_id, "done", message_id=message_id)[0] == 500
    assert None in expiries(request_id)
    monkeypatch.setattr(store, "sync_expiry", sync)
    assert mac.act(request_id, "done", message_id=message_id)[0] == 200
    assert None not in expiries(request_id)


# --- limits -----------------------------------------------------------------------------


def test_limits(api, monkeypatch):
    mac = api.device("mac")

    def send(**fields):
        body = {"id": new_id(), "title": "t", "body": "b"} | fields
        return mac.post("/requests", **body)[0]

    assert send(title="あ" * 200, body="あ" * 6826) == 200
    assert send(title="あ" * 201) == send(body="あ" * 6827) == 400
    assert send(title="two\nlines") == send(title=" ") == send(body="\x1b[31m") == 400
    assert send(body="\ud800") == send(id="X") == send(title=1) == 400
    assert send(body="a\r\n\tb") == 200

    monkeypatch.setattr(mailbox, "MAX_REPLIES", 2)
    request_id = mac.send()
    assert [mac.act(request_id, "messages")[0] for _ in range(3)] == [200, 200, 409]
    assert mac.act(request_id, "claim")[0] == 200  # state changes still work


@pytest.mark.parametrize("body", ["{", "[]", "1", '"x"', "[" * 100_000])
def test_broken_bodies(api, body):
    mac = api.device("mac")
    assert api.raw("POST", "/api/device/inbox", body, mac.headers())[0] == 400


def test_too_large_body(api):
    mac = api.device("mac")
    body = json.dumps({"x": "a" * 300_000})
    assert api.raw("POST", "/api/device/inbox", body, mac.headers())[0] == 413


# --- beyond this session ----------------------------------------------------------------


def inbox_all(device):
    status, payload = device.post("/inbox", scope="all")
    assert status == 200, payload
    assert payload["scope"] == "all"
    return payload


def test_inbox_of_every_environment(api, clock):
    mac, wsl, win = api.device("mac"), api.device("wsl"), api.device("win")
    waiting = mac.send(device="wsl")
    claimed = mac.send(device="win")
    win.act(claimed, "claim")
    win.act(claimed, "messages", "question")
    human = mac.send(audience="human")
    held = mac.send(device="wsl", not_before=clock.later(3600))
    assert mac.inbox()["scope"] == "session"
    assert (mac.open_ids(), mac.inbox()["claimed"]) == ([], [])
    found = inbox_all(mac)
    assert [request["id"] for request in found["open"]] == [waiting]
    assert [request["id"] for request in found["claimed"]] == [claimed]
    assert [reply["request"]["id"] for reply in found["replies"]] == [claimed]
    ui_act(api, claimed, "messages", target={"audience": "human"})
    assert inbox_all(wsl)["replies"] == []  # a notice for a human is not shown
    assert mac.post("/inbox", scope="everything")[0] == 400


def test_forced_read(api, clock):
    mac, wsl, win = api.device("mac"), api.device("wsl"), api.device("win")
    request_id = mac.send(device="win")
    win.act(request_id, "claim")
    message_id = new_id()
    win.act(request_id, "messages", "question", message_id=message_id)
    path = f"/requests/{request_id}/read"
    assert wsl.post(path, message_ids=[message_id])[1] == {"read": 0}
    assert mac.reply_kinds() == ["reply"]
    assert wsl.post(path, message_ids=[message_id], force=True)[1] == {"read": 1, "force": True}
    assert mac.reply_kinds() == []
    assert wsl.post(path, message_ids=[message_id], force="yes")[0] == 400
    # A notice for a human stays the UI's.
    message_id = new_id()
    win.act(request_id, "messages", message_id=message_id, target={"audience": "human"})
    assert wsl.post(path, message_ids=[message_id], force=True)[1]["read"] == 0
    assert web_unread(api, request_id) is True
    # Nor is anything read ahead of its time.
    held = mac.send(device="win", not_before=clock.later(3600))
    message_id = new_id()
    win.act(held, "messages", message_id=message_id)
    assert wsl.post(f"/requests/{held}/read", message_ids=[message_id], force=True)[1]["read"] == 0


# --- what the human has to look at ------------------------------------------------------


def attention(api):
    status, payload = api.ui("GET", "/attention")
    assert status == 200, payload
    assert payload["count"] == len(payload["requests"])
    return [(request["id"], request["reasons"]) for request in payload["requests"]]


def test_attention_waiting(api, clock):
    mac = api.device("mac")
    mac.send()
    mac.send(audience="ai")
    held = mac.send(audience="human", not_before=clock.later(3600))
    closed, claimed = mac.send(audience="human"), mac.send(audience="human")
    ui_act(api, closed, "done")
    mac.act(claimed, "claim")
    waiting = mac.send(audience="human")
    assert attention(api) == [(waiting, ["waiting"])]
    clock.sleep(3601)
    assert attention(api) == [(waiting, ["waiting"]), (held, ["waiting"])]


def test_attention_unread(api):
    mac = api.device("mac")
    finished = web_send(api, target={"device": "mac"})
    mac.act(finished, "claim")
    mac.act(finished, "done", "result")
    answered = web_send(api)
    ui_act(api, answered, "messages", target={"device": "mac"})  # told to an AI only
    both = mac.send(audience="human")
    mac.act(both, "messages", "hurry", target={"audience": "human"})
    assert attention(api) == [(both, ["waiting", "unread"]), (finished, ["unread"])]
    request = api.ui("GET", "/attention")[1]["requests"][0]
    assert (request["unread"], request["title"], "body" in request) == (True, "title", False)
    for request_id in (both, finished):
        assert ui_read(api, request_id, last_message(api, request_id)["id"]) == 1
    assert attention(api) == [(both, ["waiting"])]  # reading does not answer it
    ui_act(api, both, "done")
    assert attention(api) == []


def test_attention_is_not_for_devices(api):
    assert api.device("mac").get("/attention")[0] == 404
