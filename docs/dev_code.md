# Code Standard

This page describes how PyPDFForm's source code is organized and written. Follow it for every change to `PyPDFForm/`. [Testing](dev_test.md) describes how tests are organized, and [Internals](dev_internals.md) how parts of the library work.

## Public API

The public API is:

* The names in `PyPDFForm.__all__`, and `__version__`.
* What the User Guide documents about them, such as methods, arguments, attributes, errors and output.
* The `pypdfform` command: its commands, options, output and exit codes.

Everything else is internal, including every module in `PyPDFForm._lib` and `PyPDFForm._cli`. Internal code can move or change in any release, without deprecation or a compatibility alias. So can `repr` strings, and what a pickle made by an older version needs to load.

A change that breaks the public API needs a major [version](dev_release.md#versioning), and its commit message adds [`!`](dev_intro.md#writing-commit-messages). Maintainers decide whether such a change is acceptable, as [issue triage](dev_intro.md#issue-triage) describes.

## Package layout

```
PyPDFForm/
├── __init__.py       # public names
├── _cli/             # the pypdfform command
└── _lib/
    ├── core/         # constants, PDF names, errors, cache, deprecation, input reading, validation rules
    ├── backends/     # pypdf/, pikepdf, reportlab/, images, fonttools, signing
    ├── model/        # fields/ (Fields), widgets/ (Widgets), annotations/, raw/, digital_signature
    ├── pdf/          # fields/, copying/, resources/, default_appearance/, versions, form fonts, catalog fields
    ├── appearance/   # text layout, Unicode and Thai text, generation/, image field icons, output streams and repairs
    ├── operations/   # one module or package per User Guide topic
    └── wrapper/      # PdfWrapper and PdfArray
```

The packages in `_lib/` are layers. Each one imports only from the layers above it in this list:

| Layer | Holds |
| --- | --- |
| `core/` | Constants, PDF names, errors, caching, deprecation notices, reading inputs, and the rules that validate values and arguments |
| `backends/` | The code that calls pypdf, pikepdf, ReportLab, Pillow, fontTools and cryptography to open, save, encrypt, draw, decode or sign. It knows nothing about forms. |
| `model/` | The classes users create or get back: `Fields`, `Widgets`, `Annotations`, `RawElements` and `DigitalSignature` |
| `pdf/` | Reading and changing PDF structure that several operations share: the field graph, field keys, types, values and inheritance, form actions, copying between documents, resources, default appearances, versions, form fonts, and the fields that the catalog lists |
| `appearance/` | Laying out text, and building and repairing appearance streams |
| `operations/` | One operation each, such as filling, styling, creating fields or merging. An operation takes bytes, widgets and arguments, never the wrapper. |
| `wrapper/` | `PdfWrapper` and `PdfArray`: their state, rollback and output, and the public methods that call the operations |

Put new code in the layer whose description fits it. Within `operations/` and `wrapper/`, name a module after the User Guide page it implements, as the tests do, such as `fill.py` or `prepare.py`. Code that serves several operations belongs in `pdf/` or `appearance/`, not in one of them. Consult the maintainer before adding a package, since the layer check must list it.

`_cli/` uses the Python API from `PyPDFForm`. It may also use internal names, but only through `_cli/internals.py`, which imports each of them by name, never a whole module, and lists them in `__all__`. `make linting` fails any other import from `_cli/` into `_lib/`. Adding a name to `_cli/internals.py` is part of the review of the change that needs it.

### Backends

Keep decisions about fields, page selection and rollback in the operation that owns them. Put changes for a particular engine in its adapter and exercise them through the affected operation.

* `_lib/backends/reportlab/drawing.py` takes page dimensions and drawing instructions or field parameters, and returns one page as bytes. It owns the canvas, image decoding, colors and AcroForm defaults. Group instructions by page before calling it, and use `field_page` with no fields for an empty page. Font lookup, measurement and registration belong in `_lib/backends/reportlab/fonts.py`.
* `_lib/backends/pypdf/adapter.py` opens readers, clones inputs, resolves entries, compares stored content and writes bytes, including an incremental update that `write_increment` appends to a PDF. Use `field_writer` when the source can close as soon as cloning finishes. Use the public `root_object` for the catalog and `add_object` for a new object owned by the destination writer. For references between documents, follow the [copying rules](dev_internals.md#copying-between-documents). Overlay merging and grid parsing limits belong in `_lib/backends/pypdf/drawing.py`, pypdf's encryption internals in `_lib/backends/pypdf/encryption.py`, and writing a signed PDF in `_lib/backends/pypdf/byte_range.py`, as [Signing a field](dev_internals.md#signing-a-field) describes.
* `_lib/backends/pikepdf.py` opens and saves qpdf documents, decrypts input and copies dictionaries. Keep every object inside its document's context, save before leaving it and return bytes, as `_lib/appearance/generation/` does when it [generates appearances](dev_internals.md#generated-appearances). `_lib/pdf/resources/` handles resource names that pypdf would rewrite.
* `_lib/backends/signing.py` is the only module that imports cryptography. `load_digital_id` loads one RSA key and its certificate from PKCS#12 data and checks that they can sign. The `DigitalId` it gives makes detached CMS signatures with SHA-256 and RSA PKCS #1 v1.5, including the intermediate certificates that issued the signer's. It encodes the CMS object itself with the signing time it is given, which `/M` and the field show, and has cryptography make the RSA signature. Use it in a `with` statement, which forgets the private key when it ends, and give other code only its `name`, its `signature_size` and the signatures. Don't cache what it reads or gives, or keep it in the wrapper's state. Its caller names the ID for its errors, such as by its signature field. `DigitalSignature` in `_lib/model/digital_signature.py` holds the caller's ID and password and reads the ID for it. The module imports cryptography's modules for keys, certificates and PKCS on first use, as [Imports](#imports) describes, since `PyPDFForm` exports `DigitalSignature` and most programs never sign.
* `_lib/backends/fonttools.py` is the only module that imports fontTools. It reads TrueType files, their glyphs and their widths. When fontTools can't read an embedded font, `read_truetype` and `read_glyphs` return `None`, and appearance generation leaves the field to qpdf. The module also loads fontTools' Unicode tables on first use, as [Imports](#imports) describes.

## Imports

* Import only from your own layer and the layers above it in the [layout](#package-layout). `_lib` never imports `_cli`.
* Modules of one layer must not import each other in a cycle. Imports inside functions and `TYPE_CHECKING` blocks count, so don't move an import into a function to hide a cycle. Move the code that both modules need instead.
* Inside the package, use relative imports, such as `from ..core.errors import InvalidInputValueError`.
* When a module becomes a package, leave its `__init__.py` empty, and import each name from the module that defines it, such as `from ..core.rules.properties import Number`.
* `make linting` checks the layer and cycle rules with [import-linter](https://import-linter.readthedocs.io/), using the contracts in `pyproject.toml`. Import-linter sees which modules import which, not how an import is written, so review checks that imports are relative.

Defer an import only when loading the module on first use saves noticeable time, as `_lib/backends/fonttools.py` does for fontTools' Unicode tables ([#2343](https://github.com/chinapandaman/PyPDFForm/issues/2343)):

* Put the deferred imports for one dependency in one small module, and get them only through it.
* Suppress the warning on each import's own line, with `# pylint: disable=import-outside-toplevel`, never for the whole file.
* Give the module functions at the caller's granularity, such as a whole text rather than each character, so a deferred import doesn't run in a loop.

## Size

* A module has at most 800 lines, as pylint counts them, including docstrings and comments. Split a module that grows past this limit, and never exempt it.
* When a class doesn't fit in one module, move its steps that don't need the instance's state into functions in another module. If they need the state, make the class a base class that holds the state, with one subclass per concern, as `ClonePlan` in `_lib/pdf/copying/` and [`PdfWrapper`](#pdfwrapper) do.
* Functions stay within the limits of pylint's settings in `pyproject.toml` and SonarQube's cognitive complexity limit of 15 ([#2322](https://github.com/chinapandaman/PyPDFForm/issues/2322)). Split a function that grows past them by moving a step with a clear result into a helper.

## PdfWrapper

`WrapperCore` in `_lib/wrapper/core.py` holds the wrapper's state, copying, rollback and output. It builds on `WrapperStaging` in `staging.py`, which declares the state and applies queued changes to a working copy. One class for each User Guide topic, such as `FillMethods` in `fill.py` or `PrepareMethods` in `prepare.py`, adds that topic's public methods, and `PdfWrapper` in `pdf_wrapper.py` combines them. The classes subclass `WrapperCore`, so they share its state without accessing another object's private attributes. `MergeMethods` subclasses `FontMethods` instead, to register the fonts of the merged wrappers. `PdfArray` and the classes of the pages stay in `pdf_wrapper.py`, since they and `PdfWrapper` use each other.

* Give a member of `WrapperStaging` or `WrapperCore` a leading `_` when only these classes use it, through `self`, though they're in several modules. Pyright allows a subclass to use such a member.
* List a new topic class in `PdfWrapper`'s bases and in `ignored-parents` in `pyproject.toml`, so that pylint doesn't count the topic classes as ancestors of `PdfWrapper` and its subclasses.
* When a method uses another public method, call it on `self`, so a subclass that overrides it still takes effect ([#2188](https://github.com/chinapandaman/PyPDFForm/pull/2188)). Don't move such a call to a private helper. If you change state around the call, find the state by object identity, since an override can change it before delegating.
* Do the PDF work in `operations/`, and pass the operation the bytes, widgets and arguments it needs.
* Follow [Internals](dev_internals.md#queued-properties-and-output) for operations that change the wrapper or its output.

## Docstrings and naming

Every module, class and function has a docstring, except `@overload` signatures and functions defined inside another function. A module's docstring says what it is for. Other docstrings start with a sentence that says what the code does, then explain anything a caller needs to know, followed by these sections where they apply:

```python
def get_page_count(pdf: bytes) -> int:
    """
    Counts the pages of a PDF.

    Args:
        pdf (bytes): The PDF as a bytes stream, or empty bytes for no PDF.

    Returns:
        int: The number of pages, 0 for empty bytes.
    """
```

* `Args:`, `Returns:`, `Raises:` and `Attributes:` give each item's type in parentheses, as above. Write it as in an [annotation](#annotations), such as `dict[str, str] | None`.
* Update the docstrings a change affects in the same pull request.
* Start a name with `_` when only its own module uses it. Give a name that another module uses no leading underscore, since Pyright reports private usage as an error. The members of the wrapper's base classes are the exception that [PdfWrapper](#pdfwrapper) describes.
* Put a constant in the module that uses it. Constants that several modules use go in `core/constants.py`, and PDF names, such as `T` and `Kids`, in `core/pdf_names.py`. Rules that several modules use, such as `FONT_RULES`, go in `core/rules/` instead, with the rule classes they're made of, and a constant made from a library's data, such as `STANDARD_FONTS` from ReportLab's, stays in the backend that calls the library. Name a PDF name as PDF writes it, and suppress pylint's `invalid-name` on its line when pylint reports it.

## Typing

### Annotations

Use built-in generics such as `list[str]`, `X | None` instead of `Optional[X]`, and abstract types such as `Iterable` from `collections.abc`. Modules don't start with a coding declaration. Ruff checks this with all of its `UP` rules except `UP042`, which would change how `PdfVersion` and `DocumentEvent` print in CLI options.

### Checking types

PyPDFForm uses annotations for internal checks. The installed package has no `py.typed` marker and makes no typing guarantee to callers.

`make linting` runs `pyright .` with the settings in `pyproject.toml`, which are stricter for `PyPDFForm/_lib`. It also checks [these examples](https://github.com/chinapandaman/PyPDFForm/blob/master/scripts/check_types.py) of internal types. Each invalid example names the diagnostic Pyright must report, and the check fails if Pyright stops reporting it. Keep a valid example next to each invalid one. Use `pyright scripts/check_types.py` for a focused check.

When typing PDF objects:

* Use `Mapping[str, PdfObject]` for lookups that also work on plain copies of annotation dictionaries. Use `DictionaryObject` when an operation writes to the object or depends on its identity.
* Narrow backend values before indexing them. Where a backend returns a generic object for a known entry, keep the cast next to the lookup.

## Errors

Raise the errors in `_lib/core/errors.py`, in the category its docstring describes, such as `InvalidInputValueError`. Never raise a built-in exception such as `ValueError` directly. The User Guide [lists the categories](basic.md#handle-errors), so a new category changes the public API.

### Backend errors

* Catch only known backend errors, at the operation that can classify them.
* Include lazy parsing inside `reading_pdf` when loading a form or inspecting its widgets.
* Preserve the original type with `errors.translate`, and raise from the original exception.
* Keep a save failure classified as `OutputError` when it crosses a read boundary.

Test both catch paths, the cause, retry behavior and the CLI diagnostic, with the [lowest dependency versions](dev_test.md#lowest-dependency-versions) and the current ones. Reopen output to check references, appearance states and encryption.

## Caching

Use `cached` in `_lib/core/cache.py` only for results whose data won't grow after insertion. The cache charges the estimated size of each key and result together, including in-memory streams and four bytes per Pillow pixel. An object shared by entries is charged in each. The estimate doesn't bound process memory. [Cache retention](dev_benchmark.md#cache-retention) describes the budget.

## Checks

=== "Virtual Environment"
    ```shell
    make linting
    make format-code
    ```
=== "Development Container"
    ```shell
    linting
    format
    ```

* `make linting` runs [pylint](https://www.pylint.org/) on `PyPDFForm/`, [Pyright](https://microsoft.github.io/pyright/#/), [Ruff](https://docs.astral.sh/ruff/), [import-linter](#imports) and the type check of the User Guide's examples.
* `make format-code` formats the code with Ruff and sorts its imports.

Fix what a check reports rather than suppressing it. Suppress a check only on the line it misreads, by the name of its rule, and never for a whole file.
