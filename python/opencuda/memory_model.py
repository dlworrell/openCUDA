"""Memory residency model: which copy of a buffer is current, and who may use it.

This is an executable specification for issue #31, run on ordinary host memory.
It never touches a GPU. docs/MEMORY_MODEL.md explains the rules. Each GPU is a
separate memory domain, and nothing here presents several of them as one.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from itertools import count


class MemoryModelError(RuntimeError):
    """An access would break the rules of the model."""


class OutOfMemory(MemoryModelError):
    """The requested domain has no room. The model never moves the request elsewhere."""


class Kind(str, Enum):
    PAGEABLE = "pageable"
    PINNED = "pinned"
    DEVICE = "device"


@dataclass(frozen=True, slots=True)
class Domain:
    """One physical memory. ``device`` is set only for GPU memory."""

    kind: Kind
    device: int | None = None

    def __post_init__(self) -> None:
        if (self.kind is Kind.DEVICE) != (self.device is not None):
            raise ValueError("a device number belongs to device memory, and only there")

    def __str__(self) -> str:
        return self.kind.value if self.device is None else f"device:{self.device}"


PAGEABLE = Domain(Kind.PAGEABLE)
PINNED = Domain(Kind.PINNED)


def device(number: int) -> Domain:
    return Domain(Kind.DEVICE, number)


class CopyState(str, Enum):
    STALE = "stale"
    PENDING = "pending"
    VALID = "valid"
    WRITING = "writing"


class Route(str, Enum):
    HOST_COPY = "host-copy"
    DIRECT = "direct"
    PEER = "peer"
    STAGED = "staged"


@dataclass(frozen=True, slots=True)
class Topology:
    """What was discovered or measured. Nothing is assumed from the board layout.

    ``peer_bandwidth`` maps ``(source, destination)`` to measured bytes per
    second. A missing direction means that peer copies are not used for it.
    """

    capacity: Mapping[int, int]
    pinned_capacity: int
    peer_bandwidth: Mapping[tuple[int, int], float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.pinned_capacity < 0 or any(size < 0 for size in self.capacity.values()):
            raise ValueError("a capacity cannot be negative")
        for (source, target), rate in self.peer_bandwidth.items():
            if source == target or source not in self.capacity or target not in self.capacity:
                raise ValueError(f"not a pair of known devices: {source}, {target}")
            if not 0 < rate < float("inf"):
                raise ValueError("a measured bandwidth must be positive and finite")


def plan_route(topology: Topology, source: Domain, target: Domain) -> tuple[Route, list[Domain]]:
    """Return the route and every memory the data passes through, in order."""
    if source == target:
        raise ValueError("the source and target are the same memory")
    if source.device is None and target.device is None:
        return Route.HOST_COPY, [source, target]
    if source.device is not None and target.device is not None:
        if (source.device, target.device) in topology.peer_bandwidth:
            return Route.PEER, [source, target]
        return Route.STAGED, [source, PINNED, target]
    if PAGEABLE in (source, target):
        return Route.STAGED, [source, PINNED, target]
    return Route.DIRECT, [source, target]


@dataclass(slots=True)
class _Copy:
    data: bytearray
    state: CopyState = CopyState.STALE
    readers: int = 0

    @property
    def busy(self) -> bool:
        return self.readers > 0 or self.state in (CopyState.PENDING, CopyState.WRITING)


@dataclass(slots=True)
class _Buffer:
    size: int
    copies: dict[Domain, _Copy] = field(default_factory=dict)


@dataclass(eq=False, slots=True)
class Access:
    """Permission to use one copy until it is given back."""

    buffer: int
    domain: Domain
    writing: bool
    _view: memoryview | None

    @property
    def data(self) -> memoryview:
        if self._view is None:
            raise MemoryModelError("this access has ended")
        return self._view


@dataclass(eq=False, slots=True)
class Transfer:
    """A copy in progress. The target is not readable until it is finished."""

    buffer: int
    route: Route
    path: list[Domain]
    staging_bytes: int
    done: bool = False


class MemoryModel:
    """Tracks every copy of every buffer in explicit steps."""

    def __init__(self, topology: Topology, *, staging_chunk: int = 1 << 20) -> None:
        if staging_chunk <= 0:
            raise ValueError("the staging chunk must be positive")
        self.topology = topology
        self._staging_chunk = staging_chunk
        self._buffers: dict[int, _Buffer] = {}
        self._ids = count(1)
        self._used: dict[Domain, int] = {}

    # Allocation

    def create(self, size: int) -> int:
        """Create a buffer without storage and return an opaque handle."""
        if size <= 0:
            raise ValueError("a buffer needs a positive size")
        handle = next(self._ids)
        self._buffers[handle] = _Buffer(size)
        return handle

    def place(self, handle: int, domain: Domain) -> None:
        """Reserve storage in one domain. The new copy is stale."""
        buffer = self._buffer(handle)
        if domain in buffer.copies:
            raise MemoryModelError(f"the buffer already has storage in {domain}")
        self._reserve(domain, buffer.size)
        buffer.copies[domain] = _Copy(bytearray(buffer.size))

    def evict(self, handle: int, domain: Domain, *, discard: bool = False) -> None:
        """Release one copy. Losing the only current copy must be asked for."""
        buffer = self._buffer(handle)
        copy = self._copy(handle, domain)
        if copy.busy:
            raise MemoryModelError(f"the copy in {domain} is in use")
        others = any(
            other.state is CopyState.VALID
            for place, other in buffer.copies.items()
            if place != domain
        )
        if copy.state is CopyState.VALID and not others and not discard:
            raise MemoryModelError(f"{domain} holds the only current copy")
        del buffer.copies[domain]
        self._release(domain, buffer.size)

    def destroy(self, handle: int) -> None:
        """Release the buffer. It must not be in use anywhere."""
        buffer = self._buffer(handle)
        if any(copy.busy for copy in buffer.copies.values()):
            raise MemoryModelError("the buffer is in use")
        for domain in buffer.copies:
            self._release(domain, buffer.size)
        del self._buffers[handle]

    def used(self, domain: Domain) -> int:
        return self._used.get(domain, 0)

    def states(self, handle: int) -> dict[Domain, CopyState]:
        return {place: copy.state for place, copy in self._buffer(handle).copies.items()}

    # Access

    def begin_read(self, handle: int, domain: Domain) -> Access:
        """Allow reads of one current copy. Several readers may share it."""
        copy = self._copy(handle, domain)
        if copy.state is not CopyState.VALID:
            raise MemoryModelError(f"the copy in {domain} is {copy.state.value}, not valid")
        copy.readers += 1
        return Access(handle, domain, False, memoryview(copy.data).toreadonly())

    def begin_write(self, handle: int, domain: Domain, *, overwrite: bool = False) -> Access:
        """Give one domain the only right to write. Every other copy becomes stale.

        Without ``overwrite`` the copy must be current, because a partial write
        to a stale copy would mix old and new data.
        """
        buffer = self._buffer(handle)
        copy = self._copy(handle, domain)
        if any(other.busy for other in buffer.copies.values()):
            raise MemoryModelError("another access or transfer has not finished")
        if copy.state is not CopyState.VALID and not overwrite:
            raise MemoryModelError(f"the copy in {domain} is stale, so a partial write is unsafe")
        for other in buffer.copies.values():
            other.state = CopyState.STALE
        copy.state = CopyState.WRITING
        return Access(handle, domain, True, memoryview(copy.data))

    def end(self, access: Access, *, ok: bool = True) -> None:
        """Finish an access. A failed write leaves no current copy."""
        view = access.data
        copy = self._copy(access.buffer, access.domain)
        view.release()
        access._view = None
        if access.writing:
            copy.state = CopyState.VALID if ok else CopyState.STALE
        else:
            copy.readers -= 1

    # Transfer

    def start_transfer(self, handle: int, target: Domain) -> Transfer | None:
        """Begin to bring ``target`` up to date. Return None if it already is."""
        buffer = self._buffer(handle)
        copy = self._copy(handle, target)
        if copy.state is CopyState.VALID:
            return None
        if copy.busy:
            raise MemoryModelError(f"the copy in {target} is {copy.state.value}")
        route, path = self._best_source(buffer, target)
        staging = 0
        if route is Route.STAGED:
            staging = min(buffer.size, self._staging_chunk)
            self._reserve(PINNED, staging)
        buffer.copies[path[0]].readers += 1
        copy.state = CopyState.PENDING
        return Transfer(handle, route, path, staging)

    def finish_transfer(self, transfer: Transfer, *, ok: bool = True) -> None:
        """Record that the event was observed. Only then may the target be read."""
        if transfer.done:
            raise MemoryModelError("this transfer has already finished")
        source = self._copy(transfer.buffer, transfer.path[0])
        target = self._copy(transfer.buffer, transfer.path[-1])
        if ok:
            target.data[:] = source.data
        target.state = CopyState.VALID if ok else CopyState.STALE
        source.readers -= 1
        if transfer.staging_bytes:
            self._release(PINNED, transfer.staging_bytes)
        transfer.done = True

    def _best_source(self, buffer: _Buffer, target: Domain) -> tuple[Route, list[Domain]]:
        plans = [
            plan_route(self.topology, place, target)
            for place, copy in buffer.copies.items()
            if copy.state is CopyState.VALID
        ]
        if not plans:
            raise MemoryModelError("no copy is current, so there is nothing to transfer")

        def cost(plan: tuple[Route, list[Domain]]) -> tuple[int, float, str]:
            _, path = plan
            source = path[0]
            rate = 0.0
            if source.device is not None and target.device is not None:
                rate = self.topology.peer_bandwidth.get((source.device, target.device), 0.0)
            return len(path), -rate, str(source)

        return min(plans, key=cost)

    # Bookkeeping

    def _buffer(self, handle: int) -> _Buffer:
        try:
            return self._buffers[handle]
        except KeyError:
            raise MemoryModelError("unknown or released buffer") from None

    def _copy(self, handle: int, domain: Domain) -> _Copy:
        try:
            return self._buffer(handle).copies[domain]
        except KeyError:
            raise MemoryModelError(f"the buffer has no storage in {domain}") from None

    def _reserve(self, domain: Domain, size: int) -> None:
        limit: int | None = None
        if domain.device is not None:
            if domain.device not in self.topology.capacity:
                raise MemoryModelError(f"there is no {domain}")
            limit = self.topology.capacity[domain.device]
        elif domain == PINNED:
            limit = self.topology.pinned_capacity
        if limit is not None and self.used(domain) + size > limit:
            raise OutOfMemory(f"{domain} has {limit - self.used(domain)} bytes free, not {size}")
        self._used[domain] = self.used(domain) + size

    def _release(self, domain: Domain, size: int) -> None:
        self._used[domain] -= size


@dataclass(frozen=True, slots=True)
class Tile:
    """A part of a larger array with one home device."""

    device: int
    offset: int
    size: int


def tile(size: int, free: Mapping[int, int], devices: Sequence[int]) -> list[Tile]:
    """Split an array over devices, in order, by the space each one has free.

    The result is a list of separate allocations. No device can address
    another device's tile unless a measured peer route exists.
    """
    if size <= 0:
        raise ValueError("an array needs a positive size")
    if len(set(devices)) != len(devices):
        raise ValueError("a device is listed twice")
    tiles: list[Tile] = []
    offset = 0
    for number in devices:
        part = min(free[number], size - offset)
        if part > 0:
            tiles.append(Tile(number, offset, part))
            offset += part
    if offset < size:
        raise OutOfMemory(f"the devices hold {offset} of {size} bytes")
    return tiles
