#ifndef _FONTCONFIG_H_
#define _FONTCONFIG_H_

#include <stdlib.h>
#include <string.h>
#include <sys/types.h>

typedef unsigned char FcChar8;
typedef unsigned int FcChar32;
typedef int FcBool;

#define FcFalse 0
#define FcTrue 1

typedef struct _FcPattern FcPattern;
typedef struct _FcConfig FcConfig;
typedef struct _FcCharSet FcCharSet;
typedef struct _FcStrList FcStrList;

typedef struct _FcObjectSet {
    int nobject;
    int sobject;
    const char **objects;
} FcObjectSet;

typedef struct _FcFontSet {
    int nfont;
    int sfont;
    FcPattern **fonts;
} FcFontSet;

typedef enum _FcResult {
    FcResultMatch,
    FcResultNoMatch,
    FcResultTypeMismatch,
    FcResultNoId,
    FcResultOutOfMemory
} FcResult;

typedef enum _FcMatchKind {
    FcMatchPattern,
    FcMatchFont,
    FcMatchScan
} FcMatchKind;

typedef enum _FcType {
    FcTypeUnknown = -1,
    FcTypeVoid,
    FcTypeInteger,
    FcTypeDouble,
    FcTypeString,
    FcTypeBool,
    FcTypeMatrix,
    FcTypeCharSet,
    FcTypeFTFace,
    FcTypeLangSet,
    FcTypeRange
} FcType;

#define FC_FAMILY "family"
#define FC_STYLE "style"
#define FC_FULLNAME "fullname"
#define FC_FILE "file"
#define FC_OUTLINE "outline"
#define FC_LANG "lang"
#define FC_ANTIALIAS "antialias"
#define FC_RGBA "rgba"
#define FC_CHARSET "charset"
#define FC_FONTFORMAT "fontformat"

#define FC_RGBA_UNKNOWN 0
#define FC_RGBA_RGB 1
#define FC_RGBA_BGR 2
#define FC_RGBA_VRGB 3
#define FC_RGBA_VBGR 4
#define FC_RGBA_NONE 5

#endif
