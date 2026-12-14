/*
 * sljit configuration for wasm64-submilli-linux-musl (wasmos docs/abi.md section 12.9).
 *
 * PCRE2 is compiled to WebAssembly, and its JIT emits AArch64 (A64) code, which the kernel
 * runs with its interpreter and hot-region tier. sljit would pick its target from the
 * compiler's macros and find no CPU it knows; this header, included first by sljitLir.h
 * when SLJIT_HAVE_CONFIG_PRE is set, names the target instead.
 */

#ifndef SLJIT_CONFIG_PRE_WASMOS_H
#define SLJIT_CONFIG_PRE_WASMOS_H

#if !defined(__wasm64__)
#error "sljitConfigPre.h is for wasm64-submilli-linux-musl only"
#endif

#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#ifndef MAP_ANONYMOUS
#define MAP_ANONYMOUS 0x20
#endif

/* pcre2_jit_compile.c defines SLJIT_CONFIG_AUTO before it includes sljit. */
#undef SLJIT_CONFIG_AUTO
#define SLJIT_CONFIG_ARM_64 1

int prctl(int, ...);

/*
 * clang would flush with __builtin___clear_cache, which means nothing on WebAssembly.
 * Select AArch64 dynamic code once via prctl(PR_SET_DYNCODE_ARCH, EM_AARCH64) and run a
 * tiny AArch64 stub that executes `ic ivau` for every 64-byte cache line in [from, to)
 * (wasmos docs/abi.md section 12.9).
 */
static inline void sljit_wasmos_cache_flush(void *from, void *to) {
	static uintptr_t flush_stub = 0;
	uintptr_t stub = __atomic_load_n(&flush_stub, __ATOMIC_ACQUIRE);
	if (!stub) {
		/* PR_SET_DYNCODE_ARCH = 0x534d4c01, EM_AARCH64 = 183 */
		(void)prctl(0x534d4c01, 183UL, 0UL, 0UL, 0UL);
		static const uint32_t code[7] = {
			0x927ae400u, /* and  x0, x0, #-64 */
			0xeb01001fu, /* cmp  x0, x1       */
			0x54000082u, /* b.hs +16 (ret)    */
			0xd50b7520u, /* ic   ivau, x0     */
			0x91010000u, /* add  x0, x0, #64  */
			0x17fffffcu, /* b    -16 (cmp)    */
			0xd65f03c0u, /* ret               */
		};
		size_t page_sz = (size_t)sysconf(_SC_PAGESIZE);
		void *p = mmap(NULL, page_sz, PROT_READ | PROT_WRITE,
		               MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
		if (p == MAP_FAILED)
			return;
		memcpy(p, code, sizeof(code));
		if (mprotect(p, page_sz, PROT_READ | PROT_EXEC) != 0) {
			munmap(p, page_sz);
			return;
		}
		uintptr_t expected = 0;
		if (__atomic_compare_exchange_n(&flush_stub, &expected, (uintptr_t)p, 0,
		                                __ATOMIC_RELEASE, __ATOMIC_ACQUIRE)) {
			stub = (uintptr_t)p;
		} else {
			munmap(p, page_sz);
			stub = expected;
		}
	}
	((void (*)(uintptr_t, uintptr_t))stub)((uintptr_t)from, (uintptr_t)to);
}

#define SLJIT_CACHE_FLUSH(from, to) sljit_wasmos_cache_flush((void *)(from), (void *)(to))

#endif /* SLJIT_CONFIG_PRE_WASMOS_H */
