#!/usr/bin/env python3
"""The RV64 machine code of the libffi port, and the assembler that encodes it.

A WebAssembly module cannot call a function whose signature it only learns at run time, and
it cannot make a new function. Both go through RV64 code, which the kernel interprets
(wasmos `docs/abi.md` section 12):

- `ffi_call` fills a `struct rv64_call` and calls the **call stub**. The stub loads the
  argument registers and the stack arguments from it and jumps to the target. If the target
  is a WebAssembly function, the kernel takes the arguments from the registers according to
  that function's own signature.
- A closure is a 24-byte **trampoline** that jumps to the **closure entry**. The entry saves
  the argument registers and calls `ffi_closure_inner`, a WebAssembly function of libffi.

The toolchain has no RISC-V assembler, so the few instructions needed are encoded here.
`tests/test_libffi_rv64_stubs.py` compares every word with what `llvm-mc` gave for the same
source.
"""

from __future__ import annotations

import pathlib

# Integer registers (the ABI names) and the floating-point argument registers.
X = {
    "zero": 0, "ra": 1, "sp": 2, "t0": 5, "t1": 6, "t2": 7, "s0": 8, "s1": 9,
    "a0": 10, "a1": 11, "a2": 12, "a3": 13, "a4": 14, "a5": 15, "a6": 16, "a7": 17,
    "t3": 28,
}
F = {f"fa{i}": 10 + i for i in range(8)}

# `struct rv64_call`, which `ffi_call` hands to the call stub. Every field is 8 bytes.
CALL_FN = 0  # the function to call: a table index or the address of RV64 code
CALL_STACK = 8  # the stack arguments, 8-byte slots
CALL_STACK_BYTES = 16  # their size, a multiple of 16
CALL_A = 24  # a0..a7 on the way in; a0 on the way out
CALL_FA = 88  # fa0..fa7 on the way in; fa0 on the way out
CALL_SIZE = 152

# The frame of the closure entry, from its `sp` upwards. The saved a0..a7 end where the
# caller's stack arguments begin, so the two are one array of integer argument slots.
FRAME_RET_INT = 0  # what goes back in a0
FRAME_RET_FP = 8  # what goes back in fa0
FRAME_RA = 16
FRAME_FA = 32  # fa0..fa7
FRAME_A = 96  # a0..a7
FRAME_SIZE = 160

TRAMP_ENTRY = 16  # where a trampoline keeps the address of the closure entry
TRAMP_SIZE = 24


def _imm12(value: int) -> int:
    if not -2048 <= value < 2048:
        raise ValueError(f"immediate {value} does not fit in 12 bits")
    return value & 0xFFF


def _i_type(opcode: int, funct3: int, rd: int, rs1: int, imm: int) -> int:
    return _imm12(imm) << 20 | rs1 << 15 | funct3 << 12 | rd << 7 | opcode


def _s_type(opcode: int, funct3: int, rs2: int, rs1: int, imm: int) -> int:
    imm = _imm12(imm)
    return (imm >> 5) << 25 | rs2 << 20 | rs1 << 15 | funct3 << 12 | (imm & 31) << 7 | opcode


def _r_type(funct7: int, rd: int, rs1: int, rs2: int) -> int:
    return funct7 << 25 | rs2 << 20 | rs1 << 15 | rd << 7 | 0x33


def _branch_target(offset: int, bits: int) -> int:
    limit = 1 << (bits - 1)
    if offset % 2 or not -limit <= offset < limit:
        raise ValueError(f"branch offset {offset} does not fit")
    return offset & ((1 << bits) - 1)


class Asm:
    """Collects instructions; a branch or a load of a literal names a label."""

    def __init__(self) -> None:
        self.items: list[object] = []
        self.labels: dict[str, int] = {}

    def here(self) -> int:
        return 4 * len(self.items)

    def label(self, name: str) -> None:
        self.labels[name] = self.here()

    def word(self, value: int) -> None:
        self.items.append(value)

    def addi(self, rd: str, rs1: str, imm: int) -> None:
        self.word(_i_type(0x13, 0, X[rd], X[rs1], imm))

    def mv(self, rd: str, rs: str) -> None:
        self.addi(rd, rs, 0)

    def ld(self, rd: str, offset: int, base: str) -> None:
        self.word(_i_type(0x03, 3, X[rd], X[base], offset))

    def sd(self, rs: str, offset: int, base: str) -> None:
        self.word(_s_type(0x23, 3, X[rs], X[base], offset))

    def fld(self, rd: str, offset: int, base: str) -> None:
        self.word(_i_type(0x07, 3, F[rd], X[base], offset))

    def fsd(self, rs: str, offset: int, base: str) -> None:
        self.word(_s_type(0x27, 3, F[rs], X[base], offset))

    def add(self, rd: str, rs1: str, rs2: str) -> None:
        self.word(_r_type(0, X[rd], X[rs1], X[rs2]))

    def sub(self, rd: str, rs1: str, rs2: str) -> None:
        self.word(_r_type(0x20, X[rd], X[rs1], X[rs2]))

    def jalr(self, rd: str, base: str) -> None:
        self.word(_i_type(0x67, 0, X[rd], X[base], 0))

    def ret(self) -> None:
        self.jalr("zero", "ra")

    def auipc(self, rd: str) -> None:
        """`auipc rd, 0`: the address of this instruction."""
        self.word(X[rd] << 7 | 0x17)

    def beq(self, rs1: str, rs2: str, target: str) -> None:
        at = self.here()

        def encode() -> int:
            off = _branch_target(self.labels[target] - at, 13)
            return (
                (off >> 12) << 31 | ((off >> 5) & 0x3F) << 25 | X[rs2] << 20 | X[rs1] << 15
                | ((off >> 1) & 0xF) << 8 | ((off >> 11) & 1) << 7 | 0x63
            )

        self.items.append(encode)

    def j(self, target: str) -> None:
        at = self.here()

        def encode() -> int:
            off = _branch_target(self.labels[target] - at, 21)
            return (
                (off >> 20) << 31 | ((off >> 1) & 0x3FF) << 21 | ((off >> 11) & 1) << 20
                | ((off >> 12) & 0xFF) << 12 | 0x6F
            )

        self.items.append(encode)

    def ld_literal(self, rd: str, target: str) -> None:
        """Loads the 8 bytes at a label: `auipc rd, 0` and `ld rd, distance(rd)`."""
        at = self.here()
        self.auipc(rd)
        self.items.append(lambda: _i_type(0x03, 3, X[rd], X[rd], self.labels[target] - at))

    def words(self) -> list[int]:
        return [item() if callable(item) else item for item in self.items]


def stubs() -> tuple[list[int], dict[str, int]]:
    """The code both stubs share one mapping for, and the offsets of its labels."""
    a = Asm()

    # void call_stub(struct rv64_call *call), entered through the gate of that signature.
    a.label("call")
    a.addi("sp", "sp", -32)
    a.sd("ra", 24, "sp")
    a.sd("s0", 16, "sp")
    a.sd("s1", 8, "sp")
    a.mv("s1", "a0")
    a.mv("s0", "sp")
    a.ld("t0", CALL_STACK_BYTES, "s1")
    a.ld("t1", CALL_STACK, "s1")
    a.sub("sp", "sp", "t0")
    a.mv("t2", "sp")
    a.add("t0", "t1", "t0")
    a.label("copy")
    a.beq("t1", "t0", "copied")
    a.ld("t3", 0, "t1")
    a.sd("t3", 0, "t2")
    a.addi("t1", "t1", 8)
    a.addi("t2", "t2", 8)
    a.j("copy")
    a.label("copied")
    for i in range(8):
        a.fld(f"fa{i}", CALL_FA + 8 * i, "s1")
    for i in range(1, 8):
        a.ld(f"a{i}", CALL_A + 8 * i, "s1")
    a.ld("t1", CALL_FN, "s1")
    a.ld("a0", CALL_A, "s1")
    a.jalr("ra", "t1")
    a.sd("a0", CALL_A, "s1")
    a.fsd("fa0", CALL_FA, "s1")
    a.mv("sp", "s0")
    a.ld("ra", 24, "sp")
    a.ld("s0", 16, "sp")
    a.ld("s1", 8, "sp")
    a.addi("sp", "sp", 32)
    a.ret()

    # Entered from a trampoline with the closure in t1 and the caller's arguments in place.
    a.label("closure")
    a.addi("sp", "sp", -FRAME_SIZE)
    a.sd("ra", FRAME_RA, "sp")
    for i in range(8):
        a.fsd(f"fa{i}", FRAME_FA + 8 * i, "sp")
    for i in range(8):
        a.sd(f"a{i}", FRAME_A + 8 * i, "sp")
    a.mv("a0", "t1")
    a.addi("a1", "sp", FRAME_A)
    a.addi("a2", "sp", FRAME_FA)
    a.mv("a3", "sp")
    a.ld_literal("t2", "inner")
    a.jalr("ra", "t2")
    a.ld("a0", FRAME_RET_INT, "sp")
    a.fld("fa0", FRAME_RET_FP, "sp")
    a.ld("ra", FRAME_RA, "sp")
    a.addi("sp", "sp", FRAME_SIZE)
    a.ret()

    # The table index of ffi_closure_inner, written when the code is mapped.
    if a.here() % 8:
        a.word(0x13)  # nop
    a.label("inner")
    a.word(0)
    a.word(0)
    return a.words(), dict(a.labels)


def trampoline() -> list[int]:
    """What `ffi_prep_closure_loc` writes at the start of a closure, less the address."""
    a = Asm()
    a.auipc("t1")  # the closure
    a.ld("t2", TRAMP_ENTRY, "t1")
    a.jalr("zero", "t2")
    a.word(0x13)  # nop
    words = a.words()
    assert 4 * len(words) == TRAMP_ENTRY and TRAMP_ENTRY + 8 == TRAMP_SIZE
    return words


def render_inc() -> str:
    code, labels = stubs()
    defines = {
        "RV64_CALL_FN": CALL_FN,
        "RV64_CALL_STACK": CALL_STACK,
        "RV64_CALL_STACK_BYTES": CALL_STACK_BYTES,
        "RV64_CALL_A": CALL_A,
        "RV64_CALL_FA": CALL_FA,
        "RV64_CALL_SIZE": CALL_SIZE,
        "RV64_STUB_CALL": labels["call"],
        "RV64_STUB_CLOSURE": labels["closure"],
        "RV64_STUB_INNER": labels["inner"],
        "RV64_TRAMP_ENTRY": TRAMP_ENTRY,
    }
    lines = ["/* Generated by packages/libffi/rv64_stubs.py. Do not edit. */", ""]
    lines += [f"#define {name} {value}" for name, value in defines.items()]
    for name, words in (("rv64_stub_code", code), ("rv64_tramp_code", trampoline())):
        lines += ["", f"static const uint32_t {name}[{len(words)}] = {{"]
        lines += [f"  0x{word:08x}," for word in words]
        lines += ["};"]
    return "\n".join(lines) + "\n"


def write_inc(path: pathlib.Path) -> None:
    path.write_text(render_inc(), encoding="utf-8")


if __name__ == "__main__":
    print(render_inc(), end="")
