"""A fixed GitHub payload for the site builder's tests.

`scripts/build-site.py --data` takes this shape instead of calling the API, so
the tests exercise the real builder without a network or a rate limit. The
version is deliberately not the one in `pyproject.toml`: a page that showed it
proved it came from the payload.
"""

from __future__ import annotations

VERSION = "1.2.3"
TAG = f"v{VERSION}"
RELEASE_URL = f"https://github.com/agniveshtm/pkport/releases/tag/{TAG}"
DOWNLOAD_BASE = f"https://github.com/agniveshtm/pkport/releases/download/{TAG}"

WHEEL = f"pkport-{VERSION}-py3-none-any.whl"
SDIST = f"pkport-{VERSION}.tar.gz"
EXE = "pkport.exe"


def github_payload() -> dict:
    return {
        "releases": [
            {
                "tag_name": TAG,
                "name": f"Release {TAG}",
                "published_at": "2026-01-02T03:04:05Z",
                "html_url": RELEASE_URL,
                "draft": False,
                "prerelease": False,
                "body": (
                    "## What's Changed\n"
                    "- **Shiny** new thing by @someone in https://example.invalid/pull/1\n"
                    "- <script>alert('xss')</script>\n"
                ),
                "assets": [
                    {
                        "name": WHEEL,
                        "size": 819_589,
                        "browser_download_url": f"{DOWNLOAD_BASE}/{WHEEL}",
                    },
                    {
                        "name": SDIST,
                        "size": 820_970,
                        "browser_download_url": f"{DOWNLOAD_BASE}/{SDIST}",
                    },
                    {
                        "name": EXE,
                        "size": 13_454_172,
                        "browser_download_url": f"{DOWNLOAD_BASE}/{EXE}",
                    },
                ],
            },
            {
                "tag_name": "v0.9.0",
                "name": "Release v0.9.0",
                "published_at": "2025-12-01T00:00:00Z",
                "html_url": "https://github.com/agniveshtm/pkport/releases/tag/v0.9.0",
                "draft": False,
                "prerelease": False,
                "body": "- older release line\n",
                "assets": [],
            },
            {
                "tag_name": "v2.0.0",
                "name": "Draft that must never ship",
                "published_at": "2026-02-02T00:00:00Z",
                "html_url": "https://example.invalid/draft",
                "draft": True,
                "prerelease": False,
                "body": "- draft note\n",
                "assets": [],
            },
            {
                "tag_name": "v1.3.0-rc1",
                "name": "Prerelease that must never ship",
                "published_at": "2026-02-01T00:00:00Z",
                "html_url": "https://example.invalid/prerelease",
                "draft": False,
                "prerelease": True,
                "body": "- rc note\n",
                "assets": [],
            },
        ],
        "commits": [
            {
                "sha": "abcdef1234567890abcdef1234567890abcdef12",
                "html_url": "https://github.com/agniveshtm/pkport/commit/abcdef1",
                "commit": {
                    "message": (
                        "feat(cli): a <b>bold</b> claim\n\nwith a body that is not the subject\n"
                    )
                },
            },
            {
                "sha": "1234567890abcdef1234567890abcdef12345678",
                "html_url": "https://github.com/agniveshtm/pkport/commit/1234567",
                "commit": {"message": "chore: tidy up\n"},
            },
        ],
    }
