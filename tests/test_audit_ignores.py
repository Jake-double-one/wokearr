"""The dependency audit's ignore list: an entry counts only for the exact
pinned version, and the reasons given in it have to stay true."""
import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
IGNORE_FILE = ROOT / ".github" / "audit-ignore.txt"

_spec = importlib.util.spec_from_file_location("audit_ignores", ROOT / "tools" / "audit_ignores.py")
audit_ignores = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit_ignores)

REQUIREMENTS = "# direct\nflask==3.1.3\nPillow==13.0.0  # images\n\nidna==3.21\n"
ENTRY = "CVE-2026-0001  pillow==13.0.0  not reachable from Wokearr\n"


def test_entry_counts_while_the_version_is_pinned():
    assert audit_ignores.active(REQUIREMENTS, "# comment\n\n" + ENTRY) == (["CVE-2026-0001"], [])


def test_entry_lapses_once_the_package_is_updated():
    ids, stale = audit_ignores.active(REQUIREMENTS.replace("13.0.0", "13.0.1"), ENTRY)
    assert ids == [] and "CVE-2026-0001" in stale[0] and "13.0.1" in stale[0]


def test_entry_for_a_package_that_is_not_pinned_does_not_count():
    ids, stale = audit_ignores.active("flask==3.1.3\n", ENTRY)
    assert ids == [] and "not pinned" in stale[0]


@pytest.mark.parametrize("line", [
    "CVE-2026-0001  pillow==13.0.0",            # no reason
    "CVE-2026-0001  pillow  some reason",       # no version
    "pillow==13.0.0  some reason",              # no advisory
    "CVE-2026-0001 pillow>=13 some reason",
])
def test_incomplete_entry_is_refused(line):
    with pytest.raises(ValueError):
        audit_ignores.parse(line)


def test_command_line_prints_pip_audit_options(tmp_path, capsys):
    req, ign = tmp_path / "requirements.txt", tmp_path / "ignore.txt"
    req.write_text(REQUIREMENTS)
    ign.write_text(ENTRY + "GHSA-aaaa-bbbb-cccc  idna==3.0  outdated entry\n")
    assert audit_ignores.main(["x", str(req), str(ign)]) == 0
    out = capsys.readouterr()
    assert out.out.strip() == "--ignore-vuln CVE-2026-0001"
    assert "GHSA-aaaa-bbbb-cccc" in out.err
    ign.write_text("broken line\n")
    assert audit_ignores.main(["x", str(req), str(ign)]) == 1
    assert audit_ignores.main(["x", str(req), str(tmp_path / "missing.txt")]) == 1


def test_the_real_ignore_file_is_well_formed_and_current():
    ids, stale = audit_ignores.active((ROOT / "requirements.txt").read_text(), IGNORE_FILE.read_text())
    assert stale == [], "remove entries for versions that are no longer pinned"
    assert len(ids) == len(set(ids))


def test_reason_for_ignoring_the_imagemath_advisory_still_holds():
    """CVE-2026-137940 is ignored because Wokearr never uses ImageMath. If
    it ever does, that entry has to go."""
    entries = [e for e in audit_ignores.parse(IGNORE_FILE.read_text()) if "ImageMath" in e[3]]
    if not entries:
        pytest.skip("no ImageMath advisory ignored any more")
    for source in list((ROOT / "app").glob("*.py")) + list((ROOT / "tools").glob("*.py")):
        if source.name == "audit_ignores.py":
            continue
        assert not re.search(r"\bImageMath\b", source.read_text(encoding="utf-8")), source.name
