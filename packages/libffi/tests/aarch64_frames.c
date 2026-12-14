/* What libffi's own testsuite does not cover: fork and longjmp across the AArch64 frames of
   ffi_call and of a closure, prototypes that do not match, float-to-stack spill, threads,
   and timing. */
#include <errno.h>
#include <ffi.h>
#include <pthread.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static int failures;
#define CHECK(what, cond) \
  do { if (cond) printf("ok   %s\n", what); else { printf("FAIL %s\n", what); failures++; } } while (0)

/* A fork in the middle of a function: both processes must come back with their locals. */
static long forker(long x, double scale)
{
  long local = x * 3;
  pid_t pid = fork();
  if (pid < 0)
    return -errno;
  if (pid == 0)
    return local + 1;
  int status = 0;
  waitpid(pid, &status, 0);
  return local + (long)(scale * WEXITSTATUS(status));
}

static void forking_closure(ffi_cif *cif, void *ret, void **args, void *user)
{
  long x = *(long *)args[0];
  double scale = *(double *)args[1];
  (void)cif;
  long got = forker(x, scale);
  *(ffi_arg *)ret = (ffi_arg)(got < 0 ? got : got + *(long *)user);
}

/* Returns 0 if the fork was refused, 1 if both sides were right, -1 otherwise. */
static int judge(long got, long want_parent, long want_child, int child_status)
{
  if (got == -ENOSYS)
    return 0;
  if (got == want_child)
    _exit(child_status);
  return got == want_parent ? 1 : -1;
}

static jmp_buf jump;
static int jumps;

static void jumping_closure(ffi_cif *cif, void *ret, void **args, void *user)
{
  (void)cif; (void)ret; (void)user;
  if (*(int *)args[0] == 0)
    longjmp(jump, 1);
  /* go one level deeper: closure -> ffi_call -> closure */
  ffi_cif inner; ffi_type *t[1] = { &ffi_type_sint };
  int zero = 0; void *v[1] = { &zero }; ffi_arg r;
  ffi_prep_cif(&inner, FFI_DEFAULT_ABI, 1, &ffi_type_void, t);
  ffi_call(&inner, FFI_FN(user), &r, v);
}

static int cmp_closure_calls;
static void cmp_closure(ffi_cif *cif, void *ret, void **args, void *user)
{
  const int *a = *(const int **)args[0], *b = *(const int **)args[1];
  (void)cif; (void)user;
  cmp_closure_calls++;
  *(ffi_arg *)ret = (ffi_arg)(ffi_sarg)((*a > *b) - (*a < *b));
}

static int add2(int a, int b) { return a + b; }
static double mix(int a, double b, float c, long d) { return a + b + c + d; }

/* 9 doubles + 2 ints: on AAPCS64 d8 goes on the stack, never in x0, while i0 and i1 stay in x0, x1. */
__attribute__((noinline))
static double spill_fp(double d0, double d1, double d2, double d3,
                       double d4, double d5, double d6, double d7,
                       double d8, int i0, long i1)
{
  return d0 + d1 + d2 + d3 + d4 + d5 + d6 + d7 + d8 * 10.0 + i0 * 100.0 + i1 * 1000.0;
}

static void spill_fp_closure(ffi_cif *cif, void *ret, void **args, void *user)
{
  (void)cif; (void)user;
  double sum = 0.0;
  for (int i = 0; i < 8; i++) sum += *(double *)args[i];
  sum += *(double *)args[8] * 10.0;
  sum += *(int *)args[9] * 100.0;
  sum += *(long *)args[10] * 1000.0;
  *(double *)ret = sum;
}

static void add_closure(ffi_cif *cif, void *ret, void **args, void *user)
{
  (void)cif; (void)user;
  *(ffi_arg *)ret = (ffi_arg)(ffi_sarg)(*(int *)args[0] + *(int *)args[1]);
}

static double now(void)
{
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return ts.tv_sec + ts.tv_nsec / 1e9;
}

static void *thread_main(void *arg)
{
  long id = (long)arg, bad = 0;
  ffi_cif cif; ffi_type *t[2] = { &ffi_type_sint, &ffi_type_sint };
  ffi_prep_cif(&cif, FFI_DEFAULT_ABI, 2, &ffi_type_sint, t);
  for (int i = 0; i < 2000; i++)
    {
      void *code;
      ffi_closure *c = ffi_closure_alloc(sizeof *c, &code);
      int a = i, b = (int)id; void *v[2] = { &a, &b }; ffi_arg r = 0;
      if (!c || ffi_prep_closure_loc(c, &cif, add_closure, NULL, code) != FFI_OK) { bad++; continue; }
      ffi_call(&cif, FFI_FN(code), &r, v);
      if ((int)r != a + b) bad++;
      if (((int (*)(int, int))code)(a, 7) != a + 7) bad++;
      if (i % 64 == 0) sched_yield();
      ffi_closure_free(c);
    }
  return (void *)bad;
}

int main(int argc, char **argv)
{
  int timing = argc > 1 && !strcmp(argv[1], "time");
  ffi_cif cif;
  ffi_type *ld[2] = { &ffi_type_slong, &ffi_type_double };
  ffi_arg result;
  void *code;

  /* 1. fork in a function called through ffi_call. */
  {
    long x = 5; double scale = 1000.0; void *v[2] = { &x, &scale };
    CHECK("prep", ffi_prep_cif(&cif, FFI_DEFAULT_ABI, 2, &ffi_type_slong, ld) == FFI_OK);
    ffi_call(&cif, FFI_FN(forker), &result, v);
    int how = judge((long)result, 15 + 7000, 16, 7);
    printf("fork under ffi_call: %s\n", how == 0 ? "refused (ENOSYS)" : how > 0 ? "parent and child right" : "WRONG");
    if (how < 0) failures++;
  }

  /* 2. fork in a closure, called as a C function pointer, and then through ffi_call. */
  {
    long extra = 40;
    ffi_closure *c = ffi_closure_alloc(sizeof *c, &code);
    CHECK("closure alloc", c != NULL && (unsigned long)code >= 0x1000000);
    CHECK("closure prep", ffi_prep_closure_loc(c, &cif, forking_closure, &extra, code) == FFI_OK);
    long got = ((long (*)(long, double))code)(2, 100.0);
    int how = judge(got, 6 + 900 + 40, 7 + 40, 9);
    printf("fork in a closure: %s\n", how == 0 ? "refused (ENOSYS)" : how > 0 ? "parent and child right" : "WRONG");
    if (how < 0) failures++;

    long x = 3; double scale = 10.0; void *v[2] = { &x, &scale };
    ffi_call(&cif, FFI_FN(code), &result, v);
    how = judge((long)result, 9 + 110 + 40, 10 + 40, 11);
    printf("fork in a closure under ffi_call: %s\n", how == 0 ? "refused (ENOSYS)" : how > 0 ? "parent and child right" : "WRONG");
    if (how < 0) failures++;
    ffi_closure_free(c);
  }

  /* 3. A closure as the comparator of qsort: libc calls it through its own gate. */
  {
    ffi_cif ccif; ffi_type *pp[2] = { &ffi_type_pointer, &ffi_type_pointer };
    int data[64], sorted = 1;
    ffi_closure *c = ffi_closure_alloc(sizeof *c, &code);
    ffi_prep_cif(&ccif, FFI_DEFAULT_ABI, 2, &ffi_type_sint, pp);
    ffi_prep_closure_loc(c, &ccif, cmp_closure, NULL, code);
    for (int i = 0; i < 64; i++) data[i] = (i * 37 + 11) % 64;
    qsort(data, 64, sizeof data[0], (int (*)(const void *, const void *))code);
    for (int i = 0; i < 64; i++) sorted &= data[i] == i;
    CHECK("qsort with a closure", sorted && cmp_closure_calls > 64);
    ffi_closure_free(c);
  }

  /* 4. longjmp out of a closure, across two levels of AArch64 frames, many times: the frames
     must be given back each time (a thread may have 128). */
  {
    ffi_cif jcif; ffi_type *t[1] = { &ffi_type_sint };
    ffi_closure *c = ffi_closure_alloc(sizeof *c, &code);
    ffi_prep_cif(&jcif, FFI_DEFAULT_ABI, 1, &ffi_type_void, t);
    ffi_prep_closure_loc(c, &jcif, jumping_closure, code, code);
    volatile int i;
    for (i = 0; i < 1000; i++)
      if (setjmp(jump) == 0)
        {
          int one = 1; void *v[1] = { &one };
          ffi_call(&jcif, FFI_FN(code), &result, v);
          printf("FAIL returned from a longjmp\n"); failures++;
        }
      else
        jumps++;
    CHECK("1000 longjmps across ffi_call and closures", jumps == 1000);
    ffi_closure_free(c);
  }

  /* 5. Prototypes that do not match the function: wrong values at worst, never a trap. */
  {
    ffi_cif m; ffi_type *t3[3] = { &ffi_type_sint, &ffi_type_sint, &ffi_type_sint };
    int a = 20, b = 22, extra = 99; void *v[3] = { &a, &b, &extra };
    ffi_prep_cif(&m, FFI_DEFAULT_ABI, 3, &ffi_type_sint, t3);
    ffi_call(&m, FFI_FN(add2), &result, v);
    CHECK("one argument too many", (int)result == 42);

    ffi_type *t1[1] = { &ffi_type_pointer };
    const char *s = "seven77"; void *sv[1] = { &s };
    ffi_prep_cif(&m, FFI_DEFAULT_ABI, 1, &ffi_type_sint, t1);
    ffi_call(&m, FFI_FN(strlen), &result, sv);
    CHECK("size_t result read as int", (int)result == 7);

    ffi_type *tm[4] = { &ffi_type_sint, &ffi_type_double, &ffi_type_float, &ffi_type_slong };
    int i = 1; double d = 2.5; float f = 0.25f; long l = 4; void *mv[4] = { &i, &d, &f, &l };
    double dr = 0;
    ffi_prep_cif(&m, FFI_DEFAULT_ABI, 4, &ffi_type_double, tm);
    ffi_call(&m, FFI_FN(mix), &dr, mv);
    CHECK("int, double, float, long", dr == 7.75);

    char buf[64]; char *bp = buf; size_t n = sizeof buf; const char *fmt = "%d-%s-%.1f";
    int vi = 12; const char *vs = "ab"; double vd = 1.5;
    ffi_type *tv[6] = { &ffi_type_pointer, &ffi_type_ulong, &ffi_type_pointer, &ffi_type_sint, &ffi_type_pointer, &ffi_type_double };
    void *vv[6] = { &bp, &n, &fmt, &vi, &vs, &vd };
    ffi_prep_cif_var(&m, FFI_DEFAULT_ABI, 3, 6, &ffi_type_sint, tv);
    ffi_call(&m, FFI_FN(snprintf), &result, vv);
    CHECK("snprintf through ffi_call", (int)result == 9 && !strcmp(buf, "12-ab-1.5"));

    /* 9 doubles + 2 ints: 9th double must spill to stack, not x0. */
    ffi_type *ts[11] = {
      &ffi_type_double, &ffi_type_double, &ffi_type_double, &ffi_type_double,
      &ffi_type_double, &ffi_type_double, &ffi_type_double, &ffi_type_double,
      &ffi_type_double, &ffi_type_sint, &ffi_type_slong,
    };
    double sd[9] = { 1, 2, 3, 4, 5, 6, 7, 8, 9 };
    int si0 = 2; long si1 = 3;
    void *sv11[11] = { &sd[0], &sd[1], &sd[2], &sd[3], &sd[4], &sd[5], &sd[6], &sd[7], &sd[8], &si0, &si1 };
    double want = 36.0 + 90.0 + 200.0 + 3000.0;
    ffi_prep_cif(&m, FFI_DEFAULT_ABI, 11, &ffi_type_double, ts);
    dr = 0;
    ffi_call(&m, FFI_FN(spill_fp), &dr, sv11);
    CHECK("ffi_call 9 doubles + 2 ints", dr == want);

    ffi_closure *sc = ffi_closure_alloc(sizeof *sc, &code);
    ffi_prep_closure_loc(sc, &m, spill_fp_closure, NULL, code);
    double direct_dr = ((double (*)(double, double, double, double, double, double, double, double,
                                    double, int, long))code)(1, 2, 3, 4, 5, 6, 7, 8, 9, 2, 3);
    CHECK("closure 9 doubles + 2 ints (direct)", direct_dr == want);
    dr = 0;
    ffi_call(&m, FFI_FN(code), &dr, sv11);
    CHECK("closure 9 doubles + 2 ints (ffi_call)", dr == want);
    ffi_closure_free(sc);
  }

  /* 6. Threads: closures made, called both ways and freed on four threads. */
  {
    pthread_t th[4]; long bad = 0;
    for (long i = 0; i < 4; i++) pthread_create(&th[i], NULL, thread_main, (void *)i);
    for (int i = 0; i < 4; i++) { void *r; pthread_join(th[i], &r); bad += (long)r; }
    CHECK("8000 closures on four threads", bad == 0);
  }

  /* 7. A fork without AArch64 frames still works, whatever happened above. */
  {
    pid_t pid = fork();
    if (pid == 0) _exit(3);
    int status = 0; waitpid(pid, &status, 0);
    CHECK("plain fork afterwards", pid > 0 && WEXITSTATUS(status) == 3);
  }

  if (timing)
    {
      ffi_cif a; ffi_type *t[2] = { &ffi_type_sint, &ffi_type_sint };
      int x = 1, y = 2; void *v[2] = { &x, &y };
      const int n = 200000;
      int (*volatile direct)(int, int) = add2;
      ffi_closure *c = ffi_closure_alloc(sizeof *c, &code);
      ffi_prep_cif(&a, FFI_DEFAULT_ABI, 2, &ffi_type_sint, t);
      ffi_prep_closure_loc(c, &a, add_closure, NULL, code);
      long sum = 0;
      double t0 = now();
      for (int i = 0; i < n * 50; i++) sum += direct(i, 1);
      double t1 = now();
      for (int i = 0; i < n; i++) { x = i; ffi_call(&a, FFI_FN(add2), &result, v); sum += (int)result; }
      double t2 = now();
      for (int i = 0; i < n; i++) sum += ((int (*)(int, int))code)(i, 1);
      double t3 = now();
      for (int i = 0; i < n; i++) { x = i; ffi_call(&a, FFI_FN(code), &result, v); sum += (int)result; }
      double t4 = now();
      printf("timing (%ld): pointer call %.1f ns, ffi_call %.0f ns, closure %.0f ns, ffi_call of a closure %.0f ns\n",
             sum, (t1 - t0) / (n * 50) * 1e9, (t2 - t1) / n * 1e9, (t3 - t2) / n * 1e9, (t4 - t3) / n * 1e9);
    }

  printf("%s\n", failures ? "FAILED" : "all ok");
  return failures != 0;
}
