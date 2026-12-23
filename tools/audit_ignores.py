#!/usr/bin/env python3
"""
Prints the pip-audit options for the advisories listed in an ignore file:

    pip-audit $(python tools/audit_ignores.py requirements.txt .github/audit-ignore.txt)

An entry ("ID  package==version  reason") only counts while the
requirements file still pins exactly that version. After an update the
advisory is checked again without anyone having to remember the entry; the
stale entry is named on stderr so it gets removed.
"""
import re
import sys


def pinned(requirements_text: str) -> dict:
    """{package: version} for every "name==version" line, names lower-case."""
    pins = {}
    for line in requirements_text.splitlines():
        match = re.fullmatch(r"\s*([A-Za-z0-9._-]+)==(\S+)\s*(#.*)?", line)
        if match:
            pins[match.group(1).lower()] = match.group(2)
    return pins


def parse(ignore_text: str) -> list[tuple[str, str, str, str]]:
    """(advisory id, package, version, reason) per entry. Raises ValueError
    for a line that isn't a comment, blank or a complete entry - an entry
    without a reason is not an entry."""
    entries = []
    for number, line in enumerate(ignore_text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([A-Za-z0-9-]+)\s+([A-Za-z0-9._-]+)==(\S+)\s+(\S.*)", line)
        if not match:
            raise ValueError(f"line {number}: expected 'ID  package==version  reason', got {line!r}")
        entries.append((match.group(1), match.group(2).lower(), match.group(3), match.group(4)))
    return entries


def active(requirements_text: str, ignore_text: str) -> tuple[list[str], list[str]]:
    """(advisory ids to ignore, descriptions of entries that no longer apply)."""
    pins = pinned(requirements_text)
    ids, stale = [], []
    for advisory, package, version, _reason in parse(ignore_text):
        if pins.get(package) == version:
            ids.append(advisory)
        else:
            stale.append(f"{advisory} ({package}=={version}, now {pins.get(package) or 'not pinned'})")
    return ids, stale


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        with open(argv[1], encoding="utf-8") as req, open(argv[2], encoding="utf-8") as ign:
            ids, stale = active(req.read(), ign.read())
    except (OSError, ValueError) as e:
        print(f"audit_ignores: {e}", file=sys.stderr)
        return 1
    for entry in stale:
        print(f"audit_ignores: entry no longer applies, remove it: {entry}", file=sys.stderr)
    print(" ".join(f"--ignore-vuln {advisory}" for advisory in ids))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
