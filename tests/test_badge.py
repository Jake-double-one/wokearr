"""The badge itself: drawn onto the poster in every setting, marked as
Wokearr's, and only rendered again when something changed."""
import io
import itertools
import json
from unittest.mock import MagicMock

import pytest
from PIL import Image

import badge

PLEX = {"PLEX_URL": "http://plex.local:32400", "PLEX_TOKEN": "t" * 20}


def _poster(path, size=(400, 600), mode="RGB", fmt="JPEG", color=None):
    Image.new(mode, size, color if color is not None else (40, 60, 80)[:len(mode)] if mode != "L" else 60).save(path, fmt)
    return str(path)


@pytest.mark.parametrize("score, band", [
    (0, "not_woke"), (19, "not_woke"), (20, "slightly_woke"), (39, "slightly_woke"), (40, "woke"), (59, "woke"),
    (60, "very_woke"), (79, "very_woke"), (80, "super_woke"), (100, "super_woke"),
])
def test_band_boundaries(score, band):
    assert badge.score_band(score) == band


def test_every_band_has_a_colour_in_every_scheme():
    for scheme, score in itertools.product(badge.COLOR_SCHEMES, (0, 25, 50, 70, 95)):
        colour = badge.score_color(score, scheme)
        assert len(colour) == 3 and all(0 <= c <= 255 for c in colour)
    assert badge.score_color(50, "no such scheme") == badge.score_color(50, badge.DEFAULT_COLOR_SCHEME)


@pytest.mark.parametrize("position", ["top-right", "top-left", "bottom-right", "bottom-left", "nonsense"])
@pytest.mark.parametrize("style", ["percent", "woke", "nonsense"])
def test_badge_is_drawn_in_every_position_and_style(tmp_path, position, style):
    src, out = _poster(tmp_path / "in.jpg"), tmp_path / "out.jpg"
    for scheme, score, width in itertools.product(list(badge.COLOR_SCHEMES) + ["nonsense"], (0, 55, 100), (20.0, 35.0)):
        badge.add_badge(src, score, str(out), position=position, label_style=style, width_percent=width, color_scheme=scheme)
        with Image.open(out) as result:
            assert result.format == "JPEG" and result.size == (400, 600) and result.mode == "RGB"
            assert result.info.get("comment") == badge.BADGE_MARKER


@pytest.mark.parametrize("position, corner", [
    ("top-right", (0.85, 0.10)), ("top-left", (0.15, 0.10)), ("bottom-right", (0.85, 0.90)), ("bottom-left", (0.15, 0.90)),
])
def test_badge_sits_in_the_corner_asked_for(tmp_path, position, corner):
    """The poster is one flat colour: where the picture changed is where the badge is."""
    src, out = _poster(tmp_path / "in.png", fmt="PNG"), tmp_path / "out.jpg"
    badge.add_badge(src, 86, str(out), position=position)
    with Image.open(out) as result:
        result = result.convert("RGB")
        changed = [(x, y) for x in range(0, 400, 4) for y in range(0, 600, 4)
                   if max(abs(a - b) for a, b in zip(result.getpixel((x, y)), (40, 60, 80), strict=True)) > 40]
    assert changed
    cx, cy = sum(x for x, _ in changed) / len(changed) / 400, sum(y for _, y in changed) / len(changed) / 600
    assert abs(cx - corner[0]) < 0.15 and abs(cy - corner[1]) < 0.15, (cx, cy)


def test_bigger_width_setting_draws_a_bigger_badge(tmp_path):
    src = _poster(tmp_path / "in.png", fmt="PNG")

    def changed_pixels(width):
        out = tmp_path / f"out{width}.jpg"
        badge.add_badge(src, 86, str(out), width_percent=width)
        with Image.open(out) as result:
            result = result.convert("RGB")
            return sum(1 for x in range(0, 400, 4) for y in range(0, 600, 4)
                       if max(abs(a - b) for a, b in zip(result.getpixel((x, y)), (40, 60, 80), strict=True)) > 40)

    assert changed_pixels(40.0) > changed_pixels(20.0) * 2


@pytest.mark.parametrize("mode, size, fmt", [
    ("RGBA", (300, 450), "PNG"), ("L", (300, 450), "JPEG"), ("CMYK", (300, 450), "JPEG"),
    ("RGB", (20, 30), "JPEG"), ("RGB", (1600, 900), "JPEG"), ("P", (300, 450), "PNG"),
])
def test_unusual_posters_still_get_a_badge(tmp_path, mode, size, fmt):
    src, out = tmp_path / "in.img", tmp_path / "out.jpg"
    Image.new(mode, size).save(src, fmt)
    badge.add_badge(str(src), 55, str(out))
    with Image.open(out) as result:
        assert result.size == size and result.format == "JPEG"


def test_only_our_own_badge_is_recognised_as_ours(make_app, tmp_path):
    wa = make_app(**PLEX)
    src, out = _poster(tmp_path / "in.jpg"), tmp_path / "out.jpg"
    badge.add_badge(src, 50, str(out))
    assert wa.plexlib._is_own_badge(out.read_bytes()) is True
    assert wa.plexlib._is_own_badge(open(src, "rb").read()) is False
    assert wa.plexlib._is_own_badge(b"not an image") is None and wa.plexlib._is_own_badge(None) is None
    foreign = io.BytesIO()
    Image.new("RGB", (10, 10)).save(foreign, "JPEG", comment=b"someone else")
    assert wa.plexlib._is_own_badge(foreign.getvalue()) is False


def test_render_writes_the_branded_poster_and_skips_what_is_unchanged(make_app, tmp_path):
    wa = make_app(**PLEX)
    item = MagicMock(ratingKey=5, parentTitle=None)
    item.title = "Example Movie"
    _poster(wa.config.ORIGINALS_DIR / "5.jpg")
    path = wa.posters.render_branded_image(item, {"score": 86})
    assert path == wa.config.BRANDED_DIR / "5.jpg" and wa.plexlib._is_own_badge(path.read_bytes()) is True
    first = path.read_bytes()
    stamp = path.stat().st_mtime_ns
    assert wa.posters.render_branded_image(item, {"score": 86}).stat().st_mtime_ns == stamp, "same score: left alone"
    wa.posters.render_branded_image(item, {"score": 12})
    assert path.read_bytes() != first, "new score: rendered again"
    assert json.loads(wa.config.RENDERED_STATE_FILE.read_text())["5"][0] == 12
    second = path.read_bytes()
    wa.posters.render_branded_image(item, {"score": 12}, force=True)
    assert path.read_bytes() == second
    assert wa.plexlib._is_own_badge((wa.config.ORIGINALS_DIR / "5.jpg").read_bytes()) is False, "the original stays clean"


def test_render_without_a_cached_original_says_so(make_app):
    wa = make_app(**PLEX)
    item = MagicMock(ratingKey=6, parentTitle=None)
    item.title = "Example Movie"
    with pytest.raises(FileNotFoundError):
        wa.posters.render_branded_image(item, {"score": 50})
    assert not (wa.config.BRANDED_DIR / "6.jpg").exists()
