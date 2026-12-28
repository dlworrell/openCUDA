"""A one-thread reference evaluator for the laboratory's integer PTX subset.

It exists to check rewrites on a CPU. Memory follows the PTX description:
constant, local and shared memory are windows in the generic address space, and
any other generic address is global. A read outside a declared buffer raises,
because silent garbage would hide a bad rewrite.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from .parser import Instruction, Kernel, Label, Module, Operand, OperandKind, integer

WINDOWS = {"shared": 0x1000_0000, "local": 0x2000_0000, "const": 0x3000_0000}
WINDOW_SIZE = 0x1_0000


class EvaluationError(RuntimeError):
    """The program did something undefined, or used an unsupported instruction."""


@dataclass(slots=True)
class Memory:
    """Named byte buffers in one state space, keyed by their start address."""

    buffers: dict[int, bytearray] = field(default_factory=dict)

    def _find(self, address: int, size: int) -> tuple[bytearray, int]:
        for start, buffer in self.buffers.items():
            if start <= address and address + size <= start + len(buffer):
                return buffer, address - start
        raise EvaluationError(f"address 0x{address:x} is outside every buffer")

    def load(self, address: int, size: int) -> int:
        buffer, offset = self._find(address, size)
        return int.from_bytes(buffer[offset : offset + size], "little")

    def store(self, address: int, size: int, value: int) -> None:
        buffer, offset = self._find(address, size)
        buffer[offset : offset + size] = (value % (1 << (8 * size))).to_bytes(size, "little")


def _width(type_: str) -> int:
    return 1 if type_ == "pred" else int(type_[1:])


def _signed(value: int, bits: int) -> int:
    value &= (1 << bits) - 1
    return value - (1 << bits) if value >> (bits - 1) else value


class Evaluator:
    """Run one kernel for one thread."""

    def __init__(
        self, module: Module, kernel: Kernel, special: Mapping[str, int] | None = None
    ) -> None:
        self._kernel = kernel
        self._special = dict(special or {})
        self._labels = {
            item.name: index for index, item in enumerate(kernel.body) if isinstance(item, Label)
        }
        self.memory = {name: Memory() for name in ("global", "shared", "local", "const")}
        self._symbols: dict[str, int] = {}
        next_free = dict.fromkeys(self.memory, 0x100)
        next_free["global"] = 0x10_0000
        for variable in (*module.variables, *kernel.variables):
            space = variable.space.lstrip(".")
            address = (next_free[space] + 15) & ~15
            size = variable.size * _width(variable.type[1:]) // 8
            self.memory[space].buffers[address] = bytearray(size)
            self._symbols[variable.name] = address
            next_free[space] = address + size
        self._registers: dict[str, int] = {}
        self._parameters: Mapping[str, int] = {}

    def symbol(self, name: str) -> int:
        return self._symbols[name]

    def _resolve(self, address: int) -> tuple[str, int]:
        for space, base in WINDOWS.items():
            if base <= address < base + WINDOW_SIZE:
                return space, address - base
        return "global", address

    def _value(self, operand: Operand, bits: int) -> int:
        if operand.kind is OperandKind.IMMEDIATE:
            return integer(operand.text) & ((1 << bits) - 1)
        if operand.kind is OperandKind.SYMBOL:
            return self._symbols[operand.text] + operand.offset
        if operand.kind is OperandKind.REGISTER:
            if operand.text not in self._registers:
                raise EvaluationError(f"{operand.text} is read before it is written")
            return self._registers[operand.text] & ((1 << bits) - 1)
        if operand.text in self._special:
            return self._special[operand.text]
        raise EvaluationError(f"unsupported operand {operand}")

    def _address(self, operand: Operand) -> int:
        if operand.text in self._symbols:
            return self._symbols[operand.text] + operand.offset
        return (self._registers[operand.text] + operand.offset) % (1 << 64)

    def run(self, parameters: Mapping[str, int], limit: int = 10_000) -> None:
        self._parameters = parameters
        position = 0
        for _ in range(limit):
            if position >= len(self._kernel.body):
                return
            item = self._kernel.body[position]
            position += 1
            if isinstance(item, Label):
                continue
            guard = item.guard
            if guard and bool(self._registers[guard.register]) == guard.negated:
                continue
            if item.opcode == "bar.sync":
                continue  # One thread has nobody to wait for.
            if item.opcode in {"ret", "exit"}:
                return
            if item.opcode in {"bra", "bra.uni"}:
                position = self._labels[item.operands[0].text]
                continue
            self._execute(item)
        raise EvaluationError("instruction limit reached")

    def _execute(self, item: Instruction) -> None:
        parts = item.opcode.split(".")
        root = parts[0]
        if root in {"ld", "st"}:
            self._memory_access(item, parts)
            return
        if root == "cvta":
            self._convert_address(item, parts)
            return
        destination = item.operands[0].text
        if root == "isspacep":
            space, _ = self._resolve(self._value(item.operands[1], 64))
            self._registers[destination] = int(space == parts[1])
            return
        bits = _width(parts[-1])
        if root == "selp":
            chosen = item.operands[1 if self._registers[item.operands[3].text] else 2]
            self._registers[destination] = self._value(chosen, bits)
            return
        inputs = [self._value(operand, bits) for operand in item.operands[1:]]
        if root == "setp":
            self._registers[destination] = _compare(parts[1], parts[2], inputs)
        elif root == "cvt":
            value = _signed(inputs[0], bits) if parts[2][0] == "s" else inputs[0]
            self._registers[destination] = value & ((1 << _width(parts[1])) - 1)
        elif root in {"mul", "mad"}:
            self._registers[destination] = _multiply(parts, inputs, bits)
        else:
            self._registers[destination] = _integer(root, parts[-1], inputs, bits)

    def _memory_access(self, item: Instruction, parts: list[str]) -> None:
        size = _width(parts[-1]) // 8
        load = parts[0] == "ld"
        operand = item.operands[1 if load else 0]
        if parts[1] == "param":
            self._registers[item.operands[0].text] = self._parameters[operand.text]
            return
        address = self._address(operand)
        space = parts[1]
        if len(parts) == 2:
            space, address = self._resolve(address)
        if load:
            value = self.memory[space].load(address, size)
            self._registers[item.operands[0].text] = value
        else:
            self.memory[space].store(address, size, self._value(item.operands[1], size * 8))

    def _convert_address(self, item: Instruction, parts: list[str]) -> None:
        value = self._value(item.operands[1], 64)
        if parts[1] == "to":
            space, address = self._resolve(value)
            if space != parts[2]:
                raise EvaluationError(f"cvta.to.{parts[2]} of a .{space} address is undefined")
        else:
            address = value + WINDOWS.get(parts[1], 0)
        self._registers[item.operands[0].text] = address


def _compare(relation: str, type_: str, inputs: list[int]) -> int:
    left, right = inputs
    if type_[0] == "s":
        left, right = (_signed(value, _width(type_)) for value in (left, right))
    return int(
        {
            "eq": left == right,
            "ne": left != right,
            "lt": left < right,
            "le": left <= right,
            "gt": left > right,
            "ge": left >= right,
        }[relation]
    )


def _multiply(parts: list[str], inputs: list[int], bits: int) -> int:
    if parts[1] == "wide" and parts[0] == "mad":
        raise EvaluationError("mad.wide is not evaluated")
    signed = parts[-1][0] == "s"
    values = [_signed(value, bits) if signed else value for value in inputs]
    product = values[0] * values[1]
    if parts[1] == "wide":
        return product & ((1 << (2 * bits)) - 1)
    if parts[1] == "hi":
        product >>= bits
    if parts[0] == "mad":
        product += values[2]
    return product & ((1 << bits) - 1)


def _integer(root: str, type_: str, inputs: list[int], bits: int) -> int:
    mask = (1 << bits) - 1
    if not re.fullmatch(r"[busf]\d+|pred", type_) or (type_[0] == "f" and root != "mov"):
        raise EvaluationError(f"unsupported type {type_}")
    if root == "mov":
        return inputs[0]
    if root == "not":
        return ~inputs[0] & mask
    left, right = inputs
    if type_[0] == "s" and root in {"min", "max", "shr"}:
        left = _signed(left, bits)
        right = _signed(right, bits) if root != "shr" else right
    if root in {"shl", "shr"}:
        # PTX clamps shift amounts larger than the register width.
        amount = min(right, bits)
        return (left << amount if root == "shl" else left >> amount) & mask
    results = {
        "add": left + right,
        "sub": left - right,
        "and": left & right,
        "or": left | right,
        "xor": left ^ right,
        "min": min(left, right),
        "max": max(left, right),
    }
    if root not in results:
        raise EvaluationError(f"unsupported instruction {root}")
    return results[root] & mask
