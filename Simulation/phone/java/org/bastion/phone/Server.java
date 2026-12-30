package org.bastion.phone;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.List;
import java.util.zip.DataFormatException;
import java.util.zip.Inflater;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** The phone's side of the link of stage/phone.py: listens, computes one job after the other, returns the tracks. */
final class Server implements Runnable {
    static final int PORT = 8800;
    private static final String PROTOCOL = "bastion.phone-link/3";      // with images
    private static final String SPOTS_ONLY = "bastion.phone-link/2";    // the first version: M1 runs on the laptop
    private static final int MAX_LINE = 1 << 20, MAX_PAYLOAD = 1 << 28, MAX_RAW = 1 << 26;
    private static final int SILENCE_MS = 30_000;       // nothing from the laptop for so long in the middle of a job: it is gone

    private final String device;
    private final StringBuilder log = new StringBuilder();
    private String state = "啟動中";
    private int done, total = -1;       // tracklets; -1: not known yet
    private int images, allImages;

    Server(String device) {
        this.device = device;
    }

    /** What the screen shows of the work. */
    synchronized String text() {
        return "狀態：" + state + "\n影像：" + images + " / " + allImages + "\n進度：" + done + " / " + (total < 0 ? "?" : "" + total) + " 段短軌跡";
    }

    synchronized String log() {
        return log.toString();
    }

    private synchronized void show(String text) {
        state = text;
    }

    private synchronized void progress(int done, int total) {
        this.done = done;
        this.total = total;
    }

    private synchronized void imagesDone(int done, int total) {
        images = done;
        allImages = total;
    }

    private synchronized void note(String line) {
        log.insert(0, line + "\n");     // newest first
        if (log.length() > 20_000) {
            log.setLength(10_000);
        }
    }

    @Override
    public void run() {
        while (true) {
            try (ServerSocket server = new ServerSocket(PORT, 1, InetAddress.getByName("127.0.0.1"))) {
                while (true) {
                    show("等待筆電連線");
                    try (Socket line = server.accept()) {
                        serve(line);
                    } catch (IOException error) {
                        note("連線中斷：" + error.getMessage());
                    }
                }
            } catch (IOException error) {
                show("不能監聽埠 " + PORT + "：" + error.getMessage());
                try {
                    Thread.sleep(1000);
                } catch (InterruptedException end) {
                    return;
                }
            }
        }
    }

    private void serve(Socket line) throws IOException {
        line.setSoTimeout(SILENCE_MS);
        InputStream in = new BufferedInputStream(line.getInputStream(), 1 << 16);
        OutputStream out = line.getOutputStream();
        Thread heartbeat = new Thread(() -> beat(out), "heartbeat");
        progress(0, -1);
        imagesDone(0, 0);
        try {
            byte[] tracks;
            try {
                JSONObject job = new JSONObject(line(in));
                if (!PROTOCOL.equals(job.optString("protocol")) && !SPOTS_ONLY.equals(job.optString("protocol"))) {      // before any other field is used
                    throw new IllegalArgumentException("筆電用 " + job.optString("protocol") + "，手機用 " + SPOTS_ONLY + " 或 /3");
                }
                byte[] input = payload(in, job.getInt("bytes"));
                send(out, new JSONObject().put("type", "hello").put("device", device), null);
                heartbeat.start();
                tracks = compute(job, input, in);
            } catch (IOException closed) {
                throw closed;
            } catch (Throwable error) {         // also StackOverflowError and the like: no input may end the app
                note("錯誤：" + error);
                heartbeat.interrupt();
                send(out, message("error").put("message", error.getMessage() == null ? error.toString() : error.getMessage()), null);
                drain(line, in);
                return;
            }
            heartbeat.interrupt();
            send(out, message("tracks").put("bytes", tracks.length), tracks);
            drain(line, in);
        } catch (JSONException impossible) {
            throw new IOException(impossible);
        } finally {
            heartbeat.interrupt();
        }
    }

    private byte[] compute(JSONObject job, byte[] input, InputStream in) throws IOException, JSONException, NoSuchAlgorithmException, DataFormatException {
        show("準備");
        Npz z = new Npz(input);
        int[] chosen = ints(job.getJSONArray("observers")), satellite = new int[chosen.length];
        long[] carriers = z.longs("satellite", chosen.length);
        MessageDigest sum = MessageDigest.getInstance("SHA-256");
        boolean withImages = PROTOCOL.equals(job.getString("protocol"));
        Spots found = !withImages ? given(z, chosen) : look(z, chosen.length, job.getJSONObject("images").getInt("count"), in, sum);
        long begin = System.nanoTime();
        show("M2：把光點連成短軌跡");
        for (int k = 0; k < chosen.length; k++) {
            satellite[k] = Math.toIntExact(carriers[k]);
        }
        double[] states = z.doubles("states", -1, chosen.length, 6);
        double[] rates = doubles(job.getJSONArray("rates_hz"), chosen.length);
        double[] density = job.isNull("false_per_sr") ? null : doubles(job.getJSONArray("false_per_sr"), chosen.length);
        byte[] tracks = Core.link(found.t, found.observer, found.u, found.sigma, z.doubles("step")[0], states.length / (6 * chosen.length),
                states, chosen, satellite, rates, density);
        int tracklets = (int) ByteBuffer.wrap(tracks).order(ByteOrder.LITTLE_ENDIAN).getLong(16);       // header of tracks.bin, 02 section 5
        progress(0, tracklets);
        long linked = System.nanoTime();
        show("M3：計算候選軌道");
        JSONObject mark = new JSONObject().put("run_id", job.getString("run_id")).put("input_sha256", hex(MessageDigest.getInstance("SHA-256").digest(input)));
        if (withImages) {
            mark.put("images_sha256", hex(sum.digest()));
        }
        JSONObject meta = new JSONObject().put("provenance", job.getJSONObject("provenance")).put("job", mark).put("device", device);
        byte[] result = Core.candidates(tracks, Runtime.getRuntime().availableProcessors(), meta.toString().getBytes(StandardCharsets.UTF_8),
                finished -> progress(finished, tracklets));
        double m2 = (linked - begin) / 1e9, m3 = (System.nanoTime() - linked) / 1e9;
        note(String.format("%s：%d 個光點，%d 個事件；M2 %.2f 秒，M3 %.2f 秒，每個事件 %.3f 秒", job.getString("run_id"), found.t.length, tracklets, m2, m3, (m2 + m3) / Math.max(1, tracklets)));
        return result;
    }

    /** What M2 gets. observer: positions in the list of the job. */
    private static final class Spots {
        double[] t, u, sigma;
        long[] observer;
    }

    private static Spots given(Npz z, int[] chosen) {
        Spots out = new Spots();
        out.observer = z.longs("observer", -1);
        int count = out.observer.length;
        out.t = z.doubles("t", count);
        out.u = z.doubles("u", count, 3);
        out.sigma = z.doubles("sigma", count);
        for (int k = 0; k < count; k++) {       // number of the observer -> its position
            int place = 0;
            while (place < chosen.length && chosen[place] != out.observer[k]) {
                place++;
            }
            if (place == chosen.length) {
                throw new IllegalArgumentException("光點屬於別的觀測者：" + out.observer[k]);
            }
            out.observer[k] = place;
        }
        return out;
    }

    /** M1 on every image as it arrives. */
    private Spots look(Npz z, int cameras, int count, InputStream in, MessageDigest sum) throws IOException, JSONException, DataFormatException {
        double[] direction = z.doubles("star_direction", -1, 3);
        long eyes = Core.open(z.doubles("optics", cameras, 9), direction, z.doubles("star_counts", cameras, direction.length / 3));
        Inflater inflater = new Inflater();
        List<double[]> rows = new ArrayList<>();
        byte[] raw = new byte[0];
        int event = -1, inEvent = 0, spots = 0;
        long spent = 0;
        show("M1：在影像裡找光點");
        imagesDone(0, count);
        try {
            for (int k = 0; k < count; k++) {
                JSONObject head = new JSONObject(line(in));
                byte[] packed = payload(in, head.getInt("bytes"));
                int size = head.getInt("raw");
                if (size < 0 || size > MAX_RAW) {
                    throw new IllegalArgumentException("收到的影像不對：長度");
                }
                if (head.getInt("event") != event) {
                    eventDone(event, inEvent, spent);
                    event = head.getInt("event");
                    inEvent = 0;
                    spent = 0;
                }
                long begin = System.nanoTime();
                sum.update(packed);
                raw = raw.length > size ? raw : new byte[size + 1];     // one more, to notice an image that is too long
                inflater.reset();
                inflater.setInput(packed);
                int got = 0;
                for (int n; got <= size && (n = inflater.inflate(raw, got, size + 1 - got)) > 0;) {
                    got += n;
                }
                if (got != size || !inflater.finished()) {
                    throw new IllegalArgumentException("收到的影像不對：長度");
                }
                double[] found = Core.look(eyes, raw, size);
                rows.add(found);
                spots += found.length / 6;
                spent += System.nanoTime() - begin;
                inEvent++;
                imagesDone(k + 1, count);
            }
            eventDone(event, inEvent, spent);
        } finally {
            inflater.end();
            Core.close(eyes);
        }
        Spots out = new Spots();
        out.t = new double[spots];
        out.u = new double[3 * spots];
        out.sigma = new double[spots];
        out.observer = new long[spots];
        int to = 0;
        for (double[] found : rows) {
            for (int k = 0; k < found.length; k += 6, to++) {
                out.observer[to] = (long) found[k];
                out.t[to] = found[k + 1];
                System.arraycopy(found, k + 2, out.u, 3 * to, 3);
                out.sigma[to] = found[k + 5];
            }
        }
        return out;
    }

    private void eventDone(int event, int count, long spent) {
        if (count > 0) {
            note(String.format("事件 %d：%d 張影像，M1 %.2f 秒", event + 1, count, spent / 1e9));
        }
    }

    private static int[] ints(JSONArray from) throws JSONException {
        int[] out = new int[from.length()];
        for (int k = 0; k < out.length; k++) {
            out[k] = from.getInt(k);
        }
        if (out.length == 0) {
            throw new IllegalArgumentException("沒有觀測者");
        }
        return out;
    }

    private static double[] doubles(JSONArray from, int length) throws JSONException {
        if (from.length() != length) {
            throw new IllegalArgumentException("每個觀測者都要有一個值");
        }
        double[] out = new double[length];
        for (int k = 0; k < length; k++) {
            out[k] = from.getDouble(k);
        }
        return out;
    }

    /** A sign of life every second, until the thread is interrupted or the line is gone. */
    private void beat(OutputStream out) {
        try {
            while (!Thread.interrupted()) {
                JSONObject message = message("progress");
                synchronized (this) {
                    message.put("images", images).put("done", done).put("total", total < 0 ? JSONObject.NULL : (Object) total);
                }
                send(out, message, null);
                Thread.sleep(1000);
            }
        } catch (InterruptedException | IOException | JSONException end) {
            // a closed line: the main thread sees it too
        }
    }

    private static JSONObject message(String type) throws JSONException {
        return new JSONObject().put("type", type);
    }

    private static void send(OutputStream out, JSONObject message, byte[] payload) throws IOException {
        synchronized (out) {
            out.write((message + "\n").getBytes(StandardCharsets.UTF_8));
            if (payload != null) {
                out.write(payload);
            }
            out.flush();
        }
    }

    /** Keeps the line until the laptop has everything and closes it. */
    private static void drain(Socket line, InputStream in) throws IOException {
        line.shutdownOutput();
        byte[] rest = new byte[1 << 16];
        while (in.read(rest) >= 0) {
        }
    }

    private static String line(InputStream in) throws IOException {
        ByteArrayOutputStream line = new ByteArrayOutputStream();
        for (int c; (c = in.read()) != '\n'; line.write(c)) {
            if (c < 0) {
                throw new EOFException("筆電關閉了連線");
            }
            if (line.size() > MAX_LINE) {
                throw new IllegalArgumentException("筆電傳來看不懂的內容");
            }
        }
        return new String(line.toByteArray(), StandardCharsets.UTF_8);
    }

    private static byte[] payload(InputStream in, int size) throws IOException {
        if (size < 0 || size > MAX_PAYLOAD) {
            throw new IllegalArgumentException("筆電傳來看不懂的長度");
        }
        byte[] out = new byte[size];
        for (int at = 0, n; at < size; at += n) {
            if ((n = in.read(out, at, size - at)) < 0) {
                throw new EOFException("筆電關閉了連線");
            }
        }
        return out;
    }

    private static String hex(byte[] sum) {
        StringBuilder text = new StringBuilder();
        for (byte b : sum) {
            text.append(String.format("%02x", b));
        }
        return text.toString();
    }
}
