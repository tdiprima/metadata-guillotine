"""Classification and the executable blocklist."""

import pytest

from guillotine.filetypes import FileKind, classify, is_blocked


@pytest.mark.parametrize(
    "filename,expected",
    [
        ("a.jpg", FileKind.IMAGE),
        ("A.JPEG", FileKind.IMAGE),
        ("a.heic", FileKind.IMAGE),
        ("a.mp4", FileKind.MEDIA),
        ("a.flac", FileKind.MEDIA),
        ("a.pdf", FileKind.DOCUMENT),
        ("a.docx", FileKind.DOCUMENT),
        ("a.xyz", FileKind.UNKNOWN),
        ("noextension", FileKind.UNKNOWN),
        ("", FileKind.UNKNOWN),
    ],
)
def test_classify(filename, expected):
    assert classify(filename) == expected


@pytest.mark.parametrize("filename", ["x.exe", "x.SH", "x.py", "x.so", "x.apk"])
def test_executables_are_blocked(filename):
    assert is_blocked(filename)


@pytest.mark.parametrize("filename", ["x.jpg", "x.pdf", "x.mp4", "noextension"])
def test_media_is_not_blocked(filename):
    assert not is_blocked(filename)


def test_double_extension_is_judged_on_the_last_one():
    # photo.jpg.exe is an executable, whatever it wants you to think.
    assert is_blocked("photo.jpg.exe")
    assert classify("photo.jpg.exe") == FileKind.UNKNOWN
