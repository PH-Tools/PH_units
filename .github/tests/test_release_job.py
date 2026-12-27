"""The release decision in ci.yml: which runs release, and at what level.

The same file in honeybee_REVIVE, PH_units, honeybee_ref, PH_ADORB and PH_GH_Component_IO: change all five together.
It is not under tests/ because a change there releases a version.
"""

import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

WORKFLOW = Path(__file__).resolve().parent.parent / "workflows" / "ci.yml"


def _script(step_name, key):
    """The script of one workflow step: 'key' is 'run' for a shell step and 'script' for a JavaScript step."""
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    step = lines.index("      - name: " + step_name)
    start = next(i for i in range(step, len(lines)) if lines[i].strip() == key + ": |") + 1
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = next(
        (i for i in range(start, len(lines)) if lines[i].strip() and not lines[i].startswith(" " * indent)), None
    )
    return textwrap.dedent("\n".join(lines[start:end]))


def _git(folder, *args):
    user = ["-c", "user.name=a", "-c", "user.email=a@example.com", "-c", "commit.gpgsign=false"]
    return subprocess.run(["git", *user, *args], cwd=folder, check=True, capture_output=True, text=True).stdout.strip()


def _sync(tmp_path, commits, event="push", run_for=-1, tag="v1.0.0", diff_fails=False):
    """Run the sync step after 'commits' (each a list of files) landed on a tagged main.

    'run_for' picks the commit that started the run: 0 is the tagged one. Returns the step's outputs and all commits.
    """
    origin, runner, bin_dir = tmp_path / "origin", tmp_path / "runner", tmp_path / "bin"
    shas = []

    def commit(files):
        for name in files:
            (origin / name).parent.mkdir(parents=True, exist_ok=True)
            (origin / name).write_text(name + str(len(shas)))
        _git(origin, "add", "-A")
        _git(origin, "commit", "-q", "-m", "a change")
        shas.append(_git(origin, "rev-parse", "HEAD"))

    _git(tmp_path, "init", "-q", "-b", "main", str(origin))
    commit(["package/model.py"])
    if tag:
        _git(origin, "tag", tag)
    _git(tmp_path, "clone", "-q", str(origin), str(runner))
    for files in commits:
        commit(files)
    bin_dir.mkdir()
    if diff_fails:
        (bin_dir / "git").write_text(f'#!/bin/sh\n[ "$1" = diff ] && exit 128\nexec "{shutil.which("git")}" "$@"\n')
        (bin_dir / "git").chmod(0o755)
    outputs = tmp_path / "outputs"
    outputs.touch()
    env = dict(
        os.environ,
        PATH=f"{bin_dir}:{os.environ['PATH']}",
        GITHUB_SHA=shas[run_for],
        GITHUB_EVENT_NAME=event,
        GITHUB_OUTPUT=str(outputs),
    )
    subprocess.run(["bash", "-e", "-c", _script("Sync to current main", "run")], cwd=runner, env=env, check=True)
    return dict(line.split("=", 1) for line in outputs.read_text().splitlines()), shas


def _releases(*args, **kwargs):
    return "nothing_to_release" not in _sync(*args, **kwargs)[0]


# -- Runs the level script as actions/github-script does, against a GitHub API that knows only COMMITS and PULLS.
NODE_STUB = """
const { SCRIPT, COMMITS, PULLS, EVENT } = JSON.parse(process.env.STUB);
const outputs = {};
const core = { setOutput: (name, value) => { outputs[name] = value; }, info: () => {} };
const context = { eventName: EVENT, repo: { owner: 'o', repo: 'r' }, payload: { after: COMMITS[COMMITS.length - 1] } };
const github = { rest: { repos: {
  compareCommits: async ({ base, head }) => {
    if (base !== 'v1.0.0') throw new Error('unknown base ' + base);
    return { data: { commits: COMMITS.slice(1, COMMITS.indexOf(head) + 1).map(sha => ({ sha })) } };
  },
  listPullRequestsAssociatedWithCommit: async ({ commit_sha }) => ({ data: PULLS[commit_sha] || [] }),
} } };
const AsyncFunction = (async () => {}).constructor;
new AsyncFunction('github', 'context', 'core', SCRIPT)(github, context, core)
  .then(() => console.log(JSON.stringify(outputs)));
"""


def _pull(number, *labels, base="main", merged_at="2026-01-01T00:00:00Z"):
    return {"number": number, "merged_at": merged_at, "base": {"ref": base}, "labels": [{"name": n} for n in labels]}


def _level(tmp_path, commits, pulls, event="push", **kwargs):
    """The release level of a run. 'pulls' gives the pull requests of each commit, the tagged one first.

    No pull request number is in a commit message, as after a squash merge with an edited title.
    """
    outputs, shas = _sync(tmp_path, commits, event=event, **kwargs)
    stub = {
        "SCRIPT": _script("Determine version bump", "script"),
        "COMMITS": shas,
        "PULLS": dict(zip(shas, pulls)),
        "EVENT": event,
    }
    env = dict(
        os.environ,
        STUB=json.dumps(stub),
        NOTHING_TO_RELEASE=outputs.get("nothing_to_release", ""),
        LATEST_TAG=outputs.get("latest_tag", ""),
        HEAD_SHA=outputs.get("head_sha", ""),
    )
    done = subprocess.run(["node", "-e", NODE_STUB], env=env, check=True, capture_output=True, text=True)
    return json.loads(done.stdout)["level"]


@pytest.mark.parametrize(
    "commits, releases",
    [
        ([["package/new.py"], ["docs/guide.md"]], True),  # -- the code merge's own release failed
        ([["planning/a.txt", "context/a.txt"], ["docs/a.png", ".github/tests/a.py", "package/README.md"]], False),
        ([["package/docs/new.py"]], True),
        ([["tests/test_new.py"]], True),
    ],
)
def test_a_push_releases_what_changed_since_the_latest_tag(tmp_path, commits, releases):
    assert _releases(tmp_path, commits) == releases


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
@pytest.mark.parametrize(
    "commits, run_for, releases",
    [
        ([["docs/guide.md"], ["package/new.py"]], 1, False),  # -- the docs run leaves the newer code to its own run
        ([["package/first.py"], ["docs/guide.md"], ["package/second.py"]], 2, False),
        ([["package/first.py"], ["docs/guide.md"], ["package/second.py"]], 3, True),  # -- the newer run releases both
        ([["package/first.py"], ["package/second.py"]], 1, False),  # -- untested code after the run's own commit
        ([["package/first.py"], ["docs/guide.md"]], 1, True),  # -- only docs landed after it
    ],
)
def test_a_run_leaves_code_it_did_not_test_to_that_code_s_own_run(tmp_path, event, commits, run_for, releases):
    assert _releases(tmp_path, commits, event=event, run_for=run_for) == releases


@pytest.mark.parametrize("run_for, releases", [(0, False), (1, True)])
def test_a_manual_run_releases_any_commit_newer_than_the_tag(tmp_path, run_for, releases):
    assert _releases(tmp_path, [["docs/guide.md"]], event="workflow_dispatch", run_for=run_for) == releases


def test_a_run_releases_nothing_if_it_cannot_compare_with_newer_commits(tmp_path):
    assert not _releases(tmp_path, [["package/first.py"], ["docs/guide.md"]], run_for=1, diff_fails=True)


@pytest.mark.parametrize("doubt", [{"tag": ""}, {"diff_fails": True}])
def test_a_push_releases_when_it_cannot_compare_with_the_tag(tmp_path, doubt):
    assert _releases(tmp_path, [["docs/guide.md"]], **doubt)


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_a_label_reaches_the_later_run_that_releases_the_change(tmp_path, event):
    commits, pulls = [["package/first.py"], ["package/second.py"]], [[], [_pull(1, "bump:major")], [_pull(2)]]
    (tmp_path / "first").mkdir()
    assert _level(tmp_path / "first", commits, pulls, event=event, run_for=1) == "none"
    (tmp_path / "second").mkdir()
    assert _level(tmp_path / "second", commits, pulls, event=event, run_for=2) == "major"


@pytest.mark.parametrize(
    "pulls, level",
    [
        ([[], [_pull(1, "bump:minor")]], "minor"),
        ([[], [_pull(1, "bump:minor"), _pull(2, "bump:major")]], "major"),
        ([[], [_pull(1, "bug")]], "patch"),
        ([[], []], "patch"),  # -- a direct push has no pull request
        ([[_pull(1, "bump:major")], []], "patch"),  # -- the tag already released this one
        ([[], [_pull(1, "bump:major", merged_at=None), _pull(2, "bump:major", base="a-branch")]], "patch"),
    ],
)
def test_the_level_is_the_highest_label_merged_since_the_tag(tmp_path, pulls, level):
    assert _level(tmp_path, [["package/new.py"]], pulls) == level


def test_without_a_tag_the_level_comes_from_the_newest_commit(tmp_path):
    assert _level(tmp_path, [["package/new.py"]], [[], [_pull(1, "bump:minor")]], tag="") == "minor"


def test_the_release_job_keeps_every_waiting_run_and_can_read_the_labels():
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    concurrency, permissions, steps = (
        lines.index(name, lines.index("    concurrency:"))
        for name in ("    concurrency:", "    permissions:", "    steps:")
    )
    assert "      queue: max" in lines[concurrency:permissions]
    assert "      pull-requests: read" in lines[permissions:steps]
