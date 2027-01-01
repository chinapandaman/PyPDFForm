# Digitally sign signature fields by default and keep page drawing per field

**December 26, 2026 · Proposed against `de2a6c2c` · Completed January 1, 2027**

All [eight steps](#work-in-order) are complete.

**Milestone 1 (A–F)** ended on December 30, 2026, with [PR #2421](https://github.com/chinapandaman/PyPDFForm/pull/2421). [PR #2412](https://github.com/chinapandaman/PyPDFForm/pull/2412) made PyPDFForm preserve signed PDFs byte for byte and reject further edits. [PR #2413](https://github.com/chinapandaman/PyPDFForm/pull/2413) made [signing with a digital ID](../docs/fill.md#sign-with-a-digital-id) the default for signature fields in Python and the CLI. Set `draw_on_page=True` to draw a handwritten signature image instead.

**Milestone 2 (G–H)** ended on January 1, 2027, with [PR #2427](https://github.com/chinapandaman/PyPDFForm/pull/2427). A single fill can sign several fields in the order supplied. If any signature fails, the fill leaves the PDF unchanged.

The [Test Guide](../docs/dev_test.md#digital-signatures) records the validator checks for both milestones. In the sample where the second field had a separate widget, pyHanko 0.38.3 flagged the second revision when checking the first signature. Acrobat reported no change since the first signature.

The rest of this document is the original proposal, kept for reference.

An applicant can fill a form and sign it with a digital ID in one call. A caller who needs the handwritten picture to stay on the page can still draw it. As in the [image field plan](2026-12-23-PyPDFForm-Image-Field-Filling-Plan.md), the choice belongs to each widget. A digital signature also covers the document's bytes. Once `fill()` succeeds, the signed document is final.

| Signature widget | Supplied value | Result |
| --- | --- | --- |
| `draw_on_page=False` (new default) | PKCS#12 digital ID | Keep the field and its widget. Set the field's signature value and the widget's appearance. Sign the completed PDF. |
| `draw_on_page=True` | Handwritten image | Keep today's placement, transparency and removal of the matching widgets. A drawing alone creates no digital signature. |
| Either, with no pending image | Omitted or `None` | Leave the field alone. Changing the setting alone does no PDF work. |

## Breaking changes

* Existing [signature image calls](../docs/fill.md#fill-signature-field) must opt into drawing. Set `draw_on_page=True` in Python or `draw_on_page: true` in a nested CLI entry. Both interfaces give the same field-specific hint on a PKCS#12 parse failure. See B for the exact messages. Never inspect the image format, guess from an extension or fall back to a drawing. Keep [image button behavior](../docs/fill.md#fill-image-field) unchanged.
* [Today a rewrite can invalidate an existing signature](../docs/basic.md#verification-status). D will reject edits even on PDFs signed elsewhere. This affects callers who only fill another field, set `readonly`, extract a page or merge a signed contract with other pages. Keep an unsigned original for edits. Neither milestone offers a way to discard signatures.
* Signing requires a prepared PDF with `/NeedAppearances` absent or false and a normal appearance for every non-empty text or dropdown widget. Even a signature-only fill can fail on a template that asks the viewer to draw fields or has prefilled values without appearances. Empty fields may lack streams. To generate appearances, use `PdfWrapper(template, generate_appearance_streams=True)` or `pypdfform --generate-appearance-streams fill input.pdf -f data.yaml -o output.pdf`. E.4 applies the same checks after generation because of the [generator's limits](../docs/basic.md#built-in-generator). Drawing alone keeps its current appearance modes.

Follow [issue triage](../docs/dev_intro.md#issue-triage) for the major release and use `!` in breaking commit and PR titles. No release number is assigned here.

## Proposed usage

These examples describe the target API. The first milestone accepts one digital ID per call. Fill other fields in that call or sign a previously filled form. The same appearance checks apply after reopening.

```python
from getpass import getpass
from PyPDFForm import PdfWrapper, DigitalSignature

template = "pdf_samples/input/signature/sample_template_with_signature.pdf"
pdf = PdfWrapper(template)
identity = DigitalSignature("signer.p12", password=getpass("Digital ID password: "))
pdf.fill({"signature": identity}).write("signed.pdf")
assert pdf.read() == PdfWrapper("signed.pdf").read()
```

A path, `PathLike`, bytes or binary reader alone supplies an ID without a password. `DigitalSignature(source, *, password=None)` takes those same sources. Accept a text password encoded as UTF-8 or bytes as supplied. Keep this value local to the call. The caller controls the lifetime of its own objects. Export the class from [PyPDFForm](../PyPDFForm/__init__.py).

To keep the existing image result, start from the unsigned template.

```python
pdf = PdfWrapper(template)
pdf.widgets["signature"].draw_on_page = True
pdf.fill({"signature": "image_samples/sample_signature.png"}).write("drawn.pdf")
```

For the CLI, run `pypdfform fill input.pdf -f data.yaml -o output.pdf`. Use either of these data files. JSON takes the same structure.

```yaml
signature: signer.p12
```

```yaml
signature:
  path: image_samples/sample_signature.png
  draw_on_page: true
  preserve_aspect_ratio: true
```

A nested `path` without the flag, or with `false`, also selects digital signing. On signature fields the CLI accepts `preserve_aspect_ratio` only alongside `draw_on_page: true` in the same entry. Python stores the setting on the widget and uses it only when drawing. It has no effect on a digital signature.

Prompt privately for the password of each digital field, naming the field. Enter selects an unprotected ID. For automation, add an explicit `--signature-passwords-from-stdin` switch reading a separate JSON object keyed by the exact digital field names, with string passwords or `null`. Reject missing, extra or duplicate entries. Never accept literal passwords in fill files or arguments. With no terminal or explicit password source, fail clearly instead of waiting or echoing a secret. Image-only calls never prompt.

### Follow-up for several signers

[Page 5 of the full-name sample](../pdf_samples/input/sample_template_with_full_key.pdf) already has the two empty fields below. Start with the unsigned file and provide all identities in one call. This suits an application already authorized to use each ID.

```python
pdf = PdfWrapper("pdf_samples/input/sample_template_with_full_key.pdf")
pdf.fill(
    {
        "Signature17": DigitalSignature("john.p12", password=john_password),
        "Signature19": DigitalSignature("jane.p12", password=jane_password),
    }
).write("both.pdf")
```

Sign in the order of the supplied mapping, or the field entries as read by the CLI. Collect ordinary edits and drawings before signing, regardless of where they occur. If the second signer fails, return no signed result and restore the unsigned wrapper. Only the final PDF survives a successful call. A later call adding a signer to an externally supplied signed PDF remains outside both milestones.

## Work in order

| Step | Deliverable | Depends on |
| --- | --- | --- |
| A · [#2388](https://github.com/chinapandaman/PyPDFForm/issues/2388) | Establish independent checks for a signature and a page drawing | Start here |
| B · [#2389](https://github.com/chinapandaman/PyPDFForm/issues/2389) | Load a digital ID and produce detached signatures internally | A |
| C · [#2390](https://github.com/chinapandaman/PyPDFForm/issues/2390) | Resolve one field and sign the final PDF bytes | B |
| D · [#2391](https://github.com/chinapandaman/PyPDFForm/issues/2391) | Preserve signed bytes on output and guard against edits | C |
| E · [#2392](https://github.com/chinapandaman/PyPDFForm/issues/2392) | Switch Python and CLI defaults together and migrate image callers | D |
| F · [#2393](https://github.com/chinapandaman/PyPDFForm/issues/2393) | Verify the first signature in validators and viewers | E |
| G · [#2394](https://github.com/chinapandaman/PyPDFForm/issues/2394) | Append a signed revision per additional field inside one batch | F |
| H · [#2395](https://github.com/chinapandaman/PyPDFForm/issues/2395) | Expose atomic batch signing in Python and the CLI and verify every signer | G |

**Milestone 1 ends at F.** The first signer can ship independently. **Milestone 2 is G–H.** Use [small PRs](../docs/dev_changes.md), requesting a feature branch in A if intermediate changes need to land together. The issues describe future work. This plan leaves the code and release metadata unchanged.

## What Acrobat saved

The maintainer signed [the blank form](../pdf_samples/input/signature/sample_template_with_signature.pdf) in Acrobat using a local RSA-2048 digital ID and attached [the signed PDF](https://github.com/user-attachments/files/36882729/sample_template_with_signature_signed.pdf) to [this comment on #2388](https://github.com/chinapandaman/PyPDFForm/issues/2388#issuecomment-8111835647). The [rendering of the field](https://github.com/user-attachments/assets/376f6a2d-73a1-490d-bb81-3bd55d9c0a1a) shows the appearance. Use the original PDF bytes for signature checks. They match the 12,562-byte file used for the comparisons below. No private ID or password is needed to verify it.

| Page 1 and catalog | Blank form | Current fill with [the PNG](../image_samples/sample_signature.png) | Acrobat save |
| --- | --- | --- | --- |
| PDF header | 1.5 | 1.5 | 1.6 |
| Fields / annotations | 1 / 1 | 0 / 0 | 1 / 1 |
| Reopened `data` | `{"signature": None}` | `{}` | `{"signature": None}` |
| Decoded page content | One stream | Two streams, added page image | Same stream bytes and page XObject name as the blank form |
| Field and widget | `/FT /Sig`, empty, border | Removed | Same name, type and rectangle. New `/V` and `/AP/N` |
| Annotation `/F` and form `/SigFlags` | 4 and absent | Widget gone and flags absent | 132 and 3 |

The one catalog field and the one page annotation resolve to the same object within each retained file. The rectangle is `[107.5 688 319.5 765]`. Acrobat's 212 × 77 point appearance calls `/FRM`, which paints a border and a layer with the name, graphic and signing time. The annotation gained the Locked bit and kept Print. The form flags indicate signature fields and warn about full saves. These flags do not establish integrity or restrict which changes a signer authorizes.

```text
/FT /Sig  /T (signature)
  /AP /N  → visible Form XObject
  /V      → /Type /Sig
              /Filter /Adobe.PPKLite
              /SubFilter /adbe.pkcs7.detached
              /ByteRange [0 3528 8034 4528]
              /Contents <...>
```

Acrobat signed `[0, 3528)` and `[8034, 12562)`. The 4,506-byte gap is exactly the hexadecimal string including its delimiters. The decoded slot holds a 1,355-byte DER object and 897 zero bytes. The detached CMS (Cryptographic Message Syntax) object has one self-signed certificate. The signature uses RSA and SHA-256. No certification transform was present. Acrobat linearized the document and changed the header. This first save rewrote the original template.

### Reproduce the comparison

From the repository root, run `make check-zlib` and follow [the GitHub access and runner instructions](../AGENTS.md). If you don't already have the attachment, download it with the GitHub CLI. Keep the blank template unchanged.

```shell
mkdir -p temp
gh api https://github.com/user-attachments/files/36882729/sample_template_with_signature_signed.pdf > temp/sample_template_with_signature_signed.pdf
```

The example reproduces the comparison at `de2a6c2c`. It checks the attachment's SHA-256 before opening the PDF. Independently signed files can have different dates, certificates, lengths and byte ranges.

```python
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import pikepdf
from PyPDFForm import PdfWrapper

blank = Path(
    "pdf_samples/input/signature/sample_template_with_signature.pdf"
).read_bytes()
signed = Path("temp/sample_template_with_signature_signed.pdf").read_bytes()
assert (
    sha256(signed).hexdigest()
    == "7792db8abafd410e1f781bb074efdd7f08b13331765e9a1f5bea62fd09096baa"
)
form = PdfWrapper(blank)
# After E, set form.widgets["signature"].draw_on_page = True here.
drawn = form.fill({"signature": "image_samples/sample_signature.png"}).read()
for label, raw in [("blank", blank), ("drawn", drawn), ("Acrobat", signed)]:
    with pikepdf.open(BytesIO(raw)) as doc:
        fields = doc.Root.AcroForm.Fields
        page = doc.pages[0]
        print(label, len(fields), len(page.get("/Annots", [])), PdfWrapper(raw).data)
        if fields:
            assert fields[0].objgen == page.Annots[0].objgen
        if label == "Acrobat":
            sig = fields[0].V
            start, length, resume, tail = map(int, sig.ByteRange)
            assert start == 0 and 0 < length < resume < resume + tail == len(raw)
            gap = raw[length:resume]
            assert gap.startswith(b"<") and gap.endswith(b">")
            assert bytes.fromhex(gap[1:-1].decode("ascii")) == bytes(sig.Contents)
            with pikepdf.open(BytesIO(blank)) as original:
                assert (
                    page.Contents.read_bytes()
                    == original.pages[0].Contents.read_bytes()
                )
print("Signed bytes preserved by read()", PdfWrapper(signed).read() == signed)
```

The example checks this template's structure. Run `pdfsig -nocert temp/sample_template_with_signature_signed.pdf` separately to verify the signature. The field's presence, its appearance and `pdf.data` alone cannot establish validity.

To repeat the OpenSSL check, continue in the same Python session. This example selects Homebrew's `openssl@3`. On other systems set `openssl` to the path of the OpenSSL 3 executable instead of looking up the Homebrew prefix. Send the original DER to standard input and pass the two joined ranges as detached content. Reuse the original offsets for both negative checks because the baseline rewrite leaves them unchanged.

```python
from subprocess import DEVNULL, check_output, run
from tempfile import TemporaryDirectory

prefix = check_output(["brew", "--prefix", "openssl@3"], text=True).strip()
openssl = Path(prefix) / "bin/openssl"
run([openssl, "version"], check=True)
verify = [openssl, "cms", "-verify", "-binary", "-inform", "DER", "-noverify"]

slot = bytes.fromhex(signed[length + 1 : resume - 1].decode("ascii"))
assert slot[:2] == b"\x30\x82"  # This sample uses two DER length octets.
end = 4 + int.from_bytes(slot[2:4], "big")
assert end == 1355 and slot[end:] == bytes(897)
assert signed[:8] == b"%PDF-1.6"
changed = signed[:7] + b"5" + signed[8:]

with TemporaryDirectory() as folder:
    content = Path(folder) / "signed.data"
    for label, data in [
        ("original", signed),
        ("changed header", changed),
        ("read()", PdfWrapper(signed).read()),
    ]:
        content.write_bytes(data[:length] + data[resume : resume + tail])
        result = run(verify + ["-content", content], input=slot[:end], stdout=DEVNULL)
        print(label, result.returncode)
```

With OpenSSL 3.5.10 at `de2a6c2c`, expect `original 0`, `changed header 4` and `read() 4`. The two verification failures are intentional. After D, `read()` should give the original bytes and exit code 0. This extraction depends on the checked sample's DER header and offsets. A's tests must resolve each output's own signature.

### Results at the planning baseline

* On macOS 26.7.5, Poppler 26.12.0 reported a valid whole-document signature with certificate checks disabled. [OpenSSL 3.5.10](https://docs.openssl.org/3.5/man1/openssl-cms/) independently verified the DER against the two concatenated binary ranges with `cms -verify -binary -inform DER -noverify` and detached content. A one-byte header change failed. Poppler also reported an NSS database initialization warning. Both checks cover integrity. [Trust in the signer](https://helpx.adobe.com/acrobat/desktop/e-sign-documents/manage-digital-signatures/validate-digital-sign.html) is a separate decision.
* Even without edits, `read()` and `write()` preserved the old range numbers while rewriting the file to 13,018 bytes by default, 13,040 with `need_appearances=True` and 10,979 with `generate_appearance_streams=True`. The gap no longer identifies the signature token in any mode. OpenSSL rejected the default rewrite. Fixing this is essential even if the appearance looks perfect.
* The embedded certificate has a negative serial. Loading the exact DER with `cryptography` 51.0.1 warned about [nonpositive serials](https://cryptography.io/en/51.0.1/changelog/). [RFC 5280 §4.1.2.2](https://www.rfc-editor.org/rfc/rfc5280.html#section-4.1.2.2) requires positive serials from issuers. This is a compatibility case. The comparison used only the public certificate in the signed PDF. Test its compatibility locally with the maintainer before claiming support for that particular ID.
* At 144 dpi the [viewer helpers](../scripts/viewers.py) found differences inside the field on the Acrobat save in Poppler, PDFium 161.0.8216.0 and MuPDF 1.28.7 on screen, and in Poppler and PDFium print simulations. With annotations hidden, all three screen renders matched the blank template with annotations hidden, pixel for pixel. The current drawing stayed visible with annotations hidden across all three appearance modes. These are baseline comparisons, with no candidate implementation yet.

## PDF requirements and implementation choices

* [ISO 32000-1 §12.7.4.5](https://opensource.adobe.com/dc-acrobat-sdk-docs/pdfstandards/PDF32000_2008.pdf#page=454) defines the signature field and its value. Write the signature dictionary through the field's `/V`. Its widget's [normal appearance](https://opensource.adobe.com/dc-acrobat-sdk-docs/pdfstandards/PDF32000_2008.pdf#page=396) supplies the visible mark. Support a combined dictionary and a separate field owning a widget. Keep the field tree and page annotation connected.
* [§12.8.1 and Table 252](https://opensource.adobe.com/dc-acrobat-sdk-docs/pdfstandards/PDF32000_2008.pdf#page=474) define byte ranges, direct entries in the signature dictionary, the handler and hexadecimal contents. Choose whole-revision coverage, an indirect signature dictionary with direct entries, the observed handler and [detached PKCS#7 encoding](https://opensource.adobe.com/dc-acrobat-sdk-docs/pdfstandards/PDF32000_2008.pdf#page=483). [Table 257](https://opensource.adobe.com/dc-acrobat-sdk-docs/pdfstandards/PDF32000_2008.pdf#page=484) places SHA-256 at PDF 1.6. Raise older output to at least 1.6 before signing. Preserve higher versions and extensions.
* Match [the signature flags](https://opensource.adobe.com/dc-acrobat-sdk-docs/pdfstandards/PDF32000_2008.pdf#page=440) and [annotation flags](https://opensource.adobe.com/dc-acrobat-sdk-docs/pdfstandards/PDF32000_2008.pdf#page=393) for this template. Acrobat's artwork, layer names, object numbers, padding size, metadata and linearization are sample details. Use a simple visible name and signing time, with no Adobe branding or claim that the signer is trusted.
* For each later signer, [§7.5.6](https://opensource.adobe.com/dc-acrobat-sdk-docs/pdfstandards/PDF32000_2008.pdf#page=52) describes appending changed objects and linking the new cross-reference section to the previous one. [§12.8.1 in the PDF 2.0 corrections](https://pdf-issues.pdfa.org/32000-2-2020/clause12.html) clarifies coverage through the end of the revision each signer adds. Check document and [field restrictions](https://opensource.adobe.com/dc-acrobat-sdk-docs/pdfstandards/PDF32000_2008.pdf#page=481) separately from byte integrity.

## A. Establish independent regression checks

Record the breaking changes above in the issue. Protect signed inputs from any producer and defer any option to discard signatures beyond both milestones. Show that assigning `readonly`, extracting a page and merging currently succeed on the Acrobat sample so D can test their rejection. Reproduce the broken round trip without making the invalid output an expected snapshot. Confirm the supported certificate profile before enabling the default.

Use the [fixture review process](../docs/dev_test.md#reviewing-a-fixture-change) before adding [the signed attachment](https://github.com/user-attachments/files/36882729/sample_template_with_signature_signed.pdf) as a test input, or verify a synthetic equivalent against it. Keep private IDs and passwords out of fixtures, logs and issues. Keep [the existing drawing snapshot](../pdf_samples/expected/doc_examples/lib/test_fill/test_fill_sig.pdf). A clean checkout must run offline without Acrobat, private IDs, files in `temp/` or a configured certificate store.

1. Extend [test support](../tests/support/checks.py) to walk catalog fields and page annotations independently, compare actual widget ownership, flags and decoded page drawings, and follow the invoked appearance resources. Use the existing drawing checks for placement, alpha and removal. The blank form passes neither test. The two completed forms each pass just their own test.
2. Verify each signature from the **actual output bytes**. Resolve the selected field's signature object in the signed revision. Confirm ordered in-bounds ranges beginning at zero, a single gap exactly at its own serialized `/Contents` token and coverage to the expected revision end. Check DER length and zero padding separately. Trimming trailing zero bytes can lose valid data.
3. Use a maintained CMS verifier independent of production signing. Require detached content, the expected signer certificate, signed digest and valid signature on the concatenated binary ranges. Include a portable offline verification path in tests across supported platforms, assessing a test-only dependency such as pyHanko in A. Check the supported Python versions and lowest direct dependencies before adopting one. Cross-check with OpenSSL and Poppler in F. Extracting certificates alone never passes.
4. Show failures for a changed covered byte, corrupt CMS, the wrong signer, a shifted gap and unexpected unsigned trailing bytes. An earlier valid revision in a batch must still end at its own EOF. Independently reject an unexpected final revision even if the earlier digest verifies.
5. Build an independent check for E.4 that takes only the prepared PDF bytes. Inspect the form's `/NeedAppearances` flag, resolve inherited field values and check every surviving text and dropdown widget with a non-empty value for a normal appearance stream. Include empty fields without streams as a passing case. Verify the same conditions on signed output.

## B. Load one ID and sign binary data

Use the existing [cryptography dependency](../pyproject.toml) behind a small [backend adapter](../docs/dev_code.md#backends). Keep it internal. Use [PKCS#12 loading and PKCS7SignatureBuilder](https://cryptography.io/en/51.0.1/hazmat/primitives/asymmetric/serialization/#pkcs12) with SHA-256, RSA PKCS#1 v1.5, DER, `DetachedSignature` and `Binary`. Preserve line endings and sign the supplied content once. Include the signing certificate and appropriate intermediates. Use library operations for all cryptography.

Propose RSA keys from 2048 through 4096 bits, including the supplied profile. Check the matching key and certificate, supported algorithm, signing key usage when present and certificate dates. Reject unusable IDs with a field-specific, sanitized error. Distinguish a local signing time from a trusted timestamp. Leave certificate trust, revocation, timestamp services, certification signatures, PAdES profiles, remote signing and hardware keys out of scope.

Translate PKCS#12 load failures to a field-specific `InvalidInputError`. Test these messages in the adapter now and through Python and the CLI in E. Substitute the caller's field key.

* When the loader cannot deserialize the source, report “Cannot parse the digital ID for signature field 'signature' as PKCS#12. To draw an image, enable `draw_on_page`.” Test PNG, JPEG and a truncated bundle. No image detection is needed.
* When the loader reports a password or data error, report “Cannot unlock the digital ID for signature field 'signature'. Check the ID and password.” Test missing and incorrect passwords. A damaged bundle can also give this error.

Check both outcomes at the supported dependency bounds. Keep backend wording private and give separate errors for a successfully parsed but unusable ID.

Use disposable test identities with positive serials. Verify protected and unprotected sources, incorrect and missing passwords, damaged input, missing key or certificate, incompatible keys and an extra certificate. Test binary data with mixed newlines. Never store credentials in cached function arguments or results, widget values, hooks, public data, representations, serialized state, temporary files or diagnostics. Redact `DigitalSignature` in representations and prevent pickling it. A self-signed test verifies integrity without installing a trust anchor.

## C. Sign a prepared form internally

**Select the target.** Use the [field graph](../docs/dev_internals.md#field-graph) and actual inherited type, value and flags. Resolve the caller's short or full key to one empty terminal signature field with one visible widget. Support an existing template and `Fields.SignatureField` created by `bulk_create_fields()`. Reject ambiguous names, incompatible types, cycles, multiple widget occurrences for one signature, missing page ownership, hidden or unusable rectangles and pre-existing read-only targets. Check again after any rewrite using the resolved full name and ownership. Object identities belong to one graph only.

**Check the document.** Start with ordinary unsigned, unencrypted AcroForms. Inspect the source before output repair can hide XFA, restrictions or prior signatures. Inspect all field roots and page occurrences, including those without middleware, and the catalog's `/Perms`. Reject earlier signatures, certification or usage rights, encryption, XFA, and unsupported `/Lock` or `/SV` requirements on targets. The [overlap sample](../pdf_samples/input/signature/sample_template_with_signature_overlap.pdf) has `/SigFlags 1` with an empty field. Flags alone must never identify a signed PDF. These signing restrictions do not change the image drawing algorithm.

**Prepare the appearance.** Build a widget-local normal Form in [appearance](../PyPDFForm/_lib/appearance/), using a certificate-derived display name and the same zone-aware time used for `/M`. Fit and clip safely, account for rotation, handle missing or unrenderable names with a neutral label and test long and non-ASCII names. Preserve the border and visibility/print bits, add Locked, set the form's defined signature bits and retire stale rollover and down appearances. Copy shared dictionaries before changing them. Avoid changes to page drawings and unrelated resources. Never copy Acrobat's producer or trust graphics.

**Finalize bytes.** Complete ordinary output preparation, field listing, appearance work, version selection and final serialization before computing the signature. Write the field's `/V` and appearance in the destination writer. Record the byte offsets of reserved range numbers and the signature token while serializing that object. Avoid global text replacement. Fill the fixed-width range numbers first, sign both covered spans in order, and fill only the excluded token with DER hex and zero padding. On overflow, fail atomically or restart from the unsigned input with a larger reservation. Never truncate or change offsets after signing. Reopen for read-only checks. Exercise length boundaries, decoy markers in page content and extra certificates.

## D. Protect completed signatures

The [loader](../PyPDFForm/_lib/pdf/form_fonts.py) can normalize names and inline fields. The [wrapper](../PyPDFForm/_lib/wrapper/core.py) normally stages edits, repairs appearances, synchronizes fields and changes the header. Capture the exact bytes before any normalization on reopen. Identify signed signature fields through actual PDF values, including separate field/widget dictionaries. Treat the presence of a signature as a reason to preserve bytes, without claiming to validate it. Keep unrelated encrypted-template and usage-rights behavior covered by existing tests.

* Store the committed bytes and edit protection in wrapper state that survives `__getstate__`, independently of `_last_output`. Default `read()` and [`write()`](../PyPDFForm/_lib/wrapper/output.py) must return those bytes verbatim after signing, reopening, cache clearing and failed writes. Allow inspection, `copy.copy(pdf)`, `copy.deepcopy(pdf)` and a pickle round trip. Check the bytes and the edit guard on every copy. A one-item slice of whole wrappers such as `PdfArray([pdf])[0:1]` returns the same wrapper. Preserve atomic path replacement, short-write errors and public `read()` overrides. Reject an override's altered signed output before writing it.
* Protect both newly signed and externally signed PDFs, including retained widget references. Reject later fills, PDF-changing assignments such as `widget.readonly = True`, queued hooks, output options requiring a rewrite, rename, removal, drawing and font changes. Check constructor edits on reopen. Reject before changing state. Neither milestone removes existing signatures or allows an opt-out.
* Reject [page extraction and merging](../docs/utils.md#merge-multiple-pdfs) with a signed input. This includes `pdf.pages[0]` and `pdf.pages[0:1]` even for a one-page form, a multi-item `PdfArray` slice containing a signed PDF, `PdfArray.merge()` even with one input, and CLI `create extract` and `create merge`. Each builds a new PDF. Check that failures leave the sources and destination unchanged.
* Use [existing error categories](../docs/dev_code.md#errors). Use `InvalidInputError` for caller values or credentials, `InvalidOperationError` for forbidden changes or an ambiguous target, `UnsupportedFeatureError` for unsupported PDF structures and `OutputError` for writing failures. Preserve appropriate causes without echoing sensitive input. Include the new compatibility boundary in the guide and docstrings when exposed.

## E. Switch the default and migrate callers

Keep the change to documented behavior, both interfaces, docstrings and affected expectations in the same PR.

1. Add `draw_on_page: bool = False` to [Signature](../PyPDFForm/_lib/model/widgets/signature.py) using the same local settings, property registry and strict boolean validation as [Image](../PyPDFForm/_lib/model/widgets/image.py). Image subclasses Signature. Dispatch images first, preserve both image modes and keep image sizing defaults. In Python, store either boolean for `preserve_aspect_ratio` in either signature mode. Test that it affects only drawings (default `True`), survives toggling the mode and never changes the digital appearance. Test renaming, rebuilding, copying one document and the reset of local options on reopening, extracting or merging unsigned forms.
2. In [wrapper fill](../PyPDFForm/_lib/wrapper/fill.py), separate digital inputs from the ordinary value assignments before `prepare_fill`. Accept `DigitalSignature` only on digital signature fields. Reject an explicit credential for a missing key or the wrong type. Accept bare PKCS#12 sources through the fill mapping only. Reject non-null direct `widget.value` assignments in digital mode so credentials never enter `data`, `stream` or `held_value`. Keep pending image assignments in drawing mode. Require cancelling one with `value = None` before switching modes.
3. Check the complete request before mutation. Reject more than one digital target in milestone 1. Within [the rollback boundary](../docs/dev_internals.md#queued-properties-and-output) apply pending styles, scripts, other values, images, drawings and `readonly` first. A target must initially be writable. A requested read-only fill applies the flag to all survivors before signing. Only page drawings enter [the detachment and watermark pass](../PyPDFForm/_lib/operations/fill.py). Finish deferred selection checks and output work, then sign once and commit the exact bytes in D. No ordinary PDF writer runs on the result.
4. Always give the signature its own appearance. After output preparation and before signing, inspect the prepared bytes. Reject `/NeedAppearances true`. For each surviving text or dropdown widget with a non-empty effective value, require a normal appearance stream. Resolve inherited `/V` and [the normal stream](../PyPDFForm/_lib/pdf/fields/values.py) at `/AP/N` or the state selected by `/AS` when `/N` is a dictionary of states. Dropdown index zero can select a non-empty value. Empty fields may lack streams. Apply this rule to prefilled templates and reopened PDFs without tracking edits on the wrapper.
   * On failure raise `InvalidOperationError` before signing, name affected fields where applicable and suggest `generate_appearance_streams=True` or `--generate-appearance-streams`. Never switch modes implicitly. Apply the same checks in generated mode and test a field the generator cannot draw.
   * Test a signature-only fill on the blank form in default mode. For [the text sample](../pdf_samples/input/sample_template.pdf) and [the dropdown sample](../pdf_samples/input/dropdown/sample_template_with_dropdown.pdf), add an empty signature field in memory. Fill `test` with `"hello"` or select `dropdown_1` index 0. With the normal stream missing, reject signing in the same call, in a later call and after reopening the unsigned bytes. Reopen in generated mode and sign successfully without refilling the value. Cover a prefilled template and a style-only change too.
   * [PPF-1162.pdf](../pdf_samples/input/scenario/issues/PPF-1162.pdf) has `/NeedAppearances true` and no signature field. Add one in memory with `bulk_create_fields()`. Signing alone must fail in default mode because the flag survives. Generated mode removes the flag and should allow signing. Verify both outcomes in Python and the CLI.
   * Keep drawing-only output working in all three modes. Check a successful mixed fill with text, retained and drawn images, a drawn signature, a signed field, another empty field and unrelated annotations.
5. Maintain identity for surviving widgets. Keep the signature key with `value`, `stream` and `data[key]` equal to `None` after success and reopening. Treat this as absence of a reusable input. Keep the string-or-null schema. Use a fictitious `.p12` path for unsigned digital sample data and the image example for drawing and image widgets. Omit signed fields from sample data. Never infer validity from inspected values.
6. On failure after staging, restore original bytes, widget references, settings, pending changes, version and output state. Read each digital source once. Restore seekable readers on failure. Require a fresh source on retry for a consumed nonseekable credential, since retaining its bytes would retain the private key. Keep existing image retry behavior. A failed destination write after success should only require retrying `write()`.
7. Extend [CLI fill](../PyPDFForm/_cli/root.py) and [input validation](../PyPDFForm/_cli/common.py) for shorthand and nested values, per-field prompting and redirected secrets. For signature entries, reject either value of `preserve_aspect_ratio` before prompting if `draw_on_page` is absent or false. Test both values with `draw_on_page: true` and keep image button options unchanged. Assert that the CLI preserves both field-specific messages from B, including the hint to enable `draw_on_page`. Preserve data-file precedence and full names. Check all inputs before publishing, redact invalid password data even when the underlying parser includes it in an error, and prevent a CLI output path from replacing an ID file. Cover cancellation, missing terminal, in-place writes, output errors, and exit statuses 2 for bad input/operations and 1 for unsupported PDFs/output.
8. Replace today's rejection of the flag on signatures in [library](../tests/behavior/test_fill_images.py) and [CLI](../tests/cli/test_input.py) tests. Migrate drawing calls in behavior tests, [overlap snapshots](../tests/snapshots/test_fill_image.py), [shared snapshots](../tests/support/snapshots.py), [PDFgear](../tests/scenario/test_tools.py), issue cases 2100, 2360 and 2361, merge tests, doc examples and both [plain](../yaml_samples/test_fill_sig.yaml) and [ratio](../yaml_samples/test_fill_sig_ratio.yaml) YAML samples. Require unchanged drawing bytes where deterministic. Avoid snapshots for new signatures.
9. Update [Fill](../docs/fill.md), [Basic Usage](../docs/basic.md#verification-status), [merging and extraction](../docs/utils.md#extract-pages), [Inspect](../docs/inspect.md), [Prepare](../docs/prepare.md#create-a-signature-field), [Internals](../docs/dev_internals.md), the [benchmark description](../docs/dev_benchmark.md#tasks) and Python and CLI examples. Explain all three breaking changes, trusted path selection, visible certificate details, protection of externally signed files and how to check a signature. Show how to use generated mode even for signing alone when a template requests viewer rendering or contains values without appearances. Explain why reopening in default mode cannot fix a missing stream. A read-only field flag or image does not sign a PDF.

## F. Verify the first milestone

Verify the actual files produced by Python and the CLI with A's checks, OpenSSL and Poppler. Have the maintainer or a delegate inspect the Acrobat signature panel on a fresh open. Record the field, signer, covered revision, integrity, trust and any subsequent modifications separately. Confirm that a covered-byte change fails. Record whether the original Acrobat-created ID works in a private local trial. If unavailable, report that gap and use a disposable equivalent.

Extend the focused checks in [the viewer matrix](../docs/dev_test.md#checking-viewers). Compare [the maintainer's signed PDF](https://github.com/user-attachments/files/36882729/sample_template_with_signature_signed.pdf), candidate, drawn PNG and blank template. Check visible name and time, placement, clipping, overlapping page content, print flags and hidden annotations with the same engines as the baseline. Check the drawn image with both aspect ratio settings. Record OS, tool versions, pages, modes, differences and unverified cases in [viewer results](../docs/viewers.md) and developer notes. Never use a printed PDF to validate a signature. A rendering or a successful viewer open alone cannot close F.

## G. Append additional signatures internally

Keep the first revision from C exact. For the second and subsequent fields use a signing-only incremental writer in [the backend](../PyPDFForm/_lib/backends/pypdf/adapter.py). Exercise [pypdf incremental writing](https://pypdf.readthedocs.io/en/stable/modules/PdfWriter.html) at both supported dependency bounds. Use only earlier revisions produced in the current unsigned-input transaction. Never route them through full output processing or expose an edit bypass on a signed wrapper.

* Preflight every field and ID, restrictions and appearances first. Apply ordinary edits, check E.4 and select the final version before the first signature. Reserve each unsigned target by field identity, resolving it anew in each revision. With `readonly=True`, keep later signing targets writable until their own turn and ensure every surviving field is read-only by the end.
* Append only the new signature, its field/widget value and appearance, necessary private resources and incremental bookkeeping. Require an exact previous-byte prefix and a valid cross-reference chain. Reject unrelated edits, unsupported transforms and permission changes. No signature may be replaced. Each new range starts at byte zero and covers the earlier signatures as well as the new revision except its own token.
* With two and three different disposable IDs, validate every revision independently. The newest range ends at the final EOF. Earlier signatures cover their own revisions and allow the subsequent signatures. A byte change in an earlier covered span must fail all signatures covering it. A change unique to a later revision must leave the earlier signed bytes intact and fail the affected later checks.

## H. Release batch filling through both interfaces

Lift only the one-digital-field limit. Exercise the page 5 example in both orders, including a CLI file whose order differs from page order. Reject duplicate signing keys before a YAML or JSON parser or field-option normalization can collapse them. Test full-name disambiguation, mixed drawing and signing with generated text appearances, per-field passwords, no-password inputs and absence of prompts for drawings. Do not change existing behavior for unrelated fills.

Fail the second ID, appearance, append and final write independently. Before commit, ensure no partial wrapper, intermediate output, secrets or changed destination escape. After a successful batch, retry a failed destination from the same bytes without signing again. Reopen the final PDF and repeat D's protection tests. Keep externally signed inputs and later signing calls protected.

Repeat F with all signers. Check both entries in Acrobat's panel and a second validator, including the exact earlier revision, permitted later signatures and final coverage. Record any viewer discrepancies and update the examples and limits. Publish the batch feature only after these checks pass.

## Checks for implementation PRs

Use the [Developer Guide](../docs/dev_changes.md), [test placement rules](../docs/dev_test.md#where-tests-go) and [Makefile](../Makefile). Start with focused tests, add the corpus and operation sequences for field graph or copy changes, then run `make test-all` with 100% coverage and `make linting`. Test supported dependency bounds and the CLI diagnostics. Leave expected sample regeneration and visual regression review to the maintainer unless delegated.

For affected PRs compare against `master` using [the benchmark procedure](../docs/dev_benchmark.md#when-to-compare), `make benchmark` and `make compare-benchmarks`. Keep the existing comparison tasks and budgets, including both image paths. Separately report elapsed time, peak memory and output size for the same two-field sample with one signer and, in H, two signers, with key generation excluded and validation outside the timing. Follow the [resource rules](../AGENTS.md#resource-intensive-workloads). Record results and limitations in each PR.
