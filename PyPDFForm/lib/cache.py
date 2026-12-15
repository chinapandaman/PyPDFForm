# -*- coding: utf-8 -*-
"""
Share the cost of cached PDF, font and image data across the process.

A cached function's result must have its final size at insertion. Images
are decoded first. For page groups, `get_page` accounts for each addition.
Keys include the input bytes, so changing a file or a wrapper's stream
leaves the old result eligible for eviction but can't return it for new data.
"""

from collections import OrderedDict, deque
from collections.abc import Callable
from functools import wraps
from gc import get_referents
from io import BytesIO
from sys import getsizeof
from threading import RLock
from types import FunctionType, ModuleType
from typing import Any, ParamSpec, TypeVar

from PIL import Image

from .middleware.rules import Boolean

_BYTE_LIMIT = 32 * 1024 * 1024
_ENTRY_LIMIT = 8
_P = ParamSpec("_P")
_T = TypeVar("_T")


def _entry_size(*objects: Any) -> int:
    """
    Charge each object once per entry, including nested key and result data.

    Walk iteratively since a reader can contain cycles. Classes, functions
    and modules are shared code. BytesIO can share a buffer with its input,
    so charge the full buffer even when Python reports only the handle.
    Pillow stores decoded pixels outside the Python heap.
    """
    pending = list(objects)
    seen = set()
    size = 0
    while pending and size <= _BYTE_LIMIT:
        obj = pending.pop()
        if id(obj) in seen or isinstance(obj, (type, FunctionType, ModuleType)):
            continue
        seen.add(id(obj))
        size += getsizeof(obj)
        if isinstance(obj, BytesIO) and not obj.closed:
            size += len(obj.getvalue())
        if isinstance(obj, Image.Image):
            size += 4 * obj.width * obj.height
        pending.extend(get_referents(obj))
    return size


class _Cache:
    """Keep recent results in order of use, with a shared byte limit."""

    def __init__(self) -> None:
        super().__init__()
        self.lock = RLock()
        self.enabled = True
        self.generation = 0
        self.entries: OrderedDict[tuple, tuple[Any, int]] = OrderedDict()
        self.first_requests: deque[int] = deque(maxlen=_ENTRY_LIMIT)
        self.size = 0

    def set_enabled(self, enabled: bool) -> None:
        """Change the setting and clear entries atomically when disabling."""
        with self.lock:
            self.enabled = enabled
            if not enabled:
                self.clear()

    def clear(self) -> None:
        """Discard entries and invalidate outstanding misses."""
        with self.lock:
            self.generation += 1
            self.entries.clear()
            self.first_requests.clear()
            self.size = 0

    def get(
        self, key: tuple, build: Callable[[], _T], *, on_repeat: bool = False
    ) -> _T:
        """
        Build outside the lock. A clear during the build wins.

        With on_repeat, remember only a hash on the first miss so one-off
        outputs cannot evict a template. A collision can admit an entry
        early, but hits always compare the full key.
        """
        with self.lock:
            generation = self.generation
            store = self.enabled
            if store and key in self.entries:
                self.entries.move_to_end(key)
                return self.entries[key][0]

            if store and on_repeat:
                fingerprint = hash(key)
                if fingerprint in self.first_requests:
                    self.first_requests.remove(fingerprint)
                else:
                    self.first_requests.append(fingerprint)
                    store = False

        result = build()
        if store:
            size = _entry_size(key, result)
            with self.lock:
                if (
                    generation == self.generation
                    and size <= _BYTE_LIMIT
                    and key not in self.entries
                ):
                    self._insert(key, result, size)
        return result

    def get_page(self, key: tuple, index: int, build: Callable[[], bytes]) -> bytes:
        """
        Keep one entry per source and registered font set, with pages by index.

        The caller serializes builds for a source. A clear or eviction can
        still happen during a build, so look up the group again afterwards.
        Charge the source once and each immutable page as it arrives. The
        index map is cache bookkeeping, like the outer ordered dictionary.
        """
        with self.lock:
            generation = self.generation if self.enabled else None
            entry = self.entries.get(key) if self.enabled else None
            if entry is not None and index in entry[0]:
                self.entries.move_to_end(key)
                return entry[0][index]

        page = build()
        with self.lock:
            if generation == self.generation:
                entry = self.entries.get(key)
                pages, size = entry if entry is not None else ({}, _entry_size(key))
                size += getsizeof(index) + getsizeof(page)
                if size <= _BYTE_LIMIT:
                    if entry is not None:
                        self.size -= self.entries.pop(key)[1]
                    pages[index] = page
                    self._insert(key, pages, size)
        return page

    def _insert(self, key: tuple, result: Any, size: int) -> None:
        """Evict first by function, then across all functions."""
        family = [other for other in self.entries if other[0] is key[0]]
        if len(family) == _ENTRY_LIMIT:
            self.size -= self.entries.pop(family[0])[1]
        while self.size + size > _BYTE_LIMIT:
            _, (_, removed) = self.entries.popitem(last=False)
            self.size -= removed
        self.entries[key] = result, size
        self.size += size


cache = _Cache()


def cached(function: Callable[_P, _T]) -> Callable[_P, _T]:
    """Cache a function by all its arguments, including keyword arguments."""

    @wraps(function)
    def call(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        key = (function, args, tuple(kwargs.items()))
        return cache.get(key, lambda: function(*args, **kwargs))

    return call


def clear_caches() -> None:
    """
    Release the process's cached PDF, font and image data.

    This leaves caching enabled if it was enabled. Live wrappers, page lists
    and operations can still hold data. Clearing doesn't securely erase it.
    """
    cache.clear()


def set_caching_enabled(enabled: bool) -> None:
    """
    Enable or disable caching of PDF, font and image data for this process.

    Caching starts enabled. Disabling also clears existing entries. All
    threads share the setting. Re-enabling starts with empty caches.

    Args:
        enabled (bool): Whether to reuse and store results.

    Raises:
        InvalidInputError: If enabled isn't a boolean. It is also a TypeError.
    """
    Boolean().check(enabled, "enabled")
    cache.set_enabled(enabled)
