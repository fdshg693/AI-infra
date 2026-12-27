"""Environments that asked not to be told: dismiss and snooze."""

import mailbox
import pytest
import store
from helpers import AI, TOOLS, new_id
from test_mailbox import HOUR, edit_message, inbox_all, kinds, last_message, ui_act, web_send

REPO = "github.com/fdshg693/ai"
WSL = {"device": "wsl", "repo": REPO}
NO_GIT = {"origin": None, "branch": None}


def seen(session, request_id):
    request = session.get(f"/requests/{request_id}")[1]["request"]
    return {name: request[name] for name in ("version", "message_count")}


def dismiss(session, request_id, scope=None, **fields):
    body = seen(session, request_id) | {"scope": scope or WSL} | fields
    return session.post(f"/requests/{request_id}/dismiss", **body)


def snooze(session, request_id, until, **fields):
    body = seen(session, request_id) | {"message_id": new_id(), "until": until} | fields
    return session.post(f"/requests/{request_id}/snooze", **body)


def undo(session, request_id, **fields):
    return session.post(f"/requests/{request_id}/dismiss", undo=True, **fields)


def ok(result):
    status, payload = result
    assert status == 200, payload
    return payload


def error(result):
    return result[0], result[1]["error"]["code"]


def told(session):
    """What the session is told: the sections with something in them."""

    found = session.inbox()
    names = [name for name in ("open", "claimed", "replies") if found[name]]
    assert all(
        found[f"{name}_total"] == len(found[name]) for name in ("open", "claimed", "replies")
    )
    return names


def hidden(api, request_id):
    records = api.ui("GET", f"/requests/{request_id}")[1]["hidden"]
    return [(record["scope"], record["hides"]) for record in records]


# --- the scope --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("scope", "expected"),
    [
        ({"device": "wsl"}, [True, False, False, False]),
        (WSL, [True, False, False, True]),
        ({"repo": "fdshg693/AI"}, [False, False, False, True]),
        ({"repo": AI, "branch": "b"}, [True, False, True, True]),
        ({"repo": TOOLS}, [True, False, True, True]),
        ({"device": "wsl", "folder": "a"}, [True, False, False, True]),
        ({"device": "wsl", "folder": "x"}, [True, True, True, True]),
    ],
)
def test_scope_decides_who_is_not_told(api, scope, expected):
    a = {"cwd": "/w/a", "root": "/w/a"}
    sessions = [
        api.device("mac", **a),
        api.device("wsl", submodules=[TOOLS], branch="b", **a),
        api.device("wsl", **a),
        api.device("wsl", **(NO_GIT | {"cwd": "/w/b", "root": None})),
    ]
    request_id = sessions[0].send()
    ok(dismiss(sessions[0], request_id, scope))
    assert [request_id in session.open_ids() for session in sessions] == expected


def test_old_client_is_told_what_a_folder_hides(api):
    old, new = api.device("wsl"), api.device("wsl", cwd="/w/a", root="/w/a")
    request_id = old.send()
    ok(dismiss(new, request_id, {"device": "wsl", "folder": "a"}))
    assert (told(new), told(old)) == ([], ["open"])
    # Without a folder it does not matter that the client is old.
    ok(dismiss(new, request_id, {"device": "wsl"}))
    assert (told(new), told(old)) == ([], [])


@pytest.mark.parametrize(
    "scope", [None, {}, [], {"device": None}, {"path": "/a"}, {"audience": "ai"}, {"device": "no"}]
)
def test_scope_is_checked(api, scope):
    mac = api.device("mac")
    request_id = mac.send()
    fields = seen(mac, request_id)
    assert mac.post(f"/requests/{request_id}/dismiss", scope=scope, **fields)[0] == 400


# --- what tells again -------------------------------------------------------------------


def reply_to(target):
    return lambda api, mac, wsl, ids: mac.act(ids[0], "messages", target=target)


def ui_edit(**changes):
    def change(api, mac, wsl, ids):
        body = {"version": seen(mac, ids[0])["version"]} | changes
        return api.ui("PATCH", f"/requests/{ids[0]}", body)

    return change


def ui_edit_message(**changes):
    return lambda api, mac, wsl, ids: edit_message(api, ids[0], ids[1], **changes)


def steps(*actions):
    def change(api, mac, wsl, ids):
        for action in actions:
            result = wsl.act(ids[0], action)
            assert result[0] == 200, result
        return result

    return change


@pytest.mark.parametrize(
    ("status", "change", "expected"),
    [
        # Nothing new for this environment.
        ("open", reply_to({"device": "mac"}), []),
        ("open", reply_to({"audience": "human"}), []),
        ("open", ui_edit(title="new", body="new"), []),
        ("open", ui_edit(target={}, not_before=None), []),  # the values that it has
        ("open", ui_edit_message(body="new"), []),
        ("claimed", reply_to({"device": "mac"}), []),
        ("claimed", ui_edit(target={"device": "wsl"}), []),  # tells nobody
        # A message for it: only that is told, not what was hidden before.
        ("open", reply_to({"device": "wsl"}), ["replies"]),
        ("claimed", reply_to({"device": "wsl"}), ["replies"]),
        # The request waits anew.
        ("open", ui_edit(target={"device": "wsl"}), ["open"]),
        ("open", ui_edit(not_before="2020-01-01T00:00Z"), ["open"]),
        ("claimed", steps("release"), ["open"]),
        ("open", steps("decline", "reopen"), ["open"]),
        # A claim, a claim after another one, and the same claim again.
        ("open", steps("claim"), ["claimed"]),  # the reply survives the claim, still hidden
        ("claimed", steps("release", "claim"), ["claimed"]),
        ("claimed", steps("done", "reopen"), ["claimed", "replies"]),
        # The same message again.
        ("open", ui_edit_message(target={"device": "wsl"}), ["replies"]),
        ("claimed", ui_edit_message(not_before=None), ["replies"]),
    ],
)
def test_what_is_told_again(api, status, change, expected):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id, message_id = mac.send(), new_id()
    if status == "claimed":
        wsl.act(request_id, "claim")
    mac.act(request_id, "messages", message_id=message_id, target={"device": "wsl"})
    assert told(wsl) == [status, "replies"]
    ok(dismiss(wsl, request_id))
    assert told(wsl) == []
    ok(change(api, mac, wsl, (request_id, message_id)))
    assert told(wsl) == expected


def test_reading_the_new_reply_does_not_bring_the_request_back(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id, message_id = mac.send(), new_id()
    ok(dismiss(wsl, request_id))
    mac.act(request_id, "messages", message_id=message_id, target={"device": "wsl"})
    assert told(wsl) == ["replies"]
    assert wsl.post(f"/requests/{request_id}/read", message_ids=[message_id])[1] == {"read": 1}
    assert told(wsl) == []


def test_record_survives_every_kind_of_write(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    ok(dismiss(wsl, request_id))
    issue_id = new_id()
    ok(mac.post("/issues", id=issue_id, title="t"))
    ok(mac.post(f"/requests/{request_id}/issue", issue_id=issue_id))
    ok(ui_edit(body="x")(api, mac, wsl, (request_id,)))
    message_id = new_id()
    mac.act(request_id, "messages", message_id=message_id, target={"device": "mac"})
    ok(edit_message(api, request_id, message_id, target={"device": "mac"}))
    path = f"/requests/{request_id}/messages/{message_id}"
    ok(api.ui("DELETE", path, {"version": seen(mac, request_id)["version"]}))
    assert hidden(api, request_id) == [(WSL, ["open"])]


# --- dismiss ----------------------------------------------------------------------------


def test_dismiss_changes_nothing_else(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    mac.send()
    before = mac.get("/requests")[1]
    result = ok(dismiss(wsl, request_id))
    assert (result["scope"], result["reply"]) == (WSL, None)
    (record,) = result["hidden"]
    assert (record["hides"], record["until"], record["by"]["device"]) == (["open"], None, "wsl")
    assert mac.get("/requests")[1] == before  # the version and the order as well
    assert (kinds(api, request_id), request_id in mac.open_ids()) == ([], True)
    ok(dismiss(wsl, request_id))  # the response was lost
    assert hidden(api, request_id) == [(WSL, ["open"])]


@pytest.mark.parametrize("action", ["messages", "claim"])
def test_what_came_after_the_look_is_not_hidden(api, action):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    old = seen(wsl, request_id)
    mac.act(request_id, action)
    status, payload = dismiss(wsl, request_id, **old)
    assert error((status, payload)) == (409, "version_conflict")
    assert payload["request"]["message_count"] == 1
    fields = old | {"until": "2090-01-01T00:00Z"}
    assert error(snooze(wsl, request_id, **fields)) == (409, "version_conflict")
    for name in old:
        assert dismiss(wsl, request_id, **{name: None})[0] == 400


def test_reply_that_gets_in_between_is_not_hidden(api, monkeypatch):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    fields = seen(wsl, request_id)
    get_notice = store.get_notice

    def late(request_id):
        monkeypatch.setattr(store, "get_notice", get_notice)
        mac.act(request_id, "messages")
        return get_notice(request_id)

    monkeypatch.setattr(store, "get_notice", late)
    assert error(dismiss(wsl, request_id, **fields)) == (409, "version_conflict")
    assert told(wsl) == ["open", "replies"]


def test_hidden_reply_is_returned(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    wsl.act(request_id, "claim")
    wsl.act(request_id, "done", "the result")
    result = ok(dismiss(mac, request_id, {"device": "mac"}))
    assert (result["reply"]["preview"], result["reply"]["kind"]) == ("the result", "done")
    assert told(mac) == []
    # A reply for somebody else is neither hidden nor returned.
    other = mac.send()
    wsl.act(other, "messages")
    result = ok(dismiss(wsl, other))
    assert (result["reply"], result["hidden"][0]["hides"]) == (None, ["open"])
    assert told(mac) == ["open", "replies"]


def test_only_what_is_shown_can_be_hidden(api, clock):
    mac, wsl = api.device("mac"), api.device("wsl")
    nothing = (409, "nothing_to_hide")
    held = mac.send(not_before=clock.later(HOUR))
    wsl.act(held, "messages")
    human, other, closed = mac.send(audience="human"), mac.send(device="mac"), mac.send()
    mac.act(closed, "decline")
    for request_id in (held, human, other, closed):
        assert error(dismiss(wsl, request_id)) == nothing
    assert error(snooze(wsl, held, clock.later(HOUR))) == nothing
    # A reply ahead of its time is told when it comes.
    mac.act(other, "messages", target={"device": "wsl"}, not_before=clock.later(HOUR))
    assert error(dismiss(wsl, other)) == nothing
    # A notice for the human is not hidden either.
    asked = web_send(api)
    wsl.act(asked, "messages")
    assert ok(dismiss(wsl, asked))["hidden"][0]["hides"] == ["open"]
    clock.now += 2 * HOUR
    assert set(wsl.open_ids()) == {held}
    assert told(wsl) == ["open", "replies"]


def test_undo(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    ok(dismiss(wsl, request_id))
    ok(dismiss(wsl, request_id, {"device": "wsl"}))
    result = ok(undo(wsl, request_id, scope=WSL))
    assert (result["removed"], len(result["hidden"])) == (1, 1)
    assert ok(undo(wsl, request_id))["removed"] == 0  # the same scope by default
    assert told(wsl) == []
    assert ok(undo(mac, request_id, scope={"device": "wsl"}))["removed"] == 1
    assert told(wsl) == ["open"]
    assert undo(wsl, request_id, until="2090-01-01T00:00Z")[0] == 400
    assert wsl.post(f"/requests/{request_id}/dismiss", undo="yes")[0] == 400


def test_number_of_records(api, clock, monkeypatch):
    monkeypatch.setattr(mailbox, "MAX_HIDDEN", 2)
    mac = api.device("mac")
    request_id = mac.send()
    ok(dismiss(mac, request_id, {"branch": "a"}, until=clock.later(HOUR)))
    ok(dismiss(mac, request_id, {"branch": "b"}))
    assert error(dismiss(mac, request_id, {"branch": "c"})) == (409, "hidden_full")
    ok(dismiss(mac, request_id, {"branch": "b"}))  # replaces its own
    clock.now += HOUR
    ok(dismiss(mac, request_id, {"branch": "c"}))  # the one that is over goes
    # Records without effect go first of all.
    mac.act(request_id, "claim")
    mac.act(request_id, "release")
    ok(dismiss(mac, request_id, {"branch": "d"}))
    assert [record["scope"] for record in store.get_request(request_id)["hidden"]] == [
        {"branch": "d"}
    ]


def test_every_environment_sees_it_with_the_records(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    mac.act(request_id, "messages")
    ok(dismiss(wsl, request_id))
    found = inbox_all(wsl)
    assert [record["scope"] for record in found["open"][0]["hidden"]] == [WSL]
    assert [record["scope"] for record in found["replies"][0]["hidden"]] == [WSL]
    mac.act(request_id, "messages")
    found = inbox_all(wsl)
    assert (len(found["open"][0]["hidden"]), found["replies"][0]["hidden"]) == (1, [])


# --- for a time -------------------------------------------------------------------------


def test_time_is_over(api, clock):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    ok(dismiss(wsl, request_id, until=clock.later(HOUR)))
    newer = mac.send()
    assert wsl.open_ids() == [newer]
    assert wsl.inbox()["open"][0]["snoozed_until"] is None
    clock.now += HOUR
    first, second = wsl.inbox()["open"]
    assert (first["id"], second["id"]) == (request_id, newer)  # as new as its time
    assert first["snoozed_until"].endswith("Z")
    assert hidden(api, request_id) == []
    assert [request["snoozed_until"] for request in mac.inbox()["open"]] == [None, None]
    # Another environment's record leaves the mark, a new one here replaces it.
    ok(dismiss(mac, request_id, {"device": "mac"}))
    assert wsl.inbox()["open"][0]["snoozed_until"]
    ok(dismiss(wsl, request_id))
    assert wsl.open_ids() == [newer]


def test_until_is_checked(api, clock):
    mac = api.device("mac")
    request_id = mac.send()
    for until in ("2020-01-01T00:00Z", "tomorrow", "2090-01-01T00:00"):
        assert dismiss(mac, request_id, {"device": "mac"}, until=until)[0] == 400
        assert snooze(mac, request_id, until)[0] == 400
    assert snooze(mac, request_id, None)[0] == 400


def test_snooze_a_claimed_request(api, clock):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    wsl.act(request_id, "claim")
    wsl.act(request_id, "messages", "question")
    before = seen(mac, request_id)
    result = ok(snooze(mac, request_id, clock.later(HOUR), body="next week"))  # from anywhere
    assert (result["scope"], result["reply"]) == (WSL, None)
    assert (result["request"]["status"], result["request"]["claimer"]["device"]) == (
        "claimed",
        "wsl",
    )
    assert seen(mac, request_id) == {name: value + 1 for name, value in before.items()}
    message = last_message(api, request_id)
    assert (message["kind"], message["body"], message["target"]) == ("snoozed", "next week", None)
    assert message["until"] == result["hidden"][0]["until"]
    assert message["not_before"] is result["request"]["not_before"] is None
    assert (told(wsl), mac.reply_kinds()) == ([], ["reply"])  # the question stays unread
    clock.now += HOUR
    assert wsl.inbox()["claimed"][0]["snoozed_until"] == message["until"]
    # Put off again, then taken back.
    ok(snooze(wsl, request_id, clock.later(HOUR)))
    assert told(wsl) == []
    assert ok(undo(mac, request_id))["removed"] == 1
    assert told(wsl) == ["claimed"]


def test_snooze_an_open_request(api, clock):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    mac.act(request_id, "messages", "please")
    result = ok(snooze(wsl, request_id, clock.later(HOUR)))
    assert (result["scope"], result["reply"]["preview"]) == (WSL, "please")
    assert (told(wsl), request_id in mac.open_ids()) == ([], True)
    clock.now += HOUR
    assert told(wsl) == ["open", "replies"]
    assert wsl.inbox()["replies"][0]["snoozed_until"]


def test_snooze_without_a_repository(api, clock):
    a = api.device("mac", cwd="/w/a", root=None, **NO_GIT)
    b = api.device("mac", cwd="/w/b", root=None, **NO_GIT)
    request_id = a.send()
    assert ok(snooze(a, request_id, clock.later(HOUR)))["scope"] == {"device": "mac", "folder": "a"}
    assert (told(a), told(b)) == ([], ["open"])
    b.act(request_id, "claim")
    assert ok(snooze(a, request_id, clock.later(HOUR)))["scope"] == {"device": "mac", "folder": "b"}
    assert told(b) == []


def test_snooze_by_an_umbrella_that_claimed_for_its_submodule(api, clock):
    mac = api.device("mac", submodules=[TOOLS])
    request_id = mac.send(repo=TOOLS)
    mac.act(request_id, "claim")
    ok(snooze(mac, request_id, clock.later(HOUR)))
    assert told(mac) == []


def test_snooze_is_refused(api, clock, monkeypatch):
    mac = api.device("mac")
    closed = mac.send()
    mac.act(closed, "decline")
    assert error(snooze(mac, closed, clock.later(HOUR))) == (409, "invalid_state")
    monkeypatch.setattr(mailbox, "MAX_REPLIES", 1)
    request_id = mac.send()
    ok(snooze(mac, request_id, clock.later(HOUR)))
    assert error(snooze(mac, request_id, clock.later(HOUR))) == (409, "thread_full")


def test_resent_snooze(api, clock):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    mac.act(request_id, "messages", "please")
    fields = seen(wsl, request_id) | {"message_id": new_id(), "until": clock.later(HOUR)}
    first = ok(wsl.post(f"/requests/{request_id}/snooze", **fields))
    assert ok(wsl.post(f"/requests/{request_id}/snooze", **fields)) == first
    clock.now += 2 * HOUR
    ok(wsl.post(f"/requests/{request_id}/snooze", **fields))  # even when its time is over
    assert kinds(api, request_id) == ["reply", "snoozed"]
    # The ID belongs to this device and this kind of message.
    assert error(mac.post(f"/requests/{request_id}/snooze", **fields)) == (409, "id_conflict")
    used = wsl.act(request_id, "messages", message_id=fields["message_id"])
    assert error(used) == (409, "id_conflict")


def test_snooze_does_not_change_who_is_answered(api, clock):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    wsl.act(request_id, "claim")
    ok(snooze(wsl, request_id, clock.later(HOUR)))
    wsl.act(request_id, "done")
    assert mac.reply_kinds() == ["done"]
    ui_act(api, request_id, "reopen")
    assert told(wsl) == ["claimed", "replies"]


# --- the web UI -------------------------------------------------------------------------


def test_ui_undoes_but_does_not_dismiss(api):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    path = f"/requests/{request_id}/dismiss"
    fields = seen(mac, request_id) | {"scope": WSL}
    for body in (fields, fields | {"undo": False}, {"undo": True}, {"undo": True, "scope": {}}):
        assert error(api.ui("POST", path, body)) == (400, "invalid")
    ok(dismiss(wsl, request_id))
    for removed in (1, 0):
        assert ok(api.ui("POST", path, {"undo": True, "scope": WSL}))["removed"] == removed
    assert told(wsl) == ["open"]


def test_ui_snoozes_only_what_is_claimed(api, clock):
    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()

    def put_off():
        body = seen(mac, request_id) | {"message_id": new_id(), "until": clock.later(HOUR)}
        return api.ui("POST", f"/requests/{request_id}/snooze", body)

    assert error(put_off()) == (409, "invalid_state")
    wsl.act(request_id, "claim")
    assert ok(put_off())["scope"] == WSL
    assert (told(wsl), last_message(api, request_id)["author"]) == ([], {"kind": "web"})


def test_ui_answer_reaches_the_claimer_only_when_addressed(api):
    """Why ``answerTarget`` of web/js/logic.js names the claimer."""

    mac, wsl = api.device("mac"), api.device("wsl")
    request_id = mac.send()
    wsl.act(request_id, "claim")
    wsl.act(request_id, "messages", "which?", target={"audience": "human"})
    ui_act(api, request_id, "messages")
    assert (mac.reply_kinds(), wsl.reply_kinds()) == (["reply"], [])
    ui_act(api, request_id, "messages", target=WSL | {"audience": "ai"})
    assert (mac.reply_kinds(), wsl.reply_kinds()) == ([], ["reply"])
