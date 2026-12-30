import os
import re
from io import BytesIO

import pytest
from pikepdf import Array, Dictionary, Name, Pdf, Stream, String
from pypdf import PdfWriter
from pypdf.generic import (
    IndirectObject,
    NameObject,
    NullObject,
    NumberObject,
)

from PyPDFForm import Fields, PdfWrapper
from PyPDFForm._lib.operations.remove import get_field_keys
from tests.support.builders import (
    drawing_images,
    drawing_signatures,
    get_field,
    group_fields,
    save,
    with_field_cycle,
    with_named_parent_cycle,
    with_radio_group_in_parent_cycle,
)


@pytest.mark.parametrize(
    ("shape", "key", "short_key"),
    [
        # "a" and "b" are each other's parent
        ("named", "b.a.test", "test"),
        # the widget has no name, so the key is its field's
        ("unnamed", "b.a", "a"),
        ("listed", "b.a", "a"),
        ("root", "b.a", "a"),
        # the parent of "a" is the field
        ("field", "a.test", "test"),
    ],
)
def test_full_widget_name_with_parent_cycle(
    template_stream,
    shape,
    key,
    short_key,
    assert_round_trip,
    assert_widgets_match_output,
):
    stream = with_named_parent_cycle(template_stream, shape)
    others = ["check", "test_2", "check_2", "test_3", "check_3"]
    # the key ends before a field is reached a second time
    obj = PdfWrapper(stream, use_full_widget_name=True)
    assert list(obj.widgets) == [key, *others]
    # the field and its widget have the same key for removal
    assert get_field_keys(stream, True) == {key, *others}
    original = obj.read()
    # the cycle is reached before any flags, so changing one raises
    obj.widgets[key].readonly = True

    with pytest.raises(ValueError, match="the /Parent chain of the field has a cycle"):
        obj.read()

    assert obj.widgets[key].readonly is False
    assert obj.read() == original

    obj.fill({key: "foo"})
    assert_round_trip(obj, {key: "foo"})
    assert_widgets_match_output(obj)

    # removing the field raises and changes nothing, with full names or without
    without_full_names = PdfWrapper(stream)
    without_full_names.fill({short_key: "foo"})
    for each, name in ((obj, key), (without_full_names, short_key)):
        filled = each.read()

        with pytest.raises(
            ValueError, match="the /Parent chain of the field has a cycle"
        ):
            each.remove_fields([name])

        assert each.read() == filled
        assert each.data[name] == "foo"


@pytest.mark.parametrize("shape", ["group", "mutual", "listing", "three"])
@pytest.mark.parametrize("use_full_widget_name", [False, True])
def test_remove_fields_in_parent_cycle(
    template_stream, shape, use_full_widget_name, assert_widgets_match_output
):
    obj = PdfWrapper(
        with_field_cycle(template_stream, shape),
        use_full_widget_name=use_full_widget_name,
    )
    data = {}
    for key in obj.widgets:
        assert key is not None
        short = key.split(".")[-1]
        if short.startswith("test"):
            data[key] = short
    obj.fill(data)
    original = obj.read()
    keys = list(obj.widgets)
    test = next(key for key, short in data.items() if short == "test")

    # which fields are below "test", and would go with it, isn't defined, so
    # removing it raises and changes nothing, including the other field
    with pytest.raises(ValueError, match="the /Parent chain of the field has a cycle"):
        obj.remove_fields([test, "check"])

    assert obj.read() == original
    assert list(obj.widgets) == keys
    assert_widgets_match_output(obj)

    # a field outside the cycle can be removed
    obj.remove_fields(["check"])
    assert list(obj.widgets) == [key for key in keys if key != "check"]
    assert all(obj.data[key] == value for key, value in data.items())


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("SignatureField", "SignatureField"),
        ("SignatureField", "TextField"),
        ("ImageField", "TextField"),
    ],
)
@pytest.mark.parametrize("listing", [False, True], ids=["parents", "listing"])
def test_fill_consumed_widget_in_parent_cycle(
    template_stream, image_samples, first, second, listing
):
    obj = PdfWrapper(template_stream)
    obj.bulk_create_fields(
        [
            getattr(Fields, first)("first", 1, 100, 600, width=100, height=40),
            getattr(Fields, second)("second", 1, 300, 600, width=100, height=40),
        ]
    )
    # the two fields are each other's parent, and may list each other as kids
    with Pdf.open(BytesIO(obj.read())) as pdf:
        first_field, second_field = get_field(pdf, "first"), get_field(pdf, "second")
        first_field.Parent = second_field
        second_field.Parent = first_field
        if listing:
            first_field.Kids = Array([second_field])
            second_field.Kids = Array([first_field])
        stream = save(pdf)

    # the image and signature fields are drawn with draw_on_page
    obj = drawing_signatures(
        drawing_images(PdfWrapper(stream, use_full_widget_name=True))
    )
    image = os.path.join(image_samples, "sample_signature.png")
    obj.fill(
        {
            "second.first": image,
            "first.second": image if second == "SignatureField" else "foo",
        }
    )
    widgets = PdfWrapper(obj.read(), use_full_widget_name=True).widgets
    assert obj.data == {key: widget.value for key, widget in widgets.items()}

    # an image or signature widget is drawn and leaves the page, which doesn't
    # change the other field's key before it is filled
    assert {
        key: widget.value
        for key, widget in widgets.items()
        if key is not None and key.split(".")[-1] in ("first", "second")
    } == ({} if second == "SignatureField" else {"first.second": "foo"})
    with Pdf.open(BytesIO(obj.read())) as pdf:
        roots = [
            field
            for field in pdf.Root.AcroForm.Fields
            if str(field.get("/T")) in ("first", "second")
        ]
        remaining = [
            annot
            for page in pdf.pages
            for annot in page.get("/Annots", [])
            if str(annot.get("/T")) in ("first", "second")
        ]
        if second == "SignatureField":
            assert not roots
            assert not remaining
        else:
            (child,) = remaining
            (parent,) = roots
            assert child.T == "second"
            assert child.Parent.objgen == parent.objgen
            assert set(parent.keys()) == {"/T", "/Kids"}
            assert parent.T == "first"
            assert [kid.objgen for kid in parent.Kids] == [child.objgen]
            assert not child.get("/Kids")


@pytest.mark.parametrize("listing", [False, True], ids=["parents", "listing"])
def test_fill_kept_image_in_parent_cycle(template_stream, image_samples, listing):
    # an image field that is shown in its widget keeps its place in a parent
    # cycle, and so does the text field it is filled with
    obj = PdfWrapper(template_stream).bulk_create_fields(
        [
            Fields.ImageField("first", 1, 100, 600, width=100, height=40),
            Fields.TextField("second", 1, 300, 600, width=100, height=40),
        ]
    )
    with Pdf.open(BytesIO(obj.read())) as pdf:
        first_field, second_field = get_field(pdf, "first"), get_field(pdf, "second")
        first_field.Parent = second_field
        second_field.Parent = first_field
        if listing:
            first_field.Kids = Array([second_field])
            second_field.Kids = Array([first_field])
        stream = save(pdf)

    obj = PdfWrapper(stream, use_full_widget_name=True)
    image = obj.widgets["second.first"]
    obj.fill(
        {
            "second.first": os.path.join(image_samples, "sample_signature.png"),
            "first.second": "foo",
        }
    )
    output = obj.read()

    assert obj.widgets["second.first"] is image
    assert obj.data["second.first"] is None
    assert obj.data["first.second"] == "foo"
    reopened = PdfWrapper(output, use_full_widget_name=True)
    assert reopened.data == obj.data

    # assert_annotations_preserved can't name the fields of a cycle
    def describe(pdf):
        return [
            [str(each.get("/T")) for each in pdf.Root.AcroForm.Fields],
            [str(each.get("/T")) for each in pdf.pages[0].get("/Annots", [])],
        ]

    with Pdf.open(BytesIO(stream)) as before, Pdf.open(BytesIO(output)) as pdf:
        assert describe(pdf) == describe(before)
        first_field, second_field = get_field(pdf, "first"), get_field(pdf, "second")
        assert first_field.Parent.objgen == second_field.objgen
        assert second_field.Parent.objgen == first_field.objgen
        assert Name.I in first_field.MK
        assert isinstance(first_field.AP.N, Stream)


@pytest.mark.parametrize("kind", ["ImageField", "SignatureField"])
@pytest.mark.parametrize("siblings", [False, True])
def test_fill_consumed_widget_below_parent(
    template_stream, image_samples, kind, siblings
):
    obj = PdfWrapper(template_stream).bulk_create_fields(
        [
            getattr(Fields, kind)("first", 1, 100, 600, width=100, height=40),
            Fields.TextField("second", 1, 300, 600, width=100, height=40),
        ]
    )
    with Pdf.open(BytesIO(obj.read())) as pdf:
        first, second = get_field(pdf, "first"), get_field(pdf, "second")
        top = pdf.make_indirect(Dictionary(T=String("top"), Kids=Array([first])))
        if siblings:
            top.Kids = Array(
                [
                    Dictionary(T="before", FT=Name.Tx),
                    first,
                    Dictionary(T="after", FT=Name.Tx),
                ]
            )
        first.Parent = top
        first.Kids = Array([second])
        second.Parent = first
        pdf.Root.AcroForm.Fields = Array(
            [
                field
                for field in pdf.Root.AcroForm.Fields
                if field.objgen not in (first.objgen, second.objgen)
            ]
            + [top]
        )
        stream = save(pdf)

    # the image and signature fields are drawn with draw_on_page
    form = drawing_signatures(
        drawing_images(PdfWrapper(stream, use_full_widget_name=True))
    )
    image = os.path.join(image_samples, "sample_signature.png")
    form.fill({"top.first": image, "top.first.second": "foo"})
    output = form.read()
    assert form.data["top.first.second"] == "foo"
    assert form.data == PdfWrapper(output, use_full_widget_name=True).data
    with Pdf.open(BytesIO(output)) as pdf:
        top = get_field(pdf, "top")
        assert [str(kid.T) for kid in top.Kids] == (
            ["before", "first", "after"] if siblings else ["first"]
        )
        parent = top.Kids[1 if siblings else 0]
        assert set(parent.keys()) == {"/T", "/Kids", "/Parent"}
        assert parent.Parent.objgen == top.objgen
        (child,) = parent.Kids
        assert child.Parent.objgen == parent.objgen
        assert [
            a.objgen
            for a in pdf.pages[0].Annots
            if str(a.get("/T")) in ("first", "second")
        ] == [child.objgen]


@pytest.mark.parametrize("nested", [False, True])
def test_fill_consumed_widget_with_inline_child(template_stream, image_samples, nested):
    fields = [Fields.ImageField("first", 1, 100, 600, width=100, height=40)]
    image = os.path.join(image_samples, "sample_signature.png")
    data = {"first": image}
    if nested:
        fields.append(Fields.SignatureField("outer", 1, 300, 600, width=100, height=40))
        data["outer"] = image
    obj = PdfWrapper(template_stream).bulk_create_fields(fields)
    with Pdf.open(BytesIO(obj.read())) as pdf:
        first = get_field(pdf, "first")
        first.Kids = Array([Dictionary(T="note", FT=Name.Tx, V="kept", Parent=first)])
        if nested:
            outer = get_field(pdf, "outer")
            first.Parent = outer
            outer.Kids = Array([first])
            pdf.Root.AcroForm.Fields = Array(
                field
                for field in pdf.Root.AcroForm.Fields
                if field.objgen != first.objgen
            )
        stream = save(pdf)

    # the image and signature fields are drawn with draw_on_page
    form = drawing_signatures(drawing_images(PdfWrapper(stream))).fill(data)
    assert data.keys().isdisjoint(form.widgets)
    with Pdf.open(BytesIO(form.read())) as pdf:
        parent = get_field(pdf, "outer" if nested else "first")
        assert set(parent.keys()) == {"/T", "/Kids"}
        if nested:
            (inner,) = parent.Kids
            assert inner.Parent.objgen == parent.objgen
            assert inner.T == "first"
            assert set(inner.keys()) == {"/T", "/Kids", "/Parent"}
            parent = inner
        (child,) = parent.Kids
        assert child.is_indirect
        assert child.T == "note"
        assert child.V == "kept"
        assert child.Parent.objgen == parent.objgen
        assert all(str(annot.get("/T")) not in data for annot in pdf.pages[0].Annots)


@pytest.mark.parametrize(
    ("shape", "names"),
    [
        ("group", {False: "group", True: "test.group"}),
        ("listing", {False: "test", True: "test_2.test"}),
        ("three", {False: "test", True: "test_3.test_2.test"}),
    ],
)
@pytest.mark.parametrize("use_full_widget_name", [False, True])
def test_pages_in_parent_cycle(template_stream, shape, names, use_full_widget_name):
    obj = PdfWrapper(
        with_field_cycle(template_stream, shape),
        use_full_widget_name=use_full_widget_name,
    )
    original = obj.read()
    keys = list(obj.widgets)
    name = names[use_full_widget_name]

    # page 1 keeps only part of a field in the cycle, and the cycle is reached
    # before the field's /Opt is found; the error names that field by its key,
    # or "group", which has none, by its name in the same mode. Changing
    # use_full_widget_name keeps the widgets' keys, and so the name
    assert (name in keys) == (shape != "group")
    for each in (use_full_widget_name, not use_full_widget_name):
        obj.use_full_widget_name = each
        with pytest.raises(
            ValueError,
            match=f"^Field '{re.escape(name)}': Cannot copy page 1: the /Parent "
            "chain of the field has a cycle",
        ) as error:
            _ = obj.pages[0]

        # the error is named in place, not raised again while handling another
        assert error.value.__context__ is None
        assert obj.read() == original
        assert list(obj.widgets) == keys

    # once the widgets are built again, they and the error use the new mode
    obj.remove_fields(["check"])
    name = names[not use_full_widget_name]
    assert (name in obj.widgets) == (shape != "group")
    with pytest.raises(
        ValueError,
        match=f"^Field '{re.escape(name)}': Cannot copy page 1: the /Parent chain "
        "of the field has a cycle",
    ):
        _ = obj.pages[0]


@pytest.mark.parametrize(
    ("group", "other", "expected"),
    [
        # /Opt and /V, which names the option that page 1 keeps, are found
        # before the cycle, but /DV isn't
        ({"/V": Name("/0")}, {}, None),
        # /V names the option on page 2, and the cycle is reached before page
        # 1 finds whether a field above "a" has a value
        ({"/V": Name("/1"), "/DV": Name("/1")}, {}, None),
        # every entry is found before the cycle, including on "b", so the
        # pages are split and renumbered
        (
            {"/V": Name("/1"), "/DV": Name.Off},
            {"/V": Name.Off},
            [("x", "/Off", "/Off", None), ("y", "/0", "/0", 0)],
        ),
    ],
    ids=["default", "value", "found"],
)
@pytest.mark.parametrize("use_full_widget_name", [False, True])
def test_pages_with_radio_group_in_parent_cycle(
    template_stream, group, other, expected, use_full_widget_name
):
    group = {"/Opt": Array([String("x"), String("y")]), **group}
    obj = PdfWrapper(
        with_radio_group_in_parent_cycle(template_stream, group, other),
        use_full_widget_name=use_full_widget_name,
    )
    original = obj.read()

    if expected is None:
        # the error names the group by its key
        name = "b.a" if use_full_widget_name else "a"
        assert name in obj.widgets
        with pytest.raises(
            ValueError,
            match=f"^Field '{re.escape(name)}': Cannot copy page 1: the /Parent "
            "chain of the field has a cycle",
        ):
            _ = obj.pages[0]
        assert obj.read() == original
        return

    pages = obj.pages
    for page, (option, value, state, data) in zip(
        (pages[0], pages[1]), expected, strict=True
    ):
        with Pdf.open(BytesIO(page.read())) as pdf:
            widget = next(annot for annot in pdf.pages[0].Annots if "/Parent" in annot)
            radio = widget.Parent
            # the group keeps only its option on the page
            assert [str(each) for each in radio.Opt] == [option]
            assert len(radio.Kids) == 1
            assert str(radio.V) == value
            assert str(widget.AS) == state
        assert PdfWrapper(page.read()).data["a"] == data
    assert obj.read() == original


@pytest.mark.parametrize("parent", ["missing", "number", "null"])
def test_pages_with_parent_not_a_dictionary(template_stream, parent):
    # "test" (page 1) and "test_2" (page 2) are kids of "group", whose /Parent
    # doesn't resolve to a dictionary, such as an object that doesn't exist
    writer = PdfWriter(
        BytesIO(group_fields(template_stream, ("test", "test_2"), "/Ff", 0))
    )
    group = next(
        each.get_object()
        for each in writer.root_object["/AcroForm"]["/Fields"]
        if each.get_object().get("/T") == "group"
    )
    group[NameObject("/Parent")] = {
        "missing": IndirectObject(9999, 0, writer),
        "number": NumberObject(5),
        "null": NullObject(),
    }[parent]
    with BytesIO() as f:
        writer.write(f)
        stream = f.getvalue()

    # the chain ends there, as ISO 32000-1 treats a missing object as null, so
    # each page keeps its own kid of the group
    pages = PdfWrapper(stream).pages
    for page, name in zip((pages[0], pages[1]), ("test", "test_2"), strict=True):
        with Pdf.open(BytesIO(page.read())) as pdf:
            widget = next(
                annot for annot in pdf.pages[0].Annots if annot.get("/T") == name
            )
            assert [str(kid.T) for kid in widget.Parent.Kids] == [name]
