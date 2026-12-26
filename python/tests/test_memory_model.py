"""Rules of the memory model, checked against a plain host reference."""

from __future__ import annotations

import random

import pytest

from opencuda.memory_model import (
    PAGEABLE,
    PINNED,
    CopyState,
    Domain,
    Kind,
    MemoryModel,
    MemoryModelError,
    OutOfMemory,
    Route,
    Tile,
    Topology,
    device,
    plan_route,
    tile,
)

GPU0, GPU1, GPU2 = device(0), device(1), device(2)


def _topology(**changes: object) -> Topology:
    values: dict[str, object] = {
        "capacity": {0: 100, 1: 100, 2: 100},
        "pinned_capacity": 64,
        "peer_bandwidth": {(0, 1): 6e9},
    }
    return Topology(**{**values, **changes})  # type: ignore[arg-type]


def _loaded(content: bytes, *places: Domain, first: Domain = PAGEABLE) -> tuple[MemoryModel, int]:
    model = MemoryModel(_topology(), staging_chunk=8)
    handle = model.create(len(content))
    for place in (first, *places):
        model.place(handle, place)
    access = model.begin_write(handle, first, overwrite=True)
    access.data[:] = content
    model.end(access)
    return model, handle


def _sync(model: MemoryModel, handle: int, target: Domain) -> None:
    transfer = model.start_transfer(handle, target)
    if transfer is not None:
        model.finish_transfer(transfer)


def _read(model: MemoryModel, handle: int, place: Domain) -> bytes:
    access = model.begin_read(handle, place)
    content = bytes(access.data)
    model.end(access)
    return content


def test_a_new_copy_cannot_be_read() -> None:
    model, handle = _loaded(b"data", GPU0)
    with pytest.raises(MemoryModelError, match="stale"):
        model.begin_read(handle, GPU0)


def test_the_target_is_unreadable_until_the_event_is_observed() -> None:
    model, handle = _loaded(b"data", GPU0)
    transfer = model.start_transfer(handle, GPU0)
    assert transfer is not None
    with pytest.raises(MemoryModelError, match="pending"):
        model.begin_read(handle, GPU0)
    with pytest.raises(MemoryModelError, match="not finished"):
        model.begin_write(handle, PAGEABLE)
    model.finish_transfer(transfer)
    assert _read(model, handle, GPU0) == b"data"
    with pytest.raises(MemoryModelError, match="already finished"):
        model.finish_transfer(transfer)


def test_a_write_makes_every_other_copy_stale() -> None:
    model, handle = _loaded(b"old!", GPU0, GPU1)
    _sync(model, handle, GPU0)
    _sync(model, handle, GPU1)
    write = model.begin_write(handle, GPU0)
    assert set(model.states(handle).values()) == {CopyState.STALE, CopyState.WRITING}
    write.data[0:1] = b"b"
    model.end(write)
    with pytest.raises(MemoryModelError):
        model.begin_read(handle, PAGEABLE)
    _sync(model, handle, PAGEABLE)
    assert _read(model, handle, PAGEABLE) == b"bld!"


def test_readers_share_and_block_the_writer() -> None:
    model, handle = _loaded(b"data")
    first, second = model.begin_read(handle, PAGEABLE), model.begin_read(handle, PAGEABLE)
    model.end(first)
    with pytest.raises(MemoryModelError):
        model.begin_write(handle, PAGEABLE)
    with pytest.raises(TypeError):
        second.data[0] = 1
    model.end(second)
    model.end(model.begin_write(handle, PAGEABLE))


def test_an_access_ends_once() -> None:
    model, handle = _loaded(b"data")
    access = model.begin_read(handle, PAGEABLE)
    model.end(access)
    with pytest.raises(MemoryModelError, match="ended"):
        model.end(access)
    with pytest.raises(MemoryModelError, match="ended"):
        _ = access.data


def test_a_partial_write_needs_current_contents() -> None:
    model, handle = _loaded(b"data", GPU0)
    with pytest.raises(MemoryModelError, match="partial write"):
        model.begin_write(handle, GPU0)
    model.end(model.begin_write(handle, GPU0, overwrite=True))


def test_a_failed_write_leaves_no_current_copy() -> None:
    model, handle = _loaded(b"data", GPU0)
    _sync(model, handle, GPU0)
    model.end(model.begin_write(handle, GPU0), ok=False)
    assert set(model.states(handle).values()) == {CopyState.STALE}
    with pytest.raises(MemoryModelError, match="nothing to transfer"):
        model.start_transfer(handle, PAGEABLE)


def test_a_failed_transfer_keeps_the_source_and_frees_staging() -> None:
    model, handle = _loaded(b"data", GPU0)
    transfer = model.start_transfer(handle, GPU0)
    assert transfer is not None and model.used(PINNED) == 4
    model.finish_transfer(transfer, ok=False)
    assert model.used(PINNED) == 0
    assert model.states(handle) == {PAGEABLE: CopyState.VALID, GPU0: CopyState.STALE}


def test_cpu_fallback_must_synchronize_first() -> None:
    model, handle = _loaded(b"1234", GPU0, first=PINNED)
    _sync(model, handle, GPU0)
    kernel = model.begin_write(handle, GPU0)
    with pytest.raises(MemoryModelError, match="stale"):
        model.begin_read(handle, PINNED)
    with pytest.raises(MemoryModelError):
        model.start_transfer(handle, PINNED)
    kernel.data[:] = b"5678"
    model.end(kernel)
    _sync(model, handle, PINNED)
    assert _read(model, handle, PINNED) == b"5678"


def test_allocation_fails_instead_of_spilling() -> None:
    model = MemoryModel(_topology())
    handle = model.create(101)
    with pytest.raises(OutOfMemory):
        model.place(handle, GPU0)
    assert model.used(GPU0) == 0 and model.states(handle) == {}
    with pytest.raises(MemoryModelError, match="there is no device:9"):
        model.place(handle, device(9))


def test_staging_needs_pinned_memory() -> None:
    model = MemoryModel(_topology(pinned_capacity=2), staging_chunk=8)
    handle = model.create(4)
    model.place(handle, PAGEABLE)
    model.place(handle, GPU0)
    model.end(model.begin_write(handle, PAGEABLE, overwrite=True))
    with pytest.raises(OutOfMemory):
        model.start_transfer(handle, GPU0)
    assert model.states(handle)[GPU0] is CopyState.STALE
    model.end(model.begin_write(handle, PAGEABLE))


def test_the_only_current_copy_is_not_dropped_by_accident() -> None:
    model, handle = _loaded(b"data", GPU0)
    with pytest.raises(MemoryModelError, match="only current copy"):
        model.evict(handle, PAGEABLE)
    _sync(model, handle, GPU0)
    model.evict(handle, PAGEABLE)
    model.evict(handle, GPU0, discard=True)
    assert model.used(GPU0) == 0


def test_a_buffer_in_use_is_not_destroyed() -> None:
    model, handle = _loaded(b"data")
    access = model.begin_read(handle, PAGEABLE)
    with pytest.raises(MemoryModelError, match="in use"):
        model.destroy(handle)
    model.end(access)
    model.destroy(handle)
    with pytest.raises(MemoryModelError, match="unknown"):
        model.states(handle)


@pytest.mark.parametrize(
    ("source", "target", "route", "path"),
    [
        (PAGEABLE, PINNED, Route.HOST_COPY, [PAGEABLE, PINNED]),
        (PAGEABLE, GPU0, Route.STAGED, [PAGEABLE, PINNED, GPU0]),
        (GPU0, PAGEABLE, Route.STAGED, [GPU0, PINNED, PAGEABLE]),
        (PINNED, GPU0, Route.DIRECT, [PINNED, GPU0]),
        (GPU0, GPU1, Route.PEER, [GPU0, GPU1]),
        (GPU1, GPU0, Route.STAGED, [GPU1, PINNED, GPU0]),
    ],
)
def test_routes(source: Domain, target: Domain, route: Route, path: list[Domain]) -> None:
    assert plan_route(_topology(), source, target) == (route, path)


def test_the_shortest_then_fastest_source_is_used() -> None:
    model = MemoryModel(_topology(peer_bandwidth={(0, 2): 3e9, (1, 2): 9e9}), staging_chunk=8)
    handle = model.create(4)
    for place in (PAGEABLE, GPU0, GPU1, GPU2):
        model.place(handle, place)
    model.end(model.begin_write(handle, PAGEABLE, overwrite=True))
    _sync(model, handle, GPU0)
    _sync(model, handle, GPU1)
    transfer = model.start_transfer(handle, GPU2)
    assert transfer is not None
    assert (transfer.route, transfer.path) == (Route.PEER, [GPU1, GPU2])


@pytest.mark.parametrize(
    "peers", [{(0, 0): 1.0}, {(0, 9): 1.0}, {(0, 1): 0.0}, {(0, 1): float("nan")}]
)
def test_a_peer_entry_must_be_a_real_measurement(peers: dict[tuple[int, int], float]) -> None:
    with pytest.raises(ValueError):
        _topology(peer_bandwidth=peers)


def test_domains_are_well_formed() -> None:
    with pytest.raises(ValueError):
        Domain(Kind.DEVICE)
    with pytest.raises(ValueError):
        Domain(Kind.PINNED, 0)


def test_tiles_stay_separate_allocations() -> None:
    assert tile(250, {0: 100, 1: 100, 2: 100}, [0, 1, 2]) == [
        Tile(0, 0, 100),
        Tile(1, 100, 100),
        Tile(2, 200, 50),
    ]
    assert tile(50, {0: 0, 1: 100}, [0, 1]) == [Tile(1, 0, 50)]
    with pytest.raises(OutOfMemory):
        tile(201, {0: 100, 1: 100}, [0, 1])
    with pytest.raises(ValueError, match="twice"):
        tile(10, {0: 100}, [0, 0])


@pytest.mark.parametrize("seed", range(20))
def test_random_use_always_matches_a_host_reference(seed: int) -> None:
    rng = random.Random(seed)
    places = [PAGEABLE, PINNED, GPU0, GPU1, GPU2]
    model = MemoryModel(_topology(), staging_chunk=8)
    handle = model.create(8)
    for place in places:
        model.place(handle, place)
    reference = bytearray(8)
    first = model.begin_write(handle, PAGEABLE, overwrite=True)
    first.data[:] = reference
    model.end(first)
    for _ in range(300):
        place = rng.choice(places)
        _sync(model, handle, place)
        assert _read(model, handle, place) == reference
        if rng.random() < 0.5:
            index, value = rng.randrange(8), rng.randrange(256)
            access = model.begin_write(handle, place)
            access.data[index] = value
            reference[index] = value
            model.end(access)
            valid = [p for p, state in model.states(handle).items() if state is CopyState.VALID]
            assert valid == [place]
    assert model.used(PINNED) == 8
