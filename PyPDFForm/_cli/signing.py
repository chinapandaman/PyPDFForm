"""
Read the settings, digital IDs and passwords of the signature fields that
`pypdfform fill` fills.

A signature field without `draw_on_page: true` in its entry is signed with
the digital ID that the entry's path names. Its password is asked for on the
terminal, without showing it, or read from standard input with
`--signature-passwords-from-stdin`, and never from the fill data or the
command line. Everything is checked, and each ID read once, before a
password is asked for.
"""

import json
import os
import sys
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from getpass import GetPassWarning, getpass
from pathlib import Path
from typing import Any, NoReturn, TextIO

import typer

from .. import DigitalSignature, PdfWrapper, Widgets
from .common import LINE_BREAK_ESCAPES
from .internals import (
    ENABLE_DRAW_ON_PAGE,
    check_fill,
    escape_key,
    is_nonpositive_serial_warning,
    quote_key,
)

PASSWORDS_OPTION = "--signature-passwords-from-stdin"
"""The option that reads the passwords of digital IDs from standard input."""


def apply_entry_settings(pdf: PdfWrapper, data: dict, source: str) -> list[str]:
    """
    Applies the settings in the image and signature entries of fill data.

    An entry that is an object gives the widget its settings, such as
    `preserve_aspect_ratio` and `draw_on_page`, and is replaced by its path.
    A signature field takes `preserve_aspect_ratio` only with `draw_on_page:
    true` in the same entry, since only drawing uses it. A plain path keeps
    the widget's settings, so a signature field is signed with the digital ID
    that the path names.

    Args:
        pdf (PdfWrapper): The wrapper, whose widgets get the settings.
        data (dict): The fill data, which this changes, validated by its schema.
        source (str): Where the data came from, for errors, such as
            `YAML file`.

    Returns:
        list[str]: The keys of the signature fields to sign, in the order of
            `data`.

    Raises:
        typer.BadParameter: If a signature entry has `preserve_aspect_ratio`
            without `draw_on_page: true`.
    """
    for key, widget in pdf.widgets.items():
        entry = data.get(key)
        if not isinstance(widget, Widgets.Signature) or not isinstance(entry, dict):
            continue
        if (
            widget.signs_digitally is not None
            and "preserve_aspect_ratio" in entry
            and entry.get("draw_on_page") is not True
        ):
            _bad_input(
                f"Invalid {source} at {escape_key(key)}.preserve_aspect_ratio: a "
                "signature field takes it only with draw_on_page: true, since only "
                "drawing uses it.",
                None,
            )
        for name in widget.SETTING_RULES:
            if name in entry:
                setattr(widget, name, entry[name])
        data[key] = entry["path"]

    return [
        key
        for key in data
        if isinstance(widget := pdf.widgets.get(key), Widgets.Signature)
        and widget.signs_digitally
        and data[key] is not None
    ]


def prepare_signing(
    pdf: PdfWrapper,
    data: dict,
    digital: list[str],
    output: Path,
    from_stdin: bool,
    input_hint: str,
) -> None:
    """
    Checks a fill, then gives each signature field to sign its digital ID.

    The fill is checked as `PdfWrapper.fill` checks it before it changes
    anything, with the paths of the IDs. Without
    `--signature-passwords-from-stdin`, there must also be a terminal to ask
    for the passwords on. That is checked before any ID is read, since reading
    a named pipe waits until something writes to it. Each ID is read once, so
    a named pipe can give it. The output path must not name a file read as an
    ID. It is compared with the open file, so the check holds even when the
    ID's name is removed or replaced while it is read. A path is used as
    given, relative to the current directory, so `~` names a directory called
    `~`, as it does for images. Only then are the passwords read, as
    `get_passwords` describes, and each path replaced by a `DigitalSignature`
    of the bytes read.

    Args:
        pdf (PdfWrapper): The wrapper.
        data (dict): The fill data, with the paths of the digital IDs, which
            this changes.
        digital (list[str]): The keys of the signature fields to sign.
        output (Path): Where the PDF is written, resolved.
        from_stdin (bool): Whether `--signature-passwords-from-stdin` is
            given.
        input_hint (str): The CLI parameter that gave the fill data, such as
            `--file`, for an ID that can't be read.

    Raises:
        InvalidInputError: If the fill isn't allowed, as `PdfWrapper.fill`
            describes.
        InvalidOperationError: If the fill isn't allowed, as `PdfWrapper.fill`
            describes.
        UnsupportedFeatureError: If the fill isn't allowed, as
            `PdfWrapper.fill` describes.
        typer.BadParameter: If a password is needed without a terminal, a
            digital ID can't be read, such as a path with a null character,
            the output path is one, or the passwords can't be read, as
            `get_passwords` describes.
    """
    check_fill(pdf, data)
    if digital and not from_stdin and not has_terminal():
        _cannot_ask_password(digital[0], " without a terminal")

    identities: dict[str, bytes] = {}
    for key in digital:
        try:
            with Path(data[key]).open("rb") as file:
                opened = os.fstat(file.fileno())
                identities[key] = file.read()
        except (OSError, ValueError) as error:
            # worded as DigitalSignature words a path that doesn't open; a
            # path that can't name a file, such as one with a null character,
            # raises ValueError
            _bad_input(f"Signature field {quote_key(key)}: {error}", input_hint)
        if _names_file(output, opened):
            _bad_input(
                "The output path is the digital ID of signature field "
                f"{quote_key(key)}, which writing the PDF would replace.",
                "--output",
            )

    passwords = get_passwords(digital, from_stdin)
    for key, identity in identities.items():
        data[key] = DigitalSignature(identity, password=passwords[key])


@contextmanager
def serial_number_warnings(keys: list[str]) -> Iterator[None]:
    """
    Shows cryptography's warning about a nonpositive serial number as one line.

    cryptography warns when it loads a digital ID with a certificate whose
    serial number isn't positive, which can be the signer's or any other
    certificate in the ID, as `is_nonpositive_serial_warning` describes.
    Python would show the line of PyPDFForm that loaded it, so the warning is
    shown as one line starting with `Warning:`, with field names as
    `quote_key` writes them, as errors do. It doesn't say whether the ID
    signs, which the command reports. Other warnings are shown as before, and
    warning filters still apply.

    Args:
        keys (list[str]): The keys of the signature fields whose digital IDs
            are loaded.

    Yields:
        None: While the digital IDs are loaded.
    """
    fields = ", ".join(quote_key(key) for key in keys)
    with warnings.catch_warnings():
        show = warnings.showwarning

        def show_serial_number(
            message: Warning | str,
            category: type[Warning],
            filename: str,
            lineno: int,
            file: TextIO | None = None,
            line: str | None = None,
        ) -> None:
            if not is_nonpositive_serial_warning(category, message):
                show(message, category, filename, lineno, file, line)
                return
            typer.echo(
                f"Warning: a certificate in the digital ID for signature field "
                f"{fields} has a serial number that isn't positive, which RFC 5280 "
                "doesn't allow. A later version of cryptography may reject the ID.",
                err=True,
            )

        warnings.showwarning = show_serial_number
        yield


def _names_file(path: Path, file: os.stat_result) -> bool:
    """
    Tells whether a path names a file, such as through a link.

    A path that doesn't exist names no file, and writing to it creates one.
    One that can't be looked up, such as in a folder that can't be searched,
    can't be written to either, and writing it reports why.

    Args:
        path (Path): The path.
        file (os.stat_result): The status of the file, from an open file.

    Returns:
        bool: True if the path names the file.
    """
    try:
        named = path.stat()
    except OSError:
        return False
    return os.path.samestat(named, file)


def get_passwords(digital: list[str], from_stdin: bool) -> dict[str, str | None]:
    """
    Reads the password of the digital ID of each signature field to sign.

    With `--signature-passwords-from-stdin`, standard input holds a JSON
    object with exactly these keys, each with a password or null for an ID
    without one. Otherwise each password is asked for on the terminal,
    naming the field, without showing it, and Enter gives None.
    `prepare_signing` checks first that there is a terminal. Nothing is read
    from a terminal that can't hide what is typed, for which `getpass` would
    only warn. Ctrl+C exits with status 130, and the end of input with status
    1, as Typer exits for them. No error shows what was read.

    Args:
        digital (list[str]): The keys of the signature fields to sign.
        from_stdin (bool): Whether `--signature-passwords-from-stdin` is
            given.

    Returns:
        dict[str, str | None]: The password of each field.

    Raises:
        typer.BadParameter: If standard input isn't such an object, or the
            terminal can't hide a password.
    """
    if from_stdin:
        return _read_passwords(digital)

    return {key: _ask_password(key) for key in digital}


def _ask_password(key: str) -> str | None:
    """
    Asks for the password of a digital ID on the terminal, without showing it.

    The prompt names the field as `quote_key` writes it, as errors do.
    `getpass` warns, then reads what is typed and may show it, when it can't
    stop the terminal from showing it. The warning is raised instead, before
    anything is read.

    Args:
        key (str): The key of the signature field.

    Returns:
        str | None: The password, or None for Enter.

    Raises:
        typer.BadParameter: If the terminal can't hide the password.
    """
    prompt = (
        f"Password for the digital ID of signature field {quote_key(key)} "
        "(Enter for none): "
    )
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            password = getpass(prompt)
    except GetPassWarning:
        _cannot_ask_password(key, ", since the terminal would show what is typed")
    return password or None


def has_terminal() -> bool:
    """
    Tells whether standard input is a terminal, which passwords are asked on.

    Returns:
        bool: True if it is.
    """
    return sys.stdin.isatty()


def _read_passwords(digital: list[str]) -> dict[str, str | None]:
    """
    Reads the passwords of digital IDs as a JSON object on standard input.

    Args:
        digital (list[str]): The keys of the signature fields to sign.

    Returns:
        dict[str, str | None]: The password of each field.

    Raises:
        typer.BadParameter: If the input isn't UTF-8 JSON, or isn't an object
            with exactly these keys, each once, with text or null.
    """
    what = "Standard input"
    try:
        text = sys.stdin.buffer.read().decode("utf-8")
    except UnicodeDecodeError:
        text = None
    if text is None:
        _bad_input(f"{what} isn't UTF-8.", PASSWORDS_OPTION)

    duplicates = []
    try:
        passwords = json.loads(
            text, object_pairs_hook=lambda pairs: _collect(pairs, duplicates)
        )
    except ValueError:
        passwords = None
    if not isinstance(passwords, dict):
        _bad_input(
            f"{what} must be a JSON object of each signature field to sign "
            "and the password of its digital ID, or null.",
            PASSWORDS_OPTION,
        )
    problems = [
        *(
            f"{quote_key(key)} is given more than once"
            for key in dict.fromkeys(duplicates)
        ),
        *(f"{quote_key(key)} is missing" for key in digital if key not in passwords),
        *(
            f"{quote_key(key)} isn't a signature field to sign"
            for key in passwords
            if key not in digital
        ),
        *(
            f"the password of {quote_key(key)} isn't text or null"
            for key, value in passwords.items()
            if key in digital and not isinstance(value, (str, type(None)))
        ),
    ]
    if problems:
        _bad_input(f"{what}: {'; '.join(problems)}.", PASSWORDS_OPTION)
    return passwords


def _collect(pairs: list[tuple[str, Any]], duplicates: list[str]) -> dict:
    """
    Makes a JSON object, recording the keys that it has more than once.

    Args:
        pairs (list[tuple[str, Any]]): The object's keys and values, in order.
        duplicates (list[str]): Where to add each key that is repeated.

    Returns:
        dict: The object.
    """
    result = {}
    for key, value in pairs:
        if key in result:
            duplicates.append(key)
        result[key] = value
    return result


def _cannot_ask_password(key: str, reason: str) -> NoReturn:
    """
    Reports that the password of a field's digital ID can't be asked for.

    The error says how to give the password, and how to draw an image, since
    it comes before the file is read as a digital ID, and the file can be an
    image meant for drawing.

    Args:
        key (str): The key of the signature field.
        reason (str): Why the password can't be asked for, as the message
            gives it after the field, with its leading space or comma, such
            as ` without a terminal`.

    Raises:
        typer.BadParameter: Always.
    """
    _bad_input(
        "Cannot ask for the password of the digital ID of signature field "
        f"{quote_key(key)}{reason}. Give it with {PASSWORDS_OPTION}. "
        f"{ENABLE_DRAW_ON_PAGE}",
        None,
    )


def _bad_input(message: str, param_hint: str | None) -> NoReturn:
    """
    Reports bad input about signing without the error that found it.

    The error isn't chained, since what was read can hold passwords. Callers
    name fields with `quote_key` or `escape_key`. Any line break left in the
    message, such as in the text of an error, is written as an escape too, so
    the message stays on one line.

    Args:
        message (str): The message.
        param_hint (str | None): The CLI parameter to change, or None.

    Raises:
        typer.BadParameter: Always.
    """
    raise typer.BadParameter(
        message.translate(LINE_BREAK_ESCAPES), param_hint=param_hint
    ) from None
