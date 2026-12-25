/* The STM32L051 peripheral models in C: tools/stm32l0/bus.py line by line (see stm32l0.h). MIT. */
#include "stm32l0.h"
#include <math.h>
#include <stdlib.h>
#include <string.h>

#define S (b->s)
#define BIT(n) ((int64_t)1 << (n))

enum { IRQ_EXTI0_1 = 5, IRQ_EXTI2_3 = 6, IRQ_EXTI4_15 = 7, IRQ_DMA1_CH1 = 9, IRQ_DMA1_CH2_3 = 10,
       IRQ_DMA1_CH4_7 = 11, IRQ_ADC = 12, IRQ_TIM2 = 15, IRQ_TIM6 = 17, IRQ_TIM21 = 20, IRQ_TIM22 = 22,
       IRQ_SPI1 = 25 };
static const int TIM_IRQ[4] = { IRQ_TIM2, IRQ_TIM6, IRQ_TIM21, IRQ_TIM22 };
static const int PORT_LETTER[5] = { 0, 1, 2, 3, 7 };     /* A B C D H in "ABCDEFGH" */

#define L0_X_STR(n) #n "=" "1;"
#define L0_A_STR(n, k) #n "=" #k ";"
const char *l0_layout(void) { return L0_FIELDS(L0_X_STR, L0_A_STR); }

/* ---- Regs ---------------------------------------------------------------------------------- */
static inline uint32_t reg_get(const l0_page *p, uint32_t off, uint32_t dflt)
{
    uint32_t w = (off >> 2) & 0xFF;
    return (p->set[w >> 5] >> (w & 31) & 1) ? p->v[w] : dflt;
}
static inline void reg_put(l0_page *p, uint32_t off, uint32_t v)
{
    uint32_t w = (off >> 2) & 0xFF;
    p->v[w] = v;
    p->set[w >> 5] |= 1u << (w & 31);
}

l0_bus *l0_new(void)
{
    l0_bus *b = (l0_bus *)calloc(1, sizeof *b);
    if (!b) return NULL;
    reg_put(&b->page[P_RCC], 0x00, 0x00000300);              /* MSI on and ready */
    reg_put(&b->page[P_RCC], 0x0C, 0x00000004);
    reg_put(&b->page[P_RCC], 0x50, 0x0C000000);
    for (int i = 0; i < 4; i++) reg_put(&b->page[P_TIM2 + i], 0x2C, 0xFFFF);
    S[L0_EX_IMR] = 0x3F840000;
    for (int p = 0; p < 5; p++) {
        int64_t *g = &S[L0_GPIO + G_N * p];
        g[G_MODER] = p ? 0xFFFFFFFF : 0xEBFFFCFF;
        g[G_PUPDR] = p ? 0 : 0x24000000;
        g[G_LAST] = l0_idr(b, p);
    }
    S[L0_SPI_RX] = S[L0_SPI_TX] = -1;
    return b;
}

void l0_free(l0_bus *b)
{
    if (!b) return;
    free(b->usart);
    free(b);
}

int64_t *l0_scalars(l0_bus *b) { return b->s; }
l0_page *l0_pages(l0_bus *b) { return b->page; }
double *l0_adc_values(l0_bus *b) { return b->adc_val; }
l0_entry *l0_table(l0_bus *b, int which) { return which ? b->unknown : b->other; }
uint8_t *l0_usart(l0_bus *b, uint32_t need)
{
    if (need > b->usart_cap) {
        uint32_t cap = b->usart_cap ? b->usart_cap : 64;
        while (cap < need) cap *= 2;
        uint8_t *p = (uint8_t *)realloc(b->usart, cap);
        if (!p) return NULL;
        b->usart = p;
        b->usart_cap = cap;
    }
    return b->usart;
}
void l0_set_mem(l0_bus *b, l0_mem_fn rd, l0_mem_fn wr, void *ctx, int32_t *dirty)
{
    b->mem_rd = rd; b->mem_wr = wr; b->mem_ctx = ctx; b->dirty = dirty;
}

/* ---- Nvic ---------------------------------------------------------------------------------- */
void l0_set_line(l0_bus *b, int irq, int level)
{
    if (level) {
        S[L0_NV_LINES] |= BIT(irq);
        S[L0_NV_PENDING] |= BIT(irq);
    } else {
        S[L0_NV_LINES] &= ~BIT(irq);
    }
}

static uint32_t nvic_read(l0_bus *b, uint32_t addr)
{
    switch (addr) {
    case 0xE000E010: { int64_t v = S[L0_ST_CSR]; S[L0_ST_CSR] &= ~BIT(16); return (uint32_t)v; }
    case 0xE000E014: return (uint32_t)S[L0_ST_RVR];
    case 0xE000E018: return (uint32_t)S[L0_ST_CVR];
    case 0xE000E01C: return 0;
    case 0xE000E100: case 0xE000E180: return (uint32_t)S[L0_NV_ENABLED];
    case 0xE000E200: case 0xE000E280: return (uint32_t)S[L0_NV_PENDING];
    case 0xE000ED00: return 0x410CC601;                      /* Cortex-M0+ r0p1 */
    case 0xE000ED04: return (uint32_t)(S[L0_NV_PEND_SYSTICK] << 26 | S[L0_NV_PEND_SV] << 28);
    case 0xE000ED08: return (uint32_t)S[L0_NV_VTOR];
    case 0xE000ED10: return (uint32_t)S[L0_NV_SCR];
    case 0xE000ED1C: return (uint32_t)S[L0_NV_SHPR1C];
    case 0xE000ED20: return (uint32_t)S[L0_NV_SHPR20];
    }
    if (addr >= 0xE000E400 && addr < 0xE000E420) {
        uint32_t i = addr - 0xE000E400, v = 0;
        for (int k = 0; k < 4; k++) v |= (uint32_t)(S[L0_NV_PRIO + i + k] & 0xFF) << 8 * k;
        return v;
    }
    return 0;
}

static void nvic_write(l0_bus *b, uint32_t addr, uint32_t v)
{
    switch (addr) {
    case 0xE000E010: S[L0_ST_CSR] = (v & 7) | (S[L0_ST_CSR] & BIT(16)); return;
    case 0xE000E014: S[L0_ST_RVR] = v & 0xFFFFFF; return;
    case 0xE000E018: S[L0_ST_CVR] = 0; S[L0_ST_CSR] &= ~BIT(16); return;
    case 0xE000E100: S[L0_NV_ENABLED] |= v; return;
    case 0xE000E180: S[L0_NV_ENABLED] &= ~(int64_t)v; return;
    case 0xE000E200: S[L0_NV_PENDING] |= v; return;
    case 0xE000E280:
        S[L0_NV_PENDING] &= ~(int64_t)v;
        S[L0_NV_PENDING] |= S[L0_NV_LINES] & v;              /* peripheral lines stay pending while high */
        return;
    case 0xE000ED04:
        if (v >> 26 & 1) S[L0_NV_PEND_SYSTICK] = 1;
        if (v >> 25 & 1) S[L0_NV_PEND_SYSTICK] = 0;
        if (v >> 28 & 1) S[L0_NV_PEND_SV] = 1;
        if (v >> 27 & 1) S[L0_NV_PEND_SV] = 0;
        return;
    case 0xE000ED08: S[L0_NV_VTOR] = v & 0xFFFFFF80; return;
    case 0xE000ED10: S[L0_NV_SCR] = v; return;
    case 0xE000ED1C: S[L0_NV_SHPR1C] = v; return;
    case 0xE000ED20: S[L0_NV_SHPR20] = v; return;
    }
    if (addr >= 0xE000E400 && addr < 0xE000E420) {
        uint32_t i = addr - 0xE000E400;
        for (int k = 0; k < 4; k++) S[L0_NV_PRIO + i + k] = v >> 8 * k & 0xC0;
    }
}

static void nvic_advance(l0_bus *b, int64_t cycles)
{
    if (!(S[L0_ST_CSR] & 1) || !S[L0_ST_RVR]) return;
    int64_t rvr = S[L0_ST_RVR];
    int64_t n = (S[L0_ST_CSR] >> 2 & 1) ? cycles : cycles / 8;
    int64_t cvr = S[L0_ST_CVR] ? S[L0_ST_CVR] : rvr + 1;
    if (n >= cvr) {
        n -= cvr;
        S[L0_ST_CVR] = rvr - n % (rvr + 1);
        S[L0_ST_CSR] |= BIT(16);
        if (S[L0_ST_CSR] >> 1 & 1) S[L0_NV_PEND_SYSTICK] = 1;
    } else {
        S[L0_ST_CVR] = cvr - n;
    }
}

static int64_t cycles_to_systick(l0_bus *b)
{
    if (!(S[L0_ST_CSR] & 1) || !S[L0_ST_RVR]) return 0;
    int64_t cvr = S[L0_ST_CVR] ? S[L0_ST_CVR] : S[L0_ST_RVR] + 1;
    return (S[L0_ST_CSR] >> 2 & 1) ? cvr : cvr * 8;
}

int64_t l0_exception_priority(l0_bus *b, int exc)
{
    if (exc == 14) return S[L0_NV_SHPR20] >> 16 & 0xC0;
    if (exc == 15) return S[L0_NV_SHPR20] >> 24 & 0xC0;
    return S[L0_NV_PRIO + exc - 16];
}

int l0_next_exception(l0_bus *b)
{
    int64_t p = S[L0_NV_PENDING] & S[L0_NV_ENABLED];
    if (!(p || S[L0_NV_PEND_SV] || S[L0_NV_PEND_SYSTICK])) return -1;
    int best = -1;
    int64_t bp = 0;
    /* min over (priority, exception number) */
#define CAND(pr, ex) do { int64_t _p = (pr); int _e = (ex); \
        if (best < 0 || _p < bp || (_p == bp && _e < best)) { bp = _p; best = _e; } } while (0)
    if (S[L0_NV_PEND_SV]) CAND(S[L0_NV_SHPR20] >> 16 & 0xC0, 14);
    if (S[L0_NV_PEND_SYSTICK]) CAND(S[L0_NV_SHPR20] >> 24 & 0xC0, 15);
    for (int irq = 0; irq < 32; irq++)
        if (p >> irq & 1) CAND(S[L0_NV_PRIO + irq], 16 + irq);
#undef CAND
    return best;
}

void l0_taken(l0_bus *b, int exc)
{
    if (exc == 14) S[L0_NV_PEND_SV] = 0;
    else if (exc == 15) S[L0_NV_PEND_SYSTICK] = 0;
    else S[L0_NV_PENDING] &= ~BIT(exc - 16);
}

void l0_returned(l0_bus *b, int exc)
{
    if (exc >= 16 && (S[L0_NV_LINES] >> (exc - 16) & 1)) S[L0_NV_PENDING] |= BIT(exc - 16);
}

/* ---- Exti, Syscfg -------------------------------------------------------------------------- */
static void exti_update(l0_bus *b)
{
    int64_t a = S[L0_EX_PR] & S[L0_EX_IMR];
    l0_set_line(b, IRQ_EXTI0_1, (a & 0x3) != 0);
    l0_set_line(b, IRQ_EXTI2_3, (a & 0xC) != 0);
    l0_set_line(b, IRQ_EXTI4_15, (a & 0xFFF0) != 0);
}

static uint32_t exti_read(l0_bus *b, uint32_t off)
{
    switch (off) {
    case 0x00: return (uint32_t)S[L0_EX_IMR];
    case 0x04: return (uint32_t)S[L0_EX_EMR];
    case 0x08: return (uint32_t)S[L0_EX_RTSR];
    case 0x0C: return (uint32_t)S[L0_EX_FTSR];
    case 0x14: return (uint32_t)S[L0_EX_PR];
    }
    return 0;
}

static void exti_write(l0_bus *b, uint32_t off, uint32_t v)
{
    switch (off) {
    case 0x00: S[L0_EX_IMR] = v; break;
    case 0x04: S[L0_EX_EMR] = v; break;
    case 0x08: S[L0_EX_RTSR] = v; break;
    case 0x0C: S[L0_EX_FTSR] = v; break;
    case 0x10: S[L0_EX_PR] |= v & S[L0_EX_IMR]; break;       /* SWIER */
    case 0x14: S[L0_EX_PR] &= ~(int64_t)v; break;            /* PR: write 1 to clear */
    }
    exti_update(b);
}

static void exti_edge(l0_bus *b, int letter, int pin, int level)
{
    uint32_t reg = reg_get(&b->page[P_SYSCFG], 0x08 + 4 * (uint32_t)(pin / 4), 0);
    if ((int)(reg >> 4 * (pin % 4) & 0xF) != letter) return;
    int64_t trig = level ? S[L0_EX_RTSR] : S[L0_EX_FTSR];
    if (trig >> pin & 1) {
        S[L0_EX_PR] |= BIT(pin);
        S[L0_WAKE] = 1;                                          /* also an event for WFE / stop mode */
        exti_update(b);
    }
}

/* ---- Gpio ---------------------------------------------------------------------------------- */
static inline uint32_t gpio_out(const int64_t *g)
{
    uint32_t out = 0;
    for (int p = 0; p < 16; p++)
        if ((g[G_MODER] >> 2 * p & 3) == 1) out |= 1u << p;
    return out;
}

uint32_t l0_idr(l0_bus *b, int port)
{
    const int64_t *g = &S[L0_GPIO + G_N * port];
    uint32_t out = 0, hi = 0;
    for (int p = 0; p < 16; p++) {
        if ((g[G_MODER] >> 2 * p & 3) == 1) out |= 1u << p;
        if ((g[G_PUPDR] >> 2 * p & 3) != 2) hi |= 1u << p;     /* floating inputs read high [G]; pull-down low */
    }
    uint32_t em = (uint32_t)g[G_EXTV], ev = (uint32_t)g[G_EXTL] & em;
    return (((uint32_t)g[G_ODR] & out) | (~out & ((ev & em) | (hi & ~em)))) & 0xFFFF;
}

static void gpio_changed(l0_bus *b, int port)
{
    int64_t *g = &S[L0_GPIO + G_N * port];
    if (b->dirty) *b->dirty = 1;                                 /* SubCpu._gpio_sync -> _touch */
    uint32_t now = l0_idr(b, port);
    uint32_t diff = now ^ (uint32_t)g[G_LAST];
    if (!diff) return;
    g[G_LAST] = now;
    for (int p = 0; p < 16; p++)
        if (diff >> p & 1)                                       /* (Bus.output_changed: no listeners in C) */
            exti_edge(b, PORT_LETTER[port], p, now >> p & 1);
}

static uint32_t gpio_read(l0_bus *b, int port, uint32_t off)
{
    const int64_t *g = &S[L0_GPIO + G_N * port];
    switch (off) {
    case 0x10: return l0_idr(b, port);
    case 0x00: return (uint32_t)g[G_MODER];
    case 0x04: return (uint32_t)g[G_OTYPER];
    case 0x08: return (uint32_t)g[G_OSPEEDR];
    case 0x0C: return (uint32_t)g[G_PUPDR];
    case 0x14: return (uint32_t)g[G_ODR];
    case 0x20: return (uint32_t)g[G_AFRL];
    case 0x24: return (uint32_t)g[G_AFRH];
    }
    return 0;
}

static void gpio_write(l0_bus *b, int port, uint32_t off, uint32_t v)
{
    int64_t *g = &S[L0_GPIO + G_N * port];
    switch (off) {
    case 0x00: g[G_MODER] = v; break;
    case 0x04: g[G_OTYPER] = v; break;
    case 0x08: g[G_OSPEEDR] = v; break;
    case 0x0C: g[G_PUPDR] = v; break;
    case 0x14: g[G_ODR] = v & 0xFFFF; break;
    case 0x18: g[G_ODR] = (g[G_ODR] | (v & 0xFFFF)) & ~(int64_t)(v >> 16); break;   /* BSRR */
    case 0x28: g[G_ODR] &= ~(int64_t)(v & 0xFFFF); break;                         /* BRR */
    case 0x20: g[G_AFRL] = v; break;
    case 0x24: g[G_AFRH] = v; break;
    }
    gpio_changed(b, port);
}

void l0_set_input(l0_bus *b, int port, int pin, int level)
{
    int64_t *g = &S[L0_GPIO + G_N * port];
    g[G_EXTP] |= BIT(pin);
    if (level < 0) {
        g[G_EXTV] &= ~BIT(pin);
        g[G_EXTL] &= ~BIT(pin);
    } else {
        g[G_EXTV] |= BIT(pin);
        g[G_EXTL] = (g[G_EXTL] & ~BIT(pin)) | ((int64_t)(level & 1) << pin);
    }
    gpio_changed(b, port);
}

/* ---- Dma ----------------------------------------------------------------------------------- */
static void dma_update(l0_bus *b)
{
    int w[8] = {0};
    for (int n = 1; n <= 7; n++) {
        int64_t c = S[L0_DMA_CH + D_N * (n - 1) + D_CCR], f = S[L0_DMA_ISR] >> 4 * (n - 1);
        w[n] = ((c >> 1 & 1) && (f >> 1 & 1)) || ((c >> 2 & 1) && (f >> 2 & 1)) || ((c >> 3 & 1) && (f >> 3 & 1));
    }
    l0_set_line(b, IRQ_DMA1_CH1, w[1]);
    l0_set_line(b, IRQ_DMA1_CH2_3, w[2] || w[3]);
    l0_set_line(b, IRQ_DMA1_CH4_7, w[4] || w[5] || w[6] || w[7]);
}

static uint32_t dma_read(l0_bus *b, uint32_t off)
{
    if (off == 0x00) return (uint32_t)S[L0_DMA_ISR];
    if (off == 0xA8) return (uint32_t)S[L0_DMA_CSELR];
    if (off < 8) return 0;
    uint32_t n = (off - 8) / 20 + 1, r = (off - 8) % 20;
    if (n >= 1 && n <= 7) return r < 16 ? (uint32_t)S[L0_DMA_CH + D_N * (n - 1) + r / 4] : 0;
    return 0;
}

static void dma_write(l0_bus *b, uint32_t off, uint32_t v)
{
    if (off == 0x04) {                                           /* IFCR */
        uint32_t m = v;
        for (int n = 0; n < 7; n++)
            if (v >> 4 * n & 1) m |= 0xFu << 4 * n;
        S[L0_DMA_ISR] &= ~(int64_t)m;
    } else if (off == 0xA8) {
        S[L0_DMA_CSELR] = v;
    } else if (off >= 8) {
        uint32_t n = (off - 8) / 20 + 1, r = (off - 8) % 20;
        if (n >= 1 && n <= 7 && r < 16) {
            int64_t *c = &S[L0_DMA_CH + D_N * (n - 1)];
            int key = (int)(r / 4);
            if (key == D_CCR && (v & 1) && !(c[D_CCR] & 1)) {
                c[D_N0] = c[D_CNDTR];                            /* the length at enabling (for CIRC) */
                c[D_DONE] = 0;
            }
            c[key] = v & (key == D_CNDTR ? 0xFFFFu : 0xFFFFFFFFu);
        }
    }
    dma_update(b);
}

int l0_dma_active(l0_bus *b, int n)
{
    const int64_t *c = &S[L0_DMA_CH + D_N * (n - 1)];
    return (c[D_CCR] & 1) && c[D_CNDTR] > 0;
}

static void dma_count(l0_bus *b, int n)
{
    int64_t *c = &S[L0_DMA_CH + D_N * (n - 1)];
    c[D_DONE] += 1;
    c[D_CNDTR] -= 1;
    int sh = 4 * (n - 1);
    if (c[D_CNDTR] == c[D_N0] / 2) S[L0_DMA_ISR] |= (int64_t)0x5 << sh;    /* HTIF + GIF */
    if (c[D_CNDTR] == 0) {
        S[L0_DMA_ISR] |= (int64_t)0x3 << sh;                                 /* TCIF + GIF */
        if (c[D_CCR] >> 5 & 1) { c[D_CNDTR] = c[D_N0]; c[D_DONE] = 0; }      /* CIRC */
    }
    dma_update(b);
}

static int dma_to_memory(l0_bus *b, int n, uint64_t value)
{
    int64_t *c = &S[L0_DMA_CH + D_N * (n - 1)];
    if (!l0_dma_active(b, n) || (c[D_CCR] >> 4 & 1)) return 0;
    uint32_t size = 1u << (c[D_CCR] >> 10 & 3);
    uint32_t addr = (uint32_t)(c[D_CMAR] + ((c[D_CCR] >> 7 & 1) ? c[D_DONE] * size : 0));
    uint8_t buf[8];
    for (uint32_t i = 0; i < size; i++) buf[i] = (uint8_t)(value >> 8 * i);
    if (b->dirty) *b->dirty = 1;                                 /* SubCpu._bus_mem_write -> _touch */
    if (b->mem_wr) b->mem_wr(b->mem_ctx, addr, buf, size);
    dma_count(b, n);
    return 1;
}

static int dma_from_memory(l0_bus *b, int n)
{
    int64_t *c = &S[L0_DMA_CH + D_N * (n - 1)];
    if (!l0_dma_active(b, n) || !(c[D_CCR] >> 4 & 1)) return -1;
    uint32_t addr = (uint32_t)(c[D_CMAR] + ((c[D_CCR] >> 7 & 1) ? c[D_DONE] : 0));
    uint8_t v = 0;
    if (b->mem_rd && b->mem_rd(b->mem_ctx, addr, &v, 1)) S[L0_ERR] |= 1;
    dma_count(b, n);
    return v;
}

/* ---- Spi ----------------------------------------------------------------------------------- */
static void spi_update(l0_bus *b)
{
    int64_t cr2 = S[L0_SPI_CR2];
    int ie = ((cr2 >> 6 & 1) && S[L0_SPI_RX] >= 0) || ((cr2 >> 7 & 1) && S[L0_SPI_TX] < 0)
             || ((cr2 >> 5 & 1) && S[L0_SPI_OVR]);
    l0_set_line(b, IRQ_SPI1, ie);
}

static uint32_t spi_read(l0_bus *b, uint32_t off)
{
    switch (off) {
    case 0x00: return (uint32_t)S[L0_SPI_CR1];
    case 0x04: return (uint32_t)S[L0_SPI_CR2];
    case 0x08: return (uint32_t)((S[L0_SPI_RX] >= 0) | (S[L0_SPI_TX] < 0) << 1 | S[L0_SPI_OVR] << 6);
    case 0x0C: {
        uint32_t v = S[L0_SPI_RX] >= 0 ? (uint32_t)S[L0_SPI_RX] : 0;
        S[L0_SPI_RX] = -1;
        S[L0_SPI_OVR] = 0;
        spi_update(b);
        return v;
    }
    }
    return 0;
}

static void spi_write(l0_bus *b, uint32_t off, uint32_t v)
{
    if (off == 0x00) S[L0_SPI_CR1] = v;
    else if (off == 0x04) S[L0_SPI_CR2] = v;
    else if (off == 0x0C) S[L0_SPI_TX] = v & 0xFF;
    spi_update(b);
}

int l0_spi_dma_ch(l0_bus *b, int tx)
{
    int64_t sel = S[L0_DMA_CSELR];
    if (!tx && (sel >> 4 & 0xF) == 1) return 2;
    if (tx && (sel >> 8 & 0xF) == 1) return 3;
    return 0;
}

int l0_spi_exchange(l0_bus *b, int mosi)
{
    int out = 0xFF, ch;
    if (S[L0_SPI_CR1] >> 6 & 1) {
        if (S[L0_SPI_TX] < 0 && (S[L0_SPI_CR2] >> 1 & 1) && (ch = l0_spi_dma_ch(b, 1))) {
            int v = dma_from_memory(b, ch);
            if (v >= 0) S[L0_SPI_TX] = v;
        }
        if (S[L0_SPI_TX] >= 0) {
            out = (int)S[L0_SPI_TX];
            S[L0_SPI_TX] = -1;
            S[L0_SPI_SENT]++;
        }
        /* receive */
        if ((S[L0_SPI_CR2] & 1) && (ch = l0_spi_dma_ch(b, 0)) && dma_to_memory(b, ch, (uint64_t)mosi)) {
        } else if (S[L0_SPI_RX] < 0) {
            S[L0_SPI_RX] = mosi;
        } else {
            S[L0_SPI_OVR] = 1;
        }
        /* TX DMA keeps the next byte ready */
        if (S[L0_SPI_TX] < 0 && (S[L0_SPI_CR2] >> 1 & 1) && (ch = l0_spi_dma_ch(b, 1))) {
            int v = dma_from_memory(b, ch);
            if (v >= 0) S[L0_SPI_TX] = v;
        }
    }
    spi_update(b);
    return out;
}

int l0_sub_ready_to_send(l0_bus *b)
{
    if (!(S[L0_SPI_CR1] >> 6 & 1)) return 0;
    if (S[L0_SPI_TX] >= 0) return 1;
    int ch = l0_spi_dma_ch(b, 1);
    return ch && (S[L0_SPI_CR2] >> 1 & 1) && l0_dma_active(b, ch);
}

/* ---- Adc ----------------------------------------------------------------------------------- */
static void adc_update(l0_bus *b)
{
    l0_set_line(b, IRQ_ADC, (S[L0_ADC_ISR] & reg_get(&b->page[P_ADC], 0x04, 0) & 0x9F) != 0);
}

static void adc_next(l0_bus *b)
{
    uint32_t cfgr1 = reg_get(&b->page[P_ADC], 0x0C, 0);
    static const int BITS[4] = { 12, 10, 8, 6 };
    int bits = BITS[cfgr1 >> 3 & 3];
    int dma = (cfgr1 & 1) && (S[L0_DMA_CSELR] & 0xF) == 0;
    while (S[L0_ADC_SEQN] > 0) {
        int c = (int)S[L0_ADC_SEQ];
        for (int i = 1; i < S[L0_ADC_SEQN]; i++) S[L0_ADC_SEQ + i - 1] = S[L0_ADC_SEQ + i];
        S[L0_ADC_SEQN]--;
        double v = (S[L0_ADC_VSET] >> c & 1) ? b->adc_val[c] : 0.5;
        double frac = v > 0.0 ? v : 0.0;                         /* min(1.0, max(0.0, v)) */
        if (frac > 1.0) frac = 1.0;
        S[L0_ADC_DR] = (int64_t)nearbyint(frac * (double)((1 << bits) - 1));   /* round(): halves to even */
        S[L0_ADC_ISR] |= 1 << 2 | 1 << 1;                        /* EOC, EOSMP */
        if (!S[L0_ADC_SEQN]) S[L0_ADC_ISR] |= 1 << 3;            /* EOS */
        if (dma && dma_to_memory(b, 1, (uint64_t)S[L0_ADC_DR])) {
            S[L0_ADC_ISR] &= ~(int64_t)(1 << 2);                 /* DMA read DR */
            continue;
        }
        break;                                                   /* the next one after DR is read */
    }
    adc_update(b);
}

static uint32_t adc_read(l0_bus *b, uint32_t off)
{
    if (off == 0x00) return (uint32_t)S[L0_ADC_ISR];
    if (off == 0x08) return reg_get(&b->page[P_ADC], 0x08, 0) & ~(1u << 2 | 1u << 31 | 1u << 1 | 1u << 4);
    if (off == 0x40) {
        S[L0_ADC_ISR] &= ~(int64_t)(1 << 2);
        uint32_t v = (uint32_t)S[L0_ADC_DR];
        adc_next(b);
        return v;
    }
    return reg_get(&b->page[P_ADC], off, 0);
}

static void adc_write(l0_bus *b, uint32_t off, uint32_t v)
{
    l0_page *r = &b->page[P_ADC];
    if (off == 0x00) S[L0_ADC_ISR] &= ~(int64_t)v;
    else reg_put(r, off, v);
    if (off == 0x08) {
        if (v >> 1 & 1) {                                        /* ADDIS: off at once (ADEN and ADDIS read 0) */
            reg_put(r, 0x08, v & ~3u);
            S[L0_ADC_ISR] &= ~(int64_t)1;
            S[L0_ADC_SEQN] = 0;
        } else if (v & 1) {
            S[L0_ADC_ISR] |= 1;                                  /* ADRDY */
        }
        if (v >> 31 & 1) S[L0_ADC_ISR] |= 1 << 11;               /* EOCAL */
        if (v >> 2 & 1) {                                        /* ADSTART */
            uint32_t chsel = reg_get(r, 0x28, 0);
            int down = reg_get(r, 0x0C, 0) >> 2 & 1;
            int n = 0;
            for (int k = 0; k < 19; k++) {
                int c = down ? 18 - k : k;
                if (chsel >> c & 1) S[L0_ADC_SEQ + n++] = c;
            }
            S[L0_ADC_SEQN] = n;
            adc_next(b);
        }
    }
    adc_update(b);
}

/* ---- Timer --------------------------------------------------------------------------------- */
static void tim_update(l0_bus *b, int i)
{
    l0_set_line(b, TIM_IRQ[i], (S[L0_TIM + T_N * i + T_SR] & reg_get(&b->page[P_TIM2 + i], 0x0C, 0) & 0x5F) != 0);
}

static uint32_t tim_read(l0_bus *b, int i, uint32_t off)
{
    if (off == 0x10) return (uint32_t)S[L0_TIM + T_N * i + T_SR];
    if (off == 0x24) return (uint32_t)S[L0_TIM + T_N * i + T_CNT];
    return reg_get(&b->page[P_TIM2 + i], off, 0);
}

static void tim_write(l0_bus *b, int i, uint32_t off, uint32_t v)
{
    int64_t *t = &S[L0_TIM + T_N * i];
    if (off == 0x10) t[T_SR] &= v;                               /* rc_w0 */
    else if (off == 0x24) t[T_CNT] = v & 0xFFFF;
    else if (off == 0x14 && (v & 1)) { t[T_CNT] = 0; t[T_FRAC] = 0; }   /* UG */
    else reg_put(&b->page[P_TIM2 + i], off, v);
    tim_update(b, i);
}

static inline int tim_on(l0_bus *b, int i) { return reg_get(&b->page[P_TIM2 + i], 0x00, 0) & 1; }
static inline int64_t tim_psc(l0_bus *b, int i) { return (int64_t)reg_get(&b->page[P_TIM2 + i], 0x28, 0) + 1; }
static inline int64_t tim_arr(l0_bus *b, int i)
{
    uint32_t a = reg_get(&b->page[P_TIM2 + i], 0x2C, 0xFFFF);
    return a ? a : 0xFFFF;
}

static void tim_advance(l0_bus *b, int i, int64_t cycles)
{
    if (!tim_on(b, i)) return;
    int64_t *t = &S[L0_TIM + T_N * i];
    int64_t psc = tim_psc(b, i), arr = tim_arr(b, i);
    t[T_FRAC] += cycles;
    int64_t ticks = t[T_FRAC] / psc;
    t[T_FRAC] %= psc;
    if (!ticks) return;
    int64_t period = arr + 1, total = t[T_CNT] + ticks;
    if (total >= period) {
        t[T_SR] |= 1;                                            /* UIF */
        t[T_CNT] = total % period;
        tim_update(b, i);
    } else {
        t[T_CNT] = total;
    }
}

static int64_t tim_cycles_to_update(l0_bus *b, int i)
{
    const int64_t *t = &S[L0_TIM + T_N * i];
    /* (up to 2^33 x 2^32: in 128 bits, kept below 2^62, past any run's length) */
    __int128 x = (__int128)(tim_arr(b, i) + 1 - t[T_CNT]) * tim_psc(b, i) - t[T_FRAC];
    if (x > ((__int128)1 << 62)) x = (__int128)1 << 62;
    return x > 1 ? (int64_t)x : 1;
}

/* ---- Rcc, Flash, Pwr, Usart, other --------------------------------------------------------- */
static uint32_t rcc_read(l0_bus *b, uint32_t off)
{
    uint32_t v = reg_get(&b->page[P_RCC], off, 0);
    if (off == 0x00) {                                           /* CR */
        static const int P[4][2] = { {0, 2}, {8, 9}, {16, 17}, {24, 25} };
        for (int k = 0; k < 4; k++)
            v = (v >> P[k][0] & 1) ? v | 1u << P[k][1] : v & ~(1u << P[k][1]);
        if (v >> 3 & 1) v |= 1u << 4;                            /* HSI16DIVF */
    } else if (off == 0x08) {                                    /* CRRCR: HSI48 */
        v = (v & 1) ? v | 2 : v & ~2u;
    } else if (off == 0x0C) {                                    /* CFGR: SWS = SW */
        v = (v & ~0xCu) | (v & 3) << 2;
    } else if (off == 0x50) {                                    /* CSR: LSI, LSE */
        v = (v & 1) ? v | 2 : v & ~2u;
        v = (v >> 8 & 1) ? v | 1u << 9 : v & ~(1u << 9);
    }
    return v;
}

static l0_entry *table_find(l0_entry *t, int64_t n, uint32_t addr)
{
    for (int64_t i = 0; i < n; i++)
        if (t[i].addr == addr) return &t[i];
    return NULL;
}

static void unknown_count(l0_bus *b, uint32_t addr)
{
    l0_entry *e = table_find(b->unknown, S[L0_UNKNOWN_N], addr);
    if (!e) {
        if (S[L0_UNKNOWN_N] >= L0_TABLE) { S[L0_ERR] |= 2; return; }
        e = &b->unknown[S[L0_UNKNOWN_N]++];
        e->addr = addr;
        e->value = 0;
    }
    e->value++;
}

static uint32_t other_read(l0_bus *b, uint32_t addr)
{
    l0_entry *e = table_find(b->other, S[L0_OTHER_N], addr);
    return e ? e->value : 0;
}

static void other_write(l0_bus *b, uint32_t addr, uint32_t v)
{
    l0_entry *e = table_find(b->other, S[L0_OTHER_N], addr);
    if (!e) {
        if (S[L0_OTHER_N] >= L0_TABLE) { S[L0_ERR] |= 2; return; }
        e = &b->other[S[L0_OTHER_N]++];
        e->addr = addr;
    }
    e->value = v;
}

/* ---- Bus ----------------------------------------------------------------------------------- */
enum { DEV_NONE, DEV_RCC, DEV_FLASH, DEV_PWR, DEV_SYSCFG, DEV_EXTI, DEV_DMA, DEV_SPI, DEV_ADC, DEV_USART,
       DEV_TIM, DEV_GPIO };

static int find(uint32_t addr, int *unit)
{
    *unit = 0;
    switch (addr & ~0x3FFu) {
    case 0x40021000: return DEV_RCC;
    case 0x40022000: return DEV_FLASH;
    case 0x40007000: return DEV_PWR;
    case 0x40010000: return DEV_SYSCFG;
    case 0x40010400: return DEV_EXTI;
    case 0x40020000: return DEV_DMA;
    case 0x40013000: return DEV_SPI;
    case 0x40012400: return DEV_ADC;
    case 0x40013800: return DEV_USART;
    case 0x40000000: *unit = 0; return DEV_TIM;
    case 0x40001000: *unit = 1; return DEV_TIM;
    case 0x40010800: *unit = 2; return DEV_TIM;
    case 0x40011400: *unit = 3; return DEV_TIM;
    case 0x50000000: *unit = 0; return DEV_GPIO;
    case 0x50000400: *unit = 1; return DEV_GPIO;
    case 0x50000800: *unit = 2; return DEV_GPIO;
    case 0x50000C00: *unit = 3; return DEV_GPIO;
    case 0x50001C00: *unit = 4; return DEV_GPIO;
    }
    return DEV_NONE;
}

static uint32_t dev_read(l0_bus *b, int dev, int unit, uint32_t off)
{
    switch (dev) {
    case DEV_RCC: return rcc_read(b, off);
    case DEV_FLASH: return off == 0x18 ? 1u << 3 : reg_get(&b->page[P_FLASH], off, 0);    /* SR READY */
    case DEV_PWR:                                                 /* CSR: VREFINT ready, voltage scaling done */
        return off == 0x04 ? (reg_get(&b->page[P_PWR], 0x04, 0) & 0x3) | 1u << 3 : reg_get(&b->page[P_PWR], off, 0);
    case DEV_SYSCFG: return reg_get(&b->page[P_SYSCFG], off, 0);
    case DEV_EXTI: return exti_read(b, off);
    case DEV_DMA: return dma_read(b, off);
    case DEV_SPI: return spi_read(b, off);
    case DEV_ADC: return adc_read(b, off);
    case DEV_USART: return off == 0x1C ? (1u << 7 | 1u << 6) : reg_get(&b->page[P_USART], off, 0);   /* TXE, TC */
    case DEV_TIM: return tim_read(b, unit, off);
    case DEV_GPIO: return gpio_read(b, unit, off);
    }
    return 0;
}

static void dev_write(l0_bus *b, int dev, int unit, uint32_t off, uint32_t v)
{
    switch (dev) {
    case DEV_RCC: reg_put(&b->page[P_RCC], off, v); return;
    case DEV_FLASH: reg_put(&b->page[P_FLASH], off, v); return;
    case DEV_PWR: reg_put(&b->page[P_PWR], off, v); return;
    case DEV_SYSCFG: reg_put(&b->page[P_SYSCFG], off, v); return;
    case DEV_EXTI: exti_write(b, off, v); return;
    case DEV_DMA: dma_write(b, off, v); return;
    case DEV_SPI: spi_write(b, off, v); return;
    case DEV_ADC: adc_write(b, off, v); return;
    case DEV_USART:
        if (off == 0x28) {
            uint8_t *p = l0_usart(b, (uint32_t)S[L0_USART_N] + 1);
            if (p) p[S[L0_USART_N]++] = (uint8_t)v;
            else S[L0_ERR] |= 4;
        } else {
            reg_put(&b->page[P_USART], off, v);
        }
        return;
    case DEV_TIM: tim_write(b, unit, off, v); return;
    case DEV_GPIO: gpio_write(b, unit, off, v); return;
    }
}

uint64_t l0_read(l0_bus *b, uint32_t addr, uint32_t size)
{
    uint64_t v;
    if (addr >= 0xE0000000u) {
        v = nvic_read(b, addr & ~3u);
    } else {
        int unit, dev = find(addr, &unit);
        if (dev == DEV_NONE) {
            unknown_count(b, addr);
            v = other_read(b, addr & ~3u);
        } else {
            v = dev_read(b, dev, unit, (addr & 0x3FF) & ~3u);
        }
    }
    v >>= 8 * (addr & 3);
    return size >= 8 ? v : v & ((1ull << (8 * size)) - 1);
}

void l0_write(l0_bus *b, uint32_t addr, uint32_t size, uint64_t value)
{
    if (size < 4) {                                              /* byte/halfword writes: merge into the word */
        uint32_t word = addr & ~3u;
        uint64_t old = addr < 0xE0000000u ? l0_read(b, word, 4) : nvic_read(b, word);
        uint32_t sh = 8 * (addr & 3);
        uint64_t mask = ((1ull << (8 * size)) - 1) << sh;
        value = (old & ~mask) | ((value << sh) & mask);
        addr = word;
    }
    if (addr >= 0xE0000000u) {
        nvic_write(b, addr, (uint32_t)value);
        return;
    }
    int unit, dev = find(addr, &unit);
    if (dev == DEV_NONE) {
        unknown_count(b, addr);
        other_write(b, addr, (uint32_t)value);
    } else {
        dev_write(b, dev, unit, addr & 0x3FF, (uint32_t)value);
    }
}

void l0_advance(l0_bus *b, int64_t cycles)
{
    S[L0_CYCLES] += cycles;
    if ((S[L0_ST_CSR] & 1) && S[L0_ST_RVR]) nvic_advance(b, cycles);
    for (int i = 0; i < 4; i++)
        if (tim_on(b, i)) tim_advance(b, i, cycles);
}

int64_t l0_next_event(l0_bus *b)
{
    int64_t best = cycles_to_systick(b);
    for (int i = 0; i < 4; i++)
        if (tim_on(b, i) && (reg_get(&b->page[P_TIM2 + i], 0x0C, 0) & 1)) {
            int64_t x = tim_cycles_to_update(b, i);
            if (x && (!best || x < best)) best = x;
        }
    return best;
}
