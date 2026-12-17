/* Case "stm32": bare-metal STM32F103 firmware (raw .bin, flash at 0x08000000). No symbols, no strings
   about what it drives: only register writes. It toggles a status LED pin and streams a framed
   telemetry message on a USART. */
#include <stdint.h>
#define REG(a) (*(volatile uint32_t *)(a))

static void delay(volatile uint32_t n) { while (n--) __asm__ volatile("nop"); }

static void tx(uint8_t b) {
    while (!(REG(0x40004400) & (1u << 7))) {}   /* wait TXE */
    REG(0x40004404) = b;
}

void reset_handler(void) {
    /* clocks: HSE on, PLL x9 -> 72 MHz, APB1 /2 -> 36 MHz */
    REG(0x40021000) |= 1u << 16;                  /* HSEON */
    while (!(REG(0x40021000) & (1u << 17))) {}
    REG(0x40022000) = 0x32;                       /* flash: 2 wait states, prefetch */
    REG(0x40021004) = (7u << 18) | (1u << 16) | (4u << 8) | 2u;  /* PLLMUL x9, PLLSRC HSE, PPRE1 /2, SW PLL */
    REG(0x40021000) |= 1u << 24;                  /* PLLON */
    while (!(REG(0x40021000) & (1u << 25))) {}
    while (((REG(0x40021004) >> 2) & 3u) != 2u) {}
    REG(0x40021018) |= (1u << 4) | (1u << 2) | 1u; /* APB2: IOPC, IOPA, AFIO */
    REG(0x4002101C) |= 1u << 17;                  /* APB1 peripheral clock */
    REG(0x40011004) = (REG(0x40011004) & ~(0xFu << 20)) | (0x2u << 20);  /* pin config, port C high */
    REG(0x40010800) = (REG(0x40010800) & ~(0xFu << 8)) | (0xBu << 8);    /* pin config, port A low */
    REG(0x40004408) = 0x271;                      /* baud divider */
    REG(0x4000440C) = (1u << 13) | (1u << 3);     /* UE | TE */
    static const uint8_t msg[] = {0x7e, 0x01, 0x10, 0x22, 0x33, 0x7e};
    for (;;) {
        REG(0x40011010) = 1u << 13;               /* set */
        delay(400000);
        REG(0x40011010) = 1u << (13 + 16);        /* reset */
        delay(400000);
        for (unsigned i = 0; i < sizeof msg; i++) tx(msg[i]);
    }
}

__attribute__((section(".vectors"), used))
static const uint32_t vectors[2] = {0x20005000, (uint32_t)reset_handler + 0};
