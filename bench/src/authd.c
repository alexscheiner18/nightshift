/* Case "firmware": ARM 32-bit auth daemon inside a router firmware image.
   The admin password is never stored as a string: it is built from XORed bytes. */
#include <stdio.h>
#include <string.h>

static int check_admin(const char *pw) {
    /* "Tw1light-Gate#9" ^ 0x13 */
    static const unsigned char enc[] = {0x47, 0x64, 0x22, 0x7f, 0x7a, 0x74, 0x7b, 0x67,
                                        0x3e, 0x54, 0x72, 0x67, 0x76, 0x30, 0x2a};
    char want[sizeof(enc) + 1];
    for (unsigned i = 0; i < sizeof(enc); i++) want[i] = (char)(enc[i] ^ 0x13);
    want[sizeof(enc)] = 0;
    return strcmp(pw, want) == 0;
}

int main(int argc, char **argv) {
    if (argc < 3) {
        fprintf(stderr, "usage: authd <user> <password>\n");
        return 2;
    }
    if (strcmp(argv[1], "admin") == 0 && check_admin(argv[2])) {
        puts("AUTH OK: admin session granted");
        return 0;
    }
    if (strcmp(argv[1], "guest") == 0 && strcmp(argv[2], "guest") == 0) {
        puts("AUTH OK: guest (read-only)");
        return 0;
    }
    puts("AUTH FAIL");
    return 1;
}
