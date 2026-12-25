# Internals

This page describes PyPDFForm's internal design. Follow it when your change affects one of these areas.

## Queued properties and output

The wrapper owns the committed PDF bytes. Widgets show assigned properties at once and queue the hooks that apply them. Output and operations that change the wrapper call `_stage_updates`, which applies the queue to copies of the widgets on a working wrapper that shares the stored bytes. If preparing scripts, resolving fonts, applying hooks or reading back properties fails, the batch is discarded on the live widgets. Separate assignments are independent, so rejecting one leaves earlier assignments queued.

### Adding an operation that changes the wrapper

1. Validate the arguments first.
2. Enter `_restore_on_failure()` before changing state. It saves the wrapper's attributes, shallow copies of its dictionaries and lists, and each widget's state. Copy any other nested state before changing it.
3. Read the starting PDF from `self._stream`, which already has the staged edits. Call `self._read()` to apply hooks the operation itself queues, as `bulk_create_fields` does for the fonts of new fields.
4. Keep serialization, widget rebuilding and final checks inside the block.
5. Use `defer=True` only if the operation can remove a dropdown or replace a cleared selection that still inherits a value.
6. After success, keep the widget of each key that still identifies the same field. Callers look up removed, renamed or reassigned keys again.

A failure after staging restores the previous PDF, version, font registrations, pending renames and widget states. Test that the original references and queues survive a failure, then retry and reopen the PDF.

### Reading and writing

* Getters that read the PDF, such as `title`, `on_open_javascript` and `pages`, use `_staged_read`, so queued changes apply only if the getter succeeds.
* `read()` and `write()` use `_staged_output`. A failure after staging leaves the batch queued for retry. Success adopts the staged PDF and updates the same widget objects, as long as the stored bytes and those widgets haven't changed since. Edits that a subclass or destination made after reading the bytes take precedence. If they only added to the queue, the next read applies the whole queue in order.
* Appearance generation, output encryption and header changes belong only to the returned or written bytes, not to the wrapper.
* `_reusable_output` reuses the wrapper's last unencrypted output. Include any new input to `_output` in its check. Encrypted output always goes through `_output`, to keep fresh encryption and the original-template shortcut.
* `fill()` applies hooks and values in one working writer only when every queued hook is in `DEFAULT_APPEARANCE_HOOKS`: font, font size or font color. Other hooks, and string values for dropdowns, keep separate steps, because applying a dropdown string can queue new choices. A successful fill commits both, so a later destination failure only needs the write retried.

### Adding an output destination

Use `_read_for_write()`. It calls the public `read()`, so subclass overrides apply, and keeps the staged output open until the destination accepts the bytes. Keep every fallible step, including checking the write result, inside that block, and let exceptions propagate so nothing is published. If a step changes other state, change it on the working wrapper and publish it on success. Test failures before and after the hooks, check retained widget references and the stored PDF, then retry and reopen the result.

## Backend adapters

Keep decisions about fields, page selection and rollback in the operation that owns them. Put changes for a particular engine in its adapter and exercise them through the affected operation.

* `lib/reportlab_drawing.py` takes page dimensions and drawing instructions or field parameters, and returns one page as bytes. It owns the canvas, image decoding, colors and AcroForm defaults. Group instructions by page before calling it, and use `field_page` with no fields for an empty page. Font lookup, measurement and registration belong in `lib/reportlab_fonts.py`.
* `lib/pypdf_adapter.py` opens readers, clones inputs, resolves entries, compares stored content and writes bytes. Use `field_writer` when the source can close as soon as cloning finishes. Use the public `root_object` for the catalog and `add_object` for a new object owned by the destination writer. For references between documents, follow the [copying rules](#copying-between-documents). Overlay merging and grid parsing limits belong in `lib/pypdf_drawing.py`, and pypdf's encryption internals in `lib/encryption.py`.
* `lib/pikepdf_adapter.py` opens and saves qpdf documents, decrypts input and [generates appearances](#generated-appearances). Keep every object inside its document's context, save before leaving it and return bytes. `lib/pikepdf_fonts.py` and `lib/resource_names.py` handle resource names that pypdf would rewrite.

### Backend errors

* Catch only known backend errors, at the operation that can classify them.
* Include lazy parsing inside `reading_pdf` when loading a form or inspecting its widgets.
* Preserve the original type with `errors.translate`, and raise from the original exception.
* Keep a save failure classified as `OutputError` when it crosses a read boundary.

Test both catch paths, the cause, retry behavior and the CLI diagnostic, with the [lowest dependency versions](dev_test.md#lowest-dependency-versions) and the current ones. Reopen output to check references, appearance states and encryption.

### Generated appearances

Filling and widget hooks empty a changed field's old value with `patterns.clear_variable_text`. With `generate_appearance_streams=True`, `appearance_streams_handler` in `lib/egress.py` then reads the text each text field and dropdown shows, and `generate_appearances` in `lib/pikepdf_adapter.py` redraws those whose appearance is missing or shows other text. `_draw_text` draws multiline text and text outside WinAnsi, and qpdf draws the rest. Finally, `_remove_unsupported_appearances` removes the appearances qpdf got wrong, so viewers draw those fields.

* `lib/variable_text.py` lays out the text that `_draw_text` draws. For text outside WinAnsi, `lib/unicode_font.py` reads the full TrueType file of a registered font from the form's resources, and `lib/thai.py` picks Thai line breaks and glyph variants.
* `lib/content_section.py` replaces the value in an existing appearance stream, which keeps its border and background.

Follow these rules when changing them:

* `_draw_text` must decline anything it can't draw correctly, because only qpdf's appearances are checked afterwards.
* Measure text with the same glyph variants you draw. When the font lacks a variant, use the original character for both.
* Get glyph names, the standard encoding and Unicode scripts from `lib/unicode_tables.py`. It imports fontTools' tables on first use, so importing PyPDFForm doesn't load them.
* When you add a text state operator to `content_section.py`, add its reset too.
* Widgets can share an appearance dictionary, its states, a stream and its resources. Copy each one before changing it.

Test filled and untouched fields, and check that reading the output again keeps what was drawn.

## Custom fonts

The wrapper keeps each pair of alias and TrueType bytes once, ordered by when it was last registered. The last registration of an alias selects the font, and drawing parses only that font. Replay registers every pair, so a page or merged PDF can switch back to an earlier font without embedding it again. Fields use the PDF's AcroForm resource names. Reopening the bytes keeps those resources but loses the wrapper's aliases.

* Add metrics to the existing AcroForm resource, so generated appearances can refer to the same font.
* Wrap drawing, and the temporary drawings used for font metrics, in `temporary_font_registration` from `lib/reportlab_fonts.py`. Keep direct access to ReportLab's `_fonts` registry and validation of drawing font names in that module. Use the temporary names it yields only inside the context, since their registry entries disappear when it exits. Test registry changes with nested contexts, collisions and failures in `tests/behavior/test_font.py`.
* ReportLab's registry belongs to the process, so callers must [serialize operations with custom fonts](font.md#register-fonts) across threads.
* When merging a drawing that embeds a custom font, `_reuse_page_fonts` in `lib/pypdf_drawing.py` gives the incoming font a matching destination reference before `merge_page`, so pypdf reuses the name and rewrites the drawing's text operators. ReportLab can give different subsets the same name, so compare fonts with `pypdf_adapter.get_content_digest`, as `_copy_form_fonts` does when merging forms. Check `/BaseFont` first, to avoid hashing unrelated font files on every page that shares them. Keep the full AcroForm font separate from these drawing subsets.

When changing the font matching rules, check resource counts and extract the text after reopening.

## Field graph

`FieldGraph` in `lib/field_graph.py` links the fields and widgets of one PDF. `PdfWrapper._field_graph` is a read-only view of the stored, decrypted PDF, built on first access after inline fields have been matched to their copies. Opening a wrapper doesn't build it, even with caching disabled. It doesn't see queued edits, assigning a stream discards it, and each wrapper owns its own, even when two wrappers opened the same bytes. Inspection builds `PdfWrapper.widgets` from a temporary graph of the bytes it inspects, including when reading back staged edits.

Fill, removal and merge discover the graph of the writer they edit. Fill and output close the source reader once the writer owns the cloned objects. Extraction reads links from the unchanged source reader. Each output has its own working copies.

### Invariants

* **Discovery.** `FieldGraph.discover` normally starts from both the catalog's `/Fields` and every page's widget annotations. When copying pages, start from the selected annotations so unrelated pages can stay unread, and resolve named actions against the complete source graph. Follow `/Kids` and `/Parent` independently, since a link may have no reverse link. A cycle ends discovery along a path when it reaches a known object.
* **Identity.** Each resolved dictionary has one node, including inline dictionaries, catalog-only fields and unsupported types. The graph keeps the dictionaries alive and indexes them by Python identity. Use these identities only within that graph, since reopening or copying a PDF creates new ones.
* **Revisions.** Treat a reader's objects as read-only. A writer can change values and names in place. Keys are read from the current dictionaries, while parent, child and page links describe the PDF at discovery. Resolve matches before changing links, and discover a fresh graph to inspect the result.
* **Occurrences.** `roots` keeps catalog order. `widgets` has one occurrence per page entry, with a one-based page number and a zero-based index in the page's whole `/Annots` array. The widget holds the rectangle, appearance and state. The field is the widget's parent when the widget is unnamed and has a parent, and otherwise the widget itself. Two occurrences can share a field, but equal names alone never establish that.
* **Keys.** Read keys from the original node before copying an annotation, so a parent cycle stops at the original object. A short key can be `None`. The middleware view counts only supported widgets in each page's positions. The last supported widget for a key determines its type and properties. Radio options with that key form one group, even with widgets of another type between them, and the group keeps its first option's position.
* **Inheritance.** Resolve inherited entries on demand with `graph.inherited(node, key)`. The source supplies the value and can be an ancestor or, for `/DA` and `/Q`, the AcroForm. The target is where an edit would go without changing a shared default. A cycle can prevent resolution while still allowing inspection of the links.
* **Alignment.** Inspection and edits ignore `/Q` when its source is the AcroForm, so `widget.alignment` reads `None` and the form default applies, as in appearance generation. Only an explicit `/Q` on the widget or an ancestor field supplies the public alignment.
* **Fill.** Fill visits every occurrence and groups radio options by key. Like widget hooks, it writes a value only to an occurrence that `get_widget_type` reads as the type of the key's widget, so fields of another type and unsupported widgets keep theirs. `readonly=True` still reaches every occurrence of the key. When preserving an existing selection, fill updates only options of the same field. An image field shows its image in each occurrence, and the occurrences of a key share one icon. Signatures and images with `draw_on_page` are drawn and detached after all values have been applied. Fill reads a key's image once, so a file object fills every occurrence. If the fill fails, each file object it read is moved back once the widgets are restored, and a pending one that can't be moved back is replaced by the bytes it gave, so the fill can be retried.
* **Replacement fields.** A replacement field keeps the consumed widget's name, surviving children and position among siblings. It keeps `/Parent` unless that link would recreate a cycle. Register inline children with the writer so they stay reachable without a page annotation.
* **Removal, merge and extraction.** Removal matches terminal catalog fields and page widgets before it follows ancestry. A parent cycle in a match rejects the operation before anything is detached. Merge uses graph identities to rename fields and keeps action targets in sync. Extraction resolves named targets against the original catalog, even after pruning the destination's children.

### Copying between documents

* Use one `SourceCopies` and one `ClonePlan` per source and destination pair, and keep the original reader unchanged.
* Allocate destination pages before cloning references to them.
* Guard each object through the same plan before copying it, so page links, shared resources, annotations and fields agree on their destinations.
* Use the plan's full source graph for named actions and calculation targets, since the selected annotations alone can omit their fields.
* Only a whole-input merge appends catalog roots and calculation order. Pass the plan the original one-based input number, counting empty inputs.
* Passing `page_number=None` to `ClonePlan.guard` turns off pruning of field `/Kids`. Use it only for catalog checks when merging every page of an input. For a partial copy, pass the source page number, so the plan prunes excluded children before checking references.
* When adding a structure to any copy path, follow the [preservation matrix](#preservation-matrix).

**Named destinations.** No plan copies the source catalog's `/Dests` or `/Names`, so a destination never keeps its source name, whether it is explicit or named. Before the guard checks a link's `/Dest` or a GoTo action's `/D`, the plan replaces a name with the destination it names. A name without a destination stays as it is. `NamedDestinations` reads the names only when a link or action uses one. It looks up strings in the name tree by their original bytes, because pypdf decodes different strings, such as `(target)` and its UTF-16 form, to the same text. Share one instance between the plans of a reader, as `PageSplitter` does.

**Indirect names.** Wherever the plan decides what to do with an object, read an action's `/S` and an annotation's `/Subtype` through references, with `get_entry` to compare them or `get_name` to look up a name. Otherwise one check could see an indirect `/GoTo` that another misses, and one rule would select a link that another rewrites. Link selection, name replacement and GoTo removal share the GoTo check in `ClonePlan._get_destination_key`. Name replacement also uses it to find a link's `/Dest`.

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

1. Leave discovery independent of the supported types.
2. Teach `patterns.get_widget_type` to recognize the type, add its middleware and populate its properties in `template.py`.
3. Define which entries it inherits and which belong to individual widgets.
4. Test repeated widgets of one field and separate fields with equal keys. After edits, check the catalog and page annotations independently, including unrelated fields that lack middleware.
5. Run the [corpus and operation sequence checks](dev_test.md#corpus).

## Checking types

PyPDFForm uses annotations for internal checks. The installed package has no `py.typed` marker and makes no typing guarantee to callers.

`make linting` runs `pyright .` with the settings in `pyproject.toml`, which are stricter for `PyPDFForm/lib`. It also checks [these examples](https://github.com/chinapandaman/PyPDFForm/blob/master/scripts/check_types.py) of internal types. Each invalid example names the diagnostic Pyright must report, and the check fails if Pyright stops reporting it. Keep a valid example next to each invalid one. Use `pyright scripts/check_types.py` for a focused check.

When typing PDF objects:

* Use `Mapping[str, PdfObject]` for lookups that also work on plain copies of annotation dictionaries. Use `DictionaryObject` when an operation writes to the object or depends on its identity.
* Narrow backend values before indexing them. Where a backend returns a generic object for a known entry, keep the cast next to the lookup.
