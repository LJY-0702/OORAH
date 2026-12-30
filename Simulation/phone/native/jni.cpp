// org.bastion.phone.Core: Java arrays -> od/cpp/bastion_od.h
#include <jni.h>

#include <cstring>
#include <stdexcept>
#include <string>
#include <vector>

#include "bastion_od.h"

namespace {

std::vector<double> doubles(JNIEnv *env, jdoubleArray array) {
    std::vector<double> to(env->GetArrayLength(array));
    env->GetDoubleArrayRegion(array, 0, static_cast<jsize>(to.size()), to.data());
    return to;
}

std::vector<int64_t> longs(JNIEnv *env, jlongArray array) {
    std::vector<int64_t> to(env->GetArrayLength(array));
    static_assert(sizeof(jlong) == sizeof(int64_t));
    env->GetLongArrayRegion(array, 0, static_cast<jsize>(to.size()), reinterpret_cast<jlong *>(to.data()));
    return to;
}

std::vector<int32_t> ints(JNIEnv *env, jintArray array) {
    std::vector<int32_t> to(env->GetArrayLength(array));
    env->GetIntArrayRegion(array, 0, static_cast<jsize>(to.size()), reinterpret_cast<jint *>(to.data()));
    return to;
}

std::vector<uint8_t> bytes(JNIEnv *env, jbyteArray array) {
    std::vector<uint8_t> to(env->GetArrayLength(array));
    env->GetByteArrayRegion(array, 0, static_cast<jsize>(to.size()), reinterpret_cast<jbyte *>(to.data()));
    return to;
}

struct Listener {       // Core.Progress
    JNIEnv *env;
    jobject object;
    jmethodID done;
};

void report(void *context, int32_t done, int32_t) {
    const Listener *to = static_cast<Listener *>(context);
    if (!to->env->ExceptionCheck()) to->env->CallVoidMethod(to->object, to->done, done);
}

// What M1 keeps of all cameras of a job.
struct Eyes {
    std::vector<bod_camera> cameras;
    std::vector<bod_sky *> skies;
    std::vector<double> direction, counts;      // [stars][3]; [cameras][stars]
    ~Eyes() { for (bod_sky *sky : skies) bod_m1_free(sky); }
};

void good(int code) {
    if (code != 0) throw std::invalid_argument(bod_last_error());
}

// One unpacked image (stage/phone_data.py) -> rows of camera, t, direction[3], sigma, one for each target.
std::vector<double> look(Eyes &eyes, const std::vector<uint8_t> &raw) {
    constexpr size_t kHead = 17;
    double head[kHead];
    if (raw.size() < sizeof head) throw std::invalid_argument("image too short");
    std::memcpy(head, raw.data(), sizeof head);
    for (int k : {0, 5, 6, 7})
        if (!(head[k] >= 0 && head[k] < 1e5)) throw std::invalid_argument("image has impossible counts");
    const size_t camera = static_cast<size_t>(head[0]), n_bodies = static_cast<size_t>(head[5]), pixels = static_cast<size_t>(head[6]) * static_cast<size_t>(head[7]);
    if (raw.size() != 8 * (kHead + 4 * n_bodies) + 2 * pixels) throw std::invalid_argument("image has the wrong length");
    if (camera >= eyes.cameras.size() || head[6] != eyes.cameras[camera].width || head[7] != eyes.cameras[camera].height)
        throw std::invalid_argument("image does not belong to a camera of this job");
    std::vector<double> bodies(4 * n_bodies);
    std::vector<uint16_t> counts(pixels);
    if (n_bodies) std::memcpy(bodies.data(), raw.data() + sizeof head, 32 * n_bodies);
    if (pixels) std::memcpy(counts.data(), raw.data() + sizeof head + 32 * n_bodies, 2 * pixels);

    bod_sky *sky = eyes.skies[camera];
    const double t = head[1], *attitude = head + 8;
    const size_t stars = eyes.direction.size() / 3;
    std::vector<double> rows;
    good(bod_m1_forget(sky, head[2]));
    if (head[3] != 0) {
        bod_bytes found{};
        good(bod_m1_search(sky, t, attitude, static_cast<int32_t>(n_bodies), bodies.data(), counts.data(), static_cast<int32_t>(stars), eyes.direction.data(),
                           eyes.counts.data() + camera * stars, &found));
        for (size_t k = 0; k < found.size / sizeof(bod_spot); ++k) {
            bod_spot spot;
            std::memcpy(&spot, found.data + k * sizeof spot, sizeof spot);
            if (spot.kind == BOD_TARGET) rows.insert(rows.end(), {head[0], t, spot.direction[0], spot.direction[1], spot.direction[2], spot.sigma_rad});
        }
        bod_free(&found);
    }
    if (head[4] != 0) good(bod_m1_remember(sky, t, attitude, static_cast<int32_t>(n_bodies), bodies.data(), counts.data()));
    return rows;
}

void fail(JNIEnv *env, const char *why) {
    env->ThrowNew(env->FindClass("java/lang/IllegalArgumentException"), why);
}

jbyteArray give(JNIEnv *env, int code, bod_bytes *result) {
    if (code != 0) {
        fail(env, bod_last_error());
        return nullptr;
    }
    jbyteArray out = env->NewByteArray(static_cast<jsize>(result->size));
    if (out) env->SetByteArrayRegion(out, 0, static_cast<jsize>(result->size), reinterpret_cast<const jbyte *>(result->data));
    bod_free(result);
    return out;
}

}  // namespace

extern "C" JNIEXPORT jint JNICALL JNI_OnLoad(JavaVM *, void *) {
    return bod_interface() == BOD_INTERFACE ? JNI_VERSION_1_6 : JNI_ERR;        // the app does not start with a core of another version
}

extern "C" JNIEXPORT jlong JNICALL Java_org_bastion_phone_Core_open(JNIEnv *env, jclass, jdoubleArray optics, jdoubleArray direction, jdoubleArray counts) {
    auto *eyes = new Eyes;
    try {
        const auto values = doubles(env, optics);
        eyes->direction = doubles(env, direction);
        eyes->counts = doubles(env, counts);
        for (size_t k = 0; k + 9 <= values.size(); k += 9) {
            const double *x = &values[k];
            const bod_camera camera{static_cast<int32_t>(x[0]), static_cast<int32_t>(x[1]), x[2], x[3], x[4], x[5], x[6], x[7], x[8]};
            bod_sky *sky = nullptr;
            good(bod_m1_new(&camera, &sky));
            eyes->cameras.push_back(camera);
            eyes->skies.push_back(sky);
        }
        return reinterpret_cast<jlong>(eyes);
    } catch (const std::exception &error) {
        delete eyes;
        fail(env, error.what());
        return 0;
    }
}

extern "C" JNIEXPORT jdoubleArray JNICALL Java_org_bastion_phone_Core_look(JNIEnv *env, jclass, jlong eyes, jbyteArray image, jint size) {
    try {
        std::vector<uint8_t> raw(size);
        env->GetByteArrayRegion(image, 0, size, reinterpret_cast<jbyte *>(raw.data()));
        const std::vector<double> rows = look(*reinterpret_cast<Eyes *>(eyes), raw);
        jdoubleArray out = env->NewDoubleArray(static_cast<jsize>(rows.size()));
        if (out) env->SetDoubleArrayRegion(out, 0, static_cast<jsize>(rows.size()), rows.data());
        return out;
    } catch (const std::exception &error) {
        fail(env, error.what());
        return nullptr;
    }
}

extern "C" JNIEXPORT void JNICALL Java_org_bastion_phone_Core_close(JNIEnv *, jclass, jlong eyes) {
    delete reinterpret_cast<Eyes *>(eyes);
}

// Server.java has checked with Npz that the lengths fit together.
extern "C" JNIEXPORT jbyteArray JNICALL Java_org_bastion_phone_Core_link(JNIEnv *env, jclass, jdoubleArray t, jlongArray observer, jdoubleArray u, jdoubleArray sigma,
                                                                         jdouble step, jlong nodes, jdoubleArray states, jintArray number, jintArray satellite,
                                                                         jdoubleArray rates, jdoubleArray density) {
    const auto ts = doubles(env, t), us = doubles(env, u), sigmas = doubles(env, sigma), x = doubles(env, states), fps = doubles(env, rates);
    const auto cameras = longs(env, observer);
    const auto numbers = ints(env, number), carriers = ints(env, satellite);
    const auto clutter = density ? doubles(env, density) : std::vector<double>();
    const bod_observers all{step, static_cast<uint64_t>(nodes), numbers.size(), x.data(), numbers.data(), carriers.data(), nullptr};
    bod_bytes result{};
    const int code = bod_m2_link(ts.size(), ts.data(), cameras.data(), us.data(), sigmas.data(), &all, fps.data(), density ? clutter.data() : nullptr, &result);
    return give(env, code, &result);
}

extern "C" JNIEXPORT jbyteArray JNICALL Java_org_bastion_phone_Core_candidates(JNIEnv *env, jclass, jbyteArray tracks, jint threads, jbyteArray meta, jobject progress) {
    const auto in = bytes(env, tracks), text = bytes(env, meta);
    const std::string json(text.begin(), text.end());
    bod_bytes result{};
    Listener listener{env, progress, env->GetMethodID(env->GetObjectClass(progress), "done", "(I)V")};
    if (!listener.done) return nullptr;
    const int code = bod_m3_find_candidates(in.data(), in.size(), threads, json.c_str(), report, &listener, &result);
    return give(env, code, &result);
}
