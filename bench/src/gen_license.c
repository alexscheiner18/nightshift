/* Build-time helper: writes target.h for license.c from the real key (argv[1]). */
#include <stdint.h>
#include <stdio.h>

int main(int argc, char **argv) {
    const char *k = argv[1];
    uint8_t buf[16];
    int j = 0;
    for (int i = 0; k[i] && j < 16; i++)
        if (k[i] != '-') buf[j++] = (uint8_t)k[i];
    uint8_t s = 0x37;
    printf("static const uint8_t target[16] = {");
    for (int i = 0; i < 16; i++) {
        s = (uint8_t)(s * 13 + 0x11);
        uint8_t x = buf[i] ^ s;
        printf("0x%02x%s", (uint8_t)((x << 3) | (x >> 5)), i < 15 ? "," : "");
    }
    printf("};\n");
    return 0;
}
