"""Rewrite a small PTX subset for ``sm_37``, or say exactly why not.

Two checks run on every kernel. The target check accepts an instruction only if
it is on the ``sm_37`` list or has a registered lowering. The address check
works out which state space each generic access uses. Both refuse by default.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from .parser import (
    Instruction,
    Kernel,
    Label,
    Module,
    Operand,
    OperandKind,
    PtxError,
    RegisterRange,
    integer,
    parse,
    render,
)

TARGET = "sm_37"
MAX_VERSION = (7, 4)  # The newest PTX version accepted by the pinned CUDA 11.4 ptxas.
REPORT_VERSION = 1
IN_BOUNDS = "in-bounds-pointer-arithmetic"

_INT = r"(?:[us](?:16|32|64))"
_BITS = r"(?:b(?:16|32|64))"
_CMP = r"(?:eq|ne|lt|le|gt|ge)"
_SPACE = r"(?:global|shared|local)"
_DATA = r"(?:[bus](?:8|16|32|64)|f(?:32|64))"

# Integer, control-flow and memory forms that PTX documents for sm_37 or older.
# Floating-point arithmetic is absent on purpose: its rounding and flush modes
# have not been reviewed here.
_NATIVE = tuple(
    re.compile(pattern)
    for pattern in (
        rf"mov\.(?:{_INT}|{_BITS}|f32|f64|pred)",
        rf"(?:add|sub)\.{_INT}",
        rf"(?:mul|mad)\.(?:lo|hi)\.{_INT}",
        r"(?:mul|mad)\.wide\.[us](?:16|32)",
        rf"(?:min|max)\.{_INT}",
        r"(?:and|or|xor|not)\.(?:b(?:16|32|64)|pred)",
        rf"shl\.{_BITS}",
        rf"shr\.(?:{_INT}|{_BITS})",
        rf"setp\.{_CMP}\.{_INT}",
        rf"setp\.(?:eq|ne)\.{_BITS}",
        rf"selp\.(?:{_INT}|{_BITS}|f32|f64)",
        r"cvt\.[us](?:8|16|32|64)\.[us](?:8|16|32|64)",
        rf"ld\.param\.{_DATA}",
        rf"ld\.const\.{_DATA}",
        rf"(?:ld|st)\.{_SPACE}\.{_DATA}",
        rf"(?:ld|st)\.{_DATA}",
        r"cvta\.(?:to\.)?(?:global|shared|local|const)\.u64",
        r"isspacep\.(?:global|shared|local|const)",
        r"bra(?:\.uni)?",
        r"ret",
        r"exit",
    )
)
_GENERIC_ACCESS = re.compile(rf"(ld|st)\.({_DATA})")
_SHFL_SYNC = re.compile(r"shfl\.sync\.(?:up|down|bfly|idx)\.b32")
_CONTROL = re.compile(r"(?:bra(?:\.uni)?|ret|exit)")
_BLOCK_ENDS = {"bra", "bra.uni", "ret", "exit"}


@dataclass(frozen=True, slots=True)
class Transform:
    """One reviewed rewrite and the conditions that make it correct."""

    identifier: str
    applies_to: str
    preconditions: tuple[str, ...]
    result: str


REGISTRY: dict[str, Transform] = {
    item.identifier: item
    for item in (
        Transform(
            "retarget",
            ".version and .target",
            ("every instruction is on the sm_37 list or has another transform here",),
            "the same instructions for sm_37",
        ),
        Transform(
            "lop3-to-logic",
            "lop3.b32 with a constant truth table",
            (
                "the truth table is an integer from 0 to 255",
                "the BoolOp form is not used",
            ),
            "and, or, xor and not on temporary registers",
        ),
        Transform(
            "keep-converged",
            "shfl.sync and bar.sync from sm_70 or newer",
            (
                "a shfl.sync member mask is the constant 0xffffffff",
                "the instruction has no guard",
                "no label and no guarded or unguarded branch, ret or exit comes before it",
            ),
            "the same instruction, which Kepler provides when the warp is converged",
        ),
        Transform(
            "specialize-address",
            "a generic ld or st",
            (
                "every path gives the address the same proven state space",
                "any assumption used by the proof was allowed by the caller",
            ),
            "cvta.to.<space> followed by ld.<space> or st.<space>",
        ),
    )
}


@dataclass(frozen=True, slots=True)
class Options:
    """What the caller allows. The defaults change as little as possible."""

    specialize_addresses: bool = False
    assume_in_bounds: bool = False


@dataclass(slots=True)
class LoweringResult:
    """``ptx`` is ``None`` when anything was refused."""

    ptx: str | None
    report: dict[str, Any]

    @property
    def accepted(self) -> bool:
        return self.ptx is not None


@dataclass(frozen=True, slots=True)
class _Pointer:
    """Proof about a register. ``generic`` is false for an address in ``space``."""

    space: str
    generic: bool
    assumptions: frozenset[str] = frozenset()
    tested: bool = False


@dataclass(slots=True)
class _State:
    pointers: dict[str, _Pointer] = field(default_factory=dict)
    # predicate -> (address register, space) while an isspacep result is current
    tests: dict[str, tuple[str, str]] = field(default_factory=dict)

    def copy(self) -> _State:
        return _State(dict(self.pointers), dict(self.tests))


def _join_pointer(left: _Pointer | None, right: _Pointer | None) -> _Pointer | None:
    if left is None or right is None:
        return None
    if (left.space, left.generic) != (right.space, right.generic):
        return None
    return _Pointer(
        left.space,
        left.generic,
        left.assumptions | right.assumptions,
        left.tested or right.tested,
    )


def _join(left: _State, right: _State) -> _State:
    joined = _State()
    for name in left.pointers.keys() & right.pointers.keys():
        pointer = _join_pointer(left.pointers[name], right.pointers[name])
        if pointer is not None:
            joined.pointers[name] = pointer
    for name in left.tests.keys() & right.tests.keys():
        if left.tests[name] == right.tests[name]:
            joined.tests[name] = left.tests[name]
    return joined


def _written(instruction: Instruction) -> tuple[str, ...]:
    """Registers an instruction writes. Stores and control flow write none."""

    if instruction.opcode.startswith("st.") or not instruction.operands:
        return ()
    first = instruction.operands[0]
    if first.kind is OperandKind.PAIR:
        return tuple(part.text for part in first.parts)
    return (first.text,) if first.kind is OperandKind.REGISTER else ()


class _AddressAnalysis:
    """Forward dataflow over one kernel. Anything unproven is ambiguous."""

    def __init__(self, module: Module, kernel: Kernel, options: Options) -> None:
        self._body = kernel.body
        self._options = options
        self._labels = {
            item.name: index for index, item in enumerate(kernel.body) if isinstance(item, Label)
        }
        self._symbols = {
            item.name: item.space.lstrip(".") for item in (*module.variables, *kernel.variables)
        }
        self._parameters = {
            item.name: item.pointer_space.lstrip(".")
            for item in kernel.parameters
            if item.pointer_space and item.type in {".u64", ".b64", ".s64"}
        }
        self.before: list[_State | None] = [None] * len(kernel.body)
        self._run()

    def _run(self) -> None:
        if not self._body:
            return
        self.before[0] = _State()
        pending = deque([0])
        while pending:
            index = pending.popleft()
            state = self.before[index]
            assert state is not None
            for successor, after in self._step(index, state):
                if successor >= len(self._body):
                    continue
                known = self.before[successor]
                merged = after if known is None else _join(known, after)
                if merged != known:
                    self.before[successor] = merged
                    pending.append(successor)

    def _step(self, index: int, state: _State) -> list[tuple[int, _State]]:
        item = self._body[index]
        if isinstance(item, Label):
            return [(index + 1, state)]
        if item.opcode in _BLOCK_ENDS:
            edges = []
            if item.opcode.startswith("bra"):
                target = self._labels[item.operands[0].text]
                edges.append((target, self._refine(state, item, taken=True)))
            if item.guard is not None:
                edges.append((index + 1, self._refine(state, item, taken=False)))
            return edges
        return [(index + 1, self._transfer(item, state))]

    @staticmethod
    def _refine(state: _State, instruction: Instruction, *, taken: bool) -> _State:
        """Use an ``isspacep`` result on the side where it is known to be true."""

        guard = instruction.guard
        if guard is None or guard.negated == taken or guard.register not in state.tests:
            return state
        register, space = state.tests[guard.register]
        refined = state.copy()
        refined.pointers[register] = _Pointer(space, generic=True, tested=True)
        return refined

    def _transfer(self, instruction: Instruction, state: _State) -> _State:
        after = state.copy()
        value = self._value(instruction, state)
        for name in _written(instruction):
            new = value
            if instruction.guard is not None:
                new = _join_pointer(value, state.pointers.get(name))
            after.pointers.pop(name, None)
            if new is not None:
                after.pointers[name] = new
            stale = [key for key, fact in after.tests.items() if name in (key, fact[0])]
            for key in stale:
                del after.tests[key]
        match = re.fullmatch(r"isspacep\.(\w+)", instruction.opcode)
        if match and instruction.guard is None:
            predicate, address = instruction.operands
            if address.kind is OperandKind.REGISTER:
                after.tests[predicate.text] = (address.text, match.group(1))
        return after

    def _operand(self, operand: Operand, state: _State) -> _Pointer | None:
        if operand.kind is OperandKind.REGISTER:
            return state.pointers.get(operand.text)
        if operand.kind is OperandKind.SYMBOL and operand.text in self._symbols:
            return self._offset(
                _Pointer(self._symbols[operand.text], generic=False), operand.offset
            )
        return None

    def _offset(self, pointer: _Pointer | None, offset: int | None) -> _Pointer | None:
        """Pointer plus an offset, where ``None`` is an offset known only at run time."""

        if pointer is None or offset == 0:
            return pointer
        if not self._options.assume_in_bounds:
            return None
        return replace(pointer, assumptions=pointer.assumptions | {IN_BOUNDS})

    def _value(self, instruction: Instruction, state: _State) -> _Pointer | None:
        opcode = instruction.opcode
        operands = instruction.operands
        if opcode in {"mov.u64", "mov.b64", "mov.s64"}:
            return self._operand(operands[1], state)
        match = re.fullmatch(r"cvta\.(to\.)?(\w+)\.u64", opcode)
        if match:
            return _Pointer(match.group(2), generic=match.group(1) is None)
        if opcode in {"add.u64", "add.s64", "sub.u64", "sub.s64"}:
            left = self._operand(operands[1], state)
            right = self._operand(operands[2], state)
            if left is not None and right is not None:
                return None
            if left is None and (right is None or opcode.startswith("sub")):
                return None
            other = operands[2] if left is not None else operands[1]
            constant = _constant(other)
            return self._offset(left if left is not None else right, constant)
        if opcode in {"selp.u64", "selp.b64", "selp.s64"}:
            return _join_pointer(
                self._operand(operands[1], state), self._operand(operands[2], state)
            )
        if opcode in {"ld.param.u64", "ld.param.b64", "ld.param.s64"} and not operands[1].offset:
            space = self._parameters.get(operands[1].text)
            return _Pointer(space, generic=False) if space else None
        return None

    def classify(self, index: int) -> tuple[_Pointer | None, str]:
        """Proof for the generic access at ``index``, or the reason there is none."""

        instruction = self._body[index]
        state = self.before[index]
        assert isinstance(instruction, Instruction)
        if state is None:
            return None, "the instruction cannot be reached"
        address = next(item for item in instruction.operands if item.kind is OperandKind.ADDRESS)
        if address.text in self._symbols:
            return None, "a variable's own address is used without cvta"
        if instruction.guard is not None:
            state = self._refine(state, instruction, taken=True)
        pointer = state.pointers.get(address.text)
        if pointer is None:
            return None, "no proof gives this address one state space on every path"
        if not pointer.generic:
            return None, f"a .{pointer.space} address is used as a generic address"
        if pointer.space == "const" and instruction.opcode.startswith("st."):
            return None, "constant memory cannot be written"
        pointer = self._offset(pointer, address.offset)
        if pointer is None:
            return None, "the offset is not proven to stay inside the state space"
        return pointer, "tested with isspacep" if pointer.tested else "proven from the source"


def _constant(operand: Operand) -> int | None:
    if operand.kind is not OperandKind.IMMEDIATE:
        return None
    try:
        return integer(operand.text)
    except ValueError:
        return None


def _logic(table: int, left: str, right: str, emit: Callable[..., str]) -> str:
    """Compute a two-input truth table, indexed by ``(left << 1) | right``."""

    if table == 0b0000:
        return "0"
    if table == 0b1111:
        return "-1"
    if table == 0b1100:
        return left
    if table == 0b1010:
        return right
    if table == 0b0011:
        return emit("not.b32", left)
    if table == 0b0101:
        return emit("not.b32", right)
    simple = {0b1000: "and.b32", 0b1110: "or.b32", 0b0110: "xor.b32"}
    if table in simple:
        return emit(simple[table], left, right)
    if table ^ 0b1111 in simple:
        return emit("not.b32", emit(simple[table ^ 0b1111], left, right))
    if table in {0b0100, 0b1101}:  # left and not right; left or not right
        return emit("and.b32" if table == 0b0100 else "or.b32", left, emit("not.b32", right))
    return emit("and.b32" if table == 0b0010 else "or.b32", emit("not.b32", left), right)


def _operand_from(text: str) -> Operand:
    constant = text.lstrip("-")[:1].isdigit()
    return Operand(OperandKind.IMMEDIATE if constant else OperandKind.REGISTER, text)


class _Rewriter:
    def __init__(self, module: Module, options: Options) -> None:
        self._module = module
        self._options = options
        self._source_generation = int(module.target.removeprefix("sm_"))
        self.events: list[dict[str, Any]] = []
        self.accesses: list[dict[str, Any]] = []
        self.refused = False

    def _event(
        self, kernel: Kernel, line: int, opcode: str, transform: str, action: str, reason: str
    ) -> None:
        self.refused |= action == "refused"
        self.events.append(
            {
                "kernel": kernel.name,
                "line": line,
                "instruction": opcode,
                "transform": transform,
                "action": action,
                "reason": reason,
            }
        )

    def kernel(self, kernel: Kernel) -> Kernel:
        problem = _structure_problem(kernel)
        if problem is not None:
            self._event(kernel, problem[0], problem[1], "", "refused", problem[2])
            return kernel

        analysis = _AddressAnalysis(self._module, kernel, self._options)
        prefix = "%ocl"
        used = {item.name for item in kernel.registers}
        while any(name.startswith(prefix) for name in used):
            prefix += "_"
        words = 0
        addresses = 0
        body: list[Instruction | Label] = []

        for index, item in enumerate(kernel.body):
            if isinstance(item, Label):
                body.append(item)
                continue
            if item.opcode.startswith("lop3"):
                table = self._lop3_table(kernel, item)
                if table is None:
                    continue

                def emit(opcode: str, *inputs: str, source: Instruction = item) -> str:
                    nonlocal words
                    name = f"{prefix}w{words}"
                    words += 1
                    operands = tuple(_operand_from(text) for text in (name, *inputs))
                    body.append(Instruction(opcode, operands, source.guard, source.line))
                    return name

                result = self._lop3(item, table, emit)
                body.append(
                    Instruction(
                        "mov.b32",
                        (item.operands[0], _operand_from(result)),
                        item.guard,
                        item.line,
                    )
                )
            elif item.opcode == "bar.sync" or _SHFL_SYNC.fullmatch(item.opcode):
                self._converged(kernel, index, item)
                body.append(item)
            elif _GENERIC_ACCESS.fullmatch(item.opcode):
                space = self._access(kernel, analysis, index, item)
                if space is None:
                    body.append(item)
                else:
                    name = f"{prefix}a{addresses}"
                    addresses += 1
                    body.extend(_specialize(item, space, name))
            else:
                if not any(pattern.fullmatch(item.opcode) for pattern in _NATIVE):
                    reason = "not on the reviewed sm_37 list"
                    self._event(kernel, item.line, item.opcode, "", "refused", reason)
                body.append(item)

        registers = list(kernel.registers)
        if words:
            registers.append(RegisterRange(".b32", f"{prefix}w", words))
        if addresses:
            registers.append(RegisterRange(".b64", f"{prefix}a", addresses))
        return replace_kernel(kernel, registers, body)

    def _lop3_table(self, kernel: Kernel, item: Instruction) -> int | None:
        reason = ""
        table = -1
        if item.opcode != "lop3.b32":
            reason = "only the plain lop3.b32 form is supported"
        elif len(item.operands) != 5 or item.operands[0].kind is not OperandKind.REGISTER:
            reason = "unexpected operands"
        elif any(
            operand.kind not in {OperandKind.REGISTER, OperandKind.IMMEDIATE}
            for operand in item.operands[1:4]
        ) or any(
            operand.kind is OperandKind.IMMEDIATE and _constant(operand) is None
            for operand in item.operands[1:4]
        ):
            reason = "inputs must be registers or integers"
        else:
            constant = _constant(item.operands[4])
            table = constant if constant is not None else -1
            if not 0 <= table <= 255:
                reason = "the truth table must be a constant integer from 0 to 255"
        action = "refused" if reason else "rewritten"
        self._event(
            kernel,
            item.line,
            item.opcode,
            "lop3-to-logic",
            action,
            reason or f"truth table 0x{table:02x}",
        )
        return None if reason else table

    @staticmethod
    def _lop3(item: Instruction, table: int, emit: Callable[..., str]) -> str:
        inputs = []
        for operand in item.operands[1:4]:
            immediate = operand.kind is OperandKind.IMMEDIATE
            inputs.append(emit("mov.b32", operand.text) if immediate else operand.text)
        left, right, select = inputs
        # Bit (a << 2 | b << 1 | c) of the table is the answer for those inputs, so
        # f = f(c=0) xor (c and (f(c=0) xor f(c=1))).
        zero = sum(((table >> (2 * row)) & 1) << row for row in range(4))
        one = sum(((table >> (2 * row + 1)) & 1) << row for row in range(4))
        base = _logic(zero, left, right, emit)
        change = _logic(zero ^ one, left, right, emit)
        if change == "0":
            return base
        flipped = select if change == "-1" else emit("and.b32", select, change)
        if base == "0":
            return flipped
        # An immediate is only allowed as the second input here.
        return emit("xor.b32", flipped, base)

    def _converged(self, kernel: Kernel, index: int, item: Instruction) -> None:
        """Below sm_70 the whole warp must reach these together, or it is undefined."""

        reason = ""
        if self._source_generation >= 70:
            before = kernel.body[:index]
            shuffle = item.opcode != "bar.sync"
            mask = item.operands[-1] if len(item.operands) == 5 else None
            if shuffle and (mask is None or mask.text.rstrip("U").lower() not in {
                "-1",
                "0xffffffff",
                "4294967295",
            }):
                reason = "the member mask is not the constant 0xffffffff"
            elif item.guard is not None:
                reason = "a guard could keep some threads away"
            elif any(
                isinstance(previous, Label) or _CONTROL.fullmatch(previous.opcode)
                for previous in before
            ):
                reason = "earlier control flow could split the warp"
        action = "refused" if reason else "kept"
        detail = reason or "all threads reach it together"
        if not reason and self._source_generation < 70:
            detail = "the source target already needs convergence"
        self._event(kernel, item.line, item.opcode, "keep-converged", action, detail)

    def _access(
        self, kernel: Kernel, analysis: _AddressAnalysis, index: int, item: Instruction
    ) -> str | None:
        pointer, reason = analysis.classify(index)
        if pointer is None:
            kind = "ambiguous"
        elif pointer.tested:
            kind = "runtime-discriminated"
        else:
            kind = f"proven-{pointer.space}"
        specialize = pointer is not None and self._options.specialize_addresses
        self.accesses.append(
            {
                "kernel": kernel.name,
                "line": item.line,
                "instruction": item.opcode,
                "class": kind,
                "space": pointer.space if pointer else None,
                "reason": reason,
                "assumptions": sorted(pointer.assumptions) if pointer else [],
                "action": "specialized" if specialize else "kept-generic",
            }
        )
        return pointer.space if pointer is not None and specialize else None


def _specialize(item: Instruction, space: str, name: str) -> list[Instruction | Label]:
    match = _GENERIC_ACCESS.fullmatch(item.opcode)
    assert match is not None
    converted = Operand(OperandKind.REGISTER, name)
    operands = []
    source = ""
    for operand in item.operands:
        if operand.kind is OperandKind.ADDRESS:
            source = operand.text
            operands.append(Operand(OperandKind.ADDRESS, name, operand.offset))
        else:
            operands.append(operand)
    return [
        Instruction(
            f"cvta.to.{space}.u64",
            (converted, Operand(OperandKind.REGISTER, source)),
            item.guard,
            item.line,
        ),
        Instruction(
            f"{match.group(1)}.{space}.{match.group(2)}", tuple(operands), item.guard, item.line
        ),
    ]


def replace_kernel(
    kernel: Kernel, registers: list[RegisterRange], body: list[Instruction | Label]
) -> Kernel:
    return Kernel(
        kernel.name,
        kernel.linkage,
        list(kernel.parameters),
        registers,
        list(kernel.variables),
        body,
    )


# Operand shapes that the analysis and rewrites index into. ptxas checks the rest.
_ARITY = {
    "mov": 2,
    "not": 2,
    "cvt": 2,
    "cvta": 2,
    "isspacep": 2,
    "ld": 2,
    "st": 2,
    "add": 3,
    "sub": 3,
    "mul": 3,
    "min": 3,
    "max": 3,
    "and": 3,
    "or": 3,
    "xor": 3,
    "shl": 3,
    "shr": 3,
    "setp": 3,
    "selp": 4,
    "mad": 4,
    "bra": 1,
    "bar": 1,
    "ret": 0,
    "exit": 0,
}


def _structure_problem(kernel: Kernel) -> tuple[int, str, str] | None:
    labels = {item.name for item in kernel.body if isinstance(item, Label)}
    for item in kernel.body:
        if isinstance(item, Label):
            continue
        root = item.opcode.split(".", 1)[0]
        if root in _ARITY and len(item.operands) != _ARITY[root]:
            return item.line, item.opcode, "wrong number of operands"
        if root == "bra" and item.operands[0].text not in labels:
            return item.line, item.opcode, "the branch target is not a label in this kernel"
        if root in {"ld", "st"}:
            address = item.operands[1 if root == "ld" else 0]
            if address.kind is not OperandKind.ADDRESS:
                return item.line, item.opcode, "the address operand is malformed"
        writes = root not in {"st", "bra", "bar", "ret", "exit"} and root in _ARITY
        if writes and item.operands[0].kind is not OperandKind.REGISTER:
            return item.line, item.opcode, "the destination must be one register"
    return None


def lower(module: Module, options: Options | None = None) -> LoweringResult:
    options = options or Options()
    rewriter = _Rewriter(module, options)
    kernels = [rewriter.kernel(kernel) for kernel in module.kernels]
    problems = []
    if module.address_size != 64:
        problems.append("only 64-bit addresses are supported")
    if not module.kernels:
        problems.append("the module has no kernels")
    accepted = not problems and not rewriter.refused
    version = min(module.version, MAX_VERSION)
    lowered = Module(version, TARGET, module.address_size, list(module.variables), kernels)
    report = {
        "report_version": REPORT_VERSION,
        "accepted": accepted,
        "source": {
            "version": "{}.{}".format(*module.version),
            "target": module.target,
        },
        "output": {"version": "{}.{}".format(*version), "target": TARGET} if accepted else None,
        "problems": problems,
        "transforms": rewriter.events,
        "generic_accesses": rewriter.accesses,
    }
    return LoweringResult(render(lowered) if accepted else None, report)


def lower_text(text: str, options: Options | None = None) -> LoweringResult:
    """Parse and lower PTX text. A parse failure is a refusal, not an exception."""

    try:
        module = parse(text)
    except PtxError as error:
        report = {
            "report_version": REPORT_VERSION,
            "accepted": False,
            "source": None,
            "output": None,
            "problems": [f"line {error.line}: {error.detail}"],
            "transforms": [],
            "generic_accesses": [],
        }
        return LoweringResult(None, report)
    return lower(module, options)
