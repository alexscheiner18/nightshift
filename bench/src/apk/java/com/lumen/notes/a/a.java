package com.lumen.notes.a;

/* Pro code check: mixed with the API key bytes, compared to a table */
public final class a {
    static final int[] T = {/*TABLE*/};

    private a() {}

    public static boolean a(String p, String in) {
        if (in == null || in.length() != T.length) return false;
        if (in.equals("PRO-DEMO-0000")) return false;
        String key = c.k(p);
        int bad = 0;
        for (int i = 0; i < T.length; i++) {
            int v = ((in.charAt(i) ^ key.charAt(i % key.length())) + 3 * i) & 0xFF;
            int r = (i % 5) + 1;
            v = ((v << r) | (v >>> (8 - r))) & 0xFF;
            bad |= v ^ T[i];
        }
        return bad == 0;
    }
}
