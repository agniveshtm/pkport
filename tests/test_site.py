"""Tests for the generated project site (scripts/build-site.py).

The site is "generated, not edited": docs/index.html is a template whose version,
download links, changelog and recent commits all come from the sources that own
them. These tests build it from a fixed payload, prove the page is filled and
safe, and pin the workflow wiring that runs the build.
"""

from __future__ import annotations

import importlib.util
import json
import re
import tomllib
from pathlib import Path

import pytest
import site_fixture

REPO_ROOT = Path(__file__).resolve().parent.parent
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build-site.py"
TEMPLATE = REPO_ROOT / "docs" / "index.html"
PAGES_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "pages.yml"

# The API host must never appear in the page. A compiled pattern, like the
# builder's own guard: a bare substring test on a hostname reads as URL
# sanitization to a scanner, and this is an assertion about generated HTML.
_API_HOST = re.compile(r"api\.github\.com", re.IGNORECASE)


def _load_builder():
    spec = importlib.util.spec_from_file_location("build_site", BUILD_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_site = _load_builder()


@pytest.fixture
def payload_file(tmp_path: Path) -> Path:
    path = tmp_path / "payload.json"
    path.write_text(json.dumps(site_fixture.github_payload()), encoding="utf-8")
    return path


@pytest.fixture
def built(tmp_path: Path, payload_file: Path) -> tuple[str, Path, dict]:
    out = tmp_path / "_site"
    facts = build_site.build(out, TEMPLATE, payload_file)
    return (out / "index.html").read_text(encoding="utf-8"), out, facts


# --- the build itself ---------------------------------------------------------


def test_the_page_shows_the_payload_release_version(built):
    page, _out, _facts = built

    assert f"v{site_fixture.VERSION}" in page
    assert site_fixture.RELEASE_URL in page
    for name in (site_fixture.WHEEL, site_fixture.SDIST, site_fixture.EXE):
        assert name in page
        assert f"{site_fixture.DOWNLOAD_BASE}/{name}" in page


def test_the_version_came_from_the_release_not_from_pyproject(built):
    page, _out, _facts = built
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared = str(pyproject["project"]["version"])
    if declared != site_fixture.VERSION:
        assert f"v{declared}" not in page


def test_the_page_escapes_release_and_commit_text(built):
    page, _out, _facts = built

    assert "<script>alert" not in page
    assert "&lt;script&gt;alert" in page
    assert "<b>bold</b>" not in page
    assert "&lt;b&gt;bold&lt;/b&gt;" in page


def test_drafts_and_prereleases_never_reach_the_page(built):
    page, _out, facts = built

    assert "Draft that must never ship" not in page
    assert "Prerelease that must never ship" not in page
    assert "v2.0.0" not in page
    assert "v1.3.0-rc1" not in page
    assert [release["tag_name"] for release in facts["releases"]] == [
        site_fixture.TAG,
        "v0.9.0",
    ]


def test_changelog_and_commits_are_baked_into_the_page(built):
    page, _out, _facts = built

    assert "Release v0.9.0" in page
    assert "older release line" in page
    assert "abcdef1" in page
    assert "feat(cli): a" in page
    # the commit body is not the subject
    assert "with a body that is not the subject" not in page
    assert "chore: tidy up" in page


def test_every_release_is_a_closed_disclosure(built):
    page, _out, _facts = built

    # both fixture releases carry notes, so each one is a disclosure, closed until clicked
    assert page.count('<details class="log-entry">') == 2
    assert '<details class="log-entry" open' not in page
    # the summary row is the index: name, note count and date, no notes in it
    for name, count in (("Release v1.2.3", "2 notes"), ("Release v0.9.0", "1 note")):
        at = page.index(f'<h3 class="log-name">{name}</h3>')
        summary = page[
            page.rindex('<summary class="log-head">', 0, at) : page.index("</summary>", at)
        ]
        assert f'<h3 class="log-name">{name}</h3>' in summary, name
        assert f'<span class="log-count">{count}</span>' in summary, name
        assert "<time datetime=" in summary, name
        assert "<li>" not in summary, "the notes must stay behind the disclosure"
    # the notes and the per-release source link live in the opened body
    assert '<ul class="log-body">' in page
    assert "older release line" in page
    assert "v0.9.0 on GitHub" in page


def test_a_release_with_no_notes_is_a_plain_row(tmp_path: Path):
    payload = site_fixture.github_payload()
    payload["releases"][1]["body"] = ""
    data = tmp_path / "payload.json"
    data.write_text(json.dumps(payload), encoding="utf-8")

    out = tmp_path / "_site"
    build_site.build(out, TEMPLATE, data)
    page = (out / "index.html").read_text(encoding="utf-8")

    # nothing to open, so no disclosure and no empty panel
    assert page.count('<details class="log-entry">') == 1
    assert '<div class="log-entry log-plain">' in page
    assert "no notes" in page


def test_the_page_carries_no_placeholders_and_no_api_calls(built):
    page, _out, _facts = built

    assert "{{" not in page
    assert "}}" not in page
    assert not _API_HOST.search(page)


def test_only_the_referenced_assets_are_copied(built):
    _page, out, _facts = built

    assert (out / "index.html").is_file()
    assert (out / "assets" / "logo.png").is_file()
    assert (out / "assets" / "logo.ico").is_file()
    for shot in ("listing.png", "picker.png", "picker-filter.png"):
        assert (out / "screenshots" / shot).is_file()
    published = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    assert published == [
        "assets/logo.ico",
        "assets/logo.png",
        "index.html",
        "screenshots/listing.png",
        "screenshots/picker-filter.png",
        "screenshots/picker.png",
    ]


def test_the_template_hardcodes_no_version_or_download_url():
    template = TEMPLATE.read_text(encoding="utf-8")

    assert not re.search(r"\b\d+\.\d+\.\d+\b", template), "a version is typed into the template"
    assert "releases/download" not in template, "a download URL is typed into the template"
    for required in ("{{VERSION_LABEL}}", "{{EXE_URL}}", "{{CHANGELOG_ENTRIES}}", "{{COMMITS}}"):
        assert required in template


def test_every_section_the_issue_names_is_on_the_page(built):
    page, _out, _facts = built

    for heading in (
        "See it run",
        "How it works",
        "Features",
        "Install",
        "CLI reference",
        "TUI keybindings",
        "Scripting",
        "Safety &amp; permissions",
        "FAQ",
        "Explore",
        "Changelog",
    ):
        assert heading in page, heading


def test_the_page_names_every_flag_and_exit_code(built):
    page, _out, _facts = built

    for flag in (
        "--list",
        "--kill",
        "-k",
        "-y",
        "--json",
        "--sort",
        "--wait",
        "--timeout",
        "--protocol",
        "--filter-cwd",
        "--paths",
        "--force",
        "--version",
    ):
        assert flag in page, flag
    for code in ("0", "1", "2", "3"):
        assert f"<td><code>{code}</code></td>" in page


# --- failure paths the builder must refuse ------------------------------------


def test_unknown_placeholder_fails_the_build(payload_file: Path, tmp_path: Path):
    template = tmp_path / "template.html"
    template.write_text("<p>{{NO_SUCH_FACT}}</p>", encoding="utf-8")

    with pytest.raises(build_site.SiteError, match="placeholders the builder cannot fill"):
        build_site.build(tmp_path / "_site", template, payload_file)


def test_leftover_mustache_placeholder_fails_the_build(payload_file: Path, tmp_path: Path):
    template = tmp_path / "template.html"
    template.write_text("<p>{{lowercase}}</p>", encoding="utf-8")

    with pytest.raises(build_site.SiteError, match="unfilled placeholders remain"):
        build_site.build(tmp_path / "_site", template, payload_file)


def test_broken_local_asset_fails_the_build(payload_file: Path, tmp_path: Path):
    template = tmp_path / "template.html"
    template.write_text('<img src="screenshots/missing.png" alt="">', encoding="utf-8")

    with pytest.raises(build_site.SiteError, match="no asset directory provides"):
        build_site.build(tmp_path / "_site", template, payload_file)


def test_broken_in_page_anchor_fails_the_build(payload_file: Path, tmp_path: Path):
    template = tmp_path / "template.html"
    template.write_text('<a href="#nowhere">x</a>', encoding="utf-8")

    with pytest.raises(build_site.SiteError, match="anchor with no target"):
        build_site.build(tmp_path / "_site", template, payload_file)


def test_plaintext_link_fails_the_build(payload_file: Path, tmp_path: Path):
    template = tmp_path / "template.html"
    template.write_text('<a href="http://example.com/">x</a>', encoding="utf-8")

    with pytest.raises(build_site.SiteError, match="plaintext link"):
        build_site.build(tmp_path / "_site", template, payload_file)


def test_api_host_in_the_page_fails_the_build(payload_file: Path, tmp_path: Path):
    template = tmp_path / "template.html"
    template.write_text("<p>calls api.github.com directly</p>", encoding="utf-8")

    with pytest.raises(build_site.SiteError, match="calls the GitHub API from the browser"):
        build_site.build(tmp_path / "_site", template, payload_file)


def test_a_release_without_the_exe_asset_fails(tmp_path: Path):
    payload = site_fixture.github_payload()
    payload["releases"][0]["assets"] = [
        asset for asset in payload["releases"][0]["assets"] if asset["name"] != site_fixture.EXE
    ]
    data = tmp_path / "payload.json"
    data.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(build_site.SiteError, match="Windows executable"):
        build_site.build(tmp_path / "_site", TEMPLATE, data)


def test_no_published_release_fails(tmp_path: Path):
    payload = site_fixture.github_payload()
    payload["releases"] = [release for release in payload["releases"] if release["draft"]]
    data = tmp_path / "payload.json"
    data.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(build_site.SiteError, match="no published release"):
        build_site.build(tmp_path / "_site", TEMPLATE, data)


def test_validate_catches_a_page_missing_the_release_version(built, payload_file: Path):
    page, out, facts = built
    crippled = page.replace(f"v{site_fixture.VERSION}", "v9.9.9")

    problems = build_site.validate(crippled, out, facts)

    assert any("does not show the release version" in problem for problem in problems)
    assert any("download URL is not on the page" in problem for problem in problems)


# --- the command line ---------------------------------------------------------


def test_cli_writes_the_facts_summary(payload_file: Path, tmp_path: Path, capsys):
    out = tmp_path / "_site"
    facts_file = tmp_path / "site-facts.json"

    code = build_site.main(
        ["--out", str(out), "--data", str(payload_file), "--facts", str(facts_file)]
    )

    assert code == 0
    assert f"built-site-version={site_fixture.VERSION}" in capsys.readouterr().out
    summary = json.loads(facts_file.read_text(encoding="utf-8"))
    assert summary["version"] == site_fixture.VERSION
    assert summary["exe_url"].endswith("/" + site_fixture.EXE)


def test_cli_reports_a_failed_build_and_exits_one(tmp_path: Path, capsys):
    data = tmp_path / "payload.json"
    data.write_text(json.dumps({"releases": [], "commits": []}), encoding="utf-8")

    code = build_site.main(["--out", str(tmp_path / "_site"), "--data", str(data)])

    assert code == 1
    assert "build-site:" in capsys.readouterr().err


# --- the workflow that publishes it -------------------------------------------


def test_pages_workflow_triggers_and_permissions():
    workflow = PAGES_WORKFLOW.read_text(encoding="utf-8")

    for trigger in ("release:", "types: [published]", "schedule:", "cron:", "workflow_dispatch:"):
        assert trigger in workflow, trigger
    for path in ("docs/**", "scripts/build-site.py", "pyproject.toml", "src/pkport/assets/**"):
        assert path in workflow, path
    assert "pages: write" in workflow
    assert "id-token: write" in workflow
    assert "contents: read" in workflow


def test_pages_workflow_actions_are_pinned_to_commit_shas():
    workflow = PAGES_WORKFLOW.read_text(encoding="utf-8")
    uses = re.findall(r"uses:\s*(\S+)", workflow)

    assert uses, "the workflow uses no actions?"
    for ref in uses:
        assert re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._/-]+@[0-9a-f]{40}", ref), ref


def test_pages_workflow_smoke_checks_the_live_site():
    workflow = PAGES_WORKFLOW.read_text(encoding="utf-8")

    assert "curl" in workflow
    assert "releases/download" in workflow
    assert "VERSION" in workflow
    assert "needs.build.outputs.version" in workflow
