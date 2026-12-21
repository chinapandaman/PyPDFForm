# Internals

This page describes PyPDFForm's internal design. Follow it when your change affects one of these areas.

## Queued properties and output

The wrapper owns the committed PDF bytes. Its widgets show assigned properties immediately and keep the hooks and previous values until the changes are applied. Separate assignments are independent. Rejecting one leaves earlier assignments queued.

Both output and mutations call `_stage_updates`. A working wrapper shares the stored bytes and has its own font lookup and copies of the widgets with hooks. A failure while preparing scripts, resolving fonts, applying hooks or reading back properties discards the batch on the live widgets. Seekable script streams keep their positions. For a nonseekable script, the queue keeps a reader over the text already read.

For a new operation that changes the wrapper, validate the arguments first. Enter `_restore_on_failure()` before changing state. Read the starting PDF from `self._stream`, where `_adopt_updates` has already applied the staged edits. Call `self._read()` to apply hooks the operation itself queues, as `bulk_create_fields` does for the fonts of new fields. Keep serialization, widget rebuilding and final checks inside the block. Use `defer=True` only if the operation can remove a dropdown or replace a cleared selection that still inherits a value. The context saves the wrapper's attributes, shallow copies of its dictionaries and lists, and each widget's state. Copy any additional nested state before modifying it.

Title, opening script, version, grid, annotation, drawing, font embedding, field creation, removal and rename commits all use this boundary. A failure after staging restores the previous PDF, version, font registrations, pending renames and widget states. Test that the original references and queues survive the failure, then retry and reopen the PDF. After success, a key that still identifies the same field keeps its widget. For a removed, renamed or reassigned key, look up the surviving field again.

The `title`, `on_open_javascript` and `pages` getters use `_staged_read` to apply queued changes only if the getter succeeds. A subclass builds all pages inside that boundary. The base class returns a lazy list, so an error building a page later leaves the successful read intact.

`read()` and `write()` use `_staged_output` to keep `_staged_read` open until output succeeds. A failure after staging leaves the batch available for retry. After output succeeds, the wrapper adopts the staged PDF and updates the same widget objects in place if the stored bytes and participating widgets are still unchanged. A subclass or destination can edit the wrapper after reading the bytes. Those edits take precedence over the staged copy. If the edits only added to the queue, the next read applies the whole queue in order. Appearance generation, output encryption and header changes belong only to the returned or written bytes.

When the queue contains only font, font size or font color changes, `fill()` can apply the hooks and field values to one working writer. It reads changed fonts directly from that writer before applying values. A hook or font read-back failure discards the queue. A later fill or serialization failure restores the pre-fill values and queued styles on the same widgets. A successful fill commits both changes, so a later destination failure only requires retrying the write. Other hooks and string values for dropdowns keep the separate steps because applying a dropdown string can queue new choices.

After the hooks run, `_reusable_output` checks the wrapper's last unencrypted output. Assigning `_stream` drops it. The settings include the recorded and baseline versions, appearance options and fonts awaiting metrics. Include any new input to `_output` in this check. Copies and pickles omit the result. A staged wrapper passes its result to the live wrapper only when the edits commit. Encrypted output always goes through `_output` to preserve fresh encryption and the original-template shortcut.

For another output destination, use `_read_for_write()` to call the public `read()` method so subclass overrides apply. It keeps the staged output open on an `ExitStack` until the destination accepts the bytes. Keep every fallible step, including checking the write result, inside that block. Let exceptions propagate so the block skips publication. If a step changes additional state, isolate it on the working wrapper and publish it on success. Test failures before and after the hooks, check retained widget references and the stored PDF, then retry and reopen the result.

## Backend adapters

Keep decisions about fields, page selection and rollback in the operation that owns them. Put changes for a particular engine in its adapter and exercise them through the affected operation.

* `lib/reportlab_drawing.py` takes page dimensions and drawing instructions or field parameters. It owns the canvas, image decoding, colors and AcroForm defaults. It returns one page as bytes. Group instructions by page before calling it. Use `field_page` with no fields for an empty page. Keep font lookup, measurement and registration in `lib/reportlab_fonts.py`.
* `lib/pypdf_adapter.py` opens readers, clones inputs, resolves entries, compares stored content and writes bytes. Use `field_writer` when the source can close as soon as cloning finishes. Use the public `root_object` for the catalog and `add_object` for a new object owned by the destination writer. For cross-document references follow the [copying rules](#copying-between-documents). Keep overlay merging and grid parsing limits in `lib/pypdf_drawing.py`. Keep pypdf's encryption internals in `lib/encryption.py`.
* `lib/pikepdf_adapter.py` opens and saves qpdf documents, decrypts input and [generates appearances](#generated-appearances). Keep every object inside its document's context. Save before leaving it and return bytes. The resource adapters in `lib/pikepdf_fonts.py` and `lib/resource_names.py` handle names that pypdf would rewrite.

Catch only known backend errors at the operation that can classify them. Include lazy parsing inside `reading_pdf` when loading a form or inspecting its widgets. Preserve the original type with `errors.translate` and raise from the original exception. Keep a save failure classified as `OutputError` when it crosses a read boundary. Test both catch paths, the cause, retry behavior and the CLI diagnostic. Run the same contracts with the [lowest dependency versions](dev_test.md#lowest-dependency-versions) and current versions. Reopen output to check references, appearance states and encryption.

### Generated appearances

With `generate_appearance_streams=True`, filling and widget hooks empty the old value of a text field or dropdown with `patterns.clear_variable_text`, or remove the appearance when that isn't possible. `appearance_streams_handler` in `lib/egress.py` then reads the text each of these widgets shows and passes it to `generate_appearances` in `lib/pikepdf_adapter.py` by page and annotation index. A widget is drawn only when its appearance is missing or shows other text. The text of a field with a format or keystroke action isn't known, so the appearance it has is kept.

Password fields are an exception. When a password field changes, `clear_variable_text` removes its appearance. In `lib/egress.py`, `_get_shown_texts` skips password fields before either PyPDFForm or qpdf can draw them. This keeps an untouched mask even when it differs from the stored value.

* `lib/variable_text.py` lays out multiline text and text outside WinAnsi. For the latter, `lib/unicode_font.py` reads a full TrueType file from the form’s WinAnsi resource, including after a merge or reopen. The appearance uses a composite font with a two-byte code for each character or contextual variant. Its `/ToUnicode` map lets the generator detect a changed value. When replacing or clearing text, drop unused generated fonts so their maps cannot disclose the old text. qpdf draws the fields that `_draw_text` declines.
* `lib/thai.py` groups Thai marks and `ำ` with their base for wrapping. It selects Noto Sans Thai variants to raise marks over upper vowels or before `ำ` (`.small`), clear the tall strokes of `ป`, `ฝ` and `ฟ` (`.narrow`), remove the foot of `ญ` and `ฐ` above lower vowels (`.less`) and shorten `ฬ` below upper marks (`.short`). Use the same glyphs for measuring and drawing. If the font lacks a variant, both use the original character.
* `generate_appearances` returns the positions of the widgets qpdf drew. `lib/egress.py` removes the appearances among them that qpdf can't draw correctly, so PDF viewers draw those fields. The ones PyPDFForm drew skip this check, so `_draw_text` must decline whatever it can't draw.
* `lib/content_section.py` replaces the value in a stream's bytes, which keeps the border and background as written. It also writes the operations that reset the text state and fill color they leave set. To check the font qpdf used, `font_operations` follows the stream from the start through the first `Tj` in the variable text section. A font set before the section can still apply there. `lib/egress.py` follows `q` and `Q` and resolves fonts set by `Tf` or `gs`. A missing `Tj` leaves the field to the viewer. Check the encoding separately because qpdf encodes the text using the last `Tf` in the section, or ASCII without one. When adding a text state operator, add its reset too.
* Widgets can share an appearance dictionary, its states, a stream and its resources. Copy each one before changing it.

Test filled and untouched fields, and check that reading the output again keeps what was drawn.

## Custom fonts

The wrapper keeps each pair of alias and TrueType bytes once for drawing and replay, ordered by when it was last registered. Registering a pair again moves it to the end and keeps the bytes stored first. The last registration of an alias selects the font, and drawing parses only that font. Replay registers every pair, so a page or merged PDF can switch back to an earlier font without embedding it again. Fields use the PDF's AcroForm resource names. Add metrics to the existing resource so generated appearances can refer to the same font. Reopening the bytes preserves the resources but loses the wrapper's aliases.

Use `temporary_font_registration` in `lib/reportlab_fonts.py` around drawing and the temporary drawings used for font metrics. Keep direct access to ReportLab's `_fonts` registry and validation of drawing font names in that module. A context owns each entry it inserts, including earlier entries for a repeated alias. On success or failure it removes only entries that still point to its own objects. Keep the temporary names inside the context. Test registry changes with nested contexts, collisions and failures in `tests/behavior/test_font.py`. Callers must [serialize operations with custom fonts](font.md#register-fonts) across threads.

When merging a drawing that embeds a custom font, `_reuse_page_fonts` in `lib/pypdf_drawing.py` checks the names pypdf will try on that page. Give the incoming font a matching destination reference before calling `merge_page` so pypdf can reuse the name and update the drawing's text operators. Check `/BaseFont` first to skip hashing unrelated font files on every page that shares them. ReportLab can give different subsets the same name. When the names match, use `pypdf_adapter.get_content_digest` to compare fonts, as `_copy_form_fonts` does when merging forms. It follows references inside arrays and compares streams by their stored bytes. Keep the full AcroForm font separate from these drawing subsets. When changing the matching rules, check resource counts and extract the text after reopening.

## Field graph

`PdfWrapper._field_graph` builds a read-only view of the wrapper's stored PDF on first access. It sees the decrypted PDF after inline fields have been matched to their copies. It leaves queued edits alone. Assigning a stream discards the cached graph. Each wrapper owns its own graph, even when two wrappers opened the same bytes. Inspection builds `PdfWrapper.widgets` from a temporary graph of the bytes being inspected, including when reading back staged edits. It closes the reader after building the widget prototypes. Wrappers copy the prototypes, which the cache can reuse for the same bytes and naming mode. Opening a wrapper leaves `_field_graph` lazy even with caching disabled.

Fill, removal and merge discover the graph of the writer they edit. Fill and output close the source reader once the writer owns the cloned objects. Extraction reads links from the unchanged source reader. Each output has its own working copies.

### Invariants

* `FieldGraph.discover` normally starts with both the catalog's `/Fields` and every page's widget annotations. When copying pages, start at the selected annotations so unrelated pages can stay unread. Resolve named actions against the complete source graph. Follow `/Kids` and `/Parent` independently. A link may have no reverse link. A cycle ends discovery along a path when it reaches a known object.
* Each resolved dictionary has one node, including inline dictionaries, catalog-only fields and unsupported types. The graph keeps the dictionaries alive and indexes them by Python identity. Use these identities only within that graph. Reopening or copying a PDF creates new identities. Treat a reader's objects as read-only. A writer can change values and names in place. Keys are read from the current dictionaries, while parent, child and page links describe the revision at discovery. Resolve matches before changing links and discover a fresh graph to inspect the result.
* `roots` preserves catalog order. `widgets` has one occurrence per page entry, with a one-based page number and a zero-based index in the entire `/Annots` array. The widget holds the rectangle, appearance and state. The field is its parent when the widget is unnamed and has a parent, otherwise the widget itself. Two occurrences can share a field. Equal names alone never establish that relationship.
* Read keys from the original node before copying an annotation so that a parent cycle stops at the original object. A short key can be `None`. The middleware view counts only supported widgets in each page's positions. The last supported widget for a key determines its type and properties. Radio options with that key form one group, even across intervening widgets of another type. The group keeps its first option's position.
* Resolve inherited entries on demand with `graph.inherited(node, key)`. The source supplies the value and can be an ancestor or, for `/DA` and `/Q`, the AcroForm. The target identifies where an edit would go without changing a shared default. A cycle can prevent resolution while still allowing inspection of the links.
* Inspection and edits ignore `/Q` when its source is the AcroForm. In that case `widget.alignment` reads as `None`, meaning the form default applies. Appearance generation uses that default. An explicit `/Q` on the widget or an ancestor field supplies the public alignment.
* Fill visits every occurrence and groups radio options by key. It writes a value only to an occurrence that `get_widget_type` reads as the type of the key's widget, as widget hooks do, so fields of another type and unsupported widgets keep theirs. `readonly=True` still reaches every occurrence of the key. When preserving an existing selection, it updates only options of the same field. Drawn images and signatures are detached after all values have been applied. A replacement field keeps the consumed widget's name, surviving children and position among siblings. It retains `/Parent` unless that link would recreate a cycle. Register inline children with the writer so they remain reachable even without a page annotation.
* Removal matches terminal catalog fields and page widgets before it follows ancestry. A parent cycle in a match rejects the operation before detachment. Merge uses graph identities to rename fields and keeps action targets in sync. Extraction resolves named targets against the original catalog, even after pruning the destination's children.

### Copying between documents

Use one `SourceCopies` and one `ClonePlan` per source and destination pair. Allocate destination pages before cloning references to them. Guard each object through the same plan before copying it so page links, shared resources, annotations and fields agree on their destinations. Keep the original reader unchanged. Use the plan's full source graph for named actions and calculation targets, since the selected annotations alone can omit their fields.

Destinations follow the same rules whether they are explicit or named. A destination never keeps its source name, because no plan copies the source catalog's `/Dests` or `/Names`. Before the guard checks a link's `/Dest` or a GoTo action's `/D`, the plan replaces a name with the destination it names. A name without a destination stays as it is. `NamedDestinations` reads the names only when a link or action uses one. It looks up strings in the name tree by their original bytes, because pypdf decodes different strings, such as `(target)` and its UTF-16 form, to the same text. Share one instance between the plans of a reader, as `PageSplitter` does.

Read the `/S` of an action and the `/Subtype` of an annotation through references wherever the plan decides what to do with an object. Use `get_entry` to compare them, or `get_name` to look up a name. Otherwise one check could see an indirect `/GoTo` that another misses, and the link would be selected by one rule and rewritten by another. Link selection, name replacement and GoTo removal share the GoTo action check in `ClonePlan._get_destination_key`. Name replacement also uses it to find a link's `/Dest`.

Only a whole-input merge appends catalog roots and calculation order. Pass the original one-based input number to the plan, including empty inputs in the count. Passing `page_number=None` to `ClonePlan.guard` disables pruning of field `/Kids`. Use it only for catalog checks when merging every page of an input. For a partial copy, pass the source page number so the plan prunes excluded children before checking references. Follow the [preservation matrix](#preservation-matrix) when adding a structure to any copy path.

#### Preservation matrix

A one-input merge makes an independent copy. A slice of several pages combines separately extracted pages. Even when the slice contains every page, it leaves out document-level information that extraction omitted.

| PDF content | Whole document copy | Extract one page | Slice of several pages | Create fields | Merge several documents |
| --- | --- | --- | --- | --- | --- |
| Metadata | Kept | Title only | Title of first page | Kept | Title of first nonempty input |
| Fields | Kept | Page widgets and their field trees, pruned of excluded widgets | Extracted fields with [slice naming](utils.md#how-fields-are-renamed) | Existing fields plus new widgets | All field trees with [merge naming](utils.md#how-fields-are-renamed) |
| Form defaults | Kept | Copy the default appearance to fields that use it. Omit form alignment | As for extraction | Existing defaults kept | Copy the default appearance to fields that use it. Omit form alignment |
| Calculation order (`/CO`) | Kept | Omitted | Omitted | Existing order kept | References remapped to merged fields in input order |
| Annotations and links | Kept | Resolve named destinations, remap page references and omit links to excluded pages | As for extraction, even between selected pages | Keep existing annotations and attach new widgets to their pages | Resolve named destinations and remap references to destination pages. Reject extra references to the source page tree or indirect AcroForm |
| Actions | Kept | Omit document actions and jumps to excluded pages. Reject other references to excluded pages or fields | As for extraction, with renamed field targets | Existing actions kept | Omit document actions and update named form targets. Leave JavaScript unchanged |
| Fonts and shared resources | Kept | Keep page resources, used form fonts and registered fonts | Combine extracted resources | Keep existing resources and add those needed by new fields | Keep page resources and form fonts, renaming conflicting fonts |
| Encryption | Kept | Source settings | First encrypted input | Kept | First encrypted input |
| Version and extensions | Kept | Source version and extensions | As for merge | Keep extensions and raise version for new features as needed | Newest version and combined extensions, keeping the highest level for each pre-2.0 extension |

When combining documents, merge skips null and missing objects in the field list and calculation order. It also skips calculation references to fields that have left the form. A list of the wrong type or a live entry of the wrong type, such as a page in the calculation order, raises [`UnsupportedFeatureError`](basic.md#handle-errors).

Private entries on copied fields travel with those fields. Extraction and multi-input merge build new catalogs and omit unrelated catalog entries. References to an original catalog on a page or annotation point to the new catalog. If a page or another copied object links directly to the old page tree or indirect AcroForm, merge raises `UnsupportedFeatureError`. Copying either could bring back the source pages or a second field tree. The error gives the input number, counting from one, and the path to the reference.

### Adding a field type

Leave discovery independent of the supported types. Teach `patterns.get_widget_type` how to recognize the type, add its middleware and populate its properties in `template.py`. Define which entries it inherits and which belong to individual widgets. Test repeated widgets of one field and separate fields with equal keys. Check the catalog and page annotations independently after edits, including unrelated fields that lack middleware. Run the [corpus and operation sequence checks](dev_test.md#corpus).

## Checking types

PyPDFForm uses annotations for internal checks. The installed package has no `py.typed` marker and makes no typing guarantee to callers.

`make linting` runs `pyright .`, which includes [these examples](https://github.com/chinapandaman/PyPDFForm/blob/master/scripts/check_types.py). Use `pyright scripts/check_types.py` for a focused check. Each invalid example names the diagnostic Pyright must report. With `reportUnnecessaryTypeIgnoreComment` enabled, the check fails if Pyright starts accepting one. Keep a valid example alongside it.

For example, a dropdown accepts `("Two", "2")` as a display and export pair. A third item is an error. A field update needs the resolved annotation dictionary. A name or an indirect reference won't do.

For a radio group, `prepare_property` returns one position per option for the widget and a `PropertyUpdate` with one number for the hook. Pyright checks the returned pair and calls to `property_update` with known argument types. The widget rules still validate dynamically assigned values at runtime, and the writer looks up hooks by name.

Pyright checks operators and general type issues across the project. The execution environment for `PyPDFForm/lib` in `pyproject.toml` also enables `reportArgumentType`, `reportIndexIssue` and `reportAttributeAccessIssue` for every library module. Run `pyright PyPDFForm/lib scripts/check_types.py` to check the library and the examples together. Argument types still need work in the CLI, scripts and tests. Only tests still index nested dictionaries and arrays that pypdf types as `PdfObject`.

Use `Mapping[str, PdfObject]` for lookups that also work on plain copies of annotation dictionaries, such as reading a short widget key. Use `DictionaryObject` when a field operation depends on the original object's identity or writes to it. Narrow backend values before indexing them. Where a backend returns a generic object for a known entry, keep the cast close to the lookup. For example, pypdf resolves the form's font dictionary through `/AcroForm`, `/DR` and `/Font`, but types each entry as `PdfObject`.

Narrow a widget with `isinstance` before using a property that only some types provide. For example, both `Text` and `Dropdown` have `font`, but only `Dropdown` has `choices`. The widget rules still check values that depend on the PDF, such as whether a dropdown index exists or two options match the same string.

Attribute checks remain off by default outside the library. Tests often know the type of a widget from the fixture. The CLI writes a slice of `pages`, which is annotated as a sequence even though slicing a `PdfArray` merges its pages.

Two library accesses need local exceptions to `reportAttributeAccessIssue`. ReportLab's type declarations omit its private `_fonts` registry. The pypdf writer declares a concrete encryption class, but PyPDFForm supplies a wrapper with the `encrypt_object` method the writer calls.

In `PdfArray.merge`, the calls to `PdfWrapper._from_merged` and `PdfWrapper._copy` have exceptions to `reportPrivateUsage` so merging can preserve wrapper state without exposing those methods publicly. Pyright knows that `first` is a `PdfWrapper` because the method uses a typed sequence for integer indexing after validating every item. Iterating over the untyped list still gives Pyright an unknown item type, so it doesn't check private accesses through those items.
