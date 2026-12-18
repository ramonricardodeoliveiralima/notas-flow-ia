
import pytest

from text_normalizer import TextNormalizer


def test_ignores_uppercase_and_lowercase():
    assert TextNormalizer.are_equal("POLTRONA", "poltrona")


def test_preserves_accents_by_default():
    assert not TextNormalizer.are_equal("Juçara", "Jucara")


def test_can_ignore_accents():
    assert TextNormalizer.are_equal(
        "Juçara",
        "Jucara",
        ignore_accents=True,
    )


def test_removes_duplicate_spaces():
    assert TextNormalizer.are_equal(
        "Mesa   de centro",
        "Mesa de centro",
    )


def test_preserves_prices():
    assert TextNormalizer.normalize("3.780,00") == "3.780,00"


def test_preserves_original_string():
    original = "  POLTRONA JUÇARA  "
    TextNormalizer.normalize(original)

    assert original == "  POLTRONA JUÇARA  "


def test_rejects_non_string_values():
    with pytest.raises(TypeError):
        TextNormalizer.normalize(123)
