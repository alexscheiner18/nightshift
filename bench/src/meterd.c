/* Case "armdebug": stripped static AArch64 service tool from a smart-meter firmware.
   It derives a per-device unlock code from the serial number through 4096 rounds of a custom mixer
   over a 64-entry table, then compares it byte by byte (no strcmp). The code is never stored. */
#include <stdio.h>
#include <stdint.h>
#include <string.h>

static const uint64_t T[64] = {
    0xa52bcffdc27b3cd3ULL, 0x93e16df7be01c522ULL, 0xfe6d28cc21e3aeb2ULL,
    0x4c96dd251d4dbe19ULL, 0x8331ad3ee5873e98ULL, 0x571c16096a60ca1bULL,
    0x3381a69a995b7123ULL, 0x58d94aedf1b1dd07ULL, 0x6ec346e4bebeede6ULL,
    0xf3a11d0c44b90270ULL, 0x111604beecd64d06ULL, 0xde3533ad17b5016aULL,
    0xc391db04a0d8141dULL, 0xc1369838a13b4c50ULL, 0xde0beee910d22ce4ULL,
    0x738990e1fc20f04fULL, 0xaa90269625b9dd21ULL, 0xb83e70b4d6f9b4caULL,
    0xaae3121dd2e8cd40ULL, 0xa8f6785671306318ULL, 0x483c35b1cf3c6f26ULL,
    0xfaa9521f015550b0ULL, 0xc567df50731c3f4dULL, 0xb0a5bff399a9353eULL,
    0x44fb8b68bc3f0219ULL, 0x2eaf976d4e139d0aULL, 0x8e241fcad96fd19cULL,
    0xa563e149fa1f55e0ULL, 0xb3f5fb28471b79a1ULL, 0x0f4027bac3e0bbdcULL,
    0x36576062b11943beULL, 0x4c54f49e533dbe71ULL, 0x28c810bcf7f34e26ULL,
    0x04f853d218cb3d1aULL, 0x9b6c4535f86b99baULL, 0xf8daf988817e0adeULL,
    0x4fd72fd3a9c9ae9fULL, 0xfe0788c3d5853f9eULL, 0x5668d39aa42a2d50ULL,
    0x1b86c7c20b935488ULL, 0x9df6d52ed5a1d162ULL, 0x22f465220ca2d70eULL,
    0xfb54d26e32dc52abULL, 0xf1451d52ee55f77cULL, 0x8d9010d0c652424fULL,
    0xfec556eb4cdc7c10ULL, 0x23c7cb2f81db7c47ULL, 0x63b23c893cbb3db3ULL,
    0x5beffe12457362a4ULL, 0xc03e65af6f06e48fULL, 0xab9d6992f3d8ae3bULL,
    0x6302ee28e8d0d324ULL, 0x7763e2c8de115d66ULL, 0x0fa9f1e61e4c87faULL,
    0x4c62083ec01e4041ULL, 0xe57a308dd212b2c0ULL, 0xac45cae3a002b1cbULL,
    0x29e481af6457f51dULL, 0x4ac04c2949dc72feULL, 0x5e58e26ff55bf810ULL,
    0x14cfa4c4ce7add30ULL, 0x665195662fda4fa8ULL, 0xd6db5a59bfdf93b8ULL,
    0x2636dbf409b8a915ULL
};
static const char ALPHA[] = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ";

static uint64_t rotl(uint64_t x, int r) { return (x << r) | (x >> (64 - r)); }

static void derive(const char *serial, char out[20]) {
    uint64_t h = 0xcbf29ce484222325ULL;
    for (const char *p = serial; *p; p++) { h ^= (unsigned char)*p; h *= 0x100000001b3ULL; }
    uint64_t a = h ^ 0x9e3779b97f4a7c15ULL, b = rotl(h, 29) + 0x632be59bd9b4e019ULL;
    for (int i = 0; i < 4096; i++) {
        a += T[(b >> 7) & 63] ^ (uint64_t)i;
        b = rotl(b ^ a, (int)(a & 31) + 3) * 0xff51afd7ed558ccdULL;
        a ^= b >> 31;
    }
    int k = 0;
    for (int i = 0; i < 16; i++) {
        if (i && i % 4 == 0) out[k++] = '-';
        uint64_t v = (i < 8 ? a : b) >> ((i % 8) * 8);
        out[k++] = ALPHA[(v ^ (v >> 5)) & 31];
    }
    out[k] = 0;
}

static int same(const char *x, const char *y) {
    unsigned d = 0;
    size_t n = strlen(y);
    if (strlen(x) != n) return 0;
    for (size_t i = 0; i < n; i++) d |= (unsigned char)(x[i] ^ y[i]);
    return d == 0;
}

int main(int argc, char **argv) {
    char code[20];
    if (argc < 3) {
        fprintf(stderr, "usage: meterd-svc <serial> <unlock-code>\n");
        return 2;
    }
    derive(argv[1], code);
#ifdef PRINT_CODE  /* host build used only to compute the expected answer */
    puts(code);
    return 0;
#endif
    if (same(argv[2], code)) {
        puts("UNLOCKED: service mode enabled");
        return 0;
    }
    puts("DENIED");
    return 1;
}
