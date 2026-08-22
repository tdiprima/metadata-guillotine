"""Naming rules: extensions, sanitisation, randomness, collisions."""

import pytest

from guillotine.naming import (
    MAX_STEM_LENGTH,
    build_output_name,
    next_available_name,
    random_stem,
    safe_extension,
    sanitize_stem,
)


class TestSafeExtension:
    def test_lowercases_and_keeps_the_dot(self):
        assert safe_extension("IMG_4929.JPG") == ".jpg"

    def test_missing_extension_yields_empty(self):
        assert safe_extension("README") == ""

    def test_trailing_dot_yields_empty(self):
        assert safe_extension("photo.") == ""

    def test_non_alphanumeric_extension_is_refused(self):
        assert safe_extension("payload.jp g") == ""
        assert safe_extension("payload.j-g") == ""

    def test_absurdly_long_extension_is_refused(self):
        assert safe_extension("x." + "a" * 40) == ""

    def test_path_traversal_in_the_extension_is_refused(self):
        assert safe_extension("evil.jpg/../../etc/passwd") == ""

    def test_only_the_last_extension_counts(self):
        assert safe_extension("archive.tar.gz") == ".gz"

    def test_dotfile_has_no_extension(self):
        assert safe_extension(".bashrc") == ""


class TestSanitizeStem:
    def test_keeps_safe_characters(self):
        assert sanitize_stem("holiday-photo_02.jpg") == "holiday-photo_02"

    def test_replaces_path_separators(self):
        assert "/" not in sanitize_stem("../../etc/passwd.jpg")

    def test_replaces_shell_metacharacters(self):
        cleaned = sanitize_stem("a;rm -rf $HOME`.jpg")
        assert all(character not in cleaned for character in ";$`& ")

    def test_punctuation_only_names_fall_back(self):
        assert sanitize_stem("___.jpg") == "file"
        assert sanitize_stem("...") == "file"

    def test_dotfile_name_keeps_its_word(self):
        # ".jpg" is a hidden file named "jpg", not an extension.
        assert sanitize_stem(".jpg") == "jpg"

    def test_long_names_are_truncated(self):
        assert len(sanitize_stem("x" * 500 + ".jpg")) == MAX_STEM_LENGTH

    def test_unicode_is_stripped_to_safe_ascii(self):
        assert sanitize_stem("Ausflug-Zürich-📍.jpg") == "Ausflug-Z_rich"


class TestRandomStem:
    def test_length_is_two_hex_characters_per_byte(self):
        assert len(random_stem(8)) == 16

    def test_stems_do_not_repeat(self):
        assert len({random_stem(8) for _ in range(2000)}) == 2000

    def test_zero_bytes_is_refused(self):
        with pytest.raises(ValueError):
            random_stem(0)


class TestBuildOutputName:
    def test_randomized_name_keeps_only_the_extension(self):
        name = build_output_name("IMG_4929.JPG", randomize=True, name_bytes=8)
        assert name.endswith(".jpg")
        assert "IMG" not in name
        assert "4929" not in name

    def test_preserved_name_is_sanitised(self):
        assert build_output_name("../evil.PNG", randomize=False, name_bytes=8) == "evil.png"

    def test_extensionless_input_stays_extensionless(self):
        assert "." not in build_output_name("NOTES", randomize=True, name_bytes=4)


class TestNextAvailableName:
    def test_free_name_is_returned_unchanged(self):
        assert next_available_name(set(), "a.jpg") == "a.jpg"

    def test_first_collision_gets_suffix_one(self):
        assert next_available_name({"a.jpg"}, "a.jpg") == "a-1.jpg"

    def test_repeated_collisions_keep_counting(self):
        taken = {"a.jpg", "a-1.jpg", "a-2.jpg"}
        assert next_available_name(taken, "a.jpg") == "a-3.jpg"

    def test_extensionless_collision(self):
        assert next_available_name({"notes"}, "notes") == "notes-1"
