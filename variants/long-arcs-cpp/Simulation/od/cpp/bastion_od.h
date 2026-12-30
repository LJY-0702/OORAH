/* The C interface of the C++ core (M1 to M4), used by od/native.py and by the phone.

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

/* M4, as od/m4.py: orbit clouds, pair search and joint fits; the merging of groups is left to the caller. Only the laptop runs it.
Order of the calls: new, describe, search, score as often as needed, free. The number of threads does not change the result. */
typedef struct bod_m4 bod_m4;

/* tracks: n x 21, m4.Track: t, o[3], vo[3], l[3], e1[3], e2[3], rate[2], reach, smax, dof4. samples: 14 each: dt, 1 / sigma, u[3], pos[3],
b1[3], b2[3]; those of tracklet i are first_sample[i] to first_sample[i + 1] (n + 1 numbers). */
BOD_API int bod_m4_new(uint64_t n, const double *tracks, const uint64_t *first_sample, const double *samples, bod_m4 **m4);
BOD_API void bod_m4_free(bod_m4 *m4);

/* The orbits of M3 of one tracklet at its reference time (count x 6), as m4.Track.states: where the range search starts when it finds
no orbit itself. Before describe. */
BOD_API int bod_m4_starts(bod_m4 *m4, uint64_t tracklet, uint64_t count, const double *states);

/* For checks: where all orbits of the cell theta + axes z, |z| <= 1, are dt seconds after the reference time of the tracklet.
axes: 6 x 2. where: at[3], w[3], ball, tube: within `ball` (m) of `at`, and within `tube` of the stretch from at - w to at + w;
infinity when there is no such bound. */
BOD_API void bod_m4_reach(const bod_m4 *m4, uint64_t tracklet, const double *theta, const double *axes, double dt, double *where);

/* Makes and keeps the cloud of every tracklet. summary: n x 7: log evidence alone, blur, rate[2], covariance of the rate (00, 01, 11). */
BOD_API int bod_m4_describe(bod_m4 *m4, int32_t threads, bod_report report, void *context, double *summary);

/* rank: a permutation; each tracklet is searched against those of higher rank. result: 8 doubles for each start of a joint fit:
the searching tracklet, its partner, theta[6] at the former. */
BOD_API int bod_m4_search(const bod_m4 *m4, const uint64_t *rank, int32_t threads, bod_report report, void *context, bod_bytes *result);

/* Joint fits of `count` groups of `members` tracklets. theta: count x 6, at the first member; start in, result out. chi2: count.
info: count x 36. evidence: count; minus infinity when the orbit is not admissible or the data do not fit. */
BOD_API int bod_m4_score(const bod_m4 *m4, uint64_t count, uint64_t members, const int64_t *member, double *theta, double *chi2, double *info,
                         double *evidence, int32_t threads);

/* M5, as od/m5.py: `count` fits. samples: 8 each: t, u[3], sigma, position[3]; those of fit i are first_sample[i] to
first_sample[i + 1]. epoch: count. state: count x 6 at the epoch; start in, result out. chi2: count. cov: count x 36. */
BOD_API int bod_m5_fit(uint64_t count, const uint64_t *first_sample, const double *samples, const double *epoch, double *state, double *chi2,
                       double *cov, int32_t threads);

#ifdef __cplusplus
}
#endif
#endif
