/* A call to one of libc's variadic functions prepared as if it were not variadic, the way
   CPython's ctypes prepares `CDLL(None).prctl(36, 1, 0, 0, 0)`: every argument a plain
   int. ffi_call passes those past the function's fixed parameters as variadic arguments. */
#include <ffi.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/prctl.h>
#include <unistd.h>

static int failures;
static void check(const char *what, long got, long want)
{
  if (got != want) { failures++; printf("WRONG %s: got %ld, want %ld\n", what, got, want); }
  else printf("ok    %s\n", what);
}

/* Calls fn with n arguments, each declared as the matching entry of types. */
static long call(void (*fn)(void), unsigned int n, ffi_type **types, void **values)
{
  ffi_cif cif; ffi_arg r = 0;
  if (ffi_prep_cif(&cif, FFI_DEFAULT_ABI, n, &ffi_type_sint32, types) != FFI_OK) { failures++; return -999; }
  ffi_call(&cif, fn, &r, values);
  return (long)(int)r;
}

int main(void)
{
  ffi_type *ints[5] = { &ffi_type_sint32, &ffi_type_sint32, &ffi_type_sint32, &ffi_type_sint32, &ffi_type_sint32 };
  int op, one = 1, zero = 0, got = -1;
  void *ptr = &got;

  /* PR_SET_DUMPABLE 0, then PR_GET_DUMPABLE, each with four trailing zeros. */
  op = PR_SET_DUMPABLE;
  check("prctl(PR_SET_DUMPABLE, 0, 0, 0, 0)", call((void (*)(void))prctl, 5, ints, (void *[]){ &op, &zero, &zero, &zero, &zero }), 0);
  op = PR_GET_DUMPABLE;
  check("prctl(PR_GET_DUMPABLE, 0, 0, 0, 0)", call((void (*)(void))prctl, 5, ints, (void *[]){ &op, &zero, &zero, &zero, &zero }), 0);

  /* PR_SET_CHILD_SUBREAPER 1, read back through a pointer argument. */
  op = PR_SET_CHILD_SUBREAPER;
  check("prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)", call((void (*)(void))prctl, 5, ints, (void *[]){ &op, &one, &zero, &zero, &zero }), 0);
  {
    ffi_type *types[5] = { &ffi_type_sint32, &ffi_type_pointer, &ffi_type_sint32, &ffi_type_sint32, &ffi_type_sint32 };
    op = PR_GET_CHILD_SUBREAPER;
    check("prctl(PR_GET_CHILD_SUBREAPER, &v, 0, 0, 0)", call((void (*)(void))prctl, 5, types, (void *[]){ &op, &ptr, &zero, &zero, &zero }), 0);
    check("  ... v", got, 1);
  }

  /* fcntl with and without its optional argument. */
  {
    int fd = open("/", O_RDONLY | O_DIRECTORY), cmd = F_SETFD, flag = FD_CLOEXEC;
    check("fcntl(fd, F_SETFD, FD_CLOEXEC)", call((void (*)(void))fcntl, 3, ints, (void *[]){ &fd, &cmd, &flag }), 0);
    cmd = F_GETFD;
    check("fcntl(fd, F_GETFD)", call((void (*)(void))fcntl, 2, ints, (void *[]){ &fd, &cmd }), FD_CLOEXEC);
  }

  /* snprintf: three fixed parameters, then an int and a string. */
  {
    char buf[32] = { 0 };
    char *out = buf, *fmt = "%d-%s", *word = "ok";
    size_t size = sizeof buf;
    ffi_type *types[5] = { &ffi_type_pointer, &ffi_type_uint64, &ffi_type_pointer, &ffi_type_sint32, &ffi_type_pointer };
    int n = 42;
    check("snprintf(buf, 32, \"%d-%s\", 42, \"ok\")", call((void (*)(void))snprintf, 5, types, (void *[]){ &out, &size, &fmt, &n, &word }), 5);
    check("  ... buf", strcmp(buf, "42-ok"), 0);
  }

  printf("%s\n", failures ? "FAILED" : "all ok");
  return failures != 0;
}
