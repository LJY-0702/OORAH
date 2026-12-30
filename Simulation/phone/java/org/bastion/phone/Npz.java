package org.bastion.phone;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/** The arrays of an npz as numpy.savez writes them: little-endian, row by row, f8 or i8. */
final class Npz {
    private static final Pattern HEADER = Pattern.compile("\\{'descr': '<(f8|i8)', 'fortran_order': False, 'shape': \\(([0-9, ]*)\\), \\}\\s*");

    static final class Array {
        String type;
        long[] shape;
        ByteBuffer values;
    }

    private static final int MAX_BYTES = 1 << 28;       // of all arrays together, unpacked

    private final Map<String, Array> arrays = new HashMap<>();

    Npz(byte[] file) throws IOException {
        try (ZipInputStream zip = new ZipInputStream(new ByteArrayInputStream(file))) {
            byte[] block = new byte[1 << 16];
            long size = 0;
            for (ZipEntry entry; (entry = zip.getNextEntry()) != null;) {
                ByteArrayOutputStream content = new ByteArrayOutputStream();
                for (int n; (n = zip.read(block)) > 0;) {      // checks the CRC at the end
                    content.write(block, 0, n);
                    if ((size += n) > MAX_BYTES) {
                        throw new IllegalArgumentException("筆電傳來的資料太大");
                    }
                }
                arrays.put(entry.getName().replace(".npy", ""), parse(content.toByteArray()));
            }
        }
    }

    private static Array parse(byte[] file) {
        ByteBuffer all = ByteBuffer.wrap(file).order(ByteOrder.LITTLE_ENDIAN);
        int size = file.length < 10 || file[0] != (byte) 0x93 || file[6] != 1 ? -1 : all.getShort(8) & 0xFFFF;      // format 1.0
        Matcher header = size < 0 || 10 + size > file.length ? null : HEADER.matcher(new String(file, 10, size, StandardCharsets.ISO_8859_1));
        if (header == null || !header.matches()) {
            throw new IllegalArgumentException("筆電傳來看不懂的陣列");
        }
        Array out = new Array();
        out.type = header.group(1);
        String[] sides = header.group(2).replace(" ", "").split(",");
        out.shape = new long[sides[0].isEmpty() ? 0 : sides.length];
        long count = 1;
        for (int k = 0; k < out.shape.length; k++) {
            out.shape[k] = Long.parseLong(sides[k]);
            count = Math.multiplyExact(count, out.shape[k]);
        }
        all.position(10 + size);
        if (Math.multiplyExact(count, 8L) != all.remaining()) {
            throw new IllegalArgumentException("筆電傳來的陣列長度不對");
        }
        out.values = all.slice().order(ByteOrder.LITTLE_ENDIAN);
        return out;
    }

    /** The array; shape: -1 = any length. */
    private Array get(String name, String type, long... shape) {
        Array x = arrays.get(name);
        boolean good = x != null && x.type.equals(type) && x.shape.length == shape.length;
        for (int k = 0; good && k < shape.length; k++) {
            good = shape[k] < 0 || shape[k] == x.shape[k];
        }
        if (!good) {
            throw new IllegalArgumentException("筆電傳來的資料缺少 " + name + "，或形狀不對");
        }
        return x;
    }

    double[] doubles(String name, long... shape) {
        Array x = get(name, "f8", shape);
        double[] out = new double[x.values.remaining() / 8];
        x.values.asDoubleBuffer().get(out);
        return out;
    }

    long[] longs(String name, long... shape) {
        Array x = get(name, "i8", shape);
        long[] out = new long[x.values.remaining() / 8];
        x.values.asLongBuffer().get(out);
        return out;
    }
}
