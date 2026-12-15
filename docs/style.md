# Modify PDF & form fields

PyPDFForm lets you modify PDF-level metadata and form field settings in code. You can update document titles, field appearances, and field behavior without altering the PDF form template.

Changes to a field's properties are written to the PDF the next time it is read, for example by `read()` or `write()`. A value of the wrong type or out of range raises an [`InvalidInputError`](basic.md#handle-errors) right away and leaves the field unchanged. For example:

* Properties that turn a setting on or off, such as `readonly`, take only `True` or `False`.
* Font sizes, coordinates, and dimensions take only numbers, not strings such as `"12"`. Only coordinates can be negative.
* `None` is accepted only by properties that can be cleared, such as `alignment` and `tooltip`.

A rejected assignment leaves earlier changes queued. If PyPDFForm can't apply the queued properties, for example because a field's default appearance has no font for a font size change, it discards the whole batch and restores the previous properties.

If the properties can be applied but the operation fails later, the PDF stays unchanged and the properties stay queued. This applies to reading and writing, filling, editing document properties, drawing, adding annotations or a grid, registering fonts, and creating, removing or renaming fields. You can retry with the same widget references. Rewind or replace any input streams you pass to the call again.

Reading `title`, `on_open_javascript` or `pages` also applies queued properties on success. If `pages` returns a list and opening a page later fails, the properties stay applied.

Each successful operation stands on its own. For example, if `fill()` succeeds and `write()` fails, retry only `write()`. After a successful rename or removal, look up affected fields again in `widgets`.

The examples in this section primarily use [this PDF](pdfs/sample_template.pdf).

## CLI input methods

The `update field` command can update one or more fields from a YAML or JSON file supplied with `--file` / `-f`:

=== "data.yaml"
    ```yaml
    test:
      font_size: 20
      alignment: 1
    ```
=== "Command"
    ```shell
    pypdfform update field sample_template.pdf -f data.yaml -o output.pdf
    ```

To update a single field without creating a data file, identify it with `--field` and pass its properties as command-line options:

```shell
pypdfform update field sample_template.pdf \
    --field test \
    --font_size 20 \
    --alignment 1 \
    -o output.pdf
```

When `--file` is supplied, it takes precedence over `--field` and the field property options.

The CLI accepts the same values as the library. To clear a property that can be cleared, such as `tooltip`, use `null`, as in `--tooltip null`. For a tooltip that reads "null", use `--tooltip "'null'"`.

## Change PDF title

=== "Library"
    Set the PDF title during `PdfWrapper` instantiation or via the `.title` property. Accessing it retrieves the current title.

    === "Instantiate with Title"
        ```python
        from PyPDFForm import PdfWrapper

        pdf = PdfWrapper("sample_template.pdf", title="My PDF")
        ```
    === "Set Title via Attribute"
        ```python
        from PyPDFForm import PdfWrapper

        pdf = PdfWrapper("sample_template.pdf")
        pdf.title = "My PDF"
        ```
    === "Get Title via Attribute"
        ```python
        from PyPDFForm import PdfWrapper

        pdf = PdfWrapper("sample_template.pdf", title="My PDF")
        print(pdf.title)
        ```
=== "CLI"
    Set or inspect the title from the command line:

    === "Set Title"
        ```shell
        pypdfform update title sample_template.pdf -t "My PDF" -o output.pdf
        ```
    === "Get Title"
        ```shell
        pypdfform inspect title output.pdf
        ```

## Change text field font

=== "Library"
    Before changing a text field's font, you must first [register](font.md) the desired font.

    After registration, you can apply the registered font to any text field:

    ```python
    from PyPDFForm import PdfWrapper, Widgets

    form = PdfWrapper("sample_template.pdf")

    # change globally by iterating each text field
    for field in form.widgets.values():
        if isinstance(field, Widgets.Text):
            field.font = "your_registered_font"

    # or change at each field's widget level
    form.widgets["test"].font = "your_registered_font"

    form.fill(
        {
            "test": "test_1",
            "check": True,
            "test_2": "test_2",
            "check_2": False,
            "test_3": "test_3",
            "check_3": True,
        },
    )

    form.write("output.pdf")
    ```

    Reading `font` gives the name the PDF uses for the text field's font, such as `/Helv`. A font of the PDF whose name isn't UTF-8, such as `/#BA#DA`, gets a new name such as `/F1` when the PDF is opened, so fields keep their fonts when the PDF is written. Assigning a name the PDF already uses for one of its fonts selects that font, even when a registered font has the same name. Otherwise, the name of a registered font or a font in the PDF, as [`fonts`](font.md#get-registered-fonts) lists them, selects that font. Any other name starting with `/` is written as it is, and must be the name of a font resource of the PDF, such as `/Helv`. Assigning the font the field already uses keeps it, even when the PDF writes it without a `/`, such as `Courier`, or a registered font has the same name. Any other name raises an [`InvalidInputError`](basic.md#handle-errors) when the changes are written.

=== "CLI"
    In the CLI, provide a `.ttf` file path for each text field's `font` value:

    === "data.yaml"
        ```yaml
        test:
          font: path_to_a_ttf_file
        test_2:
          font: path_to_a_ttf_file
        test_3:
          font: path_to_a_ttf_file
        ```
    === "Command"
        ```shell
        pypdfform update field sample_template.pdf -f data.yaml -o output.pdf
        ```

## Change text field font size

=== "Library"
    You can change the font size using a numeric value in PyPDFForm:

    ```python
    from PyPDFForm import PdfWrapper, Widgets

    form = PdfWrapper("sample_template.pdf")

    # change globally by iterating each text field
    for field in form.widgets.values():
        if isinstance(field, Widgets.Text):
            field.font_size = 20

    # or change at each field's widget level
    form.widgets["test"].font_size = 30.5

    form.fill(
        {
            "test": "test_1",
            "check": True,
            "test_2": "test_2",
            "check_2": False,
            "test_3": "test_3",
            "check_3": True,
        },
    )

    form.write("output.pdf")
    ```

    Reading `font_size` gives the text field's current font size. A size of `0` means the text is sized to fit the field.

=== "CLI"
    Set each text field's `font_size` in YAML:

    === "data.yaml"
        ```yaml
        test:
          font_size: 30.5
        test_2:
          font_size: 20
        test_3:
          font_size: 20
        ```
    === "Command"
        ```shell
        pypdfform update field sample_template.pdf -f data.yaml -o output.pdf
        ```

## Change text field font color

=== "Library"
    You can change the font color using an RGB `tuple` of three numbers from `0` to `1`. A list is stored as a `tuple`:

    ```python
    from PyPDFForm import PdfWrapper, Widgets

    form = PdfWrapper("sample_template.pdf")

    # change globally by iterating each text field
    for field in form.widgets.values():
        if isinstance(field, Widgets.Text):
            field.font_color = (1, 0, 0)

    # or change at each field's widget level
    form.widgets["test"].font_color = (0.2, 0, 0.5)

    form.fill(
        {
            "test": "test_1",
            "check": True,
            "test_2": "test_2",
            "check_2": False,
            "test_3": "test_3",
            "check_3": True,
        },
    )

    form.write("output.pdf")
    ```

    Reading `font_color` gives the text field's current font color as an RGB `tuple`. A gray or CMYK color in the PDF is converted to RGB.

=== "CLI"
    Express each text field's RGB font color as a three-item YAML sequence:

    === "data.yaml"
        ```yaml
        test:
          font_color: [0.2, 0, 0.5]
        test_2:
          font_color: [1, 0, 0]
        test_3:
          font_color: [1, 0, 0]
        ```
    === "Command"
        ```shell
        pypdfform update field sample_template.pdf -f data.yaml -o output.pdf
        ```

## Change text field alignment

=== "Library"
    You can change the alignment of the text filled into a text field by setting its `alignment` property to an integer value: `0` for left, `1` for center, and `2` for right. Set it to `None` to use the default alignment.

    ```python
    from PyPDFForm import PdfWrapper, Widgets

    form = PdfWrapper("sample_template.pdf")

    # change globally by iterating each text field
    for field in form.widgets.values():
        if isinstance(field, Widgets.Text):
            field.alignment = 1  # center

    # or change at each field's widget level
    form.widgets["test"].alignment = 2  # right

    form.fill(
        {
            "test": "test_1",
            "check": True,
            "test_2": "test_2",
            "check_2": False,
            "test_3": "test_3",
            "check_3": True,
        },
    )

    form.write("output.pdf")
    ```
=== "CLI"
    Set each text field's `alignment` value in YAML, using `0` for left, `1` for center, and `2` for right:

    === "data.yaml"
        ```yaml
        test:
          alignment: 2
        test_2:
          alignment: 1
        test_3:
          alignment: 1
        ```
    === "Command"
        ```shell
        pypdfform update field sample_template.pdf -f data.yaml -o output.pdf
        ```

## Change text field max length

=== "Library"
    You can change the maximum number of characters allowed in a text field. The maximum must be at least `1`. Set it to `None` to remove the limit:

    ```python
    from PyPDFForm import PdfWrapper, Widgets

    form = PdfWrapper("sample_template.pdf")

    # change globally by iterating each text field
    for field in form.widgets.values():
        if isinstance(field, Widgets.Text):
            field.max_length = 4

    # or change at each field's widget level
    form.widgets["test"].max_length = 2

    form.fill(
        {
            "test": "te",
            "check": True,
            "test_2": "test",
            "check_2": False,
            "test_3": "test",
            "check_3": True,
        },
    )

    form.write("output.pdf")
    ```
=== "CLI"
    Set each text field's `max_length` in YAML:

    === "data.yaml"
        ```yaml
        test:
          max_length: 2
        test_2:
          max_length: 4
        test_3:
          max_length: 4
        ```
    === "Command"
        ```shell
        pypdfform update field sample_template.pdf -f data.yaml -o output.pdf
        ```

## Enable text field character spacing (combs)

=== "Library"
    To enable character spacing in a text field, set its `.comb` property to `True`. This spaces out the filled text evenly across the field. Set it to `False` to disable it.

    ```python
    from PyPDFForm import PdfWrapper, Widgets

    form = PdfWrapper("sample_template.pdf")

    # change globally by iterating each text field
    for field in form.widgets.values():
        if isinstance(field, Widgets.Text):
            field.max_length = 4
            field.comb = True

    # or change at each field's widget level
    form.widgets["test"].max_length = 2
    form.widgets["test"].comb = True

    form.fill(
        {
            "test": "te",
            "check": True,
            "test_2": "test",
            "check_2": False,
            "test_3": "test",
            "check_3": True,
        },
    )

    form.write("output.pdf")
    ```
=== "CLI"
    Set `comb` alongside the required `max_length` values in YAML:

    === "data.yaml"
        ```yaml
        test:
          max_length: 2
          comb: true
        test_2:
          max_length: 4
          comb: true
        test_3:
          max_length: 4
          comb: true
        ```
    === "Command"
        ```shell
        pypdfform update field sample_template.pdf -f data.yaml -o output.pdf
        ```

???+ warning
    This property only takes effect when the text field also has a `max_length` set.

## Enable multiline text field

=== "Library"
    To enable multiline input for a text field, set its `.multiline` property to `True`. This lets it accept paragraph-style input. Set it to `False` to disable it:

    ```python
    from PyPDFForm import PdfWrapper

    form = PdfWrapper("sample_template.pdf")

    form.widgets["test"].multiline = True

    form.fill(
        {
            "test": "test_1\ntest_1",
            "check": True,
            "test_2": "test_2\ntest_2",
            "check_2": False,
            "test_3": "test_3\ntest_3",
            "check_3": True,
        },
    )

    form.write("output.pdf")
    ```
=== "CLI"
    Set `multiline` to `true` for fields that should accept paragraph-style input:

    === "data.yaml"
        ```yaml
        test:
          multiline: true
        ```
    === "Command"
        ```shell
        pypdfform update field sample_template.pdf -f data.yaml -o output.pdf
        ```

## Change checkbox/radio button size

=== "Library"
    You can change the size of a checkbox or a group of radio buttons using a numeric value:

    ```python
    from PyPDFForm import PdfWrapper

    form = PdfWrapper("sample_template.pdf")

    form.widgets["check"].size = 50
    form.widgets["check_2"].size = 40
    form.widgets["check_3"].size = 60

    form.fill(
        {
            "check": True,
            "check_2": True,
            "check_3": True,
        },
    )

    form.write("output.pdf")
    ```
=== "CLI"
    Set each checkbox's size, or each radio button group's size, in YAML:

    === "data.yaml"
        ```yaml
        check:
          size: 50
        check_2:
          size: 40
        check_3:
          size: 60
        ```
    === "Command"
        ```shell
        pypdfform update field sample_template.pdf -f data.yaml -o output.pdf
        ```

## Change dropdown field choices

A selected option stays selected if the new choices have an option with the same export value, even at another position. Otherwise, no option is selected. If a parent field would then give the field its value, writing the change raises an error, unless `fill()` gives the field a new value or `remove_fields()` removes it.

=== "Library"
    To modify the options available in a dropdown field, assign a new list of strings to the `.choices` attribute of the corresponding field. For example, the following snippet updates the `dropdown_1` field in [this PDF form](pdfs/sample_template_with_dropdown.pdf) with a new set of choices:

    === "Default Export Values"
        ```python
        from PyPDFForm import PdfWrapper

        form = PdfWrapper("sample_template_with_dropdown.pdf")

        form.widgets["dropdown_1"].choices = ["", "apple", "banana", "cherry", "dates"]

        form.write("output.pdf")
        ```
    === "Custom Export Values"
        If the export values should differ from the displayed options, specify a list of tuples for the `.choices` attribute. The first value of each tuple is the displayed option, and the second value is the export value:

        ```python
        from PyPDFForm import PdfWrapper

        form = PdfWrapper("sample_template_with_dropdown.pdf")

        form.widgets["dropdown_1"].choices = [
            ("", "blank_export_value"),
            ("apple", "apple_export_value"),
            ("banana", "banana_export_value"),
            ("cherry", "cherry_export_value"),
            ("dates", "dates_export_value"),
        ]

        form.write("output.pdf")
        ```

        Reading `.choices` returns a tuple in the same format: a string for each option whose displayed text and export value are equal, and a tuple for each option where they differ.
=== "CLI"
    Put the replacement dropdown choices in YAML. Use strings for default export values or two-item sequences for custom export values:

    === "data.yaml"
        ```yaml
        dropdown_1:
          choices: ['', apple, banana, cherry, dates]
        ```
    === "custom_export.yaml"
        ```yaml
        dropdown_1:
          choices:
            - ['', blank_export_value]
            - [apple, apple_export_value]
            - [banana, banana_export_value]
            - [cherry, cherry_export_value]
            - [dates, dates_export_value]
        ```
    === "Command"
        ```shell
        pypdfform update field sample_template_with_dropdown.pdf -f data.yaml -o output.pdf
        ```

## Change dropdown field font

=== "Library"
    Before changing a dropdown field's font, you must first [register](font.md) the desired font.

    After registration, you can apply the registered font to any dropdown field:

    ```python
    from PyPDFForm import PdfWrapper

    form = PdfWrapper("sample_template_with_dropdown.pdf")

    form.widgets["dropdown_1"].font = "your_registered_font"

    form.write("output.pdf")
    ```

    Reading `font` gives the name the PDF uses for the dropdown field's font, such as `/Helv`. A font of the PDF whose name isn't UTF-8, such as `/#BA#DA`, gets a new name such as `/F1` when the PDF is opened, so fields keep their fonts when the PDF is written. Assigning a name the PDF already uses for one of its fonts selects that font, even when a registered font has the same name. Otherwise, the name of a registered font or a font in the PDF, as [`fonts`](font.md#get-registered-fonts) lists them, selects that font. Any other name starting with `/` is written as it is, and must be the name of a font resource of the PDF, such as `/Helv`. Assigning the font the field already uses keeps it, even when the PDF writes it without a `/`, such as `Courier`, or a registered font has the same name. Any other name raises an [`InvalidInputError`](basic.md#handle-errors) when the changes are written.

=== "CLI"
    In the CLI, provide a `.ttf` file path for the dropdown field's `font` value:

    === "data.yaml"
        ```yaml
        dropdown_1:
          font: path_to_a_ttf_file
        ```
    === "Command"
        ```shell
        pypdfform update field sample_template_with_dropdown.pdf -f data.yaml -o output.pdf
        ```

## Change dropdown field font size

=== "Library"
    You can change a dropdown field's font size using a numeric value in PyPDFForm:

    ```python
    from PyPDFForm import PdfWrapper

    form = PdfWrapper("sample_template_with_dropdown.pdf")

    form.widgets["dropdown_1"].font_size = 30

    form.write("output.pdf")
    ```

    Reading `font_size` gives the dropdown field's current font size. A size of `0` means the text is sized to fit the field.

=== "CLI"
    Set the dropdown field's `font_size` in YAML:

    === "data.yaml"
        ```yaml
        dropdown_1:
          font_size: 30
        ```
    === "Command"
        ```shell
        pypdfform update field sample_template_with_dropdown.pdf -f data.yaml -o output.pdf
        ```

## Change dropdown field font color

=== "Library"
    You can change a dropdown field's font color using an RGB `tuple`:

    ```python
    from PyPDFForm import PdfWrapper

    form = PdfWrapper("sample_template_with_dropdown.pdf")

    form.widgets["dropdown_1"].font_color = (1, 0, 0)

    form.write("output.pdf")
    ```

    Reading `font_color` gives the dropdown field's current font color as an RGB `tuple`. A gray or CMYK color in the PDF is converted to RGB.

=== "CLI"
    Express the dropdown field's RGB font color as a three-item YAML sequence:

    === "data.yaml"
        ```yaml
        dropdown_1:
          font_color: [1, 0, 0]
        ```
    === "Command"
        ```shell
        pypdfform update field sample_template_with_dropdown.pdf -f data.yaml -o output.pdf
        ```

## Change field name

PyPDFForm lets you rename existing fields by updating their keys.

=== "Library"
    === "Update Multiple Fields"
        To change the key of the first text field from `test` to `test_text` and the second text field from `test_2` to `test_text_2` in [this PDF](pdfs/sample_template.pdf), use:

        ```python
        from PyPDFForm import PdfWrapper

        form = (
            PdfWrapper("sample_template.pdf")
            .update_widget_key("test", "test_text")
            .update_widget_key("test_2", "test_text_2")
        )
        form.commit_widget_key_updates()

        form.write("output.pdf")
        ```
    === "Using Index for Fields with the Same Key"
        If multiple fields share the same key, use the `index` parameter to choose which one to update. For example, to change the second row's text field from `Description[0]` to `Description[1]` in [this PDF](pdfs/733.pdf), use:

        ```python
        from PyPDFForm import PdfWrapper

        form = PdfWrapper("733.pdf").update_widget_key(
            "Description[0]", "Description[1]", index=1
        )
        form.commit_widget_key_updates()

        form.write("output.pdf")
        ```

    `update_widget_key` only queues a rename. The renames happen when you call `commit_widget_key_updates`. If a rename breaks a rule below, an [`InvalidInputError`](basic.md#handle-errors), which is also a `ValueError`, is raised and nothing is renamed.

    These rules are checked right away, when you queue the rename:

    * **Empty new key:** A new key can't be empty.
    * **Index:** An index must be an integer that is at least 0. If it isn't an integer, the error is also a `TypeError` instead of a `ValueError`.

    These rules are checked when you commit:

    * **Old key:** The key must belong to a field.
    * **Widget at the index:** The key must have a widget at the index. This rule doesn't apply to radio groups.
    * **New key already used:** After all renames, a new key can't be the key of a field of another type. Otherwise, only one of them could be filled and changed by it. Fields of the same type can share a key, and are then filled and changed together. Two fields can also swap keys.
    * **Several widgets of one field:** Except in radio groups, you can't give the widgets of one field different new keys by index, because they share the field's name.

    Any valid index works for a radio group, because all its options are renamed together. If you rename a group more than once before committing, the last name is used. If a field of another type has the same key, such as a checkbox with the same short name, it keeps its key.

    If a button or link resets, submits, or hides a renamed field by name, it uses the new name. JavaScript isn't changed, so update scripts that use the old name.

=== "CLI"
    Provide the old field keys and their `new_key` values to `update rename`:

    === "Command-Line Options"
        Rename one field without creating a data file by identifying it with `--field`:

        ```shell
        pypdfform update rename sample_template.pdf \
            --field test \
            --new_key test_text \
            -o output.pdf
        ```
    === "Update Multiple Fields"
        === "data.yaml"
            ```yaml
            - test:
                new_key: test_text
            - test_2:
                new_key: test_text_2
            ```
        === "Command"
            ```shell
            pypdfform update rename sample_template.pdf -f data.yaml -o output.pdf
            ```
    === "Using Index for Fields with the Same Key"
        === "data.yaml"
            ```yaml
            - Description[0]:
                new_key: Description[1]
                index: 1
            ```
        === "Command"
            ```shell
            pypdfform update rename 733.pdf -f data.yaml -o output.pdf
            ```

## Change field editability

=== "Library"
    The `readonly` property of each form field controls its editability. Setting `readonly` to `True` makes the field read-only, while setting it to `False` makes it editable. The following example makes different form fields editable in [this PDF form](pdfs/sample_template_with_dropdown.pdf) after they have been made read-only:

    ```python
    from PyPDFForm import PdfWrapper

    form = PdfWrapper("sample_template_with_dropdown.pdf")

    form.fill(
        {
            "test_1": "test_1",
            "test_2": "test_2",
            "test_3": "test_3",
            "check_1": True,
            "check_2": True,
            "check_3": True,
            "radio_1": 1,
            "dropdown_1": 0,
        },
        readonly=True,
    )
    form.widgets["test_2"].readonly = False  # text
    form.widgets["check_3"].readonly = False  # checkbox
    form.widgets["radio_1"].readonly = False  # radio button group
    form.widgets["dropdown_1"].readonly = False  # dropdown

    form.write("output.pdf")
    ```
=== "CLI"
    The following example starts with a filled, read-only form and then makes selected fields editable again by setting `readonly` to `false`:

    === "fill.yaml"
        ```yaml
        test_1: test_1
        test_2: test_2
        test_3: test_3
        check_1: true
        check_2: true
        check_3: true
        radio_1: 1
        dropdown_1: 0
        ```
    === "editable.yaml"
        ```yaml
        test_2:
          readonly: false
        check_3:
          readonly: false
        radio_1:
          readonly: false
        dropdown_1:
          readonly: false
        ```
    === "Command"
        ```shell
        pypdfform fill sample_template_with_dropdown.pdf -f fill.yaml -o readonly.pdf --readonly
        pypdfform update field readonly.pdf -f editable.yaml -o output.pdf
        ```

## Change field visibility

=== "Library"
    The `hidden` property of each form field controls its visibility. Setting `hidden` to `True` hides the field, while setting it to `False` makes it visible:

    ```python
    from PyPDFForm import PdfWrapper

    form = PdfWrapper("sample_template.pdf")
    form.widgets["test"].hidden = True

    form.write("output.pdf")
    ```
=== "CLI"
    Set `hidden` to `true` or `false` for the fields whose visibility should change:

    === "data.yaml"
        ```yaml
        test:
          hidden: true
        ```
    === "Command"
        ```shell
        pypdfform update field sample_template.pdf -f data.yaml -o output.pdf
        ```

## Remove form fields

Removing a parent widget also removes the fields below it, even if they appear earlier on the page. You can also remove fields that aren't on any page, such as hidden fields. Removing a field doesn't guarantee that its data is erased from the PDF file, so don't use it to redact information. Reset, submit, and hide actions no longer name removed fields. An action left with no field to act on does nothing, and is removed unless other actions run with it. JavaScript that names them isn't changed.

In a damaged PDF, the parent fields of a field can loop back on themselves, for example when two fields are each other's parent. If that's the case for any field to remove, no fields are removed: `remove_fields()` raises an [`UnsupportedFeatureError`](basic.md#handle-errors), which is also a `ValueError`, and the CLI exits with an error without writing a PDF.

=== "Library"
    Use `PdfWrapper.remove_fields()` to remove form fields by their keys. Pass the keys as a list or another iterable of strings, not as a single string. Keys that match no field are ignored:

    ```python
    from PyPDFForm import PdfWrapper

    form = PdfWrapper("sample_template.pdf")
    form.remove_fields(["test", "test_2", "check_2"])

    form.write("output.pdf")
    ```
=== "CLI"
    Repeat `--field` for each form field to remove:

    ```shell
    pypdfform remove field sample_template.pdf \
        --field test \
        --field test_2 \
        --field check_2 \
        -o output.pdf
    ```
