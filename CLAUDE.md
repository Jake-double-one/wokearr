# Working on Wokearr

## No real titles, anywhere

Nothing that goes to GitHub may name a movie or series from a real library -
in particular not from the maintainer's own Plex library, whose titles show
up in logs and screenshots shared while debugging.

This covers everything: `CHANGELOG.md`, the READMEs, commit messages, pull
request titles and descriptions, comments, release notes, tests, fixtures,
code comments and screenshots.

- **Changelog entries stay neutral.** Describe the behaviour, not the case
  that revealed it: "a title without an agent poster (typically a season)",
  never the title itself.
- **Examples and test data use placeholders:** `Example Movie`,
  `Example Show`, `Season 1`. Scores, keys and URLs are made up to match.
- **Screenshots** show invented titles (see `docs/screenshot.png`), never a
  real library.
- A title seen in a pasted log or screenshot is for diagnosis only. It does
  not get quoted back into anything that is committed or posted.

## Changelog and releases

Every change that a user of Wokearr can notice gets an entry in
`CHANGELOG.md` under `## [Unreleased]`, in the same pull request as the
change: what was wrong or missing, what is different now, and what - if
anything - there is to do. Written for someone who runs Wokearr, not for
someone who reads the code.

A release is cut from the changelog, never by hand:

1. `python tools/release.py finalize CHANGELOG.md vX.Y.Z` turns
   `[Unreleased]` into that version and adds its compare link.
2. That change is merged to `main` like any other.
3. `.github/workflows/release.yml` sees a version at the top that has no
   tag yet, builds the versioned images, tags the commit and publishes the
   GitHub release with that section as its text.

Do not create tags or releases any other way - the tag, the images and the
release notes then no longer come from the same commit. Version numbers:
patch for fixes and dependency updates, minor for anything a user has to
learn or gets new.
