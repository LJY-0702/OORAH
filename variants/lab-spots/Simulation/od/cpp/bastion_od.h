/* The C interface of the C++ core (M1 to M3), used by od/native.py and by the phone.

Units and axes are those of od/data.py. Arrays are row by row, doubles unless stated; the caller owns them and they are only read.
Every function that can fail returns 0, or 1 when the input is wrong, or 2 for any other error; bod_last_error() says what. */
#ifndef BASTION_OD_H
#define BASTION_OD_H

#include <stdint.h>

/* Goes up when a function or struct below changes, so that the phone app can refuse a library that does not fit. */
#define BOD_INTERFACE 2

#if defined(_WIN32)
#define BOD_API __declspec(dllexport)
#else
#define BOD_API __attribute__((visibility("default")))
#endif

#ifdef __cplusplus
extern "C" {
#endif

/* BOD_INTERFACE of the library. */
BOD_API int bod_interface(void);

/* A result of any size, made by the core. Release it with bod_free. */
typedef struct bod_bytes {
    uint8_t *data;
    uint64_t size;
} bod_bytes;

BOD_API void bod_free(bod_bytes *result);

/* What the last failed call of this thread complained about. */
BOD_API const char *bod_last_error(void);

/* a * b + c with two roundings. od/native.py uses it to refuse a library that was built with fused multiply-add. */
BOD_API double bod_multiply_add(double a, double b, double c);

/* Called now and then during a long call, always by the thread that made the call; context: as given with it. */
typedef void (*bod_report)(void *context, int32_t done, int32_t total);

/* States of the cameras, as data.ObserverStates. It may hold only some cameras of the network: the phone gets one or two. */
typedef struct bod_observers {
    double step;                /* s between nodes, the first at t = 0 */
    uint64_t nodes, count;
    const double *states;       /* nodes x count x 6 */
    const int32_t *number;      /* count; the observer numbers written into the result; NULL: 0, 1, 2, ... */
    const int32_t *satellite;   /* count; NULL: each camera has its own */
    const double *pos_sigma;    /* count; NULL: exact */
} bod_observers;

/* M2, as m2.link: n measurements in any order -> the bytes of a tracks file (tracks.bin, 02 section 5) without candidates.
observer: the position of the camera in `observers`. fps, false_per_sr: one number for each camera; false_per_sr NULL: every measurement is a target. */
BOD_API int bod_m2_link(uint64_t n, const double *t, const int64_t *observer, const double *u, const double *sigma, const bod_observers *observers,
                        const double *fps, const double *false_per_sr, bod_bytes *result);

/* M3, as m3.find_candidates: the bytes of a tracks file -> the same tracks with their candidates. The number of threads does not
change the result. meta: JSON text (UTF-8, ends with 0), written unchanged into the new file; NULL keeps the old one.
report: NULL, or told how many tracklets are done, at the start, after each one of the calling thread and at the end. */
BOD_API int bod_m3_find_candidates(const uint8_t *tracks, uint64_t size, int32_t threads, const char *meta, bod_report report, void *context,
                                   bod_bytes *result);

#ifdef __cplusplus
}
#endif
#endif
