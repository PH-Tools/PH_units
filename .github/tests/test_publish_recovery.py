"""The release job in ci.yml: a version whose build, PyPI upload or GitHub Release failed can still be finished.

The same file in honeybee_REVIVE, PH_units, honeybee_ref and PH_ADORB: change all four together.
It is not under tests/ because a change there releases a version.
"""

import importlib.util
import io
import json
import os
import re
import subprocess
import urllib.error

import pytest
from test_release_job import NODE_STUB, WORKFLOW, _git, _script

ROOT = WORKFLOW.parent.parent.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / ".github" / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = _load("is_on_pypi")
release_script = _load("has_github_release")


def _answer(monkeypatch, *types, status=200):
    def urlopen(url, timeout):
        if status != 200:
            raise urllib.error.HTTPError(url, status, "", {}, None)
        return io.StringIO(json.dumps({"urls": [{"packagetype": t} for t in types]}))

    monkeypatch.setattr(script.urllib.request, "urlopen", urlopen)


def test_a_version_with_both_files_is_published(monkeypatch):
    _answer(monkeypatch, "bdist_wheel", "sdist")
    assert script.is_on_pypi("a-package", "2.0.1")


def test_a_missing_or_half_uploaded_version_is_not_published(monkeypatch):
    _answer(monkeypatch, status=404)
    assert not script.is_on_pypi("a-package", "2.0.1")
    _answer(monkeypatch, "bdist_wheel")
    assert not script.is_on_pypi("a-package", "2.0.1")


def test_a_pypi_outage_is_an_error_not_a_missing_version(monkeypatch):
    _answer(monkeypatch, status=503)
    with pytest.raises(urllib.error.HTTPError):
        script.is_on_pypi("a-package", "2.0.1")


def _release_answer(monkeypatch, status=200):
    def urlopen(request, timeout):
        assert request.full_url == "https://api.github.com/repos/owner/repo/releases/tags/v2.0.1"
        assert request.get_header("Authorization") == "Bearer token"
        if status != 200:
            raise urllib.error.HTTPError(request.full_url, status, "", {}, None)
        return io.StringIO("{}")

    monkeypatch.setattr(release_script.urllib.request, "urlopen", urlopen)


@pytest.mark.parametrize("status, found", [(200, True), (404, False)])
def test_a_github_release_is_found_only_if_github_has_it(monkeypatch, status, found):
    _release_answer(monkeypatch, status=status)
    assert release_script.has_github_release("v2.0.1", "owner/repo", "token") is found


def test_a_github_outage_is_an_error_not_a_missing_release(monkeypatch):
    _release_answer(monkeypatch, status=503)
    with pytest.raises(urllib.error.HTTPError):
        release_script.has_github_release("v2.0.1", "owner/repo", "token")


@pytest.mark.parametrize(
    "event, attempt, tag, on_pypi, has_release, expected",
    [
        ("push", 1, "v2.0.1", "false", "false", ""),  # -- PyPI may not list a version it just received
        ("push", 1, "v2.0.1", None, None, ""),  # -- asks neither, so an outage cannot stop a normal push
        ("push", 2, "v2.0.1", "false", "false", "v2.0.1"),
        ("workflow_dispatch", 1, "v2.0.1", "false", "false", "v2.0.1"),
        ("workflow_dispatch", 1, "v2.0.1", "false", None, "v2.0.1"),  # -- GitHub is not asked: the run makes it anyway
        ("push", 2, "v2.0.1", "true", "false", "v2.0.1"),  # -- only the GitHub Release is missing
        ("workflow_dispatch", 1, "v2.0.1", "true", "false", "v2.0.1"),
        ("push", 2, "v2.0.1", "true", "true", ""),
        ("workflow_dispatch", 1, "v2.0.1", "true", "true", ""),
        ("workflow_dispatch", 1, "", "false", "false", ""),  # -- nothing was ever released
        ("workflow_dispatch", 1, "v2.0.1", None, "true", "stops"),  # -- PyPI is down
        ("workflow_dispatch", 1, "v2.0.1", "true", None, "stops"),  # -- GitHub is down
        ("push", 2, "v2.0.1", "true", None, "stops"),
    ],
)
def test_only_a_manual_run_or_a_re_run_finds_an_unfinished_release(
    tmp_path, event, attempt, tag, on_pypi, has_release, expected
):
    name = re.search(r'^name = "(.+)"$', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.MULTILINE).group(1)
    output, python = tmp_path / "output", tmp_path / "python"
    output.touch()
    # -- Stands in for both scripts, and answers only for this repository's own package and the latest tag.
    pypi_reply, release_reply = ("exit 1" if a is None else f"echo {a}" for a in (on_pypi, has_release))
    python.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f'  ".github/scripts/is_on_pypi.py {name} 2.0.1") {pypi_reply} ;;\n'
        f'  ".github/scripts/has_github_release.py v2.0.1") {release_reply} ;;\n'
        "  *) exit 2 ;;\n"
        "esac\n"
    )
    python.chmod(0o755)
    env = dict(
        os.environ,
        PATH=f"{tmp_path}:{os.environ['PATH']}",
        LATEST_TAG=tag,
        GITHUB_EVENT_NAME=event,
        GITHUB_RUN_ATTEMPT=str(attempt),
        GITHUB_OUTPUT=str(output),
    )
    done = subprocess.run(["bash", "-e", "-c", _script("Find a tag whose release is not finished", "run")], env=env)
    assert ("stops" if done.returncode else output.read_text().strip().replace("tag=", "")) == expected


def test_a_run_that_publishes_an_existing_tag_makes_no_new_version():
    stub = {"SCRIPT": _script("Determine version bump", "script"), "COMMITS": ["a", "b"], "PULLS": {}, "EVENT": "push"}
    env = dict(os.environ, STUB=json.dumps(stub), LATEST_TAG="v1.0.0", HEAD_SHA="b", UNPUBLISHED_TAG="v1.0.0")
    done = subprocess.run(["node", "-e", NODE_STUB], env=env, check=True, capture_output=True, text=True)
    assert json.loads(done.stdout)["level"] == "none"


@pytest.mark.parametrize("tagged_version, exit_code", [("2.0.1", 0), ("2.0.0", 1)])
def test_an_unpublished_tag_is_built_from_the_tag_and_only_if_it_holds_that_version(
    tmp_path, tagged_version, exit_code
):
    _git(tmp_path, "init", "-q", "-b", "main")
    for version in (tagged_version, "2.0.2"):
        (tmp_path / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n')
        _git(tmp_path, "add", "-A")
        _git(tmp_path, "commit", "-q", "-m", version)
    _git(tmp_path, "tag", "v2.0.1", "HEAD~1")
    done = subprocess.run(
        ["bash", "-e", "-c", _script("Check out the unpublished tag", "run")],
        cwd=tmp_path,
        env=dict(os.environ, TAG="v2.0.1"),
    )
    assert done.returncode == exit_code
    assert _git(tmp_path, "rev-parse", "HEAD") == _git(tmp_path, "rev-parse", "v2.0.1")


def _steps():
    """The name of each step of the release job, in order, with its lines."""
    text = WORKFLOW.read_text(encoding="utf-8")
    parts = text[text.index("  bump-and-release:") :].split("\n      - name: ")[1:]
    return {part.splitlines()[0]: part for part in parts}


def test_the_package_is_built_before_the_tag_is_pushed():
    names = list(_steps())
    assert names.index("Check out the unpublished tag") < names.index("Build package")
    assert names.index("Build package") < names.index("Push version commit and tag") < names.index("Publish to PyPI")


def test_an_unpublished_tag_is_built_and_published_but_not_pushed():
    steps = _steps()
    new, recovery = "steps.bump_level.outputs.level != 'none'", "steps.unpublished.outputs.tag != ''"
    for name in ("Build package", "Publish to PyPI", "Create GitHub Release"):
        assert f"\n        if: {new} || {recovery}\n" in steps[name]
    assert f"\n        if: {new}\n" in steps["Push version commit and tag"]
    assert "skip-existing: ${{ " + recovery + " }}" in steps["Publish to PyPI"]
    assert f"\n        if: {recovery}\n" in steps["Check out the unpublished tag"]


@pytest.mark.parametrize(
    "step, line",
    [
        ("Find a tag whose release is not finished", "id: unpublished"),
        ("Find a tag whose release is not finished", "LATEST_TAG: ${{ steps.sync.outputs.latest_tag }}"),
        ("Find a tag whose release is not finished", "GH_TOKEN: ${{ github.token }}"),
        ("Determine version bump", "UNPUBLISHED_TAG: ${{ steps.unpublished.outputs.tag }}"),
        ("Check out the unpublished tag", "TAG: ${{ steps.unpublished.outputs.tag }}"),
        (
            "Create GitHub Release",
            "tag_name: ${{ steps.unpublished.outputs.tag || format('v{0}', steps.bump.outputs.new_version) }}",
        ),
    ],
)
def test_the_unpublished_tag_reaches_each_step_that_needs_it(step, line):
    assert line in [text.strip() for text in _steps()[step].splitlines()]


def test_no_step_of_the_release_job_ignores_a_failure():
    assert "continue-on-error" not in WORKFLOW.read_text(encoding="utf-8")
