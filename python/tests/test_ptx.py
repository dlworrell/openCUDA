from __future__ import annotations

import itertools
import json
from pathlib import Path

import pytest

from opencuda.ptx.__main__ import main
from opencuda.ptx.evaluate import WINDOWS, EvaluationError, Evaluator
from opencuda.ptx.lowering import IN_BOUNDS, REGISTRY, LoweringResult, Options, lower_text
from opencuda.ptx.parser import Instruction, PtxError, parse, render

SPECIALIZE = Options(specialize_addresses=True)
SPECIALIZE_IN_BOUNDS = Options(specialize_addresses=True, assume_in_bounds=True)
FIXTURE = Path(__file__).parent / "fixtures" / "ptx" / "nvcc-11.4-spaces.ptx.txt"

REGISTERS = """
    .reg .pred %p<4>;
    .reg .b32 %r<16>;
    .reg .b64 %rd<16>;
"""


def _module(body: str, *, target: str = "sm_80", version: str = "7.4") -> str:
    return f"""
.version {version}
.target {target}
.address_size 64
.global .align 4 .b32 table[4];
.visible .entry kernel(
    .param .u64 pointer,
    .param .u64 .ptr .global .align 4 marked,
    .param .u32 value
)
{{
    {REGISTERS}
    .shared .align 4 .b32 scratch[4];
    .local .align 4 .b32 stack[4];
    {body}
    ret;
}}
"""


def _refusal(result: LoweringResult) -> str:
    assert result.ptx is None
    assert result.report["output"] is None
    events = result.report["transforms"]
    refused = [item["reason"] for item in events if item["action"] == "refused"]
    return "; ".join([*result.report["problems"], *refused])


def _only_access(result: LoweringResult) -> dict[str, object]:
    (access,) = result.report["generic_accesses"]
    return dict(access)


# --- parser -----------------------------------------------------------------


def test_real_compiler_output_round_trips() -> None:
    module = parse(FIXTURE.read_text(encoding="utf-8"))
    printed = render(module)
    assert parse(printed) == module
    assert render(parse(printed)) == printed


@pytest.mark.parametrize(
    "body",
    [
        "call (%r1), helper, (%r2);",
        "{ { mov.u32 %r1, 0; } }",
        "{ inside: mov.u32 %r1, 0; }",
        "{ .reg .b32 %t; .reg .b32 %t; }",
        "{ .reg .b32 %t; } mov.u32 %t, 0;",
        "{ mov.u32 %r1, 0;",
        "mov.u32 %unknown.x, 0;",
        ".pragma \"nounroll\";",
        "mov.u32 %r99, 0;",
        "mov.u32 %r1, 0,;",
        "mov.u32 %r1, 0",
        "scratch: mov.u32 %r1, 0;",
        "%r1: mov.u32 %r1, 0;",
        ".reg .b32 %r<2>;",
        "/* open",
        "mov.u32 %r1, #0;",
        "ld.global.v2.u32 {%r1, %r2}, [%rd1];",
    ],
)
def test_unknown_syntax_is_refused(body: str) -> None:
    source = _module(body)
    with pytest.raises(PtxError):
        parse(source)
    assert _refusal(lower_text(source)).startswith("line ")


@pytest.mark.parametrize(
    "header",
    [
        "",
        ".version 7.4",
        ".version x\n.target sm_37\n.address_size 64",
        ".version 7.4\n.target sm_37, debug\n.address_size 64",
        ".version 7.4\n.target sm_37\n.address_size 64\n.func f() { ret; }",
        ".version 7.4\n.target sm_37\n.address_size 64",
        ".version 7.4\n.target sm_37\n.address_size 32\n.entry k() { ret; }",
    ],
)
def test_bad_or_empty_modules_are_refused(header: str) -> None:
    assert _refusal(lower_text(header))


def test_a_target_with_a_letter_is_refused_and_not_a_crash() -> None:
    result = lower_text(_module("ret;", target="sm_90a", version="8.0"))
    assert _refusal(result)
    assert "unsupported .target 'sm_90a'" in json.dumps(result.report)


def test_scratch_blocks_keep_their_registers_apart() -> None:
    block = "{ .reg .b32 %t; mov.u32 %t, 1; mov.u32 %r1, %t; }"
    module = parse(_module(block + block))
    names = [str(item.operands[0]) for item in module.kernels[0].body if len(item.operands) == 2]
    assert names == ["%t_scope0", "%r1", "%t_scope1", "%r1"]


# --- target rules -----------------------------------------------------------


def test_retarget_keeps_instructions_and_caps_the_version() -> None:
    result = lower_text(_module("mov.u32 %r1, 7;", version="8.3"))
    assert result.ptx is not None
    assert result.report["source"] == {"version": "8.3", "target": "sm_80"}
    assert result.report["output"] == {"version": "7.4", "target": "sm_37"}
    assert "mov.u32 %r1, 7;" in result.ptx


@pytest.mark.parametrize(
    "instruction",
    [
        "match.any.sync.b32 %r1, %r2, 0xffffffff;",
        "bar.warp.sync 0xffffffff;",
        "fence.acq_rel.sys;",
        "add.f32 %r1, %r2, %r3;",
        "ld.volatile.global.u32 %r1, [%rd1];",
        "atom.global.add.u32 %r1, [%rd1], %r2;",
        "made.up %r1;",
        "mov.u32 %r1;",
        "bra nowhere;",
        "ld.u32 %r1, %rd1;",
        "mov.u32 4, %r1;",
    ],
)
def test_instructions_not_reviewed_for_kepler_are_refused(instruction: str) -> None:
    assert _refusal(lower_text(_module(instruction)))


CONVERGED = ["shfl.sync.up.b32 %r1|%p1, %r2, 1, 0, 0xffffffff;", "bar.sync 0;"]


@pytest.mark.parametrize("instruction", CONVERGED)
def test_synchronized_instructions_are_kept_in_straight_line_code(instruction: str) -> None:
    result = lower_text(_module(f"mov.u32 %r2, %tid.x; {instruction}"))
    assert result.ptx is not None
    assert instruction in result.ptx


@pytest.mark.parametrize("instruction", CONVERGED)
@pytest.mark.parametrize(
    "before",
    ["@%p1 bra skip; skip:", "@%p1 ret;", "@%p1 exit;", "again:", "bra skip; skip:", "@%p2"],
)
def test_synchronized_instructions_are_refused_when_the_warp_may_split(
    instruction: str, before: str
) -> None:
    source = f"setp.eq.u32 %p1, %r3, 0; {before} {instruction}"
    assert "warp" in (reason := _refusal(lower_text(_module(source)))) or "guard" in reason
    # Code already built for sm_6x or older has to meet the same condition itself.
    assert lower_text(_module(source, target="sm_60")).accepted


@pytest.mark.parametrize("mask", ["%r4", "0x0000ffff", "0"])
def test_shuffle_with_a_partial_or_unknown_mask_is_refused(mask: str) -> None:
    result = lower_text(_module(f"shfl.sync.up.b32 %r1, %r2, 1, 0, {mask};"))
    assert "member mask" in _refusal(result)


# --- lop3 -------------------------------------------------------------------

LOP3 = """
    ld.param.u64 %rd1, [pointer];
    cvta.to.global.u64 %rd2, %rd1;
    ld.global.u32 %r1, [%rd2];
    ld.global.u32 %r2, [%rd2+4];
    ld.global.u32 %r3, [%rd2+8];
    {instruction}
    st.global.u32 [%rd2+12], {result};
"""


def _run_lop3(ptx: str, inputs: tuple[int, int, int]) -> int:
    module = parse(ptx)
    evaluator = Evaluator(module, module.kernels[0])
    evaluator.memory["global"].buffers[0x5000] = bytearray(16)
    for index, value in enumerate(inputs):
        evaluator.memory["global"].store(0x5000 + 4 * index, 4, value)
    evaluator.run({"pointer": 0x5000})
    return evaluator.memory["global"].load(0x500C, 4)


def test_every_lop3_truth_table_matches_the_definition() -> None:
    # These inputs hold each of the eight input combinations in every nibble pair.
    inputs = (0xF0F0F0F0, 0xCCCCCCCC, 0xAAAAAAAA)
    for table in range(256):
        body = LOP3.format(instruction=f"lop3.b32 %r4, %r1, %r2, %r3, {table};", result="%r4")
        result = lower_text(_module(body))
        assert result.ptx is not None
        assert "lop3" not in result.ptx
        assert _run_lop3(result.ptx, inputs) == table * 0x01010101


@pytest.mark.parametrize("table", [0x1A, 0x96, 0xE8, 0x00, 0xFF, 0xF0, 0xCA])
@pytest.mark.parametrize("destination", ["%r1", "%r2", "%r3"])
def test_lop3_may_overwrite_its_own_input(table: int, destination: str) -> None:
    body = LOP3.format(
        instruction=f"lop3.b32 {destination}, %r1, %r2, %r3, {table:#x};", result=destination
    )
    result = lower_text(_module(body))
    assert result.ptx is not None
    assert _run_lop3(result.ptx, (0xF0F0F0F0, 0xCCCCCCCC, 0xAAAAAAAA)) == table * 0x01010101


def test_lop3_accepts_constant_inputs_and_keeps_its_guard() -> None:
    body = LOP3.format(
        instruction="mov.u32 %r4, 5; setp.eq.u32 %p1, %r1, 0;"
        " @!%p1 lop3.b32 %r4, %r1, 0xCCCCCCCC, 0xAAAAAAAA, 0x96;",
        result="%r4",
    )
    result = lower_text(_module(body))
    assert result.ptx is not None
    assert _run_lop3(result.ptx, (0xF0F0F0F0, 0, 0)) == 0x96969696
    assert _run_lop3(result.ptx, (0, 0, 0)) == 5


@pytest.mark.parametrize(
    "instruction",
    [
        "lop3.b32 %r4, %r1, %r2, %r3, %r5;",
        "lop3.b32 %r4, %r1, %r2, %r3, 256;",
        "lop3.b32 %r4, %r1, %r2, %r3, -1;",
        "lop3.b32 %r4, %r1, %r2, %r3, 1.5;",
        "lop3.b32 %r4, %r1, %r2, 1.5, 3;",
        "lop3.b32 %r4, %r1, %r2, %r3;",
        "lop3.and.b32 %r4|%p1, %r1, %r2, %r3, 0x80, %p2;",
    ],
)
def test_other_lop3_forms_are_refused(instruction: str) -> None:
    assert _refusal(lower_text(_module(instruction)))


def test_temporary_registers_do_not_collide() -> None:
    body = ".reg .b32 %oclw<3>; mov.u32 %oclw0, 1; lop3.b32 %r4, %r1, %r2, %r3, 0x96;"
    result = lower_text(_module(body))
    assert result.ptx is not None
    parse(result.ptx)


# --- address spaces ---------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "space"),
    [
        ("mov.u64 %rd1, table; cvta.global.u64 %rd2, %rd1;", "global"),
        ("mov.u64 %rd1, scratch; cvta.shared.u64 %rd2, %rd1;", "shared"),
        ("cvta.shared.u64 %rd2, scratch;", "shared"),
        ("mov.u64 %rd1, stack; cvta.local.u64 %rd2, %rd1;", "local"),
        ("ld.param.u64 %rd1, [marked]; cvta.global.u64 %rd2, %rd1;", "global"),
        ("cvta.shared.u64 %rd1, scratch; mov.b64 %rd3, %rd1; add.u64 %rd2, %rd3, 0;", "shared"),
        (
            "cvta.global.u64 %rd2, table; @%p1 bra other; bra end;"
            " other: cvta.global.u64 %rd2, table; end:",
            "global",
        ),
        (
            "cvta.global.u64 %rd2, table; loop: @%p1 bra loop;",
            "global",
        ),
    ],
)
def test_proven_addresses_are_specialized(body: str, space: str) -> None:
    result = lower_text(_module(f"{body} ld.u32 %r1, [%rd2];"), SPECIALIZE)
    assert result.ptx is not None
    access = _only_access(result)
    assert (access["class"], access["action"]) == (f"proven-{space}", "specialized")
    assert f"ld.{space}.u32 %r1, [%ocla0];" in result.ptx


@pytest.mark.parametrize(
    "body",
    [
        "ld.param.u64 %rd2, [pointer];",
        "ld.param.u64 %rd2, [marked];",
        "mov.u64 %rd2, scratch;",
        "",
        "cvta.shared.u64 %rd2, scratch; @%p1 cvta.global.u64 %rd2, table;",
        "cvta.shared.u64 %rd2, scratch; @%p1 bra end; cvta.global.u64 %rd2, table; end:",
        "cvta.shared.u64 %rd1, scratch; cvta.global.u64 %rd3, table;"
        " selp.b64 %rd2, %rd1, %rd3, %p1;",
        "cvta.shared.u64 %rd1, scratch; add.u64 %rd2, %rd1, 4;",
        "cvta.shared.u64 %rd1, scratch; add.u64 %rd2, %rd1, %rd4;",
        "cvta.shared.u64 %rd1, scratch; xor.b64 %rd2, %rd1, 0;",
        "cvta.global.u64 %rd1, table; ld.global.u64 %rd2, [%rd1];",
        "cvta.shared.u64 %rd2, scratch; loop: ld.param.u64 %rd2, [pointer]; @%p1 bra loop;",
    ],
)
def test_unproven_addresses_stay_generic(body: str) -> None:
    result = lower_text(_module(f"{body} ld.u32 %r1, [%rd2];"), SPECIALIZE)
    assert result.ptx is not None
    access = _only_access(result)
    assert (access["class"], access["action"]) == ("ambiguous", "kept-generic")
    assert "ld.u32 %r1, [%rd2];" in result.ptx


def test_in_bounds_arithmetic_is_used_only_when_allowed_and_is_reported() -> None:
    source = _module(
        "cvta.shared.u64 %rd1, scratch; add.u64 %rd2, %rd4, %rd1; ld.u32 %r1, [%rd2+4];"
    )
    assert _only_access(lower_text(source, SPECIALIZE))["class"] == "ambiguous"
    allowed = _only_access(lower_text(source, SPECIALIZE_IN_BOUNDS))
    assert allowed["class"] == "proven-shared"
    assert allowed["assumptions"] == [IN_BOUNDS]


@pytest.mark.parametrize(
    ("arithmetic", "expected"),
    [
        ("add.u64 %rd2, %rd1, %rd3;", "ambiguous"),
        ("sub.u64 %rd2, %rd4, %rd1;", "ambiguous"),
        ("or.b64 %rd2, %rd1, %rd4;", "ambiguous"),
        ("sub.u64 %rd2, %rd1, 4;", "proven-shared"),
    ],
)
def test_allowing_in_bounds_arithmetic_does_not_allow_anything_else(
    arithmetic: str, expected: str
) -> None:
    source = f"cvta.shared.u64 %rd1, scratch; cvta.shared.u64 %rd3, scratch; {arithmetic}"
    result = lower_text(_module(f"{source} ld.u32 %r1, [%rd2];"), SPECIALIZE_IN_BOUNDS)
    assert _only_access(result)["class"] == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("@%p1 ld.u32 %r1, [%rd1];", "runtime-discriminated"),
        ("@!%p1 bra end; ld.u32 %r1, [%rd1]; end:", "runtime-discriminated"),
        ("@!%p1 ld.u32 %r1, [%rd1];", "ambiguous"),
        ("ld.u32 %r1, [%rd1];", "ambiguous"),
        ("@%p1 bra end; ld.u32 %r1, [%rd1]; end:", "ambiguous"),
        ("setp.eq.u32 %p1, %r1, 0; @%p1 ld.u32 %r1, [%rd1];", "ambiguous"),
        ("ld.param.u64 %rd1, [pointer]; @%p1 ld.u32 %r1, [%rd1];", "ambiguous"),
    ],
)
def test_isspacep_only_helps_where_its_result_holds(body: str, expected: str) -> None:
    source = f"ld.param.u64 %rd1, [pointer]; isspacep.shared %p1, %rd1; {body}"
    result = lower_text(_module(source), SPECIALIZE)
    access = _only_access(result)
    assert access["class"] == expected
    assert access["space"] == ("shared" if expected == "runtime-discriminated" else None)


def test_addresses_are_left_alone_by_default() -> None:
    result = lower_text(_module("cvta.shared.u64 %rd2, scratch; ld.u32 %r1, [%rd2];"))
    assert _only_access(result)["action"] == "kept-generic"
    assert result.ptx is not None
    assert "ld.u32 %r1, [%rd2];" in result.ptx


# A pointer chosen at run time between shared and global memory, as in issue #29.
MIXED = """
    ld.param.u64 %rd1, [pointer];
    cvta.to.global.u64 %rd5, %rd1;
    ld.global.u32 %r2, [%rd5];
    mov.u32 %r3, 1234;
    st.shared.u32 [scratch], %r3;
    cvta.shared.u64 %rd2, scratch;
    setp.ne.u32 %p1, %r2, 0;
    selp.b64 %rd3, %rd2, %rd1, %p1;
    ld.u32 %r1, [%rd3];
    st.global.u32 [%rd5+4], %r1;
"""


def _run_mixed(ptx: str, choose_shared: int) -> int:
    module = parse(ptx)
    evaluator = Evaluator(module, module.kernels[0])
    evaluator.memory["global"].buffers[0x5000] = bytearray(8)
    evaluator.memory["global"].store(0x5000, 4, choose_shared)
    evaluator.run({"pointer": 0x5000})
    return evaluator.memory["global"].load(0x5004, 4)


def test_blind_global_rewrite_breaks_a_mixed_pointer_and_ours_does_not() -> None:
    result = lower_text(_module(MIXED), SPECIALIZE_IN_BOUNDS)
    assert result.ptx is not None
    assert _only_access(result)["class"] == "ambiguous"
    assert _run_mixed(result.ptx, choose_shared=1) == 1234
    assert _run_mixed(result.ptx, choose_shared=0) == 0

    blind = render(parse(_module(MIXED))).replace("ld.u32", "ld.global.u32")
    assert _run_mixed(blind, choose_shared=0) == 0
    with pytest.raises(EvaluationError, match="outside every buffer"):
        _run_mixed(blind, choose_shared=1)


def test_specialized_code_computes_the_same_result() -> None:
    body = """
        ld.param.u64 %rd1, [marked];
        cvta.global.u64 %rd2, %rd1;
        cvta.shared.u64 %rd3, scratch;
        ld.u32 %r1, [%rd2+4];
        st.u32 [%rd3+8], %r1;
        ld.u32 %r2, [%rd3+8];
        add.u32 %r2, %r2, 1;
        st.u32 [%rd2], %r2;
    """
    original = render(parse(_module(body)))
    result = lower_text(original, SPECIALIZE_IN_BOUNDS)
    assert result.ptx is not None
    assert {item["action"] for item in result.report["generic_accesses"]} == {"specialized"}
    outcomes = []
    for text in (original, result.ptx):
        module = parse(text)
        evaluator = Evaluator(module, module.kernels[0])
        evaluator.memory["global"].buffers[0x5000] = bytearray(range(8))
        evaluator.run({"marked": 0x5000})
        outcomes.append(bytes(evaluator.memory["global"].buffers[0x5000]))
    assert outcomes[0] == outcomes[1] == (0x07060505).to_bytes(4, "little") + bytes(range(4, 8))


@pytest.mark.parametrize("count", [0, 1, 7])  # input, shared and local pointers in turn
def test_real_compiler_output_computes_the_same_result_after_lowering(count: int) -> None:
    original = FIXTURE.read_text(encoding="utf-8")
    result = lower_text(original, SPECIALIZE_IN_BOUNDS)
    assert result.ptx is not None
    lane = 2
    values = [11, 22, 33, 44]
    # One thread writes only its own slot, so the neighbour it reads is still zero.
    expected = {0: values[lane], 1: values[lane], 7: count}[count]
    prefix = "_Z6spacesPiPKii_param_"
    for text in (original, result.ptx):
        module = parse(text)
        evaluator = Evaluator(module, module.kernels[0], {"%tid.x": lane})
        memory = evaluator.memory["global"]
        memory.buffers[0x5000] = bytearray(16)
        memory.buffers[0x6000] = bytearray(b"".join(v.to_bytes(4, "little") for v in values))
        evaluator.run({f"{prefix}0": 0x5000, f"{prefix}1": 0x6000, f"{prefix}2": count})
        assert memory.load(0x5000 + 4 * lane, 4) == expected


def test_windows_do_not_overlap() -> None:
    for first, second in itertools.combinations(WINDOWS.values(), 2):
        assert abs(first - second) >= 0x1_0000


# --- reports and command line -----------------------------------------------


def test_compiler_output_is_classified() -> None:
    result = lower_text(FIXTURE.read_text(encoding="utf-8"), SPECIALIZE_IN_BOUNDS)
    assert result.accepted
    classes = [item["class"] for item in result.report["generic_accesses"]]
    assert "ambiguous" in classes
    json.dumps(result.report)


def test_every_reported_transform_is_registered() -> None:
    body = "lop3.b32 %r1, %r2, %r3, %r4, 0x96; bar.sync 0;"
    result = lower_text(_module(body))
    for event in result.report["transforms"]:
        assert event["transform"] in REGISTRY
        assert REGISTRY[event["transform"]].preconditions


def test_rewritten_instructions_are_all_accepted_on_a_second_pass() -> None:
    body = "lop3.b32 %r1, %r2, %r3, %r4, 0x1a; cvta.shared.u64 %rd2, scratch; ld.u32 %r1, [%rd2];"
    first = lower_text(_module(body), SPECIALIZE)
    assert first.ptx is not None
    second = lower_text(first.ptx, SPECIALIZE)
    assert second.ptx == first.ptx
    assert all(isinstance(item, Instruction) for item in parse(first.ptx).kernels[0].body)


def test_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "in.txt"
    output = tmp_path / "out.txt"
    source.write_text(_module("mov.u32 %r1, 7;"), encoding="utf-8")
    assert main([str(source), "--output", str(output)]) == 0
    assert ".target sm_37" in output.read_text(encoding="utf-8")
    assert json.loads(capsys.readouterr().out)["accepted"] is True

    output.unlink()
    source.write_text(_module("made.up %r1;"), encoding="utf-8")
    assert main([str(source), "--output", str(output)]) == 1
    assert not output.exists()
    assert main([str(tmp_path / "missing")]) == 2
