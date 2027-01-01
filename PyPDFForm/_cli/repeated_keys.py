"""
Find the signature fields that the data of `pypdfform fill` gives twice.

YAML and JSON parsers keep the last value of a repeated key, and so does a
mapping of command-line options, so a repeated signature field would be
signed with whichever digital ID came last, or drawn instead, without an
error. So the keys of signature fields, and the keys in their nested entries,
such as `path` and `draw_on_page`, are checked as the data is parsed, before
a repeat is lost. Other keys keep the last value, as the parsers give it.
"""

import json
from collections.abc import Collection
from typing import IO, Any

import yaml

# what _key gives for a key that isn't a scalar, such as a mapping, which
# constructing the mapping rejects
_NOT_SCALAR = object()


def load_yaml(
    stream: str | IO[str], unique: Collection[str], key: str | None = None
) -> tuple[Any, list[str]]:
    """
    Parses YAML as `yaml.safe_load` does, finding repeated signature fields.

    Without `key`, the YAML is fill data, and a repeat of a key in `unique`,
    such as through a merge (`<<`), or of a key in the nested entry of one,
    is found, as `describe_repeats` describes them. With `key`, the YAML is
    the value of that field alone, as a command-line option gives it, and a
    repeat in its nested entry is found when `key` is in `unique`.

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
        if unique and key is None and isinstance(node, yaml.MappingNode):
            # finding the repeats resolves the merges, which can give entries
            repeated = _repeated_in(loader, node)
            entries: dict[str, list] = {}
            for key_node, value_node in node.value:
                name = _key(loader, key_node)
                if name in unique and isinstance(value_node, yaml.MappingNode):
                    entries.setdefault(name, []).extend(
                        _repeated_in(loader, value_node)
                    )
            problems = describe_repeats(repeated, entries, unique)
        elif key in unique and isinstance(node, yaml.MappingNode):
            problems = describe_repeats([], {key: _repeated_in(loader, node)}, unique)
        return loader.construct_document(node), problems
    finally:
        loader.dispose()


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
            f"'{each}' is given more than once in the entry of signature field "
            f"'{name}'"
            for name, names in entries.items()
            for each in dict.fromkeys(names)
        ),
    ]


def _repeated_in(loader: yaml.SafeLoader, node: yaml.MappingNode) -> list:
    """
    Finds the keys that a YAML mapping gives more than once.

    Merges (`<<`) are resolved first, as constructing the mapping resolves
    them, so a key that a merge also gives is repeated.

    Args:
        loader (yaml.SafeLoader): The loader that composed the mapping.
        node (yaml.MappingNode): The mapping.

    Returns:
        list: Each key given more than once, once, in order.

    Raises:
        yaml.YAMLError: If a merge or key can't be constructed.
    """
    loader.flatten_mapping(node)
    seen = set()
    repeated = []
    for key_node, _ in node.value:
        name = _key(loader, key_node)
        if name is _NOT_SCALAR:
            continue
        if name in seen and name not in repeated:
            repeated.append(name)
        seen.add(name)
    return repeated


def _key(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    """
    Constructs the key of a YAML mapping entry, when it is a scalar.

    The loader keeps what it constructs, so constructing the document gives
    the same key.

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
    return loader.construct_object(node)
