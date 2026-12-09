#ifndef _CUPS_CUPS_H_
#define _CUPS_CUPS_H_

#include <stdlib.h>
#include <string.h>
#include <sys/types.h>

typedef struct _http_s http_t;

typedef struct cups_option_s {
    char *name;
    char *value;
} cups_option_t;

typedef struct cups_dest_s {
    char *name;
    char *instance;
    int is_default;
    int num_options;
    cups_option_t *options;
} cups_dest_t;

#endif
