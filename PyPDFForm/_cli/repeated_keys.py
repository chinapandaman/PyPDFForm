"""
Find the signature fields that the data of `pypdfform fill` gives twice.

YAML and JSON parsers keep the last value of a repeated key, and so does a
mapping of command-line options, so a repeated signature field would be
signed with whichever digital ID came last, or drawn instead, without an
error. So the keys of signature fields, and the keys in their nested entries,
such as `path` and `draw_on_page`, are checked as the data is parsed, before
a repeat is lost. Other keys keep the last value, as the parsers give it.

The fields are signed in the order of the data. Resolving a YAML merge
(`<<`) puts its keys first, the last mapping of a merged sequence first, and
PyYAML 6.0.4 and later drop an alias merged again, where 6.0.3 repeats its
keys. So the YAML is read as it is written, before its merges are resolved:
the keys of a merge are where the merge is, a mapping merged again gives
nothing more, and the data's keys are put in that order. PyYAML 6.0.3
resolves every merge of a mapping, and 6.0.4 and later only the last, so a
mapping can give `<<` only once where it merges a signature field or is in
the entry of one.
"""

import json
from collections.abc import Collection, Iterator
from typing import IO, Any

import yaml

from .internals import quote_key

# what _key gives for a key that isn't a scalar, such as a mapping, which
# constructing the mapping rejects
_NOT_SCALAR = object()
_MERGE = "tag:yaml.org,2002:merge"
# the tag of `=`, which resolving a mapping's merges makes a string
_VALUE = "tag:yaml.org,2002:value"
# the tag of a plain mapping; a set (`!!set`) is a mapping node too, which
# constructs a set, so validation rejects it as it is
_MAP = "tag:yaml.org,2002:map"


def load_yaml(
    stream: str | IO[str], unique: Collection[str], key: str | None = None
) -> tuple[Any, list[str]]:
    """
    Parses YAML as `yaml.safe_load` does, finding repeated signature fields.

    Without `key`, the YAML is fill data, and a repeat of a key in `unique`,
    such as through a merge (`<<`), or of a key in the nested entry of one,
    is found, as `describe_repeats` describes them. Then the data's keys are
    in the order the YAML gives them, as `_given` reads them. With
    `key`, the YAML is the value of that field alone, as a command-line
    option gives it, and a repeat in its nested entry is found when `key` is
    in `unique`. Only plain mappings are read so: anything else, such as a
    set (`!!set`), which is a mapping node too, is constructed as it is, for
    validation to reject.

    Args:
        stream (str | IO[str]): The YAML.
        unique (Collection[str]): The keys of the signature fields.
        key (str | None): The field that the YAML is the value of, or None
            for fill data. Defaults to None.

    Returns:
        tuple[Any, list[str]]: The data, and a description of each repeat.

    Raises:
        yaml.YAMLError: If the YAML can't be parsed, as `yaml.safe_load`
            raises it.
    """
    loader = yaml.SafeLoader(stream)
    try:
        node = loader.get_single_node()
        if node is None:
            return None, []
        problems = []
        names = None
        # read before constructing, which resolves the merges: that changes
        # the order, and drops repeats in a way that depends on PyYAML's
        # version
        if unique and key is None and _is_map(node):
            given, merges_again = _given(loader, node)
            names = [name for name, _ in given]
            entries: dict[str, list] = {}
            for name, value_node in given:
                if name in unique and _is_map(value_node):
                    entries.setdefault(name, []).extend(_repeated(loader, value_node))
            problems = describe_repeats(
                _repeated_names(names),
                entries,
                unique,
                _merged_signatures(loader, node, unique) if merges_again else (),
            )
        elif key in unique and _is_map(node):
            problems = describe_repeats([], {key: _repeated(loader, node)}, unique)
        data = loader.construct_document(node)
    finally:
        loader.dispose()
    if names is not None:
        # a plain mapping constructs a dict, whose keys are put in this order,
        # and any other key, which there isn't, after them
        ordered = {name: data[name] for name in names if name in data}
        ordered.update(data)
        data = ordered
    return data, problems


def load_json(file: IO[str], unique: Collection[str]) -> tuple[Any, list[str]]:
    """
    Parses JSON fill data as `json.load` does, finding repeated signature fields.

    A repeat of a key in `unique`, or of a key in the nested entry of one,
    is found, as `describe_repeats` describes them.

    Args:
        file (IO[str]): The JSON file.
        unique (Collection[str]): The keys of the signature fields.

    Returns:
        tuple[Any, list[str]]: The data, and a description of each repeat.

    Raises:
        ValueError: If the JSON can't be parsed, as `json.load` raises it.
    """
    # each object with a repeated key, and those keys, by the object's id;
    # holding the object keeps its id from being given to another one
    repeats: dict[int, tuple[dict, list[str]]] = {}

    def collect(pairs: list[tuple[str, Any]]) -> dict:
        # a dict keeps the last value of a key where the key first is
        result = dict(pairs)
        if repeated := _repeated_names([name for name, _ in pairs]):
            repeats[id(result)] = (result, repeated)
        return result

    data = json.load(file, object_pairs_hook=collect)
    if not unique or not isinstance(data, dict):
        return data, []

    entries = {
        name: repeats[id(value)][1]
        for name, value in data.items()
        if name in unique and id(value) in repeats
    }
    top = repeats[id(data)][1] if id(data) in repeats else []
    return data, describe_repeats(top, entries, unique)


def load_options(
    pairs: list[tuple[str, str]], unique: Collection[str]
) -> tuple[dict, list[str]]:
    """
    Parses field options, finding repeated signature fields.

    Each value is parsed as `load_yaml` parses the value of its field. A
    repeat of a name in `unique`, or of a key in the nested entry of one, is
    found, as `describe_repeats` describes them, each once.

    Args:
        pairs (list[tuple[str, str]]): The name and value of each option.
        unique (Collection[str]): The keys of the signature fields.

    Returns:
        tuple[dict, list[str]]: The value of each name, the last one given,
            and a description of each repeat.

    Raises:
        yaml.YAMLError: If a value can't be parsed.
    """
    data = {}
    problems = describe_repeats(
        _repeated_names([name for name, _ in pairs]), {}, unique
    )
    for name, value in pairs:
        data[name], found = load_yaml(value, unique, name)
        problems += found
    # a signature field given twice with the same entry repeats its problems
    return data, list(dict.fromkeys(problems))


def describe_repeats(
    repeated: list,
    entries: dict[str, list],
    unique: Collection[str],
    merged: Collection = (),
) -> list[str]:
    """
    Describes the repeated signature fields, and the repeats in their entries.

    Args:
        repeated (list): The keys of the data that it gives more than once,
            of which those in `unique` are described.
        entries (dict[str, list]): The keys that the nested entry of each
            signature field gives more than once, `<<` included.
        unique (Collection[str]): The keys of the signature fields.
        merged (Collection): The signature fields that a mapping with more
            than one `<<` merges, as `_merged_signatures` finds them.
            Defaults to none.

    Returns:
        list[str]: The descriptions, such as `signature field 'signature' is
            given more than once`, with keys as `quote_key` writes them.
    """
    return [
        *(
            f"signature field {quote_key(name)} is given more than once"
            for name in repeated
            if name in unique
        ),
        *(
            f"{quote_key(each)} is given more than once in the entry of signature "
            f"field {quote_key(name)}"
            for name, names in entries.items()
            for each in dict.fromkeys(names)
        ),
        *(
            f"'<<' is given more than once in a mapping that merges signature "
            f"field {quote_key(name)}"
            for name in merged
        ),
    ]


def _given(loader: yaml.SafeLoader, node: yaml.MappingNode) -> tuple[list[tuple], bool]:
    """
    Lists the entries of a YAML mapping in the order it gives them.

    A merge (`<<`) gives the entries of its mapping, or of each mapping of its
    sequence in turn, where it is, as many merges as the mapping has. A
    mapping is read once, so merging an alias again, or a mapping that merges
    itself, gives nothing more, and the work stays linear. Nothing changes,
    and merges that constructing the mapping rejects are left to it.

    Args:
        loader (yaml.SafeLoader): The loader that composed the mapping.
        node (yaml.MappingNode): The mapping, before its merges are resolved.

    Returns:
        tuple[list[tuple], bool]: The key of each entry but the merges, as
            `_key` gives it, and its value node, leaving out keys that aren't
            scalars; and whether the mapping, or one it merges, gives `<<`
            more than once.

    Raises:
        yaml.YAMLError: If a key can't be constructed.
    """
    given = []
    # the mappings read so far, by their id; each is held by the document
    read: set[int] = set()
    merges_again = False

    def entries(mappings: list) -> Iterator[tuple[yaml.Node, yaml.Node]]:
        # the entries of each mapping not read yet, marked when reached
        nonlocal merges_again
        for mapping in mappings:
            if id(mapping) not in read:
                read.add(id(mapping))
                merges = sum(key.tag == _MERGE for key, _ in mapping.value)
                merges_again = merges_again or merges > 1
                yield from mapping.value

    # the merges being read, the innermost last, so nesting needs no recursion
    stack = [entries([node])]
    while stack:
        entry = next(stack[-1], None)
        if entry is None:
            stack.pop()
        elif entry[0].tag == _MERGE:
            stack.append(entries(_sources(entry[1])))
        elif (name := _key(loader, entry[0])) is not _NOT_SCALAR:
            given.append((name, entry[1]))
    return given, merges_again


def _repeated(loader: yaml.SafeLoader, node: yaml.MappingNode) -> list:
    """
    Finds the keys that a YAML mapping gives more than once, as `_given` reads it.

    `<<` counts too, when the mapping or one it merges gives it more than
    once.

    Args:
        loader (yaml.SafeLoader): The loader that composed the mapping.
        node (yaml.MappingNode): The mapping.

    Returns:
        list: Each key given more than once, once, in order, then `<<`.

    Raises:
        yaml.YAMLError: If a key can't be constructed.
    """
    given, merges_again = _given(loader, node)
    repeated = _repeated_names([name for name, _ in given])
    return [*repeated, "<<"] if merges_again else repeated


def _merged_signatures(
    loader: yaml.SafeLoader, node: yaml.MappingNode, unique: Collection[str]
) -> list:
    """
    Finds the signature fields that a mapping with more than one `<<` merges.

    The mapping is the fill data or one it merges. Each mapping is read once,
    after the mappings it merges, and keeps only the signature fields it
    gives, so the work stays linear in the YAML.

    Args:
        loader (yaml.SafeLoader): The loader that composed the mapping.
        node (yaml.MappingNode): The fill data.
        unique (Collection[str]): The keys of the signature fields.

    Returns:
        list: Each such field once, in the order found.

    Raises:
        yaml.YAMLError: If a key can't be constructed.
    """
    # the signature fields that each mapping gives with its merges, by id
    gives: dict[int, dict] = {}
    entered: set[int] = set()
    found: dict = {}
    # each mapping, then again once the mappings it merges are read
    stack: list[tuple[yaml.MappingNode, bool]] = [(node, False)]
    while stack:
        mapping, merged_read = stack.pop()
        merges = [value for key, value in mapping.value if key.tag == _MERGE]
        if not merged_read:
            if id(mapping) not in entered:
                entered.add(id(mapping))
                stack.append((mapping, True))
                stack.extend(
                    (source, False) for value in merges for source in _sources(value)
                )
            continue
        # a mapping that merges itself gives nothing to itself
        merged = {
            name: None
            for value in merges
            for source in _sources(value)
            for name in gives.get(id(source), {})
        }
        if len(merges) > 1:
            found.update(merged)
        own = {
            name: None
            for key, _ in mapping.value
            if key.tag != _MERGE and (name := _key(loader, key)) in unique
        }
        gives[id(mapping)] = {**merged, **own}
    return list(found)


def _is_map(node: yaml.Node) -> bool:
    """
    Tells whether a YAML node is a plain mapping, which constructs a dict.

    Args:
        node (yaml.Node): The node.

    Returns:
        bool: Whether it is a mapping node with the mapping tag.
    """
    return isinstance(node, yaml.MappingNode) and node.tag == _MAP


def _sources(value: yaml.Node) -> list[yaml.MappingNode]:
    """
    Lists the mappings that a merge (`<<`) gives, in order.

    Constructing the document rejects a merge of anything else.

    Args:
        value (yaml.Node): The merge's value, a mapping or a sequence of them.

    Returns:
        list[yaml.MappingNode]: The mappings.
    """
    values = value.value if isinstance(value, yaml.SequenceNode) else [value]
    return [each for each in values if isinstance(each, yaml.MappingNode)]


def _repeated_names(names: list) -> list:
    """
    Finds the names that a list has more than once.

    Args:
        names (list): The names.

    Returns:
        list: Each name it has more than once, once, in order.
    """
    seen = set()
    # a dict, to keep the order of the first repeats in linear time
    repeated: dict = {}
    for name in names:
        if name in seen:
            repeated[name] = None
        seen.add(name)
    return list(repeated)


def _key(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    """
    Constructs the key of a YAML mapping entry, when it is a scalar.

    The loader keeps what it constructs, so constructing the document gives
    the same key. The merges of its mapping needn't be resolved.

    Args:
        loader (yaml.SafeLoader): The loader that composed the key.
        node (yaml.Node): The key.

    Returns:
        Any: The key, or `_NOT_SCALAR` if it isn't a scalar.

    Raises:
        yaml.YAMLError: If the key can't be constructed.
    """
    if not isinstance(node, yaml.ScalarNode):
        return _NOT_SCALAR
    if node.tag == _VALUE:
        # resolving the merges makes it a string, as constructing does
        return node.value
    return loader.construct_object(node)
