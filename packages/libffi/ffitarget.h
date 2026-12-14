/* ffitarget.h for wasm64-submilli-linux-musl (WasmOS).

   Calls and closures go through AArch64 code that the kernel interprets; see ffi.c.
   This file replaces libffi's src/wasm/ffitarget.h, which describes Emscripten.  */

#ifndef LIBFFI_TARGET_H
#define LIBFFI_TARGET_H

#ifndef LIBFFI_H
#error "Please do not include ffitarget.h directly into your source.  Use ffi.h instead."
#endif

#ifndef LIBFFI_ASM
typedef unsigned long ffi_arg;
typedef signed long ffi_sarg;

typedef enum ffi_abi {
  FFI_FIRST_ABI = 0,
  FFI_WASM64,
  FFI_LAST_ABI,
  FFI_DEFAULT_ABI = FFI_WASM64
} ffi_abi;
#endif

#define FFI_CLOSURES 1
#define FFI_NATIVE_RAW_API 0
#define FFI_TARGET_SPECIFIC_VARIADIC 1
#define FFI_TARGET_HAS_COMPLEX_TYPE 1
#define FFI_EXTRA_CIF_FIELDS unsigned int nfixedargs

/* adr x16, .; ldr x17, [x16, #16]; br x17; nop; then the address of the closure entry. */
#define FFI_TRAMPOLINE_SIZE 24

#endif
