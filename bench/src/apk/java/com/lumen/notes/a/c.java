package com.lumen.notes.a;

import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;

/* backend client */
public final class c {
    static final int[] K = {/*KEY*/};
    static final int[] U = {/*URL*/};
    private final String p;

    public c(String p) { this.p = p; }

    static String k(String p) { return b.a(p, K, 0x5A17); }

    public void a(String ev) {
        try {
            HttpURLConnection h = (HttpURLConnection) new URL(b.a(p, U, 0x1F00)).openConnection();
            h.setRequestMethod("POST");
            h.setRequestProperty("X-Api-Key", k(p));
            h.setDoOutput(true);
            OutputStream o = h.getOutputStream();
            o.write(("{\"event\":\"" + ev + "\"}").getBytes("UTF-8"));
            o.close();
            h.getResponseCode();
        } catch (Exception ignored) {
        }
    }
}
