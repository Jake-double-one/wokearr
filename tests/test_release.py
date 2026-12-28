"""Releases are cut from the changelog: its top section decides whether
there is one to cut, and its text becomes the release notes."""
import importlib.util
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("release", ROOT / "tools" / "release.py")
release = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release)

CHANGELOG = textwrap.dedent("""\
    # Changelog

    All notable changes.

    ## [Unreleased]

    ### Fixed
    - **Something was wrong.** It took a while to notice, because nothing
      said so. Now:
      - the first part is handled
        differently;
      - the second part too.

      A closing paragraph that belongs to the item, wrapped over
      two lines.
    - A second, short item.

    ### Upgrade note
    Nothing to do - pull the new
    image.

    ```yaml
    environment:
      KEY: "kept   as it is"
    ```

    | Setting | Meaning |
    |---|---|
    | `KEY` | a table row |

    ## [v1.2.0] – 2026-02-01

    ### Added
    - Something new.

    ## [v1.1.0] – 2026-01-01

    ### Added
    - The first thing.

    [v1.2.0]: https://github.com/example/wokearr/compare/v1.1.0...v1.2.0
    [v1.1.0]: https://github.com/example/wokearr/releases/tag/v1.1.0
    """)
RELEASED = CHANGELOG.replace("## [Unreleased]", "## [v1.3.0] – 2026-03-01")


def test_nothing_is_pending_while_the_top_section_is_unreleased():
    assert release.pending(CHANGELOG, ["v1.1.0", "v1.2.0"]) is None


def test_a_version_at_the_top_without_a_tag_is_pending():
    assert release.pending(RELEASED, ["v1.1.0", "v1.2.0"]) == "v1.3.0"
    assert release.pending(RELEASED, []) == "v1.3.0"
    assert release.pending(RELEASED, ["v1.2.0", "some-other-tag", "v1.1.0"]) == "v1.3.0"


def test_a_version_that_already_has_its_tag_is_not_released_twice():
    assert release.pending(RELEASED, ["v1.1.0", "v1.2.0", "v1.3.0"]) is None


def test_a_version_older_than_an_existing_tag_is_refused():
    with pytest.raises(release.ChangelogError, match="not newer"):
        release.pending(RELEASED, ["v1.2.0", "v2.0.0"])


@pytest.mark.parametrize("broken, message", [
    (RELEASED.replace("## [v1.3.0] – 2026-03-01", "## [v1.3.0]"), "no date"),
    (RELEASED.replace("## [v1.3.0] – 2026-03-01", "## [1.3] – 2026-03-01"), "not understood"),
    (CHANGELOG.replace("## [v1.2.0] – 2026-02-01", "## [Unreleased]"), "belongs at the top"),
    (RELEASED.replace("## [v1.1.0]", "## [v1.2.0]"), "newest first"),
    (RELEASED.replace("## [v1.2.0] – 2026-02-01", "## [v1.4.0] – 2026-02-01"), "newest first"),
    ("# Changelog\n\nNothing yet.\n", "no sections"),
])
def test_a_changelog_out_of_shape_stops_the_release(broken, message):
    with pytest.raises(release.ChangelogError, match=message):
        release.pending(broken, [])


def test_an_empty_version_is_not_a_release():
    empty = "## [v1.3.0] – 2026-03-01\n\n## [v1.2.0] – 2026-02-01\n\n- x\n"
    with pytest.raises(release.ChangelogError, match="no entries"):
        release.pending(empty, ["v1.2.0"])


def test_release_notes_are_the_section_with_paragraphs_on_one_line():
    notes = release.notes(RELEASED, "v1.3.0", image="ghcr.io/example/wokearr")
    lines = notes.splitlines()
    assert lines[0] == "### Fixed"
    assert lines[1] == "- **Something was wrong.** It took a while to notice, because nothing said so. Now:"
    assert "  - the first part is handled differently;" in lines and "  - the second part too." in lines
    assert "  A closing paragraph that belongs to the item, wrapped over two lines." in lines
    assert "- A second, short item." in lines
    assert "Nothing to do - pull the new image." in lines
    assert '  KEY: "kept   as it is"' in lines, "code blocks stay untouched"
    assert "| `KEY` | a table row |" in lines and "|---|---|" in lines
    assert "Something new" not in notes, "only this version's section"
    assert "## [" not in notes and "[v1.2.0]:" not in notes
    assert notes.rstrip().endswith("**Image:** `ghcr.io/example/wokearr:1.3.0`")
    assert notes.endswith("\n")


def test_release_notes_link_to_all_changes_when_the_changelog_has_the_link():
    notes = release.notes(RELEASED, "v1.2.0")
    assert notes.rstrip().endswith("**All changes:** https://github.com/example/wokearr/compare/v1.1.0...v1.2.0")
    assert "Image" not in notes
    with pytest.raises(release.ChangelogError, match="not in the changelog"):
        release.notes(RELEASED, "v9.9.9")


def test_finalizing_names_the_version_and_adds_its_compare_link():
    done = release.finalize(CHANGELOG, "v1.3.0", "2026-03-01")
    assert "## [v1.3.0] – 2026-03-01\n" in done and "[Unreleased]" not in done
    assert "[v1.3.0]: https://github.com/example/wokearr/compare/v1.2.0...v1.3.0\n[v1.2.0]: " in done
    assert release.pending(done, ["v1.1.0", "v1.2.0"]) == "v1.3.0"
    assert done.replace("## [v1.3.0] – 2026-03-01", "## [Unreleased]").replace(
        "[v1.3.0]: https://github.com/example/wokearr/compare/v1.2.0...v1.3.0\n", "") == CHANGELOG, "nothing else changes"


def test_finalizing_uses_today_when_no_date_is_given():
    import datetime
    assert f"## [v1.3.0] – {datetime.date.today().isoformat()}\n" in release.finalize(CHANGELOG, "v1.3.0")


@pytest.mark.parametrize("version, date, message", [
    ("v1.2.0", None, "not newer"), ("v1.0.0", None, "not newer"), ("1.3.0", None, "not a version"),
    ("v1.3", None, "not a version"), ("v1.3.0", "01.03.2026", "not a date"),
])
def test_finalizing_refuses_what_would_not_be_a_release(version, date, message):
    with pytest.raises(release.ChangelogError, match=message):
        release.finalize(CHANGELOG, version, date)
    with pytest.raises(release.ChangelogError, match="nothing unreleased"):
        release.finalize(RELEASED, "v1.4.0")


def test_command_line_leaves_the_file_alone_when_it_refuses(tmp_path, capsys):
    path = tmp_path / "CHANGELOG.md"
    path.write_text(CHANGELOG, encoding="utf-8")
    assert release.main(["release.py", "finalize", str(path), "v1.2.0"]) == 1
    assert path.read_text(encoding="utf-8") == CHANGELOG
    assert release.main(["release.py", "pending", str(path), "v1.2.0"]) == 0 and capsys.readouterr().out == "\n"
    assert release.main(["release.py", "finalize", str(path), "v1.3.0", "2026-03-01"]) == 0
    capsys.readouterr()
    assert release.main(["release.py", "pending", str(path), "v1.1.0", "v1.2.0"]) == 0
    assert capsys.readouterr().out == "v1.3.0\n"
    assert release.main(["release.py", "notes", str(path), "v1.3.0", "--image", "ghcr.io/example/wokearr"]) == 0
    assert "ghcr.io/example/wokearr:1.3.0" in capsys.readouterr().out
    assert release.main(["release.py", "nonsense", str(path)]) == 2 and release.main(["release.py"]) == 2


# ------------------------------------------------------ the real changelog

def test_the_real_changelog_is_in_the_shape_releases_rely_on():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    sections = release.check(text)
    versions = [s["name"] for s in sections if s["name"] != "Unreleased"]
    assert versions, "at least one released version"
    known = release.links(text)
    assert [v for v in versions if v not in known] == [], "every version has its link"
    for version in versions[:3]:
        assert release.notes(text, version).strip()


def test_the_release_workflow_and_the_tool_agree():
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "tools/release.py pending CHANGELOG.md" in workflow and "tools/release.py notes CHANGELOG.md" in workflow
    assert "uses: ./.github/workflows/docker-publish.yml" in workflow
    publish = (ROOT / ".github" / "workflows" / "docker-publish.yml").read_text(encoding="utf-8")
    assert "workflow_call:" in publish and "inputs.version" in publish
    # "latest" is written by the push to main only - never by the release build of the same commit
    assert "latest=false" in publish and "type=raw,value=latest,enable=" in publish and "inputs.version == ''" in publish


@pytest.mark.parametrize("app_version, link", [
    ("0.7.2", "/releases/tag/v0.7.2"), ("v0.7.2", "/releases/tag/v0.7.2"), ("1.0", "/releases/tag/v1.0"),
    ("latest", None), ("pr-12", None), ("", None), ("dev", None),
])
def test_footer_links_a_released_version_to_its_release(make_app, app_version, link):
    wa = make_app(APP_VERSION=app_version)
    expected = wa.config.REPO_URL + link if link else wa.config.REPO_URL
    assert wa.config.VERSION_URL == expected
    assert wa.app.test_client().get("/api/status").get_json()["version_url"] == expected
