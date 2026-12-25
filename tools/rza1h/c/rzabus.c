/* C-2.2-1: see rzabus.h. Same behaviour as Bus.read / Bus.write / _get / _put
 * in tools/rza1h/machine.py. */
#include <stdlib.h>
#include <string.h>
#include "rzabus.h"

/* C-2.2-9 (measurement only): with -DRZA_PROF the time (TSC ticks) and the number of calls
 * into the Python hooks are counted (rza_prof[2*k] ticks, rza_prof[2*k+1] calls;
 * k: 0 rd, 1 wr, 2 srd, 3 swr, 4 peer, 5 end). Without the define the macros are plain calls. */
#ifdef RZA_PROF
#include <x86intrin.h>
uint64_t rza_prof[16];
RZA_EXPORT uint64_t *rza_prof_ptr(void) { return rza_prof; }
#define RZA_CB(k, call) ({ uint64_t _t = __rdtsc(); __typeof__(call) _v = (call);                            rza_prof[2 * (k)] += __rdtsc() - _t; rza_prof[2 * (k) + 1]++; _v; })
#define RZA_CBV(k, call) do { uint64_t _t = __rdtsc(); call;                               rza_prof[2 * (k)] += __rdtsc() - _t; rza_prof[2 * (k) + 1]++; } while (0)
#else
#define RZA_CB(k, call) (call)
#define RZA_CBV(k, call) do { call; } while (0)
#endif
#define PYC(b) ((b)->py_gen++, (b))     /* C-2.9: a call into Python through the bus b */

#define GIC_N 1024
#define GIC_ACTIVE_MAX 256
#define GIC_DIST 0xE8201000u
#define GIC_CPU 0xE8202000u
typedef struct { uint32_t base, size; uint8_t *mem; } win_t;
typedef struct { uint8_t *p; uint32_t n, cap; } cbuf;
typedef struct { cbuf tx, rx, paced; } rza_scif_t;
typedef struct { cbuf tx, rx; } rza_rspi_t;
#define NSCIF 8                     /* 3-2: SCIF channels kept (the IC-705 uses 0..4, the IC-7300 0..7) */
#define NRSPI 5

#define ACC_N 512
typedef struct { uint32_t addr, gen, size, slot; uint16_t gates; uint8_t sized; int32_t h0, h1; uint8_t *mem; } acc_t;

struct rza_bus {
    int nwin;
    win_t win[8];
    int last;                       /* window of the previous access */
    rza_hook_read_fn rd;
    rza_hook_write_fn wr;
    rza_sized_read_fn srd;
    rza_sized_write_fn swr;
    rza_notify_fn notify;
    uint32_t notify_lo, notify_hi;
    rza_hook_row *hr, *hw;
    int nhr, nhw;
    uint32_t *sr, *sw;
    int nsr, nsw;
    /* log */
    uint32_t log_limit, log_n, log_cap;
    rza_log_ent *log;
    /* seen: open addressing, key = addr << 8 | kind << 4 | size (0 = empty: a key is never 0
       because size is never 0) */
    uint64_t *skey, *scnt;
    uint32_t scap, sused;
    /* GIC */
    int64_t *ticks;
    int64_t ostm_start[2], ostm_sig[2];
    uint8_t ostm_run[2];
    uint8_t mt_run[3], mt_seen[3];
    int64_t mt_tcnt[3], mt_stamp[3], mt_due[3];
    int mt_due_valid, mt_pend_valid, mt_npend;
    uint32_t mt_pend[16];
    rza_scif_t scif[NSCIF];
    rza_rspi_t rspi[NRSPI];
    int64_t scal[NSCIF + NRSPI][8];
    int nscif;                                /* 3-2: channels the bus has (rza_scif_config) */
    uint32_t scif_rxi[NSCIF], scif_txi[NSCIF];  /* their RXI / TXI (0: none), Scif.RXI / TXI */
    rza_peer_fn peer_cb;
    rza_end_fn end_cb;
    int fifo_on;
    int ngate;
    int64_t g_gen;
    int64_t py_gen;                           /* C-2.9: calls into Python so far (see rza_py_gen_ptr) */
    uint32_t g_lo[16], g_hi[16];
    int gsplit, gcheck;                       /* C-2.2-14: the plan is split at the ungated entry (-1: no plan) */
    uint16_t p_in[12], p_out[12], p_pm[12];   /* C-2.2-15: ports */
    uint32_t p_pymask, p_pdmask;
    int p_check;
    int dm_check;                             /* C-2.9: DMAC CHCTRL in C (RZA_H_DMAC); 1: also Python, compared */
    uint64_t dm_n, dm_bad;
    int adc_on, adc_check;                    /* C-2.9: ADCSR in C (RZA_H_ADC): the channel values, set each run */
    uint16_t adc_v[8];
    uint64_t adc_n, adc_bad;
    rza_port_fn port_fn;
    rza_i2c_fn i2c_fn;
    int64_t i2c[16];                          /* see I2S_* */
    uint8_t i2c_rd[256], i2c_wr[256];         /* data bytes carried in lumps: see i2c_call */
    int i2c_rn, i2c_rk, i2c_wn, i2c_open, i2c_lumps;
    int npd;                                  /* C-2.2-15: Python pull-downs mirrored in C */
    uint8_t pd_port[16], pd_bit[16], pd_vb[16], pd_va[16];
    int64_t pd_at[16];
    int64_t pn[48];                           /* C-2.9 stage 4: peers.PanelLink (see PN_* / PF_*) */
    uint8_t pn_st[256];                       /* its `status` bytes */
    cbuf pn_fr;                               /* its `frames_in`, one after another (each ends at its 0xFE) */
    int gpre;                                 /* gates [0, gpre) run in C before part 1 (rza_gate_pre_run) */
    int64_t dv[24];                           /* C-2.13 stage 1: peers.DspVersionPeer (see DV_*) */
    uint8_t dv_frame[4], dv_out[4], dv_ver[6][4];
    cbuf dv_pend;                             /* its `pending` replies, 4 bytes each */
    cbuf dv_log;                              /* its `log`: every 4-byte frame, one after another */
    uint32_t gcmask;                          /* C-2.13: gates whose update() is in C (rza_gate_part) */
    int64_t hs[16];                           /* C-2.13 stage 2: peers.PanelHandshake (see HS_*) */
    int64_t gp[16];                           /* C-2.15 stage 1: machine.Rgpvg's FIFO (see GP_*) */
    cbuf gp_regs;                             /* its register writes not yet in Rgpvg.regs: (reg, value) uint32 pairs */
    uint8_t g_rdpure[16];                     /* C-2.13 stage 3: a read wakes the gate only in [g_rdlo, g_rdhi) */
    uint32_t g_rdlo[16], g_rdhi[16];
    uint8_t d_on[16], d_set[16], d_order[16];  /* C-2.3: continuous DMA streams (see rza_dma_update) */
    int d_norder, d_check, gsplit2;
    uint32_t d_base[16], d_srcmask;
    int64_t d_due[16], d_next;
    double d_rate;
    rza_dma_fn d_fn;
    void *d_uc;
    rza_mrd_fn d_mrd;
    rza_mwr_fn d_mwr;
    uint8_t *d_b, *d_log;
    uint32_t d_bcap, d_logn, d_logcap;
    uint8_t *t_ring[6];                       /* C-2.3: SSIF transmit frames not yet in ssif.sinks */
    uint32_t t_cap, t_head[6], t_n[6];
    uint64_t t_total[6];
    uint8_t t_touched[6], t_order[6];
    int t_norder;
    int nxg;                                  /* C-2.2-14: more address ranges of a gate */
    uint8_t xg_g[16];
    uint32_t xg_lo[16], xg_hi[16];
    int64_t g_due[16];
    uint8_t g_dirty[16];
    rza_ext_fn g_ext[16];                     /* a model in another library (rza_gate_set_ext) */
    void *g_ext_ctx[16];
    int g_ext_arg[16];
    uint8_t gflags[GIC_N];
    uint16_t gactive[GIC_ACTIVE_MAX];
    uint32_t nactive, gover;
    uint64_t gacks[GIC_N];
    rza_trace_ent *gtrace;
    uint32_t gtrace_n, gtrace_cap;
    /* (new fields at the end: the offsets of the fields above stay as they were) */
    int dm_fast, dm_pend;                     /* C-2.15 stage 2: CHCTRL writes that start / stop a transfer in C */
    uint64_t dm_fastn;
    cbuf dm_tr;                               /* its transfers not yet in Dmac.transfers: n, src, dst, count, data */
    int64_t sy[16];                           /* 4-3: the synchronous receive peer (sync_write) */
    cbuf sy_cmds;                             /* its words taken since Python last looked (uint32 each) */
    /* 2026-12-25: what an access to a register finds (its gates, hooks, place in the window and in `seen`), kept
     * per address so that it is not searched every time. map_gen moves when any of those tables change. */
    uint32_t map_gen;
    acc_t acc[2][ACC_N];                      /* reads, writes */
    int64_t ph[48];                           /* the Ethernet PHY behind PIR (phy_write) */
};

rza_bus *rza_create(int nwin, const uint32_t *base, const uint32_t *size)
{
    if (nwin < 1 || nwin > 8) return NULL;
    rza_bus *b = calloc(1, sizeof *b);
    if (!b) return NULL;
    b->nwin = nwin;
    b->map_gen = 1;
    {   /* 3-2: the IC-705's SCIF 0..4 (Scif.RXI / TXI of machine.py) until rza_scif_config says otherwise */
        static const uint32_t rxi[5] = {0, 0, 231, 235, 239}, txi[5] = {0, 0, 232, 236, 240};
        b->nscif = 5;
        for (int i = 0; i < 5; i++) { b->scif_rxi[i] = rxi[i]; b->scif_txi[i] = txi[i]; }
    }
    for (int i = 0; i < nwin; i++) {
        b->win[i].base = base[i];
        b->win[i].size = size[i];
        b->win[i].mem = calloc(size[i], 1);
        if (!b->win[i].mem) { b->nwin = i; rza_destroy(b); return NULL; }
    }
    b->scap = 1024;
    b->skey = calloc(b->scap, sizeof(uint64_t));
    b->scnt = calloc(b->scap, sizeof(uint64_t));
    if (!b->skey || !b->scnt) { rza_destroy(b); return NULL; }
    return b;
}

static void fifo_free(rza_bus *b);
void rza_destroy(rza_bus *b)
{
    if (!b) return;
    fifo_free(b);
    for (int i = 0; i < b->nwin; i++) free(b->win[i].mem);
    free(b->hr); free(b->hw); free(b->sr); free(b->sw);
    free(b->log); free(b->skey); free(b->scnt); free(b->gtrace);
    free(b->d_b); free(b->d_log); free(b->pn_fr.p); free(b->dv_pend.p); free(b->dv_log.p); free(b->gp_regs.p); free(b->dm_tr.p); free(b->sy_cmds.p);
    for (int i = 0; i < 6; i++) free(b->t_ring[i]);
    free(b);
}

uint8_t *rza_window_ptr(rza_bus *b, int i) { return b->win[i].mem; }

static inline uint8_t *loc(rza_bus *b, uint32_t addr, uint32_t size)
{
    win_t *w = &b->win[b->last];
    if (addr - w->base < w->size && w->size - (addr - w->base) >= size) return w->mem + (addr - w->base);
    for (int i = 0; i < b->nwin; i++) {
        w = &b->win[i];
        if (addr - w->base < w->size && w->size - (addr - w->base) >= size) {
            b->last = i;
            return w->mem + (addr - w->base);
        }
    }
    return NULL;
}

int rza_in_window(rza_bus *b, uint32_t addr) { return loc(b, addr, 1) != NULL; }

void rza_set_callbacks(rza_bus *b, rza_hook_read_fn rd, rza_hook_write_fn wr,
                       rza_sized_read_fn srd, rza_sized_write_fn swr, rza_notify_fn notify)
{
    b->rd = rd; b->wr = wr; b->srd = srd; b->swr = swr; b->notify = notify;
}

static void *dup_n(const void *p, size_t n, size_t sz)
{
    if (!n) return NULL;
    void *q = malloc(n * sz);
    if (q) memcpy(q, p, n * sz);
    return q;
}

int rza_set_hooks(rza_bus *b, const rza_hook_row *rd, int nrd, const rza_hook_row *wr, int nwr,
                  const uint32_t *srd, int nsrd, const uint32_t *swr, int nswr)
{
    b->map_gen++;
    free(b->hr); free(b->hw); free(b->sr); free(b->sw);
    b->hr = dup_n(rd, nrd, sizeof *rd); b->nhr = nrd;
    b->hw = dup_n(wr, nwr, sizeof *wr); b->nhw = nwr;
    b->sr = dup_n(srd, nsrd, sizeof *srd); b->nsr = nsrd;
    b->sw = dup_n(swr, nswr, sizeof *swr); b->nsw = nswr;
    return (nrd && !b->hr) || (nwr && !b->hw) || (nsrd && !b->sr) || (nswr && !b->sw);
}

void rza_set_notify_range(rza_bus *b, uint32_t lo, uint32_t hi) { b->notify_lo = lo; b->notify_hi = hi; }

uint64_t rza_get(rza_bus *b, uint32_t addr, uint32_t size)
{
    uint8_t *p = loc(b, addr, size);
    if (!p) return 0;
    uint64_t v = 0;
    for (uint32_t i = 0; i < size && i < 8; i++) v |= (uint64_t)p[i] << (8 * i);
    return v;
}

void rza_put(rza_bus *b, uint32_t addr, uint32_t size, uint64_t value)
{
    uint8_t *p = loc(b, addr, size);
    if (!p) return;
    for (uint32_t i = 0; i < size && i < 8; i++) p[i] = (uint8_t)(value >> (8 * i));
}

static int has_sized(const uint32_t *t, int n, uint32_t addr)
{
    int lo = 0, hi = n - 1;
    while (lo <= hi) {
        int m = (lo + hi) >> 1;
        if (t[m] == addr) return 1;
        if (t[m] < addr) lo = m + 1; else hi = m - 1;
    }
    return 0;
}

/* first row with addr >= key */
static int lower(const rza_hook_row *t, int n, uint32_t key)
{
    int lo = 0, hi = n;
    while (lo < hi) {
        int m = (lo + hi) >> 1;
        if (t[m].addr < key) lo = m + 1; else hi = m;
    }
    return lo;
}

static void seen_grow(rza_bus *b)
{
    uint32_t ncap = b->scap * 2;
    uint64_t *nk = calloc(ncap, sizeof(uint64_t)), *nc = calloc(ncap, sizeof(uint64_t));
    if (!nk || !nc) { free(nk); free(nc); return; }
    for (uint32_t i = 0; i < b->scap; i++) {
        if (!b->skey[i]) continue;
        uint32_t h = (uint32_t)((b->skey[i] * 0x9E3779B97F4A7C15ull) >> 40) & (ncap - 1);
        while (nk[h]) h = (h + 1) & (ncap - 1);
        nk[h] = b->skey[i]; nc[h] = b->scnt[i];
    }
    free(b->skey); free(b->scnt);
    b->skey = nk; b->scnt = nc; b->scap = ncap;
}

void rza_seen_add(rza_bus *b, int kind, uint32_t addr, uint32_t size, uint64_t n)
{
    uint64_t key = ((uint64_t)addr << 8) | ((uint64_t)kind << 4) | (size & 15);
    uint32_t h = (uint32_t)((key * 0x9E3779B97F4A7C15ull) >> 40) & (b->scap - 1);
    while (b->skey[h]) {
        if (b->skey[h] == key) { b->scnt[h] += n; return; }
        h = (h + 1) & (b->scap - 1);
    }
    b->skey[h] = key; b->scnt[h] = n;
    if (++b->sused * 2 > b->scap) seen_grow(b);
}

uint32_t rza_seen_count(rza_bus *b) { return b->sused; }

uint32_t rza_seen_export(rza_bus *b, uint64_t *key, uint64_t *cnt, uint32_t max)
{
    uint32_t k = 0;
    for (uint32_t i = 0; i < b->scap && k < max; i++)
        if (b->skey[i]) { key[k] = b->skey[i]; cnt[k] = b->scnt[i]; k++; }
    return k;
}

void rza_log_config(rza_bus *b, uint32_t limit, uint32_t already_logged)
{
    b->log_limit = limit;
    b->log_n = 0;
    /* entries already in the Python list count against the limit */
    b->log_cap = limit > already_logged ? limit - already_logged : 0;
    free(b->log);
    b->log = b->log_cap ? calloc(b->log_cap, sizeof(rza_log_ent)) : NULL;
}
uint32_t rza_log_count(rza_bus *b) { return b->log_n; }
const rza_log_ent *rza_log_ptr(rza_bus *b) { return b->log; }

/* ---- GIC: the same steps as class Gic in tools/rza1h/machine.py ---- */
#define G_EN 1
#define G_PEND 2

void rza_set_ticks_ptr(rza_bus *b, int64_t *ticks) { b->ticks = ticks; }

static int64_t now(rza_bus *b) { return b->ticks ? *b->ticks : 0; }

void rza_gic_trace_add(rza_bus *b, int64_t ticks, int ev, uint32_t id)
{
    if (b->gtrace_n == b->gtrace_cap) {
        uint32_t cap = b->gtrace_cap ? b->gtrace_cap * 2 : 4096;
        rza_trace_ent *p = realloc(b->gtrace, (size_t)cap * sizeof *p);
        if (!p) return;
        b->gtrace = p; b->gtrace_cap = cap;
    }
    rza_trace_ent *e = &b->gtrace[b->gtrace_n++];
    e->ticks = ticks; e->ev = (uint8_t)ev; e->id = (uint16_t)id;
}
void rza_gic_trace_clear(rza_bus *b) { b->gtrace_n = 0; }
void rza_seen_clear(rza_bus *b) { memset(b->skey, 0, b->scap * sizeof(uint64_t)); memset(b->scnt, 0, b->scap * sizeof(uint64_t)); b->sused = 0; }
uint32_t rza_gic_trace_count(rza_bus *b) { return b->gtrace_n; }
const rza_trace_ent *rza_gic_trace_ptr(rza_bus *b) { return b->gtrace; }

static uint32_t gprio(rza_bus *b, uint32_t irq) { return (uint32_t)rza_get(b, GIC_DIST + 0x400 + irq, 1); }

/* best ready id, or -1 (Gic._best); `any`: the first ready one will do (irq_line) */
static int gbest(rza_bus *b, int any)
{
    if (!((rza_get(b, GIC_DIST, 4) & 1) && (rza_get(b, GIC_CPU, 4) & 1))) return -1;
    uint32_t pmr = (uint32_t)rza_get(b, GIC_CPU + 4, 4) & 0xFF;
    uint32_t running = b->nactive ? gprio(b, b->gactive[b->nactive - 1]) : 0x100;
    int best = -1;
    uint32_t bp = 0;
    for (uint32_t i = 0; i < GIC_N; i++) {
        if ((i & 7) == 0) {                   /* C-2.15: 8 ids at a time while none is enabled and pending */
            uint64_t w;
            memcpy(&w, b->gflags + i, 8);
            if (!(w & (w >> 1) & 0x0101010101010101ull)) { i += 7; continue; }
        }
        if ((b->gflags[i] & (G_EN | G_PEND)) != (G_EN | G_PEND)) continue;
        uint32_t p = gprio(b, i);
        if (p < pmr && p < running) {
            if (any) return (int)i;
            if (best < 0 || p < bp) { best = (int)i; bp = p; }
        }
    }
    return best;
}

int rza_gic_waiting(rza_bus *b)
{
    if (!((rza_get(b, GIC_DIST, 4) & 1) && (rza_get(b, GIC_CPU, 4) & 1))) return 0;
    uint32_t pmr = (uint32_t)rza_get(b, GIC_CPU + 4, 4) & 0xFF;
    for (uint32_t i = 0; i < GIC_N; i++) {
        if ((i & 7) == 0) {                   /* C-2.15: as gbest */
            uint64_t w;
            memcpy(&w, b->gflags + i, 8);
            if (!(w & (w >> 1) & 0x0101010101010101ull)) { i += 7; continue; }
        }
        if ((b->gflags[i] & (G_EN | G_PEND)) != (G_EN | G_PEND)) continue;
        if (gprio(b, i) < pmr) return 1;
    }
    return 0;
}

void rza_gic_raise(rza_bus *b, uint32_t irq)
{
    if (irq >= GIC_N) return;
    if (!(b->gflags[irq] & G_PEND)) rza_gic_trace_add(b, b->ticks ? *b->ticks : 0, 0, irq);
    b->gflags[irq] |= G_PEND;
}
int rza_gic_irq_line(rza_bus *b) { return gbest(b, 1) >= 0; }
int rza_gic_is_active(rza_bus *b, uint32_t irq)
{
    for (uint32_t i = 0; i < b->nactive; i++) if (b->gactive[i] == irq) return 1;
    return 0;
}
int rza_gic_is_enabled(rza_bus *b, uint32_t irq) { return irq < GIC_N && (b->gflags[irq] & G_EN); }
uint32_t rza_gic_overflow(rza_bus *b) { return b->gover; }

void rza_gic_export(rza_bus *b, uint8_t *flags, uint16_t *active, uint32_t *nactive, uint64_t *acks)
{
    memcpy(flags, b->gflags, GIC_N);
    memcpy(active, b->gactive, sizeof b->gactive);
    *nactive = b->nactive;
    memcpy(acks, b->gacks, sizeof b->gacks);
}
void rza_gic_import(rza_bus *b, const uint8_t *flags, const uint16_t *active, uint32_t nactive, const uint64_t *acks)
{
    memcpy(b->gflags, flags, GIC_N);
    b->nactive = nactive > GIC_ACTIVE_MAX ? GIC_ACTIVE_MAX : nactive;
    memcpy(b->gactive, active, b->nactive * sizeof(uint16_t));
    memcpy(b->gacks, acks, sizeof b->gacks);
}

static uint64_t gbits(rza_bus *b, int which, uint32_t n)
{
    uint64_t v = 0;
    for (uint32_t k = 0; k < 32; k++) {
        uint32_t id = 32 * n + k;
        int on = 0;
        if (id < GIC_N) {
            if (which == 0) on = b->gflags[id] & G_EN;
            else if (which == 1) on = b->gflags[id] & G_PEND;
            else on = rza_gic_is_active(b, id);
        }
        if (on) v |= 1ull << k;
    }
    return v;
}

/* read handlers: arg = kind << 8 | n */
static uint64_t gic_read(rza_bus *b, uint32_t arg)
{
    uint32_t kind = arg >> 8, n = arg & 0xFF;
    switch (kind) {
    case 0: return gbits(b, 0, n);                 /* ICDISER / ICDICER */
    case 1: return gbits(b, 1, n);                 /* ICDISPR / ICDICPR */
    case 2: return gbits(b, 2, n);                 /* ICDABR */
    case 3: {                                      /* ICCIAR */
        int irq = gbest(b, 0);
        if (irq < 0) return 1023;
        b->gflags[irq] &= (uint8_t)~G_PEND;
        if (b->nactive < GIC_ACTIVE_MAX) b->gactive[b->nactive++] = (uint16_t)irq; else b->gover++;
        b->gacks[irq]++;
        rza_gic_trace_add(b, b->ticks ? *b->ticks : 0, 1, (uint32_t)irq);
        return (uint64_t)irq;
    }
    case 4: { int irq = gbest(b, 0); return irq > 0 ? (uint64_t)irq : 1023; }   /* ICCHPIR: _best() or SPURIOUS */
    case 5: return b->nactive ? gprio(b, b->gactive[b->nactive - 1]) : 0xFF;    /* ICCRPR */
    }
    return 0;
}

/* write handlers: arg = kind << 8 | n */
static void gic_write(rza_bus *b, uint32_t arg, uint64_t v)
{
    uint32_t kind = arg >> 8, n = arg & 0xFF;
    switch (kind) {
    case 0: case 1: case 2: case 3: {               /* set enabled, clear enabled, set pending, clear pending */
        uint8_t bit = kind < 2 ? G_EN : G_PEND;
        for (uint32_t k = 0; k < 32; k++) {
            uint32_t id = 32 * n + k;
            if (!(v >> k & 1) || id >= GIC_N) continue;
            if (kind & 1) b->gflags[id] &= (uint8_t)~bit; else b->gflags[id] |= bit;
        }
        break;
    }
    case 4: {                                       /* ICDSGIR */
        uint32_t filt = (uint32_t)(v >> 24) & 3;
        if (filt == 2 || (filt == 0 && (v & 0x10000)) || filt == 1) rza_gic_raise(b, (uint32_t)v & 0xF);
        break;
    }
    case 5: {                                       /* ICCEOIR */
        uint32_t irq = (uint32_t)v & 0x3FF;
        rza_gic_trace_add(b, b->ticks ? *b->ticks : 0, 2, irq);
        for (uint32_t i = 0; i < b->nactive; i++)
            if (b->gactive[i] == irq) {
                memmove(&b->gactive[i], &b->gactive[i + 1], (b->nactive - i - 1) * sizeof(uint16_t));
                b->nactive--;
                break;
            }
        break;
    }
    }
}

/* ---- OSTM (class Ostm) ---- */
static const uint32_t OSTM_BASE[2] = {0xFCFEC000u, 0xFCFEC400u};
static const uint32_t OSTM_IRQ[2] = {134, 135};

static int64_t fdiv(int64_t a, int64_t d)       /* Python's // for d > 0 */
{
    int64_t q = a / d;
    if ((a % d) != 0 && a < 0) q--;
    return q;
}
static int64_t fmod_(int64_t a, int64_t d)      /* Python's % for d > 0 */
{
    int64_t r = a % d;
    return r < 0 ? r + d : r;
}

static uint64_t ostm_read(rza_bus *b, uint32_t i, uint32_t op)
{
    uint32_t base = OSTM_BASE[i];
    if (op == 3) return b->ostm_run[i] ? 1 : 0;                  /* TE */
    if (!b->ostm_run[i]) return 0;                               /* CNT */
    if (b->ticks) *b->ticks += 1;                                /* READ_STEP */
    int64_t elapsed = now(b) - b->ostm_start[i];
    if (rza_get(b, base + 0x20, 1) & 2) return (uint64_t)elapsed & 0xFFFFFFFFull;
    int64_t cmp = (int64_t)rza_get(b, base, 4);
    if (!cmp) cmp = 1;
    return (uint64_t)(cmp - fmod_(elapsed, cmp + 1)) & 0xFFFFFFFFull;
}

static void ostm_write(rza_bus *b, uint32_t i, uint32_t op, uint64_t v)
{
    if (!(v & 1)) return;
    if (op == 1) { b->ostm_run[i] = 0; return; }                 /* TT */
    b->ostm_run[i] = 1;                                          /* TS */
    b->ostm_start[i] = now(b);
    b->ostm_sig[i] = 0;
    if (rza_get(b, OSTM_BASE[i] + 0x20, 1) & 1) rza_gic_raise(b, OSTM_IRQ[i]);
}

static void ostm_update(rza_bus *b, int i)
{
    if (!b->ostm_run[i] || (rza_get(b, OSTM_BASE[i] + 0x20, 1) & 2)) return;
    int64_t period = (int64_t)rza_get(b, OSTM_BASE[i], 4) + 1;
    int64_t periods = fdiv(now(b) - b->ostm_start[i], period);
    if (periods > b->ostm_sig[i]) {
        b->ostm_sig[i] = periods;
        rza_gic_raise(b, OSTM_IRQ[i]);
    }
}

static int64_t ostm_next(rza_bus *b, int i)
{
    if (!b->ostm_run[i] || (rza_get(b, OSTM_BASE[i] + 0x20, 1) & 2)) return -1;
    int64_t period = (int64_t)rza_get(b, OSTM_BASE[i], 4) + 1;
    return b->ostm_start[i] + (b->ostm_sig[i] + 1) * period;
}

/* ---- MTU2 (class Mtu2): channels 0, 3, 4 ---- */
typedef struct { uint32_t bit, tcr, tier, tsr, tcnt, tgr[4], irq0; } mt_ch;
static const mt_ch MT[3] = {
    {0, 0xFCFF0300u, 0xFCFF0304u, 0xFCFF0305u, 0xFCFF0306u, {0xFCFF0308u, 0xFCFF030Au, 0xFCFF030Cu, 0xFCFF030Eu}, 139},
    {6, 0xFCFF0200u, 0xFCFF0208u, 0xFCFF022Cu, 0xFCFF0210u, {0xFCFF0218u, 0xFCFF021Au, 0xFCFF0224u, 0xFCFF0226u}, 154},
    {7, 0xFCFF0201u, 0xFCFF0209u, 0xFCFF022Du, 0xFCFF0212u, {0xFCFF021Cu, 0xFCFF021Eu, 0xFCFF0228u, 0xFCFF022Au}, 159}};
static const uint32_t MT_EXTRA[2] = {0xFCFF0320u, 0xFCFF0322u};     /* TGRE_0, TGRF_0: flag bits 0, 1 */
#define MT_TSR2 0xFCFF0325u
#define MT_TIER2 0xFCFF0324u
#define MT_EXTRA_IRQ 144
static const int64_t PRESCALE[6] = {1, 4, 16, 64, 256, 1024};

static int64_t mt_prescale(rza_bus *b, int ch)
{
    uint32_t t = (uint32_t)rza_get(b, MT[ch].tcr, 1) & 7;
    return PRESCALE[t > 5 ? 5 : t];
}
static int64_t mt_modulus(rza_bus *b, int ch)
{
    uint32_t t = (uint32_t)rza_get(b, MT[ch].tcr, 1);
    return ((t >> 5) & 7) == 1 ? (int64_t)rza_get(b, MT[ch].tgr[0], 2) + 1 : 0x10000;
}
static int64_t mt_dist(int64_t top, int64_t cur, int64_t modulus)    /* (top - cur) % modulus or modulus */
{
    int64_t d = fmod_(top - cur, modulus);
    return d ? d : modulus;
}

static int64_t mt_sync(rza_bus *b, int ch)
{
    const mt_ch *c = &MT[ch];
    if (!b->mt_run[ch]) return (int64_t)rza_get(b, c->tcnt, 2);
    int64_t prescale = mt_prescale(b, ch);
    int64_t steps = fdiv(now(b) - b->mt_stamp[ch], prescale);
    if (steps <= 0) return b->mt_tcnt[ch];
    b->mt_stamp[ch] += steps * prescale;
    int64_t modulus = mt_modulus(b, ch);
    int64_t cur = fmod_(b->mt_tcnt[ch], modulus);
    uint64_t flags = rza_get(b, c->tsr, 1);
    for (int i = 0; i < 4; i++) {
        int64_t top = (int64_t)rza_get(b, c->tgr[i], 2);
        if (top >= modulus) continue;
        if (steps >= mt_dist(top, cur, modulus)) flags |= 1u << i;
    }
    rza_put(b, c->tsr, 1, flags);
    b->mt_pend_valid = 0;
    if (ch == 0) {
        uint64_t f2 = rza_get(b, MT_TSR2, 1);
        for (int k = 0; k < 2; k++) {
            int64_t top = (int64_t)rza_get(b, MT_EXTRA[k], 2);
            if (top < modulus && steps >= mt_dist(top, cur, modulus)) f2 |= 1u << k;
        }
        rza_put(b, MT_TSR2, 1, f2);
    }
    b->mt_tcnt[ch] = fmod_(cur + steps, modulus);
    rza_put(b, c->tcnt, 2, (uint64_t)b->mt_tcnt[ch]);
    return b->mt_tcnt[ch];
}

static int64_t mt_next_match(rza_bus *b, int ch)
{
    int64_t prescale = mt_prescale(b, ch), modulus = mt_modulus(b, ch);
    int64_t cur = fmod_(b->mt_tcnt[ch], modulus), best = INT64_MAX;
    for (int i = 0; i < 6; i++) {
        if (i >= 4 && ch != 0) break;
        uint32_t reg = i < 4 ? MT[ch].tgr[i] : MT_EXTRA[i - 4];
        int64_t top = (int64_t)rza_get(b, reg, 2);
        if (top < modulus) { int64_t d = mt_dist(top, cur, modulus); if (d < best) best = d; }
    }
    if (best == INT64_MAX) best = modulus;
    return b->mt_stamp[ch] + best * prescale;
}

static int64_t mtu2_next(rza_bus *b)
{
    int64_t best = -1;
    for (int ch = 0; ch < 3; ch++) {
        if (!b->mt_run[ch]) continue;
        int64_t prescale = mt_prescale(b, ch), modulus = mt_modulus(b, ch);
        int64_t cur = fmod_(b->mt_tcnt[ch], modulus);
        uint64_t tier = rza_get(b, MT[ch].tier, 1), tier2 = rza_get(b, MT_TIER2, 1);
        for (int i = 0; i < 6; i++) {
            if (i >= 4 && ch != 0) break;
            uint32_t reg = i < 4 ? MT[ch].tgr[i] : MT_EXTRA[i - 4];
            int en = i < 4 ? (int)(tier >> i & 1) : (int)(tier2 >> (i - 4) & 1);
            int64_t top = (int64_t)rza_get(b, reg, 2);
            if (!en || top >= modulus) continue;
            int64_t t = b->mt_stamp[ch] + mt_dist(top, cur, modulus) * prescale;
            if (best < 0 || t < best) best = t;
        }
    }
    return best;
}

static void mtu2_update(rza_bus *b)
{
    if (!b->mt_due_valid) {
        b->mt_due_valid = 1;
        for (int ch = 0; ch < 3; ch++) b->mt_due[ch] = 0;      /* due.get(ch, 0) */
        b->mt_pend_valid = 0;
    }
    for (int ch = 0; ch < 3; ch++) {
        if (!b->mt_run[ch]) continue;
        if (now(b) >= b->mt_due[ch]) {
            mt_sync(b, ch);
            b->mt_due[ch] = mt_next_match(b, ch);
        }
    }
    if (!b->mt_pend_valid) {
        int n = 0;
        uint32_t p2 = (uint32_t)(rza_get(b, MT_TSR2, 1) & rza_get(b, MT_TIER2, 1)) & 3;
        for (int i = 0; i < 2; i++) if (p2 >> i & 1) b->mt_pend[n++] = MT_EXTRA_IRQ + i;
        for (int ch = 0; ch < 3; ch++) {
            uint32_t p = (uint32_t)(rza_get(b, MT[ch].tsr, 1) & rza_get(b, MT[ch].tier, 1)) & 0x0F;
            for (int i = 0; i < 4; i++) if (p >> i & 1) b->mt_pend[n++] = MT[ch].irq0 + i;
        }
        b->mt_npend = n;
        b->mt_pend_valid = 1;
    }
    for (int i = 0; i < b->mt_npend; i++)
        if (!rza_gic_is_active(b, b->mt_pend[i])) rza_gic_raise(b, b->mt_pend[i]);
}

static uint64_t mtu2_read(rza_bus *b, uint32_t ch) { return (uint64_t)mt_sync(b, (int)ch); }   /* TCNT */

static void mtu2_tstr(rza_bus *b, uint64_t v)
{
    for (int ch = 0; ch < 3; ch++) {
        int on = (int)(v >> MT[ch].bit & 1);
        if (on && !b->mt_run[ch]) {
            b->mt_run[ch] = 1;
            b->mt_seen[ch] = 1;
            b->mt_tcnt[ch] = (int64_t)rza_get(b, MT[ch].tcnt, 2);
            b->mt_stamp[ch] = now(b);
        } else if (!on && b->mt_run[ch]) {
            mt_sync(b, ch);
            b->mt_run[ch] = 0;
        }
    }
}

int64_t rza_now(rza_bus *b) { return now(b); }

void rza_advance(rza_bus *b, int64_t ticks)
{
    if (b->ticks) *b->ticks += ticks;
    ostm_update(b, 0);
    ostm_update(b, 1);
    mtu2_update(b);
}

int64_t rza_next_event(rza_bus *b)
{
    int64_t best = ostm_next(b, 0), t = ostm_next(b, 1);
    if (t >= 0 && (best < 0 || t < best)) best = t;
    t = mtu2_next(b);
    if (t >= 0 && (best < 0 || t < best)) best = t;
    t = b->d_norder ? b->d_next : -1;                    /* C-2.3: the DMA streams */
    if (t >= 0 && (best < 0 || t < best)) best = t;
    return best;
}

void rza_ostm_export(rza_bus *b, int i, int64_t *out) { out[0] = b->ostm_run[i]; out[1] = b->ostm_start[i]; out[2] = b->ostm_sig[i]; }
void rza_ostm_import(rza_bus *b, int i, const int64_t *in) { b->ostm_run[i] = (uint8_t)in[0]; b->ostm_start[i] = in[1]; b->ostm_sig[i] = in[2]; }

void rza_mtu2_export(rza_bus *b, int64_t *out)
{
    out[0] = b->mt_run[0] | b->mt_run[1] << 1 | b->mt_run[2] << 2;
    for (int i = 0; i < 3; i++) { out[1 + i] = b->mt_tcnt[i]; out[4 + i] = b->mt_stamp[i]; out[8 + i] = b->mt_due[i]; }
    out[7] = b->mt_due_valid;
    out[11] = b->mt_pend_valid;
    out[12] = b->mt_npend;
    out[27] = b->mt_seen[0] | b->mt_seen[1] << 1 | b->mt_seen[2] << 2;
    for (int i = 0; i < 14; i++) out[13 + i] = i < b->mt_npend ? b->mt_pend[i] : 0;
}
void rza_mtu2_import(rza_bus *b, const int64_t *in)
{
    for (int i = 0; i < 3; i++) {
        b->mt_run[i] = (uint8_t)(in[0] >> i & 1);
        b->mt_tcnt[i] = in[1 + i]; b->mt_stamp[i] = in[4 + i]; b->mt_due[i] = in[8 + i];
    }
    for (int i = 0; i < 3; i++) b->mt_seen[i] = (uint8_t)(in[27] >> i & 1);
    b->mt_due_valid = (int)in[7];
    b->mt_pend_valid = (int)in[11];
    b->mt_npend = (int)in[12] > 14 ? 14 : (int)in[12];
    for (int i = 0; i < b->mt_npend; i++) b->mt_pend[i] = (uint32_t)in[13 + i];
}


/* ---- SCIF / RSPI FIFOs (C-2.2-4) ---------------------------------------------------------
 * scal[dev][k], dev 0..NSCIF-1 = SCIF, NSCIF.. = RSPI (3-2: 8 SCIF; was 0..4 and 5..9). SCIF: 0 tx_ready_at, 1 tx_ready_at is set (an
 * instance attribute in Python), 2 rx_next_at, 3 rx_next_at is set, 4 rx_paced exists.
 * RSPI: 0 ready_at, 1 idle_poll_ticks, 2 idle_poll_ticks is set, 3 fill, 4 has peer, 5 has
 * select_end, 6 MIN_FRAME_TICKS. */
#define SCIF_BASE(i) (0xE8007000u + 0x800u * (i))
#define RSPI_BASE(j) (0xE800C800u + 0x800u * (j))
static const int RSPI_TRIG[8] = {1, 2, 4, 8, 16, 24, 32, 32};

static uint8_t *buf_room(cbuf *c, uint32_t add)
{
    if (c->n + add > c->cap) {
        uint32_t cap = c->cap ? c->cap : 64;
        while (cap < c->n + add) cap *= 2;
        uint8_t *p = realloc(c->p, cap);
        if (!p) return NULL;
        c->p = p; c->cap = cap;
    }
    return c->p + c->n;
}
static void buf_push(cbuf *c, uint8_t v) { uint8_t *p = buf_room(c, 1); if (p) { *p = v; c->n++; } }
static uint8_t buf_pop0(cbuf *c) { uint8_t v = c->p[0]; memmove(c->p, c->p + 1, --c->n); return v; }
static cbuf *buf_of(rza_bus *b, int id)
{
    if (id < 3 * NSCIF) { rza_scif_t *s = &b->scif[id / 3]; return id % 3 == 0 ? &s->tx : id % 3 == 1 ? &s->rx : &s->paced; }
    int j = (id - 3 * NSCIF) / 2;
    return (id - 3 * NSCIF) % 2 == 0 ? &b->rspi[j].tx : &b->rspi[j].rx;
}
void rza_fifo_set_callbacks(rza_bus *b, rza_peer_fn peer, rza_end_fn end) { b->peer_cb = peer; b->end_cb = end; }
void rza_fifo_enable(rza_bus *b, int on) { b->fifo_on = on; }
int rza_scif_config(rza_bus *b, int n, const uint32_t *rxi, const uint32_t *txi)
{
    if (n < 0 || n > NSCIF) return -1;
    b->nscif = n;
    for (int i = 0; i < NSCIF; i++) { b->scif_rxi[i] = i < n ? rxi[i] : 0; b->scif_txi[i] = i < n ? txi[i] : 0; }
    return 0;
}
int64_t *rza_scal_ptr(rza_bus *b) { return &b->scal[0][0]; }
uint32_t rza_buf_len(rza_bus *b, int id) { return buf_of(b, id)->n; }
const uint8_t *rza_buf_ptr(rza_bus *b, int id) { return buf_of(b, id)->p; }
int rza_buf_append(rza_bus *b, int id, const uint8_t *p, uint32_t n)
{
    cbuf *c = buf_of(b, id);
    uint8_t *d = buf_room(c, n);
    if (!d) return -1;
    memcpy(d, p, n); c->n += n;
    return 0;
}
void rza_buf_del(rza_bus *b, int id, uint32_t start, uint32_t end)
{
    cbuf *c = buf_of(b, id);
    if (end > c->n) end = c->n;
    if (start >= end) return;
    memmove(c->p + start, c->p + end, c->n - end);
    c->n -= end - start;
}
void rza_buf_clear(rza_bus *b, int id) { buf_of(b, id)->n = 0; }
static void fifo_free(rza_bus *b)
{
    for (int i = 0; i < NSCIF; i++) { free(b->scif[i].tx.p); free(b->scif[i].rx.p); free(b->scif[i].paced.p); }
    for (int j = 0; j < NRSPI; j++) { free(b->rspi[j].tx.p); free(b->rspi[j].rx.p); }
}

void rza_scif_update(rza_bus *b, int i)
{
    rza_scif_t *s = &b->scif[i];
    int64_t *sc = b->scal[i];
    int64_t t = now(b);
    sc[4] = 1;                                          /* rx_paced = setdefault(...) */
    if (s->paced.n && !s->rx.n && t >= sc[2]) {
        buf_push(&s->rx, buf_pop0(&s->paced));
        sc[2] = t + 2800; sc[3] = 1;
    }
    uint64_t scr = rza_get(b, SCIF_BASE(i) + 0x08, 2);
    uint32_t irq = b->scif_rxi[i];
    if (irq && s->rx.n && (scr & 0x40) && !rza_gic_is_active(b, irq)) rza_gic_raise(b, irq);
    irq = b->scif_txi[i];
    if (irq && (scr & 0x80) && t >= sc[0] && !rza_gic_is_active(b, irq)) rza_gic_raise(b, irq);
}
static int rspi_full(rza_bus *b, int j)
{
    return now(b) >= b->scal[NSCIF + j][0] &&
           (int)b->rspi[j].rx.n >= RSPI_TRIG[rza_get(b, RSPI_BASE(j) + 0x20, 1) & 7];
}
void rza_rspi_update(rza_bus *b, int j)
{
    uint64_t spcr = rza_get(b, RSPI_BASE(j), 1);
    if (!(spcr & 0x40)) return;
    if ((spcr & 0x80) && rspi_full(b, j)) rza_gic_raise(b, 271 + 3 * j);
    if (spcr & 0x20) rza_gic_raise(b, 272 + 3 * j);
}
void rza_fifo_update(rza_bus *b)
{
    for (int i = 0; i < b->nscif; i++) rza_scif_update(b, i);
    for (int j = 0; j < NRSPI; j++) rza_rspi_update(b, j);
}

static uint64_t scif_read(rza_bus *b, uint32_t i, uint32_t op)
{
    rza_scif_t *s = &b->scif[i];
    switch (op) {
    case 1: return (now(b) >= b->scal[i][0] ? 0x60 : 0) | (s->rx.n ? 0x03 : 0);          /* SCFSR */
    case 2: return s->rx.n ? buf_pop0(&s->rx) : 0;                                      /* SCFRDR */
    default: return s->rx.n < 16 ? s->rx.n : 16;                                        /* SCFDR */
    }
}
static void scif_write(rza_bus *b, uint32_t i, uint64_t v)                                /* SCFTDR */
{
    buf_push(&b->scif[i].tx, (uint8_t)v);
    if (b->scif_txi[i]) { b->scal[i][0] = now(b) + 800; b->scal[i][1] = 1; }     /* `n in TXI` */
}
static uint64_t rspi_read(rza_bus *b, uint32_t j, uint32_t op)
{
    if (op == 0) return (rspi_full(b, j) ? 0x80 : 0) | 0x60;                            /* SPSR */
    return b->rspi[j].rx.n & 0x3F;                                                      /* SPBFDR */
}
static void rspi_write(rza_bus *b, uint32_t j, uint32_t op, uint64_t v)
{
    if (op == 0) {                                                                      /* SPCR */
        if (!(v & 0x40) && b->scal[NSCIF + j][5] && b->end_cb) RZA_CBV(5, PYC(b)->end_cb((int)j));
    } else if (v & 0x40) b->rspi[j].rx.n = 0;                                           /* SPBFCR: RXRST */
}
static int dsp_byte(rza_bus *b, uint8_t x);
static int rspi_spdr(uint32_t addr)
{
    if (addr < 0xE800C804u) return -1;
    uint32_t d = addr - 0xE800C804u;
    return (d % 0x800u == 0 && d / 0x800u < NRSPI) ? (int)(d / 0x800u) : -1;
}
static uint64_t spdr_read(rza_bus *b, int j, uint32_t size)
{
    uint64_t v = 0;
    for (uint32_t k = 0; k < size; k++) v = (v << 8) | (b->rspi[j].rx.n ? buf_pop0(&b->rspi[j].rx) : 0);
    return v;
}
static void spdr_write(rza_bus *b, int j, uint64_t v, uint32_t size)
{
    int64_t *sc = b->scal[NSCIF + j];
    int64_t t = now(b);
    int64_t per = 8 * (int64_t)size * (int64_t)((rza_get(b, RSPI_BASE(j) + 0x0A, 1) + 1) << ((rza_get(b, RSPI_BASE(j) + 0x10, 2) >> 2) & 3));
    if (per < sc[6]) per = sc[6];                      /* sc[6]: MIN_FRAME_TICKS (Rspi class) */
    sc[0] = (sc[0] > t ? sc[0] : t) + per;
    for (int i = (int)size - 1; i >= 0; i--) {
        uint8_t x = (uint8_t)(v >> (8 * i));
        buf_push(&b->rspi[j].tx, x);
        int r = (b->dv[0] && j == b->dv[1]) ? dsp_byte(b, x)                 /* C-2.13: DspVersionPeer.byte */
              : (sc[4] && b->peer_cb) ? RZA_CB(4, PYC(b)->peer_cb(j, x)) : (int)sc[3];
        buf_push(&b->rspi[j].rx, (uint8_t)r);
    }
    if (sc[1] && size == 1 && (v & 0xFF) == 0xFF && b->rspi[j].rx.p[b->rspi[j].rx.n - 1] == 0xFF)
        sc[0] += sc[1];
}

/* ---- C-2.2-15: ports 0..11 (machine.Ports) and the bit-banged I2C slave on a port
 * (peers.I2cBitBangPeer). Pn 0xFCFE3000+4n, PSRn +0x100, PMn +0x300, PMSRn +0x800, PPRn +0x200.
 * A write updates out/pm (and the P / PM register for PSR / PMSR) as Ports._set_out/_psr/_set_pm/_pmsr;
 * then, if Python has out_writes or listeners for the port (p_pymask), Python is called (it runs them in
 * order, the C I2C peer among them); otherwise the C I2C peer runs if it is on that port. A read of PPRn
 * is computed in C unless the port has a Python pull-down or a wire (p_pdmask): then Ports.level(n). */
#define PORT_P 0xFCFE3000u
#define PORT_PM 0xFCFE3300u
enum { I2C_IDLE, I2C_ADDR, I2C_WRITE, I2C_READ, I2C_ACK_OUT, I2C_ACK_IN, I2C_READ_NEXT, I2C_IDLE_READ };
enum { I2S_ON, I2S_PORT, I2S_SCL_BIT, I2S_SDA_BIT, I2S_DRIVE, I2S_SCL, I2S_SDA, I2S_PHASE, I2S_BITS, I2S_NBITS,
       I2S_OUT, I2S_NEXT, I2S_PHASE_SET, I2S_NEXT_SET };   /* *_SET: assigned since the attach (see rzabus.py) */

static inline int port_driven(rza_bus *b, int n, int bit)
{
    if ((b->p_pm[n] >> bit) & 1) return 1;
    return (b->p_out[n] >> bit) & 1;
}

/* The target's data bytes go to and from Python in lumps, not one call a byte (a settings save reads the
 * EEPROM without a pause: 110,000 bytes a second). Read: op 4 fills i2c_rd with the bytes that would come next
 * and moves nothing, op 6 says how many of them were taken. Written: they wait in i2c_wr, op 5 hands them on.
 * rza_i2c_flush does both, before any other operation, at the end of a run, and whenever Python's side is used
 * (peers.I2cTargets.before). A target that answered its address takes every byte. */
void rza_i2c_flush(rza_bus *b)
{
    int w = b->i2c_wn, r = b->i2c_rk;
    b->i2c_wn = b->i2c_rk = b->i2c_rn = 0;
    if (w) PYC(b)->i2c_fn(5, w);
    if (r) PYC(b)->i2c_fn(6, r);
}

uint8_t *rza_i2c_lumps(rza_bus *b, int which, int on)
{
    b->i2c_lumps = on;
    return which ? b->i2c_wr : b->i2c_rd;
}

static int64_t i2c_call(rza_bus *b, int op, int byte)
{
    int64_t r;
    if (!b->i2c_fn) return 0;
    if (b->i2c_lumps && b->i2c_open) {
        if (op == 2) {
            if (b->i2c_rk == b->i2c_rn) {
                rza_i2c_flush(b);
                b->i2c_rn = (int)PYC(b)->i2c_fn(4, (int)sizeof b->i2c_rd);
                if (b->i2c_rn <= 0) { b->i2c_rn = 0; return PYC(b)->i2c_fn(2, 0); }
            }
            return b->i2c_rd[b->i2c_rk++];
        }
        if (op == 1) {
            if (b->i2c_wn == (int)sizeof b->i2c_wr) rza_i2c_flush(b);
            b->i2c_wr[b->i2c_wn++] = (uint8_t)byte;
            return 1;
        }
    }
    rza_i2c_flush(b);
    r = PYC(b)->i2c_fn(op, byte);
    b->i2c_open = op == 0 && r != 0;
    return r;
}

static void i2c_drive_bit(int64_t *s)
{
    s[I2S_DRIVE] = (s[I2S_OUT] >> (7 - s[I2S_NBITS])) & 1;
    s[I2S_NBITS]++;
}

static void i2c_load(rza_bus *b, int64_t *s)
{
    s[I2S_OUT] = i2c_call(b, 2, 0);
    s[I2S_NBITS] = 0;
}

/* I2cBitBangPeer._changed for its port */
void rza_i2c_changed(rza_bus *b)
{
    int64_t *s = b->i2c;
    int n = (int)s[I2S_PORT];
    int scl = port_driven(b, n, (int)s[I2S_SCL_BIT]);
    int sda = port_driven(b, n, (int)s[I2S_SDA_BIT]) & (int)s[I2S_DRIVE];
    if (scl && s[I2S_SCL] && s[I2S_SDA] && !sda) {                    /* START / repeated START */
        i2c_call(b, 3, 0);
        s[I2S_PHASE_SET] = 1; s[I2S_PHASE] = I2C_ADDR; s[I2S_BITS] = 0; s[I2S_NBITS] = 0; s[I2S_DRIVE] = 1;
    } else if (scl && s[I2S_SCL] && !s[I2S_SDA] && sda) {             /* STOP */
        i2c_call(b, 3, 0);
        s[I2S_PHASE_SET] = 1; s[I2S_PHASE] = I2C_IDLE; s[I2S_DRIVE] = 1;
    } else if (scl && !s[I2S_SCL]) {                                  /* SCL rising: sample */
        if (s[I2S_PHASE] == I2C_ADDR || s[I2S_PHASE] == I2C_WRITE) {
            s[I2S_BITS] = (s[I2S_BITS] << 1) | sda;
            s[I2S_NBITS]++;
        } else if (s[I2S_PHASE] == I2C_ACK_IN) {
            s[I2S_PHASE_SET] = 1; s[I2S_PHASE] = sda == 0 ? I2C_READ_NEXT : I2C_IDLE_READ;
        }
    } else if (!scl && s[I2S_SCL]) {                                  /* SCL falling: drive */
        int64_t ph = s[I2S_PHASE];
        if ((ph == I2C_ADDR || ph == I2C_WRITE) && s[I2S_NBITS] == 8) {
            int byte = (int)s[I2S_BITS];
            int64_t ok;
            s[I2S_NBITS] = 0; s[I2S_BITS] = 0;
            if (ph == I2C_ADDR) {
                ok = i2c_call(b, 0, byte);
                s[I2S_NEXT_SET] = 1; s[I2S_NEXT] = (byte & 1) ? I2C_READ : I2C_WRITE;
            } else {
                ok = i2c_call(b, 1, byte);
                s[I2S_NEXT_SET] = 1; s[I2S_NEXT] = I2C_WRITE;
            }
            s[I2S_DRIVE] = ok ? 0 : 1;
            s[I2S_PHASE_SET] = 1; s[I2S_PHASE] = ok ? I2C_ACK_OUT : I2C_IDLE;
        } else if (ph == I2C_ACK_OUT) {
            s[I2S_DRIVE] = 1;
            s[I2S_PHASE_SET] = 1; s[I2S_PHASE] = s[I2S_NEXT];
            if (s[I2S_PHASE] == I2C_READ) { i2c_load(b, s); i2c_drive_bit(s); }
        } else if (ph == I2C_READ) {
            if (s[I2S_NBITS] < 8) i2c_drive_bit(s);
            else { s[I2S_DRIVE] = 1; s[I2S_PHASE_SET] = 1; s[I2S_PHASE] = I2C_ACK_IN; }
        } else if (ph == I2C_READ_NEXT) {
            s[I2S_PHASE_SET] = 1; s[I2S_PHASE] = I2C_READ; i2c_load(b, s); i2c_drive_bit(s);
        } else if (ph == I2C_IDLE_READ) {
            s[I2S_DRIVE] = 1; s[I2S_PHASE_SET] = 1; s[I2S_PHASE] = I2C_IDLE;
        }
    }
    s[I2S_SCL] = scl;
    s[I2S_SDA] = port_driven(b, n, (int)s[I2S_SDA_BIT]) & (int)s[I2S_DRIVE];
}

static void hs_write(rza_bus *b, int n, uint32_t mask, uint32_t val);
static void port_write(rza_bus *b, int kind, int n, uint64_t v)
{
    uint32_t mask = 0xFFFF, val = (uint32_t)v & 0xFFFF;
    switch (kind) {
    case 0: b->p_out[n] = (uint16_t)val; break;
    case 1: mask = (uint32_t)(v >> 16) & 0xFFFF; val = (uint32_t)v & mask;
            b->p_out[n] = (uint16_t)((b->p_out[n] & ~mask) | val);
            rza_put(b, PORT_P + 4 * (uint32_t)n, 2, b->p_out[n]); break;
    case 2: b->p_pm[n] = (uint16_t)val; break;
    case 3: mask = (uint32_t)(v >> 16) & 0xFFFF;
            b->p_pm[n] = (uint16_t)((b->p_pm[n] & ~mask) | ((uint32_t)v & mask));
            rza_put(b, PORT_PM + 4 * (uint32_t)n, 2, b->p_pm[n]); break;
    }
    if ((b->p_pymask >> n) & 1) PYC(b)->port_fn(kind, n, mask, val);      /* Python: out_writes, listeners */
    else {
        if (kind < 2 && b->hs[0] && n == b->hs[1]) hs_write(b, n, mask, val);  /* C-2.13: PanelHandshake._write */
        if (b->i2c[I2S_ON] && n == b->i2c[I2S_PORT]) rza_i2c_changed(b);
    }
    if (b->p_check) PYC(b)->port_fn(16 + kind, n, mask, val);             /* IC705_C_PORT_CHECK */
}

static uint64_t port_read(rza_bus *b, int n)
{
    uint64_t v;
    if ((b->p_pdmask >> n) & 1) v = PYC(b)->port_fn(4, n, 0, 0) & 0xFFFF;  /* Ports.level(n) */
    else {
        v = b->p_in[n];
        for (int i = 0; i < b->npd; i++) {                          /* mirrored pull-downs (in dict order) */
            if (b->pd_port[i] != n) continue;
            int bit = b->pd_bit[i];
            uint64_t pv = now(b) >= b->pd_at[i] ? b->pd_va[i] : b->pd_vb[i];
            uint64_t l = port_driven(b, n, bit) && pv;
            v = (v & ~(1ull << bit)) | (l << bit);
        }
        if (b->i2c[I2S_ON] && n == b->i2c[I2S_PORT]) {
            int bit = (int)b->i2c[I2S_SDA_BIT];
            uint64_t l = port_driven(b, n, bit) && b->i2c[I2S_DRIVE];
            v = (v & ~(1ull << bit)) | (l << bit);
        }
    }
    if (b->p_check) PYC(b)->port_fn(20, n, (uint32_t)v, 0);
    return v;
}

uint16_t *rza_port_ptr(rza_bus *b, int which) { return which == 0 ? b->p_in : which == 1 ? b->p_out : b->p_pm; }
int64_t *rza_i2c_ptr(rza_bus *b) { return b->i2c; }
void rza_port_config(rza_bus *b, uint32_t pymask, uint32_t pdmask, int check)
{
    b->p_pymask = pymask; b->p_pdmask = pdmask; b->p_check = check;
}
void rza_port_set_callbacks(rza_bus *b, rza_port_fn port, rza_i2c_fn i2c) { b->port_fn = port; b->i2c_fn = i2c; }
/* C-2.2-15: pull-down i of a Python peer, mirrored: value vb before tick `at`, va from then on */
void rza_port_set_pd(rza_bus *b, int i, int port, int bit, int vb, int va, int64_t at)
{
    if (i < 0 || i >= 16) return;
    b->pd_port[i] = (uint8_t)port; b->pd_bit[i] = (uint8_t)bit;
    b->pd_vb[i] = (uint8_t)vb; b->pd_va[i] = (uint8_t)va; b->pd_at[i] = at;
}
void rza_port_set_npd(rza_bus *b, int n) { b->npd = n < 16 ? n : 16; }
/* C-2.9: the level C gives for a read of port n (Python is not called; for the panel check) */
uint32_t rza_port_peek(rza_bus *b, int n)
{
    int chk = b->p_check;
    uint32_t pd = b->p_pdmask;
    b->p_check = 0; b->p_pdmask = 0;
    uint32_t v = (uint32_t)port_read(b, n);
    b->p_check = chk; b->p_pdmask = pd;
    return v;
}

/* ---- C-2.9 stage 4: the panel sub-CPU on SCIF pn[PN_SCIF] (peers.PanelLink.update and its gate's
 * quiet time, rzabus.py quiet_panel). The fields of PanelLink are pn[PN_V + PF_*]; pn[PN_S + PF_*] says
 * whether the field is in the Python object's __dict__: -1 it was at the attach, 0 not (the class
 * default), k > 0 assigned since, as the k-th such field (the pickle keeps Python's order). `ready_at`
 * None is pn[PN_READY_NONE], `status` None pn[PN_STATUS_NONE] (else pn_st, pn[PN_STATUS_LEN] bytes).
 * `frames_in` is pn_fr (pn[PN_NFRAMES] frames). attn also sets the mirrored pull-down pn[PN_PD]. */
enum { PN_ON, PN_SCIF, PN_BASE, PN_GATE, PN_PD, PN_SEQ, PN_READY_NONE, PN_STATUS_NONE, PN_STATUS_LEN,
       PN_NFRAMES, PN_RUNS, PN_WPORT, PN_WBIT, PN_LEN };
enum { PF_ATTN, PF_PERIOD, PF_NEXT, PF_WS, PF_RR, PF_DELAY, PF_READY, PF_SEEN, PF_REPLIES, PF_FILL,
       PF_STATUS, PF_N };
#define PN_V 16
#define PN_S 32
#define PN_INF ((int64_t)1 << 62)
#define PANEL_STATUS_LEN 53

static inline void pn_set(int64_t *p, int f, int64_t v)
{
    p[PN_V + f] = v;
    if (!p[PN_S + f]) p[PN_S + f] = ++p[PN_SEQ];
}
static void pn_attn(rza_bus *b, int v)
{
    int64_t *p = b->pn;
    pn_set(p, PF_ATTN, v);
    int i = (int)p[PN_PD];
    if (i >= 0 && i < 16) { b->pd_vb[i] = b->pd_va[i] = (uint8_t)(v ? 0 : 1); b->pd_at[i] = PN_INF; }
}
static void pn_request(rza_bus *b)                                   /* request_report */
{
    int64_t *p = b->pn;
    if (!p[PN_V + PF_ATTN]) pn_set(p, PF_RR, p[PN_V + PF_RR] + 1);
    pn_attn(b, 1);
}
static void pn_no_ready(int64_t *p) { pn_set(p, PF_READY, 0); p[PN_READY_NONE] = 1; }
static void pn_reply(rza_bus *b, cbuf *rx)                           /* rx += status_frame() */
{
    int64_t *p = b->pn;
    uint8_t d[256];
    int n;
    if (p[PN_STATUS_NONE]) { n = PANEL_STATUS_LEN; memset(d, (int)(p[PN_V + PF_FILL] & 0xFF), (size_t)n); }
    else { n = (int)p[PN_STATUS_LEN]; if (n > PANEL_STATUS_LEN) n = PANEL_STATUS_LEN; memcpy(d, b->pn_st, (size_t)n); }
    buf_push(rx, 0xFC);
    buf_push(rx, 0x00);
    for (int i = 0; i < n; i++) {
        if (d[i] >= 0xFB) { buf_push(rx, 0xFF); buf_push(rx, (uint8_t)(d[i] - 0xF0)); }
        else buf_push(rx, d[i]);
    }
    buf_push(rx, 0xFE);
}
static inline int pn_window(rza_bus *b) { return !port_driven(b, (int)b->pn[PN_WPORT], (int)b->pn[PN_WBIT]); }
static inline int pn_receiving(rza_bus *b) { return (rza_get(b, (uint32_t)b->pn[PN_BASE] + 0x08, 2) & 0x10) != 0; }
static inline const uint8_t *pn_next_fe(rza_bus *b)
{
    cbuf *tx = &b->scif[b->pn[PN_SCIF]].tx;
    int64_t s = b->pn[PN_V + PF_SEEN];
    if (s < 0 || s >= (int64_t)tx->n) return NULL;
    return memchr(tx->p + s, 0xFE, tx->n - (size_t)s);
}

void rza_panel_update(rza_bus *b)
{
    int64_t *p = b->pn;
    if (!p[PN_ON]) return;
    p[PN_RUNS]++;
    int n = (int)p[PN_SCIF];
    int64_t t = now(b);
    const uint8_t *e;
    while ((e = pn_next_fe(b)) != NULL) {
        cbuf *tx = &b->scif[n].tx;                        /* (frames are appended to pn_fr, not to tx) */
        uint32_t s = (uint32_t)p[PN_V + PF_SEEN], end = (uint32_t)(e - tx->p);
        int fc = tx->p[s] == 0xFC;
        uint8_t *d = buf_room(&b->pn_fr, end + 1 - s);
        if (d) { memcpy(d, tx->p + s, end + 1 - s); b->pn_fr.n += end + 1 - s; }
        p[PN_NFRAMES]++;
        pn_set(p, PF_SEEN, (int64_t)end + 1);
        if (fc) pn_request(b);                            /* answer a control write with a status */
    }
    if (p[PN_V + PF_PERIOD] && t >= p[PN_V + PF_NEXT]) {
        pn_set(p, PF_NEXT, t + p[PN_V + PF_PERIOD]);
        pn_request(b);
    }
    int window = pn_window(b);
    if (!window) pn_set(p, PF_WS, 0);
    if (!(window && pn_receiving(b)) || p[PN_V + PF_WS]) { pn_no_ready(p); return; }
    if (p[PN_READY_NONE]) { pn_set(p, PF_READY, t + p[PN_V + PF_DELAY]); p[PN_READY_NONE] = 0; }
    cbuf *rx = &b->scif[n].rx;
    if (!rx->n && t >= p[PN_V + PF_READY]) {
        pn_reply(b, rx);
        pn_set(p, PF_REPLIES, p[PN_V + PF_REPLIES] + 1);
        pn_set(p, PF_WS, 1);
        pn_attn(b, 0);                                    /* P5_4 back high */
        pn_no_ready(p);
    }
}

/* quiet_panel: the tick from which update() may do something (0: now) */
int64_t rza_panel_due(rza_bus *b)
{
    int64_t *p = b->pn;
    int64_t due = p[PN_V + PF_PERIOD] ? p[PN_V + PF_NEXT] : PN_INF;
    if (p[PN_READY_NONE]) {
        if (pn_window(b) && pn_receiving(b) && !p[PN_V + PF_WS]) return 0;
    } else if (!b->scif[p[PN_SCIF]].rx.n) {
        if (p[PN_V + PF_READY] < due) due = p[PN_V + PF_READY];
    }
    if (pn_next_fe(b)) return 0;
    return due;
}

void rza_panel_set_attn(rza_bus *b, int v) { pn_attn(b, v); }
int64_t *rza_panel_ptr(rza_bus *b) { return b->pn; }
uint8_t *rza_panel_status_ptr(rza_bus *b) { return b->pn_st; }
const uint8_t *rza_panel_frames(rza_bus *b, uint32_t *n) { *n = b->pn_fr.n; return b->pn_fr.p; }
int rza_panel_frames_set(rza_bus *b, const uint8_t *d, uint32_t n, int64_t count)
{
    b->pn_fr.n = 0;
    uint8_t *q = buf_room(&b->pn_fr, n);
    if (n && !q) return -1;
    if (n) memcpy(q, d, n);
    b->pn_fr.n = n;
    b->pn[PN_NFRAMES] = count;
    return 0;
}
void rza_panel_set_pd(rza_bus *b, int i)
{
    b->pn[PN_PD] = i;
    if (i >= 0 && i < 16) {
        b->pd_vb[i] = b->pd_va[i] = (uint8_t)(b->pn[PN_V + PF_ATTN] ? 0 : 1);
        b->pd_at[i] = PN_INF;
    }
}

/* ---- C-2.13 stage 1: peers.DspVersionPeer, the DSP/FPGA side of RSPI dv[DV_CH] and its P7_6 line.
 * Fields: frame (dv_frame, dv[DV_FN] bytes), out (dv_out[dv[DV_OUTPOS] .. dv[DV_OUTN])), pending
 * (dv_pend, 4 bytes a reply), ready_at, booting, log (dv_log, 4 bytes a frame). The version table and
 * DIGITS / REPLY_DELAY / TINT are copied from the object at the attach. Its pull-down (level) is the
 * mirrored entry dv[DV_PD], kept here whenever booting / pending / ready_at change. */
enum { DV_ON, DV_CH, DV_GATE, DV_PD, DV_READY, DV_BOOT, DV_DELAY, DV_DIGITS, DV_TINT, DV_FN, DV_OUTN,
       DV_OUTPOS, DV_VMASK, DV_RUNS, DV_BYTES, DV_LEN };
static void dv_pd(rza_bus *b)
{
    int i = (int)b->dv[DV_PD];
    if (i < 0 || i >= 16) return;
    if (b->dv[DV_BOOT]) { b->pd_vb[i] = b->pd_va[i] = 1; b->pd_at[i] = PN_INF; }
    else if (!b->dv_pend.n) { b->pd_vb[i] = b->pd_va[i] = 0; b->pd_at[i] = PN_INF; }
    else { b->pd_vb[i] = 0; b->pd_va[i] = 1; b->pd_at[i] = b->dv[DV_READY]; }
}
static void dv_reply(rza_bus *b, const uint8_t *w)
{
    uint8_t *q = buf_room(&b->dv_pend, 4);
    if (q) { memcpy(q, w, 4); b->dv_pend.n += 4; }
    b->dv[DV_READY] = now(b) + b->dv[DV_DELAY];
}
static void dv_command(rza_bus *b, const uint8_t *f)                 /* _command (poll_reply is None) */
{
    uint32_t w = ((uint32_t)f[0] << 24) | ((uint32_t)f[1] << 16) | ((uint32_t)f[2] << 8) | f[3];
    if (w == 0x020000A0u) b->dv[DV_BOOT] = 0;
    if (f[0] == 0xE0) {
        int k = (int)(((w >> 1) & 3) * 2 + (w & 1));
        if (((w >> 1) & 3) < 3 && (b->dv[DV_VMASK] >> k & 1)) {
            const uint8_t *v = b->dv_ver[k];
            uint8_t r[4] = { (uint8_t)(0xF0 | (b->dv[DV_DIGITS] & 0xFF)), v[0], v[2], v[3] };
            dv_reply(b, r);
        }
    }
}
static int dsp_byte(rza_bus *b, uint8_t x)                           /* byte(ch, b) */
{
    int64_t *d = b->dv;
    d[DV_BYTES]++;
    if (!d[DV_FN]) {
        int ready = now(b) >= d[DV_READY];
        if (x == 0xFF && b->dv_pend.n && !d[DV_BOOT] && ready) {
            memcpy(b->dv_out, b->dv_pend.p, 4);
            memmove(b->dv_pend.p, b->dv_pend.p + 4, b->dv_pend.n - 4);
            b->dv_pend.n -= 4;
            d[DV_OUTPOS] = 0; d[DV_OUTN] = 4;
        } else { d[DV_OUTPOS] = 0; d[DV_OUTN] = 0; }
    }
    b->dv_frame[d[DV_FN]++] = x;
    int r = d[DV_OUTPOS] < d[DV_OUTN] ? b->dv_out[d[DV_OUTPOS]++] : 0xFF;
    if (d[DV_FN] == 4) {
        d[DV_FN] = 0;
        uint8_t *q = buf_room(&b->dv_log, 4);
        if (q) { memcpy(q, b->dv_frame, 4); b->dv_log.n += 4; }
        dv_command(b, b->dv_frame);
    }
    dv_pd(b);
    return r;
}
void rza_dsp_update(rza_bus *b)                                      /* update() */
{
    int64_t *d = b->dv;
    if (!d[DV_ON]) return;
    d[DV_RUNS]++;
    uint32_t t = (uint32_t)d[DV_TINT];
    int level = d[DV_BOOT] ? 1 : (b->dv_pend.n && now(b) >= d[DV_READY]);
    if (t < GIC_N && (b->gflags[t] & 1) && level) rza_gic_raise(b, t);
}
int64_t rza_dsp_due(rza_bus *b) { return b->dv_pend.n ? 0 : PN_INF; }    /* quiet_dspver */
int rza_dsp_byte(rza_bus *b, int x) { return dsp_byte(b, (uint8_t)x); }
int64_t *rza_dsp_ptr(rza_bus *b) { return b->dv; }
uint8_t *rza_dsp_bytes_ptr(rza_bus *b) { return b->dv_frame; }           /* dv_frame[4], dv_out[4], dv_ver[6][4] */
const uint8_t *rza_dsp_buf(rza_bus *b, int which, uint32_t *n)
{
    cbuf *c = which ? &b->dv_log : &b->dv_pend;
    *n = c->n;
    return c->p;
}
int rza_dsp_buf_set(rza_bus *b, int which, const uint8_t *src, uint32_t n)
{
    cbuf *c = which ? &b->dv_log : &b->dv_pend;
    c->n = 0;
    uint8_t *q = buf_room(c, n);
    if (n && !q) return -1;
    if (n) memcpy(q, src, n);
    c->n = n;
    if (!which) dv_pd(b);
    return 0;
}
void rza_dsp_set_pd(rza_bus *b, int i) { b->dv[DV_PD] = i; dv_pd(b); }
void rza_dsp_sync_pd(rza_bus *b) { dv_pd(b); }

/* ---- C-2.13 stage 2: peers.PanelHandshake, P7_11 (request) and P7_9 (acknowledge) of the panel link.
 * Fields low (hs[HS_LOW]) and frames_at (hs[HS_FAT]); `len(panel.frames_in)` is the C panel's
 * pn[PN_NFRAMES]. Its pull-down (P7_9, 0 while low) is the mirrored entry hs[HS_PD]. */
enum { HS_ON, HS_PORT, HS_REQ, HS_GATE, HS_PD, HS_LOW, HS_FAT, HS_RUNS, HS_WRITES, HS_LEN };
static void hs_pd(rza_bus *b)
{
    int i = (int)b->hs[HS_PD];
    if (i < 0 || i >= 16) return;
    b->pd_vb[i] = b->pd_va[i] = (uint8_t)(b->hs[HS_LOW] ? 0 : 1);
    b->pd_at[i] = PN_INF;
}
static void hs_write(rza_bus *b, int n, uint32_t mask, uint32_t val)   /* _write(port, mask, value) */
{
    int64_t *h = b->hs;
    h[HS_WRITES]++;
    int r = (int)h[HS_REQ];
    if (n != h[HS_PORT] || !(mask >> r & 1)) return;
    if (val >> r & 1) h[HS_LOW] = 0;
    else { h[HS_LOW] = 1; h[HS_FAT] = b->pn[PN_NFRAMES]; }
    hs_pd(b);
}
void rza_hs_write(rza_bus *b, int n, uint32_t mask, uint32_t val) { hs_write(b, n, mask, val); }
void rza_hs_update(rza_bus *b)                                       /* update() */
{
    int64_t *h = b->hs;
    if (!h[HS_ON]) return;
    h[HS_RUNS]++;
    if (h[HS_LOW] && b->pn[PN_NFRAMES] > h[HS_FAT]) { h[HS_LOW] = 0; hs_pd(b); }
}
int64_t rza_hs_due(rza_bus *b) { return b->hs[HS_LOW] ? 0 : PN_INF; }   /* quiet_panel_hs */
int64_t *rza_hs_ptr(rza_bus *b) { return b->hs; }
void rza_hs_set_pd(rza_bus *b, int i) { b->hs[HS_PD] = i; hs_pd(b); }
void rza_hs_sync_pd(rza_bus *b) { hs_pd(b); }

/* C-2.13: gates whose update() is in C. A part of the plan [lo, hi) needs Python only if one of its
 * Python gates has to run; otherwise its C gates that have to run are run here, in plan order, and 0 is
 * returned. (When Python runs the part, its loop calls the C updates at their places.) */
void rza_gate_set_cmask(rza_bus *b, uint32_t m) { b->gcmask = m; }
static void gate_c_run(rza_bus *b, int g)
{
    if (b->g_ext[g]) { b->g_due[g] = b->g_ext[g](b->g_ext_ctx[g], b->g_ext_arg[g]); return; }
    if (b->dv[DV_ON] && g == b->dv[DV_GATE]) { rza_dsp_update(b); b->g_due[g] = rza_dsp_due(b); }
    else if (b->hs[HS_ON] && g == b->hs[HS_GATE]) { rza_hs_update(b); b->g_due[g] = rza_hs_due(b); }
    else if (b->pn[PN_ON] && g == b->pn[PN_GATE]) { rza_panel_update(b); b->g_due[g] = rza_panel_due(b); }
}
int rza_gate_part(rza_bus *b, int lo, int hi)
{
    int64_t t = now(b);
    int any = 0;
    for (int g = lo; g < hi; g++)
        if (b->g_dirty[g] || t >= b->g_due[g]) {
            if (!(b->gcmask >> g & 1)) return 1;
            any = 1;
        }
    if (!any) return 0;
    for (int g = lo; g < hi; g++)
        if ((b->gcmask >> g & 1) && (b->g_dirty[g] || now(b) >= b->g_due[g])) {
            b->g_dirty[g] = 0;
            gate_c_run(b, g);
        }
    return 0;
}

/* C-2.9: DMAC CHCTRL (machine.Dmac._ctrl; arg = the channel's register base). The register reads as 0.
 * A write with none of SETEN (bit0), CLREN (bit1), SWRST (bit3) only clears CHSTAT (+0x24) END / TC by
 * CLREND (bit5) / CLRTC (bit6): done here. The other writes start or stop a transfer: Python, as before.
 * With dm_check every access goes to Python and the clear-only writes are compared with this rule
 * (dm_n compared, dm_bad different). */
static inline uint64_t dmac_read(rza_bus *b, const rza_hook_row *r)
{
    if (!b->dm_check) return 0;
    uint64_t v = RZA_CB(0, PYC(b)->rd(r->addr));
    b->dm_n++;
    if (v != 0) b->dm_bad++;
    return v;
}
/* C-2.15 stage 2: a CHCTRL write that starts or stops a transfer (machine.Dmac._ctrl) in C, when C can do
 * all of it: nothing waits in Dmac.pending (dm_pend, kept by Python), a stop (CLREN / SWRST) of a channel
 * with no continuous stream, and a start (SETEN) of a transfer from memory to a peripheral register in the
 * C windows (not an SSIF stream, an RSPI or SD receive, SD, a port register; at most 64 bytes): the same
 * byte writes as Python (rza_write), CHSTAT = END, DMAINTn. The transfer waits in dm_tr until Python reads
 * Dmac.transfers. dry: only say whether C would do it, and the CHSTAT and bytes (the check). */
static int ssif_ch(uint32_t a);
/* noinline: kept out of the hot rza_write / hook_write (inlined, it made every MMIO write slower) */
__attribute__((noinline)) static int dmac_fast(rza_bus *b, uint32_t base, uint32_t v, int dry, uint32_t *stat_out, uint8_t *dout, uint32_t *nout)
{
    int n = base < 0xE8200400u ? (int)((base - 0xE8200000u) / 0x40) : 8 + (int)((base - 0xE8200400u) / 0x40);
    if (n < 0 || n >= 16 || b->dm_pend) return 0;
    if ((v & 0x0A) && b->d_on[n]) return 0;
    uint32_t st = base + 0x24;
    uint32_t stat = (uint32_t)rza_get(b, st, 4);
    if (v & 0x08) stat = 0;
    if (v & 0x60) stat &= ~(v & 0x60);
    uint8_t data[64];
    uint32_t src = 0, dst = 0, count = 0;
    if (v & 0x01) {
        src = (uint32_t)rza_get(b, base + 0x00, 4);
        dst = (uint32_t)rza_get(b, base + 0x04, 4);
        count = (uint32_t)rza_get(b, base + 0x08, 4);
        if (ssif_ch(src) >= 0 || ssif_ch(dst) >= 0) return 0;
        if (src >= 0xE800C804u && src < 0xE800F000u && (src - 0xE800C804u) % 0x800 == 0) return 0;
        if ((src >= 0xE804E000u && src < 0xE804E100u) || (dst >= 0xE804E000u && dst < 0xE804E100u)) return 0;
        if (dst < 0xE8000000u || dst >= 0xE9000000u || !loc(b, dst, 1) || count > sizeof data) return 0;
        if (count && (!b->d_mrd || b->d_mrd(b->d_uc, src, data, count))) return 0;
    }
    if (dry) {
        *stat_out = (v & 0x01) ? 0x20 : stat;
        if (count) memcpy(dout, data, count);
        *nout = count;
        return 1;
    }
    if (v & 0x68) rza_put(b, st, 4, stat);
    b->dm_fastn++;
    if (!(v & 0x01)) return 1;
    for (uint32_t i = 0; i < count; i++) rza_write(b, dst, 1, data[i]);
    uint8_t *p = buf_room(&b->dm_tr, 13 + count);
    if (p) {
        p[0] = (uint8_t)n; memcpy(p + 1, &src, 4); memcpy(p + 5, &dst, 4); memcpy(p + 9, &count, 4);
        if (count) memcpy(p + 13, data, count);
        b->dm_tr.n += 13 + count;
    }
    rza_put(b, st, 4, 0x20);                                          /* END */
    rza_gic_raise(b, 41 + (uint32_t)n);
    return 1;
}
void rza_dmac_fast_config(rza_bus *b, int on, int pend) { b->dm_fast = on; b->dm_pend = pend; }
int rza_dmac_predict(rza_bus *b, uint32_t base, uint32_t v, uint32_t *stat, uint8_t *data, uint32_t *n)
{
    return dmac_fast(b, base, v, 1, stat, data, n);
}
const uint8_t *rza_dmac_tr(rza_bus *b, uint32_t *n) { *n = b->dm_tr.n; return b->dm_tr.p; }
void rza_dmac_tr_clear(rza_bus *b) { b->dm_tr.n = 0; }
uint64_t rza_dmac_fastn(rza_bus *b) { return b->dm_fastn; }

static inline void dmac_write(rza_bus *b, const rza_hook_row *r, uint64_t v)
{
    uint32_t st = r->arg + 0x24;
    uint64_t want = rza_get(b, st, 4) & ~(v & 0x60);
    if ((v & 0x0B) == 0 && !b->dm_check) { rza_put(b, st, 4, want); return; }
    if (b->dm_fast && !b->dm_check && dmac_fast(b, r->arg, (uint32_t)v, 0, NULL, NULL, NULL)) return;
    RZA_CBV(1, PYC(b)->wr(r->addr, v));
    if ((v & 0x0B) == 0) { b->dm_n++; if (rza_get(b, st, 4) != want) b->dm_bad++; }
}
void rza_dmac_config(rza_bus *b, int check) { b->dm_check = check; }

/* C-2.9: ADCSR (machine.Adc._csr; registers at 0xE8005800). ADST (bit13) converts at once: ADDRA..H =
 * value << 6, ADST cleared, ADF (bit15) set. adc_on: the values in adc_v are the model's (set by Python
 * at the start of each run, when no Python code outside the bus can change them); otherwise Python.
 * adc_check: Python does it and the registers are compared with this rule. */
#define ADC_BASE 0xE8005800u
static inline void adc_rule(rza_bus *b, uint64_t v, uint16_t out[9])
{
    uint16_t csr = (uint16_t)v;
    for (int ch = 0; ch < 8; ch++) out[ch] = (uint16_t)rza_get(b, ADC_BASE + 2 * ch, 2);
    if (csr & 0x2000) {
        for (int ch = 0; ch < 8; ch++) out[ch] = (uint16_t)((b->adc_v[ch] & 0x3FF) << 6);
        csr = (uint16_t)((csr & ~0x2000) | 0x8000);
    }
    out[8] = csr;
}
static inline void adc_write(rza_bus *b, const rza_hook_row *r, uint64_t v)
{
    uint16_t want[9];
    if (!b->adc_on) { RZA_CBV(1, PYC(b)->wr(r->addr, v)); return; }
    adc_rule(b, v, want);
    if (!b->adc_check) {
        for (int ch = 0; ch < 8; ch++) rza_put(b, ADC_BASE + 2 * ch, 2, want[ch]);
        rza_put(b, ADC_BASE + 0x60, 2, want[8]);
        return;
    }
    RZA_CBV(1, PYC(b)->wr(r->addr, v));
    b->adc_n++;
    for (int i = 0; i < 9; i++)
        if ((uint16_t)rza_get(b, ADC_BASE + (i < 8 ? 2 * i : 0x60), 2) != want[i]) { b->adc_bad++; break; }
}
void rza_adc_config(rza_bus *b, int on, int check, const uint16_t *v)
{
    b->adc_on = on; b->adc_check = check;
    for (int ch = 0; ch < 8; ch++) b->adc_v[ch] = v[ch];
}
void rza_adc_stats(rza_bus *b, uint64_t *out) { out[0] = b->adc_n; out[1] = b->adc_bad; }
void rza_dmac_stats(rza_bus *b, uint64_t *out) { out[0] = b->dm_n; out[1] = b->dm_bad; }

/* ---- C-2.15 stage 1: machine.Rgpvg._fifo (the R-GPVG command FIFO, 0xE8104000). The bookkeeping of a
 * FIFO word in C: words, total, event, ready_at, data_left, reg_next; the data of a register-write command
 * (0xA0NNRRRR) goes to gp_regs and Python moves it into Rgpvg.regs before any Python code of the model
 * runs (CBus._gp_flush). Python, as before, for the words that draw (0xDA000000, 0xD8000000 in command
 * position), until Python says the model is ready for it (GP_LOGFULL: Rgpvg.log is full, 4096 words, and
 * data_left / reg_next / regs are in its __dict__, so their key order is kept), and with the check. */
enum { GP_ON, GP_CHECK, GP_LOGFULL, GP_DELAY, GP_WORDS, GP_TOTAL, GP_EVENT, GP_READY, GP_DLEFT, GP_RNEXT,
       GP_RUNS, GP_PYN, GP_PEND };
__attribute__((noinline)) static int gp_step(rza_bus *b, uint32_t x)
{
    int64_t *g = b->gp;
    if (!g[GP_LOGFULL] || (!g[GP_DLEFT] && (x == 0xDA000000u || x == 0xD8000000u))) return 0;
    if (g[GP_DLEFT]) {
        uint8_t *p = buf_room(&b->gp_regs, 8);
        if (!p) return 0;
        uint32_t r = (uint32_t)g[GP_RNEXT];
        if ((int64_t)r != g[GP_RNEXT]) return 0;          /* (reg_next past 32 bits: Python) */
        memcpy(p, &r, 4); memcpy(p + 4, &x, 4); b->gp_regs.n += 8; g[GP_PEND]++;
        g[GP_RNEXT] += 4;
        g[GP_DLEFT]--;
    } else if (x >> 24 == 0xA0) {
        g[GP_DLEFT] = ((x >> 16) & 0xFF) + 1;
        g[GP_RNEXT] = x & 0xFFFF;
    } else if (x == 0) {
        g[GP_EVENT] = 1;
    }
    g[GP_WORDS]++; g[GP_TOTAL]++;
    g[GP_READY] = now(b) + g[GP_DELAY];
    g[GP_RUNS]++;
    return 1;
}
static inline void gpu_write(rza_bus *b, const rza_hook_row *r, uint64_t v)
{
    if (b->gp[GP_ON] && !b->gp[GP_CHECK] && gp_step(b, (uint32_t)v)) return;
    b->gp[GP_PYN]++;
    RZA_CBV(1, PYC(b)->wr(r->addr, v));
}
int64_t *rza_gp_ptr(rza_bus *b) { return b->gp; }
const uint8_t *rza_gp_regs(rza_bus *b, uint32_t *n) { *n = b->gp_regs.n; return b->gp_regs.p; }
void rza_gp_regs_clear(rza_bus *b) { b->gp_regs.n = 0; b->gp[GP_PEND] = 0; }
int rza_gp_fifo(rza_bus *b, uint32_t v) { return gp_step(b, v); }

/* ---- 4-3: board7300.SyncRx in C. sy[]: ON, CH (SCIF channel), PREV (the last SCSCR value), SEEN (bytes of tx
 * decoded), PYNEED (Python has answers queued or a source), NLOG (receives since Python looked), DEF (the default
 * answer, 4 bytes little-endian), PYCALLS (writes given to Python), CCALLS (writes done here). On an RE edge in
 * synchronous mode (SCSMR bit 7, SCSCR bit 4 0 -> 1): the new 32-bit words the program sent (bit-reversed) are
 * kept, and the 4 default bytes enter the receive FIFO, as SyncRx._scr does when no answer waits; a word
 * 0xE000000n (a version request, which Python answers) sends the whole write to Python instead. */
enum { SY_ON, SY_CH, SY_PREV, SY_SEEN, SY_PYNEED, SY_NLOG, SY_DEF, SY_PYCALLS, SY_CCALLS };
static uint32_t rbit32(uint32_t v)
{
    uint32_t r = 0;
    for (int i = 0; i < 32; i++) { r = (r << 1) | (v & 1); v >>= 1; }
    return r;
}
static int sync_write(rza_bus *b, uint64_t v)
{
    int64_t *s = b->sy;
    if (!s[SY_ON] || s[SY_PYNEED]) return 0;
    int ch = (int)s[SY_CH];
    if ((rza_get(b, SCIF_BASE(ch), 2) & 0x80) && (v & 0x10) && !(s[SY_PREV] & 0x10)) {
        cbuf *tx = &b->scif[ch].tx;
        uint32_t k;
        for (k = (uint32_t)s[SY_SEEN]; k + 4 <= tx->n; k += 4) {
            uint32_t w = rbit32((uint32_t)tx->p[k] | (uint32_t)tx->p[k + 1] << 8 | (uint32_t)tx->p[k + 2] << 16
                                | (uint32_t)tx->p[k + 3] << 24);
            if (w - 0xE0000000u < 16u) return 0;
        }
        for (k = (uint32_t)s[SY_SEEN]; k + 4 <= tx->n; k += 4) {
            uint32_t w = rbit32((uint32_t)tx->p[k] | (uint32_t)tx->p[k + 1] << 8 | (uint32_t)tx->p[k + 2] << 16
                                | (uint32_t)tx->p[k + 3] << 24);
            uint8_t *d = buf_room(&b->sy_cmds, 4);
            if (!d) return 0;
            memcpy(d, &w, 4); b->sy_cmds.n += 4;
        }
        s[SY_SEEN] = k;
        uint8_t *d = buf_room(&b->scif[ch].rx, 4);
        if (!d) return 0;
        for (int i = 0; i < 4; i++) d[i] = (uint8_t)(s[SY_DEF] >> (8 * i));
        b->scif[ch].rx.n += 4;
        s[SY_NLOG]++;
    }
    s[SY_PREV] = (int64_t)v;
    s[SY_CCALLS]++;
    return 1;
}
int64_t *rza_sync_ptr(rza_bus *b) { return b->sy; }
const uint8_t *rza_sync_cmds(rza_bus *b, uint32_t *n) { *n = b->sy_cmds.n; return b->sy_cmds.p; }
void rza_sync_clear(rza_bus *b) { b->sy_cmds.n = 0; b->sy[SY_NLOG] = 0; }

/* --- the Ethernet PHY behind PIR (tools/rza1h/ether.py Phy, the same state and steps) ------------------ */
enum { PH_ON, PH_MDC, PH_ONES, PH_N, PH_SHIFT, PH_MDI, PH_LINK, PH_ADDR, PH_RN, PH_REG = 16 };
#define ETHER_PIR 0xE8203520u
static void phy_reset(int64_t *s)
{
    for (int n = 0; n < 32; n++) s[PH_REG + n] = 0;
    s[PH_REG] = 0x3000; s[PH_REG + 1] = 0x7809; s[PH_REG + 2] = 0x0007; s[PH_REG + 3] = 0xC0F1; s[PH_REG + 4] = 0x01E1;
}
static int64_t phy_value(const int64_t *s, int n)
{
    int link = s[PH_LINK] && !(s[PH_REG] & 0x0800);
    if (n == 1) return s[PH_REG + 1] | (link ? 0x24 : 0);
    if (n == 5) return link ? 0x45E1 : 0;
    return s[PH_REG + n];
}
static void phy_store(int64_t *s, int n, int64_t v)
{
    if (n == 0 && (v & 0x8000)) phy_reset(s);
    else if (n == 0) s[PH_REG] = v & ~0x0200;
    else if (n != 1 && n != 2 && n != 3 && n != 5 && n != 6) s[PH_REG + n] = v;
}
static void phy_clock(int64_t *s, int bit)
{
    if (!s[PH_N]) {
        if (bit) { if (s[PH_ONES] < 32) s[PH_ONES]++; }
        else { s[PH_N] = s[PH_ONES] == 32; s[PH_ONES] = 0; s[PH_SHIFT] = 0; }
        return;
    }
    int64_t n = ++s[PH_N];
    if (n <= 14) {
        int64_t v = s[PH_SHIFT] = s[PH_SHIFT] << 1 | bit;
        if (n == 14) {
            int64_t op = (v >> 10) & 3;
            if ((v >> 12) != 1 || (op != 1 && op != 2) || ((v >> 5) & 31) != s[PH_ADDR]) { s[PH_N] = 0; return; }
            s[PH_RN] = (v & 31) | (int64_t)(op == 1) << 5;
            s[PH_SHIFT] = op == 1 ? 0 : phy_value(s, (int)(v & 31));
        }
    } else if (s[PH_RN] < 32) {
        s[PH_MDI] = n == 15 ? 0 : n == 32 ? 1 : (s[PH_SHIFT] >> (31 - n)) & 1;
    } else if (n > 16) {
        s[PH_SHIFT] = s[PH_SHIFT] << 1 | bit;
        if (n == 32) phy_store(s, (int)(s[PH_RN] & 31), s[PH_SHIFT]);
    }
    if (n == 32) s[PH_N] = 0;
}
static void phy_write(rza_bus *b, uint64_t v)
{
    int64_t *s = b->ph, mdc = (int64_t)(v & 1);
    if (mdc && !s[PH_MDC]) phy_clock(s, (v & 2) ? (int)(v >> 2) & 1 : 1);
    s[PH_MDC] = mdc;
    rza_put(b, ETHER_PIR, 4, v & 7);
}
static uint64_t phy_read(rza_bus *b) { return (rza_get(b, ETHER_PIR, 4) & 7) | (uint64_t)b->ph[PH_MDI] << 3; }
int64_t *rza_phy_ptr(rza_bus *b) { return b->ph; }

static inline uint64_t hook_read(rza_bus *b, const rza_hook_row *r)
{
    switch (r->handler) {
    case RZA_H_GIC: return gic_read(b, r->arg);
    case RZA_H_OSTM: return ostm_read(b, r->arg >> 8, r->arg & 0xFF);
    case RZA_H_MTU2: return mtu2_read(b, r->arg >> 8);
    case RZA_H_SCIF: return scif_read(b, r->arg >> 8, r->arg & 0xFF);
    case RZA_H_RSPI: return rspi_read(b, r->arg >> 8, r->arg & 0xFF);
    case RZA_H_PORT: return port_read(b, r->arg & 0xFF);
    case RZA_H_DMAC: return dmac_read(b, r);
    case RZA_H_PHY: return phy_read(b);
    }
    return RZA_CB(0, PYC(b)->rd(r->addr));
}
static inline void hook_write(rza_bus *b, const rza_hook_row *r, uint64_t v)
{
    switch (r->handler) {
    case RZA_H_GIC: gic_write(b, r->arg, v); return;
    case RZA_H_OSTM: ostm_write(b, r->arg >> 8, r->arg & 0xFF, v); return;
    case RZA_H_MTU2: mtu2_tstr(b, v); return;
    case RZA_H_SCIF: scif_write(b, r->arg >> 8, v); return;
    case RZA_H_RSPI: rspi_write(b, r->arg >> 8, r->arg & 0xFF, v); return;
    case RZA_H_PORT: port_write(b, r->arg >> 8, r->arg & 0xFF, v); return;
    case RZA_H_DMAC: dmac_write(b, r, v); return;
    case RZA_H_ADC: adc_write(b, r, v); return;
    case RZA_H_GPU: gpu_write(b, r, v); return;
    case RZA_H_PHY: phy_write(b, v); return;
    case RZA_H_SYNC: if (sync_write(b, v)) return; b->sy[SY_PYCALLS]++; break;
    }
    RZA_CBV(1, PYC(b)->wr(r->addr, v));
}

int rza_gate_add(rza_bus *b, uint32_t lo, uint32_t hi)
{
    if (b->ngate >= 16) return -1;
    b->map_gen++;
    b->g_lo[b->ngate] = lo; b->g_hi[b->ngate] = hi;
    b->g_due[b->ngate] = 0; b->g_dirty[b->ngate] = 1;
    b->g_rdpure[b->ngate] = 0;
    return b->ngate++;
}
int rza_gate_extend(rza_bus *b, int g, uint32_t lo, uint32_t hi)
{
    if (g < 0 || g >= b->ngate || b->nxg >= 16) return -1;
    b->map_gen++;
    b->xg_g[b->nxg] = (uint8_t)g; b->xg_lo[b->nxg] = lo; b->xg_hi[b->nxg] = hi;
    b->nxg++;
    return 0;
}
void rza_gate_set_due(rza_bus *b, int g, int64_t due) { b->g_due[g] = due; }
int rza_gate_run(rza_bus *b, int g)
{
    if (b->g_dirty[g] || now(b) >= b->g_due[g]) { b->g_dirty[g] = 0; return 1; }
    return 0;
}
uint32_t rza_gate_scan(rza_bus *b, int first)
{
    uint32_t m = 0;
    int64_t t = now(b);
    for (int g = first; g < b->ngate; g++)
        if (b->g_dirty[g] || t >= b->g_due[g]) { b->g_dirty[g] = 0; m |= 1u << g; }
    return m;
}
int64_t *rza_gate_gen_ptr(rza_bus *b) { return &b->g_gen; }
/* C-2.9: the number of calls from C into Python (every callback below goes through PYC), so a value that
 * only Python code changes (Bus._next_event_rest) can be kept while it does not move */
int64_t *rza_py_gen_ptr(rza_bus *b) { return &b->py_gen; }
/* C-2.2-14: the gated entries before / after the ungated one (the FIFO update), and the gate-check mode */
void rza_gate_set_split(rza_bus *b, int split, int check) { b->gsplit = split; b->gcheck = check; }
/* C-2.3: the second ungated entry (the DMA streams, -1: none) */
void rza_gate_set_split2(rza_bus *b, int split2) { b->gsplit2 = split2; }
int rza_gate_split2(rza_bus *b) { return b->gsplit2; }
int rza_gate_split(rza_bus *b) { return b->gsplit; }
int rza_gate_check(rza_bus *b) { return b->gcheck; }
/* C-2.9 stage 4: gates [0, pre) belong to models in C (the panel, gate pn[PN_GATE]); the C slice loop
 * runs them with rza_gate_pre_run before part 1, which then covers [pre, split) */
void rza_gate_set_pre(rza_bus *b, int pre) { b->gpre = pre; }
int rza_gate_pre(rza_bus *b) { return b->gpre; }
void rza_gate_pre_run(rza_bus *b)
{
    if (b->gpre <= 0 || !b->pn[PN_ON]) return;
    int g = (int)b->pn[PN_GATE];
    if (b->g_dirty[g] || now(b) >= b->g_due[g]) {
        b->g_dirty[g] = 0;
        rza_panel_update(b);
        b->g_due[g] = rza_panel_due(b);
    }
}
int rza_ngate(rza_bus *b) { return b->ngate; }
/* does a gate in [lo, hi) have to run now? (does not clear anything) */
int rza_gate_pending(rza_bus *b, int lo, int hi)
{
    int64_t t = now(b);
    for (int g = lo; g < hi; g++)
        if (b->g_dirty[g] || t >= b->g_due[g]) return 1;
    return 0;
}
/* rza_gate_scan for the gates [first, last) only */
uint32_t rza_gate_scan_range(rza_bus *b, int first, int last)
{
    uint32_t m = 0;
    int64_t t = now(b);
    for (int g = first; g < last && g < b->ngate; g++)
        if (b->g_dirty[g] || t >= b->g_due[g]) { b->g_dirty[g] = 0; m |= 1u << g; }
    return m;
}
/* a gate whose update() and quiet time are a C function of another library (the real sub-CPU's link
 * in the sub-CPU emulator): fn(ctx, arg) runs the update and returns the tick it is due next. Its
 * bit in the C mask (rza_gate_set_cmask) lets the slice loop run it without Python. fn NULL: none. */
void rza_gate_set_ext(rza_bus *b, int g, rza_ext_fn fn, void *ctx, int arg)
{
    if (g < 0 || g >= 16) return;
    b->g_ext[g] = fn; b->g_ext_ctx[g] = ctx; b->g_ext_arg[g] = arg;
}
void rza_gate_reset(rza_bus *b)
{
    for (int g = 0; g < 16; g++) b->g_ext[g] = NULL;
    b->map_gen++;
    b->ngate = 0;
    b->nxg = 0;
    b->gsplit = -1;
    b->gsplit2 = -1;
    b->gpre = 0;
    b->gcmask = 0;
}
static inline void gate_touch(rza_bus *b, uint32_t addr)
{
    for (int i = 0; i < b->ngate; i++)
        if (addr >= b->g_lo[i] && addr < b->g_hi[i]) { if (!b->g_dirty[i]) b->g_gen++; b->g_dirty[i] = 1; }
    for (int i = 0; i < b->nxg; i++)
        if (addr >= b->xg_lo[i] && addr < b->xg_hi[i]) {
            int g = b->xg_g[i];
            if (!b->g_dirty[g]) b->g_gen++;
            b->g_dirty[g] = 1;
        }
}
/* C-2.2-14: a change of a gated model's state that does not come through a register access of the
 * CPU (a DMA, a card inserted): mark the gates that cover `addr` dirty */
void rza_gate_touch(rza_bus *b, uint32_t addr) { gate_touch(b, addr); }
/* The gates an access wakes. C-2.13 stage 3: a gate whose model reads have no effect outside [g_rdlo, g_rdhi)
 * (rza_gate_read_range) is not woken by the CPU's other reads of its ranges. */
static uint16_t gate_mask(rza_bus *b, int kind, uint32_t addr)
{
    uint32_t m = 0;
    for (int i = 0; i < b->ngate; i++) if (addr >= b->g_lo[i] && addr < b->g_hi[i]) m |= 1u << i;
    for (int i = 0; i < b->nxg; i++) if (addr >= b->xg_lo[i] && addr < b->xg_hi[i]) m |= 1u << b->xg_g[i];
    if (!kind)
        for (int g = 0; g < b->ngate; g++)
            if (b->g_rdpure[g] && !(addr >= b->g_rdlo[g] && addr < b->g_rdhi[g])) m &= ~(1u << g);
    return (uint16_t)m;
}
static inline void gates_wake(rza_bus *b, uint32_t m)
{
    for (; m; m &= m - 1) {
        int g = __builtin_ctz(m);
        if (!b->g_dirty[g]) { b->g_gen++; b->g_dirty[g] = 1; }
    }
}
static inline uint64_t seen_key(int kind, uint32_t addr, uint32_t size)
{
    return ((uint64_t)addr << 8) | ((uint64_t)kind << 4) | (size & 15);
}
/* kind 0 read, 1 write */
static acc_t acc_find(rza_bus *b, int kind, uint32_t addr, uint32_t size)
{
    acc_t *e = &b->acc[kind][(addr ^ addr >> 9 ^ addr >> 18) & (ACC_N - 1)];
    if (e->addr == addr && e->size == size && e->gen == b->map_gen) return *e;
    const rza_hook_row *t = kind ? b->hw : b->hr;
    int n = kind ? b->nhw : b->nhr, any = 0;
    e->addr = addr; e->size = size; e->gen = b->map_gen;
    e->gates = gate_mask(b, kind, addr);
    e->sized = (uint8_t)(kind ? b->nsw && has_sized(b->sw, b->nsw, addr) : b->nsr && has_sized(b->sr, b->nsr, addr));
    e->mem = loc(b, addr, size);
    e->h0 = e->h1 = n ? lower(t, n, addr >= 3 ? addr - 3 : 0) : 0;
    while (e->h1 < n && t[e->h1].addr < addr + size) { any |= addr < t[e->h1].addr + t[e->h1].width; e->h1++; }
    if (!any) e->h1 = e->h0;
    uint64_t key = seen_key(kind, addr, size);
    e->slot = (uint32_t)((key * 0x9E3779B97F4A7C15ull) >> 40) & (b->scap - 1);
    while (b->skey[e->slot] && b->skey[e->slot] != key) e->slot = (e->slot + 1) & (b->scap - 1);
    return *e;
}
static inline uint64_t acc_get(const acc_t *e)
{
    uint64_t v = 0;
    if (!e->mem) return 0;
    if (e->size == 4) { uint32_t x; memcpy(&x, e->mem, 4); return x; }
    if (e->size == 2) { uint16_t x; memcpy(&x, e->mem, 2); return x; }
    if (e->size == 1) return *e->mem;
    memcpy(&v, e->mem, e->size < 8 ? e->size : 8);
    return v;
}
static inline void acc_note(rza_bus *b, const acc_t *e, int kind, uint64_t v)
{
    if (e->slot < b->scap && b->skey[e->slot] == seen_key(kind, e->addr, e->size)) b->scnt[e->slot]++;
    else rza_seen_add(b, kind, e->addr, e->size, 1);
    if (b->log_n < b->log_cap) {
        rza_log_ent *q = &b->log[b->log_n++];
        q->addr = e->addr; q->kind = (uint8_t)kind; q->size = (uint8_t)e->size; q->value = v;
    }
}
void rza_gate_read_range(rza_bus *b, int g, uint32_t lo, uint32_t hi)
{
    if (g < 0 || g >= b->ngate) return;
    b->map_gen++;
    b->g_rdpure[g] = 1; b->g_rdlo[g] = lo; b->g_rdhi[g] = hi;
}

int rza_read_plain(rza_bus *b, uint32_t addr, uint32_t size, int64_t until)
{
    acc_t e = acc_find(b, 0, addr, size);
    if (e.sized || e.h1 - e.h0 != 1) return 0;
    const rza_hook_row *r = &b->hr[e.h0];
    int n = (int)(r->arg & 0xFF);
    if (r->handler == RZA_H_OSTM) {
        int i = (int)(r->arg >> 8);
        return n != 3 && addr == OSTM_BASE[i] + 4 && size == 4 && b->ticks && b->ostm_run[i] && (rza_get(b, OSTM_BASE[i] + 0x20, 1) & 2);
    }
    if (r->handler != RZA_H_PORT || ((b->p_pdmask | b->p_check) && ((b->p_pdmask >> n) & 1 || b->p_check))) return 0;
    for (int i = 0; i < b->npd; i++)
        if (b->pd_port[i] == n && now(b) < b->pd_at[i] && b->pd_at[i] <= until) return 0;
    return 2;
}
void rza_read_again(rza_bus *b, uint32_t addr, uint32_t size, uint64_t n)
{
    rza_seen_add(b, 0, addr, size, n);
    if (addr == OSTM_BASE[0] + 4 || addr == OSTM_BASE[1] + 4) *b->ticks += (int64_t)n;
}

uint64_t rza_read(rza_bus *b, uint32_t addr, uint32_t size)
{
    acc_t e = acc_find(b, 0, addr, size);        /* a copy: a hook may read other registers */
    gates_wake(b, e.gates);
    if (e.sized) {
        int j = b->fifo_on ? rspi_spdr(addr) : -1;
        rza_put(b, addr, size, j >= 0 ? spdr_read(b, j, size) : RZA_CB(2, PYC(b)->srd(addr, size)));
    }
    for (int i = e.h0; i < e.h1; i++) {
        uint32_t reg = b->hr[i].addr, w = b->hr[i].width;
        if (addr < reg + w) rza_put(b, reg, w, hook_read(b, &b->hr[i]));
    }
    uint64_t v = acc_get(&e);
    acc_note(b, &e, 0, v);
    return v;
}

void rza_write(rza_bus *b, uint32_t addr, uint32_t size, uint64_t value)
{
    acc_t e = acc_find(b, 1, addr, size);
    gates_wake(b, e.gates);
    if (e.mem) memcpy(e.mem, &value, size < 8 ? size : 8);
    if (addr >= b->notify_lo && addr < b->notify_hi) {
        b->mt_due_valid = 0;                 /* MTU2: compare times may change */
        if (b->notify) PYC(b)->notify();
    }
    if (e.sized) {
        int j = b->fifo_on ? rspi_spdr(addr) : -1;
        if (j >= 0) spdr_write(b, j, value, size); else RZA_CBV(3, PYC(b)->swr(addr, value, size));
    }
    for (int i = e.h0; i < e.h1; i++) {
        uint32_t reg = b->hw[i].addr, w = b->hw[i].width;
        if (addr < reg + w) hook_write(b, &b->hw[i], rza_get(b, reg, w));
    }
    acc_note(b, &e, 1, value);
}

/* ---- C-2.3: continuous DMA streams (machine.Dmac.update / _frame) and the SSIF data (ssif.Ssif).
 * Each due register set of stream n: Next0 (+0x00..) or Next1 (+0x0C..) gives src, dst, count; a
 * receive (src is an SSIF data register) writes the SSIF bytes to RAM (zeros, or the bytes of a Python
 * source), a transmit (dst is one) reads RAM into the channel's transmit ring (Python turns it into
 * ssif.sinks when it reads them); then CHCFG RSEL, the current registers, CHSTAT and DMAINTn as Python.
 * The streams run in the order Python's `streams` dict has them. */
#define SSIF_BASE 0xE820B000u
#define SSIF_STEP 0x800u
#define P0_HZ_D 32000000.0

static int ssif_ch(uint32_t a)
{
    if (a >= SSIF_BASE && a < SSIF_BASE + 6 * SSIF_STEP) {
        uint32_t o = (a - SSIF_BASE) % SSIF_STEP;
        if (o == 0x18 || o == 0x1C) return (int)((a - SSIF_BASE) / SSIF_STEP);
    }
    return -1;
}

static int64_t dma_frame_ticks(rza_bus *b, uint32_t frames)
{
    return (int64_t)((double)((int64_t)frames * 32000000) / b->d_rate);   /* int(frames * P0_HZ / rate) */
}

static uint8_t *dma_buf(rza_bus *b, uint32_t n)
{
    if (n > b->d_bcap) {
        uint8_t *p = realloc(b->d_b, n);
        if (!p) return NULL;
        b->d_b = p; b->d_bcap = n;
    }
    return b->d_b ? b->d_b : (b->d_b = malloc(1));
}

static void dma_log(rza_bus *b, int kind, int ch, uint32_t a, const uint8_t *p, uint32_t n)
{
    if (!b->d_check) return;
    uint32_t need = b->d_logn + 10 + (p ? n : 0);
    if (need > b->d_logcap) {
        uint32_t cap = b->d_logcap ? b->d_logcap : 4096;
        while (cap < need) cap *= 2;
        uint8_t *q = realloc(b->d_log, cap);
        if (!q) return;
        b->d_log = q; b->d_logcap = cap;
    }
    uint8_t *q = b->d_log + b->d_logn;
    uint32_t len = p ? n : 0;
    q[0] = (uint8_t)kind; q[1] = (uint8_t)ch;
    memcpy(q + 2, &a, 4); memcpy(q + 6, p ? &len : &n, 4);
    if (p && n) memcpy(q + 10, p, n);
    b->d_logn = need;
}

static int dma_mem_read(rza_bus *b, uint32_t addr, uint8_t *p, uint32_t n)
{
    if (b->d_mrd) {
        if (b->d_mrd(b->d_uc, addr, p, n) == 0) return 0;
        if (b->d_fn) PYC(b)->d_fn(3, 0, addr, NULL, n);                 /* Python raises the error */
        return -1;
    }
    return b->d_fn && PYC(b)->d_fn(1, 0, addr, p, n) >= 0 ? 0 : -1;
}

static int dma_mem_write(rza_bus *b, uint32_t addr, const uint8_t *p, uint32_t n)
{
    if (b->d_mwr) {
        if (b->d_mwr(b->d_uc, addr, p, n) == 0) return 0;
        if (b->d_fn) PYC(b)->d_fn(4, 0, addr, NULL, n);
        return -1;
    }
    return b->d_fn && PYC(b)->d_fn(2, 0, addr, (uint8_t *)p, n) >= 0 ? 0 : -1;
}

/* Ssif.tx_bytes: whole 8-byte frames into the channel's ring (the last t_cap frames are kept) */
static void tx_push(rza_bus *b, int ch, const uint8_t *p, uint32_t n)
{
    if (!b->t_touched[ch]) { b->t_touched[ch] = 1; b->t_order[b->t_norder++] = (uint8_t)ch; }
    uint32_t frames = n / 8, cap = b->t_cap;
    b->t_total[ch] += frames;
    if (!cap) return;
    if (!b->t_ring[ch]) {
        b->t_ring[ch] = malloc((size_t)cap * 8);
        if (!b->t_ring[ch]) return;
    }
    if (frames > cap) { p += (size_t)(frames - cap) * 8; frames = cap; }
    for (uint32_t i = 0; i < frames; i++) {
        uint32_t k = (b->t_head[ch] + b->t_n[ch]) % cap;
        memcpy(b->t_ring[ch] + (size_t)k * 8, p + (size_t)i * 8, 8);
        if (b->t_n[ch] < cap) b->t_n[ch]++;
        else b->t_head[ch] = (b->t_head[ch] + 1) % cap;
    }
}

/* one register set of stream n: 1 done, 0 the stream ended (REN = 0), -1 error */
static int dma_frame(rza_bus *b, int n)
{
    uint32_t base = b->d_base[n];
    uint32_t off = b->d_set[n] ? 0x0C : 0x00;
    uint32_t src = (uint32_t)rza_get(b, base + off, 4);
    uint32_t dst = (uint32_t)rza_get(b, base + off + 4, 4);
    uint32_t count = (uint32_t)rza_get(b, base + off + 8, 4);
    int rx = ssif_ch(src), tx = ssif_ch(dst);
    if (rx >= 0) {
        uint8_t *buf = dma_buf(b, count);
        if (!buf) return -1;
        uint32_t len;
        if ((b->d_srcmask >> rx) & 1) {
            int64_t r = b->d_fn ? PYC(b)->d_fn(0, rx, count, buf, count) : -1;   /* Ssif.rx_bytes (Python source) */
            if (r < 0) return -1;
            len = (uint32_t)r;
        } else {
            len = count / 8 * 8;                                    /* no source: zeros */
            memset(buf, 0, len);
        }
        dma_log(b, 0, rx, 0, NULL, count);
        if (dma_mem_write(b, dst, buf, len)) return -1;
        dma_log(b, 1, 0, dst, buf, len);
    } else if (tx >= 0) {
        uint8_t *buf = dma_buf(b, count);
        if (!buf || dma_mem_read(b, src, buf, count)) return -1;
        dma_log(b, 2, tx, 0, buf, count);
        tx_push(b, tx, buf, count);
    }
    uint32_t cfg = (uint32_t)rza_get(b, base + 0x2C, 4);
    if ((cfg >> 29) & 1) b->d_set[n] ^= 1;                            /* RSW: switch sets */
    uint32_t set = b->d_set[n];
    rza_put(b, base + 0x2C, 4, (cfg & ~(1u << 28)) | (set << 28));
    uint32_t nxt = set ? 0x0C : 0x00;
    for (uint32_t k = 0; k < 3; k++)                                  /* current registers */
        rza_put(b, base + 0x18 + 4 * k, 4, rza_get(b, base + nxt + 4 * k, 4));
    uint32_t stat = ((uint32_t)rza_get(b, base + 0x24, 4) & ~0x80u) | (set << 7) | 0x40 | 0x01;
    if (!((cfg >> 24) & 1)) {
        stat |= 0x20;
        rza_gic_raise(b, 41 + (uint32_t)n);
        dma_log(b, 3, 0, 41 + (uint32_t)n, NULL, 0);
    }
    rza_put(b, base + 0x24, 4, stat);
    if (!((cfg >> 30) & 1)) {                                         /* REN = 0: one set only */
        b->d_on[n] = 0;
        int j = 0;
        for (int i = 0; i < b->d_norder; i++) if (b->d_order[i] != n) b->d_order[j++] = b->d_order[i];
        b->d_norder = j;
        return 0;
    }
    b->d_due[n] += dma_frame_ticks(b, (count > 8 ? count : 8) / 8);
    return 1;
}

static void dma_next(rza_bus *b)
{
    int64_t best = -1;
    for (int i = 0; i < b->d_norder; i++) {
        int64_t t = b->d_due[b->d_order[i]];
        if (best < 0 || t < best) best = t;
    }
    b->d_next = best;
}

/* Dmac.update: 0, or -1 after an error (Python has the exception) */
int rza_dma_update(rza_bus *b)
{
    if (b->d_next < 0 || now(b) < b->d_next) return 0;
    uint8_t order[16];
    int k = b->d_norder;
    memcpy(order, b->d_order, (size_t)k);                             /* list(streams.items()) */
    int rc = 0;
    for (int i = 0; i < k && !rc; i++) {
        int n = order[i];
        while (b->d_on[n] && now(b) >= b->d_due[n]) {
            int r = dma_frame(b, n);
            if (r < 0) { rc = -1; break; }
            if (r == 0) break;
        }
    }
    dma_next(b);
    return rc;
}
int64_t rza_dma_next(rza_bus *b) { return b->d_next; }

void rza_dma_set(rza_bus *b, int n, int on, uint32_t base, int set, int64_t due)
{
    if (n < 0 || n >= 16) return;
    b->d_on[n] = (uint8_t)(on != 0); b->d_base[n] = base; b->d_set[n] = (uint8_t)(set & 1); b->d_due[n] = due;
}
void rza_dma_set_order(rza_bus *b, const int32_t *order, int k)
{
    b->d_norder = 0;
    for (int i = 0; i < k && i < 16; i++) if (order[i] >= 0 && order[i] < 16) b->d_order[b->d_norder++] = (uint8_t)order[i];
    dma_next(b);
}
void rza_dma_get(rza_bus *b, int n, int64_t *out)
{
    out[0] = b->d_on[n]; out[1] = b->d_set[n]; out[2] = b->d_due[n]; out[3] = b->d_base[n];
}
void rza_dma_config(rza_bus *b, uint32_t srcmask, double rate, uint32_t sink_limit, int check)
{
    b->d_srcmask = srcmask; b->d_rate = rate; b->d_check = check;
    if (sink_limit != b->t_cap) {                                     /* Python flushed the rings first */
        for (int i = 0; i < 6; i++) { free(b->t_ring[i]); b->t_ring[i] = NULL; b->t_head[i] = b->t_n[i] = 0; }
        b->t_cap = sink_limit;
    }
}
void rza_dma_set_callbacks(rza_bus *b, rza_dma_fn fn) { b->d_fn = fn; }
void rza_dma_set_mem(rza_bus *b, void *uc, rza_mrd_fn mrd, rza_mwr_fn mwr) { b->d_uc = uc; b->d_mrd = mrd; b->d_mwr = mwr; }
/* the transmit frames since the last take: order of first use (out_order, returns how many channels),
 * per channel the frames kept (n[ch]) and the total (total[ch]); take() copies a channel's frames out */
int rza_tx_pending(rza_bus *b, uint8_t *out_order, uint32_t *n, uint64_t *total)
{
    for (int i = 0; i < 6; i++) { n[i] = b->t_n[i]; total[i] = b->t_total[i]; }
    memcpy(out_order, b->t_order, (size_t)b->t_norder);
    return b->t_norder;
}
void rza_tx_take(rza_bus *b, int ch, uint8_t *out)
{
    uint32_t cap = b->t_cap;
    for (uint32_t i = 0; i < b->t_n[ch]; i++)
        memcpy(out + (size_t)i * 8, b->t_ring[ch] + (size_t)((b->t_head[ch] + i) % cap) * 8, 8);
}
void rza_tx_clear(rza_bus *b)
{
    for (int i = 0; i < 6; i++) { b->t_head[i] = b->t_n[i] = 0; b->t_total[i] = 0; b->t_touched[i] = 0; }
    b->t_norder = 0;
}
uint8_t *rza_dma_log(rza_bus *b, uint32_t *n) { *n = b->d_logn; return b->d_log; }
void rza_dma_log_clear(rza_bus *b) { b->d_logn = 0; }

/* ---- drawing images, a row at a time (vg.py; the same arithmetic) ---- */
static inline void put565(uint8_t *d, uint32_t r, uint32_t g, uint32_t b)
{
    uint32_t v = (r >> 3) << 11 | (g >> 2) << 5 | b >> 3;
    d[0] = (uint8_t)v; d[1] = (uint8_t)(v >> 8);
}
int rza_row_argb(uint8_t *dst, const uint8_t *src, const int32_t *gx, const int32_t *col, int n)
{
    int k = 0;
    for (int i = 0; i < n; i++) {
        const uint8_t *p = src + 4 * col[i];
        uint8_t *q = dst + 2 * gx[i];
        uint32_t b = p[0], g = p[1], r = p[2], a = p[3];
        if (!a) continue;
        if (a < 255) {
            uint32_t d = q[0] | (uint32_t)q[1] << 8;
            r = (r * a + (d >> 11 << 3) * (255 - a)) / 255;
            g = (g * a + ((d >> 5 & 63) << 2) * (255 - a)) / 255;
            b = (b * a + ((d & 31) << 3) * (255 - a)) / 255;
        }
        put565(q, r, g, b);
        k++;
    }
    return k;
}
int rza_row_grey(uint8_t *dst, const uint8_t *src, const int32_t *gx, const int32_t *col, int n)
{
    int k = 0;
    for (int i = 0; i < n; i++) {
        uint32_t v = src[col[i]];
        if (v) { put565(dst + 2 * gx[i], v, v, v); k++; }
    }
    return k;
}
