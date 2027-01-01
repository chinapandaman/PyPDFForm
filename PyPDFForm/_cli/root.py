"""
This module defines the root command-line interface for PyPDFForm.

It creates the Typer application, attaches the `create`, `inspect`, `update`,
and `remove` command groups, and exposes top-level options shared by those
commands. The root callback collects global flags in the Typer context so each
subcommand can initialize `PdfWrapper` with consistent settings.

Commands:
    - `fill`: Fill an existing PDF form from a data file or field options.
    - `create`: Create PDFs, fields, annotations, raw elements, and grid views.
    - `inspect`: Print form metadata and field data as JSON.
    - `update`: Modify PDF metadata, field names, properties, geometry, and scripts.
    - `remove`: Remove PDF form fields.
"""

from pathlib import Path
from typing import Annotated

import typer

from .. import PdfWrapper, Widgets, __version__
from .common import (
    InputPdf,
    OptionalOutputPdf,
    data_file_option,
    describe_input,
    library_errors,
    load_data_file,
    load_data_options,
    reader_warnings,
    without_unnamed,
)
from .create import create_cli
from .inspect import inspect_cli
from .remove import remove_cli
from .signing import (
    PASSWORDS_OPTION,
    apply_entry_settings,
    prepare_signing,
    serial_number_warnings,
)
from .update import update_cli

cli_app = typer.Typer(
    context_settings={"help_option_names": ["--help", "-h"]}, no_args_is_help=True
)
cli_app.add_typer(
    create_cli,
    name="create",
    help="Create PDFs and PDF elements.",
)
cli_app.add_typer(
    inspect_cli,
    name="inspect",
    help="Inspect PDF form information.",
)
cli_app.add_typer(
    update_cli,
    name="update",
    help="Update PDF metadata, fields, and scripts.",
)
cli_app.add_typer(
    remove_cli,
    name="remove",
    help="Remove PDF form content.",
)


def version_callback(value: bool) -> None:
    """
    Handles the global version option.

    This callback is invoked eagerly by Typer when `--version` or `-v` is
    passed. When the option is enabled, it prints the current PyPDFForm version
    and exits before command parsing continues.

    Args:
        value (bool): Whether the version flag was supplied.

    Raises:
        typer.Exit: Raised after printing the version so the CLI exits without
            running another command.
    """
    if value:
        typer.echo(f"v{__version__}")
        raise typer.Exit


@cli_app.callback(
    invoke_without_command=True,
    help="Work with PDF forms from the command line.",
)
def main(
    ctx: typer.Context,
    version: Annotated[  # pylint: disable=W0613
        bool,
        typer.Option(
            "--version",
            "-v",
            callback=version_callback,
            is_eager=True,
            help="Show the PyPDFForm version and exit.",
        ),
    ] = False,
    need_appearances: Annotated[
        bool,
        typer.Option(
            "--need-appearances",
            help="Ask PDF viewers to render form field appearances.",
        ),
    ] = False,
    generate_appearance_streams: Annotated[
        bool,
        typer.Option(
            "--generate-appearance-streams",
            help="Generate form field appearance streams.",
        ),
    ] = False,
    use_full_widget_name: Annotated[
        bool,
        typer.Option(
            "--use-full-widget-name",
            help="Use full form field names for lookup.",
        ),
    ] = False,
) -> None:
    """
    Initialize shared CLI options for the selected command.

    Typer runs this callback before dispatching to a subcommand. The callback
    stores global PDF handling options on `ctx.obj` so command groups can pass
    a consistent set of keyword arguments to `PdfWrapper`.

    Args:
        ctx (typer.Context): Typer context for the current CLI invocation.
        version (bool): Whether to print the package version and exit.
        need_appearances (bool): Whether to ask PDF viewers to render form
            field appearances.
        generate_appearance_streams (bool): Whether to generate form field
            appearance streams while handling PDFs.
        use_full_widget_name (bool): Whether widget lookups should use full
            form field names.
    """
    # A command can open and edit a PDF in separate library_errors blocks.
    ctx.with_resource(reader_warnings())
    ctx.obj = {
        "need_appearances": need_appearances,
        "generate_appearance_streams": generate_appearance_streams,
        "use_full_widget_name": use_full_widget_name,
    }


@cli_app.command(
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    no_args_is_help=True,
    help="Fill a PDF form from a YAML or JSON file or command-line options.",
)
def fill(
    ctx: typer.Context,
    pdf: InputPdf,
    data: Annotated[
        Path | None, data_file_option("YAML or JSON file with form field values.")
    ] = None,
    output: OptionalOutputPdf = None,
    readonly: Annotated[
        bool,
        typer.Option("--readonly", help="Make form fields read-only when filling."),
    ] = False,
    signature_passwords_from_stdin: Annotated[
        bool,
        typer.Option(
            PASSWORDS_OPTION,
            help=(
                "Read the passwords of digital IDs from standard input, as a "
                "JSON object of each signature field to sign and its password "
                "or null."
            ),
        ),
    ] = False,
) -> None:
    """
    Fill an existing PDF form from a data file or command-line options.

    The command loads the input PDF with the global options stored by the root
    callback, expands the generated schema, which `PdfWrapper.schema` makes
    from each field's value rule, so image and signature widgets can
    accept objects with a `path` and the widget's settings,
    `preserve_aspect_ratio` and `draw_on_page`, validates the
    input data, applies those settings, normalizes image and signature values
    to their paths, as `apply_entry_settings` describes, and writes the
    filled PDF to the requested output path or back to the input file. A
    plain path keeps the widget's settings, so an image field keeps its
    widget and shows the image, and a signature field is signed with the
    digital ID the path names. Several signature fields are signed in the
    order the data gives them, and a signature field, or a key of its nested
    entry, can be given only once, as `load_yaml` describes. The fill is
    checked before the password of each ID is read, in that order, as
    `prepare_signing` describes. When both a data file
    and field options are supplied, the data file takes precedence. Fields
    without a name are left out of the schema, as `without_unnamed`
    describes, so the data can't fill them.

    Args:
        ctx (typer.Context): Typer context containing global `PdfWrapper`
            options in `ctx.obj`.
        pdf (Path): Input PDF form path.
        data (Path, optional): YAML or JSON file containing form field values.
            When omitted, form field values are read from the command-line
            options in ``ctx.args``. Defaults to None.
        output (Path, optional): Output PDF path. If omitted, the input PDF is
            overwritten. Defaults to None.
        readonly (bool): Whether to make form fields read-only when filling.
            Defaults to False.
        signature_passwords_from_stdin (bool): Whether to read the passwords
            of digital IDs from standard input, as `get_passwords` describes.
            Defaults to False.
    """
    with library_errors():
        obj = PdfWrapper(str(pdf), **ctx.obj)
        schema = obj.schema
    schema["properties"] = without_unnamed(schema["properties"])
    for key, widget in without_unnamed(obj.widgets).items():
        if isinstance(widget, Widgets.Signature):
            # an image field is also a Signature, with the same settings
            settings = {
                name: rule.json_schema() for name, rule in widget.SETTING_RULES.items()
            }
            schema["properties"][key] = {
                "anyOf": [
                    schema["properties"][key],
                    {
                        "type": "object",
                        "properties": {
                            "path": widget.value_rule.json_schema(),
                            **settings,
                        },
                        "required": ["path"],
                        "additionalProperties": False,
                    },
                ]
            }

    # a signature field's entry can hold a password given there by mistake,
    # so an error in it shows none of its values; and which ID signs it, or
    # whether it is drawn, would depend on which entry the parser kept, so it
    # can be given only once
    signatures = {
        key
        for key, widget in obj.widgets.items()
        if isinstance(widget, Widgets.Signature) and widget.signs_digitally is not None
    }
    input_hint = "--file" if data is not None else "form field options"
    input_data = (
        load_data_file(data, schema, input_hint, signatures, signatures)
        if data is not None
        else load_data_options(ctx.args, schema, input_hint, signatures, signatures)
    )
    digital = apply_entry_settings(obj, input_data, describe_input(data))

    with library_errors(input_hint):
        if digital or signature_passwords_from_stdin:
            prepare_signing(
                obj,
                input_data,
                digital,
                output or pdf,
                signature_passwords_from_stdin,
                input_hint,
            )
        with serial_number_warnings(digital):
            obj.fill(input_data, readonly=readonly).write(output or pdf)
