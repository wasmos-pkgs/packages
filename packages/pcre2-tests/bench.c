/*
 * pcre2-bench: PCRE2's JIT against its interpreter, for wasmos M4-15.
 *
 * Under wasmos the library is WebAssembly and the JIT's code is AArch64, which the kernel
 * runs with its interpreter and hot-region tier (wasmos docs/abi.md section 12.9). The same
 * source built natively gives the reference. Each case prints one line of `key=value` pairs:
 *
 *   case=<name> mode=<jit|interp> reps=<n> ns=<per rep> bytes=<subject> matches=<per rep>
 *     [entries=<per rep> instructions=<per rep> callouts=<per rep> ecalls=<per rep>
 *      translated=<per rep> regions=<total> region_calls=<per rep> translate_us=<total>]
 *
 * The counts come from /proc/self/dyncall (abi section 12.7), read before and after the
 * timed reps; they are left out where that file does not exist.
 *
 * Built for wasm64, it also measures the gate itself with three AArch64 functions it writes
 * (mode=aarch64): `gate-entry` calls one that only returns, 1000 times; `gate-loop` one that
 * counts a register down from 1,000,000 (2,000,001 instructions); `gate-callout` one that
 * calls a C function that returns at once, 1000 times. They do not depend on PCRE2, and
 * separate the cost of entering AArch64 code, of an instruction, and of a call out.
 *
 *   pcre2-bench [--mode jit|interp|both] [--seconds S] [--case NAME] [--list]
 */

#define PCRE2_CODE_UNIT_WIDTH 8
#include <pcre2.h>

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

struct counts {
  int ok;
  uint64_t entries, instructions, callouts, ecalls;
  uint64_t translated, regions, region_calls, translate_us;
};

static struct counts read_counts(void) {
  struct counts c = {0, 0, 0, 0, 0, 0, 0, 0, 0};
  FILE *f = fopen("/proc/self/dyncall", "r");
  if (f == NULL) return c;
  char name[32];
  unsigned long long value;
  while (fscanf(f, "%31s %llu", name, &value) == 2) {
    if (strcmp(name, "entries") == 0) c.entries = value;
    else if (strcmp(name, "instructions") == 0) c.instructions = value;
    else if (strcmp(name, "callouts") == 0) c.callouts = value;
    else if (strcmp(name, "ecalls") == 0) c.ecalls = value;
    else if (strcmp(name, "translated") == 0) c.translated = value;
    else if (strcmp(name, "regions") == 0) c.regions = value;
    else if (strcmp(name, "region_calls") == 0) c.region_calls = value;
    else if (strcmp(name, "translate_us") == 0) c.translate_us = value;
  }
  fclose(f);
  c.ok = 1;
  return c;
}

static double now_ns(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (double)ts.tv_sec * 1e9 + (double)ts.tv_nsec;
}

/* ------------------------------------------------------------------------------------ */
/* The subject: about 1 MiB of words from a fixed vocabulary, the same on every machine.  */

static const char *const WORDS[] = {
  "the", "of", "and", "to", "in", "a", "is", "that", "it", "was", "for", "on", "are", "as",
  "with", "his", "they", "at", "be", "this", "from", "have", "or", "by", "one", "had", "not",
  "but", "what", "all", "were", "when", "we", "there", "can", "an", "your", "which", "their",
  "said", "running", "singing", "evening", "morning", "nothing", "building", "Holmes",
  "Watson", "Lestrade", "Baker", "street", "London", "fog", "detective", "letter", "window",
  "carriage", "inspector", "Moriarty", "Hudson", "violin", "pipe", "tobacco", "telegram",
  "doctor", "sherlock", "HOLMES", "naïve", "café", "Ελλάδα", "λόγος", "αλφα", "Москва",
};
#define NWORDS (sizeof(WORDS) / sizeof(WORDS[0]))

static uint32_t lcg_state = 12345;

static uint32_t lcg(void) {
  lcg_state = lcg_state * 1103515245u + 12345u;
  return (lcg_state >> 8) & 0xffffff;
}

static char *make_subject(size_t target, size_t *len_out) {
  char *s = malloc(target + 256);
  size_t len = 0;
  if (s == NULL) return NULL;
  while (len < target) {
    uint32_t r = lcg();
    const char *word;
    char scratch[64];
    if (r % 997 == 0) {
      snprintf(scratch, sizeof(scratch), "Sherlock Holmes");
      word = scratch;
    } else if (r % 389 == 0) {
      snprintf(scratch, sizeof(scratch), "j.watson%u@baker-street.co.uk", r % 100);
      word = scratch;
    } else if (r % 211 == 0) {
      const char *w = WORDS[(r >> 4) % NWORDS];
      snprintf(scratch, sizeof(scratch), "%s %s", w, w); /* a doubled word */
      word = scratch;
    } else {
      word = WORDS[r % NWORDS];
    }
    size_t n = strlen(word);
    memcpy(s + len, word, n);
    len += n;
    s[len++] = (r % 13 == 0) ? '\n' : ' ';
  }
  s[len] = '\0';
  *len_out = len;
  return s;
}

/* ------------------------------------------------------------------------------------ */

enum kind { SCAN, TINY, CALLOUT, COMPILE };

struct bench_case {
  const char *name;
  enum kind kind;
  const char *pattern;
  uint32_t options;
  const char *what;
};

static const struct bench_case CASES[] = {
  {"literal", SCAN, "Sherlock", 0, "a rare literal"},
  {"class", SCAN, "[a-z]+ing\\b", 0, "a class, a quantifier and a word boundary"},
  {"alternation", SCAN, "Holmes|Watson|Lestrade|Moriarty|Hudson", 0, "five literals"},
  {"caseless", SCAN, "sherlock\\s+holmes", PCRE2_CASELESS, "caseless, two words"},
  {"backref", SCAN, "\\b(\\w+)\\s+\\1\\b", 0, "a doubled word: backtracking"},
  {"email", SCAN, "[\\w.+-]+@[\\w-]+\\.[\\w.-]+", 0, "an e-mail address"},
  {"utf-greek", SCAN, "\\p{Greek}+", PCRE2_UTF, "a Unicode script in UTF-8"},
  {"utf-caseless", SCAN, "naïve|café|москва", PCRE2_UTF | PCRE2_CASELESS, "caseless UTF-8"},
  {"tiny-match", TINY, "b", 0, "one call on \"abc\" that matches: the cost of a call"},
  {"tiny-nomatch", TINY, "z", PCRE2_NO_START_OPTIMIZE, "one call on \"abc\" that fails"},
  {"callout", CALLOUT, "^(?:a(?C1))*b", 0, "1000 callouts in one match"},
  {"compile", COMPILE, NULL, 0, "compile the eight scan patterns"},
};
#define NCASES (sizeof(CASES) / sizeof(CASES[0]))

static int callout_count;

static int on_callout(pcre2_callout_block *block, void *data) {
  (void)block;
  (void)data;
  callout_count++;
  return 0;
}

struct ctx {
  const char *subject;
  size_t subject_len;
  char *callout_subject;
  size_t callout_len;
  pcre2_match_context *mctx;
  pcre2_jit_stack *jit_stack;
};

static pcre2_code *compile_pattern(const char *pattern, uint32_t options, int jit) {
  int err;
  PCRE2_SIZE off;
  pcre2_code *code =
      pcre2_compile((PCRE2_SPTR)pattern, PCRE2_ZERO_TERMINATED, options, &err, &off, NULL);
  if (code == NULL) {
    PCRE2_UCHAR msg[256];
    pcre2_get_error_message(err, msg, sizeof(msg));
    fprintf(stderr, "pcre2-bench: /%s/: %s at %zu\n", pattern, (char *)msg, (size_t)off);
    exit(2);
  }
  if (jit) {
    int rc = pcre2_jit_compile(code, PCRE2_JIT_COMPLETE);
    if (rc != 0) {
      fprintf(stderr, "pcre2-bench: JIT compile of /%s/ failed: %d\n", pattern, rc);
      exit(2);
    }
  }
  return code;
}

/* One rep: every match in the subject, or one call, or one compile. Returns the matches. */
static long run_once(const struct bench_case *bc, pcre2_code *code, pcre2_match_data *md,
                     struct ctx *cx, int jit) {
  long matches = 0;
  switch (bc->kind) {
  case SCAN: {
    PCRE2_SIZE start = 0;
    for (;;) {
      /* The subject was checked once, in main: checking 1 MiB of UTF-8 again at each match
         would be most of the time. */
      int rc = pcre2_match(code, (PCRE2_SPTR)cx->subject, cx->subject_len, start,
                           PCRE2_NO_UTF_CHECK, md, cx->mctx);
      if (rc < 0) break;
      matches++;
      PCRE2_SIZE *ov = pcre2_get_ovector_pointer(md);
      start = ov[1] > ov[0] ? ov[1] : ov[0] + 1;
      if (start >= cx->subject_len) break;
    }
    break;
  }
  case TINY:
    for (int i = 0; i < 1000; i++)
      if (pcre2_match(code, (PCRE2_SPTR) "abc", 3, 0, 0, md, cx->mctx) >= 0) matches++;
    break;
  case CALLOUT:
    if (pcre2_match(code, (PCRE2_SPTR)cx->callout_subject, cx->callout_len, 0, 0, md,
                    cx->mctx) >= 0)
      matches++;
    break;
  case COMPILE:
    for (size_t i = 0; i < NCASES; i++) {
      if (CASES[i].kind != SCAN) continue;
      pcre2_code *c = compile_pattern(CASES[i].pattern, CASES[i].options, jit);
      pcre2_code_free(c);
      matches++;
    }
    break;
  }
  return matches;
}

static void run_case(const struct bench_case *bc, struct ctx *cx, int jit, double seconds) {
  pcre2_code *code = NULL;
  pcre2_match_data *md = NULL;
  if (bc->kind != COMPILE) {
    code = compile_pattern(bc->pattern, bc->options, jit);
    md = pcre2_match_data_create_from_pattern(code, NULL);
  }
  callout_count = 0;
  long expect = run_once(bc, code, md, cx, jit); /* warm up, and the matches of a rep */
  int calls_per_rep = callout_count;

  struct counts before = read_counts();
  double t0 = now_ns(), t1 = t0;
  long reps = 0;
  while (reps < 3 || t1 - t0 < seconds * 1e9) {
    long got = run_once(bc, code, md, cx, jit);
    if (got != expect) {
      fprintf(stderr, "pcre2-bench: %s: %ld matches, then %ld\n", bc->name, expect, got);
      exit(3);
    }
    reps++;
    t1 = now_ns();
  }
  struct counts after = read_counts();

  printf("case=%s mode=%s reps=%ld ns=%.1f bytes=%zu matches=%ld", bc->name,
         jit ? "jit" : "interp", reps, (t1 - t0) / (double)reps,
         bc->kind == SCAN ? cx->subject_len : (size_t)0, expect);
  if (bc->kind == CALLOUT) printf(" callout_calls=%d", calls_per_rep);
  if (before.ok && after.ok) {
    double r = (double)reps;
    printf(" entries=%.1f instructions=%.1f callouts=%.1f ecalls=%.1f"
           " translated=%.1f regions=%llu region_calls=%.1f translate_us=%llu",
           (double)(after.entries - before.entries) / r,
           (double)(after.instructions - before.instructions) / r,
           (double)(after.callouts - before.callouts) / r,
           (double)(after.ecalls - before.ecalls) / r,
           (double)(after.translated - before.translated) / r,
           (unsigned long long)(after.regions - before.regions),
           (double)(after.region_calls - before.region_calls) / r,
           (unsigned long long)(after.translate_us - before.translate_us));
  }
  printf("\n");
  fflush(stdout);
  pcre2_match_data_free(md);
  pcre2_code_free(code);
}

#ifdef __wasm64__
#include <sys/mman.h>
#include <sys/prctl.h>
#include <unistd.h>

/* Assembled from AArch64:
 *   k_ret:   ret
 *   k_loop:  1: subs x0, x0, #1;  b.ne 1b;  ret
 *   k_calls: stp x29, x30, [sp, #-32]!;  stp x19, x20, [sp, #16];
 *            mov x19, x0;  mov x20, x1;
 *            2: blr x20;  subs x19, x19, #1;  b.ne 2b;
 *            ldp x19, x20, [sp, #16];  ldp x29, x30, [sp], #32;  ret */
static const uint32_t KERNELS[] = {
  0xd65f03c0u,
  0xf1000400u, 0x54ffffe1u, 0xd65f03c0u,
  0xa9be7bfdu, 0xa90153f3u, 0xaa0003f3u, 0xaa0103f4u,
  0xd63f0280u, 0xf1000673u, 0x54ffffc1u, 0xa94153f3u,
  0xa8c27bfdu, 0xd65f03c0u,
};

typedef long (*a64_fn)(long, long);

static long nothing(void) { return 0; }

static void run_gate_case(const char *name, a64_fn fn, long a0, long a1, int calls,
                          double seconds) {
  for (int i = 0; i < calls; i++) fn(a0, a1); /* warm up */
  struct counts before = read_counts();
  double t0 = now_ns(), t1 = t0;
  long reps = 0;
  while (reps < 3 || t1 - t0 < seconds * 1e9) {
    for (int i = 0; i < calls; i++) fn(a0, a1);
    reps++;
    t1 = now_ns();
  }
  struct counts after = read_counts();
  double r = (double)reps;
  printf("case=%s mode=aarch64 reps=%ld ns=%.1f bytes=0 matches=0 calls=%d", name, reps,
         (t1 - t0) / r, calls);
  if (before.ok && after.ok)
    printf(" entries=%.1f instructions=%.1f callouts=%.1f ecalls=%.1f"
           " translated=%.1f regions=%llu region_calls=%.1f translate_us=%llu",
           (double)(after.entries - before.entries) / r,
           (double)(after.instructions - before.instructions) / r,
           (double)(after.callouts - before.callouts) / r,
           (double)(after.ecalls - before.ecalls) / r,
           (double)(after.translated - before.translated) / r,
           (unsigned long long)(after.regions - before.regions),
           (double)(after.region_calls - before.region_calls) / r,
           (unsigned long long)(after.translate_us - before.translate_us));
  printf("\n");
  fflush(stdout);
}

static int run_gate_cases(const char *only, double seconds) {
  /* PR_SET_DYNCODE_ARCH = 0x534d4c01, EM_AARCH64 = 183 */
  if (prctl(0x534d4c01, 183UL, 0UL, 0UL, 0UL) != 0) return 2;
  size_t size = (size_t)sysconf(_SC_PAGESIZE);
  unsigned char *page = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
  if (page == MAP_FAILED) return 2;
  memcpy(page, KERNELS, sizeof(KERNELS));
  /* W^X; mprotect to PROT_EXEC also invalidates the icache (abi section 12.9). */
  if (mprotect(page, size, PROT_READ | PROT_EXEC) != 0) return 2;
  a64_fn k_ret = (a64_fn)(uintptr_t)page;
  a64_fn k_loop = (a64_fn)(uintptr_t)(page + 4);
  a64_fn k_calls = (a64_fn)(uintptr_t)(page + 16);
  long callee = (long)(uintptr_t)nothing;
  if (only == NULL || strcmp(only, "gate-entry") == 0) run_gate_case("gate-entry", k_ret, 0, 0, 1000, seconds);
  if (only == NULL || strcmp(only, "gate-loop") == 0) run_gate_case("gate-loop", k_loop, 1000000, 0, 1, seconds);
  if (only == NULL || strcmp(only, "gate-callout") == 0) run_gate_case("gate-callout", k_calls, 1000, callee, 1, seconds);
  munmap(page, size);
  return 0;
}
#endif

int main(int argc, char **argv) {
  int want_jit = 1, want_interp = 1;
  double seconds = 1.0;
  const char *only = NULL;
  for (int i = 1; i < argc; i++) {
    if (strcmp(argv[i], "--mode") == 0 && i + 1 < argc) {
      const char *m = argv[++i];
      want_jit = strcmp(m, "jit") == 0 || strcmp(m, "both") == 0;
      want_interp = strcmp(m, "interp") == 0 || strcmp(m, "both") == 0;
    } else if (strcmp(argv[i], "--seconds") == 0 && i + 1 < argc) {
      seconds = atof(argv[++i]);
    } else if (strcmp(argv[i], "--case") == 0 && i + 1 < argc) {
      only = argv[++i];
    } else if (strcmp(argv[i], "--list") == 0) {
      for (size_t c = 0; c < NCASES; c++)
        printf("%-13s %s%s%s\n", CASES[c].name, CASES[c].what, CASES[c].pattern ? ": " : "",
               CASES[c].pattern ? CASES[c].pattern : "");
      return 0;
    } else {
      fprintf(stderr, "usage: pcre2-bench [--mode jit|interp|both] [--seconds S] [--case NAME] [--list]\n");
      return 2;
    }
  }
  uint32_t jit_ok = 0;
  pcre2_config(PCRE2_CONFIG_JIT, &jit_ok);
  if (want_jit && !jit_ok) {
    fprintf(stderr, "pcre2-bench: this PCRE2 has no JIT\n");
    return 2;
  }

  struct ctx cx;
  cx.subject = make_subject(1 << 20, &cx.subject_len);
  cx.callout_len = 1001;
  cx.callout_subject = malloc(cx.callout_len + 1);
  if (cx.subject == NULL || cx.callout_subject == NULL) return 2;
  memset(cx.callout_subject, 'a', 1000);
  cx.callout_subject[1000] = 'b';
  cx.callout_subject[1001] = '\0';
  {
    /* The subject is valid UTF-8, checked here once (see run_once). */
    pcre2_code *utf = compile_pattern("x", PCRE2_UTF, 0);
    pcre2_match_data *md = pcre2_match_data_create(1, NULL);
    int rc = pcre2_match(utf, (PCRE2_SPTR)cx.subject, cx.subject_len, 0, 0, md, NULL);
    pcre2_match_data_free(md);
    pcre2_code_free(utf);
    if (rc < PCRE2_ERROR_NOMATCH) {
      fprintf(stderr, "pcre2-bench: the subject is not valid UTF-8: %d\n", rc);
      return 2;
    }
  }
  cx.mctx = pcre2_match_context_create(NULL);
  cx.jit_stack = pcre2_jit_stack_create(32 * 1024, 1024 * 1024, NULL);
  pcre2_jit_stack_assign(cx.mctx, NULL, cx.jit_stack);
  pcre2_set_callout(cx.mctx, on_callout, NULL);

  char version[64];
  pcre2_config(PCRE2_CONFIG_VERSION, version);
  char arch[64] = "none";
  if (jit_ok) pcre2_config(PCRE2_CONFIG_JITTARGET, arch);
  printf("pcre2=%s jit_target=\"%s\"\n", version, arch);

#ifdef __wasm64__
  if (run_gate_cases(only, seconds) != 0) {
    fprintf(stderr, "pcre2-bench: cannot map the AArch64 functions\n");
    return 2;
  }
#endif
  for (size_t c = 0; c < NCASES; c++) {
    if (only != NULL && strcmp(only, CASES[c].name) != 0) continue;
    if (want_jit) run_case(&CASES[c], &cx, 1, seconds);
    if (want_interp) run_case(&CASES[c], &cx, 0, seconds);
  }
  return 0;
}
