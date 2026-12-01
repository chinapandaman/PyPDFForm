# -*- coding: utf-8 -*-
"""
This module defines CLI commands for creating PDF files and PDF content.

It exposes the `create` command group for blank PDFs, extracted page ranges,
merged PDFs, form fields, raw drawn elements, annotations, and coordinate grid
views. Commands in this module translate command-line arguments or grouped
YAML/JSON input into `PdfWrapper`, `BlankPage`, `Fields`, `RawElements`, and
`Annotations` operations.
"""

import json
from enum import Enum
from pathlib import Path
from typing import Annotated

import typer

from .. import BlankPage, PdfArray, PdfWrapper
from .common import (
    INPUT_PDF,
    OPTIONAL_OUTPUT_PDF,
    REQUIRED_OUTPUT_PDF,
    cli_bad_parameter,
    create_elements_from_file,
    data_file_option,
    library_errors,
    without_unnamed,
)
from .schemas.create import ANNOTATION_TYPES, FIELD_TYPES, RAW_TYPES

create_cli = typer.Typer(
    context_settings={"help_option_names": ["--help", "-h"]}, no_args_is_help=True
)


class MergeCollisions(str, Enum):
    """
    What `create merge --collisions` does with fields whose names collide.

    The values are the policies of `PdfArray.merge_forms`.

    Attributes:
        rename (str): Give the fields predictable new names.
        error (str): Exit with an error.
    """

    rename = "rename"
    error = "error"


@create_cli.command(
    no_args_is_help=True,
    help="Create a new blank PDF.",
)
def blank(
    ctx: typer.Context,
    output: REQUIRED_OUTPUT_PDF,
    count: Annotated[
        int,
        typer.Option(
            "--count",
            "-c",
            min=1,
            help="Number of blank pages to create.",
        ),
    ] = None,
    width: Annotated[
        float,
        typer.Option(
            "--width",
            min=0.0,
            help="Page width in points.",
        ),
    ] = None,
    height: Annotated[
        float,
        typer.Option(
            "--height",
            min=0.0,
            help="Page height in points.",
        ),
    ] = None,
) -> None:
    """
    Create a blank PDF with optional page size and page count.

    The command builds a `BlankPage` using the supplied dimensions, duplicates
    it when multiple pages are requested, wraps the result with the global CLI
    options stored in `ctx.obj`, and writes the new PDF to the required output
    path.

    Args:
        ctx (typer.Context): Typer context containing global `PdfWrapper`
            options in `ctx.obj`.
        output (Path): Output PDF path.
        count (int, optional): Number of blank pages to create. Defaults to
            None.
        width (float, optional): Page width in points. Defaults to None.
        height (float, optional): Page height in points. Defaults to None.
    """
    params = {}
    if width is not None:
        params["width"] = width
    if height is not None:
        params["height"] = height

    # the size's options allow inf, which BlankPage rejects
    with library_errors():
        obj = BlankPage(**params)
        if count is not None and count > 1:
            obj = BlankPage(**params) * count

        PdfWrapper(obj, **ctx.obj).write(output)


@create_cli.command(
    no_args_is_help=True,
    help="Extract pages from an existing PDF.",
)
def extract(
    ctx: typer.Context,
    pdf: INPUT_PDF,
    output: REQUIRED_OUTPUT_PDF,
    start: Annotated[
        int,
        typer.Option(
            "--start",
            "-s",
            min=1,
            help="First page to extract, starting at 1.",
        ),
    ] = None,
    end: Annotated[
        int,
        typer.Option(
            "--end",
            "-e",
            min=1,
            help="Last page to extract, starting at 1.",
        ),
    ] = None,
) -> None:
    """
    Extract a page range from an existing PDF.

    The command validates that the requested end page does not precede the
    start page, converts the 1-based CLI page numbers into the slice expected
    by `PdfWrapper.pages`, and writes the extracted pages to the required
    output path. Each page is extracted separately, so links and other GoTo
    actions to other pages are removed, and fields shared with other pages keep
    only their widgets on each page. A `ValueError` from `PdfWrapper.pages`,
    for other references to another page's content or for a shared field
    with a `/Parent` cycle, is not converted, so the command exits with an
    error before writing the output.

    Args:
        ctx (typer.Context): Typer context containing global `PdfWrapper`
            options in `ctx.obj`.
        pdf (Path): Input PDF path.
        output (Path): Output PDF path.
        start (int, optional): First page to extract, starting at 1. Defaults
            to None.
        end (int, optional): Last page to extract, starting at 1. Defaults to
            None.

    Raises:
        typer.BadParameter: Raised when both page bounds are supplied and the
            start page is after the end page.
    """
    if start is not None and end is not None and start > end:
        message = "End page must be greater than or equal to start page."
        cli_bad_parameter(
            message,
            param_hint="--end",
        )

    with library_errors():
        PdfWrapper(str(pdf), **ctx.obj).pages[slice((start or 1) - 1, end)].write(
            output
        )


@create_cli.command(
    no_args_is_help=True,
    help="Merge multiple PDFs into one.",
)
def merge(
    ctx: typer.Context,
    pdfs: Annotated[
        list[Path],
        typer.Argument(
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
            resolve_path=True,
            help="Input PDF paths in merge order.",
        ),
    ],
    output: REQUIRED_OUTPUT_PDF,
    collisions: Annotated[
        MergeCollisions | None,
        typer.Option(
            "--collisions",
            help=(
                "Give fields with duplicate names predictable new names, or exit "
                "with an error, and print each input's widget keys in the output "
                "as JSON."
            ),
        ),
    ] = None,
) -> None:
    """
    Merge input PDFs in the order provided on the command line.

    Each path is loaded into a `PdfWrapper` with the global CLI options, passed
    to `PdfArray`, merged into one document, and written to the required output
    path. Without `collisions`, the PDFs are merged with `PdfArray.merge`. With
    it, they are merged with `PdfArray.merge_forms`, and a JSON list is printed
    with, for each input, the key in the output of each key of its `widgets`,
    leaving out fields without a name, as `without_unnamed` describes. Only
    errors from `PdfArray.merge_forms` are reported against `--collisions`.

    Args:
        ctx (typer.Context): Typer context containing global `PdfWrapper`
            options in `ctx.obj`.
        pdfs (list[Path]): Input PDF paths in merge order.
        output (Path): Output PDF path.
        collisions (MergeCollisions | None): What to do with fields whose names
            collide, or None to merge as `PdfArray.merge` does. Defaults to None.
    """
    with library_errors():
        inputs = PdfArray([PdfWrapper(str(pdf), **ctx.obj) for pdf in pdfs])
        if collisions is None:
            inputs.merge().write(output)
            return

        # only merging with merge_forms can fail because of --collisions
        with library_errors(operation_hint="--collisions"):
            merged, names = inputs.merge_forms(collisions=collisions.value)
        merged.write(output)

    typer.echo(json.dumps([without_unnamed(each) for each in names]))


@create_cli.command(
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    no_args_is_help=True,
    help="Add form fields from a YAML or JSON file or command-line options.",
)
def field(
    ctx: typer.Context,
    pdf: INPUT_PDF,
    data: Annotated[
        Path | None, data_file_option("YAML or JSON file with form field definitions.")
    ] = None,
    output: OPTIONAL_OUTPUT_PDF = None,
    element_type: Annotated[
        str | None,
        typer.Option("--type", help="Type of form field to create without --file."),
    ] = None,
) -> None:
    """
    Add form fields from a data file or command-line options.

    The command maps input groups such as `text`, `check`, and `signature` to
    PyPDFForm field classes, validates the input against the CLI field schema,
    creates the corresponding field objects, and calls
    `PdfWrapper.bulk_create_fields` before writing the modified PDF. A data file
    can define multiple fields grouped by type. Without `--file`, `--type` and
    the field options define one field. The data file takes precedence when
    both input forms are supplied.

    Args:
        ctx (typer.Context): Typer context containing global `PdfWrapper`
            options in `ctx.obj`.
        pdf (Path): Input PDF path.
        data (Path, optional): YAML or JSON file containing grouped form field
            definitions. Defaults to None.
        output (Path, optional): Output PDF path. If omitted, the input PDF is
            overwritten. Defaults to None.
        element_type (str, optional): Form field type used when `data` is
            omitted. Defaults to None.
    """
    create_elements_from_file(
        pdf=pdf,
        data=data,
        element_map=FIELD_TYPES,
        method_name="bulk_create_fields",
        ctx=ctx,
        file_param_hint="--file",
        options_param_hint="field options",
        output=output,
        element_type=element_type,
    )


@create_cli.command(
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    no_args_is_help=True,
    help="Draw elements from a YAML or JSON file or command-line options.",
)
def raw(
    ctx: typer.Context,
    pdf: INPUT_PDF,
    data: Annotated[
        Path | None, data_file_option("YAML or JSON file with raw element definitions.")
    ] = None,
    output: OPTIONAL_OUTPUT_PDF = None,
    element_type: Annotated[
        str | None,
        typer.Option("--type", help="Type of element to draw without --file."),
    ] = None,
) -> None:
    """
    Draw elements from a data file or command-line options.

    The command maps input groups such as `text`, `image`, and `rectangle` to
    raw element classes, validates the input against the CLI raw element schema,
    creates the corresponding drawable objects, and calls `PdfWrapper.draw`
    before writing the modified PDF. A data file can define multiple elements
    grouped by type. Without `--file`, `--type` and the element options define
    one element. The data file takes precedence when both input forms are
    supplied.

    Args:
        ctx (typer.Context): Typer context containing global `PdfWrapper`
            options in `ctx.obj`.
        pdf (Path): Input PDF path.
        data (Path, optional): YAML or JSON file containing grouped raw element
            definitions. Defaults to None.
        output (Path, optional): Output PDF path. If omitted, the input PDF is
            overwritten. Defaults to None.
        element_type (str, optional): Element type used when `data` is omitted.
            Defaults to None.
    """
    create_elements_from_file(
        pdf=pdf,
        data=data,
        element_map=RAW_TYPES,
        method_name="draw",
        ctx=ctx,
        file_param_hint="--file",
        options_param_hint="element options",
        output=output,
        element_type=element_type,
    )


@create_cli.command(
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    no_args_is_help=True,
    help="Add annotations from a YAML or JSON file or command-line options.",
)
def annotation(
    ctx: typer.Context,
    pdf: INPUT_PDF,
    data: Annotated[
        Path | None, data_file_option("YAML or JSON file with annotation definitions.")
    ] = None,
    output: OPTIONAL_OUTPUT_PDF = None,
    element_type: Annotated[
        str | None,
        typer.Option("--type", help="Type of annotation to add without --file."),
    ] = None,
) -> None:
    """
    Add annotations from a data file or command-line options.

    The command maps input groups such as `text`, `link`, and `highlight` to
    annotation classes, validates the input against the CLI annotation schema,
    creates the corresponding annotation objects, and calls
    `PdfWrapper.annotate` before writing the modified PDF. A link to a page
    outside the PDF is reported as a parameter error. A data file can
    define multiple annotations grouped by type. Without `--file`, `--type` and
    the annotation options define one annotation. The data file takes
    precedence when both input forms are supplied.

    Args:
        ctx (typer.Context): Typer context containing global `PdfWrapper`
            options in `ctx.obj`.
        pdf (Path): Input PDF path.
        data (Path, optional): YAML or JSON file containing grouped annotation
            definitions. Defaults to None.
        output (Path, optional): Output PDF path. If omitted, the input PDF is
            overwritten. Defaults to None.
        element_type (str, optional): Annotation type used when `data` is
            omitted. Defaults to None.
    """
    create_elements_from_file(
        pdf=pdf,
        data=data,
        element_map=ANNOTATION_TYPES,
        method_name="annotate",
        ctx=ctx,
        file_param_hint="--file",
        options_param_hint="annotation options",
        output=output,
        element_type=element_type,
    )


@create_cli.command(
    no_args_is_help=True,
    help="Add a coordinate grid to a PDF.",
)
def grid(
    ctx: typer.Context,
    pdf: INPUT_PDF,
    output: OPTIONAL_OUTPUT_PDF = None,
    red: Annotated[
        float,
        typer.Option(
            "--red",
            "-r",
            min=0.0,
            max=1.0,
            help="Grid red value, from 0 to 1.",
        ),
    ] = None,
    green: Annotated[
        float,
        typer.Option(
            "--green",
            "-g",
            min=0.0,
            max=1.0,
            help="Grid green value, from 0 to 1.",
        ),
    ] = None,
    blue: Annotated[
        float,
        typer.Option(
            "--blue",
            "-b",
            min=0.0,
            max=1.0,
            help="Grid blue value, from 0 to 1.",
        ),
    ] = None,
    margin: Annotated[
        float,
        typer.Option(
            "--margin",
            "-m",
            help="Grid margin in points, greater than 0.",
        ),
    ] = None,
) -> None:
    """
    Overlay a coordinate grid on an existing PDF.

    The command collects optional RGB color components and margin values,
    normalizes whole-number margins to integers for stable output, generates a
    coordinate grid through `PdfWrapper.generate_coordinate_grid`, and writes
    the result to the requested output path or back to the input file. The
    library checks the margin, and a margin it rejects is reported against
    `--margin`.

    Args:
        ctx (typer.Context): Typer context containing global `PdfWrapper`
            options in `ctx.obj`.
        pdf (Path): Input PDF path.
        output (Path, optional): Output PDF path. If omitted, the input PDF is
            overwritten. Defaults to None.
        red (float, optional): Grid red value from 0 to 1. Defaults to None.
        green (float, optional): Grid green value from 0 to 1. Defaults to
            None.
        blue (float, optional): Grid blue value from 0 to 1. Defaults to None.
        margin (float, optional): Grid margin in points, greater than 0.
            Defaults to None.
    """
    params = {}
    if any(
        [
            red is not None,
            green is not None,
            blue is not None,
        ]
    ):
        params["color"] = (red or 0, green or 0, blue or 0)

    if margin is not None:
        params["margin"] = int(margin) if margin.is_integer() else margin
    with library_errors():
        obj = PdfWrapper(str(pdf), **ctx.obj)
        # the colors' ranges are checked as options, so only the margin can fail
        with library_errors("--margin"):
            obj.generate_coordinate_grid(**params)
        obj.write(output or pdf)
