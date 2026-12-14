import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import banner  # noqa: E402


def test_largest_banner_that_fits_is_chosen():
    big = banner.load_lines(120, 50)
    assert len(big) > 20 and max(map(len, big)) <= 120          # crest + title
    medium = banner.load_lines(60, 50)
    assert 8 <= len(medium) < len(big) and max(map(len, medium)) <= 60
    assert max(map(len, banner.load_lines(40, 50))) <= 40          # compact
    assert banner.load_lines(20, 50) == ["TRANSLATE ANY BOOK"]
    assert len(banner.load_lines(120, 20)) < len(big)              # short terminal: no scrolling art


def test_every_variant_fits_and_says_the_name():
    for name in banner.VARIANTS:
        lines = banner._read_asset(name)
        text = "\n".join(lines)
        assert lines and ("TRANSLATE ANY BOOK" in text or "|_   _|" in text)
        assert all(ord(c) < 128 for c in text)                       # plain ASCII: works in every console
