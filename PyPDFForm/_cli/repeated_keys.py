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
nothing more, and the data's keys are put in that order.
"""

import json
from collections.abc import Collection, Iterator
from typing import IO, Any

import yaml

# what _key gives for a key that isn't a scalar, such as a mapping, which
# constructing the mapping rejects
_NOT_SCALAR = object()
_MERGE = "tag:yaml.org,2002:merge"
# the tag of `=`, which resolving a mapping's merges makes a string
_VALUE = "tag:yaml.org,2002:value"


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
    in `unique`.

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
        if unique and key is None and isinstance(node, yaml.MappingNode):
            given = _given(loader, node)
            names = [name for name, _ in given]
            entries: dict[str, list] = {}
            for name, value_node in given:
                if name in unique and isinstance(value_node, yaml.MappingNode):
                    entries.setdefault(name, []).extend(_repeated(loader, value_node))
            problems = describe_repeats(_repeated_names(names), entries, unique)
        elif key in unique and isinstance(node, yaml.MappingNode):
            problems = describe_repeats([], {key: _repeated(loader, node)}, unique)
        data = loader.construct_document(node)
    finally:
        loader.dispose()
    if names is not None:
        # a mapping node constructs a dict, whose keys are put in this order,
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
        result: dict = {}
        repeated: list[str] = []
        for name, value in pairs:
            if name in result and name not in repeated:
                repeated.append(name)
            result[name] = value
        if repeated:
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


def describe_repeats(
    repeated: list, entries: dict[str, list], unique: Collection[str]
) -> list[str]:
    """
    Describes the repeated signature fields, and the repeats in their entries.

    Args:
        repeated (list): The keys of the data that it gives more than once,
            of which those in `unique` are described.
        entries (dict[str, list]): The keys that the nested entry of each
            signature field gives more than once.
        unique (Collection[str]): The keys of the signature fields.

    Returns:
        list[str]: The descriptions, such as `signature field 'signature' is
            given more than once`, with field names as given.
    """
    return [
        *(
            f"signature field '{name}' is given more than once"
            for name in repeated
            if name in unique
        ),
        *(
            f"'{each}' is given more than once in the entry of signature field '{name}'"
            for name, names in entries.items()
            for each in dict.fromkeys(names)
        ),
    ]


def _given(loader: yaml.SafeLoader, node: yaml.MappingNode) -> list[tuple]:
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
        list[tuple]: The key of each entry but the merges, as `_key` gives
            it, and its value node, leaving out keys that aren't scalars.

    Raises:
        yaml.YAMLError: If a key can't be constructed.
    """
    given = []
    # the mappings read so far, by their id; each is held by the document
    read: set[int] = set()

    def entries(mappings: list) -> Iterator[tuple[yaml.Node, yaml.Node]]:
        # the entries of each mapping not read yet, marked when reached
        for mapping in mappings:
            if isinstance(mapping, yaml.MappingNode) and id(mapping) not in read:
                read.add(id(mapping))
                yield from mapping.value

    # the merges being read, the innermost last, so nesting needs no recursion
    stack = [entries([node])]
    while stack:
        entry = next(stack[-1], None)
        if entry is None:
            stack.pop()
        elif entry[0].tag == _MERGE:
            value = entry[1]
            sources = value.value if isinstance(value, yaml.SequenceNode) else [value]
            stack.append(entries(sources))
        elif (name := _key(loader, entry[0])) is not _NOT_SCALAR:
            given.append((name, entry[1]))
    return given


def _repeated(loader: yaml.SafeLoader, node: yaml.MappingNode) -> list:
    """
    Finds the keys that a YAML mapping gives more than once, as `_given` reads it.

    Args:
        loader (yaml.SafeLoader): The loader that composed the mapping.
        node (yaml.MappingNode): The mapping.

    Returns:
        list: Each key given more than once, once, in order.

    Raises:
        yaml.YAMLError: If a key can't be constructed.
    """
    return _repeated_names([name for name, _ in _given(loader, node)])


def _repeated_names(names: list) -> list:
    """
    Finds the names that a list has more than once.

    Args:
        names (list): The names.

    Returns:
        list: Each name it has more than once, once, in order.
    """
    seen = set()
    repeated = []
    for name in names:
        if name in seen and name not in repeated:
            repeated.append(name)
        seen.add(name)
    return repeated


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
