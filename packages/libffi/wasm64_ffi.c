/* Native wasm64-submilli-linux-musl libffi backend (pure WebAssembly, no Emscripten). */

#include <ffi.h>
#include <ffi_common.h>

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define W_VOID 0u
#define W_I32  0u
#define W_I64  1u
#define W_F32  2u
#define W_F64  3u

#define R_VOID 0u
#define R_I32  1u
#define R_I64  2u
#define R_F32  3u
#define R_F64  4u

#define MAX_WASM_PARAMS 16u
#define CIF_FLAG_VARIADIC 1u

typedef union {
  int32_t i;
  int64_t j;
  float f;
  double d;
} WasmVal;

static inline uint64_t encode_sig(unsigned int nparams, const uint8_t *ptypes) {
  uint64_t key = (uint64_t)nparams;
  for (unsigned int k = 0; k < nparams; k++) {
    key |= ((uint64_t)(ptypes[k] & 3u)) << (5u + 2u * k);
  }
  return key;
}

/* Unwrap single-element structs recursively per WebAssembly Basic C ABI.
   Returns NULL for zero-sized (empty) structs. */
static ffi_type *unwrap_single_field(ffi_type *t) {
  while (t != NULL && t->type == FFI_TYPE_STRUCT) {
    if (t->size == 0) {
      return NULL;
    }
    if (t->elements == NULL) {
      return t;
    }
    ffi_type *only = NULL;
    int count = 0;
    for (ffi_type **el = t->elements; *el != NULL; el++) {
      if ((*el)->size == 0) {
        continue;
      }
      only = *el;
      count++;
      if (count > 1) {
        return t;
      }
    }
    if (count == 0) {
      return NULL;
    }
    if (only->size != t->size) {
      return t;
    }
    t = only;
  }
  return t;
}

static size_t align_up(size_t n, size_t align) {
  if (align <= 1) {
    return n;
  }
  return (n + align - 1u) & ~(align - 1u);
}

#include "wasm64_dispatch.inc"

ffi_status ffi_prep_cif_machdep(ffi_cif *cif) {
  if (cif->abi != FFI_WASM64) {
    return FFI_BAD_ABI;
  }
  cif->nfixedargs = cif->nargs;
  cif->flags = 0;
  return FFI_OK;
}

ffi_status ffi_prep_cif_machdep_var(ffi_cif *cif,
                                    unsigned int nfixedargs,
                                    unsigned int ntotalargs) {
  (void)ntotalargs;
  if (cif->abi != FFI_WASM64) {
    return FFI_BAD_ABI;
  }
  cif->nfixedargs = nfixedargs;
  cif->flags = CIF_FLAG_VARIADIC;
  return FFI_OK;
}

void ffi_call(ffi_cif *cif, void (*fn)(void), void *rvalue, void **avalue) {
  if (cif == NULL || fn == NULL) {
    abort();
  }

  uint8_t ptypes[MAX_WASM_PARAMS];
  WasmVal pvals[MAX_WASM_PARAMS];
  unsigned int nparams = 0;

  /* Small stack scratch buffer for struct copies / varargs / sret, with heap fallback. */
  _Alignas(16) uint8_t stack_scratch[1024];
  size_t scratch_off = 0;
  void *heap_allocs[MAX_WASM_PARAMS + 2u];
  unsigned int nheap = 0;

  #define ALLOC_TEMP(sz, al, out_ptr)                                           \
    do {                                                                        \
      size_t _al = (al) < 16u ? 16u : (al);                                     \
      size_t _off = align_up(scratch_off, _al);                                 \
      if (_off + (sz) <= sizeof(stack_scratch)) {                               \
        (out_ptr) = stack_scratch + _off;                                       \
        scratch_off = _off + (sz);                                              \
      } else {                                                                  \
        void *_p = NULL;                                                        \
        if (posix_memalign(&_p, _al, (sz) ? (sz) : 16u) != 0 || _p == NULL) {   \
          abort();                                                              \
        }                                                                       \
        heap_allocs[nheap++] = _p;                                              \
        (out_ptr) = _p;                                                         \
      }                                                                         \
    } while (0)

  /* 1. Lower return type */
  unsigned int ret_kind = R_VOID;
  int has_sret = 0;
  int rtype_is_struct = (cif->rtype->type == FFI_TYPE_STRUCT);
  ffi_type *urtype = unwrap_single_field(cif->rtype);

  if (urtype == NULL || urtype->type == FFI_TYPE_VOID) {
    ret_kind = R_VOID;
  } else if (urtype->type == FFI_TYPE_STRUCT || urtype->type == FFI_TYPE_LONGDOUBLE) {
    ret_kind = R_VOID;
    has_sret = 1;
    void *sret_ptr = rvalue;
    if (sret_ptr == NULL) {
      ALLOC_TEMP(cif->rtype->size, cif->rtype->alignment, sret_ptr);
    }
    ptypes[nparams] = W_I64;
    pvals[nparams].j = (int64_t)(uintptr_t)sret_ptr;
    nparams++;
  } else {
    switch (urtype->type) {
      case FFI_TYPE_UINT8:
      case FFI_TYPE_SINT8:
      case FFI_TYPE_UINT16:
      case FFI_TYPE_SINT16:
      case FFI_TYPE_UINT32:
      case FFI_TYPE_SINT32:
        ret_kind = R_I32;
        break;
      case FFI_TYPE_UINT64:
      case FFI_TYPE_SINT64:
      case FFI_TYPE_POINTER:
        ret_kind = R_I64;
        break;
      case FFI_TYPE_FLOAT:
        ret_kind = R_F32;
        break;
      case FFI_TYPE_DOUBLE:
        ret_kind = R_F64;
        break;
      default:
        fprintf(stderr, "libffi(wasm64): unsupported return type %u\n", urtype->type);
        abort();
    }
  }

  /* 2. Lower fixed arguments */
  unsigned int is_var = (cif->flags & CIF_FLAG_VARIADIC) != 0;
  unsigned int nfixed = is_var ? cif->nfixedargs : cif->nargs;

  for (unsigned int i = 0; i < nfixed; i++) {
    ffi_type *orig_t = cif->arg_types[i];
    ffi_type *at = unwrap_single_field(orig_t);
    if (at == NULL || at->type == FFI_TYPE_VOID) {
      continue;
    }
    if (at->type == FFI_TYPE_STRUCT) {
      if (nparams >= MAX_WASM_PARAMS) {
        fprintf(stderr, "libffi(wasm64): too many parameters\n");
        abort();
      }
      void *copy = NULL;
      ALLOC_TEMP(orig_t->size, orig_t->alignment, copy);
      memcpy(copy, avalue[i], orig_t->size);
      ptypes[nparams] = W_I64;
      pvals[nparams].j = (int64_t)(uintptr_t)copy;
      nparams++;
    } else if (at->type == FFI_TYPE_LONGDOUBLE) {
      if (nparams + 2u > MAX_WASM_PARAMS) {
        fprintf(stderr, "libffi(wasm64): too many parameters\n");
        abort();
      }
      int64_t halves[2];
      memcpy(halves, avalue[i], sizeof(halves));
      ptypes[nparams] = W_I64;
      pvals[nparams].j = halves[0];
      nparams++;
      ptypes[nparams] = W_I64;
      pvals[nparams].j = halves[1];
      nparams++;
    } else {
      if (nparams >= MAX_WASM_PARAMS) {
        fprintf(stderr, "libffi(wasm64): too many parameters\n");
        abort();
      }
      switch (at->type) {
        case FFI_TYPE_UINT8:
          ptypes[nparams] = W_I32;
          pvals[nparams].i = (int32_t)(uint32_t)(*(const uint8_t *)avalue[i]);
          break;
        case FFI_TYPE_SINT8:
          ptypes[nparams] = W_I32;
          pvals[nparams].i = (int32_t)(*(const int8_t *)avalue[i]);
          break;
        case FFI_TYPE_UINT16:
          ptypes[nparams] = W_I32;
          pvals[nparams].i = (int32_t)(uint32_t)(*(const uint16_t *)avalue[i]);
          break;
        case FFI_TYPE_SINT16:
          ptypes[nparams] = W_I32;
          pvals[nparams].i = (int32_t)(*(const int16_t *)avalue[i]);
          break;
        case FFI_TYPE_UINT32:
        case FFI_TYPE_SINT32:
          ptypes[nparams] = W_I32;
          memcpy(&pvals[nparams].i, avalue[i], sizeof(int32_t));
          break;
        case FFI_TYPE_UINT64:
        case FFI_TYPE_SINT64:
        case FFI_TYPE_POINTER:
          ptypes[nparams] = W_I64;
          memcpy(&pvals[nparams].j, avalue[i], sizeof(int64_t));
          break;
        case FFI_TYPE_FLOAT:
          ptypes[nparams] = W_F32;
          memcpy(&pvals[nparams].f, avalue[i], sizeof(float));
          break;
        case FFI_TYPE_DOUBLE:
          ptypes[nparams] = W_F64;
          memcpy(&pvals[nparams].d, avalue[i], sizeof(double));
          break;
        default:
          fprintf(stderr, "libffi(wasm64): unsupported arg type %u\n", at->type);
          abort();
      }
      nparams++;
    }
  }

  /* 3. Pack variadic arguments onto varargs buffer if variadic */
  if (is_var) {
    if (nparams >= MAX_WASM_PARAMS) {
      fprintf(stderr, "libffi(wasm64): too many parameters\n");
      abort();
    }
    void *va_buf = NULL;
    if (cif->nargs > nfixed) {
      size_t total = 0;
      for (unsigned int i = nfixed; i < cif->nargs; i++) {
        ffi_type *vt = cif->arg_types[i];
        size_t al = vt->alignment < 4u ? 4u : vt->alignment;
        size_t sz = vt->size < 4u ? 4u : vt->size;
        if (vt->type == FFI_TYPE_FLOAT) {
          al = 8u;
          sz = 8u;
        }
        total = align_up(total, al) + sz;
      }
      ALLOC_TEMP(total, 16u, va_buf);
      memset(va_buf, 0, total);
      size_t off = 0;
      for (unsigned int i = nfixed; i < cif->nargs; i++) {
        ffi_type *vt = cif->arg_types[i];
        size_t al = vt->alignment < 4u ? 4u : vt->alignment;
        size_t sz = vt->size < 4u ? 4u : vt->size;
        if (vt->type == FFI_TYPE_FLOAT) {
          al = 8u;
          sz = 8u;
        }
        off = align_up(off, al);
        uint8_t *dst = (uint8_t *)va_buf + off;
        switch (vt->type) {
          case FFI_TYPE_UINT8: {
            uint32_t v = *(const uint8_t *)avalue[i];
            memcpy(dst, &v, sizeof(v));
            break;
          }
          case FFI_TYPE_SINT8: {
            int32_t v = *(const int8_t *)avalue[i];
            memcpy(dst, &v, sizeof(v));
            break;
          }
          case FFI_TYPE_UINT16: {
            uint32_t v = *(const uint16_t *)avalue[i];
            memcpy(dst, &v, sizeof(v));
            break;
          }
          case FFI_TYPE_SINT16: {
            int32_t v = *(const int16_t *)avalue[i];
            memcpy(dst, &v, sizeof(v));
            break;
          }
          case FFI_TYPE_FLOAT: {
            double v = (double)(*(const float *)avalue[i]);
            memcpy(dst, &v, sizeof(v));
            break;
          }
          default:
            memcpy(dst, avalue[i], vt->size);
            break;
        }
        off += sz;
      }
    }
    ptypes[nparams] = W_I64;
    pvals[nparams].j = (int64_t)(uintptr_t)va_buf;
    nparams++;
  }

  /* 4. Dispatch indirect call with exact Wasm signature */
  WasmVal ret_val;
  memset(&ret_val, 0, sizeof(ret_val));
  uint64_t key = encode_sig(nparams, ptypes);
  int ok = 0;
  switch (ret_kind) {
    case R_VOID: ok = wasm64_dispatch_v(key, fn, pvals); break;
    case R_I32:  ok = wasm64_dispatch_i(key, fn, pvals, &ret_val.i); break;
    case R_I64:  ok = wasm64_dispatch_j(key, fn, pvals, &ret_val.j); break;
    case R_F32:  ok = wasm64_dispatch_f(key, fn, pvals, &ret_val.f); break;
    case R_F64:  ok = wasm64_dispatch_d(key, fn, pvals, &ret_val.d); break;
    default:     ok = 0; break;
  }

  for (unsigned int k = 0; k < nheap; k++) {
    free(heap_allocs[k]);
  }
  #undef ALLOC_TEMP

  if (!ok) {
    fprintf(stderr, "libffi(wasm64): unsupported call signature (ret=%u, nparams=%u, key=0x%llx)\n",
            ret_kind, nparams, (unsigned long long)key);
    abort();
  }

  /* 5. Write scalar return value to rvalue */
  if (rvalue != NULL && !has_sret && urtype != NULL && urtype->type != FFI_TYPE_VOID) {
    if (rtype_is_struct) {
      /* Single-field struct return: write exact struct bytes without widening to ffi_arg. */
      switch (ret_kind) {
        case R_I32: memcpy(rvalue, &ret_val.i, cif->rtype->size); break;
        case R_I64: memcpy(rvalue, &ret_val.j, cif->rtype->size); break;
        case R_F32: memcpy(rvalue, &ret_val.f, cif->rtype->size); break;
        case R_F64: memcpy(rvalue, &ret_val.d, cif->rtype->size); break;
        default: break;
      }
    } else {
      switch (urtype->type) {
        case FFI_TYPE_UINT8:  *(ffi_arg *)rvalue  = (uint8_t)ret_val.i; break;
        case FFI_TYPE_SINT8:  *(ffi_sarg *)rvalue = (int8_t)ret_val.i; break;
        case FFI_TYPE_UINT16: *(ffi_arg *)rvalue  = (uint16_t)ret_val.i; break;
        case FFI_TYPE_SINT16: *(ffi_sarg *)rvalue = (int16_t)ret_val.i; break;
        case FFI_TYPE_UINT32: *(ffi_arg *)rvalue  = (uint32_t)ret_val.i; break;
        case FFI_TYPE_SINT32: *(ffi_sarg *)rvalue = (int32_t)ret_val.i; break;
        case FFI_TYPE_UINT64:
        case FFI_TYPE_SINT64:
        case FFI_TYPE_POINTER:
          *(uint64_t *)rvalue = (uint64_t)ret_val.j;
          break;
        case FFI_TYPE_FLOAT:
          *(float *)rvalue = ret_val.f;
          break;
        case FFI_TYPE_DOUBLE:
          *(double *)rvalue = ret_val.d;
          break;
        default:
          break;
      }
    }
  }
}

/* Closure trampolines require dynamic code execution (WasmOS M4-14 RV64 bridge).
   Until M4-14 lands, ffi_closure_alloc returns NULL cleanly (matching SELinux
   deny_execmem behavior) so consumers compile, link, and use ffi_call natively. */
void *ffi_closure_alloc(size_t size, void **code) {
  (void)size;
  if (code != NULL) {
    *code = NULL;
  }
  return NULL;
}

void ffi_closure_free(void *writable) {
  (void)writable;
}

ffi_status ffi_prep_closure_loc(ffi_closure *closure,
                                ffi_cif *cif,
                                void (*fun)(ffi_cif *, void *, void **, void *),
                                void *user_data,
                                void *codeloc) {
  (void)closure;
  (void)cif;
  (void)fun;
  (void)user_data;
  (void)codeloc;
  return FFI_BAD_ABI;
}
