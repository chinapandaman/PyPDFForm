"""
Create the wrapper of a merged PDF for `PdfArray.merge`, which the Merge
multiple PDFs section of the Other utilities page describes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Self

from ..pdf.versions import (
    can_need_newer_version,
    get_catalog_version,
    get_kept_versions,
    get_newest_version,
    get_older_version,
    get_output_version,
    get_version,
    set_version,
)
from .font import FontMethods

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .core import WrapperCore


class MergeMethods(FontMethods):
    """
    The methods that create the wrapper of a merged PDF.

    They register the fonts of the merged wrappers on it through `FontMethods`.
    """

    def _from_merged(
        self,
        stream: bytes,
        fonts_without_metrics: dict[str, bytes],
        encryption: bytes | None,
        inputs: Sequence[WrapperCore],
        streams: Sequence[bytes],
    ) -> Self:
        """
        Creates a wrapper of a merged PDF whose content starts with this wrapper's.

        The new wrapper uses this wrapper's user parameters and inherits its
        registered custom fonts, as `_register_fonts` describes. Its PDF
        version comes from `_set_merged_versions`.

        Args:
            stream (bytes): The merged PDF.
            fonts_without_metrics (dict[str, bytes]): The TTF stream of each
                font of the merged PDF that still needs metrics in `read()`, by
                its resource name.
            encryption (bytes | None): The encryption that `read()` encrypts
                the merged PDF with, as `get_encryption` gives it, or None.
            inputs (Sequence[PdfWrapper]): The merged wrappers that aren't
                empty, starting with this one or a copy of it.
            streams (Sequence[bytes]): The PDF of each input, as `_read()`
                gives it.

        Returns:
            PdfWrapper: The new wrapper.
        """

        # Reading the title must apply edits only to the merge copy.
        result = self.__class__(
            # pypdf writes its default header, %PDF-1.3
            set_version(
                stream,
                get_version(stream),
                get_newest_version(
                    [each._recorded_version() for each in inputs]  # noqa: SLF001 # pylint: disable=W0212
                ),
            ),
            **{
                name: getattr(inputs[0], name, default)
                for name, default in self.USER_PARAMS
            },
        )
        result._encryption = encryption  # noqa: SLF001 # pylint: disable=W0212

        self._register_fonts(
            result,
            self._font_resources,
            self._font_register_events,
            fonts_without_metrics,
        )
        result._set_merged_versions(inputs, streams)  # noqa: SLF001 # pylint: disable=W0212

        return result

    def _set_merged_versions(
        self, inputs: Sequence[WrapperCore], streams: Sequence[bytes]
    ) -> None:
        """
        Sets the PDF version and baseline of this wrapper of a merged PDF.

        Only what the merged PDF contains counts. Usually, the version is the
        newest one the inputs recorded, which the header already has. The
        baseline is the newest version the inputs' own content needed, so
        `read()` still raises the version for features added later.

        That doesn't work when an input's header is older than its own
        content needs, such as after `change_version`. Its baseline would hide
        features added to the other inputs. Then each input gets its own
        version, the way its own `read()` would find it, but only for what
        this wrapper's `read()` keeps of it:

        - `read()`'s final steps run first, with this wrapper's settings,
          which are the first input's. So an appearance they remove doesn't
          count.
        - `get_kept_versions` then scans what is kept of each input.
        - Each input's baseline covers only what is kept of it, so content
          that the merge drops doesn't hide later features.

        This reads every input again, so it only runs in this case.

        Args:
            inputs (Sequence[PdfWrapper]): The merged wrappers that aren't
                empty.
            streams (Sequence[bytes]): The PDF of each input, as `_read()`
                gives it.
        """

        # pylint: disable=W0212
        recorded = [each._recorded_version() for each in inputs]  # noqa: SLF001
        version = get_newest_version(recorded)
        baseline = get_newest_version(
            [each._baseline_version for each in inputs]  # noqa: SLF001
        )
        if (
            can_need_newer_version(version)
            and get_newest_version([version, baseline]) != version
        ):
            kept_versions = get_kept_versions(
                self._egress(self._stream),
                streams,
                self.need_appearances,
            )
            versions = []
            baselines = []
            for each, stream, each_version, kept in zip(
                inputs, streams, recorded, kept_versions, strict=True
            ):
                own_baseline = each._baseline_version  # noqa: SLF001
                covered = get_newest_version(
                    [own_baseline, get_catalog_version(stream)]
                )
                versions.append(get_output_version(each_version, covered, kept))
                baselines.append(get_older_version(kept, own_baseline))
            version = get_newest_version(versions)
            baseline = get_newest_version(baselines)
            self._stream = set_version(self._stream, get_version(self._stream), version)
            self._version = version

        if can_need_newer_version(version):
            self._baseline_version = baseline
