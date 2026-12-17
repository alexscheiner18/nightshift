/* Case "peres": Windows service stub. Its config is an RCDATA resource, RC4-encrypted with a key made
   from the ProductVersion string of its own version resource plus "!". */
#include <windows.h>
#include <stdio.h>
#include <string.h>

static void rc4(const unsigned char *k, int kl, unsigned char *d, int n) {
    unsigned char S[256]; int i, j = 0;
    for (i = 0; i < 256; i++) S[i] = (unsigned char)i;
    for (i = 0; i < 256; i++) { j = (j + S[i] + k[i % kl]) & 255; unsigned char t = S[i]; S[i] = S[j]; S[j] = t; }
    i = j = 0;
    for (int x = 0; x < n; x++) {
        i = (i + 1) & 255; j = (j + S[i]) & 255;
        unsigned char t = S[i]; S[i] = S[j]; S[j] = t;
        d[x] ^= S[(S[i] + S[j]) & 255];
    }
}

static int product_version(char *out, int cap) {
    HRSRC r = FindResourceA(NULL, MAKEINTRESOURCEA(1), (LPCSTR)RT_VERSION);
    if (!r) return 0;
    DWORD vs = SizeofResource(NULL, r);
    void *v = malloc(vs * 2 + 16); /* VerQueryValue needs a writable copy, not the mapped resource */
    memcpy(v, LockResource(LoadResource(NULL, r)), vs);
    UINT len = 0; char *pv = NULL;
    if (!VerQueryValueA(v, "\\StringFileInfo\\040904b0\\ProductVersion", (void **)&pv, &len) || !len) return 0;
    snprintf(out, cap, "%s!", pv);
    return (int)strlen(out);
}

int main(int argc, char **argv) {
    HRSRC r = FindResourceA(NULL, "CFG", (LPCSTR)RT_RCDATA);
    if (!r) { puts("no config"); return 1; }
    DWORD n = SizeofResource(NULL, r);
    unsigned char *src = LockResource(LoadResource(NULL, r));
    unsigned char *buf = calloc(n + 1, 1);
    memcpy(buf, src, n);
    char key[64];
    int kl = product_version(key, sizeof key);
    if (!kl) { puts("bad version"); return 1; }
    rc4((unsigned char *)key, kl, buf, (int)n);
    if (argc > 1 && strcmp(argv[1], "--check") == 0) { puts(memcmp(buf, "c2=", 3) == 0 ? "config ok" : "config bad"); return 0; }
    puts("Harbor Telemetry Service 4.2: starting (no network in this build)");
    SecureZeroMemory(buf, n);
    return 0;
}
