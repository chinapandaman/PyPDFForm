# Internals

This page describes PyPDFForm's internal design. Follow it when your change affects one of these areas. The [Code Standard](dev_code.md) describes where code goes and how it is written.

## Queued properties and output

The wrapper owns the committed PDF bytes. Widgets show assigned properties at once and queue the hooks that apply them. Output and operations that change the wrapper call `_stage_updates`, which applies the queue to copies of the widgets on a working wrapper that shares the stored bytes. If preparing scripts, resolving fonts, applying hooks or reading back properties fails, the batch is discarded on the live widgets. Separate assignments are independent, so rejecting one leaves earlier assignments queued.

### Adding an operation that changes the wrapper

1. Call `self._check_unsigned(action)` first, before checking the arguments, so a [signed PDF](#signed-pdfs) rejects every call.
2. Validate the arguments next.
3. Enter `_restore_on_failure()` before changing state. It saves the wrapper's attributes, shallow copies of its dictionaries and lists, and each widget's state. Copy any other nested state before changing it. It restores them for any exception, including `KeyboardInterrupt`, so cleanup of your own that puts state back, such as moving file objects back, should catch `BaseException` and re-raise. The staging handlers in `_lib/wrapper/staging.py` catch only `Exception` on purpose. They discard the queued updates of a hook that fails, since a retry would fail again. Staging applies hooks to copies, so an interruption leaves the updates queued and the PDF unchanged for a retry.
4. Read the starting PDF from `self._stream`, which already has the staged edits. Call `self._read()` to apply hooks the operation itself queues, as `bulk_create_fields` does for the fonts of new fields.
5. Keep serialization, widget rebuilding and final checks inside the block.
6. Use `defer=True` only if the operation can remove a dropdown or replace a cleared selection that still inherits a value.
7. After success, keep the widget of each key that still identifies the same field. Callers look up removed, renamed or reassigned keys again.

A failure after staging restores the previous PDF, version, font registrations, pending renames and widget states. Test that the original references and queues survive a failure, then retry and reopen the PDF.

### Reading and writing

* Getters that read the PDF, such as `title`, `on_open_javascript` and `pages`, use `_staged_read`, so queued changes apply only if the getter succeeds.
* `read()` and `write()` use `_staged_output`. A failure after staging leaves the batch queued for retry. Success adopts the staged PDF and updates the same widget objects, as long as the stored bytes and those widgets haven't changed since. Edits that a subclass or destination made after reading the bytes take precedence. If they only added to the queue, the next read applies the whole queue in order.
* Appearance generation, output encryption and header changes belong only to the returned or written bytes, not to the wrapper.
* `_reusable_output` reuses the wrapper's last unencrypted output. Include any new input to `_output` in its check. Encrypted output always goes through `_output`, to keep fresh encryption and the original-template shortcut.
* `fill()` applies hooks and values in one working writer only when every queued hook is in `DEFAULT_APPEARANCE_HOOKS`: font, font size or font color. Other hooks, and string values for dropdowns, keep separate steps, because applying a dropdown string can queue new choices. A successful fill commits both, so a later destination failure only needs the write retried.

### Adding an output destination

Use `_read_for_write()`. It calls the public `read()`, so subclass overrides apply, and keeps the staged output open until the destination accepts the bytes. Keep every fallible step, including checking the write result, inside that block, and let exceptions propagate so nothing is published. If a step changes other state, change it on the working wrapper and publish it on success. For a signed PDF, raise before publishing bytes from `read()` that differ from `_signed_pdf`, as `write()` does. Test failures before and after the hooks, check retained widget references and the stored PDF, then retry and reopen the result.

### Signed PDFs

A PDF is signed when a field holds a signature, as `find_signed_fields` finds them. `load_form` checks the decrypted PDF before it renames fonts or shares inline fields, and the wrapper keeps the bytes it was opened with in `_signed_pdf`. Copies and pickles keep them, unlike `_last_output`. `_staged_output` then gives those bytes, without staging, output processing or the output cache.

Nothing may change a signed PDF, whatever the arguments. These checks run before any change:

* Operations that change the wrapper call `_check_unsigned(action)`.
* `_init_helper` marks the widgets of a signed PDF with `IN_SIGNED_PDF`. They reject every property with a hook, and any value but `None`, in `Widget.check_unsigned`.
* Extracting pages and merging reject a signed input. `pages` still lists one item for each page.
* A CLI command that can run without calling one of these, such as `update field` without properties, calls `check_unsigned` once it opens the PDF.

They raise `SignedPdfError`, an `InvalidOperationError` that the CLI reports without naming an option.

## Backend adapters

The Code Standard describes what each [backend adapter](dev_code.md#backends) owns and how to handle [backend errors](dev_code.md#backend-errors).

### Generated appearances

Filling and widget hooks empty a changed field's old value with `clear_variable_text` in `_lib/pdf/fields/values.py`. With `generate_appearance_streams=True`, `appearance_streams_handler` in `_lib/appearance/streams.py` then reads the text each text field and dropdown shows, and its field's flags, and `generate_appearances` in `_lib/appearance/generation/fields.py` redraws those whose appearance is missing or shows other text. `draw_text` in `drawing.py` draws multiline text and text outside WinAnsi, and qpdf draws the rest. `fonts.py` reads the fonts an appearance names, and the characters their codes show. Finally, `_remove_unsupported_appearances` removes the appearances qpdf got wrong, so viewers draw those fields.

* `_lib/appearance/variable_text.py` lays out the text that `draw_text` draws. For text outside WinAnsi, `_lib/appearance/unicode_font.py` reads the full TrueType file of a registered font from the form's resources, with `_lib/backends/fonttools.py`, and `_lib/appearance/thai.py` picks Thai line breaks and glyph variants.
* `_lib/pdf/content_section.py` replaces the value in an existing appearance stream, which keeps its border and background.

Follow these rules when changing them:

* `draw_text` must decline anything it can't draw correctly, because only qpdf's appearances are checked afterwards.
* Read field flags with `get_field_flags` in `_lib/pdf/fields/types.py`, as `ShownText` passes them, not from qpdf's `AcroFormField`. qpdf reads a separate widget's own `/Ff` first, and PyPDFForm reads the field's, so `_draw` gives qpdf's field PyPDFForm's flags while qpdf draws, and then restores its own.
* Measure text with the same glyph variants you draw. When the font lacks a variant, use the original character for both.
* Read TrueType files, and get glyph names, the standard encoding and Unicode scripts, from `_lib/backends/fonttools.py`. It imports fontTools' tables on first use, so importing PyPDFForm doesn't load them.
* When you add a text state operator to `content_section.py`, add its reset too.
* Widgets can share an appearance dictionary, its states, a stream and its resources. Copy each one before changing it.

Test filled and untouched fields, and check that reading the output again keeps what was drawn.

### Signing a field

`sign_fields` in `_lib/operations/sign.py` signs empty signature fields, each in a revision of its own, and `sign_field` signs one. `PdfWrapper.fill` calls `sign_fields`, as [the next section](#signing-in-a-fill) describes. The checks are in `_lib/operations/sign_checks.py`. Keep the steps in this order:

1. Check the PDF as it is given, before a repair can hide encryption, XFA, `/Perms`, an earlier signature or a lock on a field. `check_document` checks the PDF once, then each field in order, and rejects two keys that name one field. `find_signed_fields` in `_lib/pdf/fields/signatures.py` finds signatures by the values of fields, never by `/SigFlags`. Then check that no viewer would draw a field the signatures don't cover, with `check_shown_by_viewers` in `_lib/pdf/fields/appearances.py`: the form doesn't set `/NeedAppearances`, and every text field and dropdown with a value has a normal appearance stream.
2. Load every digital ID before the first signature, each `DigitalSignature` once, though it signs several fields. Use one `ExitStack`, so every ID forgets its private key once the last field is signed or signing fails.
3. For the first field, list the fields with `sync_writer_fields`, in the writer that signs, then find the field again by its page, its index in `/Annots` and its full name. If it moved, or the form's `/Fields` and `/Kids` no longer lead to its widget once, raise an error.
4. Make every change before the PDF is written: the widget's appearance from `_lib/appearance/signature.py`, its flags, the field's `/V`, the form's `/SigFlags` and the header. The checks and the appearance share one text area, from `get_text_area`: inside the border that is painted, in the part of the widget that the page shows. `_check_entries` then compares the bytes of every entry of the field and widget, from `get_entry_bytes`, with what they were: only `/V`, `/AP`, the removed `/AS`, Locked in `/F` and, with `readonly`, ReadOnly in `/Ff` may change, so no lock, seed value or flag that step 1 didn't see is signed. `readonly` writes ReadOnly into the field's own `/Ff`, with the bits it has or inherits, which PyPDFForm, Poppler and PDFium read, and into a separate widget's that has flags of its own, which qpdf and MuPDF read first. It never writes to a field above, which other fields can share, so it doesn't use `update_field_readonly`, which writes to a widget's parent when the widget has no name.
5. Write and sign with `write_signed` in `_lib/backends/pypdf/byte_range.py`. Its placeholders record where pypdf writes the `/ByteRange` and the `/Contents` string, so never search the output for them. The signature covers every other byte, so nothing may change the result: no repair, encryption or header change.
6. Sign each other field in a revision appended to the bytes that the field before it gave, never to a PDF from elsewhere. `incremental_writer` in `_lib/backends/pypdf/adapter.py` opens them, and `check_appended` checks them again: the PDF's only signatures are those of the earlier fields, and the field is where step 1 found it and can still be signed. Don't list the fields again or repair anything. Make the changes of step 4 but `/SigFlags` and the header, which the first revision set, then check with `get_changed_objects` that only the field and its widget changed among the PDF's objects. `write_signed` then writes the revision with `write_increment`: the changed and new objects, a cross-reference table of just those objects and a trailer with the entries of the one before it, a new `/Size` and `/Prev`, and a new second file identifier (ISO 32000-1, 7.5.6 and 14.4). pypdf's own incremental write leaves `/Info` out of the trailer and gives its cross-reference stream no entry for itself, so it isn't used. Check that the earlier bytes are still the start of the result.

`DigitalId.signature_size` sets how much room the `/Contents` string has. A larger signature writes the PDF again with more room. It is never cut off. Each signature takes its own signing time, unless the caller gives one for all of them.

### Signing in a fill

A signature field signs unless its widget has `draw_on_page`, as `Signature.signs_digitally` says. An image field never signs. A fill signs its fields in the order of its data, as `sign_fields` does. `fill()` keeps these steps in order:

1. Before any change, `_prepare_fill` finds the digital IDs in the data, in one pass over its pairs, which rejects a signature field that a mapping such as a `MultiDict` gives twice, and checks the fields to sign with `check_signable`, which runs every check of `sign_fields` except the appearance check. That check needs the output with the other values. An object given as the PKCS#12 data of several fields is held in one `DigitalSignature`, so it is read once. The CLI runs the same checks with `check_fill` before it asks for a password. `_cli/repeated_keys.py` has already rejected a signature field that the fill data gives twice, or a key that its nested entry gives twice, as the data was parsed, since YAML, JSON and a mapping of options keep the last. It reads YAML merges as they are written, before PyYAML resolves them, which puts their keys first and, from 6.0.4, drops an alias merged again, so the order and the repeats don't depend on PyYAML's version. A repeated `<<` in a mapping that merges a signature field, or in the entry of one, is rejected, since 6.0.3 resolves every merge of a mapping and 6.0.4 and later only the last. Then the CLI reads each ID once and checks that the output path doesn't name the open file, a check that doesn't need the ID's name. It gives the fill the bytes it read, so a named pipe works, even one whose name is removed while it is read.
2. Inside `_restore_on_failure`, fill and draw the other fields. The fill operation's `signing` argument keeps `readonly` off the fields to sign, so `sign_fields` can still check that each one is writable, and then sets the flag on each one as it signs it. Then run `check_cleared_selections` before signing, since signing ends the batch.
3. `_sign` signs the bytes `_output()` gives, so generated appearance streams and the version are in what the first signature covers. It adopts the result, with every signature, as `_signed_pdf`, as [opening a signed PDF](#signed-pdfs) does, and rebuilds the widgets with `_init_helper`. If any field fails, nothing is adopted, and `_restore_on_failure` puts back the wrapper and its queued changes. Only the final PDF leaves `sign_fields`, so no revision with some of the signatures is kept or written.

`DigitalSignature.load` reads the ID once for each call. `rewinding()` moves a file object back on failure, and marks a `DigitalSignature` whose source can't be moved back as consumed, so a retry raises an error that asks for the ID again. The fill enters it once for each `DigitalSignature`. An `AppearancesNeededError` from step 3 ends with the Python fix, `GENERATE_APPEARANCES`, which the CLI's `library_errors` replaces with its option. When the wrapper already generates appearance streams, the message says that the generator can't draw them instead.

## Custom fonts

The wrapper keeps each pair of alias and TrueType bytes once, ordered by when it was last registered. The last registration of an alias selects the font, and drawing parses only that font. Replay registers every pair, so a page or merged PDF can switch back to an earlier font without embedding it again. Fields use the PDF's AcroForm resource names. Reopening the bytes keeps those resources but loses the wrapper's aliases.

* Add metrics to the existing AcroForm resource, so generated appearances can refer to the same font.
* Wrap drawing, and the temporary drawings used for font metrics, in `temporary_font_registration` from `_lib/backends/reportlab/fonts.py`. Keep direct access to ReportLab's `_fonts` registry and validation of drawing font names in that module. Use the temporary names it yields only inside the context, since their registry entries disappear when it exits. Test registry changes with nested contexts, collisions and failures in `tests/behavior/test_font.py`.
* ReportLab's registry belongs to the process, so callers must [serialize operations with custom fonts](font.md#register-fonts) across threads.
* When merging a drawing that embeds a custom font, `_reuse_page_fonts` in `_lib/backends/pypdf/drawing.py` gives the incoming font a matching destination reference before `merge_page`, so pypdf reuses the name and rewrites the drawing's text operators. ReportLab can give different subsets the same name, so compare fonts with `get_content_digest` in `_lib/backends/pypdf/adapter.py`, as `copy_form_fonts` in `_lib/pdf/copying/documents.py` does when merging forms. Check `/BaseFont` first, to avoid hashing unrelated font files on every page that shares them. Keep the full AcroForm font separate from these drawing subsets.

When changing the font matching rules, check resource counts and extract the text after reopening.

## Field graph

`FieldGraph` in `_lib/pdf/fields/graph.py` links the fields and widgets of one PDF. `PdfWrapper._field_graph` is a read-only view of the stored, decrypted PDF, built on first access after inline fields have been matched to their copies. Opening a wrapper doesn't build it, even with caching disabled. It doesn't see queued edits, assigning a stream discards it, and each wrapper owns its own, even when two wrappers opened the same bytes. Inspection builds `PdfWrapper.widgets` from a temporary graph of the bytes it inspects, including when reading back staged edits.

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

**Indirect names.** Wherever the plan decides what to do with an object, read an action's `/S` and an annotation's `/Subtype` through references, with `get_entry` to compare them or `get_name` to look up a name. Otherwise one check could see an indirect `/GoTo` that another misses, and one rule would select a link that another rewrites. Link selection, name replacement and GoTo removal share the GoTo check in `get_destination_key`, in `_lib/pdf/copying/selection.py`. Name replacement also uses it to find a link's `/Dest`.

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
2. Teach `get_widget_type` in `_lib/pdf/fields/types.py` to recognize the type, add its middleware and populate its properties in `_lib/operations/inspect.py`.
3. Define which entries it inherits and which belong to individual widgets.
4. Test repeated widgets of one field and separate fields with equal keys. After edits, check the catalog and page annotations independently, including unrelated fields that lack middleware.
5. Run the [corpus and operation sequence checks](dev_test.md#corpus).

## Checking types

The Code Standard describes how PyPDFForm [checks types](dev_code.md#checking-types).
