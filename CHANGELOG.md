# Changelog

All notable changes to Wokearr, newest first. Version numbers match the image
tags on `ghcr.io/jake-double-one/wokearr`.

## [v0.7.2] – 2026-12-28

### Fixed
- **Scores stopped updating after isitwokeornot.com changed its pages.**
  Since 19 December 2026 the review pages no longer carry their score in
  the structured data Wokearr read it from. Every page fetched since then
  ended as unreadable: scores that changed on the site stayed at their old
  value in Wokearr, and newly reviewed titles got no badge - without any
  error, because a page without a readable score counted as an ordinary
  result. Now:
  - the score is read from the two places the page still states it, the
    review text and the page description. One is enough; if both are there
    they have to agree - a score is never guessed;
  - pages an earlier version couldn't read are fetched once more on the
    first score update after the upgrade, so the missed changes arrive on
    their own;
  - if a score update fetches 20 pages or more and can't read a single one,
    that is now a failed score update: marked in the run protocol and, with
    notifications on, reported - instead of passing as a quiet run.
- The version in the footer of a released image links to its release notes
  again. It pointed at the repository's start page instead.
- **A half-written score database stopped Wokearr for good.** The files in
  `/data` were overwritten in place. A container stopped at that moment, or
  a full disk, could leave a truncated `score_cache.json` - and from then on
  the grid, the Plex comparison and the score update all failed until
  someone deleted the file by hand. Now:
  - every file in `/data` is written next to its final place and moved
    there in one step, so the previous version stays complete until the
    new one is;
  - a score database that can't be read is set aside as
    `score_cache.json.unreadable`, said once in the log, and filled again
    by the next ordinary score update - no full rebuild to ask for.
- The **More** menu closes with Escape and hands the focus back to its
  button.

### Changed
- **The list of reviews is read from the site's sitemap index.** Wokearr
  knew one fixed list of review pages. isitwokeornot.com grows quickly and
  splits such lists once they get long; a second one would have gone
  unnoticed, and with it every title on it. Now every title list the site
  names is read. With the one list there is today, nothing changes.
- Releases are cut by the repository itself: a version at the top of this
  file is tagged, built and published with its section as the release
  notes, so the three always belong together.
- Under the hood: the main program file had grown past 2000 lines and is
  now seven modules by subject (settings, the stages and the autopilot,
  score matching, Plex, posters, run protocol, web). Nothing changes in
  behaviour or configuration.
- The German README lists `PUID`/`PGID` in the table of settings, like the
  English one, and the screenshot in both READMEs shows the current top bar.
- Dependencies updated: croniter 8.0.1, urllib3 2.8.1, idna 3.22. urllib3
  2.8.1 closes four security issues in reading responses, among them two
  ways a server could make a download use up memory. One thing to know
  about croniter 8: a stepped day of month combined with a restricted day
  of week (`0 0 */5 * 1`) now runs when either matches, like every other
  pair of day fields. Ordinary schedules run at exactly the same times as
  before.
- The dependency audit can leave out an advisory that verifiably doesn't
  concern Wokearr (`.github/audit-ignore.txt`, each entry with its reason).
  An entry only counts for the exact version pinned and lapses with the
  next update of that package.

### Upgrade note
Nothing to configure - pull the new image. The first score update after
the upgrade takes a few minutes longer: it fetches once more the review
pages that couldn't be read since 19 December. Scores that changed on
isitwokeornot.com in the meantime arrive with it, the affected posters get
their new badge with the following push, and with notifications for
changes turned on that run reports them.

## [v0.7.1] – 2026-12-18

### Fixed
- **Titles with a score on isitwokeornot.com were missing in Wokearr.**
  Wokearr matched a review to a Plex title by its TMDb ID only - and a
  review page names that ID only through its "where to watch" link, which
  titles without a streaming offer don't have. In a sample of 100 review
  pages, 35 had no TMDb ID; their scores were fetched and then dropped.
  Every page names the IMDb ID, though, and Plex knows it too. So:
  - a review page without a TMDb ID is now kept under its IMDb ID;
  - a Plex title is looked up by its TMDb ID first and by its IMDb ID
    second. The media type still has to agree: a movie never gets a show's
    score.

  In that sample the matched titles went from 65 to 100. Only titles with a
  score are listed and badged, as before - there are just no more gaps
  among them.

### Upgrade note
Nothing to do. The first score update after the upgrade fetches the review
pages given up on so far once more (up to about 40 % of all pages, a few
minutes), and the titles found that way get their badge with the next
push. With notifications for changes turned on, that run reports them as
newly badged titles.

### Changed
- Dependencies updated: certifi 2026.11.20, charset-normalizer 3.5.3,
  idna 3.21.

## [v0.7.0] – 2026-11-26

### Changed
- **Posters in the web UI load once and stay.** Until now the browser was
  told to keep nothing, so every visit - and every change of filter or
  sorting - fetched every poster again, in full size. Now:
  - the grid gets **small versions** of the posters (400 px wide, a
    fraction of the original's size), made on first use and kept in
    `/data/thumbs/` - a pure cache that can be deleted at any time;
  - the browser **keeps them**: each poster's address carries a version
    that changes when the poster does, so nothing is fetched twice and an
    outdated poster is never shown.

  In a test with 60 titles a visit dropped from 23 MB to 4 MB the first
  time and to nothing after that. The images are marked private, so a
  proxy in between doesn't store them.
- Dependencies updated: gunicorn 27.0.1 - when the container stops, a
  request arriving on an open connection is still answered instead of lost.

### Upgrade note
Nothing to do - pull the new image. The first visit after the update loads
the posters once more, in small; from then on they come from the browser's
own storage. `/data/thumbs/` appears on its own.

## [v0.6.1] – 2026-11-20

### Changed
- **A schedule on a day that doesn't exist now runs on the last day of the
  month.** `AUTO_SYNC_CRON="0 0 30 2 *"` - the 30th of February - was
  accepted as valid, but there was never a next run to compute. Wokearr now
  reads such a schedule as `0 0 L 2 *` (28 or 29 February) and says so in
  the log. Only schedules that would never run are touched: `0 0 31 * *`
  keeps skipping the shorter months, as cron defines it - write `L` for
  "last day of every month".
- Dependencies updated: gunicorn 27, croniter 7, click 8.5.1. One thing to
  know about croniter 7: a field that starts at its maximum with a step -
  `59/15`, `23/6` - now means just that one value; it used to be read like
  `*/15`. Ordinary schedules (`0 * * * *`, `*/15 * * * *`, `0 7-23 * * *`)
  run at exactly the same times as before.

### Fixed
- **A review that wasn't complete when it was first fetched stayed unknown
  for a week.** The autopilot can reach a new review page within minutes of
  its publication, before the page carries its TMDb link. Such a page was
  then left alone for seven days, so the title had a score on
  isitwokeornot.com but no badge in Plex. A page without a usable score is
  now tried again after an hour, then with a doubling pause up to the
  previous seven days. The same goes for pages that failed only because the
  site didn't answer during one run. Titles affected before this update are
  picked up on the next run, without a full rebuild.

### Upgrade note
Nothing to do - pull the new image. Titles that were missed are picked up
by the next autopilot run on their own.

## [v0.6.0] – 2026-11-09

### Security
Hardening from a second audit. None of it changes how Wokearr is used or
configured.
- **External input is validated.** A review page whose score isn't a whole
  number from 0 to 100, or whose JSON-LD isn't the expected shape, is
  skipped instead of stored - a bad value there used to stop every later
  render. Titles are cut to one line. A page or poster larger than expected
  is refused instead of read into memory, and request bodies are capped.
- **One job at a time.** Manual buttons and the autopilot run one after
  another; a click while something runs waits its turn (progress bar at 0),
  and a flood of clicks gets "busy" instead of a flood of Plex uploads. The
  library listing is kept for 30 seconds, so a burst of page loads can't tie
  up every worker thread.
- **The Plex token no longer travels in URLs.** Poster downloads send it as
  a header, like plexapi does - so it never reaches Plex's own log, a proxy
  log or an error message in the first place. A poster response Plex answers
  with an error is no longer cached as the "original".
- **Agent poster URLs are checked.** Plex hands out absolute URLs for agent
  posters; only public http(s) addresses are fetched, never something inside
  the local network.
- **Log lines can't be forged:** a line break in a title from Plex or
  isitwokeornot.com is escaped, so fail2ban sees what really happened.
- **The login form carries a token** tied to the session cookie, so a
  foreign page can't post wrong passwords from a visitor's browser and lock
  their address out. Logging out is a POST now; a `GET /logout` only goes
  back to the start page.
- **The container locks itself down:** the app process runs with
  `no-new-privs` and an empty capability bounding set whether or not the
  compose file asks for it. Only Wokearr's own files in `/data` are handed
  over to `PUID:PGID` on the first start - a folder mounted there by mistake
  keeps its owners.
- `/healthz` only says whether Wokearr is up; version and settings stay
  behind the login in `/api/status`.
- Dependencies: Pillow 12.3.0 → 13.0.0 (35 advisories published since the
  last audit, in image and archive handling - Pillow processes the posters),
  certifi 2026.7.22 → 2026.10.19 (PYSEC-2026-4320).
- The image build upgrades pip before installing anything - the base
  image's copy lags behind by months. pip never runs in the container itself.
- The dependency audit also runs every morning, not only on pull requests,
  and opens a GitHub issue when a pinned package has a known vulnerability.
- `requirements.txt` pins the transitive packages as well, so every image
  build ships the same set and the tests have seen exactly what runs - a
  rebuild had silently picked up python-dateutil 3.0.0 (and its new
  dependency tzdata). Dependabot bundles the weekly updates into one PR.

### Changed
- **A simpler top bar.** One button, **Update all**, runs the autopilot's
  three stages by hand (only new or changed titles are pushed; "Manual run"
  in the protocol) - until now that took three clicks in the right order.
  The single stages and the destructive jobs moved into a **More** menu,
  each with a line saying what it does, and got clearer names: "Compare with
  Plex, upload nothing" instead of "Sync Now", "Re-upload All Posters"
  (asks first) instead of "Push to Plex", "Reload Score Database
  Completely" instead of "Full Rebuild". Without Plex (demo mode) the
  buttons that need it are greyed out instead of answering with an error.
- **The button on a tile is now "Refresh"** instead of "Push": it fetches
  the title's review page from isitwokeornot.com again (only that page, not
  the sitemap), renders the badge with the current score and pushes it to
  Plex, seasons included - the whole programme for just this title. Shows up
  in the run protocol as "Title refresh". The "all" button in the top bar
  still only pushes.
- **Python 3.15.** The image is built on `python:3.15-slim` instead of
  3.12, and the tests run on the same interpreter. Dependencies updated
  (certifi, python-dateutil 4, tzdata); `six` is no longer shipped - nothing
  needs it any more. The GitHub Actions in the workflows moved to their
  Node 24 releases.

### Added
- `TRUSTED_PROXIES`: behind a reverse proxy, the login rate limit and the
  log can now see the real client. List the proxy's address or network, and
  Wokearr takes the client from that proxy's `X-Forwarded-For`; from anyone
  else the header stays ignored. Optional - nothing changes without it.

### Fixed
- **A title without an agent poster in Plex (typically a season) failed
  every run.** Since the render/upload split in September, the promised
  fallback - "the current poster is used as the base" - was never actually
  used: the title was retried every hour, the push failed with "no original
  poster in cache", the run was marked as failed and a notification went
  out. Now the current poster really is the base, provided it isn't one of
  Wokearr's own badges; if it is, the title is skipped with a note (pick
  another poster for it in Plex) and the run stays green. "Original
  posters: N newly fetched" now counts only posters that were found.
- After an update, browsers kept the previous `app.js` and `style.css` for
  hours and ran them against the new page - tiles showing `card.push`, a
  menu without styling. Static files now carry a content hash in their URL,
  so every update is picked up on the next page load.
- When one of several libraries can't be read (renamed, wrong type), the
  cleanup of cached posters is skipped for that run instead of treating the
  library's titles as removed.
- **Installed as a web app** (home screen on iPhone/Android): the status
  bar is dark like the rest of the page instead of white, the splash screen
  and app icon match, and the page keeps clear of the notch. A web app
  manifest (`/static/manifest.json`) with 192/512 px icons was added.
- The login fields are no longer focused automatically when the page
  opens: iOS only offers saved passwords (1Password, iCloud Keychain) on a
  tap, so the automatic focus kept the offer from appearing.

### Upgrade note
Nothing to do - pull the new image and everything keeps working. The
`/data` folder, settings and compose file stay as they are. Behind a
reverse proxy, `TRUSTED_PROXIES` is worth setting so the login rate limit
sees real clients instead of the proxy (see README).

## [v0.5.0] – 2026-10-18

### Security
- **The Plex token could leak.** Plex image URLs carry the token, and when
  such a request failed, the error message quoted the full URL - into the
  container log, the run protocol (visible in the UI) and notifications.
  Secrets (Plex token, login password, notification tokens, and anything
  passed as `token=`/`password=`/`apikey=` in a URL) are now removed from all
  three, tracebacks included. A stored run protocol is cleaned on the first
  start.
- **Cross-site requests:** with `AUTH_METHOD=none`, any web page the user
  visited could start a rebuild, a push or the poster cleanup with a plain
  cross-site POST. Requests that change something now always need the
  `X-Requested-With` header the UI sends, with or without a login.
- **Server-side request forgery:** review pages are only fetched from
  `https://isitwokeornot.com`; sitemap entries and redirects pointing
  elsewhere (e.g. into the local network) are ignored.
- Review links in the grid are only ever `https://isitwokeornot.com/...`
  links, never another scheme such as `javascript:`.
- Content Security Policy (per-request nonce for the one inline script),
  `X-Content-Type-Options: nosniff` and `Referrer-Policy: same-origin` on
  every response.
- Dependencies: Pillow 12.1.1 → 12.3.0 (16 known vulnerabilities in image and
  font handling), requests 2.32.3 → 2.34.2 (2), plexapi 4.18.2 → 4.18.3.
- **No longer runs as root**, but as user `1000:1000` (`PUID`/`PGID`). On
  startup `/data` is handed over to that user once, data from older versions
  included - nothing to do. Where that isn't possible (read-only or network
  mount), Wokearr keeps running as root as before; the log and the web UI then
  say what to change. `PUID=0` stays root.
- `docker-compose.yaml` sets `no-new-privileges`.
- `python app.py` (local development) no longer starts Werkzeug's debugger on
  all interfaces; it listens on 127.0.0.1, debugger only with `FLASK_DEBUG=1`.

### Added
- A test suite (`tests/`, pytest) and a GitHub Actions workflow that runs it
  together with a lint and a dependency audit on every pull request.
  Dependabot proposes updates for packages, the base image and actions weekly.
  A further CI job builds the image and starts it as users run it (update
  from a version that ran as root, read-only mount, `PUID=0`, `user:`).
- Every pull request gets a test image, `ghcr.io/jake-double-one/wokearr:pr-<number>`,
  to try a change on a real installation before it reaches `latest`.
- `licenses.txt`: the licenses of all libraries and other components in the
  image, with full texts - also in the image under `/usr/share/doc/wokearr/`.

### Changed
- Finished background jobs are no longer kept forever in memory; the latest
  50 stay available.
- An invalid poster id answers 404 instead of an error.
- The README points to the companion userscript,
  [isitwokeornot-tampermonkey-companion](https://github.com/Jake-double-one/isitwokeornot-tampermonkey-companion):
  isitwokeornot.com ↔ Seerr/Radarr/Sonarr buttons and a Woke Score row in Seerr.

### Upgrade note
If a request to Plex ever failed and notifications were on, the Plex token
may have been sent along. To renew it, sign out all devices in your Plex
account settings and update `PLEX_TOKEN`. Scripts calling the API directly
need the header `X-Requested-With: wokearr` for POST requests.

Wokearr now runs as user `1000:1000` and hands `/data` over on the first
start - the container log says so once. With a bind mount, the files on the
host then belong to `1000:1000`; set `PUID`/`PGID` for a different user.

## [v0.4.1] – 2026-09-26

### Added
- **Favicon and logo**: an open eye – "woke" literally means awake – in the
  UI's orange. Browser tab (SVG, plus a 16/32/48 px `favicon.ico`), iPhone
  home screen (`apple-touch-icon.png`) and the README title. `/favicon.ico`
  is served at the root as well and stays reachable with a login active.
- A screenshot in the README.

### Changed
- The eye replaces the "WA" mark in the header and on the login page.
- The README explains the difference between "scores updated" (review pages
  fetched again, e.g. an edited text) and "scores changed" (a title in your
  library got a new score) - only the latter triggers a notification.

### Fixed
- The next run in the footer used a two-digit hour in every language
  ("08:00 AM"); it now follows each language's usual short time ("8:00 AM"
  in English, "08:00" in German).

## [v0.4.0] – 2026-09-25

### Added
- **Optional login**, like Radarr and Sonarr, via `AUTH_METHOD`:
  - `none` (default) – no login, nothing changes for existing setups.
  - `basic` – the browser's login popup, e.g. for authentik's "Send
    HTTP-Basic Authentication". Radarr dropped Basic in v6, so this is where
    that setup still works.
  - `forms` – a login page like Radarr's, with "Remember me" (30 days) and a
    logout link.

  Both share one login from `AUTH_USERNAME` and `AUTH_PASSWORD` (or
  `AUTH_PASSWORD_FILE` for Docker secrets).
- A misconfigured login fails closed: Wokearr stays locked and names the
  reason instead of falling back to no login, and `/healthz` reports it as
  unhealthy.
- Failed logins are rate-limited per address (5 per 15 minutes) and logged in
  a fail2ban/CrowdSec-friendly form. Requests that change something need a
  header only the UI sends (CSRF protection). The `forms` session cookie is
  HttpOnly, SameSite=Lax, Secure over HTTPS, and ends when the password
  changes.

### Upgrade note
Nothing to do: the login is off (`AUTH_METHOD=none`) unless you set it. If
you had already put `AUTH_USERNAME`/`AUTH_PASSWORD` into your environment,
note that they only take effect together with `AUTH_METHOD=basic` or `forms` -
the startup log warns about that combination.

## [v0.3.2] – 2026-09-25

### Added
- **Notifications** for autopilot runs via `NOTIFY_URL`: Gotify
  (`gotify://`/`gotifys://`), ntfy (`ntfy://`/`ntfys://`) or any `http(s)://`
  webhook, with URL formats as in Apprise. `NOTIFY_ON` picks what's reported:
  `error` (a stage failed) and/or `changes` (new titles badged, scores of your
  titles changed). Test with `docker exec wokearr python notify.py`.
- **Sorting** in the filter bar: title, score or release date, ascending or
  descending, remembered per browser. Titles sort like Plex does ("Matrix,
  The").
- **Next autopilot run** shown in the footer.
- **Score changes by name**: the protocol counts how many of your titles got
  a new score, and lists them when a row is expanded (`Example Movie: 72 → 81`),
  along with titles badged for the first time. The container log lists every
  change isitwokeornot.com made.
- `TZ` for log times and the cron schedule, `LOG_LEVEL` for the detail of the
  container log.

### Changed
- **Container log rebuilt**: every line has a timestamp, level and area;
  errors come with their traceback; every run logs a start and a finished
  line with its numbers; the effective configuration is logged at startup
  (never tokens or passwords). Messages are always in English, whatever
  `LANGUAGE` says, so they can be searched and shared as they are.
- **Failed runs say why**: the protocol names the failed stage and the reason
  in plain words ("Score database failed: isitwokeornot.com not responding
  (timeout)"), the raw message is one tap away, and the browser shows the
  reason instead of just "error".
- **Autopilot stages fail independently**: if isitwokeornot.com is down, the
  run continues with the scores already known, so new Plex titles still get
  their badge. Only a failed Plex comparison skips the push.
- **Sitemap fetch retries once** on timeouts and server errors, and a failed
  fetch no longer uses up the cooldown.
- The delta in matched titles compares against the last run that counted
  them, so a score-database run in between no longer hides it.

### Fixed
- **A failed autopilot run looked like a quiet one.** It recorded only the
  numbers gathered up to the failure - dying in the first stage, it showed
  "no changes", indistinguishable from a healthy run. The error was only in
  the container log, without a timestamp.
- **Errors from the buttons weren't logged at all** - only kept in memory for
  the browser, gone after a reload or restart.
- **The cron schedule ran on UTC**: nothing passed a time zone into the
  container, so `0 7-23,0-2 * * *` meant UTC hours - 1-2 hours off from local
  time in Central Europe. The compose file now passes `TZ` through, and the
  image explicitly installs tzdata so it's guaranteed to take effect.
- A Plex connection error while listing the libraries was treated as "library
  not found" and skipped - with every library skipped, the orphan cleanup
  would have deleted every cached poster. Connection errors now fail the
  stage, and the orphan cleanup is skipped whenever Plex returns no titles.
- A library name Plex doesn't know is now logged, with the names it does
  know, instead of silently looking like an empty library.
- Titles and error messages are HTML-escaped in the grid and the protocol.

### Upgrade note
Set `TZ` (e.g. `Europe/Berlin`) if your `AUTO_SYNC_CRON` is meant in local
time - until now it was evaluated in UTC.

## [v0.3.1] – 2026-09-22

### Added
- **CHANGELOG.md** – this file. The auto-generated release notes were one
  bullet per pull request, which says little about what actually changed for
  someone deciding whether to update. Backfilled from v0.1.0 onwards,
  reconstructed from tags and merge history.

### Changed
- The version in the footer is now a link: a tagged version points at its
  release notes, `latest`/`dev` at the repository.

### Fixed
- **Review pages without a usable score were re-fetched on every run.** A page
  that yields no score (no `Review` block, no TMDb ID, an HTTP error, or a
  second review page for a TMDb ID already in the cache) never lands in the
  score cache, so the incremental sync kept treating it as a new title -
  indefinitely, once per run. Each attempt is now recorded per URL in
  `url_state.json`, and such a URL is only retried when the sitemap reports a
  change, or after a week at the earliest. Nothing to do on upgrade: the first
  run after it still fetches those URLs once, then leaves them alone.
- **The run protocol counted posters as "rendered" that weren't.** The render
  filter still compared against the bare score while the state file stores
  score *and* badge settings, so every title entered the render list on every
  run. The renderer itself correctly skipped them, but the counter went up
  anyway - a library-sized "rendered" number on runs that changed nothing.
- Two review pages claiming the same TMDb ID now resolve deterministically
  (by URL order) instead of depending on which request happened to finish
  first.
- A branded poster deleted from `/data/branded` is rendered again on the next
  sync, instead of being skipped because the state file still listed it.

## [v0.3.0] – 2026-09-19

### Added
- **Five score bands instead of three**, matching the official classification
  from isitwokeornot.com: 0–19 not woke, 20–39 slightly woke, 40–59 woke,
  60–79 very woke, 80–100 super woke. The filter bar now has five chips, named
  by band rather than by color.
- **Two color palettes** via `BADGE_COLOR_SCHEME`: `standard` (default)
  mirrors the colors isitwokeornot.com uses themselves, `modified` is an
  alternative green → yellow → orange → red → violet ramp.
- **Run protocol**: every run – autopilot or button – records what it changed
  (matched titles incl. the delta, scores updated, posters fetched/rendered/
  pushed, orphans cleaned, duration, trigger). Shown as one quiet footer line,
  expandable into a table. Stored as `run_history.json` in `/data`, so it
  survives restarts. Retention via `RUN_HISTORY_RETENTION` (`3d`/`4w`/`6m`,
  `0` keeps everything).
- **Version in the UI**: the footer shows the running version, plus the build
  date for `latest` images. Also exposed via `/healthz`.

### Changed
- Badge settings are now tracked per poster. Changing `BADGE_COLOR_SCHEME`,
  `BADGE_POSITION`, `BADGE_LABEL_STYLE` or `BADGE_WIDTH_PERCENT` takes effect
  automatically on the next sync instead of requiring a manual forced push.

### Upgrade note
The first run after this update re-renders and re-uploads **every** poster,
seasons included – the band colors changed, and without the new tracking
existing posters would silently keep their old three-band colors. Nothing to
do by hand, but expect a noticeably longer first run and corresponding load on
the Plex server.

## [v0.2.5] – 2026-09-16

### Added
- Polish and Turkish UI translations (now 7 languages).
- Seasons of a show are badged too, each on its own season poster with the
  show's score – previously only the show itself was badged, so browsing into
  a show hit unbadged season tiles.

### Changed
- **Breaking:** `AUTO_SYNC_INTERVAL_MINUTES` replaced by `AUTO_SYNC_CRON`, a
  standard 5-field cron expression (e.g. `0 * * * *`). Empty or `0` disables
  the autopilot, as before. An invalid expression is reported at startup and
  disables the autopilot instead of failing silently.
- The library-wide "Delete Old Posters in Plex" button now also covers season
  posters.

## [v0.2.4] – 2026-09-12

### Added
- UI internationalization via `LANGUAGE`, with `en-US` as default and as the
  per-key fallback for incomplete translations.
- French, Spanish and Italian translations.

### Changed
- README split: `README.md` is now English, `README.de.md` holds the German
  version.
- All remaining German code comments, docstrings and CLI output translated to
  English.
- Docker Compose service and container renamed from `woke-score` to `wokearr`.
  The data volume name was deliberately left unchanged so existing
  installations keep their cache and posters.

## [v0.2.3] – 2026-09-12

### Changed
- Score syncs now use the sitemap's `<lastmod>` to only re-fetch new or changed
  reviews instead of every title on each run – at the request of the
  isitwokeornot.com operator, to keep repeated runs light on their site.
- Links to review pages carry UTM parameters (`utm_source=wokearr`), also at
  their request, so they can see the traffic Wokearr sends them.

## [v0.2.2] – 2026-09-08

### Added
- `BADGE_WIDTH_PERCENT` to set the badge width relative to the poster width,
  with a hard 20% minimum so it stays readable on small posters.

### Changed
- Rendering and uploading split into separate stages, each with its own local
  file (`originals/`, `branded/`), so the burned-in result can be checked
  before anything reaches Plex. Buttons reorganized accordingly.
- Mobile layout reworked.
- Own poster uploads are now identified by Plex's own `upload://posters` key
  scheme instead of image content – this also catches uploads from before the
  badge marker existed.

### Fixed
- Poster display is no longer browser-cached, so updated posters actually show
  up instead of a stale image.
- Cleanup decisions are logged, making it traceable why a poster was kept or
  removed.

## [v0.2.1] – 2026-09-08

### Added
- Autopilot: score sync, poster cache, cleanup and auto-apply in one scheduled
  run.
- Old, self-uploaded poster versions in Plex are cleaned up, automatically
  after each push and manually for the whole library.

### Changed
- Applying badges and cleaning up posters run in parallel instead of
  sequentially (previously roughly 20 seconds per title).
- Original posters are fetched directly from Plex's agent candidates.

### Fixed
- Shape of the "woke" style badge.
- Duplicate badges caused by already-badged posters being used as the base.
- A missing original poster is now surfaced instead of failing quietly.

## [v0.2.0] – 2026-09-08

### Added
- Automatic cache refresh and a cooldown between sitemap fetches.
- `BADGE_LABEL_STYLE` to switch between `37%` and `37% woke`.

### Fixed
- Duplicate badges.

## [v0.1.1] – 2026-09-08

### Added
- Source footer linking to the title's page on isitwokeornot.com.

### Changed
- Cache build parallelized and made incremental, so repeated runs are fast.

### Fixed
- Progress display during the cache build.

## [v0.1.0] – 2026-09-08

Initial release: local web UI in Radarr/Sonarr style that badges Plex posters
with the woke score from isitwokeornot.com, matched via TMDb ID. Ships as a
ready-built image on GHCR for Docker Compose and Portainer.

---

Note: the tag `v0.2` points at the same commit as `v0.2.2` – an accidental
duplicate, not a separate release.

[Unreleased]: https://github.com/Jake-double-one/wokearr/compare/v0.5.0...main
[v0.7.2]: https://github.com/Jake-double-one/wokearr/compare/v0.7.1...v0.7.2
[v0.7.1]: https://github.com/Jake-double-one/wokearr/compare/v0.7.0...v0.7.1
[v0.7.0]: https://github.com/Jake-double-one/wokearr/compare/v0.6.1...v0.7.0
[v0.6.1]: https://github.com/Jake-double-one/wokearr/compare/v0.6.0...v0.6.1
[v0.6.0]: https://github.com/Jake-double-one/wokearr/compare/v0.5.0...v0.6.0
[v0.5.0]: https://github.com/Jake-double-one/wokearr/compare/v0.4.1...v0.5.0
[v0.4.1]: https://github.com/Jake-double-one/wokearr/compare/v0.4.0...v0.4.1
[v0.4.0]: https://github.com/Jake-double-one/wokearr/compare/v0.3.2...v0.4.0
[v0.3.2]: https://github.com/Jake-double-one/wokearr/compare/v0.3.1...v0.3.2
[v0.3.1]: https://github.com/Jake-double-one/wokearr/compare/v0.3.0...v0.3.1
[v0.3.0]: https://github.com/Jake-double-one/wokearr/compare/v0.2.5...v0.3.0
[v0.2.5]: https://github.com/Jake-double-one/wokearr/compare/v0.2.4...v0.2.5
[v0.2.4]: https://github.com/Jake-double-one/wokearr/compare/v0.2.3...v0.2.4
[v0.2.3]: https://github.com/Jake-double-one/wokearr/compare/v0.2.2...v0.2.3
[v0.2.2]: https://github.com/Jake-double-one/wokearr/compare/v0.2.1...v0.2.2
[v0.2.1]: https://github.com/Jake-double-one/wokearr/compare/v0.2.0...v0.2.1
[v0.2.0]: https://github.com/Jake-double-one/wokearr/compare/v0.1.1...v0.2.0
[v0.1.1]: https://github.com/Jake-double-one/wokearr/compare/v0.1.0...v0.1.1
[v0.1.0]: https://github.com/Jake-double-one/wokearr/releases/tag/v0.1.0
