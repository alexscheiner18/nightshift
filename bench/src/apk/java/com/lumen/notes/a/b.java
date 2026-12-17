package com.lumen.notes.a;

/* string vault: every secret is XORed with a keystream seeded from the package name */
public final class b {
    private b() {}

    public static String a(String p, int[] d, int t) {
        int s = p.hashCode() ^ t;
        char[] o = new char[d.length];
        for (int i = 0; i < d.length; i++) {
            s = s * 1103515245 + 12345;
            o[i] = (char) ((d[i] ^ (s >>> 16)) & 0xFF);
        }
        return new String(o);
    }
}
