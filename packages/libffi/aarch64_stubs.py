#!/usr/bin/env python3
"""The AArch64 machine code of the libffi port, and the assembler that encodes it.

A WebAssembly module cannot call a function whose signature it only learns at run time, and
it cannot make a new function. Both go through AArch64 code, which the kernel interprets
(wasmos `docs/abi.md` section 12.9):

- `ffi_call` fills a `struct aarch64_call` and calls the **call stub**. The stub loads the
  argument registers and the stack arguments from it and jumps to the target. If the target
  is a WebAssembly function, the kernel takes the arguments from the registers according to
  that function's own signature.
- A closure is a 24-byte **trampoline** that jumps to the **closure entry**. The entry saves
  the argument registers and calls `ffi_closure_inner`, a WebAssembly function of libffi.
- `flush` executes `ic ivau` across every 64-byte cache line of a newly written trampoline.

The toolchain has no AArch64 assembler, so the few instructions needed are encoded here.
`tests/test_libffi_aarch64_stubs.py` compares every word with what `llvm-mc` / `zig cc` gave
for the same source.
"""

from __future__ import annotations

import pathlib

# General-purpose registers and the 64-bit floating-point argument registers.
X = {f"x{i}": i for i in range(31)} | {"sp": 31, "xzr": 31}
D = {f"d{i}": i for i in range(8)}

# `struct aarch64_call`, which `ffi_call` hands to the call stub. Every field is 8 bytes.
CALL_FN = 0  # the function to call: a table index or the address of AArch64 code
CALL_STACK = 8  # the stack arguments, 8-byte slots
CALL_STACK_BYTES = 16  # their size, a multiple of 16
CALL_X = 24  # x0..x7 on the way in; x0 on the way out
CALL_V = 88  # d0..d7 on the way in; d0 on the way out
CALL_SIZE = 152

# The frame of the closure entry, from its `sp` upwards. The saved x0..x7 end where the
# caller's stack arguments begin, so `ints + 8` is the caller's first stack slot.
FRAME_RET_INT = 0  # what goes back in x0
FRAME_RET_FP = 8  # what goes back in d0 (v0)
FRAME_LR = 16  # saved x30
FRAME_V = 32  # d0..d7
FRAME_X = 96  # x0..x7
FRAME_SIZE = 160

TRAMP_ENTRY = 16  # where a trampoline keeps the address of the closure entry
TRAMP_SIZE = 24


def _uimm12(value: int) -> int:
    if not 0 <= value < 4096:
        raise ValueError(f"immediate {value} does not fit in 12 unsigned bits")
    return value


def _scaled_uimm12(offset: int) -> int:
    if offset < 0 or offset % 8 or offset // 8 >= 4096:
        raise ValueError(f"offset {offset} does not fit in scaled 12-bit unsigned offset")
    return offset // 8


def _pc_rel(offset: int, bits: int) -> int:
    limit = 1 << (bits + 1)
    if offset % 4 or not -limit <= offset < limit:
        raise ValueError(f"PC-relative offset {offset} does not fit in {bits} bits")
    return (offset >> 2) & ((1 << bits) - 1)


class Asm:
    """Collects A64 instructions; a branch or literal load names a label."""

    def __init__(self) -> None:
        self.items: list[object] = []
        self.labels: dict[str, int] = {}

    def here(self) -> int:
        return 4 * len(self.items)

    def label(self, name: str) -> None:
        self.labels[name] = self.here()

    def word(self, value: int) -> None:
        self.items.append(value)

    def add_imm(self, rd: str, rn: str, imm: int) -> None:
        self.word(0x91000000 | _uimm12(imm) << 10 | X[rn] << 5 | X[rd])

    def sub_imm(self, rd: str, rn: str, imm: int) -> None:
        self.word(0xD1000000 | _uimm12(imm) << 10 | X[rn] << 5 | X[rd])

    def mov(self, rd: str, rm: str) -> None:
        if rd == "sp" or rm == "sp":
            self.add_imm(rd, rm, 0)
        else:
            self.word(0xAA0003E0 | X[rm] << 16 | X[rd])

    def add_reg(self, rd: str, rn: str, rm: str) -> None:
        self.word(0x8B000000 | X[rm] << 16 | X[rn] << 5 | X[rd])

    def sub_sp(self, rm: str) -> None:
        """`sub sp, sp, rm` (extended register `uxtx #0`)."""
        self.word(0xCB2063FF | X[rm] << 16)

    def ldr(self, rt: str, offset: int, base: str) -> None:
        self.word(0xF9400000 | _scaled_uimm12(offset) << 10 | X[base] << 5 | X[rt])

    def str(self, rt: str, offset: int, base: str) -> None:
        self.word(0xF9000000 | _scaled_uimm12(offset) << 10 | X[base] << 5 | X[rt])

    def ldr_d(self, dt: str, offset: int, base: str) -> None:
        self.word(0xFD400000 | _scaled_uimm12(offset) << 10 | X[base] << 5 | D[dt])

    def str_d(self, dt: str, offset: int, base: str) -> None:
        self.word(0xFD000000 | _scaled_uimm12(offset) << 10 | X[base] << 5 | D[dt])

    def cmp(self, rn: str, rm: str) -> None:
        self.word(0xEB00001F | X[rm] << 16 | X[rn] << 5)

    def _b_cond(self, cond: int, target: str) -> None:
        at = self.here()
        self.items.append(lambda: 0x54000000 | _pc_rel(self.labels[target] - at, 19) << 5 | cond)

    def beq(self, target: str) -> None:
        self._b_cond(0, target)

    def bhs(self, target: str) -> None:
        self._b_cond(2, target)

    def b(self, target: str) -> None:
        at = self.here()
        self.items.append(lambda: 0x14000000 | _pc_rel(self.labels[target] - at, 26))

    def ldr_literal(self, rt: str, target: str) -> None:
        at = self.here()
        self.items.append(lambda: 0x58000000 | _pc_rel(self.labels[target] - at, 19) << 5 | X[rt])

    def adr_here(self, rd: str) -> None:
        """`adr rd, .`: the address of this instruction."""
        self.word(0x10000000 | X[rd])

    def br(self, rn: str) -> None:
        self.word(0xD61F0000 | X[rn] << 5)

    def blr(self, rn: str) -> None:
        self.word(0xD63F0000 | X[rn] << 5)

    def ret(self) -> None:
        self.word(0xD65F03C0)

    def nop(self) -> None:
        self.word(0xD503201F)

    def align_down_64(self, rd: str, rn: str) -> None:
        """`and rd, rn, #-64`."""
        self.word(0x927AE400 | X[rn] << 5 | X[rd])

    def ic_ivau(self, rt: str) -> None:
        """`ic ivau, rt`."""
        self.word(0xD50B7520 | X[rt])

    def words(self) -> list[int]:
        return [item() if callable(item) else item for item in self.items]


def stubs() -> tuple[list[int], dict[str, int]]:
    """The code the stubs share one mapping for, and the offsets of its labels."""
    a = Asm()

    # void call_stub(struct aarch64_call *call), entered through the gate of that signature.
    a.label("call")
    a.sub_imm("sp", "sp", 32)
    a.str("x30", 24, "sp")
    a.str("x19", 16, "sp")
    a.str("x20", 8, "sp")
    a.mov("x19", "x0")
    a.mov("x20", "sp")
    a.ldr("x9", CALL_STACK_BYTES, "x19")
    a.ldr("x10", CALL_STACK, "x19")
    a.sub_sp("x9")
    a.mov("x11", "sp")
    a.add_reg("x9", "x10", "x9")
    a.label("copy")
    a.cmp("x10", "x9")
    a.beq("copied")
    a.ldr("x12", 0, "x10")
    a.str("x12", 0, "x11")
    a.add_imm("x10", "x10", 8)
    a.add_imm("x11", "x11", 8)
    a.b("copy")
    a.label("copied")
    for i in range(8):
        a.ldr_d(f"d{i}", CALL_V + 8 * i, "x19")
    for i in range(1, 8):
        a.ldr(f"x{i}", CALL_X + 8 * i, "x19")
    a.ldr("x16", CALL_FN, "x19")
    a.ldr("x0", CALL_X, "x19")
    a.blr("x16")
    a.str("x0", CALL_X, "x19")
    a.str_d("d0", CALL_V, "x19")
    a.mov("sp", "x20")
    a.ldr("x30", 24, "sp")
    a.ldr("x19", 16, "sp")
    a.ldr("x20", 8, "sp")
    a.add_imm("sp", "sp", 32)
    a.ret()

    # Entered from a trampoline with the closure in x16 and the caller's arguments in place.
    a.label("closure")
    a.sub_imm("sp", "sp", FRAME_SIZE)
    a.str("x30", FRAME_LR, "sp")
    for i in range(8):
        a.str_d(f"d{i}", FRAME_V + 8 * i, "sp")
    for i in range(8):
        a.str(f"x{i}", FRAME_X + 8 * i, "sp")
    a.mov("x0", "x16")
    a.add_imm("x1", "sp", FRAME_X)
    a.add_imm("x2", "sp", FRAME_V)
    a.mov("x3", "sp")
    a.ldr_literal("x17", "inner")
    a.blr("x17")
    a.ldr("x0", FRAME_RET_INT, "sp")
    a.ldr_d("d0", FRAME_RET_FP, "sp")
    a.ldr("x30", FRAME_LR, "sp")
    a.add_imm("sp", "sp", FRAME_SIZE)
    a.ret()

    # void flush_stub(void *start, void *end): invalidate 64-byte icache lines in [start, end).
    a.label("flush")
    a.align_down_64("x0", "x0")
    a.label("flush_loop")
    a.cmp("x0", "x1")
    a.bhs("flush_done")
    a.ic_ivau("x0")
    a.add_imm("x0", "x0", 64)
    a.b("flush_loop")
    a.label("flush_done")
    a.ret()

    # The table index of ffi_closure_inner, written when the code is mapped.
    if a.here() % 8:
        a.nop()
    a.label("inner")
    a.word(0)
    a.word(0)
    return a.words(), dict(a.labels)


def trampoline() -> list[int]:
    """What `ffi_prep_closure_loc` writes at the start of a closure, less the address."""
    a = Asm()
    a.adr_here("x16")  # the closure
    a.ldr("x17", TRAMP_ENTRY, "x16")
    a.br("x17")
    a.nop()
    words = a.words()
    assert 4 * len(words) == TRAMP_ENTRY and TRAMP_ENTRY + 8 == TRAMP_SIZE
    return words


def render_inc() -> str:
    code, labels = stubs()
    defines = {
        "AARCH64_CALL_FN": CALL_FN,
        "AARCH64_CALL_STACK": CALL_STACK,
        "AARCH64_CALL_STACK_BYTES": CALL_STACK_BYTES,
        "AARCH64_CALL_X": CALL_X,
        "AARCH64_CALL_V": CALL_V,
        "AARCH64_CALL_SIZE": CALL_SIZE,
        "AARCH64_STUB_CALL": labels["call"],
        "AARCH64_STUB_CLOSURE": labels["closure"],
        "AARCH64_STUB_FLUSH": labels["flush"],
        "AARCH64_STUB_INNER": labels["inner"],
        "AARCH64_TRAMP_ENTRY": TRAMP_ENTRY,
    }
    lines = ["/* Generated by packages/libffi/aarch64_stubs.py. Do not edit. */", ""]
    lines += [f"#define {name} {value}" for name, value in defines.items()]
    for name, words in (("aarch64_stub_code", code), ("aarch64_tramp_code", trampoline())):
        lines += ["", f"static const uint32_t {name}[{len(words)}] = {{"]
        lines += [f"  0x{word:08x}," for word in words]
        lines += ["};"]
    return "\n".join(lines) + "\n"


def write_inc(path: pathlib.Path) -> None:
    path.write_text(render_inc(), encoding="utf-8")


if __name__ == "__main__":
    print(render_inc(), end="")
