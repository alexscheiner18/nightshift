/* Case "wasm": a web app's serial check compiled to WebAssembly (no libc). check() returns 1 for the
   one accepted serial. Each byte goes through xor, multiply and add, compared with a table. */
static const unsigned char K[14] = {0x3d, 0x91, 0x5a, 0xe7, 0x12, 0xc4, 0x7b, 0x08, 0xaf, 0x66, 0x29, 0xd3, 0x84, 0x4e};
static const unsigned char W[14] = {TARGET_BYTES};
__attribute__((export_name("check")))
int check(const unsigned char *s, int n) {
    if (n != 14) return 0;
    unsigned d = 0;
    for (int i = 0; i < 14; i++) d |= (unsigned char)(((s[i] ^ K[i]) * 13u + (unsigned)i * 7u) & 0xff) ^ W[i];
    return d == 0;
}
static unsigned char buf[64];
__attribute__((export_name("buffer")))
unsigned char *buffer(void) { return buf; }
