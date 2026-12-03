# -*- coding: utf-8 -*-

from dataclasses import dataclass
from io import BytesIO, StringIO

import pytest
from pikepdf import Pdf

from PyPDFForm import InvalidOperationError, PdfArray, PdfWrapper
from tests.support.builders import text_fields


@dataclass
class _Stream:
    # a stream without a position, whose first reads can fail
    text: str
    failures: int = 0

    def read(self):
        if self.failures:
            self.failures -= 1
            raise BrokenPipeError
        text, self.text = self.text, ""
        return text


class _UnmovableStream(_Stream):
    def tell(self):
        return 0

    def seek(self, _):
        raise OSError


def _get_scripts(output, name):
    with Pdf.open(BytesIO(output)) as pdf:
        (field,) = [
            annot for page in pdf.pages for annot in page.Annots if str(annot.T) == name
        ]
        return {event: str(action.JS) for event, action in field.AA.items()}


@pytest.mark.parametrize("opened", [False, True], ids=["stream", "file"])
def test_merge_keeps_queued_scripts(tmp_path, opened):
    def script(name):
        text = f"app.alert('{name}');"
        if not opened:
            return StringIO(text)
        path = tmp_path / f"{name}.js"
        path.write_text(text)
        return open(path)

    first = PdfWrapper(text_fields(["first"]))
    source = PdfWrapper(text_fields(["second"]))
    widget = source.widgets["second"]
    with script("written") as a, script("replaced") as b, script("queued") as c:
        # one script is written, then two are queued, and the last one wins
        widget.on_hovered_over_javascript = a
        source.read()
        widget.on_hovered_over_javascript = b
        widget.on_hovered_over_javascript = c

        outputs = [PdfArray([first, source]).merge().pdf.read() for _ in range(2)]
        outputs += [source.read(), PdfArray([source]).merge().pdf.read()]

    for output in outputs:
        assert _get_scripts(output, "second") == {"/E": "app.alert('queued');"}


@pytest.mark.parametrize("stream", [StringIO, _Stream, _UnmovableStream])
def test_merge_again_after_failed_script(stream):
    first = PdfWrapper(text_fields(["first"]))
    source = PdfWrapper(text_fields(["second"]))
    widget = source.widgets["second"]
    widget.on_hovered_over_javascript = stream("enter")
    widget.on_hovered_off_javascript = _Stream("leave", failures=1)

    with pytest.raises(BrokenPipeError):
        PdfArray([first, source]).merge()
    outputs = [PdfArray([first, source]).merge().pdf.read(), source.read()]

    for output in outputs:
        assert _get_scripts(output, "second") == {"/E": "enter", "/X": "leave"}


@pytest.mark.parametrize("fails", [True, False])
def test_merge_keeps_position_of_script(fails):
    script = StringIO("skipped, kept")
    script.seek(len("skipped, "))
    source = PdfWrapper(text_fields(["x"]))
    source.widgets["x"].on_hovered_over_javascript = script
    inputs = PdfArray([PdfWrapper(text_fields(["x"])), source])

    if fails:
        with pytest.raises(InvalidOperationError):
            inputs.merge(fail_on_duplicate_names=True)
    else:
        pdf, _ = inputs.merge()
        assert _get_scripts(pdf.read(), "x-1") == {"/E": "kept"}

    assert script.read() == "kept"


def test_merge_keeps_shared_script():
    # one stream queued for two events is read for the first one, as by read()
    script = StringIO("shared")
    inputs = PdfArray(PdfWrapper(text_fields([name])) for name in ("x", "y"))
    inputs[1].widgets["y"].on_hovered_over_javascript = script
    inputs[1].widgets["y"].on_hovered_off_javascript = script

    outputs = [inputs.merge().pdf.read() for _ in range(2)]

    for output in (*outputs, inputs[1].read()):
        assert _get_scripts(output, "y") == {"/E": "shared", "/X": ""}
