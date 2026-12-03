#!/usr/bin/env python3
"""The RV64 code of the libffi port (`packages/libffi/rv64_stubs.py`) against an assembler.

The toolchain has no RISC-V assembler, so the port encodes its instructions itself. The
words below are what LLVM's assembler gives for the same source, `STUBS_S`:

    zig cc -target riscv64-linux-musl -mno-relax -c stubs.S -o stubs.o
    zig objcopy -O binary -j .text stubs.o stubs.bin

Change the code in `rv64_stubs.py` and this file together.
"""

from __future__ import annotations

import pathlib
import sys
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "packages/libffi"))
import rv64_stubs  # noqa: E402

STUBS_S = """
	.option norvc
	.text
call:
	addi sp, sp, -32
	sd ra, 24(sp)
	sd s0, 16(sp)
	sd s1, 8(sp)
	mv s1, a0
	mv s0, sp
	ld t0, 16(s1)
	ld t1, 8(s1)
	sub sp, sp, t0
	mv t2, sp
	add t0, t1, t0
copy:
	beq t1, t0, copied
	ld t3, 0(t1)
	sd t3, 0(t2)
	addi t1, t1, 8
	addi t2, t2, 8
	j copy
copied:
	fld fa0, 88(s1)
	fld fa1, 96(s1)
	fld fa2, 104(s1)
	fld fa3, 112(s1)
	fld fa4, 120(s1)
	fld fa5, 128(s1)
	fld fa6, 136(s1)
	fld fa7, 144(s1)
	ld a1, 32(s1)
	ld a2, 40(s1)
	ld a3, 48(s1)
	ld a4, 56(s1)
	ld a5, 64(s1)
	ld a6, 72(s1)
	ld a7, 80(s1)
	ld t1, 0(s1)
	ld a0, 24(s1)
	jalr t1
	sd a0, 24(s1)
	fsd fa0, 88(s1)
	mv sp, s0
	ld ra, 24(sp)
	ld s0, 16(sp)
	ld s1, 8(sp)
	addi sp, sp, 32
	ret
closure:
	addi sp, sp, -160
	sd ra, 16(sp)
	fsd fa0, 32(sp)
	fsd fa1, 40(sp)
	fsd fa2, 48(sp)
	fsd fa3, 56(sp)
	fsd fa4, 64(sp)
	fsd fa5, 72(sp)
	fsd fa6, 80(sp)
	fsd fa7, 88(sp)
	sd a0, 96(sp)
	sd a1, 104(sp)
	sd a2, 112(sp)
	sd a3, 120(sp)
	sd a4, 128(sp)
	sd a5, 136(sp)
	sd a6, 144(sp)
	sd a7, 152(sp)
	mv a0, t1
	addi a1, sp, 96
	addi a2, sp, 32
	mv a3, sp
1:	auipc t2, %pcrel_hi(inner)
	ld t2, %pcrel_lo(1b)(t2)
	jalr t2
	ld a0, 0(sp)
	fld fa0, 8(sp)
	ld ra, 16(sp)
	addi sp, sp, 160
	ret
	.p2align 3
inner:
	.quad 0
tramp:
	auipc t1, 0
	ld t2, 16(t1)
	jr t2
	nop
"""

# fmt: off
STUB_WORDS = [
    0xfe010113, 0x00113c23, 0x00813823, 0x00913423, 0x00050493, 0x00010413,
    0x0104b283, 0x0084b303, 0x40510133, 0x00010393, 0x005302b3, 0x00530c63,
    0x00033e03, 0x01c3b023, 0x00830313, 0x00838393, 0xfedff06f, 0x0584b507,
    0x0604b587, 0x0684b607, 0x0704b687, 0x0784b707, 0x0804b787, 0x0884b807,
    0x0904b887, 0x0204b583, 0x0284b603, 0x0304b683, 0x0384b703, 0x0404b783,
    0x0484b803, 0x0504b883, 0x0004b303, 0x0184b503, 0x000300e7, 0x00a4bc23,
    0x04a4bc27, 0x00040113, 0x01813083, 0x01013403, 0x00813483, 0x02010113,
    0x00008067, 0xf6010113, 0x00113823, 0x02a13027, 0x02b13427, 0x02c13827,
    0x02d13c27, 0x04e13027, 0x04f13427, 0x05013827, 0x05113c27, 0x06a13023,
    0x06b13423, 0x06c13823, 0x06d13c23, 0x08e13023, 0x08f13423, 0x09013823,
    0x09113c23, 0x00030513, 0x06010593, 0x02010613, 0x00010693, 0x00000397,
    0x0243b383, 0x000380e7, 0x00013503, 0x00813507, 0x01013083, 0x0a010113,
    0x00008067, 0x00000013, 0x00000000, 0x00000000,
]
TRAMP_WORDS = [0x00000317, 0x01033383, 0x00038067, 0x00000013]
# fmt: on


class Rv64StubsTest(unittest.TestCase):
    def test_stub_code_is_what_the_assembler_gives(self) -> None:
        code, labels = rv64_stubs.stubs()
        self.assertEqual([f"{w:08x}" for w in code], [f"{w:08x}" for w in STUB_WORDS])
        self.assertEqual(labels["call"], 0)
        self.assertEqual(labels["closure"], 4 * STUB_WORDS.index(0xF6010113))
        self.assertEqual(labels["inner"], 4 * (len(STUB_WORDS) - 2))
        self.assertEqual(labels["inner"] % 8, 0)

    def test_trampoline_is_what_the_assembler_gives(self) -> None:
        self.assertEqual(rv64_stubs.trampoline(), TRAMP_WORDS)
        self.assertEqual(4 * len(TRAMP_WORDS), rv64_stubs.TRAMP_ENTRY)

    def test_the_source_above_uses_the_layout_of_the_port(self) -> None:
        r = rv64_stubs
        for line in (
            f"ld t0, {r.CALL_STACK_BYTES}(s1)",
            f"ld t1, {r.CALL_STACK}(s1)",
            f"ld t1, {r.CALL_FN}(s1)",
            f"ld a0, {r.CALL_A}(s1)",
            f"fld fa0, {r.CALL_FA}(s1)",
            f"addi sp, sp, -{r.FRAME_SIZE}",
            f"sd ra, {r.FRAME_RA}(sp)",
            f"sd a0, {r.FRAME_A}(sp)",
            f"fsd fa0, {r.FRAME_FA}(sp)",
            f"ld a0, {r.FRAME_RET_INT}(sp)",
            f"fld fa0, {r.FRAME_RET_FP}(sp)",
            f"ld t2, {r.TRAMP_ENTRY}(t1)",
        ):
            self.assertIn(line, STUBS_S)
        # The saved a0..a7 end where the caller's stack arguments begin.
        self.assertEqual(r.FRAME_A + 64, r.FRAME_SIZE)
        self.assertEqual(r.FRAME_SIZE % 16, 0)

    def test_an_offset_that_does_not_fit_is_refused(self) -> None:
        asm = rv64_stubs.Asm()
        with self.assertRaises(ValueError):
            asm.ld("a0", 2048, "sp")
        asm.label("near")
        asm.beq("t0", "t1", "far")
        asm.labels["far"] = 4096
        with self.assertRaises(ValueError):
            asm.words()

    def test_the_header_names_every_offset_the_c_code_checks(self) -> None:
        inc = rv64_stubs.render_inc()
        for name in (
            "RV64_CALL_FN", "RV64_CALL_STACK", "RV64_CALL_STACK_BYTES", "RV64_CALL_A",
            "RV64_CALL_FA", "RV64_CALL_SIZE", "RV64_STUB_CALL", "RV64_STUB_CLOSURE",
            "RV64_STUB_INNER", "RV64_TRAMP_ENTRY",
        ):
            self.assertIn(f"#define {name} ", inc)
        self.assertIn(f"rv64_stub_code[{len(STUB_WORDS)}]", inc)
        self.assertIn(f"rv64_tramp_code[{len(TRAMP_WORDS)}]", inc)


if __name__ == "__main__":
    unittest.main()
