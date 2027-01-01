"""
This module provides shared helpers for PyPDFForm CLI commands.

It contains utilities for loading structured command input, registering custom
fonts once per command invocation, and converting grouped element definitions
into the objects expected by `PdfWrapper` methods.
"""

import logging
import re
import sys
from collections.abc import Collection, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from shutil import copyfileobj
from tempfile import SpooledTemporaryFile
from typing import Annotated, Any, NoReturn

import typer
import yaml
from jsonschema import ValidationError
from jsonschema.exceptions import best_match
from jsonschema.validators import extend, validator_for

from .. import (
    InvalidInputError,
    InvalidOperationError,
    OutputError,
    PdfWrapper,
    UnsupportedFeatureError,
)
from .internals import (
    GENERATE_APPEARANCES,
    AppearancesNeededError,
    SignedPdfError,
    Widget,
    get_page_count,
    is_finite_number,
)
from .repeated_keys import describe_repeats, load_json, load_yaml
from .schemas.create import group_schema

InputPdf = Annotated[
    Path,
    typer.Argument(
        exists=True,
        file_okay=True,
        dir_okay=False,
        readable=True,
        resolve_path=True,
        help="Input PDF path.",
    ),
]
RequiredOutputPdf = Annotated[
    Path,
    typer.Option(
        "--output",
        "-o",
        file_okay=True,
        dir_okay=False,
        writable=True,
        resolve_path=True,
        help="Output PDF path.",
    ),
]
OptionalOutputPdf = Annotated[
    Path | None,
    typer.Option(
        "--output",
        "-o",
        file_okay=True,
        dir_okay=False,
        writable=True,
        resolve_path=True,
        help="Output PDF path. Overwrites the input when omitted.",
    ),
]
FieldName = Annotated[str, typer.Option("--field", help="Form field name.")]
FieldNames = Annotated[
    list[str],
    typer.Option(
        "--field",
        help="Form field name. Repeat this option to select multiple fields.",
    ),
]


def data_file_option(help_text: str):
    """
    Creates the common validated structured data file option.

    Args:
        help_text (str): Help text to display for the option.

    Returns:
        typer.Option: A configured `--file` / `-f` option for file input.
    """
    return typer.Option(
        "--file",
        "-f",
        exists=True,
        file_okay=True,
        dir_okay=False,
        readable=True,
        resolve_path=True,
        help=help_text,
    )


def cli_bad_parameter(
    message: str,
    param_hint: str | None,
    cause: BaseException | None = None,
) -> NoReturn:
    """
    Raises a Typer input error with a stable CLI message.

    Args:
        message (str): Error message to display to the CLI user.
        param_hint (str | None): CLI parameter associated with the error, or
            None when no parameter is.
        cause (BaseException, optional): Original exception that caused the CLI
            error. Defaults to None.

    Raises:
        typer.BadParameter: Raised with the provided message and parameter hint.
    """
    if cause is None:
        raise typer.BadParameter(message, param_hint=param_hint)

    raise typer.BadParameter(message, param_hint=param_hint) from cause


# how to fix an AppearancesNeededError in the CLI, for GENERATE_APPEARANCES
GENERATE_APPEARANCES_CLI = (
    "To sign it, run pypdfform with --generate-appearance-streams."
)

# the characters str.splitlines() breaks lines at, written as escapes such
# as "\n", so that a field name with one keeps a CLI message on one line
LINE_BREAK_ESCAPES = str.maketrans(
    {
        each: each.encode("unicode_escape").decode("ascii")
        for each in "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"
    }
)


def _one_line(exc: Exception) -> str:
    """
    Gets the message of an error with its line breaks written as escapes.

    Args:
        exc (Exception): The error.

    Returns:
        str: The message, as `LINE_BREAK_ESCAPES` writes it.
    """
    return str(exc).translate(LINE_BREAK_ESCAPES)


@contextmanager
def reader_warnings() -> Iterator[None]:
    """Defer pypdf's default stderr output until the command finishes."""
    logger = logging.getLogger("pypdf")
    if logger.hasHandlers():
        # Leave configured application logging alone.
        yield
        return

    # Spill large repair logs to disk instead of retaining every record.
    with SpooledTemporaryFile(max_size=65536, mode="w+", encoding="utf-8") as log:
        handler = logging.StreamHandler(log)
        handler.setLevel(logging.WARNING)
        logger.addHandler(handler)
        try:
            yield
        except typer.Exit as exit_error:
            # library_errors reports these failures with a single diagnostic.
            if isinstance(exit_error.__cause__, (UnsupportedFeatureError, OutputError)):
                log.truncate(0)
            raise
        finally:
            logger.removeHandler(handler)
            log.seek(0)
            copyfileobj(log, sys.stderr)


@contextmanager
def library_errors(
    input_hint: str | None = None, operation_hint: str | None = None
) -> Iterator[None]:
    """
    Reports the errors PyPDFForm raises on purpose as concise CLI errors.

    Invalid input and invalid operations can be fixed by changing the
    command, so they are reported as parameter errors, which exit with status
    2. A PDF with content PyPDFForm can't process, or output that can't be
    written, is reported as one line starting with `Error:`, which exits with
    status 1. Line breaks in a message, such as in a field name, are written
    as escapes like `\\n`, so each message is one line. A change to a signed
    PDF is rejected because of the PDF, so it names no parameter, and so is
    signing a PDF that needs appearance streams, whose message names the
    global option that generates them. Each keeps
    the library error as its cause. Other errors, such as programming errors,
    are not caught, so their traceback is shown.

    Args:
        input_hint (str, optional): CLI parameter that supplied the input,
            such as `--file`. Defaults to None.
        operation_hint (str, optional): CLI parameter that requested the
            operation, such as `--use-full-widget-name`. Defaults to
            `input_hint`.

    Yields:
        None: Control returns to the block.

    Raises:
        typer.BadParameter: Raised for an `InvalidInputError` or
            `InvalidOperationError`.
        typer.Exit: Raised with exit code 1 for an `UnsupportedFeatureError`
            or `OutputError`.
    """
    try:
        yield
    except InvalidInputError as exc:
        cli_bad_parameter(_one_line(exc), param_hint=input_hint, cause=exc)
    except AppearancesNeededError as exc:
        # the PDF needs appearance streams, which the CLI generates with its
        # option rather than the library's argument
        message = _one_line(exc).replace(GENERATE_APPEARANCES, GENERATE_APPEARANCES_CLI)
        cli_bad_parameter(message, param_hint=None, cause=exc)
    except InvalidOperationError as exc:
        hint = None if isinstance(exc, SignedPdfError) else operation_hint or input_hint
        cli_bad_parameter(_one_line(exc), param_hint=hint, cause=exc)
    except (UnsupportedFeatureError, OutputError) as exc:
        typer.echo(f"Error: {_one_line(exc)}", err=True)
        raise typer.Exit(code=1) from exc


def _is_integer(_checker: Any, instance: Any) -> bool:
    """
    The JSON Schema `integer` type of the CLI: a finite number without a fractional part.

    Args:
        _checker (Any): The type checker.
        instance (Any): The value.

    Returns:
        bool: True for such a number, such as `1` or `1.0`.
    """
    return is_finite_number(instance) and float(instance).is_integer()


def _is_number(_checker: Any, instance: Any) -> bool:
    """
    The JSON Schema `number` type of the CLI: a number that every rule accepts.

    Args:
        _checker (Any): The type checker.
        instance (Any): The value.

    Returns:
        bool: True for a number that `is_finite_number` accepts, so not
            `.inf`, `.nan`, or an integer too large for a float, which YAML
            can give and JSON Schema's own `number` type accepts.
    """
    return is_finite_number(instance)


_DEFAULT_VALIDATOR = validator_for({})
CliValidator = extend(
    _DEFAULT_VALIDATOR,
    type_checker=_DEFAULT_VALIDATOR.TYPE_CHECKER.redefine_many(
        {"integer": _is_integer, "number": _is_number}
    ),
)
"""The JSON Schema validator of the CLI's input, whose numbers are finite."""


def _validation_error_path(exc: ValidationError) -> str:
    """
    Builds a dotted input data path for a validation error.

    Args:
        exc (ValidationError): The JSON schema validation error.

    Returns:
        str: Dotted path for the failing instance location.
    """
    return ".".join(str(each) for each in exc.absolute_path)


# the validators whose messages name properties, never the values given
_NAMING_PROPERTIES = frozenset({"required", "additionalProperties"})


def _describe_hiding_values(exc: ValidationError) -> str:
    """
    Describes a validation error without the values that it rejected.

    jsonschema's messages show the value, such as a whole object that a value
    of none of its schemas matches, which in a signature field's entry can
    hold a password given there by mistake. A missing or unexpected property
    is named, and otherwise only the types the schema expects.

    Args:
        exc (ValidationError): The JSON schema validation error.

    Returns:
        str: The description.
    """
    if exc.validator in _NAMING_PROPERTIES:
        return exc.message
    if exc.validator == "anyOf" and isinstance(exc.instance, dict):
        # the properties that the object is missing or shouldn't have
        problems = [
            each.message
            for each in exc.context or ()
            if each.validator in _NAMING_PROPERTIES and not each.relative_path
        ]
        if problems:
            return "; ".join(problems)
    given = exc.validator_value if exc.validator == "anyOf" else [exc.schema]
    schemas = given if isinstance(given, list) else []
    types = [
        name
        for schema in schemas
        if isinstance(schema, dict)
        for name in (
            schema["type"]
            if isinstance(schema.get("type"), list)
            else [schema.get("type")]
        )
        if name is not None
    ]
    if types:
        return f"the value is not of type {', '.join(repr(each) for each in types)}"
    return "the value is not valid"


def describe_input(data: Path | None) -> str:
    """
    Describes where a command's input data came from, for errors.

    Args:
        data (Path | None): The input file, or None for command-line options.

    Returns:
        str: `YAML file`, `JSON file` or `CLI options`, as validation errors
            name them.
    """
    if data is None:
        return "CLI options"

    return f"{_input_file_kind(data)} file"


def _input_file_kind(data: Path) -> str:
    """
    Gets the structured data format to use for a CLI input file.

    Args:
        data (Path): Input file path.

    Returns:
        str: The upper-case format name for user-facing messages.
    """
    if data.suffix.lower() in {".yaml", ".yml"}:
        return "YAML"

    return "JSON"


def _subschemas(schema: dict, key: str) -> Iterator[dict]:
    """
    Gives the schemas that apply to a property of an object.

    As in JSON Schema validation, these are the schema of the property, the
    schema of each pattern the key matches, and otherwise the schema for
    additional properties.

    Args:
        schema (dict): The schema of the object.
        key (str): The name of the property.

    Yields:
        dict: Each schema that applies to the property's value.
    """
    matched = False
    if key in schema.get("properties", {}):
        matched = True
        yield schema["properties"][key]
    for pattern, each in schema.get("patternProperties", {}).items():
        if re.search(pattern, key):
            matched = True
            yield each
    additional = schema.get("additionalProperties")
    if not matched and isinstance(additional, dict):
        yield additional


def _integers_as_int(data: Any, schema: Any, validator: type) -> Any:
    """
    Gives validated data with each number its schema types as an integer as an int.

    JSON Schema accepts a number without a fractional part, such as `1.0`, as
    an integer, and YAML and JSON read it as a float, but PyPDFForm accepts
    only an `int` where it needs an integer, such as for `alignment`. The data
    is walked along its schema: object properties, array items, and the first
    branch of `anyOf` that the value matches.

    Args:
        data (Any): Data that passed validation against the schema.
        schema (Any): The schema of the data.
        validator (type): The JSON Schema validator class for the schema.

    Returns:
        Any: The data, with such numbers as integers.
    """
    if not isinstance(schema, dict):
        return data
    for branch in schema.get("anyOf", ()):
        if validator(branch).is_valid(data):
            data = _integers_as_int(data, branch, validator)
            break
    types = schema.get("type")
    types = types if isinstance(types, list) else [types]
    # a nullable integer has the types integer and null
    if isinstance(data, float) and "integer" in types and "number" not in types:
        return int(data)
    if isinstance(data, dict):
        result = {}
        for key, value in data.items():
            for each in _subschemas(schema, key):
                value = _integers_as_int(value, each, validator)
            result[key] = value
        return result
    if isinstance(data, list):
        return [_integers_as_int(each, schema.get("items"), validator) for each in data]

    return data


def _validate_input_data(
    input_data: Any,
    schema: dict,
    source: str,
    param_hint: str,
    hidden: Collection[str] = (),
) -> Any:
    """
    Validates parsed CLI input against a JSON schema.

    The input is validated by `CliValidator`, whose numbers are finite, so
    YAML's `.inf` and `.nan` are rejected as numbers. A number that the
    schema accepts as an integer, such as `1.0`, is given as an `int`, as
    `_integers_as_int` describes. An error in an entry of `hidden`, or in
    the whole input when `hidden` isn't empty, shows none of the values it
    rejected, as `_describe_hiding_values` describes, and isn't chained,
    since jsonschema's error holds them.

    Args:
        input_data (Any): Parsed input data to validate.
        schema (dict): JSON schema to validate against.
        source (str): User-facing description of the input source.
        param_hint (str): CLI parameter associated with the input.
        hidden (Collection[str]): The top-level keys whose values errors
            don't show, such as those of signature fields. Defaults to none.

    Returns:
        Any: The validated input data.

    Raises:
        typer.BadParameter: Raised when validation fails.
    """
    try:
        CliValidator.check_schema(schema)
        # the error jsonschema.validate raises
        error = best_match(CliValidator(schema).iter_errors(input_data))
        if error is not None:
            raise error
    except ValidationError as exc:
        error_path = _validation_error_path(exc)
        location = f" at {error_path}" if error_path else ""
        hides = bool(hidden) and (
            not exc.absolute_path or exc.absolute_path[0] in hidden
        )
        if hides:
            message = f"Invalid {source}{location}: {_describe_hiding_values(exc)}"
        else:
            cli_bad_parameter(
                f"Invalid {source}{location}: {exc.message}",
                param_hint=param_hint,
                cause=exc,
            )
    else:
        return _integers_as_int(input_data, schema, CliValidator)

    # raised outside the except clause, so the validation error, which holds
    # the values, isn't its context
    raise typer.BadParameter(message, param_hint=param_hint) from None


def load_data_file(
    data: Path,
    schema: dict,
    param_hint: str,
    hidden: Collection[str] = (),
    unique: Collection[str] = (),
) -> Any:
    """
    Loads a YAML or JSON CLI input file and validates it against a schema.

    Args:
        data (Path): YAML or JSON file path.
        schema (dict): JSON schema to validate against.
        param_hint (str): CLI parameter associated with the input file.
        hidden (Collection[str]): The top-level keys whose values errors
            don't show, as `_validate_input_data` describes. Defaults to none.
        unique (Collection[str]): The top-level keys that the file can give
            only once, each with a nested entry that gives each of its keys
            once, as `load_yaml` and `load_json` find them. Defaults to none.

    Returns:
        Any: Parsed and validated input data.

    Raises:
        typer.BadParameter: Raised when the file cannot be loaded, gives such
            a key more than once, or validation fails.
    """
    input_kind = _input_file_kind(data)
    try:
        with open(data, encoding="utf-8") as f:
            input_data, repeats = (
                load_yaml(f, unique) if input_kind == "YAML" else load_json(f, unique)
            )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        cli_bad_parameter(
            f"Invalid {input_kind} file: {exc}",
            param_hint=param_hint,
            cause=exc,
        )
    _reject_repeats(repeats, f"{input_kind} file", param_hint)

    return _validate_input_data(
        input_data,
        schema,
        f"{input_kind} file",
        param_hint,
        hidden,
    )


def load_data_options(
    options: list[str],
    schema: dict,
    param_hint: str,
    hidden: Collection[str] = (),
    unique: Collection[str] = (),
) -> Any:
    """
    Parses command-line data options and validates them against a schema.

    Options use ``--name value`` syntax. Each value is parsed with
    :func:`yaml.safe_load`, as `load_yaml` parses it.

    Args:
        options (list[str]): Unrecognized command arguments captured by Typer.
        schema (dict): JSON schema to validate the resulting option mapping
            against.
        param_hint (str): CLI parameter description used in error messages.
        hidden (Collection[str]): The top-level keys whose values errors
            don't show, as `_validate_input_data` describes. Defaults to none.
        unique (Collection[str]): The names that can be given only once, each
            with a nested entry that gives each of its keys once, as
            `load_yaml` finds them. Defaults to none.

    Returns:
        Any: Parsed and validated option data.

    Raises:
        typer.BadParameter: Raised when the options cannot be parsed, give
            such a name more than once, or the resulting mapping fails
            validation.
    """
    if any(not option.startswith("--") for option in options[::2]):
        cli_bad_parameter(
            "Use '--name value' pairs with valid values.",
            param_hint=param_hint,
        )

    names = [option[2:] for option in options[::2]]
    repeats = describe_repeats(
        [name for index, name in enumerate(names) if name in names[:index]],
        {},
        unique,
    )
    input_data = {}
    try:
        for name, value in zip(names, options[1::2], strict=True):
            input_data[name], found = load_yaml(value, unique, name)
            repeats += found
    except (ValueError, yaml.YAMLError) as exc:
        cli_bad_parameter(
            "Use '--name value' pairs with valid values.",
            param_hint=param_hint,
            cause=exc,
        )
    _reject_repeats(list(dict.fromkeys(repeats)), "CLI options", param_hint)

    return _validate_input_data(input_data, schema, "CLI options", param_hint, hidden)


def _reject_repeats(repeats: list[str], source: str, param_hint: str) -> None:
    """
    Rejects input that gives a signature field, or a key of its entry, twice.

    Field names can have line breaks, which are escaped, as in other errors.

    Args:
        repeats (list[str]): What the input repeats, as `describe_repeats`
            describes it, or none.
        source (str): User-facing description of the input source.
        param_hint (str): CLI parameter associated with the input.

    Raises:
        typer.BadParameter: If anything is repeated.
    """
    if repeats:
        cli_bad_parameter(
            f"Invalid {source}: {'; '.join(repeats)}.".translate(LINE_BREAK_ESCAPES),
            param_hint=param_hint,
        )


def without_unnamed(values: dict) -> dict:
    """
    Leaves out the entries of fields without a name from a mapping by widget key.

    Without full widget names, a widget whose field has no name has the key
    None, which JSON can't represent: it would be written as `"null"`, which
    another field may be named, and a data file couldn't fill it. Such fields
    are left out of the CLI's JSON output and of the schema that fill data is
    validated against. With full names, such a widget's key is `""`, which is
    kept.

    Args:
        values (dict): A mapping by widget key, such as `PdfWrapper.data`.

    Returns:
        dict: A copy of the mapping without the None key.
    """
    return {key: value for key, value in values.items() if key is not None}


def get_widget(wrapper: PdfWrapper, field: str, param_hint: str) -> Widget:
    """
    Look up a widget and report missing names as CLI input errors.

    Args:
        wrapper (PdfWrapper): PDF wrapper containing form widgets.
        field (str): Form field name to look up.
        param_hint (str): CLI parameter associated with the field name.

    Returns:
        Widget: The matching widget.

    Raises:
        typer.BadParameter: Raised when the widget name is not present. Line
            breaks in the name are written as escapes, as in `library_errors`.
    """
    try:
        return wrapper.widgets[field]
    except KeyError as exc:
        cli_bad_parameter(
            f"Form field '{field}' does not exist.".translate(LINE_BREAK_ESCAPES),
            param_hint=param_hint,
            cause=exc,
        )


def handle_font_registration(
    obj: PdfWrapper, params: dict, registered_font: dict
) -> None:
    """
    Registers a custom font referenced by CLI input.

    CLI input may provide a file path in a `font` parameter. This helper
    registers each unique font path on the supplied `PdfWrapper` once, assigns
    it a generated internal font name, and mutates `params["font"]` to that
    registered name so downstream field or element constructors can use it.
    A `font` of null is left as it is, for the library, which takes it as
    the default font. A path that can't be resolved, since it can't name a
    file, such as one with a null character, is registered as it is given, so
    `register_font` reports it as invalid input.

    Args:
        obj (PdfWrapper): The wrapper for the PDF currently being modified.
        params (dict): The element or widget parameters loaded from CLI input.
            This dictionary is mutated when it contains a `font` key.
        registered_font (dict): Mapping of resolved source font paths to
            generated `PdfWrapper` font names for the current command
            invocation.
    """
    if params.get("font") is not None:
        font_path = params["font"]
        # resolving a path that can't name a file raises ValueError on POSIX,
        # and gives the path back on Windows
        with suppress(ValueError):
            font_path = str(Path(font_path).resolve())
        if font_path not in registered_font:
            font_name = f"new_font_{len(registered_font)}"
            obj.register_font(font_name, font_path)
            registered_font[font_path] = font_name
        params["font"] = registered_font[font_path]


def create_elements_from_file(
    pdf: Path,
    data: Path | None,
    element_map: dict,
    method_name: str,
    ctx: typer.Context,
    options_param_hint: str,
    output: Path | None = None,
    element_type: str | None = None,
) -> None:
    """
    Creates PDF elements from a data file or command-line options.

    A data file groups element definitions by type, such as `text`, `image`, or
    `highlight`. Without a data file, one element of `element_type` is created
    from the additional command-line options stored in ``ctx.args``. The data
    file takes precedence when both input forms are supplied. The input is
    validated against the schema that `group_schema` makes from the element
    classes' rules for the PDF, which is opened first, so a page must be a page
    of the PDF. Each definition is constructed after optional font registration
    and passed to `method_name` on `PdfWrapper`. Errors PyPDFForm raises on
    purpose are reported as `library_errors` describes, invalid input against
    the input form that was used, without writing output.

    Args:
        pdf (Path): The path to the input PDF file.
        data (Path, optional): The path to the input file containing grouped
            element definitions. Defaults to None.
        element_map (dict): Mapping from input group names to the element
            classes, such as `FIELD_TYPES`.
        method_name (str): Name of the `PdfWrapper` method that accepts the
            constructed elements, such as `bulk_create_fields`, `draw`, or
            `annotate`.
        ctx (typer.Context): Typer context containing global wrapper options in
            `ctx.obj`.
        options_param_hint (str): CLI parameter description associated with
            command-line options.
        output (Path, optional): Path where the modified PDF should be saved. If
            omitted, the input PDF is overwritten. Defaults to None.
        element_type (str, optional): Element type selected for command-line
            input. Defaults to None.
    """
    if data is None and element_type not in element_map:
        choices = ", ".join(element_map)
        cli_bad_parameter(
            f"Choose one of: {choices}.",
            param_hint="--type",
        )

    param_hint = "--file" if data is not None else options_param_hint
    with library_errors(param_hint):
        obj = PdfWrapper(str(pdf), **ctx.obj)
        page_count = get_page_count(obj.read())
    schema = group_schema(element_map, page_count)
    if data is not None:
        input_data = load_data_file(data, schema, param_hint)
    else:
        input_data = {
            element_type: [
                load_data_options(
                    ctx.args,
                    schema["properties"][element_type]["items"],
                    options_param_hint,
                )
            ]
        }

    with library_errors(param_hint):
        ungrouped_input = []
        registered_font = {}
        for k, v in input_data.items():
            for each in v:
                handle_font_registration(obj, each, registered_font)
                ungrouped_input.append(element_map[k](**each))

        getattr(obj, method_name)(ungrouped_input).write(output or pdf)
