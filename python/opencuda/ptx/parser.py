"""A small structured PTX parser and canonical printer.

It accepts only the forms the laboratory understands. Everything else raises
``PtxError`` with a line number, so an unknown construct is never carried
through unread.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from enum import Enum


class PtxError(ValueError):
    """The text uses a construct outside the supported PTX subset."""

    def __init__(self, line: int, message: str) -> None:
        super().__init__(f"line {line}: {message}")
        self.line = line
        self.detail = message


class OperandKind(str, Enum):
    REGISTER = "register"
    SPECIAL = "special-register"
    SYMBOL = "symbol"
    IMMEDIATE = "immediate"
    ADDRESS = "address"
    PAIR = "pair"


@dataclass(frozen=True, slots=True)
class Operand:
    """One operand. ``offset`` is used by addresses and symbol expressions."""

    kind: OperandKind
    text: str
    offset: int = 0
    parts: tuple[Operand, ...] = ()

    def __str__(self) -> str:
        if self.kind is OperandKind.PAIR:
            return "|".join(str(part) for part in self.parts)
        body = self.text + (f"{self.offset:+d}" if self.offset else "")
        return f"[{body}]" if self.kind is OperandKind.ADDRESS else body


@dataclass(frozen=True, slots=True)
class Guard:
    register: str
    negated: bool

    def __str__(self) -> str:
        return f"@{'!' if self.negated else ''}{self.register}"


@dataclass(frozen=True, slots=True)
class Instruction:
    opcode: str
    operands: tuple[Operand, ...]
    guard: Guard | None = None
    line: int = field(default=0, compare=False)

    def __str__(self) -> str:
        prefix = f"{self.guard} " if self.guard else ""
        suffix = f" {', '.join(str(item) for item in self.operands)}" if self.operands else ""
        return f"{prefix}{self.opcode}{suffix};"


@dataclass(frozen=True, slots=True)
class Label:
    name: str
    line: int = field(default=0, compare=False)


@dataclass(frozen=True, slots=True)
class Variable:
    space: str
    type: str
    name: str
    size: int = 1
    align: int | None = None
    linkage: str = ""
    line: int = field(default=0, compare=False)

    def __str__(self) -> str:
        parts = [self.linkage, self.space]
        if self.align is not None:
            parts.append(f".align {self.align}")
        array = f"[{self.size}]" if self.size != 1 else ""
        parts.append(f"{self.type} {self.name}{array};")
        return " ".join(part for part in parts if part)


@dataclass(frozen=True, slots=True)
class RegisterRange:
    """``.reg .b32 %r<8>;`` declares ``%r0`` to ``%r7``. Count 0 is one name."""

    type: str
    name: str
    count: int = 0

    def __str__(self) -> str:
        suffix = f"<{self.count}>" if self.count else ""
        return f".reg {self.type} {self.name}{suffix};"


@dataclass(frozen=True, slots=True)
class Parameter:
    type: str
    name: str
    pointer: bool = False
    pointer_space: str = ""
    pointer_align: int | None = None

    def __str__(self) -> str:
        parts = [".param", self.type]
        if self.pointer:
            parts.append(".ptr")
            if self.pointer_space:
                parts.append(self.pointer_space)
            if self.pointer_align is not None:
                parts.append(f".align {self.pointer_align}")
        return " ".join([*parts, self.name])


@dataclass(slots=True)
class Kernel:
    name: str
    linkage: str
    parameters: list[Parameter]
    registers: list[RegisterRange]
    variables: list[Variable]
    body: list[Instruction | Label]


@dataclass(slots=True)
class Module:
    version: tuple[int, int]
    target: str
    address_size: int
    variables: list[Variable]
    kernels: list[Kernel]


_TOKEN = re.compile(
    r"""
    (?P<number>0[fF][0-9A-Fa-f]{8}|0[dD][0-9A-Fa-f]{16}|0[xX][0-9A-Fa-f]+U?|\d+\.\d+|\d+U?)
  | (?P<word>[%$._A-Za-z][\w$.]*(?:::[\w.]+)*)
  | (?P<mark>[{}()\[\],;:@!|+<>-])
    """,
    re.VERBOSE,
)
_TYPE = re.compile(r"\.(?:[busf](?:8|16|32|64)|pred)")
_SPECIAL = re.compile(
    r"%(?:(?:n?tid|n?ctaid)\.[xyz]|laneid|warpid|nwarpid|lanemask_(?:eq|le|lt|ge|gt))"
)
_NAME = re.compile(r"[%$_A-Za-z][\w$]*")
_LINKAGE = {".visible", ".weak"}
_MODULE_SPACES = {".global", ".const", ".shared"}
_KERNEL_SPACES = {".local", ".shared"}


@dataclass(frozen=True, slots=True)
class _Token:
    kind: str
    text: str
    line: int


def _strip_comments(text: str) -> str:
    def blank(match: re.Match[str]) -> str:
        return "\n" * match.group(0).count("\n") or " "

    stripped = re.sub(r"/\*.*?\*/|//[^\n]*", blank, text, flags=re.DOTALL)
    if "/*" in stripped or "*/" in stripped:
        raise PtxError(stripped[: stripped.find("*")].count("\n") + 1, "unbalanced comment")
    return stripped


def _tokens(text: str) -> Iterator[_Token]:
    line = 1
    position = 0
    stripped = _strip_comments(text)
    while position < len(stripped):
        character = stripped[position]
        if character.isspace():
            line += character == "\n"
            position += 1
            continue
        match = _TOKEN.match(stripped, position)
        if match is None:
            raise PtxError(line, f"unexpected character {character!r}")
        yield _Token(str(match.lastgroup), match.group(0), line)
        position = match.end()


def integer(text: str) -> int:
    """Value of an integer literal, with an optional sign and ``U`` suffix."""

    return int(text.rstrip("U"), 0)


class _Parser:
    def __init__(self, text: str) -> None:
        self._items = list(_tokens(text))
        self._index = 0
        self._scopes = 0

    @property
    def line(self) -> int:
        if not self._items:
            return 1
        return self._items[min(self._index, len(self._items) - 1)].line

    def _peek(self) -> str:
        return self._items[self._index].text if self._index < len(self._items) else ""

    def _next(self) -> str:
        if self._index >= len(self._items):
            raise PtxError(self.line, "unexpected end of file")
        self._index += 1
        return self._items[self._index - 1].text

    def _take(self, text: str) -> bool:
        if self._peek() == text:
            self._index += 1
            return True
        return False

    def _expect(self, text: str) -> None:
        if not self._take(text):
            raise PtxError(self.line, f"expected {text!r}, found {self._peek()!r}")

    def _name(self) -> str:
        if not _NAME.fullmatch(self._peek()):
            raise PtxError(self.line, f"expected a name, found {self._peek()!r}")
        return self._next()

    def _type(self) -> str:
        if not _TYPE.fullmatch(self._peek()):
            raise PtxError(self.line, f"unsupported type {self._peek()!r}")
        return self._next()

    def _integer(self) -> int:
        sign = -1 if self._take("-") else 1
        text = self._peek()
        if not re.fullmatch(r"(?:0[xX][0-9A-Fa-f]+|0|[1-9]\d*)U?", text):
            raise PtxError(self.line, f"expected an integer, found {text!r}")
        return sign * integer(self._next())

    def _align(self) -> int | None:
        if not self._take(".align"):
            return None
        value = self._integer()
        if value <= 0 or value & (value - 1):
            raise PtxError(self.line, "alignment must be a power of two")
        return value

    def module(self) -> Module:
        self._expect(".version")
        version = re.fullmatch(r"(\d+)\.(\d+)", self._next())
        if version is None:
            raise PtxError(self.line, "malformed .version")
        self._expect(".target")
        target = self._next()
        if not re.fullmatch(r"sm_\d+", target):
            raise PtxError(self.line, f"unsupported .target {target!r}")
        if self._peek() == ",":
            raise PtxError(self.line, ".target options are not supported")
        self._expect(".address_size")
        module = Module(
            (int(version.group(1)), int(version.group(2))), target, self._integer(), [], []
        )
        while self._peek():
            linkage = self._next() if self._peek() in _LINKAGE else ""
            if self._peek() == ".entry":
                module.kernels.append(self._kernel(linkage))
            elif self._peek() in _MODULE_SPACES:
                module.variables.append(self._variable(linkage))
            else:
                raise PtxError(self.line, f"unsupported module item {self._peek()!r}")
        return module

    def _variable(self, linkage: str) -> Variable:
        line = self.line
        space = self._next()
        align = self._align()
        type_ = self._type()
        name = self._name()
        size = 1
        if self._take("["):
            size = self._integer()
            self._expect("]")
            if size <= 0:
                raise PtxError(line, "array size must be positive")
        if self._peek() != ";":
            raise PtxError(self.line, "initialized or multi-dimensional variables are unsupported")
        self._expect(";")
        return Variable(space, type_, name, size, align, linkage, line)

    def _parameter(self) -> Parameter:
        self._expect(".param")
        type_ = self._type()
        pointer = False
        space = ""
        align = None
        if self._peek().startswith(".ptr"):
            pointer = True
            attributes = self._next()[len(".ptr") :]
            if attributes in {".global", ".const", ".local", ".shared"}:
                space = attributes
            elif attributes:
                raise PtxError(self.line, f"unsupported .ptr attribute {attributes!r}")
            elif self._peek() in {".global", ".const", ".local", ".shared"}:
                space = self._next()
            align = self._align()
        name = self._name()
        if self._peek() == "[":
            raise PtxError(self.line, "array parameters are unsupported")
        return Parameter(type_, name, pointer, space, align)

    def _kernel(self, linkage: str) -> Kernel:
        self._expect(".entry")
        kernel = Kernel(self._name(), linkage, [], [], [], [])
        self._expect("(")
        while not self._take(")"):
            kernel.parameters.append(self._parameter())
            if self._peek() != ")":
                self._expect(",")
        self._expect("{")
        declared: set[str] = set()
        while not self._take("}"):
            word = self._peek()
            if word == ".reg":
                self._registers(kernel, declared)
            elif word in _KERNEL_SPACES:
                kernel.variables.append(self._variable(""))
            elif word.startswith("."):
                raise PtxError(self.line, f"unsupported directive {word!r}")
            elif word == "{":
                self._scope(kernel, declared)
            elif self._is_label():
                line = self.line
                kernel.body.append(Label(self._name(), line))
                self._expect(":")
            else:
                kernel.body.append(self._instruction(declared))
        return kernel

    def _scope(self, kernel: Kernel, declared: set[str]) -> None:
        """Flatten ``{ .reg .b64 %tmp; ... }``, which nvcc uses for a scratch register.

        Its registers get a name of their own, so two blocks can reuse ``%tmp``.
        """

        self._expect("{")
        end = self._index
        while end < len(self._items) and self._items[end].text != "}":
            if self._items[end].text in {"{", ":"}:
                raise PtxError(self._items[end].line, "nested blocks and labels are unsupported")
            end += 1
        renamed: dict[str, str] = {}
        while self._take(".reg"):
            type_ = self._type()
            name = self._name()
            self._expect(";")
            unique = f"{name}_scope{self._scopes}"
            self._scopes += 1
            if name in renamed or unique in declared:
                raise PtxError(self.line, f"register {name!r} is declared twice")
            renamed[name] = unique
            declared.add(unique)
            kernel.registers.append(RegisterRange(type_, unique))
        for index in range(self._index, end):
            item = self._items[index]
            self._items[index] = replace(item, text=renamed.get(item.text, item.text))
        while not self._take("}"):
            kernel.body.append(self._instruction(declared))

    def _is_label(self) -> bool:
        following = self._index + 1
        return following < len(self._items) and self._items[following].text == ":"

    def _registers(self, kernel: Kernel, declared: set[str]) -> None:
        self._expect(".reg")
        type_ = self._type()
        while True:
            name = self._name()
            count = 0
            if self._take("<"):
                count = self._integer()
                self._expect(">")
                if not 0 < count <= 1_000_000:
                    raise PtxError(self.line, "unreasonable register count")
            names = {f"{name}{index}" for index in range(count)} if count else {name}
            if names & declared:
                raise PtxError(self.line, f"register {name!r} is declared twice")
            declared |= names
            kernel.registers.append(RegisterRange(type_, name, count))
            if not self._take(","):
                break
        self._expect(";")

    def _instruction(self, declared: set[str]) -> Instruction:
        line = self.line
        guard = None
        if self._take("@"):
            negated = self._take("!")
            guard = Guard(self._register(declared), negated)
        if not re.fullmatch(r"[a-z][\w.]*(?:::[\w.]+)*", self._peek()):
            raise PtxError(line, f"unsupported statement {self._peek()!r}")
        opcode = self._next()
        operands: list[Operand] = []
        while not self._take(";"):
            operands.append(self._operand(declared))
            if self._peek() != ";":
                self._expect(",")
                if self._peek() == ";":
                    raise PtxError(self.line, "trailing comma")
        return Instruction(opcode, tuple(operands), guard, line)

    def _register(self, declared: set[str]) -> str:
        name = self._name()
        if name not in declared:
            raise PtxError(self.line, f"undeclared register {name!r}")
        return name

    def _offset(self) -> int:
        if self._take("+"):
            return self._integer()
        return self._integer() if self._peek() == "-" else 0

    def _operand(self, declared: set[str]) -> Operand:
        if self._take("["):
            base = self._name()
            operand = Operand(OperandKind.ADDRESS, base, self._offset())
            self._expect("]")
            return operand
        operand = self._simple(declared)
        if self._take("|"):
            second = self._simple(declared)
            return Operand(OperandKind.PAIR, "", 0, (operand, second))
        return operand

    def _simple(self, declared: set[str]) -> Operand:
        word = self._peek()
        if word == "-" or word[:1].isdigit():
            sign = "-" if self._take("-") else ""
            text = self._next()
            if not text[:1].isdigit():
                raise PtxError(self.line, f"malformed number {sign}{text}")
            return Operand(OperandKind.IMMEDIATE, sign + text)
        if word in declared:
            return Operand(OperandKind.REGISTER, self._next())
        if _SPECIAL.fullmatch(word):
            return Operand(OperandKind.SPECIAL, self._next())
        if word.startswith("%"):
            raise PtxError(self.line, f"undeclared register {word!r}")
        return Operand(OperandKind.SYMBOL, self._name(), self._offset())


def _check(module: Module) -> None:
    """Reject names that would make later analysis ambiguous."""

    shared = [item.name for item in module.variables] + [item.name for item in module.kernels]
    for kernel in module.kernels:
        seen = set()
        names = [
            *shared,
            *(item.name for item in kernel.parameters),
            *(item.name for item in kernel.variables),
            *(item.name for item in kernel.body if isinstance(item, Label)),
        ]
        for name in names:
            if name in seen or any(_declares(item, name) for item in kernel.registers):
                raise PtxError(1, f"name {name!r} is declared more than once")
            seen.add(name)


def _declares(registers: RegisterRange, name: str) -> bool:
    if not registers.count:
        return registers.name == name
    index = name.removeprefix(registers.name)
    numbered = name.startswith(registers.name) and re.fullmatch(r"0|[1-9]\d*", index)
    return bool(numbered) and int(index) < registers.count


def parse(text: str) -> Module:
    module = _Parser(text).module()
    _check(module)
    return module


def render(module: Module) -> str:
    """Print a module in one canonical form: ``parse(render(m)) == m``."""

    lines = [
        ".version {}.{}".format(*module.version),
        f".target {module.target}",
        f".address_size {module.address_size}",
        "",
    ]
    add: Callable[[str], None] = lines.append
    for variable in module.variables:
        add(str(variable))
    for kernel in module.kernels:
        add(f"{kernel.linkage} .entry {kernel.name}(".lstrip())
        add(",\n".join(f"    {parameter}" for parameter in kernel.parameters))
        add(")")
        add("{")
        for declaration in (*kernel.registers, *kernel.variables):
            add(f"    {declaration}")
        for item in kernel.body:
            add(f"{item.name}:" if isinstance(item, Label) else f"    {item}")
        add("}")
    return "\n".join(line for line in lines if line) + "\n"
