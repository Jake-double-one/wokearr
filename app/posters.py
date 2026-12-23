"""
Posters on disk: rendering the badge onto the cached original, uploading the
result, the small versions for the grid, and what was last rendered and pushed.
"""

import io
from pathlib import Path
from PIL import Image, ImageOps
from badge import add_badge, BAND_KEYS, COLOR_SCHEMES
from logsetup import get_logger
import storage
import config
import runlog
import plexlib
from config import t

log_plex = get_logger("plex-sync")


def _load_state_file(path: Path) -> dict:
    return storage.read_json(path, {})


def _record_state(path: Path, rating_key, value) -> None:
    with config._state_lock:
        state = _load_state_file(path)
        state[str(rating_key)] = value
        storage.write_json(path, state)


def band_styles() -> dict:
    """Band key -> {"color", "text"} for the active palette, handed to the
    template as CSS variables. The text color follows the background's
    perceived brightness, so both palettes stay legible without a hardcoded
    special case per color (the old CSS only special-cased yellow)."""
    styles = {}
    for key in BAND_KEYS:
        r, g, b = COLOR_SCHEMES[config.BADGE_COLOR_SCHEME][key]
        brightness = 0.299 * r + 0.587 * g + 0.114 * b
        styles[key] = {
            "color": f"#{r:02x}{g:02x}{b:02x}",
            "text": "#2a1e00" if brightness > 150 else "#ffffff",
        }
    return styles


def _badge_fingerprint() -> str:
    """
    Short fingerprint of every setting that is burned into the image. Stored
    alongside the score in rendered_state/pushed_state, so changing a badge
    setting re-renders AND re-uploads on the next sync - the score alone
    wouldn't change, so otherwise old badges would silently stay put.
    """
    return f"{config.BADGE_COLOR_SCHEME}|{config.BADGE_POSITION}|{config.BADGE_LABEL_STYLE}|{config.BADGE_WIDTH_PERCENT:g}"


def _state_value(score) -> list:
    """State entry for a score under the current badge settings. Entries
    written before this existed were plain numbers and simply compare as
    unequal - which correctly triggers a one-time re-render."""
    return [score, _badge_fingerprint()]


def render_branded_image(item, entry: dict, force: bool = False) -> Path:
    """
    Burns the score from 'entry' onto the locally cached original poster of
    'item' (see ORIGINALS_DIR) and saves the result under
    BRANDED_DIR/<ratingKey>.jpg - a pure local file operation, no Plex
    contact. Anyone who wants to check whether a badge looks right can open
    this file directly in the Docker volume before anything reaches Plex.

    Skips rendering if already rendered with the same score
    (RENDERED_STATE_FILE), unless force=True. Needs an already-cached
    original (see fetch_original_poster_bytes) - otherwise raises FileNotFoundError.
    """
    rk = str(item.ratingKey)
    branded_path = config.BRANDED_DIR / f"{rk}.jpg"
    rendered_state = _load_state_file(config.RENDERED_STATE_FILE)
    if not force and branded_path.exists() and rendered_state.get(rk) == _state_value(entry["score"]):
        return branded_path

    original_path = config.ORIGINALS_DIR / f"{rk}.jpg"
    if not original_path.exists():
        raise FileNotFoundError(t("render.missing_original", title=plexlib._display_title(item)))

    add_badge(
        str(original_path),
        entry["score"],
        str(branded_path),
        position=config.BADGE_POSITION,
        label_style=config.BADGE_LABEL_STYLE,
        width_percent=config.BADGE_WIDTH_PERCENT,
        color_scheme=config.BADGE_COLOR_SCHEME,
    )
    _record_state(config.RENDERED_STATE_FILE, rk, _state_value(entry["score"]))
    return branded_path


def push_to_plex(plex, item, entry: dict, force: bool = False) -> None:
    """
    Uploads the locally branded poster (see render_branded_image, rendered
    on demand if needed) to Plex and afterwards (if enabled) cleans up old
    self-uploads. Tracks the uploaded score (PUSHED_STATE_FILE). Shared by
    "Push to Plex" and the autopilot.
    """
    if not (config.ORIGINALS_DIR / f"{item.ratingKey}.jpg").exists():
        # Not synced yet, or nothing was found last time - look again, so a
        # poster picked in Plex in the meantime is used
        data, _ = plexlib.fetch_original_poster_bytes(plex, item)
        if data is None:
            raise plexlib.NoOriginalPoster(plexlib._display_title(item))
    branded_path = render_branded_image(item, entry, force=force)
    item.uploadPoster(filepath=str(branded_path))
    if config.CLEANUP_OLD_POSTERS:
        plexlib.cleanup_old_uploaded_posters(plex, item)
    _record_state(config.PUSHED_STATE_FILE, item.ratingKey, _state_value(entry["score"]))


def _poster_version(rating_key) -> str | None:
    """Changes whenever the cached original of this title changes - part of
    the poster URL the grid uses, so a browser may keep the image for good
    and still never shows an outdated one. None without a cached original."""
    try:
        stat = (config.ORIGINALS_DIR / f"{rating_key}.jpg").stat()
    except OSError:
        return None
    return f"{stat.st_mtime_ns:x}-{stat.st_size:x}-{config.POSTER_THUMB_WIDTH}"


def _shrink_poster(data: bytes) -> bytes:
    """The poster as a JPEG POSTER_THUMB_WIDTH pixels wide. Raises if the
    bytes aren't an image Pillow can read."""
    with Image.open(io.BytesIO(data)) as im:
        im.draft("RGB", (config.POSTER_THUMB_WIDTH, config.POSTER_THUMB_WIDTH * 3))  # JPEG: decode at reduced size
        im = ImageOps.exif_transpose(im)
        if im.mode != "RGB":
            im = im.convert("RGB")
        if im.width > config.POSTER_THUMB_WIDTH:
            height = max(1, round(im.height * config.POSTER_THUMB_WIDTH / im.width))
            im = im.resize((config.POSTER_THUMB_WIDTH, height), Image.LANCZOS)
        out = io.BytesIO()
        im.save(out, "JPEG", quality=config.POSTER_THUMB_QUALITY, optimize=True, progressive=True)
        return out.getvalue()


def _poster_thumbnail(rating_key: str, original: Path) -> bytes:
    """The grid's small version of a cached original, from THUMBS_DIR if it
    is still current (it carries its original's modification time), made
    and stored otherwise. An original Pillow can't read is passed on as it
    is; a folder that can't be written just means no stored copy."""
    stat = original.stat()
    thumb = config.THUMBS_DIR / f"{rating_key}.jpg"
    try:
        if thumb.stat().st_mtime_ns == stat.st_mtime_ns:
            return thumb.read_bytes()
    except OSError:
        pass
    data = original.read_bytes()
    try:
        small = _shrink_poster(data)
    except Exception as e:
        log_plex.debug("No thumbnail for %s (%s) - serving the original.", original.name, runlog._describe(e))
        return data
    try:
        # In one step (see storage), so a request arriving meanwhile never
        # reads half a file
        storage.write_atomic(thumb, small, mtime_ns=stat.st_mtime_ns)
    except OSError as e:
        log_plex.debug("Could not store the thumbnail for %s: %s", original.name, e)
    return small
