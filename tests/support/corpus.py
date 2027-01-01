"""
Reads the corpus samples with pikepdf, without PyPDFForm.

`pdf_samples/corpus.json` records what `read_sample` reads from each sample,
and the sequence tests compare what PyPDFForm reads, and what this module
reads from PyPDFForm's output, with what each operation should change. The
reading follows ISO 32000-1, section 12.7, and the rules PyPDFForm documents
for which buttons are checkboxes, radio buttons, or image fields, so it
doesn't depend on the code it checks.
"""

import json
import os
import re
from io import BytesIO

import pikepdf
from pikepdf import Array, Dictionary, Name

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SAMPLES = os.path.join(ROOT, "pdf_samples", "input")
# the synthetic samples, which scripts/corpus.py builds
SYNTHETIC_SAMPLES = os.path.join(SAMPLES, "corpus")
MANIFEST = os.path.join(ROOT, "pdf_samples", "corpus.json")
# the keys of an annotation's subtype, of a page's annotations and of a
# field's kids
SUBTYPE = "/Subtype"
ANNOTS = "/Annots"
KIDS = "/Kids"

HIDDEN = 1 << 1
RADIO = 1 << 15
PUSH_BUTTON = 1 << 16
# the most parents followed, so that a /Parent cycle ends
MAX_DEPTH = 32
FONT = re.compile(r"/([^\s/\[\]()<>{}%]+)\s+(-?[\d.]+)\s+Tf")
COLORS = {
    "g": 1,
    "rg": 3,
    "k": 4,
}
# the actions whose /Fields name fields, and the hide action, whose /T does
FIELD_ACTIONS = (Name.ResetForm, Name.SubmitForm, Name.ImportData)
# the action of a button that PyPDFForm reads as an image field
IMAGE_IMPORT_JAVASCRIPT = "event.target.buttonImportIcon();"


def load_manifest():
    with open(MANIFEST, encoding="utf-8") as f:
        return json.load(f)


def sample_path(entry):
    return os.path.join(SAMPLES, *entry["path"].split("/"))


def _text(value):
    if isinstance(value, pikepdf.String):
        return str(value)
    if isinstance(value, Name):
        return str(value)[1:]

    return str(value)


def _chain(node):
    # the node and its parents, nearest first, ending before a repeat
    seen = set()
    chain = []
    while isinstance(node, Dictionary) and len(chain) < MAX_DEPTH:
        key = node.objgen if node.is_indirect else id(node)
        if key in seen:
            break
        seen.add(key)
        chain.append(node)
        node = node.get("/Parent")
    return chain


def _inherited(chain, key):
    # the nearest value of an inheritable entry; pikepdf reads null as None
    for node in chain:
        value = node.get(key)
        if value is not None:
            return value
    return None


def _full_name(chain):
    return ".".join(_text(node.T) for node in reversed(chain) if "/T" in node)


def _short_name(chain):
    # the name of the widget's field: its own, or its parent's when it has none
    for node in chain[:2]:
        if "/T" in node:
            return _text(node.T)
    return None


def _is_image(widget):
    # PyPDFForm's image field: a button whose action imports its icon
    action = widget.get("/A")
    return (
        isinstance(action, Dictionary)
        and action.get("/S") == Name.JavaScript
        and _text(action.get("/JS", "")) == IMAGE_IMPORT_JAVASCRIPT
    )


def _button_kind(chain):
    # how PyPDFForm documents telling buttons apart, in `_get_button_type`:
    # a button without /AS, or a pushbutton, has no value; a widget with a
    # name, or without a parent, is a radio button only with the radio flag;
    # an option without a name is a radio button with the flag or, since not
    # every PDF sets it, when its field's /DV isn't /Yes or /Off, as Acrobat
    # makes check boxes with one name and different export values
    widget = chain[0]
    if "/AS" not in widget or int(_inherited(chain, "/Ff") or 0) & PUSH_BUTTON:
        return "button"
    if len(chain) == 1 or "/T" in widget:
        return "radio" if int(_inherited(chain, "/Ff") or 0) & RADIO else "checkbox"
    if widget.get("/FT") == Name.Btn:
        return "radio" if _inherited(chain[1:], "/FT") == Name.Btn else "checkbox"
    if int(_inherited(chain[1:], "/Ff") or 0) & RADIO:
        return "radio"
    default = _inherited(chain[1:], "/DV")
    return "checkbox" if default in (Name.Yes, Name.Off) else "radio"


def _kind(chain):
    if chain[0].get(SUBTYPE) == Name.Widget and _is_image(chain[0]):
        return "image"
    field_type = _inherited(chain, "/FT")
    if field_type == Name.Tx:
        return "text"
    if field_type == Name.Ch:
        return "dropdown"
    if field_type == Name.Sig:
        return "signature"
    if field_type == Name.Btn:
        return _button_kind(chain)
    return None


def _on_state(widget):
    appearance = widget.get("/AP")
    if not isinstance(appearance, Dictionary):
        return None
    normal = appearance.get("/N")
    if not isinstance(normal, Dictionary):
        return None
    states = [str(key) for key in normal if key != "/Off"]
    return states[0] if states else None


def _options(chain):
    options = _inherited(chain, "/Opt")
    if not isinstance(options, Array):
        return []
    result = []
    for option in options:
        if isinstance(option, Array) and len(option) >= 2:
            result.append((_text(option[0]), _text(option[1])))
        else:
            result.append((_text(option), _text(option)))
    return result


def _parse_da(da):
    # the font name, font size, and color that a /DA sets
    if da is None:
        return None, None, None
    text = bytes(da).decode("latin-1") if isinstance(da, pikepdf.String) else str(da)
    font = FONT.search(text)
    tokens = text.split()
    color = None
    for index, token in enumerate(tokens):
        count = COLORS.get(token)
        if count is not None and index >= count:
            try:
                color = [float(each) for each in tokens[index - count : index]]
            except ValueError:
                continue
    return (
        font.group(1) if font else None,
        float(font.group(2)) if font else None,
        color,
    )


def _base_font(acroform, name):
    if name is None or not isinstance(acroform, Dictionary):
        return None
    resources = acroform.get("/DR")
    fonts = resources.get("/Font") if isinstance(resources, Dictionary) else None
    font = fonts.get("/" + name) if isinstance(fonts, Dictionary) else None
    if not isinstance(font, Dictionary):
        return None
    base = font.get("/BaseFont")
    return _text(base) if base is not None else None


def _destination_page(annot, pages):
    dest = annot.get("/Dest")
    action = annot.get("/A")
    if (
        dest is None
        and isinstance(action, Dictionary)
        and action.get("/S") == Name.GoTo
    ):
        dest = action.get("/D")
    if isinstance(dest, Array) and len(dest) > 0 and isinstance(dest[0], Dictionary):
        return pages.get(dest[0].objgen)
    return None


def _describe_annotation(annot, pages):
    action = annot.get("/A")
    contents = annot.get("/Contents")
    return {
        "subtype": str(annot.get(SUBTYPE)),
        "rect": [round(float(each), 2) for each in annot.get("/Rect", [])],
        "contents": _text(contents) if contents is not None else None,
        "action": (
            str(action.get("/S"))
            if isinstance(action, Dictionary) and "/S" in action
            else None
        ),
        "uri": (
            _text(action.URI)
            if isinstance(action, Dictionary) and "/URI" in action
            else None
        ),
        "destination_page": _destination_page(annot, pages),
    }


def _value(kind, chain, widgets):
    value = _inherited(chain, "/V")
    if kind == "text":
        return _text(value) if isinstance(value, pikepdf.String) else None
    if kind == "checkbox":
        return True if isinstance(value, Name) and value != Name.Off else None
    if kind == "radio":
        return _radio_value(value, widgets)
    if kind == "dropdown":
        return _dropdown_value(value, chain)
    return None


def _radio_value(value, widgets):
    # the index of the widget whose on state is the value
    if not isinstance(value, Name) or value == Name.Off:
        return None
    for index, widget in enumerate(widgets):
        if _on_state(widget) == str(value):
            return index
    return None


def _dropdown_value(value, chain):
    # the index of the option whose export value, or else whose display text,
    # is the value
    if not isinstance(value, (pikepdf.String, Name)):
        return None
    options = _options(chain)
    text = _text(value)
    for index, (export, _) in enumerate(options):
        if export == text:
            return index
    for index, (_, display) in enumerate(options):
        if display == text:
            return index
    return None


def _action_fields(action):
    # the names or objects of the fields that an action and its /Next act on
    found = []
    seen = set()
    pending = [action]
    while pending:
        action = pending.pop()
        if not isinstance(action, (Array, Dictionary)):
            continue
        if not _first_visit(action, seen):
            continue
        if isinstance(action, Array):
            pending.extend(action)
            continue
        found.extend(_own_fields(action))
        if "/Next" in action:
            pending.append(action.Next)
    return found


def _own_fields(action):
    # the names or objects of the fields that an action acts on, without its
    # /Next
    found = []
    kind = action.get("/S")
    if kind in FIELD_ACTIONS:
        found.extend(action.get("/Fields", []))
    if kind == Name.Hide:
        targets = action.get("/T")
        found.extend(targets if isinstance(targets, Array) else [targets])
    return found


def _actions_of(annot):
    actions = []
    if "/A" in annot:
        actions.append(annot.A)
    additional = annot.get("/AA")
    if isinstance(additional, Dictionary):
        actions.extend(additional.values())
    return actions


def read_pdf(pdf):
    """Describes a PDF's form, as ISO 32000-1 defines it, for the corpus."""

    pages = {page.obj.objgen: index for index, page in enumerate(pdf.pages)}
    acroform = pdf.Root.get("/AcroForm")
    default_da = acroform.get("/DA") if isinstance(acroform, Dictionary) else None
    fields = {}
    annotations = []
    widget_pages = {}
    for index, page in enumerate(pdf.pages):
        others = []
        for annot in page.get(ANNOTS, []):
            if not isinstance(annot, Dictionary):
                continue
            if annot.get(SUBTYPE) != Name.Widget:
                others.append(_describe_annotation(annot, pages))
                continue
            chain = _chain(annot)
            name = _full_name(chain)
            record = fields.setdefault(
                name,
                {
                    "name": name,
                    "key": _short_name(chain),
                    "kind": _kind(chain),
                    "chain": chain,
                    "widgets": [],
                    "pages": [],
                    "hidden": [],
                },
            )
            record["widgets"].append(annot)
            record["pages"].append(index)
            record["hidden"].append(bool(int(annot.get("/F", 0)) & HIDDEN))
            widget_pages.setdefault(annot.objgen, set()).add(index)
        annotations.append(others)

    result = [_field_entry(record, acroform, default_da) for record in fields.values()]
    return {
        "pages": len(pdf.pages),
        "fields": sorted(result, key=lambda each: (each["pages"], each["name"])),
        "annotations": annotations,
        "catalog": _read_catalog(acroform, widget_pages),
        "cross_page_pages": _cross_page_pages(pdf, pages, fields),
    }


def _field_entry(record, acroform, default_da):
    # what the corpus records of a field, from what read_pdf collected
    chain = record.pop("chain")
    widgets = record.pop("widgets")
    kind = record["kind"]
    field_of_parent = len(chain) > 1 and "/T" not in chain[0]
    da = _inherited(chain, "/DA")
    font, size, color = _parse_da(da if da is not None else default_da)
    entry = {
        **record,
        # /V is an entry of the field, which a widget without a name
        # isn't, so it is read from the widget's parent
        "value": _value(kind, chain[1:] if field_of_parent else chain, widgets),
    }
    if kind == "text":
        max_length = _inherited(chain, "/MaxLen")
        entry.update(
            {
                "max_length": int(max_length) if max_length is not None else None,
                "has_da": da is not None or default_da is not None,
                "font": font,
                "base_font": _base_font(acroform, font),
                "font_size": size,
                "font_color": color,
            }
        )
    if kind == "dropdown":
        entry["options"] = len(_options(chain))
    if kind == "checkbox":
        # whether the value is the parent's, since the widget has no name
        entry["parent_holds_value"] = field_of_parent
    if kind in ("checkbox", "radio"):
        # whether each widget's appearance state (/AS) selects an on state
        entry["on"] = [
            isinstance(widget.get("/AS"), Name) and widget.get("/AS") != "/Off"
            for widget in widgets
        ]
    return entry


def _read_catalog(acroform, widget_pages):
    # the names of the catalog's terminal fields without a widget on a page,
    # and whether every widget on a page is listed once
    if not isinstance(acroform, Dictionary):
        return {"without_widgets": [], "unlisted_widgets": len(widget_pages)}
    listed = []
    without = []
    pending = [(field, []) for field in acroform.get("/Fields", [])]
    seen = set()
    while pending:
        field, names = pending.pop()
        if not isinstance(field, Dictionary) or not _first_visit(field, seen):
            continue
        names = [*names, _text(field.T)] if "/T" in field else names
        fields, widgets = _split_kids(field, seen)
        pending.extend((kid, names) for kid in fields)
        on_pages = [each for each in widgets if each.objgen in widget_pages]
        listed.extend(each.objgen for each in on_pages)
        if not on_pages and not field.get(KIDS):
            without.append(".".join(names))
    return {
        "without_widgets": sorted(without),
        "unlisted_widgets": len(set(widget_pages) - set(listed)),
    }


def _split_kids(field, seen):
    # the kids of a catalog field that are fields, and the field's widgets:
    # its other kids, or itself when it has none and is a widget; a kid with a
    # name or with kids of its own is a field, since the kids of a field
    # without a name can be fields with names, and a widget can have an empty
    # /Kids. A /Kids array that the walk has already reached adds no kids
    kids = field.get(KIDS)
    if not isinstance(kids, Array) or not _first_visit(kids, seen):
        kids = []
    kids = [kid for kid in kids if isinstance(kid, Dictionary)]
    fields = [kid for kid in kids if "/T" in kid or kid.get(KIDS)]
    widgets = [kid for kid in kids if "/T" not in kid and not kid.get(KIDS)]
    return fields, widgets or ([field] if field.get(SUBTYPE) == Name.Widget else [])


def _first_visit(obj, seen):
    # whether a walk reaches an object for the first time; only an indirect
    # object can be reached again, since a direct one belongs to a single
    # object, and Python can give the wrapper of a direct object the id of
    # one that is gone, so objects are known by their references
    if not obj.is_indirect:
        return True
    if obj.objgen in seen:
        return False
    seen.add(obj.objgen)
    return True


def _cross_page_pages(pdf, pages, fields):
    # the pages whose annotations or own actions act on a field that has a
    # widget on another page, which an extracted page can't keep
    by_name = {}
    for record in fields.values():
        by_name.setdefault(record["name"], set()).update(record["pages"])
    by_object = _chain_pages(pdf)

    result = []
    for index, page in enumerate(pdf.pages):
        if _target_pages(_page_actions(page), by_object, by_name) - {index}:
            result.append(index)
    return result


def _chain_pages(pdf):
    # the pages of the widgets of each field and widget, by its object
    by_object = {}
    for index, page in enumerate(pdf.pages):
        for annot in page.get(ANNOTS, []):
            if isinstance(annot, Dictionary) and annot.get(SUBTYPE) == Name.Widget:
                for node in _chain(annot):
                    by_object.setdefault(node.objgen, set()).add(index)
    return by_object


def _page_actions(page):
    # the actions of a page and of its annotations
    actions = []
    additional = page.obj.get("/AA")
    if isinstance(additional, Dictionary):
        actions.extend(additional.values())
    for annot in page.get(ANNOTS, []):
        if isinstance(annot, Dictionary):
            actions.extend(_actions_of(annot))
    return actions


def _target_pages(actions, by_object, by_name):
    # the pages of the widgets of the fields that actions act on
    targets = set()
    for action in actions:
        for target in _action_fields(action):
            if isinstance(target, Dictionary):
                targets.update(by_object.get(target.objgen, set()))
            elif target is not None:
                targets.update(by_name.get(_text(target), set()))
    return targets


def read_encryption(pdf):
    """How an open PDF is encrypted and what it allows, or None if it isn't."""

    if not pdf.is_encrypted:
        return None
    info = pdf.encryption
    return {
        "V": info.V,
        "R": info.R,
        "P": info.P,
        "bits": info.bits,
        "stream_method": info.stream_method.name,
        "string_method": info.string_method.name,
    }


def _open(source, password=""):
    # a PDF from a path or bytes
    return pikepdf.open(
        BytesIO(source) if isinstance(source, bytes) else source, password=password
    )


def opens_as_owner(source, password):
    """Whether a password opens a PDF, from a path or bytes, as its owner."""

    try:
        opened = _open(source, password)
    except pikepdf.PasswordError:
        return False
    with opened as pdf:
        return pdf.owner_password_matched


def read_sample(source):
    """
    Reads a corpus sample, from a path or from bytes, with pikepdf.

    The fields are those with a widget on a page, keyed by their full names,
    each with its short key, kind, value, the page of each widget, and
    whether each widget is hidden. Text fields also have their maximum
    length, font, and the font size and color their /DA sets, checkboxes and
    radio buttons whether each widget's /AS is on, and checkboxes whether
    their value is their parent's.
    """

    with _open(source) as pdf:
        info = pdf.docinfo
        producer = info.get("/Producer")
        result = {
            "version": pdf.pdf_version,
            "encryption": read_encryption(pdf),
            "producer": _text(producer).strip() if producer is not None else None,
        }
        result.update(read_pdf(pdf))
        return result


def features(read):
    """Names what a sample covers, from what `read_sample` read."""

    found = set()
    for field in read["fields"]:
        found.update(_field_features(field))
    keys = [field["key"] for field in read["fields"]]
    if len(keys) != len(set(keys)):
        found.add("shared short name")
    for page in read["annotations"]:
        for annot in page:
            found.add(f"{annot['subtype'][1:]} annotation")
    if read["encryption"]:
        found.add("encrypted")
    if read["catalog"]["without_widgets"]:
        found.add("field without a widget")
    if read["cross_page_pages"]:
        found.add("action on another page")
    fonts = {field.get("base_font") for field in read["fields"]} - {None}
    if len(fonts) > 1:
        found.add("several fonts")
    return sorted(found)


def _field_features(field):
    # what one field that read_sample read covers
    found = set()
    if field["kind"]:
        found.add(field["kind"])
    if any(field["hidden"]):
        found.add("hidden field")
    if field["name"] != field["key"]:
        found.add("named hierarchy")
    if len(field["pages"]) > 1:
        found.add("field with several widgets")
    if len(set(field["pages"])) > 1:
        found.add("field on several pages")
    if field["value"] is not None:
        found.add("filled value")
    if isinstance(field["value"], str) and any(ord(c) > 127 for c in field["value"]):
        found.add("non-ASCII value")
    if field.get("max_length") is not None:
        found.add("maximum length")
    return found
