"""
This module defines CLI commands for updating existing PDF files.

It exposes the `update` command group for metadata changes, PDF version
changes, field bounds edits, field renames, field property updates, and
document-level JavaScript actions. Commands in this module load command-line or
YAML/JSON input, apply the matching `PdfWrapper` operation, and write the
modified PDF to either the requested output path or the original file.
"""

from enum import Enum
from pathlib import Path
from typing import Annotated

import typer

from .. import PdfWrapper
from .common import (
    FieldName,
    InputPdf,
    OptionalOutputPdf,
    cli_bad_parameter,
    data_file_option,
    get_widget,
    handle_font_registration,
    library_errors,
    load_data_file,
    load_data_options,
)
from .internals import PdfVersion, check_unsigned
from .schemas.update import field_options_schema, field_schema, rename_schema

update_cli = typer.Typer(
    context_settings={"help_option_names": ["--help", "-h"]}, no_args_is_help=True
)


class DocumentEvent(str, Enum):
    """
    Document-level JavaScript events supported by the CLI.

    This enum constrains the `update script --event` option to events that can
    be mapped to `PdfWrapper` JavaScript attributes.

    Attributes:
        OPEN (str): Run the script when the PDF document is opened.
    """

    OPEN = "open"


@update_cli.command(
    no_args_is_help=True,
    help="Set the PDF title.",
)
def title(
    ctx: typer.Context,
    pdf: InputPdf,
    new_title: Annotated[str, typer.Option("--title", "-t", help="New PDF title.")],
    output: OptionalOutputPdf = None,
) -> None:
    """
    Set the document title metadata on an existing PDF.

    The command loads the input PDF with the requested title and the global CLI
    options stored in `ctx.obj`, then writes the result to the requested output
    path or back to the input file.

    Args:
        ctx (typer.Context): Typer context containing global `PdfWrapper`
            options in `ctx.obj`.
        pdf (Path): Input PDF path.
        new_title (str): New PDF title.
        output (Path, optional): Output PDF path. If omitted, the input PDF is
            overwritten. Defaults to None.
    """
    with library_errors():
        PdfWrapper(str(pdf), title=new_title, **ctx.obj).write(output or pdf)


@update_cli.command(
    no_args_is_help=True,
    help="Set the PDF version.",
)
def version(
    ctx: typer.Context,
    pdf: InputPdf,
    pdf_version: Annotated[
        PdfVersion,
        typer.Option("--version", "-v", help="New PDF version."),
    ],
    output: OptionalOutputPdf = None,
) -> None:
    """
    Change the PDF file version metadata.

    The command converts the selected `PdfVersion` option to its PDF version
    string, applies it through `PdfWrapper.change_version`, and writes the
    modified PDF to the requested output path or back to the input file.

    Args:
        ctx (typer.Context): Typer context containing global `PdfWrapper`
            options in `ctx.obj`.
        pdf (Path): Input PDF path.
        pdf_version (PdfVersion): New PDF version enum value selected by the
            CLI option.
        output (Path, optional): Output PDF path. If omitted, the input PDF is
            overwritten. Defaults to None.
    """
    with library_errors():
        PdfWrapper(str(pdf), **ctx.obj).change_version(pdf_version.value).write(
            output or pdf
        )


@update_cli.command(
    no_args_is_help=True,
    help="Update a form field's position and size.",
)
def bounds(
    ctx: typer.Context,
    pdf: InputPdf,
    widget: FieldName,
    output: OptionalOutputPdf = None,
    x: Annotated[
        float,
        typer.Option(
            "--x",
            help="New x-coordinate in points.",
        ),
    ] = None,
    y: Annotated[
        float,
        typer.Option(
            "--y",
            help="New y-coordinate in points.",
        ),
    ] = None,
    width: Annotated[
        float,
        typer.Option(
            "--width",
            min=0.0,
            help="New field width in points.",
        ),
    ] = None,
    height: Annotated[
        float,
        typer.Option(
            "--height",
            min=0.0,
            help="New field height in points.",
        ),
    ] = None,
) -> None:
    """
    Update the rectangle bounds of a form field.

    The command loads the PDF with the global CLI options stored in `ctx.obj`,
    resolves the requested widget, applies only the coordinate or size values
    supplied by the user, and writes the modified PDF to the requested output
    path or back to the input file.

    Args:
        ctx (typer.Context): Typer context containing global `PdfWrapper`
            options in `ctx.obj`.
        pdf (Path): Input PDF path.
        widget (str): Form field name to update.
        output (Path, optional): Output PDF path. If omitted, the input PDF is
            overwritten. Defaults to None.
        x (float, optional): New x-coordinate in points. Defaults to None.
        y (float, optional): New y-coordinate in points. Defaults to None.
        width (float, optional): New field width in points. Defaults to None.
        height (float, optional): New field height in points. Defaults to None.

    Raises:
        typer.BadParameter: Raised when the requested field does not exist.
    """
    with library_errors():
        obj = PdfWrapper(str(pdf), **ctx.obj)
        f = get_widget(obj, widget, "--field")

        f.x = x if x is not None else f.x
        f.y = y if y is not None else f.y
        f.width = width if width is not None else f.width
        f.height = height if height is not None else f.height

        obj.write(output or pdf)


@update_cli.command(
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    no_args_is_help=True,
    help="Rename form fields from YAML or JSON or command-line options.",
)
def rename(
    ctx: typer.Context,
    pdf: InputPdf,
    data: Annotated[
        Path | None, data_file_option("YAML or JSON file with form field renames.")
    ] = None,
    output: OptionalOutputPdf = None,
    widget: Annotated[
        str | None,
        typer.Option(
            "--field",
            help="Form field name to rename without --file.",
        ),
    ] = None,
) -> None:
    """
    Rename form fields from a data file or command-line options.

    The command rejects full widget name mode, opens the PDF, validates the
    input against the rename schema that `rename_schema` makes for it, so an
    index must be the index of one of the field's widgets, resolves each
    existing field, queues the requested key updates on the `PdfWrapper`,
    commits the rename operations, and writes the modified PDF to the
    requested output path or back to the input file. A data file can rename
    multiple fields. Without `--file`, `--field` and the rename options update
    one field. The data file takes precedence when both input forms are
    supplied.

    Args:
        ctx (typer.Context): Typer context containing global `PdfWrapper`
            options in `ctx.obj`.
        pdf (Path): Input PDF path.
        data (Path, optional): YAML or JSON file containing form field rename
            definitions. Defaults to None.
        output (Path, optional): Output PDF path. If omitted, the input PDF is
            overwritten. Defaults to None.
        widget (str, optional): Form field name used when `data` is omitted.
            Defaults to None.

    Raises:
        typer.BadParameter: Raised when full widget name mode is enabled, the
            input file is invalid, or a requested field does not exist.
    """
    if ctx.obj.get("use_full_widget_name"):
        cli_bad_parameter(
            "Renaming form fields is not supported when "
            "--use-full-widget-name is enabled.",
            param_hint="--use-full-widget-name",
        )

    if data is None and widget is None:
        cli_bad_parameter(
            "Specify a form field when --file is omitted.",
            param_hint="--field",
        )
    field_param_hint = "--file" if data is not None else "--field"

    with library_errors(field_param_hint, "--use-full-widget-name"):
        obj = PdfWrapper(str(pdf), **ctx.obj)
        schema = rename_schema(obj)
    if data is not None:
        input_data = load_data_file(data, schema, "--file")
    else:
        items = schema["items"]
        input_data = [
            {
                widget: load_data_options(
                    ctx.args,
                    items["properties"].get(widget, items["additionalProperties"]),
                    "rename options",
                )
            }
        ]

    with library_errors(field_param_hint, "--use-full-widget-name"):
        for item in input_data:
            for k, v in item.items():
                field_widget = get_widget(obj, k, field_param_hint)
                obj.update_widget_key(
                    field_widget.name,
                    v["new_key"],
                    index=v.get("index", 0),
                )

        obj.commit_widget_key_updates().write(output or pdf)


@update_cli.command(
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    no_args_is_help=True,
    help="Update form field properties from YAML or JSON or command-line options.",
)
def field(
    ctx: typer.Context,
    pdf: InputPdf,
    data: Annotated[
        Path | None,
        data_file_option("YAML or JSON file with form field property updates."),
    ] = None,
    output: OptionalOutputPdf = None,
    widget: Annotated[
        str | None,
        typer.Option(
            "--field",
            help="Form field name to update without --file.",
        ),
    ] = None,
) -> None:
    """
    Update form field properties from a data file or command-line options.

    The command validates the input against the field update schema, which
    `field_schema` makes from the properties' rules, so null clears a property
    the field can clear, such as `tooltip`. It loads the
    PDF with the global CLI options stored in `ctx.obj`, resolves each field
    name, checks that each field type supports its requested properties,
    registers any referenced fonts once per invocation, assigns the requested
    widget properties, and writes the modified PDF to the requested output path
    or back to the input file. A signed PDF is rejected once it is opened, even
    when no property is given. A data file can update multiple
    fields. Without `--file`, `--field` and the property options update one
    field. The data file takes precedence when both input forms are supplied.

    Args:
        ctx (typer.Context): Typer context containing global `PdfWrapper`
            options in `ctx.obj`.
        pdf (Path): Input PDF path.
        data (Path, optional): YAML or JSON file containing form field property
            updates. Defaults to None.
        output (Path, optional): Output PDF path. If omitted, the input PDF is
            overwritten. Defaults to None.
        widget (str, optional): Form field name used when `data` is omitted.
            Defaults to None.

    Raises:
        typer.BadParameter: Raised when the input file is invalid, the PDF is
            signed, a requested field does not exist, or a field type does not
            support a requested property.
    """
    if data is not None:
        input_data = load_data_file(data, field_schema(), "--file")
        field_param_hint = "--file"
    else:
        if widget is None:
            cli_bad_parameter(
                "Specify a form field when --file is omitted.",
                param_hint="--field",
            )
        input_data = {
            widget: load_data_options(
                ctx.args,
                field_options_schema(),
                "field update options",
            )
        }
        field_param_hint = "--field"

    with library_errors(field_param_hint):
        obj = PdfWrapper(str(pdf), **ctx.obj)
        # an update with no properties changes nothing, but is still an edit
        check_unsigned(obj, "Cannot update fields")
        field_widgets = {}
        for k, each in input_data.items():
            field_widget = get_widget(obj, k, field_param_hint)
            # every field and property before anything changes
            for param in each:
                field_widget.check_property_supported(param)
            field_widgets[k] = field_widget

        registered_font = {}
        for k, each in input_data.items():
            handle_font_registration(obj, each, registered_font)
            for param, v in each.items():
                setattr(field_widgets[k], param, v)

        obj.write(output or pdf)


@update_cli.command(
    no_args_is_help=True,
    help="Add a document-level JavaScript action.",
)
def script(
    ctx: typer.Context,
    pdf: InputPdf,
    js_script: Annotated[
        Path,
        typer.Option(
            "--script",
            "-s",
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
            resolve_path=True,
            help="JavaScript file path.",
        ),
    ],
    event: Annotated[
        DocumentEvent,
        typer.Option(
            "--event",
            "-e",
            help="Document event that runs the script.",
        ),
    ] = DocumentEvent.OPEN,
    output: OptionalOutputPdf = None,
) -> None:
    """
    Attach a JavaScript file to a document-level PDF event.

    The command loads the PDF with the global CLI options stored in `ctx.obj`,
    maps the selected event to the matching `PdfWrapper` JavaScript attribute,
    assigns the script path, and writes the modified PDF to the requested
    output path or back to the input file.

    Args:
        ctx (typer.Context): Typer context containing global `PdfWrapper`
            options in `ctx.obj`.
        pdf (Path): Input PDF path.
        js_script (Path): JavaScript file path.
        event (DocumentEvent): Document event that runs the script. Defaults to
            `DocumentEvent.OPEN`.
        output (Path, optional): Output PDF path. If omitted, the input PDF is
            overwritten. Defaults to None.
    """
    with library_errors():
        obj = PdfWrapper(str(pdf), **ctx.obj)
        setattr(obj, f"on_{event.value}_javascript", str(js_script))
        obj.write(output or pdf)
