"""
Read the tokens of content streams with pikepdf, the operands of their
operations, and the kind of resource that each operator's name operand names.
"""

from collections.abc import Iterator
from re import compile as compile_pattern
from typing import NamedTuple

from pikepdf import Name, Page, Pdf, PdfError, Stream, Token, TokenFilter, TokenType

from ...core.pdf_names import (
    ColorSpace,
    ExtGState,
    Font,
    Form,
    Pattern,
    Properties,
    Shading,
    XObject,
)

# the operators that use a resource: its kind, and the position of the operand
# that names it, counted from the end, since viewers such as Poppler use the
# last operands of an operator that has too many
_RESOURCE_OPERANDS: dict[bytes, tuple[str, int]] = {
    b"Tf": (Font, 2),
    b"Do": (XObject, 1),
    b"gs": (ExtGState, 1),
    b"cs": (ColorSpace, 1),
    b"CS": (ColorSpace, 1),
    b"scn": (Pattern, 1),
    b"SCN": (Pattern, 1),
    b"sh": (Shading, 1),
    b"BDC": (Properties, 1),
    b"DP": (Properties, 1),
}
_NAME = TokenType.name_
_OPENING = (TokenType.array_open, TokenType.dict_open, TokenType.brace_open)
_CLOSING = (TokenType.array_close, TokenType.dict_close, TokenType.brace_close)
_ESCAPED_BYTE = compile_pattern(rb"#([0-9A-Fa-f]{2})")

# a token of a content stream: its type and bytes
RawToken = tuple[TokenType, bytes]


class Operand(NamedTuple):
    """
    An operand in the tokens of a content stream.

    Attributes:
        is_name (bool): Whether it is a name.
        token_index (int): The index of its token, or of the token that opens
            it, for an array or a dictionary.
        items (list[int]): For an array or a dictionary, the index of each of
            its items, or of the token that opens it, for an array or a
            dictionary in it.
    """

    is_name: bool
    token_index: int
    items: list[int]


class _TokenRecorder(TokenFilter):
    """
    Records the tokens of a content stream, which qpdf reads.

    Attributes:
        tokens (list[tuple[TokenType, bytes]]): The type and bytes of each
            token, so joining the bytes gives the stream.
    """

    def __init__(self) -> None:
        """
        Initializes the tokens, of no stream yet.
        """
        super().__init__()
        self.tokens: list[RawToken] = []

    def handle_token(self, token: Token) -> Token:
        """
        Records a token and keeps it.

        Args:
            token (Token): The token.

        Returns:
            Token: The token, unchanged.
        """
        self.tokens.append((token.type_, token.raw_value))
        return token


def read_tokens(scratch: Pdf, stream: Stream) -> list[RawToken] | None:
    """
    Reads the tokens of a content stream.

    The stream's data is read as the content of a form XObject of another
    PDF, since qpdf reads the tokens of a page or of a form XObject.

    Args:
        scratch (Pdf): The other PDF.
        stream (Stream): The content stream, such as a page's.

    Returns:
        list[tuple[TokenType, bytes]] | None: The tokens, or None when the
            data can't be read, such as when its filter isn't supported.
    """
    try:
        data = stream.read_bytes()
    except PdfError:
        return None

    recorder = _TokenRecorder()
    Page(scratch.make_stream(data, Subtype=Name(Form))).get_filtered_contents(recorder)
    return recorder.tokens


def read_operand(
    operands: list[Operand], depth: int, index: int, type_: TokenType
) -> int:
    """
    Reads an operand's token, or a token in an array or a dictionary.

    Args:
        operands (list[Operand]): The operands of the next operator, which
            the token is added to, as an operand or as an item of the last
            one.
        depth (int): How many arrays and dictionaries the token is in.
        index (int): The index of the token.
        type_ (TokenType): The type of the token.

    Returns:
        int: How many arrays and dictionaries the next token is in.
    """
    if type_ in _CLOSING:
        return max(depth - 1, 0)
    if depth == 1:
        operands[-1].items.append(index)
    if type_ in _OPENING:
        if not depth:
            operands.append(Operand(False, index, []))
        return depth + 1
    if not depth:
        operands.append(Operand(type_ == _NAME, index, []))
    return depth


def get_operator_names(
    operator: bytes, operands: list[Operand]
) -> Iterator[tuple[int, str]]:
    """
    Gets the name of a resource in the operands of an operator.

    Args:
        operator (bytes): The operator, such as `Tf`.
        operands (list[Operand]): Its operands.

    Yields:
        tuple[int, str]: The index of the name of a resource, and the kind
            of the resource, such as `/Font`.
    """
    kind, position = _RESOURCE_OPERANDS.get(operator, ("", 0))
    if kind and len(operands) >= position and operands[-position].is_name:
        yield operands[-position].token_index, kind


def read_name(raw: bytes) -> str:
    """
    Reads a name as pikepdf reads the names of resources.

    Args:
        raw (bytes): The name as a content stream writes it, such as
            `/F#BA#DA`.

    Returns:
        str: The name, with each byte that isn't UTF-8 as a surrogate.
    """
    return _ESCAPED_BYTE.sub(
        lambda match: bytes.fromhex(match[1].decode()), raw
    ).decode("utf-8", "surrogateescape")
