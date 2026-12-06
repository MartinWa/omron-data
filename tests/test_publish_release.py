"""Release publishing: the tag must be stable, tested on main, and never promoted downwards."""

import re
import sys
from pathlib import Path

import pytest

from tools import publish_release

ROOT = Path(__file__).resolve().parents[1]
CHECK_STEP = "        id: release\n"
RELEASE_STEP = "        id: github-release\n"


def workflow() -> str:
    return (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")


def promote_workflow() -> str:
    return (ROOT / ".github/workflows/promote-latest.yml").read_text(encoding="utf-8")


def step(text: str, identifier: str) -> str:
    marker = text.index(identifier)
    start = text.rindex("      - name:", 0, marker)
    end = text.find("\n      - name:", marker)
    return text[start:] if end == -1 else text[start:end]


def release(tag, *, draft=False, prerelease=False):
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease}


class FakeResult:
    def __init__(self, stdout="[]", returncode=0):
        self.stdout = stdout
        self.stderr = ""
        self.returncode = returncode


class FakeClock:
    def __init__(self, *values):
        self.values = list(values)

    def __call__(self):
        return self.values.pop(0)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1.2.3", (1, 2, 3)),
        ("0.10.14", (0, 10, 14)),
        ("v1.2.3", None),
        ("1.2", None),
        ("1.2.3-rc1", None),
        ("01.2.3", None),
        ("", None),
        (None, None),
        (123, None),
    ],
)
def test_version_number_accepts_only_a_stable_tag(value, expected):
    assert publish_release.version_number(value) == expected


def test_wait_for_ci_run_returns_when_ci_concludes(monkeypatch):
    runs = [
        {"conclusion": None},
        {"conclusion": None},
        {"conclusion": "success"},
    ]
    monkeypatch.setattr(publish_release, "read_ci_run", lambda commit: runs.pop(0))
    slept = []

    run = publish_release.wait_for_ci_run(
        "abc123",
        wait_seconds=60,
        poll_seconds=5,
        sleep=slept.append,
        monotonic=FakeClock(0, 5, 10),
    )

    assert run == {"conclusion": "success"}
    assert slept == [5, 5]


def test_wait_for_ci_run_gives_up_at_the_deadline(monkeypatch):
    monkeypatch.setattr(publish_release, "read_ci_run", lambda commit: {"conclusion": None})
    slept = []

    run = publish_release.wait_for_ci_run(
        "abc123",
        wait_seconds=60,
        poll_seconds=5,
        sleep=slept.append,
        monotonic=FakeClock(0, 60),
    )

    assert run == {"conclusion": None}
    assert slept == []


def test_wait_for_ci_run_tolerates_a_run_that_does_not_exist_yet(monkeypatch):
    runs = [None, {"conclusion": "success"}]
    monkeypatch.setattr(publish_release, "read_ci_run", lambda commit: runs.pop(0))

    run = publish_release.wait_for_ci_run(
        "abc123",
        wait_seconds=60,
        poll_seconds=5,
        sleep=lambda seconds: None,
        monotonic=FakeClock(0, 5),
    )

    assert run == {"conclusion": "success"}


def test_validate_source_rejects_a_commit_whose_ci_did_not_pass(monkeypatch):
    monkeypatch.setattr(publish_release, "read_command", lambda *arguments: "abc123")
    monkeypatch.setattr(
        publish_release.subprocess, "run", lambda *arguments, **options: FakeResult()
    )
    monkeypatch.setattr(
        publish_release,
        "wait_for_ci_run",
        lambda commit: {
            "conclusion": "failure",
            "headSha": "abc123",
            "headBranch": "main",
            "event": "push",
        },
    )

    with pytest.raises(ValueError, match="successful CI push run on main"):
        publish_release.validate_source("1.0.0", tag_created="true")


def test_validate_source_rejects_a_tag_that_is_not_new():
    with pytest.raises(ValueError, match="must be new"):
        publish_release.validate_source("1.0.0", tag_created="false")


def test_read_ci_run_asks_for_the_push_run_on_main(monkeypatch):
    calls = []

    def capture(*arguments):
        calls.append(arguments)
        return "[]"

    monkeypatch.setattr(publish_release, "read_command", capture)

    assert publish_release.read_ci_run("abc123") is None
    arguments = calls[0]

    assert arguments[:2] == ("gh", "run")
    for required in ("--workflow", "ci.yml", "--branch", "main", "--event", "push"):
        assert required in arguments
    assert "abc123" in arguments


def test_check_never_writes_a_release(monkeypatch, tmp_path):
    output = tmp_path / "github-output"
    output.write_text("", encoding="utf-8")
    recorded = []

    def record(*arguments, **options):
        recorded.append(arguments)
        return FakeResult()

    monkeypatch.setattr(publish_release, "validate_source", lambda tag, *, tag_created: "abc123")
    monkeypatch.setattr(publish_release.subprocess, "run", record)
    monkeypatch.setattr(sys, "argv", ["publish_release.py", "--check"])
    monkeypatch.setenv("RELEASE_TAG", "1.2.3")
    monkeypatch.setenv("GITHUB_REPOSITORY", "octo/omron-data")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    publish_release.main()

    written = output.read_text(encoding="utf-8")

    assert "version=1.2.3\n" in written
    assert "commit=abc123\n" in written
    assert not [call for call in recorded if call[:2] == ("gh", "release")]


def test_release_plan_creates_the_first_release_with_generated_notes():
    arguments, latest = publish_release.release_plan("1.2.3", [])

    assert arguments == [
        "create",
        "1.2.3",
        "--verify-tag",
        "--title",
        "1.2.3",
        "--generate-notes",
        "--latest=true",
    ]
    assert latest is True


def test_release_plan_does_not_promote_a_lower_version():
    arguments, latest = publish_release.release_plan("1.2.2", [release("1.2.3")])

    assert "--generate-notes" in arguments
    assert arguments[-1] == "--latest=false"
    assert latest is False


def test_release_plan_completes_an_existing_draft():
    arguments, latest = publish_release.release_plan("1.2.3", [release("1.2.3", draft=True)])

    assert arguments == ["edit", "1.2.3", "--draft=false", "--verify-tag", "--latest=true"]
    assert latest is True


def test_release_plan_leaves_an_already_published_release_alone():
    arguments, latest = publish_release.release_plan("1.2.3", [release("1.2.3")])

    assert arguments == []
    assert latest is True


def test_the_workflow_creates_the_release_for_the_tag_it_published():
    text = workflow()
    check = step(text, CHECK_STEP)

    assert "run: python3 tools/publish_release.py --check" in check
    assert "run: python3 tools/publish_release.py\n" in step(text, RELEASE_STEP)
    assert text.index(CHECK_STEP) < text.index(RELEASE_STEP)
    assert text.find("- name:", text.index(RELEASE_STEP)) == -1
    assert "if: ${{ !github.event.deleted }}" in text
    assert "contents: write" in text
    assert "actions: read" in text
    assert "fetch-depth: 0" in text


def test_the_release_script_inherits_the_tag_created_flag_from_the_job():
    text = workflow()
    job_environment = text[text.index("\n    env:") : text.index("\n    steps:")]

    assert "TAG_CREATED: ${{ github.event.created }}" in job_environment
    assert text.count("python3 tools/publish_release.py") == 2


def test_the_release_publishes_the_version_and_leaves_latest_alone():
    text = workflow()
    promote = step(text, "        id: push\n")

    assert 'docker buildx imagetools create --tag "$IMAGE:$VERSION" "$IMAGE@$DIGEST"' in promote
    assert 'if [ "$promoted" != "$DIGEST" ]; then' in promote
    assert '--tag "$IMAGE:latest"' not in text, "latest belongs to the default-branch workflow"
    assert "$NEWEST" not in text, "nothing left to decide which version carries latest"


def test_the_reconciliation_and_the_release_share_one_concurrency_group():
    group = re.compile(r"^\s+group: (\S+)$", re.MULTILINE)

    release = group.search(workflow()).group(1)
    reconcile = group.search(promote_workflow()).group(1)

    assert release == reconcile, "a reconciliation must not interleave with a release run"
    assert "cancel-in-progress: false" in workflow()
    assert "cancel-in-progress: false" in promote_workflow()
    assert "queue: max" in workflow(), "one pending slot would let a reconcile cancel a release"
    assert "queue: max" in promote_workflow()


RECONCILE_STEP = """        id: reconcile
"""


def test_the_reconciliation_runs_from_the_default_branch_after_every_release():
    text = promote_workflow()

    assert (
        """  workflow_run:
    workflows: ["Release image"]
    types: [completed]
"""
        in text
    )
    assert (
        """  workflow_dispatch:
"""
        in text
    ), "a missed release run is repaired by a deliberate manual run, never by a timer"
    assert "schedule:" not in text, "a timer in the shared group could cancel a release run"
    assert "event_name != 'workflow_run'" in text, "a manual run must not be skipped as a fork"
    assert "group: release-image" in text
    assert "packages: write" in text
    assert (
        """    permissions:
      contents: read
      packages: write
    steps:
"""
        in text
    ), "the registry write belongs to the reconcile job, not to the whole workflow"
    assert "head_repository.full_name == github.repository" in text


def test_the_reconciliation_compares_with_the_highest_version_before_moving_latest():
    reconcile = step(promote_workflow(), RECONCILE_STEP)
    highest = reconcile.index("sort -V | tail -n 1")
    compare = reconcile.index('if [ "$latest" = "$digest" ]')
    move = reconcile.index('docker buildx imagetools create --tag "$IMAGE:latest" "$IMAGE@$digest"')

    assert highest < compare < move, "latest is re-pointed only at the highest version"
    assert "already points at" in reconcile, "a second run must leave a settled tag alone"
    assert reconcile.count("imagetools create") == 1, "one registry write, so a re-run is a no-op"
