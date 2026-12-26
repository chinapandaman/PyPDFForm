"""Rename form and content resources with qpdf before pypdf rewrites their names."""

from typing import TypeGuard, cast

from pikepdf import Array, Dictionary, Name, Pdf, String

from ...backends.pikepdf import copy_dictionary, open_pdf, save_pdf
from ...core.constants import RESOURCE_NAME_PREFIXES
from ...core.pdf_names import (
    DA,
    DR,
    AcroForm,
    Annots,
    Fields,
    Font,
    Kids,
    Parent,
    Subtype,
    Widget,
)
from ..default_appearance.edits import rename_fonts
from ..default_appearance.reads import read_font_names
from .content_names import ContentNames
from .detection import get_new_name, is_undecodable


def rename_resources(stream: bytes) -> bytes:
    """Rename undecodable names, keeping the original bytes when nothing changes."""
    with open_pdf(stream) as file:
        fonts = _get_acroform_fonts(file)
        content = ContentNames(file)
        form_undecodable = [name for name in fonts if is_undecodable(name)]
        # the form is walked when a font of the AcroForm, or an annotation's
        # own font, needs a new name
        walk = bool(form_undecodable) or _has_undecodable_own_fonts(file)
        # content streams are read when a font of the AcroForm, which they
        # can use, or one of their own resources needs a new name; they don't
        # use the fonts of an annotation's /DR
        read = bool(form_undecodable) or any(content.get_undecodable().values())
        if not walk and not read:
            return stream

        if read:
            # reading can keep names, as `ContentNames.read` describes
            content.read()
        undecodable = content.get_undecodable()
        if not walk and not any(undecodable.values()):
            return stream

        # the names that a new name of a font of the form can't be
        form_names = set(fonts)
        used = _get_default_appearances(file, form_names) if walk else []
        own_undecodable = [
            name for _, _, own in used for name in own if is_undecodable(name)
        ]
        content_fonts = undecodable[Font]
        # the fonts of the AcroForm first, so they get the lowest numbers, and
        # then those of annotations
        undecodable[Font] = list(
            dict.fromkeys([*form_undecodable, *own_undecodable, *content_fonts])
        )

        renamed = _get_new_names(
            content, undecodable, fonts, form_names, own_undecodable, content_fonts
        )
        _rename_form_fonts(
            file,
            fonts,
            used,
            {
                name: renamed[Font][name]
                for name in [*form_undecodable, *own_undecodable]
            },
        )
        if read:
            # content streams don't look up the fonts of an annotation's /DR
            content.rename(
                {
                    **renamed,
                    Font: {
                        name: renamed[Font][name]
                        for name in [*form_undecodable, *content_fonts]
                    },
                }
            )
        return save_pdf(file)


def _get_new_names(
    content: ContentNames,
    undecodable: dict[str, list[str]],
    fonts: dict[str, object],
    form_names: set[str],
    own_undecodable: list[str],
    content_fonts: list[str],
) -> dict[str, dict[str, str]]:
    """
    Gets a new name for each resource whose name isn't decodable.

    Args:
        content (ContentNames): The content streams, whose names a new name
            avoids.
        undecodable (dict[str, list[str]]): The names to replace, for each
            kind, such as `/Font`, with the fonts of the form first.
        fonts (dict[str, object]): The fonts of the AcroForm, by name.
        form_names (set[str]): Every name of the form, which a new name of a
            font of the form avoids.
        own_undecodable (list[str]): The undecodable fonts of annotations.
        content_fonts (list[str]): The undecodable fonts of content streams.

    Returns:
        dict[str, dict[str, str]]: The new name of each resource, by its old
            name, for each kind.
    """
    renamed: dict[str, dict[str, str]] = {}
    for kind, each in undecodable.items():
        renamed[kind] = {}
        for name in each:
            # two names get two new ones
            names = set(renamed[kind].values())
            # content streams use the AcroForm's fonts and their own
            # resources, but not the fonts of an annotation's /DR
            if kind != Font or name in fonts or name in content_fonts:
                names.update(content.get_names(kind, name))
            if kind == Font:
                # a font of the form avoids every name of the form; any
                # other font avoids the AcroForm's, since a viewer can
                # look up the fonts of an appearance stream without
                # resources there
                is_form_font = name in fonts or name in own_undecodable
                names.update(form_names if is_form_font else fonts)
            renamed[kind][name] = get_new_name(names, RESOURCE_NAME_PREFIXES[kind])
    return renamed


def _get_acroform_fonts(file: Pdf) -> dict[str, object]:
    """
    Gets the fonts of a PDF's AcroForm, its `/DR` fonts.

    Args:
        file (Pdf): The PDF, as pikepdf reads it.

    Returns:
        dict[str, object]: Each font by its name, as pikepdf reads it, or an
            empty dictionary when the AcroForm has no fonts.
    """
    acroform = _get(cast("Dictionary", file.Root), AcroForm)
    resources = _get(acroform, DR) if isinstance(acroform, Dictionary) else None
    fonts = _get(resources, Font) if isinstance(resources, Dictionary) else None
    return dict(fonts.items()) if isinstance(fonts, Dictionary) else {}


def _get_default_appearances(
    file: Pdf, names: set[str]
) -> list[tuple[Dictionary, list[str], list[str]]]:
    """
    Gets the default appearances of the form, the fonts they name, and the fonts of annotations.

    These are the ones in the dictionaries that `_get_form_dictionaries`
    finds. The names of the fonts they name, and of the fonts that
    dictionaries have of their own, are added to `names`.

    Args:
        file (Pdf): The PDF, as pikepdf reads it.
        names (set[str]): The names of fonts, which these are added to.

    Returns:
        list[tuple[Dictionary, list[str], list[str]]]: Each dictionary with a
            `/DA` string, or that is an annotation with fonts of its own, the
            names of the fonts its `/DA` names, and the names of its own
            fonts if it is an annotation.
    """
    result = []
    for obj in _get_form_dictionaries(file):
        own = _get_own_font_names(obj)
        names.update(own)
        # fields and widgets use the AcroForm's fonts, as Acrobat and qpdf
        # read them, also when they have copies of their own
        if not _is_annotation(obj):
            own = []
        if isinstance(_get(obj, DA), String):
            each = read_font_names(bytes(obj[DA]))
            names.update(each)
            result.append((obj, each, own))
        elif own:
            result.append((obj, [], own))

    return result


def _has_undecodable_own_fonts(file: Pdf) -> bool:
    """
    Checks whether an annotation on a page has a font of its own whose name isn't UTF-8.

    Args:
        file (Pdf): The PDF, as pikepdf reads it.

    Returns:
        bool: True if an annotation that isn't a widget, and that a page's
            `/Annots` lists, has such a font in its `/DR`.
    """
    for page in file.pages:
        for annot in _get_array(page.obj, Annots):
            own = _get_own_font_names(annot)
            if any(is_undecodable(name) for name in own) and _is_annotation(
                cast("Dictionary", annot)
            ):
                return True

    return False


def _is_annotation(obj: Dictionary) -> bool:
    """
    Checks whether a dictionary read by pikepdf is an annotation that isn't a widget.

    Args:
        obj (Dictionary): The dictionary, such as a free text annotation.

    Returns:
        bool: True if its `/Subtype` is a name other than `/Widget`.
    """
    subtype = _get(obj, Subtype)
    return isinstance(subtype, Name) and subtype != Widget


def _rename_form_fonts(
    file: Pdf,
    fonts: dict[str, object],
    used: list[tuple[Dictionary, list[str], list[str]]],
    renamed: dict[str, str],
) -> None:
    """
    Renames fonts of the AcroForm and of annotations, and the default appearances that name them.

    A default appearance names a font of the annotation it is in where the
    annotation has one, and else a font of the AcroForm. The AcroForm, and
    each annotation whose fonts are renamed, gets new dictionaries of its
    resources and fonts, since pages and other annotations can share the
    ones it has. Their other resources, such as `/Encoding`, are kept.

    Args:
        file (Pdf): The PDF, as pikepdf reads it.
        fonts (dict[str, object]): The AcroForm's fonts, by name.
        used (list[tuple[Dictionary, list[str], list[str]]]): The default
            appearances and the fonts of annotations, as
            `_get_default_appearances` gives them.
        renamed (dict[str, str]): The new name of each font to rename.
    """
    if not renamed:
        return

    for obj, each, own in used:
        changes = {
            name: renamed[name]
            for name in each
            if name in renamed and (name in own or name in fonts)
        }
        if changes:
            obj[DA] = String(rename_fonts(bytes(obj[DA]), changes))
        if any(name in renamed for name in own):
            obj[DR] = _rename_resource_fonts(cast("Dictionary", obj[DR]), renamed)
    if any(name in renamed for name in fonts):
        acroform = file.Root[AcroForm]
        acroform[DR] = _rename_resource_fonts(cast("Dictionary", acroform[DR]), renamed)


def _rename_resource_fonts(
    resources: Dictionary, renamed: dict[str, str]
) -> Dictionary:
    """
    Gets a copy of a resource dictionary with its fonts renamed.

    The copy has a new dictionary of fonts, and the same other resources.

    Args:
        resources (Dictionary): The resource dictionary, such as a `/DR`.
        renamed (dict[str, str]): The new name of each font to rename.

    Returns:
        Dictionary: The copy.
    """
    result = copy_dictionary(resources)
    result[Font] = Dictionary(
        {renamed.get(name, name): font for name, font in resources[Font].items()}
    )
    return result


def _get_form_dictionaries(file: Pdf) -> list[Dictionary]:
    """
    Gets the dictionaries whose `/DA` can name a font of the AcroForm.

    These are the AcroForm, and the fields, widgets, and other annotations,
    such as free text annotations, that its `/Fields` and the pages'
    `/Annots` list, and that their `/Kids` and `/Parent` lead to. Both are
    followed from each of them, since a widget can have a parent field inline
    in its `/Parent` that is a copy of the one in the field tree. They are
    found also when they aren't objects of their own. Other dictionaries
    with a `/DA`, such as private data of an application, are left out. An
    object is reached once, so a `/Kids` or `/Parent` cycle ends.

    Args:
        file (Pdf): The PDF, as pikepdf reads it.

    Returns:
        list[Dictionary]: The dictionaries.
    """
    pending: list[object] = []
    acroform = _get(cast("Dictionary", file.Root), AcroForm)
    if isinstance(acroform, Dictionary):
        pending.extend([acroform, *_get_array(acroform, Fields)])
    for page in file.pages:
        pending.extend(_get_array(page.obj, Annots))

    result = []
    seen: set[tuple[int, int]] = set()
    while pending:
        node = pending.pop()
        if _is_new(node, seen):
            result.append(node)
            pending.extend([*_get_array(node, Kids), _get(node, Parent)])

    return result


def _get_array(obj: Dictionary, key: str) -> Array:
    """
    Gets an array entry of a dictionary read by pikepdf.

    Args:
        obj (Dictionary): The dictionary.
        key (str): The entry's key, such as `/Kids`.

    Returns:
        Array: The array, or an empty one when the entry isn't an array.
    """
    value = _get(obj, key)
    return value if isinstance(value, Array) else Array()


def _get_own_font_names(obj: object) -> list[str]:
    """
    Gets the names of the fonts in a dictionary's own resources (`/DR`).

    Args:
        obj (object): The dictionary, such as an annotation read by pikepdf.
            Anything else has no fonts.

    Returns:
        list[str]: The names, as pikepdf reads them, or an empty list when it
            has no fonts of its own.
    """
    resources = _get(obj, DR) if isinstance(obj, Dictionary) else None
    fonts = _get(resources, Font) if isinstance(resources, Dictionary) else None
    return list(fonts.keys()) if isinstance(fonts, Dictionary) else []


def _get(obj: Dictionary, key: str) -> object:
    """
    Gets an entry of a dictionary read by pikepdf.

    `Dictionary.get` is many times slower when the key is missing, as the
    `/Kids` and `/Parent` of most widgets are, so the key is checked first.

    Args:
        obj (Dictionary): The dictionary.
        key (str): The entry's key, such as `/Parent`.

    Returns:
        object: The entry's value, or None when the key is missing.
    """
    if key not in obj:
        return None
    return obj[key]


def _is_new(node: object, seen: set[tuple[int, int]]) -> TypeGuard[Dictionary]:
    """
    Checks whether a node of a field tree is a dictionary not reached before.

    An object of its own is recorded in `seen`. A dictionary in another
    object is in that object only, so it can't be reached again.

    Args:
        node (object): The node, such as a field or widget read by pikepdf.
        seen (set[tuple[int, int]]): The object numbers and generations of
            the objects reached so far.

    Returns:
        bool: True if it is a dictionary not reached before.
    """
    if not isinstance(node, Dictionary):
        return False
    if node.is_indirect:
        if node.objgen in seen:
            return False
        seen.add(node.objgen)
    return True
