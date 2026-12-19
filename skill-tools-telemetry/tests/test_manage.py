import manage


def test_destroyed_includes_replacements():
    plan = {
        "resource_changes": [
            {"address": "a", "change": {"actions": ["create"]}},
            {"address": "b", "change": {"actions": ["update"]}},
            {"address": "c", "change": {"actions": ["delete", "create"]}},
            {"address": "d", "change": {"actions": ["delete"]}},
        ]
    }
    assert manage.destroyed(plan) == ["c", "d"]
    assert manage.destroyed({}) == []


def test_plain_item():
    item = {"pk": {"S": "fb#x"}, "at": {"N": "12"}, "body_truncated": {"BOOL": False}}
    assert manage.plain(item) == {"pk": "fb#x", "at": 12, "body_truncated": False}
