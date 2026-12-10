/* The STM32L051 peripheral models of tools/stm32l0/bus.py in C (notes/sub-cpu-in-tools.md 3.8).
 * Pure C: no Unicorn, no emulator headers (tests/test_license_boundary.py). The CPU front end calls
 * l0_read / l0_write for the MMIO windows and l0_advance with the cycles it ran; DMA reaches memory
 * through the two function pointers of l0_set_mem.
 *
 * Every model does what its Python class does, in the same order (the Python classes stay the
 * reference: IC705_SUB_C=0 uses them, and tests/test_stm32l0.py runs both on the same accesses).
 * The state is one int64 array (indices below, also given to Python by l0_layout()), the plain
 * register pages (Regs: a value and an "is set" bit per word), the ADC inputs (double), two small
 * tables for the addresses no model has (Bus.other, Bus.unknown) and the USART output. */
#ifndef STM32L0_H
#define STM32L0_H
#include <stdint.h>
#include <stddef.h>

#ifdef _WIN32
#define L0_EXPORT __declspec(dllexport)
#else
#define L0_EXPORT
#endif

/* scalars: X(name), arrays: A(name, count) */
#define L0_FIELDS(X, A) \
    X(CYCLES) X(WAKE) X(ERR) \
    X(NV_ENABLED) X(NV_PENDING) X(NV_LINES) X(NV_VTOR) X(NV_SCR) X(NV_SHPR1C) X(NV_SHPR20) \
    X(ST_CSR) X(ST_RVR) X(ST_CVR) X(ST_FRAC) X(NV_PEND_SYSTICK) X(NV_PEND_SV) \
    A(NV_PRIO, 32) \
    X(EX_IMR) X(EX_EMR) X(EX_RTSR) X(EX_FTSR) X(EX_PR) \
    A(GPIO, 55) \
    X(DMA_ISR) X(DMA_CSELR) A(DMA_CH, 42) \
    X(SPI_CR1) X(SPI_CR2) X(SPI_RX) X(SPI_TX) X(SPI_OVR) X(SPI_SENT) \
    X(ADC_ISR) X(ADC_DR) X(ADC_VSET) X(ADC_SEQN) A(ADC_SEQ, 19) \
    A(TIM, 12) \
    X(OTHER_N) X(UNKNOWN_N) X(USART_N)

#define L0_X_ENUM(n) L0_##n,
#define L0_A_ENUM(n, k) L0_##n, L0_##n##_END = L0_##n + (k) - 1,
enum { L0_FIELDS(L0_X_ENUM, L0_A_ENUM) L0_NS };

/* GPIO ports A, B, C, D, H: 11 words each at L0_GPIO + 11 * port */
enum { G_MODER, G_OTYPER, G_OSPEEDR, G_PUPDR, G_ODR, G_AFRL, G_AFRH,
       G_EXTP,      /* pins with an entry in Gpio.ext */
       G_EXTV,      /* ... whose value is not None */
       G_EXTL,      /* their levels */
       G_LAST,      /* Gpio._last_idr */
       G_N };
/* DMA channels 1-7: 6 words each at L0_DMA_CH + 6 * (n - 1) */
enum { D_CCR, D_CNDTR, D_CPAR, D_CMAR, D_N0, D_DONE, D_N };
/* timers TIM2, TIM6, TIM21, TIM22: 3 words each at L0_TIM + 3 * i (their other registers: a page) */
enum { T_SR, T_CNT, T_FRAC, T_N };
/* register pages (Regs) */
enum { P_RCC, P_FLASH, P_PWR, P_SYSCFG, P_ADC, P_TIM2, P_TIM6, P_TIM21, P_TIM22, P_USART, P_N };
#define L0_TABLE 256          /* entries of Bus.other and of Bus.unknown kept in C */

typedef struct { uint32_t v[256]; uint32_t set[8]; } l0_page;
typedef struct { uint32_t addr, value; } l0_entry;
typedef int (*l0_mem_fn)(void *ctx, uint32_t addr, uint8_t *buf, uint32_t n);   /* 0 = ok */

typedef struct l0_bus {
    int64_t s[L0_NS];
    l0_page page[P_N];
    double adc_val[19];
    l0_entry other[L0_TABLE];          /* Bus.other: address -> value */
    l0_entry unknown[L0_TABLE];        /* Bus.unknown: address -> count */
    uint8_t *usart;                    /* Usart.out */
    uint32_t usart_cap;
    l0_mem_fn mem_rd, mem_wr;
    void *mem_ctx;
    int32_t *dirty;                    /* set to 1 at a GPIO change and a DMA write into memory (or NULL) */
} l0_bus;

L0_EXPORT const char *l0_layout(void);
L0_EXPORT l0_bus *l0_new(void);
L0_EXPORT void l0_free(l0_bus *b);
L0_EXPORT int64_t *l0_scalars(l0_bus *b);
L0_EXPORT l0_page *l0_pages(l0_bus *b);
L0_EXPORT double *l0_adc_values(l0_bus *b);
L0_EXPORT l0_entry *l0_table(l0_bus *b, int which);          /* 0 other, 1 unknown */
L0_EXPORT uint8_t *l0_usart(l0_bus *b, uint32_t need);        /* the output buffer, with room for `need` bytes */
L0_EXPORT void l0_set_mem(l0_bus *b, l0_mem_fn rd, l0_mem_fn wr, void *ctx, int32_t *dirty);

/* Bus */
L0_EXPORT uint64_t l0_read(l0_bus *b, uint32_t addr, uint32_t size);
L0_EXPORT void l0_write(l0_bus *b, uint32_t addr, uint32_t size, uint64_t value);
L0_EXPORT void l0_advance(l0_bus *b, int64_t cycles);
L0_EXPORT int64_t l0_next_event(l0_bus *b);                   /* Bus.cycles_to_next_event; 0 = None */
/* Gpio (port 0-4 = A, B, C, D, H) */
L0_EXPORT uint32_t l0_idr(l0_bus *b, int port);
L0_EXPORT void l0_set_input(l0_bus *b, int port, int pin, int level);   /* level -1 = None */
/* Spi, Dma */
L0_EXPORT int l0_spi_exchange(l0_bus *b, int mosi);
L0_EXPORT int l0_spi_dma_ch(l0_bus *b, int tx);                /* 0 = None */
L0_EXPORT int l0_dma_active(l0_bus *b, int n);
L0_EXPORT int l0_sub_ready_to_send(l0_bus *b);                 /* sublink._sub_ready_to_send */
/* Nvic */
L0_EXPORT int l0_next_exception(l0_bus *b);                    /* -1 = None */
L0_EXPORT int64_t l0_exception_priority(l0_bus *b, int exc);
L0_EXPORT void l0_taken(l0_bus *b, int exc);
L0_EXPORT void l0_returned(l0_bus *b, int exc);
L0_EXPORT void l0_set_line(l0_bus *b, int irq, int level);
#endif
