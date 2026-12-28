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

## Weekly maintenance without supervision

Agreed with the maintainer on 2026-12-28. A scheduled run checks for news
once a week (Dependabot pull requests, the dependency audit, outdated
packages, whether isitwokeornot.com can still be read), builds in what
there is, tests it and sorts every change into one of three tiers. The
maintainer updates the running installation by hand, so each release has to
install by just pulling the image.

**Automatic** - build in, test, merge, release:
- updates of packages, the base image and GitHub Actions that need nothing
  changed in an installation; security fixes; adjustments to changes on
  isitwokeornot.com; bug fixes.
- A major version of a dependency only if a comparison of old against new,
  for the way Wokearr uses it, shows no difference. Otherwise: ask first.

**Automatic, with a migration** - as above, released as a minor version
with an upgrade note:
- changes to the data in `/data` that convert themselves on the first
  start - and only once that conversion is tested from an old state.

**Ask first** - prepare the pull request and its test image, do not merge,
tell the maintainer:
- anything that needs a change to the compose file or an environment
  variable; new features and visible changes to the UI; anything that
  deletes in Plex or uploads differently; changes to the login or to
  security defaults.
- Whenever in doubt: a red check, a test that can't be run, a change that
  doesn't clearly belong to a tier.

**Releases:** one per run at most, when something was merged that someone
running Wokearr notices or that concerns security; plain upkeep too, but
not more than once a week. Patch version for the first tier, minor for the
second.

**Telling the maintainer:** only when a release was published or a decision
is waiting. A run that finds nothing stays quiet.

**Never,** in any tier: switch off or weaken a test or the audit to get a
green run; rewrite history; merge with a failing check; publish anything
that breaks the rule about titles above.
