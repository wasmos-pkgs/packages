/*
 * sljit configuration for wasm64-submilli-linux-musl (wasmos docs/abi.md section 12).
 *
 * PCRE2 is compiled to WebAssembly, and its JIT emits RV64GC code, which the kernel runs
 * with an interpreter. sljit would pick its target from the compiler's macros and find no
 * CPU it knows; this header, included first by sljitLir.h when SLJIT_HAVE_CONFIG_PRE is
 * set, names the target instead.
 */

#ifndef SLJIT_CONFIG_PRE_WASMOS_H
#define SLJIT_CONFIG_PRE_WASMOS_H

#if !defined(__wasm64__)
#error "sljitConfigPre.h is for wasm64-submilli-linux-musl only"
#endif

/* pcre2_jit_compile.c defines SLJIT_CONFIG_AUTO before it includes sljit. */
#undef SLJIT_CONFIG_AUTO
#define SLJIT_CONFIG_RISCV_64 1

/*
 * The kernel interprets RV64IMAFDC with Zicsr and Zifencei (abi.md section 12): enable the
 * compressed and atomic extensions sljit knows. Zba, Zbb, Zicond and V stay off; sljit
 * enables them only from __riscv_* macros, which a WebAssembly compiler never defines.
 */
#define SLJIT_CONFIG_RISCV_COMPRESSED 200
#define SLJIT_CONFIG_RISCV_ATOMIC 200

/*
 * clang would flush with __builtin___clear_cache, which means nothing on WebAssembly. Use
 * riscv_flush_icache (259), as on Linux: the kernel runs code as memory holds it with or
 * without the call (abi.md section 12.5), so its result is not checked.
 */
long syscall(long, ...);
#define SLJIT_CACHE_FLUSH(from, to) \
	((void)syscall(259L, (long)(from), (long)(to), 0L))

#endif /* SLJIT_CONFIG_PRE_WASMOS_H */
