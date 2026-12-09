#ifndef _CUPS_PPD_H_
#define _CUPS_PPD_H_

typedef struct ppd_choice_s {
    char marked;
    char choice[41];
    char text[81];
    char *code;
    void *option;
} ppd_choice_t;

typedef struct ppd_option_s {
    char conflicted;
    char keyword[41];
    char defchoice[41];
    char text[81];
    int ui;
    int section;
    float order;
    int num_choices;
    ppd_choice_t *choices;
} ppd_option_t;

typedef struct ppd_size_s {
    int marked;
    char name[41];
    float width;
    float length;
    float left;
    float bottom;
    float right;
    float top;
} ppd_size_t;

typedef struct ppd_attr_s {
    char name[41];
    char spec[41];
    char text[81];
    char *value;
} ppd_attr_t;

typedef struct ppd_file_s ppd_file_t;

#endif
