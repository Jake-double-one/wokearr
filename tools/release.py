#!/usr/bin/env python3
"""
Releases are cut from CHANGELOG.md. Its top section is either "[Unreleased]"
or a version, and a version at the top that has no tag yet is a release
waiting to happen - .github/workflows/release.yml then tags the commit,
publishes the GitHub release with that section as its text and builds the
versioned images.

    release.py finalize CHANGELOG.md v1.2.3 [YYYY-MM-DD]
        turns "[Unreleased]" into that version (today's date by default)
        and adds its compare link - the one edit that starts a release

    release.py pending CHANGELOG.md [EXISTING_TAG ...]
        prints the version at the top if it still has to be released,
        nothing otherwise

    release.py notes CHANGELOG.md v1.2.3 [--image NAME]
        prints that version's section as release notes
"""
import datetime
import re
import sys

HEADING = re.compile(r"^## \[(Unreleased|v\d+\.\d+\.\d+)\](?: [–-] (\d{4}-\d{2}-\d{2}))?\s*$")
VERSION = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
LINK = re.compile(r"^\[(v\d+\.\d+\.\d+)\]: (\S+)\s*$")


class ChangelogError(ValueError):
    pass


def version_key(version: str) -> tuple[int, int, int]:
    match = VERSION.fullmatch(version)
    if not match:
        raise ChangelogError(f"{version!r} is not a version like v1.2.3")
    return tuple(int(part) for part in match.groups())


def sections(text: str) -> list[dict]:
    """The changelog's sections, newest first: {name, date, body} each, body
    without the heading. Raises ChangelogError for a "## [" heading that
    isn't a version or "Unreleased"."""
    found = []
    for line in text.splitlines():
        if line.startswith("## ["):
            match = HEADING.match(line)
            if not match:
                raise ChangelogError(f"heading not understood: {line!r}")
            found.append({"name": match.group(1), "date": match.group(2), "lines": []})
        elif found and not LINK.match(line):
            found[-1]["lines"].append(line)
    for section in found:
        section["body"] = "\n".join(section.pop("lines")).strip("\n")
    return found


def links(text: str) -> dict:
    return {m.group(1): m.group(2) for m in map(LINK.match, text.splitlines()) if m}


def check(text: str) -> list[dict]:
    """sections(), after making sure the file is in the shape releases rely
    on: something at the top, "Unreleased" only there, versions dated,
    unique and descending."""
    found = sections(text)
    if not found:
        raise ChangelogError("no sections")
    versions = [s for s in found if s["name"] != "Unreleased"]
    if any(s["name"] == "Unreleased" for s in found[1:]):
        raise ChangelogError('"[Unreleased]" belongs at the top')
    for section in versions:
        if not section["date"]:
            raise ChangelogError(f'{section["name"]} has no date')
    keys = [version_key(s["name"]) for s in versions]
    if keys != sorted(set(keys), reverse=True):
        raise ChangelogError("versions are not unique and newest first")
    return found


def pending(text: str, existing_tags: list[str]) -> str | None:
    """The version at the top if it is a release still to be cut, else None.
    Raises ChangelogError if the top version is not newer than every
    existing tag - that would be a release of the past."""
    top = check(text)[0]
    if top["name"] == "Unreleased" or top["name"] in existing_tags:
        return None
    if not top["body"].strip():
        raise ChangelogError(f'{top["name"]} has no entries')
    known = [version_key(tag) for tag in existing_tags if VERSION.fullmatch(tag)]
    if known and version_key(top["name"]) <= max(known):
        raise ChangelogError(f'{top["name"]} is not newer than the latest tag')
    return top["name"]


def unwrap(body: str) -> str:
    """The changelog is wrapped at 78 columns; a GitHub release shows every
    line break. Joins each paragraph and list item into one line, leaving
    headings, tables, blank lines and code blocks as they are."""
    out, current, fenced = [], None, False

    def flush():
        nonlocal current
        if current is not None:
            out.append(current)
            current = None

    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            flush()
            out.append(line)
            fenced = not fenced
        elif fenced:
            out.append(line)
        elif not stripped:
            flush()
            out.append("")
        elif stripped.startswith(("#", "|")):
            flush()
            out.append(line.rstrip())
        elif re.match(r"\s*([-*+]|\d+\.)\s+", line):
            flush()
            current = line.rstrip()
        elif current is None:
            current = line.rstrip()
        else:
            current += " " + stripped
    flush()
    return "\n".join(out)


def notes(text: str, version: str, image: str | None = None) -> str:
    """The release notes for a version: its section, unwrapped, followed by
    where to get the image and the link to all changes."""
    section = next((s for s in check(text) if s["name"] == version), None)
    if section is None:
        raise ChangelogError(f"{version} is not in the changelog")
    parts = [unwrap(section["body"])]
    footer = []
    if image:
        footer.append(f"**Image:** `{image}:{version.removeprefix('v')}`")
    compare = links(text).get(version)
    if compare:
        footer.append(f"**All changes:** {compare}")
    if footer:
        parts.append("\n".join(f"{line}  " for line in footer).rstrip())
    return "\n\n".join(parts) + "\n"


def finalize(text: str, version: str, date: str | None = None, repo_url: str | None = None) -> str:
    """The changelog with "[Unreleased]" turned into this version and its
    compare link added. Raises ChangelogError if there is nothing unreleased
    or the version isn't newer than the last one."""
    found = check(text)
    top = found[0]
    if top["name"] != "Unreleased":
        raise ChangelogError(f'nothing unreleased - the top section is {top["name"]}')
    if not top["body"].strip():
        raise ChangelogError('"[Unreleased]" has no entries')
    previous = found[1]["name"] if len(found) > 1 else None
    if previous and version_key(version) <= version_key(previous):
        raise ChangelogError(f"{version} is not newer than {previous}")
    version_key(version)
    date = date or datetime.date.today().isoformat()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise ChangelogError(f"{date!r} is not a date like 2026-01-31")
    text = text.replace("## [Unreleased]\n", f"## [{version}] – {date}\n", 1)
    known = links(text)
    if previous and previous in known:
        base = repo_url or known[previous].split("/compare/")[0].split("/releases/")[0]
        new_link = f"[{version}]: {base}/compare/{previous}...{version}"
        text = text.replace(f"[{previous}]: {known[previous]}", f"{new_link}\n[{previous}]: {known[previous]}", 1)
    return text


def main(argv: list[str]) -> int:
    try:
        command, path, *rest = argv[1:]
        with open(path, encoding="utf-8") as f:
            text = f.read()
        if command == "pending":
            print(pending(text, rest) or "")
        elif command == "notes":
            image = rest[rest.index("--image") + 1] if "--image" in rest else None
            sys.stdout.write(notes(text, rest[0], image))
        elif command == "finalize":
            # Worked out in full before the file is opened for writing: a
            # refused version must leave the changelog exactly as it was
            updated = finalize(text, rest[0], rest[1] if len(rest) > 1 else None)
            with open(path, "w", encoding="utf-8") as f:
                f.write(updated)
            print(f"{path}: {rest[0]}")
        else:
            raise ValueError(command)
    except ChangelogError as e:
        print(f"release: {e}", file=sys.stderr)
        return 1
    except (ValueError, IndexError):
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
