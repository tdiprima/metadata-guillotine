"""PDFs must never be cleaned with exiftool: its PDF edits are reversible."""

import pytest

from guillotine.errors import ScrubError, ToolError
from guillotine.scrubbers import document
from guillotine.tools import EXIFTOOL, find_tool, strip_with_exiftool

PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<< /Author (Somebody) >>\nendobj\n"


def test_pdf_without_mat2_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(
        document, "find_tool", lambda name: "/bin/exiftool" if name == EXIFTOOL else None
    )
    target = tmp_path / "report.pdf"
    target.write_bytes(PDF_BYTES)

    with pytest.raises(ScrubError, match="needs mat2"):
        document.scrub_document(target)


@pytest.mark.skipif(find_tool(EXIFTOOL) is None, reason="needs exiftool installed")
def test_exiftool_refuses_a_pdf_under_another_extension(tmp_path):
    target = tmp_path / "report.jpg"
    target.write_bytes(PDF_BYTES)

    with pytest.raises(ToolError, match="is a PDF"):
        strip_with_exiftool(target)

    assert target.read_bytes() == PDF_BYTES
