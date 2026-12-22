import issues
import pytest
import store
from helpers import new_id


def create_issue(session, title="issue", **fields):
    status, payload = session.post("/issues", id=new_id(), title=title, **fields)
    assert status == 200, payload
    return payload["issue"]["id"]


def link(session, request_id, issue_id):
    return session.post(f"/requests/{request_id}/issue", issue_id=issue_id)


def send_in(session, issue_id, **fields):
    body = {"id": new_id(), "title": "t", "body": "b", "issue_id": issue_id} | fields
    return session.post("/requests", **body)


def members(session, issue_id):
    status, payload = session.get(f"/issues/{issue_id}")
    assert status == 200, payload
    return [request["id"] for request in payload["requests"]]


def request_of(session, request_id):
    return session.get(f"/requests/{request_id}")[1]["request"]


def count(issue_id):
    return store.get_issue(issue_id)["member_count"]


@pytest.fixture
def mac(api):
    return api.device("mac")


# --- the issue itself -------------------------------------------------------------------


def test_create_list_and_show(api, mac):
    first = create_issue(mac, "first", body="text")
    second = api.ui("POST", "/issues", {"id": new_id(), "title": "second"})[1]["issue"]
    assert (second["sender"], second["body"], second["status"]) == ({"kind": "web"}, "", "open")
    for listed in (mac.get("/issues")[1], api.ui("GET", "/issues")[1]):
        assert [issue["title"] for issue in listed["issues"]] == ["second", "first"]
        assert listed["issues"][1]["preview"] == "text"
        assert listed["issues"][1]["sender"]["device"] == "mac"
        assert "body" not in listed["issues"][1]
    shown = mac.get(f"/issues/{first}")[1]
    assert (shown["issue"]["body"], shown["requests"]) == ("text", [])
    assert mac.get(f"/issues/{new_id()}")[0] == 404


def test_list_pages_across_statuses(mac):
    ids = [create_issue(mac) for _ in range(5)]
    mac.patch(f"/issues/{ids[1]}", version=1, status="closed")
    found, cursor = [], ""
    while cursor is not None:
        page = mac.get("/issues", limit="2", cursor=cursor)[1]
        found += [issue["id"] for issue in page["issues"]]
        cursor = page["next_cursor"]
    assert found == [ids[1], ids[4], ids[3], ids[2], ids[0]]
    closed = mac.get("/issues", status="closed")[1]["issues"]
    assert [issue["id"] for issue in closed] == [ids[1]]
    for query in ({"status": "done"}, {"limit": "0"}, {"cursor": "x" * 101}):
        assert mac.get("/issues", **query)[0] == 400


def test_issues_are_no_requests(mac):
    issue_id = create_issue(mac)
    assert mac.get("/requests")[1]["requests"] == []
    assert mac.get(f"/requests/{issue_id}")[0] == 404


def test_resent_issue(api, mac):
    body = {"id": new_id(), "title": "t"}
    assert mac.post("/issues", **body)[0] == mac.post("/issues", **body)[0] == 200
    status, payload = api.device("wsl").post("/issues", **body)
    assert (status, payload["error"]["code"]) == (409, "id_conflict")


def test_edit(api, mac):
    issue_id = create_issue(mac, body="old")
    path = f"/issues/{issue_id}"
    status, payload = api.device("wsl").patch(path, version=1, title="new", body="text")
    assert status == 200
    assert (payload["issue"]["title"], payload["issue"]["version"]) == ("new", 2)
    assert mac.get("/issues")[1]["issues"][0]["preview"] == "text"
    status, payload = api.ui("PATCH", path, {"version": 1, "status": "closed"})
    assert (status, payload["error"]["code"]) == (409, "version_conflict")
    assert payload["issue"]["version"] == 2
    assert api.ui("PATCH", path, {"version": 2, "status": "closed", "body": ""})[0] == 200
    assert mac.get(path)[1]["issue"]["status"] == "closed"
    for body in ({}, {"status": "done"}, {"title": " "}, {"body": None, "title": 1}):
        assert mac.patch(path, version=3, **body)[0] == 400
    assert mac.patch(path, title="x")[0] == 400
    assert mac.patch(f"/issues/{new_id()}", version=1, title="x")[0] == 404


def test_an_edit_keeps_a_request_that_joins_meanwhile(mac, monkeypatch):
    issue_id, request_id = create_issue(mac), mac.send()
    update = store.update_issue

    def join_first(before, changes):
        assert link(mac, request_id, issue_id)[0] == 200
        return update(before, changes)

    monkeypatch.setattr(store, "update_issue", join_first)
    assert mac.patch(f"/issues/{issue_id}", version=1, title="new")[0] == 200
    assert (count(issue_id), members(mac, issue_id)) == (1, [request_id])


# --- requests of an issue ---------------------------------------------------------------


def test_link_move_and_unlink(api, mac):
    first, second = create_issue(mac), create_issue(mac)
    request_id = mac.send()
    assert request_of(mac, request_id)["issue_id"] is None
    status, payload = link(mac, request_id, first)
    assert status == 200
    assert (payload["request"]["issue_id"], payload["request"]["version"]) == (first, 2)
    # The same again changes nothing.
    assert link(mac, request_id, first)[1]["request"]["version"] == 2
    assert (count(first), members(mac, first)) == (1, [request_id])

    assert api.ui("POST", f"/requests/{request_id}/issue", {"issue_id": second})[0] == 200
    assert (count(first), count(second)) == (0, 1)
    assert (members(mac, first), members(mac, second)) == ([], [request_id])
    assert mac.get("/requests")[1]["requests"][0]["issue_id"] == second
    assert mac.inbox()["open"][0]["issue_id"] == second

    assert link(mac, request_id, None)[1]["request"]["issue_id"] is None
    assert (count(second), members(mac, second)) == (0, [])


def test_refused_links(mac):
    request_id, issue_id = mac.send(), create_issue(mac)
    assert mac.post(f"/requests/{request_id}/issue")[0] == 400
    assert link(mac, request_id, "x")[0] == 400
    assert link(mac, request_id, new_id())[0] == 404
    assert link(mac, new_id(), issue_id)[0] == 404
    assert request_of(mac, request_id)["issue_id"] is None
    assert count(issue_id) == 0


def test_the_issue_stays_through_other_changes(api, mac):
    issue_id = create_issue(mac)
    request_id = send_in(mac, issue_id)[1]["request"]["id"]
    mac.act(request_id, "claim")
    mac.act(request_id, "messages")
    version = request_of(mac, request_id)["version"]
    edited = api.ui("PATCH", f"/requests/{request_id}", {"version": version, "title": "new"})
    assert edited[1]["request"]["issue_id"] == issue_id
    assert (count(issue_id), members(mac, issue_id)) == (1, [request_id])


def test_a_closed_issue_takes_requests(mac):
    issue_id = create_issue(mac)
    mac.patch(f"/issues/{issue_id}", version=1, status="closed")
    assert send_in(mac, issue_id)[0] == 200
    assert len(members(mac, issue_id)) == 1


def test_detail_shows_requests_as_the_list_does(api, mac):
    issue_id = create_issue(mac)
    old, new = (send_in(mac, issue_id)[1]["request"]["id"] for _ in range(2))
    mac.act(old, "messages", target={"audience": "human"})
    found = api.ui("GET", f"/issues/{issue_id}")[1]["requests"]
    assert [(request["id"], request["unread"]) for request in found] == [(old, True), (new, False)]
    assert found == api.ui("GET", "/requests")[1]["requests"]
    assert "unread" not in mac.get(f"/issues/{issue_id}")[1]["requests"][0]


def test_create_in_an_issue(api, mac):
    issue_id, request_id = create_issue(mac), new_id()
    status, payload = send_in(mac, issue_id, id=request_id)
    assert (status, payload["request"]["issue_id"]) == (200, issue_id)
    assert send_in(mac, issue_id, id=request_id)[0] == 200
    assert (count(issue_id), members(mac, issue_id)) == (1, [request_id])
    status, payload = send_in(api.device("wsl"), issue_id, id=request_id)
    assert (status, payload["error"]["code"]) == (409, "id_conflict")
    missing = new_id()
    assert send_in(mac, new_id(), id=missing)[0] == 404
    assert mac.get(f"/requests/{missing}")[0] == 404
    assert send_in(mac, "x")[0] == 400
    # The resend of a request whose issue is gone by now
    assert api.ui("DELETE", f"/issues/{issue_id}")[0] == 200
    assert send_in(mac, issue_id, id=request_id)[1]["request"]["issue_id"] is None


def test_an_issue_deleted_in_between(mac, monkeypatch):
    """The transaction refuses what the check before it still allowed."""

    issue_id, request_id = create_issue(mac), mac.send()
    seen = store.get_issue(issue_id)
    store.delete_issue(issue_id)
    answers = [seen, None]
    monkeypatch.setattr(store, "get_issue", lambda _: answers.pop(0))
    assert link(mac, request_id, issue_id)[0] == 404
    answers[:] = [seen, None]
    assert send_in(mac, issue_id)[0] == 404
    assert store.member_ids(issue_id) == []
    assert request_of(mac, request_id)["issue_id"] is None


# --- limit and expiry -------------------------------------------------------------------


def test_full_issue(mac, monkeypatch):
    monkeypatch.setattr(store, "MAX_MEMBERS", 2)
    issue_id, extra = create_issue(mac), mac.send()
    first = send_in(mac, issue_id)[1]["request"]["id"]
    assert send_in(mac, issue_id)[0] == 200
    for status, payload in (link(mac, extra, issue_id), send_in(mac, issue_id)):
        assert (status, payload["error"]["code"]) == (409, "issue_full")
    assert (count(issue_id), len(members(mac, issue_id))) == (2, 2)
    link(mac, first, None)
    assert link(mac, extra, issue_id)[0] == 200


def test_expired_requests_make_room(api, mac, clock, monkeypatch):
    monkeypatch.setattr(store, "MAX_MEMBERS", 2)
    issue_id = create_issue(mac)
    expired, live = (send_in(mac, issue_id)[1]["request"]["id"] for _ in range(2))
    mac.act(expired, "done")
    clock.now += 91 * 86_400
    assert members(mac, issue_id) == [live]
    assert (count(issue_id), send_in(mac, issue_id)[0]) == (2, 200)
    assert (count(issue_id), len(store.member_ids(issue_id))) == (2, 2)
    # Not counted down a second time
    assert api.ui("DELETE", f"/requests/{expired}")[0] == 200
    assert count(issue_id) == 2


def member_expiry(issue_id, request_id):
    return store._item(f"issue#{issue_id}", f"request#{request_id}").get("expires_at")


def test_the_member_expires_with_its_request(mac):
    issue_id, other = create_issue(mac), create_issue(mac)
    request_id = send_in(mac, issue_id)[1]["request"]["id"]
    assert member_expiry(issue_id, request_id) is None
    mac.act(request_id, "done")
    expires_at = request_of(mac, request_id)["expires_at"]
    assert expires_at and member_expiry(issue_id, request_id) == expires_at
    link(mac, request_id, other)
    assert member_expiry(other, request_id) == expires_at
    mac.act(request_id, "reopen")
    assert member_expiry(other, request_id) is None


# --- deletion ---------------------------------------------------------------------------


def test_deleting_a_request_leaves_the_issue(api, mac):
    issue_id = create_issue(mac)
    request_id = send_in(mac, issue_id)[1]["request"]["id"]
    assert api.ui("DELETE", f"/requests/{request_id}")[0] == 200
    assert (count(issue_id), store.member_ids(issue_id)) == (0, [])
    assert store.partition(request_id) == []


def test_deleting_an_issue_keeps_its_requests(api, mac):
    issue_id = create_issue(mac)
    ids = [send_in(mac, issue_id)[1]["request"]["id"] for _ in range(2)]
    assert mac.api.raw("DELETE", f"/api/device/issues/{issue_id}", {}, mac.headers())[0] == 405
    status, payload = api.ui("DELETE", f"/issues/{issue_id}")
    assert (status, payload) == (200, {"deleted": issue_id, "remaining": 0})
    assert mac.get(f"/issues/{issue_id}")[0] == 404
    assert store.member_ids(issue_id) == []
    assert [request_of(mac, request_id)["issue_id"] for request_id in ids] == [None, None]
    assert api.ui("DELETE", f"/issues/{issue_id}")[0] == 200


def test_interrupted_deletion(api, mac, monkeypatch):
    issue_id, other = create_issue(mac), create_issue(mac)
    moved, deleted, swept = (send_in(mac, issue_id)[1]["request"]["id"] for _ in range(3))
    with monkeypatch.context() as patch:
        patch.setattr(issues, "SWEEP_SECONDS", -1)
        assert api.ui("DELETE", f"/issues/{issue_id}")[1]["remaining"] == 3
    # Requests that name a deleted issue still work.
    assert request_of(mac, swept)["issue_id"] == issue_id
    assert link(mac, moved, other)[0] == 200
    assert api.ui("DELETE", f"/requests/{deleted}")[0] == 200
    assert store.member_ids(issue_id) == [swept]
    assert api.ui("DELETE", f"/issues/{issue_id}")[1]["remaining"] == 0
    assert request_of(mac, swept)["issue_id"] is None
    assert members(mac, other) == [moved]
