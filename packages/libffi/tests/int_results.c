/* libffi's rule for integer results: the whole ffi_arg holds the value, extended the way
   its type says. Checked for a callee that is compiled code and for one that is a closure. */
#include <ffi.h>
#include <stdio.h>
#include <stdint.h>

__attribute__((noinline)) static unsigned int ret_u32(void) { return 0x80000001u; }
__attribute__((noinline)) static int ret_s32(void) { return -5; }
__attribute__((noinline)) static unsigned short ret_u16(void) { return 0xfffe; }
__attribute__((noinline)) static signed char ret_s8(void) { return -3; }
__attribute__((noinline)) static unsigned char ret_u8(void) { return 0xfd; }

static void closure_fn(ffi_cif *cif, void *ret, void **args, void *user)
{
  /* Leaves the upper half set, as a careless handler may. */
  *(ffi_arg *)ret = 0xdeadbeef00000000ul | *(uint32_t *)user;
}

static int failures;
static void check(const char *what, ffi_arg got, ffi_arg want)
{
  if (got != want) { failures++; printf("WRONG %s: got %#lx, want %#lx\n", what, got, want); }
  else printf("ok    %s\n", what);
}

static ffi_arg call0(ffi_type *rtype, void (*fn)(void))
{
  ffi_cif cif; ffi_arg r = 0x5555555555555555ul;
  if (ffi_prep_cif(&cif, FFI_DEFAULT_ABI, 0, rtype, NULL) != FFI_OK) { failures++; return 0; }
  ffi_call(&cif, fn, &r, NULL);
  return r;
}

int main(void)
{
  check("uint32 from compiled code", call0(&ffi_type_uint32, (void (*)(void))ret_u32), 0x80000001ul);
  check("sint32 from compiled code", call0(&ffi_type_sint32, (void (*)(void))ret_s32), (ffi_arg)-5L);
  check("uint16 from compiled code", call0(&ffi_type_uint16, (void (*)(void))ret_u16), 0xfffeul);
  check("sint8 from compiled code", call0(&ffi_type_sint8, (void (*)(void))ret_s8), (ffi_arg)-3L);
  check("uint8 from compiled code", call0(&ffi_type_uint8, (void (*)(void))ret_u8), 0xfdul);

  static uint32_t bits = 0x80000001u;
  void *code; ffi_cif cif;
  ffi_closure *cl = ffi_closure_alloc(sizeof *cl, &code);
  if (!cl || ffi_prep_cif(&cif, FFI_DEFAULT_ABI, 0, &ffi_type_uint32, NULL) != FFI_OK
      || ffi_prep_closure_loc(cl, &cif, closure_fn, &bits, code) != FFI_OK) { puts("closure setup failed"); return 1; }
  check("uint32 from a closure through ffi_call", call0(&ffi_type_uint32, (void (*)(void))code), 0x80000001ul);
  unsigned int direct = ((unsigned int (*)(void))code)();
  check("uint32 from a closure called directly", direct, 0x80000001ul);
  ffi_cif scif;
  ffi_prep_cif(&scif, FFI_DEFAULT_ABI, 0, &ffi_type_sint32, NULL);
  ffi_closure *cl2 = ffi_closure_alloc(sizeof *cl2, &code);
  ffi_prep_closure_loc(cl2, &scif, closure_fn, &bits, code);
  check("sint32 from a closure through ffi_call", call0(&ffi_type_sint32, (void (*)(void))code), 0xffffffff80000001ul);
  printf(failures ? "FAILED %d\n" : "all ok\n", failures);
  return failures != 0;
}
