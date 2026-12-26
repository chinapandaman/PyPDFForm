"""
Prune the kids of fields whose widgets are copied only in part, and renumber the
states and values of the button fields that remain.
"""

from ...core.errors import UnsupportedFeatureValueError


class ParentCycleError(UnsupportedFeatureValueError):
    """
    A `/Parent` chain with a cycle, reached while copying a page.

    It is an `UnsupportedFeatureError` and also a `ValueError`. Its message
    names a field with a name by its name, its key without full names.
    `full_name_message` names the field by its full name instead, so a caller
    whose keys are full names can give that message without copying the page
    again.

    Attributes:
        full_name_message (str | None): The message naming the field by the
            full name that `ClonePlan`'s `get_full_name` gives, or None when
            the field has no name or `get_full_name` wasn't given.
    """

    full_name_message: str | None = None
