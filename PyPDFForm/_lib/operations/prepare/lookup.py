"""
Finds the builder that creates each type of field for `bulk_create_fields`.

Each `Fields` class has a builder here, in `operations/prepare/`, so the
classes in `model/fields/` don't import the code that creates them. A field
can name another builder in its `_widget_class`, which is then used instead.
"""

from ...model.fields.checkbox import CheckBoxField
from ...model.fields.dropdown import DropdownField
from ...model.fields.image import ImageField
from ...model.fields.radio import RadioGroup
from ...model.fields.signature import SignatureField
from ...model.fields.text import TextField
from .checkbox import CheckBoxWidget
from .dropdown import DropdownWidget
from .image import ImageWidget
from .radio import RadioWidget
from .signature import SignatureWidget
from .text import TextWidget

_BUILDERS: dict[type, type] = {
    TextField: TextWidget,
    CheckBoxField: CheckBoxWidget,
    RadioGroup: RadioWidget,
    DropdownField: DropdownWidget,
    SignatureField: SignatureWidget,
    ImageField: ImageWidget,
}


def get_builder(field_type: type, widget_class: type | None) -> type:
    """
    Gives the builder that creates a field.

    Args:
        field_type (type): The field's class, such as `TextField`. A
            subclass gets the builder of the nearest class it extends.
        widget_class (type | None): The field's `_widget_class`. A builder
            given there is used instead.

    Returns:
        type: The builder, such as `TextWidget`.
    """
    if widget_class is not None:
        return widget_class

    return next(_BUILDERS[each] for each in field_type.__mro__ if each in _BUILDERS)
