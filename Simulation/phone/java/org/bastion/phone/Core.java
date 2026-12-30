package org.bastion.phone;

/** M1 to M3 of the C++ core (native/jni.cpp, od/cpp). Wrong input: IllegalArgumentException. */
final class Core {
    static {
        System.loadLibrary("phone");
    }

    /** M1. optics: [cameras][9]; direction: [stars][3]; counts: [cameras][stars]. Returns a handle for look(); close() releases it. */
    static native long open(double[] optics, double[] direction, double[] counts);

    /** One unpacked image (stage/phone_data.py), of which the first `size` bytes count. Returns rows of camera, t, direction[3], sigma: the targets in it. */
    static native double[] look(long eyes, byte[] image, int size);

    static native void close(long eyes);

    /** M2. observer: positions in number, satellite, rates and falsePerSr (null: no false alarms); number: what the result calls them;
     *  states: [nodes][observers][6]. Returns a tracks.bin without candidates. */
    static native byte[] link(double[] t, long[] observer, double[] u, double[] sigma, double step, long nodes, double[] states, int[] number, int[] satellite,
            double[] rates, double[] falsePerSr);

    interface Progress {
        void done(int tracklets);
    }

    /** M3. progress is called in this thread. Returns the same tracks with their candidates and this metadata (UTF-8 JSON). */
    static native byte[] candidates(byte[] tracks, int threads, byte[] meta, Progress progress);

    private Core() {
    }
}
