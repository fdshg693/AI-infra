import pytest
import repos

EXPECTED = "github.com/fdshg693/ai"


@pytest.mark.parametrize(
    "value",
    [
        "https://github.com/fdshg693/AI.git",
        "https://github.com/fdshg693/AI/",
        "https://token@GitHub.com/fdshg693/AI",
        "git@github.com:fdshg693/AI.git",
        "github.com:fdshg693/AI",
        "ssh://git@github.com/fdshg693/AI.git",
        "ssh://git@ssh.github.com:443/fdshg693/AI.git",
        "github.com/fdshg693/AI",
        "fdshg693/AI",
        " FDSHG693/ai.git ",
    ],
)
def test_same_repository(value):
    assert repos.normalize(value) == EXPECTED


def test_other_hosts():
    assert repos.normalize("https://gitlab.example.com/a/b/c.git") == "gitlab.example.com/a/b/c"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "AI",
        "/Users/me/AI",
        "../AI-tools.git",
        "~/AI",
        "file:///srv/AI.git",
        r"C:\src\AI",
        "C:/src/AI",
        "//server/share",
        "https://github.com/",
        "https://[broken/a/b",
        "github.com/a/../b",
        "owner/na me",
    ],
)
def test_not_a_remote_repository(value):
    assert repos.normalize(value) is None
