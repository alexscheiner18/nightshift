/* Hard case: the password check runs as bytecode on a small custom VM.
 * - opcode numbers are randomised per build (gen_vm.py), and junk opcodes are mixed in
 * - the bytecode is stored encrypted and decrypted at startup
 * - anti-debug: under a debugger (ptrace fails) a different key is used, so the decrypted
 *   program is garbage and every password is rejected
 * - input bytes are checked in a shuffled order, each one chained to the previous result */
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/ptrace.h>
#include "vm_prog.h"   /* PROG_LEN, prog_enc[], PW_LEN, OP_* */

static uint8_t prog[PROG_LEN];

static uint8_t rol8(uint8_t v, unsigned n) { n &= 7; return (uint8_t)((v << n) | (v >> ((8 - n) & 7))); }

static void unpack(void) {
    uint8_t s = 0xA7;
    if (ptrace(PTRACE_TRACEME, 0, 0, 0) == -1)
        s = 0x5C;
    for (unsigned i = 0; i < PROG_LEN; i++) {
        s = (uint8_t)(s * 0x6D + 0x3B);
        prog[i] = prog_enc[i] ^ s;
    }
}

static int run_vm(const uint8_t *in, unsigned n) {
    uint8_t r[4] = {0, 0, 0, 0}, bad = 0;
    for (unsigned pc = 0; pc + 2 < PROG_LEN; pc += 3) {
        uint8_t op = prog[pc], a = prog[pc + 1] & 3, b = prog[pc + 2];
        switch (op) {
        case OP_LD:   r[a] = in[b % n]; break;
        case OP_XORR: r[a] ^= r[b & 3]; break;
        case OP_ROL:  r[a] = rol8(r[a], b); break;
        case OP_MUL:  r[a] = (uint8_t)(r[a] * b); break;
        case OP_ADD:  r[a] = (uint8_t)(r[a] + b); break;
        case OP_CMP:  bad |= (uint8_t)(r[a] ^ b); break;
        case OP_MOV:  r[a] = r[b & 3]; break;
        case OP_END:  return bad == 0;
        default: break; /* junk opcodes */
        }
    }
    return 0;
}

int main(int argc, char **argv) {
    unpack();
    if (argc != 2) {
        puts("usage: vault <password>");
        return 2;
    }
    if (strlen(argv[1]) != PW_LEN || !run_vm((const uint8_t *)argv[1], PW_LEN)) {
        puts("ACCESS DENIED");
        return 1;
    }
    puts("ACCESS GRANTED");
    return 0;
}
