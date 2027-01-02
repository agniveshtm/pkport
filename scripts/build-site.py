#!/usr/bin/env python3
"""Build the pkport project site from the sources that already own its facts.

The page is *generated*, never hand-edited: `docs/index.html` is a template with
`{{PLACEHOLDER}}` markers and this script fills them, then writes the finished
page and its assets into an output directory (`_site/` by default) ready to
upload to GitHub Pages.

Where each fact comes from - one owner per fact, so nothing on the page can
drift from the product:

* the latest GitHub release: version, tag, date, download URLs and file sizes of
  the wheel, the sdist and the Windows `.exe`;
* every published release and the recent commits: the changelog and the
  "recent activity" list, baked into the HTML so the page reads complete with
  JavaScript disabled and makes no client-side API calls;
* `pyproject.toml`: the runtime dependencies and the Python floor.

Usage:

    uv run python scripts/build-site.py [--out _site] [--data fixture.json]
                                        [--template docs/index.html]
                                        [--facts site-facts.json]

`--data` reads the GitHub payload from a JSON file instead of the API (tests
use it); without it the script calls the GitHub REST API, authenticated with
`GITHUB_TOKEN`/`GH_TOKEN` when either is set.
"""

from __future__ import annotations

import argparse
import html
import http.client
import json
import os
import re
import shutil
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
REPO = "agniveshtm/pkport"
API_HOST = "api.github.com"
API_ROOT = f"/repos/{REPO}"
RELEASES_URL = f"https://github.com/{REPO}/releases"
REPO_URL = f"https://github.com/{REPO}"
DEFAULT_TEMPLATE = REPO_ROOT / "docs" / "index.html"
DEFAULT_OUT = REPO_ROOT / "_site"

# In-repo paths the template refers to, and the prefix each is rewritten to
# beside the deployed page. The logo is copied from the package's own artwork so
# nothing is duplicated in the repository; the screenshots are captured from
# real terminal runs and live in docs/screenshots/.
ASSET_SOURCES: tuple[tuple[str, str, Path], ...] = (
    ("../src/pkport/assets/", "assets/", REPO_ROOT / "src" / "pkport" / "assets"),
    ("screenshots/", "screenshots/", REPO_ROOT / "docs" / "screenshots"),
)

_PLACEHOLDER = re.compile(r"\{\{([A-Z][A-Z0-9_]*)\}\}")
_PLACEHOLDER_ANY = re.compile(r"\{\{[^}]*\}\}")


class SiteError(RuntimeError):
    """A fact is missing or the built page failed its checks."""


# --- data ---------------------------------------------------------------------


def _api_get(path: str, token: str | None) -> object:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "pkport-site-builder",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    # HTTPSConnection pins the scheme by construction and never follows a
    # redirect, so the token cannot be replayed to a URL the API did not answer.
    connection = http.client.HTTPSConnection(API_HOST, timeout=60)
    try:
        connection.request("GET", API_ROOT + path, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise SiteError(f"the GitHub API answered {response.status} for {path}")
        return json.loads(response.read())
    finally:
        connection.close()


def load_github_data(token: str | None, data_file: Path | None) -> dict:
    """Releases and commits, from a fixture file or the GitHub REST API."""
    if data_file is not None:
        payload = json.loads(data_file.read_text(encoding="utf-8"))
    else:
        payload = {
            "releases": _api_get("/releases?per_page=100", token),
            "commits": _api_get("/commits?per_page=15", token),
        }

    releases = payload.get("releases", [])
    commits = payload.get("commits", [])
    if not isinstance(releases, list) or not isinstance(commits, list):
        raise SiteError("the release payload is not a list")

    published = [
        release
        for release in releases
        if not release.get("draft")
        and not release.get("prerelease")
        and re.match(r"^v?\d", str(release.get("tag_name", "")))
    ]
    published.sort(key=lambda release: str(release.get("published_at", "")), reverse=True)
    if not published:
        raise SiteError("no published release found - the site has nothing to describe")

    return {"releases": published, "commits": commits}


def _asset(release: dict, pattern: str, what: str) -> dict:
    for asset in release.get("assets", []):
        if re.fullmatch(pattern, str(asset.get("name", ""))):
            return asset
    raise SiteError(f"release {release.get('tag_name')} has no {what} asset matching {pattern!r}")


# --- rendering ----------------------------------------------------------------


def _escape(value: object) -> str:
    return html.escape(str(value), quote=True)


def _human_date(iso: str) -> str:
    if not iso:
        return ""
    try:
        moment = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return iso[:10]
    return f"{moment.day} {moment.strftime('%b %Y')}"


def _human_size(size: object) -> str:
    try:
        number = float(size)
    except (TypeError, ValueError):
        return "unknown"
    for unit in ("B", "KB", "MB", "GB"):
        if number < 1024 or unit == "GB":
            return f"{number:.0f} {unit}" if unit == "B" else f"{number:.1f} {unit}"
        number /= 1024
    return f"{number:.1f} GB"


def _notes(body: str) -> list[str]:
    """A release body as escaped notes: the page's own text, not markup."""
    items = []
    for raw in str(body or "").splitlines():
        line = raw.strip()
        if not line or re.match(r"^#{1,6}\s", line):
            # GitHub's generated "## What's Changed" headings are structure, not
            # a note of their own.
            continue
        line = re.sub(r"^[-*]\s+", "", line)
        parts = re.split(r"\*\*(.+?)\*\*", line)
        rendered = []
        for index, part in enumerate(parts):
            if not part:
                continue
            if index % 2:
                rendered.append(f"<strong>{_escape(part)}</strong>")
            else:
                rendered.append(_escape(part))
        items.append("".join(rendered))
    return items


def _changelog(entries: list[dict]) -> str:
    """One disclosure per release: the summary is the index, the notes open on click.

    A release with nothing attached gets a plain row instead of a disclosure, so a
    click can never open an empty panel.
    """
    blocks = []
    for release in entries:
        name = release.get("name") or f"Version {release.get('tag_name', '')}"
        published = str(release.get("published_at", ""))
        url = str(release.get("html_url", ""))
        tag = str(release.get("tag_name", ""))
        notes = _notes(release.get("body", ""))
        count = len(notes)
        count_text = f"{count} {'note' if count == 1 else 'notes'}" if count else "no notes"
        head = [
            f'    <h3 class="log-name">{_escape(name)}</h3>',
            f'    <span class="log-count">{count_text}</span>',
            f'    <time datetime="{_escape(published)}">{_escape(_human_date(published))}</time>',
        ]
        source = (
            f'    <p class="log-source"><a href="{_escape(url)}" rel="noopener">'
            f"{_escape(tag or name)} on GitHub</a></p>"
            if url
            else ""
        )
        if notes:
            rows = [f"    <li>{item}</li>" for item in notes]
            block = [
                '<details class="log-entry">',
                '  <summary class="log-head">',
                *head,
                "  </summary>",
                '  <ul class="log-body">',
                *rows,
                "  </ul>",
            ]
            if source:
                block.append(source)
            block.append("</details>")
            blocks.append("\n".join(block))
            continue
        block = [
            '<div class="log-entry log-plain">',
            '  <div class="log-head">',
            *head,
            "  </div>",
        ]
        if source:
            block.append(source)
        block.append("</div>")
        blocks.append("\n".join(block))
    return "\n".join(block for block in blocks if block)


def _commits(commits: list[dict]) -> str:
    rows = []
    for commit in commits:
        sha = str(commit.get("sha", ""))[:7]
        url = str(commit.get("html_url", ""))
        message = str((commit.get("commit") or {}).get("message", ""))
        subject = message.split("\n", 1)[0].strip()
        sha_html = (
            f'<a class="sha" href="{_escape(url)}" rel="noopener">{_escape(sha)}</a>'
            if url
            else f'<span class="sha">{_escape(sha)}</span>'
        )
        rows.append(
            f'<div class="commit">{sha_html}<span class="subject">{_escape(subject)}</span></div>'
        )
    return "\n".join(rows)


def _dependencies(pyproject: dict) -> str:
    names = []
    for spec in pyproject.get("project", {}).get("dependencies", []):
        name = re.split(r"[<>=!~;\[]", str(spec), maxsplit=1)[0].strip()
        if name:
            names.append(name)
    return ", ".join(names)


def _python_requires(pyproject: dict) -> str:
    spec = str(pyproject.get("project", {}).get("requires-python", "")).strip()
    return spec.removeprefix(">=").strip() + "+" if spec.startswith(">=") else (spec or "3.12+")


def collect_facts(github: dict) -> dict:
    """Everything the page shows, from the release payload and pyproject.toml."""
    releases = github["releases"]
    latest = releases[0]
    tag = str(latest.get("tag_name", ""))
    version = tag.lstrip("vV")
    if not version:
        raise SiteError("the latest release has no tag")

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    wheel = _asset(latest, r"pkport-.*\.whl", "wheel")
    sdist = _asset(latest, r"pkport-.*\.tar\.gz", "sdist")
    exe = _asset(latest, r"pkport\.exe", "Windows executable")

    published = str(latest.get("published_at", ""))
    return {
        "version": version,
        "version_label": f"v{version}",
        "tag": tag,
        "tag_url": str(latest.get("html_url", "")),
        "published": published,
        "published_human": _human_date(published),
        "wheel_name": str(wheel["name"]),
        "wheel_url": str(wheel.get("browser_download_url", "")),
        "wheel_size": _human_size(wheel.get("size", 0)),
        "sdist_name": str(sdist["name"]),
        "sdist_url": str(sdist.get("browser_download_url", "")),
        "sdist_size": _human_size(sdist.get("size", 0)),
        "exe_name": str(exe["name"]),
        "exe_url": str(exe.get("browser_download_url", "")),
        "exe_size": _human_size(exe.get("size", 0)),
        "releases_url": RELEASES_URL,
        "repo_url": REPO_URL,
        "releases": releases,
        "commits": github["commits"],
        "dependencies": _dependencies(pyproject),
        "python_requires": _python_requires(pyproject),
        "built_at": datetime.now(UTC).strftime("%Y-%m-%d"),
    }


# The two blocks the builder rendered to markup itself. Every other placeholder
# is a scalar - a tag, an asset name, a URL, a size - and is escaped as it is
# substituted: a release field is repository-controlled text, not trusted
# markup, even when GitHub generated it.
_RAW_PLACEHOLDERS = frozenset({"CHANGELOG_ENTRIES", "COMMITS"})


def render(template: str, facts: dict) -> str:
    """Fill every placeholder of the template; refuse to leave one behind."""
    values = {
        "VERSION": facts["version"],
        "VERSION_LABEL": facts["version_label"],
        "TAG": facts["tag"],
        "RELEASE_DATE": facts["published_human"],
        "RELEASE_URL": facts["tag_url"],
        "RELEASES_URL": facts["releases_url"],
        "REPO_URL": facts["repo_url"],
        "WHEEL_NAME": facts["wheel_name"],
        "WHEEL_URL": facts["wheel_url"],
        "WHEEL_SIZE": facts["wheel_size"],
        "SDIST_NAME": facts["sdist_name"],
        "SDIST_URL": facts["sdist_url"],
        "SDIST_SIZE": facts["sdist_size"],
        "EXE_NAME": facts["exe_name"],
        "EXE_URL": facts["exe_url"],
        "EXE_SIZE": facts["exe_size"],
        "CHANGELOG_ENTRIES": _changelog(facts["releases"]),
        "RELEASE_COUNT": str(len(facts["releases"])),
        "COMMITS": _commits(facts["commits"]),
        "COMMIT_COUNT": str(len(facts["commits"])),
        "DEPENDENCIES": facts["dependencies"],
        "PYTHON_REQUIRES": facts["python_requires"],
        "BUILD_DATE": facts["built_at"],
    }
    mapping = {
        name: (value if name in _RAW_PLACEHOLDERS else _escape(value))
        for name, value in values.items()
    }
    missing = sorted({name for name in _PLACEHOLDER.findall(template)} - set(mapping))
    if missing:
        raise SiteError(f"the template uses placeholders the builder cannot fill: {missing}")

    page = _PLACEHOLDER.sub(lambda m: mapping[m.group(1)], template)
    leftover = _PLACEHOLDER_ANY.findall(page)
    if leftover:
        raise SiteError(f"unfilled placeholders remain in the built page: {sorted(set(leftover))}")
    return page


def rewrite_assets(page: str) -> str:
    """Point the template's in-repo asset paths at the deployed layout."""
    for source_prefix, target_prefix, _ in ASSET_SOURCES:
        page = page.replace(source_prefix, target_prefix)
    return page


def asset_sources() -> dict[str, Path]:
    """Output-relative asset path -> the repository file it is copied from."""
    sources: dict[str, Path] = {}
    for _, target_prefix, source in ASSET_SOURCES:
        if not source.is_dir():
            raise SiteError(f"asset directory is missing: {source}")
        for item in sorted(source.iterdir()):
            if item.is_file():
                sources[target_prefix + item.name] = item
    return sources


# A quoted or parenthesised `assets/...` or `screenshots/...` path: a src/href
# value, a CSS url(), or one of the logo paths a script names.
_ASSET_PATH = re.compile(r"""(?<=["'(])(?:assets|screenshots)/[A-Za-z0-9._/-]+""")


def referenced_assets(page: str) -> set[str]:
    """Every asset path the page names, wherever it names it."""
    return set(_ASSET_PATH.findall(page))


def copy_assets(out_dir: Path, page: str) -> list[Path]:
    """Copy the asset files the page references - not the whole folders.

    The published tree is the page plus exactly what it uses, so unused package
    artwork is not deployed by accident.
    """
    sources = asset_sources()
    copied: list[Path] = []
    for relative in sorted(referenced_assets(page)):
        source = sources.get(relative)
        if source is None:
            raise SiteError(f"the page references {relative}, which no asset directory provides")
        target = out_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        copied.append(target)
    return copied


# --- validation ---------------------------------------------------------------

_REF = re.compile(r"""(?:src|href)\s*=\s*["']([^"']+)["']""")
_CSS_URL = re.compile(r"""url\(\s*["']?([^"')]+)["']?\s*\)""")
_EXTERNAL_PREFIXES = ("https://", "mailto:")
# The page must not name the GitHub API host. A compiled pattern rather than a
# substring test: this is an assertion about the generated page, not URL
# sanitization, and a bare `"host" in text` reads like the latter to a scanner.
_API_HOST = re.compile(r"api\.github\.com", re.IGNORECASE)


def validate(page: str, out_dir: Path, facts: dict) -> list[str]:
    """Every reason the built page must not be published, as a list.

    Catches the failures the issue names: leftover placeholders, broken assets or
    links (local and in-page), plaintext http, a page whose version does not
    match the release it was built from, and a page that still calls the GitHub
    API from the browser instead of carrying the data.
    """
    problems: list[str] = []

    for placeholder in sorted(set(_PLACEHOLDER_ANY.findall(page))):
        problems.append(f"unfilled placeholder {placeholder}")

    anchors = set(re.findall(r'id="([^"]+)"', page))
    missing_local: list[str] = []

    def note_missing(ref: str) -> None:
        if ref not in missing_local:
            missing_local.append(ref)

    for match in list(_REF.finditer(page)) + list(_CSS_URL.finditer(page)):
        ref = html.unescape(match.group(1)).strip()
        if not ref:
            problems.append("empty URL in an attribute")
        elif ref.startswith(_EXTERNAL_PREFIXES):
            continue
        elif ref.startswith("http://"):
            problems.append(f"plaintext link: {ref}")
        elif ref.startswith("#"):
            if ref[1:] and ref[1:] not in anchors:
                problems.append(f"in-page anchor with no target: {ref}")
        elif ref.startswith("mailto:"):
            continue
        else:
            local = ref.split("#", 1)[0].split("?", 1)[0]
            if not (out_dir / local).is_file():
                note_missing(ref)

    # Asset paths a script names carry no src/href attribute, so they are
    # checked on their own.
    for relative in sorted(referenced_assets(page)):
        if not (out_dir / relative).is_file():
            note_missing(relative)

    for ref in missing_local:
        problems.append(f"local reference to a missing file: {ref}")

    if _escape(f"v{facts['version']}") not in page:
        problems.append(f"the page does not show the release version v{facts['version']}")
    for label, key in (
        ("the exe download URL", "exe_url"),
        ("the wheel download URL", "wheel_url"),
        ("the sdist download URL", "sdist_url"),
    ):
        if facts[key] and _escape(facts[key]) not in page:
            problems.append(f"{label} is not on the page")
    if _escape(f"{REPO}#{facts['tag']}") not in page and _escape(f"@{facts['tag']}") not in page:
        problems.append("the install commands do not pin the release tag")
    if _API_HOST.search(page):
        problems.append("the page still calls the GitHub API from the browser")
    return problems


# --- entry point --------------------------------------------------------------


def build(
    out_dir: Path = DEFAULT_OUT,
    template_path: Path = DEFAULT_TEMPLATE,
    data_file: Path | None = None,
    token: str | None = None,
) -> dict:
    """Build the site into `out_dir` and validate it. Returns the facts used."""
    token = token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    template = template_path.read_text(encoding="utf-8")

    github = load_github_data(token, data_file)
    facts = collect_facts(github)

    page = rewrite_assets(render(template, facts))

    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    copy_assets(out_dir, page)
    (out_dir / "index.html").write_text(page, encoding="utf-8", newline="\n")

    problems = validate(page, out_dir, facts)
    if problems:
        raise SiteError("the built site failed its checks:\n  - " + "\n  - ".join(problems))
    return facts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output directory")
    parser.add_argument("--template", type=Path, default=DEFAULT_TEMPLATE)
    parser.add_argument(
        "--data", type=Path, default=None, help="JSON fixture instead of the GitHub API"
    )
    parser.add_argument(
        "--facts", type=Path, default=None, help="write the facts used to this JSON file"
    )
    args = parser.parse_args(argv)

    try:
        facts = build(args.out, args.template, args.data)
    except SiteError as exc:
        print(f"build-site: {exc}", file=sys.stderr)
        return 1

    print(f"built-site-version={facts['version']}")
    print(f"built-site-releases={len(facts['releases'])} commits={len(facts['commits'])}")
    print(f"built-site-out={args.out}")

    if args.facts is not None:
        summary = {
            "version": facts["version"],
            "tag": facts["tag"],
            "release_url": facts["tag_url"],
            "wheel_url": facts["wheel_url"],
            "sdist_url": facts["sdist_url"],
            "exe_url": facts["exe_url"],
        }
        args.facts.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
