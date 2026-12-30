/* The C interface of the C++ core (M1 to M3), used by od/native.py and by the phone.

Units and axes are those of od/data.py. Arrays are row by row, doubles unless stated; the caller owns them and they are only read.
Every function that can fail returns 0, or 1 when the input is wrong, or 2 for any other error; bod_last_error() says what. */
#ifndef BASTION_OD_H
#define BASTION_OD_H

#include <stdint.h>

/* Goes up when a function or struct below changes, so that the phone app can refuse a library that does not fit. */
#define BOD_INTERFACE 3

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

/* M1: one linear sensor image -> light spots, as od/star_removal.py by_both() and SkyMemory (their constants are in m1.cpp).

One bod_sky per camera. It holds the camera and at most 8 earlier images, 2 bytes per pixel each; nothing else is kept between calls.
For every image of a camera, in time order: bod_m1_forget (only where images may be missing), bod_m1_search, bod_m1_remember.
Different cameras may run in different threads; one bod_sky belongs to one thread at a time.
The caller guarantees that camera, sky, spots and times are not NULL and that every array has the stated length. bod_m1_search and
bod_m1_remember refuse numbers that are not finite. */
typedef struct bod_camera {
    int32_t width, height;
    double fx, fy, cx, cy;                                  /* px; the centre of the first pixel is (0.5, 0.5) */
    double spot_sigma_px, electrons_per_count, full_count;  /* blur of the lens, gain, highest value of a pixel */
} bod_camera;

enum { BOD_TARGET = 0, BOD_STAR = 1, BOD_EDGE = 2, BOD_FIXED = 3 };     /* only BOD_TARGET goes on to M2 */

typedef struct bod_spot {       /* 96 bytes, no padding */
    double u, v;                /* px */
    double flux, peak;          /* counts */
    double sigma_px, sigma_rad; /* per axis */
    double direction[3];        /* unit vector in the inertial frame */
    int32_t box[4];             /* x0, y0, x1, y1; x1 and y1 are outside */
    int32_t pixels, kind;
} bod_spot;

typedef struct bod_sky bod_sky;

BOD_API int bod_m1_new(const bod_camera *camera, bod_sky **sky);
BOD_API void bod_m1_free(bod_sky *sky);

/* Finds the spots of one image, brightest first; *spots holds bod_spot records. The sky memory is only read.
   t: seconds. attitude: [3][3], world from camera. bodies: [n_bodies][4], unit vector and angular radius with margin, as m1.known_body().
   pixels: [height][width]. star_direction: [n_stars][3]. star_counts: predicted light of each star in counts of this camera.
   The whole catalogue may be given each time; stars outside the image cost about 10 ns each. */
BOD_API int bod_m1_search(const bod_sky *sky, double t, const double *attitude, int32_t n_bodies, const double *bodies, const uint16_t *pixels,
                          int32_t n_stars, const double *star_direction, const double *star_counts, bod_bytes *spots);

/* Offers an image to the memory, after it was searched. One per second is copied and the oldest of 8 dropped, so every image can be offered. */
BOD_API int bod_m1_remember(bod_sky *sky, double t, const double *attitude, int32_t n_bodies, const double *bodies, const uint16_t *pixels);

/* Drops remembered images older than this time (seconds). */
BOD_API int bod_m1_forget(bod_sky *sky, double before);

/* The times of the remembered images, oldest first, into times[8]; returns how many. For checks. */
BOD_API int32_t bod_m1_remembered(const bod_sky *sky, double *times);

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
