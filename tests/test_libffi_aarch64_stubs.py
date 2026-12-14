#!/usr/bin/env python3
"""The AArch64 code of the libffi port (`packages/libffi/aarch64_stubs.py`) against an assembler.

The toolchain has no AArch64 assembler, so the port encodes its instructions itself. The
words below are what LLVM's assembler gives for the same source, `STUBS_S`:

    zig cc -target aarch64-linux-musl -c stubs.S -o stubs.o
    zig objcopy -O binary -j .text stubs.o stubs.bin

Change the code in `aarch64_stubs.py` and this file together.
"""

from __future__ import annotations

import pathlib
import sys
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "packages/libffi"))
import aarch64_stubs  # noqa: E402

STUBS_S = """
	.text
call:
	sub sp, sp, #32
	str x30, [sp, #24]
	str x19, [sp, #16]
	str x20, [sp, #8]
	mov x19, x0
	mov x20, sp
	ldr x9, [x19, #16]
	ldr x10, [x19, #8]
	sub sp, sp, x9
	mov x11, sp
	add x9, x10, x9
copy:
	cmp x10, x9
	b.eq copied
	ldr x12, [x10]
	str x12, [x11]
	add x10, x10, #8
	add x11, x11, #8
	b copy
copied:
	ldr d0, [x19, #88]
	ldr d1, [x19, #96]
	ldr d2, [x19, #104]
	ldr d3, [x19, #112]
	ldr d4, [x19, #120]
	ldr d5, [x19, #128]
	ldr d6, [x19, #136]
	ldr d7, [x19, #144]
	ldr x1, [x19, #32]
	ldr x2, [x19, #40]
	ldr x3, [x19, #48]
	ldr x4, [x19, #56]
	ldr x5, [x19, #64]
	ldr x6, [x19, #72]
	ldr x7, [x19, #80]
	ldr x16, [x19, #0]
	ldr x0, [x19, #24]
	blr x16
	str x0, [x19, #24]
	str d0, [x19, #88]
	mov sp, x20
	ldr x30, [sp, #24]
	ldr x19, [sp, #16]
	ldr x20, [sp, #8]
	add sp, sp, #32
	ret
closure:
	sub sp, sp, #160
	str x30, [sp, #16]
	str d0, [sp, #32]
	str d1, [sp, #40]
	str d2, [sp, #48]
	str d3, [sp, #56]
	str d4, [sp, #64]
	str d5, [sp, #72]
	str d6, [sp, #80]
	str d7, [sp, #88]
	str x0, [sp, #96]
	str x1, [sp, #104]
	str x2, [sp, #112]
	str x3, [sp, #120]
	str x4, [sp, #128]
	str x5, [sp, #136]
	str x6, [sp, #144]
	str x7, [sp, #152]
	mov x0, x16
	add x1, sp, #96
	add x2, sp, #32
	mov x3, sp
	ldr x17, inner
	blr x17
	ldr x0, [sp, #0]
	ldr d0, [sp, #8]
	ldr x30, [sp, #16]
	add sp, sp, #160
	ret
flush:
	and x0, x0, #-64
flush_loop:
	cmp x0, x1
	b.hs flush_done
	ic ivau, x0
	add x0, x0, #64
	b flush_loop
flush_done:
	ret
	.p2align 3
inner:
	.quad 0
tramp:
	adr x16, .
	ldr x17, [x16, #16]
	br x17
	nop
"""

# fmt: off
STUB_WORDS = [
    0xd10083ff, 0xf9000ffe, 0xf9000bf3, 0xf90007f4, 0xaa0003f3, 0x910003f4,
    0xf9400a69, 0xf940066a, 0xcb2963ff, 0x910003eb, 0x8b090149, 0xeb09015f,
    0x540000c0, 0xf940014c, 0xf900016c, 0x9100214a, 0x9100216b, 0x17fffffa,
    0xfd402e60, 0xfd403261, 0xfd403662, 0xfd403a63, 0xfd403e64, 0xfd404265,
    0xfd404666, 0xfd404a67, 0xf9401261, 0xf9401662, 0xf9401a63, 0xf9401e64,
    0xf9402265, 0xf9402666, 0xf9402a67, 0xf9400270, 0xf9400e60, 0xd63f0200,
    0xf9000e60, 0xfd002e60, 0x9100029f, 0xf9400ffe, 0xf9400bf3, 0xf94007f4,
    0x910083ff, 0xd65f03c0, 0xd10283ff, 0xf9000bfe, 0xfd0013e0, 0xfd0017e1,
    0xfd001be2, 0xfd001fe3, 0xfd0023e4, 0xfd0027e5, 0xfd002be6, 0xfd002fe7,
    0xf90033e0, 0xf90037e1, 0xf9003be2, 0xf9003fe3, 0xf90043e4, 0xf90047e5,
    0xf9004be6, 0xf9004fe7, 0xaa1003e0, 0x910183e1, 0x910083e2, 0x910003e3,
    0x580001d1, 0xd63f0220, 0xf94003e0, 0xfd4007e0, 0xf9400bfe, 0x910283ff,
    0xd65f03c0, 0x927ae400, 0xeb01001f, 0x54000082, 0xd50b7520, 0x91010000,
    0x17fffffc, 0xd65f03c0, 0x00000000, 0x00000000,
]
TRAMP_WORDS = [0x10000010, 0xf9400a11, 0xd61f0220, 0xd503201f]
# fmt: on


class Aarch64StubsTest(unittest.TestCase):
    def test_stub_code_is_what_the_assembler_gives(self) -> None:
        code, labels = aarch64_stubs.stubs()
        self.assertEqual([f"{w:08x}" for w in code], [f"{w:08x}" for w in STUB_WORDS])
        self.assertEqual(labels["call"], 0)
        self.assertEqual(labels["closure"], 4 * STUB_WORDS.index(0xD10283FF))
        self.assertEqual(labels["flush"], 4 * STUB_WORDS.index(0x927AE400))
        self.assertEqual(labels["inner"], 4 * (len(STUB_WORDS) - 2))
        self.assertEqual(labels["inner"] % 8, 0)

    def test_trampoline_is_what_the_assembler_gives(self) -> None:
        self.assertEqual(aarch64_stubs.trampoline(), TRAMP_WORDS)
        self.assertEqual(4 * len(TRAMP_WORDS), aarch64_stubs.TRAMP_ENTRY)

    def test_the_source_above_uses_the_layout_of_the_port(self) -> None:
        a = aarch64_stubs
        for line in (
            f"ldr x9, [x19, #{a.CALL_STACK_BYTES}]",
            f"ldr x10, [x19, #{a.CALL_STACK}]",
            f"ldr x16, [x19, #{a.CALL_FN}]",
            f"ldr x0, [x19, #{a.CALL_X}]",
            f"ldr d0, [x19, #{a.CALL_V}]",
            f"sub sp, sp, #{a.FRAME_SIZE}",
            f"str x30, [sp, #{a.FRAME_LR}]",
            f"str x0, [sp, #{a.FRAME_X}]",
            f"str d0, [sp, #{a.FRAME_V}]",
            f"ldr x0, [sp, #{a.FRAME_RET_INT}]",
            f"ldr d0, [sp, #{a.FRAME_RET_FP}]",
            f"ldr x17, [x16, #{a.TRAMP_ENTRY}]",
        ):
            self.assertIn(line, STUBS_S)
        # The saved x0..x7 end where the caller's stack arguments begin.
        self.assertEqual(a.FRAME_X + 64, a.FRAME_SIZE)
        self.assertEqual(a.FRAME_SIZE % 16, 0)

    def test_an_offset_that_does_not_fit_is_refused(self) -> None:
        asm = aarch64_stubs.Asm()
        with self.assertRaises(ValueError):
            asm.ldr("x0", 32768, "sp")
        with self.assertRaises(ValueError):
            asm.ldr("x0", 4, "sp")
        asm.label("near")
        asm.beq("far")
        asm.labels["far"] = 1 << 21
        with self.assertRaises(ValueError):
            asm.words()

    def test_the_header_names_every_offset_the_c_code_checks(self) -> None:
        inc = aarch64_stubs.render_inc()
        for name in (
            "AARCH64_CALL_FN", "AARCH64_CALL_STACK", "AARCH64_CALL_STACK_BYTES",
            "AARCH64_CALL_X", "AARCH64_CALL_V", "AARCH64_CALL_SIZE",
            "AARCH64_STUB_CALL", "AARCH64_STUB_CLOSURE", "AARCH64_STUB_FLUSH",
            "AARCH64_STUB_INNER", "AARCH64_TRAMP_ENTRY",
        ):
            self.assertIn(f"#define {name} ", inc)
        self.assertIn(f"aarch64_stub_code[{len(STUB_WORDS)}]", inc)
        self.assertIn(f"aarch64_tramp_code[{len(TRAMP_WORDS)}]", inc)


if __name__ == "__main__":
    unittest.main()
