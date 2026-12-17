"""Release configuration keeps changelog headings across version bumps."""

import re
from pathlib import Path

CHANGELOG = (Path(__file__).resolve().parents[1] / "CHANGELOG.md").read_text(
    encoding="utf-8"
)


def test_changelog_keeps_an_unreleased_heading_above_the_release_history():
    """autoversioner turns the `## [Unreleased]` heading into the release heading; the history stays below it."""
    headings = re.findall(r"^## \[([^\]]+)\]", CHANGELOG, re.M)
    assert headings[0] == "Unreleased"
    assert any(heading != "Unreleased" for heading in headings[1:])
