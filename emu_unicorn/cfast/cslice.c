// SPDX-License-Identifier: GPL-2.0-only
// C-2.2-1: the slice loop of UnicornMachine.run in C, and the MMIO callbacks
// that go straight into the C register space (tools/rza1h/c/rzabus.c).
//
// Same steps as UnicornMachine.run in emu_unicorn/run.py: emu_start(count=n),
// the WFE/WFI step-over, Bus.advance, the IRQ line, the IRQ entry (cexc.c, C-2.1),
// the adaptive slice length, the busy-wait skip (_mmio_read), the stall check.
// What is still Python (callbacks): Bus.advance + Bus.irq_line (one call per
// slice), the limit from Bus.next_event, and the hooks of the models that are
// not in C yet (called from rzabus.c).
//
// Built together with cexc.c and rzabus.c (one DLL); looks the Unicorn
// functions up in the unicorn.dll the Python package has already loaded.
#include "cexc.c"
#include "../../tools/rza1h/c/rzabus.h"

/* C-2.2-9 (measurement only): with -DCS_PROF the time (TSC ticks) of the parts of the slice
 * loop is counted in cs_prof[]: 0 emu_start (all), 1 emu_start calls, 2 MMIO callbacks (inside
 * emu_start), 3 MMIO callbacks (count), 4 rza_advance, 5 rest (Python), 6 rest_next (Python),
 * 7 gic_irq_line, 8 take, 9 cs_run, 10 reprotect (Python), 11 the rest of the loop,
 * 12/13 emu_start ticks/calls of the slices that ended with an error (WFE), 14/15 ended by a polled register;
 * 16..47: number of emu_start calls with n < 2^k instructions, 48..79: their instruction sum. */
#ifdef CS_PROF
#include <x86intrin.h>
uint64_t cs_prof[80];
EXPORT uint64_t *cs_prof_ptr(void) { return cs_prof; }
EXPORT uint64_t cs_tsc(void) { return __rdtsc(); }
#define PT() __rdtsc()
#define PADD(i, t0) (cs_prof[i] += __rdtsc() - (t0))
#define PCNT(i) (cs_prof[i]++)
#else
#define PT() 0
#define PADD(i, t0) ((void)(t0))
#define PCNT(i) ((void)0)
#endif

#ifdef CS_PROF
static uc_err (*p_ctl)(uc_engine *, uc_control_type, ...);
#endif
static uc_err (*p_emu_start)(uc_engine *, uint64_t, uint64_t, uint64_t, size_t);
static uc_err (*p_mem_read)(uc_engine *, uint64_t, void *, size_t);
static uc_err (*p_mem_write)(uc_engine *, uint64_t, const void *, size_t);
static uc_err (*p_mmio_map)(uc_engine *, uint64_t, uint64_t, void *, void *, void *, void *);

// Shared with Python (ctypes.Structure in cslice.py: keep the two in step).
typedef struct {
    uint64_t mmio_count, poll_skips, wait_hints, irqs_taken, tick_rest, done;
    uint64_t chain_h, ticks_now, poll_val;
    int32_t uc_err, error, reprotect, polling;
    int32_t skip_polls, poll_repeat, adaptive, chain_on;
    uint32_t ins_per_tick, max_chunk, pc_out, poll_addr, poll_size, poll_n;
    int32_t poll_valid, short_n, short_k, pad;      /* short_n, short_k: T-3 */
    uint64_t irqs_total;                             /* 3-4: interrupts taken, never reset (irqs_taken: per run) */
    int32_t asleep, press;                           /* standby (at_wfi below): the CPU sleeps at a WFI; call the
                                                      * machine's press function when it gets there */
} cs_shared;

typedef void (*rest_fn)(void);                                      // Bus._advance_rest (the models still in Python)
typedef int64_t (*rest_next_fn)(void);                              // Bus._next_event_rest (-1: none)
typedef void (*reprotect_fn)(void);
typedef void (*rest_part_fn)(int);                                  // C-2.2-14: Bus._rest_part(1 or 2; 3 with the C-2.3 DMA streams)

typedef struct cs cs_t;
typedef struct { cs_t *c; uint32_t base; } win_ctx;
struct cs {
    uc_engine *uc;
    rza_bus *bus;
    cexc_t *exc;
    cs_shared sh;
    rest_fn rest;
    rest_next_fn rest_next;
    reprotect_fn reprotect;
    rest_part_fn rest_part;
    reprotect_fn press;
    uint64_t sleep_mark;
    win_ctx wins[8];
    int nwin;
    /* C-2.9: Bus._next_event_rest kept while no Python code ran (rza_py_gen_ptr counts the calls from C
     * into Python; the slice loop's own calls below count too). rn_mode 0: always ask Python, 1: keep it,
     * 2: always ask and count the answers that differ from the kept one (rn_bad, the check) */
    int rn_mode, rn_valid;
    int64_t rn_gen, rn_val;
    uint64_t rn_calls, rn_hits, rn_bad;
    /* 2026-12-25: loops that wait on RAM or a timer (spin.c). ram: the machine's RAM (NULL: never). spin_next:
     * the last slice looked like such a loop; spin_skip / spin_back: slices to leave to Unicorn after a try
     * that got nowhere (doubling) */
    uint8_t *ram;
    uint32_t ram_base, ram_size;
    int spin_on, spin_next, spin_skip, spin_back;
    uint64_t spin_slices, spin_insns, spin_tries, wait_reads;      /* wait_reads: see waits_on */
};
#define PYGEN(c) (++*rza_py_gen_ptr((c)->bus))

EXPORT int cs_init(void)
{
    int missing = cexc_init();
    HMODULE m = GetModuleHandleA("unicorn.dll");
    if (!m) return 100;
#define GET(var, name) do { *(FARPROC *)&var = GetProcAddress(m, name); if (!var) missing++; } while (0)
    GET(p_emu_start, "uc_emu_start");
    GET(p_mem_read, "uc_mem_read");
    GET(p_mem_write, "uc_mem_write");
    GET(p_mmio_map, "uc_mmio_map");
#ifdef CS_PROF
    GET(p_ctl, "uc_ctl");
#endif
#undef GET
    return missing;
}

#ifdef CS_PROF
/* C-2.2-10 (measurement only): other ways to end a slice than emu_start(count=n).
 * cs_mode 0: count=n (the default way). 1: a UC_HOOK_BLOCK callback adds the instructions
 * of every block and calls uc_emu_stop once the sum reaches n (the C-2a method C), emu_start
 * with count 0. 2: the same hook counts but never stops (the slice ends where the firmware
 * ends it: WFE, a polled register, an error; cs_cap = a safety stop); the count of every
 * slice is recorded in cs_rec. 3: no hook, no count: replays the slices of a mode 2 run (the
 * time advance of slice i is cs_rec[i]); the firmware runs without any hook. */
static int cs_mode, cs_bhook_on;
static uint64_t cs_budget, cs_exec, cs_blocks, cs_distinct, cs_cap = 2000000, cs_cap_hits, cs_real;
static uint64_t *cs_rec, cs_rec_n, cs_rec_cap, cs_rec_i;
static uc_hook cs_bhook;
static uint64_t *cs_st, cs_st_cap, cs_st_n;      /* per slice: emu_start ticks, real insns, MMIO calls, end type, n */
#define BC_BITS 18
typedef struct { uint64_t key; uint32_t size, insns; } bc_t;
static bc_t bc[1u << BC_BITS];

static uint32_t bc_count(uc_engine *uc, uint64_t addr, uint32_t size)
{
    uint32_t cpsr = 0;
    p_reg_read(uc, UC_ARM_REG_CPSR, &cpsr);
    if (!(cpsr & 0x20)) return size / 4;
    uint8_t buf[4096];
    if (size > sizeof buf) size = sizeof buf;
    if (p_mem_read(uc, addr, buf, size) != UC_ERR_OK) return size / 2;
    uint32_t n = 0, off = 0;
    while (off + 1 < size) {
        uint16_t hw = (uint16_t)(buf[off] | (buf[off + 1] << 8));
        uint16_t top = hw >> 11;
        off += (top == 0x1D || top == 0x1E || top == 0x1F) ? 4 : 2;
        n++;
    }
    return n;
}

static void bblock_cb(uc_engine *uc, uint64_t addr, uint32_t size, void *ud)
{
    (void)ud;
    uint32_t h = (uint32_t)((addr * 0x9E3779B97F4A7C15ull) >> (64 - BC_BITS));
    for (uint32_t probe = 0; probe < (1u << BC_BITS); probe++) {
        bc_t *e = &bc[(h + probe) & ((1u << BC_BITS) - 1)];
        if (e->size == 0) {
            e->key = addr; e->size = size; e->insns = bc_count(uc, addr, size);
            cs_distinct++;
        }
        if (e->key == addr && e->size == size) { cs_exec += e->insns; break; }
    }
    cs_blocks++;
    if (cs_budget && cs_exec >= cs_budget) p_emu_stop(uc);
}

static void cs_apply_mode(uc_engine *uc)
{
    int want = (cs_mode == 1 || cs_mode == 2);
    if (want && !cs_bhook_on) {
        p_hook_add(uc, &cs_bhook, UC_HOOK_BLOCK, (void *)bblock_cb, NULL, 1, 0);
        p_ctl(uc, UC_CTL_WRITE(UC_CTL_TB_FLUSH, 0));
        cs_bhook_on = 1;
    } else if (!want && cs_bhook_on) {
        p_hook_del(uc, cs_bhook);
        p_ctl(uc, UC_CTL_WRITE(UC_CTL_TB_FLUSH, 0));
        cs_bhook_on = 0;
    }
}
EXPORT void cs_set_mode(int mode, uint64_t *rec, uint64_t cap, uint64_t n)
{
    cs_bhook_on = 0;                       /* a new machine: no hook yet */
    cs_mode = mode; cs_rec = rec; cs_rec_cap = cap; cs_rec_n = n; cs_rec_i = 0;
    cs_exec = cs_blocks = cs_distinct = cs_cap_hits = cs_real = 0;
    memset(bc, 0, sizeof bc);
}
EXPORT void cs_set_stats(uint64_t *p, uint64_t cap) { cs_st = p; cs_st_cap = cap; cs_st_n = 0; }
EXPORT uint64_t cs_variant_stat(int k)
{
    switch (k) { case 0: return cs_rec_n; case 1: return cs_blocks; case 2: return cs_distinct;
                 case 3: return cs_cap_hits; case 4: return cs_rec_i; case 5: return cs_real; case 6: return cs_st_n; }
    return 0;
}
#endif


/* Data registers whose read takes a byte or word out of a FIFO: SD_BUF0 of the SD host, SPDR of the
 * RSPI channels, SCFRDR of the SCIF channels. The stop that ends a slice at a polled register runs the
 * reading instruction again, which is harmless for a status register but drops a word here: with the SD
 * host read without DMA (a destination that is not word-aligned), 32 equal words in a row (black pixels
 * of the opening picture) lost one word, and the file read failed. Never counted as polling. */
static int fifo_read(uint32_t addr)
{
    if (addr == 0xE804E030u) return 1;
    if (addr >= 0xE800C804u && addr < 0xE800F000u && ((addr - 0xE800C804u) & 0x7FFu) == 0) return 1;
    if (addr >= 0xE8007014u && addr < 0xE800B000u && ((addr - 0xE8007014u) & 0x7FFu) == 0) return 1;
    return 0;
}

/* a timer's count or a port's pins: reads that spin.c can do */
static inline int waits_on(uint32_t addr) { return (addr & 0xFFFFFBFFu) == 0xFCFEC004u || (addr & 0xFFFFFFC0u) == 0xFCFE3200u; }

/* A register read by the CPU, with its counting; sh->polling is set when it ends the slice. */
static inline uint64_t bus_read(cs_t *c, uint32_t addr, uint32_t size)
{
    cs_shared *sh = &c->sh;
    sh->mmio_count++;
    c->wait_reads += waits_on(addr);
    uint64_t v = rza_read(c->bus, addr, size);
    if (sh->skip_polls && !fifo_read(addr)) {
        if (sh->poll_valid && sh->poll_addr == addr && sh->poll_size == size && sh->poll_val == v) {
            sh->poll_n++;
            if (sh->poll_n == (uint32_t)sh->poll_repeat) sh->polling = 1;
        } else {
            sh->poll_valid = 1; sh->poll_addr = addr; sh->poll_size = size; sh->poll_val = v;
            sh->poll_n = 1;
        }
    }
    return v;
}

static uint64_t mmio_read(uc_engine *uc, uint64_t off, unsigned size, void *ud)
{
    win_ctx *w = ud;
    cs_t *c = w->c;
    uint64_t pt = PT();
    uint64_t v = bus_read(c, w->base + (uint32_t)off, size);
    if (c->sh.polling || c->sh.error) p_emu_stop(uc);
    PADD(2, pt); PCNT(3);
    return v;
}

static void mmio_write(uc_engine *uc, uint64_t off, unsigned size, uint64_t value, void *ud)
{
    win_ctx *w = ud;
    cs_t *c = w->c;
    uint64_t pt = PT();
    c->sh.mmio_count++;
    c->sh.poll_valid = 0;
    rza_write(c->bus, w->base + (uint32_t)off, size, value);
    if (c->sh.error) p_emu_stop(uc);
    PADD(2, pt); PCNT(3);
}

EXPORT cs_t *cs_create(uc_engine *uc, rza_bus *bus)
{
    cs_t *c = calloc(1, sizeof *c);
    if (!c) return NULL;
    c->uc = uc;
    c->bus = bus;
    c->exc = cexc_install(uc);
    if (!c->exc) { free(c); return NULL; }
    rza_dma_set_mem(bus, uc, (rza_mrd_fn)p_mem_read, (rza_mwr_fn)p_mem_write);   /* C-2.3: DMA to RAM */
    return c;
}

EXPORT cs_shared *cs_shared_ptr(cs_t *c) { return &c->sh; }
/* C-2.9: the keeping of Bus._next_event_rest (see struct cs); out: calls, kept answers, differing answers */
EXPORT void cs_rest_next_mode(cs_t *c, int mode) { c->rn_mode = mode; c->rn_valid = 0; }
EXPORT void cs_rest_next_stats(cs_t *c, uint64_t *out) { out[0] = c->rn_calls; out[1] = c->rn_hits; out[2] = c->rn_bad; }
EXPORT cexc_t *cs_exc(cs_t *c) { return c->exc; }

EXPORT int cs_map(cs_t *c, uint32_t base, uint32_t size)
{
    if (c->nwin >= 8) return -1;
    win_ctx *w = &c->wins[c->nwin++];
    w->c = c;
    w->base = base;
    return p_mmio_map(c->uc, base, size, (void *)mmio_read, w, (void *)mmio_write, w);
}

EXPORT void cs_set_press(cs_t *c, reprotect_fn f) { c->press = f; }
EXPORT void cs_set_callbacks(cs_t *c, rest_fn a, rest_next_fn b, reprotect_fn r, rest_part_fn p)
{
    c->rest_part = p;
    c->rest = a;
    c->rest_next = b;
    c->reprotect = r;
}

#include "spin.c"
EXPORT void cs_set_ram(cs_t *c, uint8_t *ram, uint32_t base, uint32_t size) { c->ram = ram; c->ram_base = base; c->ram_size = size; }
EXPORT void cs_spin_mode(cs_t *c, int on) { c->spin_on = on; c->spin_next = c->spin_skip = 0; c->spin_back = 1; }
EXPORT void cs_spin_stats(cs_t *c, uint64_t *out) { out[0] = c->spin_tries; out[1] = c->spin_slices; out[2] = c->spin_insns; }
/* for the tests: run up to n instructions here, from and to Unicorn's registers */
EXPORT uint64_t cs_interp(cs_t *c, uint64_t n) { return spin_run(c, n); }

// Bus.next_event: the earliest of the C timers and the models still in Python (-1: none)
static int64_t next_event(cs_t *c)
{
    uint64_t pt = PT();
    int64_t a = rza_next_event(c->bus), b;
    int64_t g = *rza_py_gen_ptr(c->bus);
    int kept = c->rn_valid && c->rn_gen == g;
    c->rn_calls++;
    if (kept) c->rn_hits++;
    if (kept && c->rn_mode == 1) {
        b = c->rn_val;
    } else {
        b = c->rest_next();
        if (kept && c->rn_mode == 2 && b != c->rn_val) c->rn_bad++;
        c->rn_valid = !c->sh.error;
        c->rn_gen = *rza_py_gen_ptr(c->bus);
        c->rn_val = b;
    }
    PADD(6, pt);
    if (b >= 0 && (a < 0 || b < a)) a = b;
    return a;
}

// Size of the WFE/WFI at the PC (0 if it is something else), as UnicornMachine._wait_hint.
static int wait_hint(cs_t *c)
{
    uint32_t pc = 0, cpsr = 0;
    p_reg_read(c->uc, UC_ARM_REG_PC, &pc);
    p_reg_read(c->uc, UC_ARM_REG_CPSR, &cpsr);
    if (cpsr & 0x20) {
        uint16_t w;
        if (p_mem_read(c->uc, pc, &w, 2) != UC_ERR_OK) return 0;
        return (w == 0xBF20 || w == 0xBF30) ? 2 : 0;
    }
    uint32_t w;
    if (p_mem_read(c->uc, pc, &w, 4) != UC_ERR_OK) return 0;
    return (w & 0x0FFFFFFEu) == 0x0320F002u ? 4 : 0;
}

/* Software and deep standby (hardware manual 55, STBCR1 bit 7 STBY): the program sets STBY and executes a WFI;
 * the chip then sleeps until an interrupt. Unicorn steps over a WFI and ends emu_start there, so a slice that
 * ran one ends with the PC just behind it. With STBY set and no interrupt since the CPU fell asleep, the PC goes
 * back to the WFI: the rest of the slice is idle, and the next one starts at the WFI again. Without this a
 * switched-off radio ran round its standby loop all the time (the IC-7300: 0.009 of real time). No code hook at
 * the WFI's address: one UC_HOOK_CODE anywhere makes Unicorn count every instruction of the program by a call
 * (10 ns each instead of 0.3-1; the main screen ran at 1.7 instead of 3.0). */
#define STBCR1 0xFCFE0020u
static void at_wfi(cs_t *c)
{
    cs_shared *sh = &c->sh;
    uint32_t pc = 0, cpsr = 0, w = 0;
    p_reg_read(c->uc, UC_ARM_REG_PC, &pc);
    p_reg_read(c->uc, UC_ARM_REG_CPSR, &cpsr);
    uint32_t size = (cpsr & 0x20) ? 2 : 4;
    if (p_mem_read(c->uc, pc - size, &w, size) != UC_ERR_OK) return;
    if (size == 2 ? w != 0xBF30 : (w & 0x0FFFFFFFu) != 0x0320F003u) return;
    if (sh->press) {                                    /* the user presses POWER now: the key's interrupt wakes it */
        sh->press = 0;
        PYGEN(c); c->press();
    } else if ((sh->asleep && sh->irqs_total != c->sleep_mark) || rza_gic_irq_line(c->bus)) {
        sh->asleep = 0;                                 /* woken: the program goes on behind the WFI */
        return;
    } else sh->polling = 1;                             /* the rest of the slice is idle time */
    pc = (pc - size) | (size == 2);
    p_reg_write(c->uc, UC_ARM_REG_PC, &pc);
    sh->asleep = 1;
    c->sleep_mark = sh->irqs_total;
}

#define NREG 13
static const int GP[NREG] = {
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R4, UC_ARM_REG_R5,
    UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11,
    UC_ARM_REG_R12};
typedef struct { uint32_t v[NREG + 2]; } snap_t;

static int distinct_le3(const snap_t *h, int n)
{
    int d = 0;
    for (int i = 0; i < n; i++) {
        int seen = 0;
        for (int j = 0; j < i && !seen; j++) seen = memcmp(&h[i], &h[j], sizeof(snap_t)) == 0;
        if (!seen && ++d > 3) return 0;
    }
    return 1;
}

static uint64_t mix(uint64_t h, uint64_t v) { return (h ^ v) * 0x100000001B3ull; }

// Status: 0 step limit, 1 stalled, 2 Unicorn error (sh->uc_err), 3 Python error (sh->error).
EXPORT int cs_run(cs_t *c, uint64_t steps, uint32_t pc, uint64_t chunk, uint64_t stall_chunks)
{
    cs_shared *sh = &c->sh;
    uc_engine *uc = c->uc;
    uint64_t done = 0, span = chunk, slices = 0;
    uint32_t cpsr = 0;
    int status = 0;
    snap_t hist[64];
    int nh = 0, cap = (int)(stall_chunks / 8);
    if (cap > 62) cap = 62;
    p_reg_read(uc, UC_ARM_REG_CPSR, &cpsr);
    sh->wait_hints = 0;
    sh->irqs_taken = 0;
    c->rn_valid = 0;                         /* C-2.9: Python ran between the runs */
    int budget = 0, short_next = 0;
    uint32_t pc_end = pc;
    c->spin_next = 0;
    uint64_t pt_run = PT();
#ifdef CS_PROF
    cs_apply_mode(uc);
#endif
    while (done < steps) {
        uint64_t n = span < steps - done ? span : steps - done;
        if (span > chunk) {
            int64_t nxt = next_event(c);
            if (nxt >= 0 && !sh->error) {
                int64_t lim = (nxt - rza_now(c->bus)) * (int64_t)sh->ins_per_tick;
                if (lim < (int64_t)chunk) lim = (int64_t)chunk;
                if ((uint64_t)lim < n) n = (uint64_t)lim;
            }
        }
        int was_short = short_next;
        if (short_next && (uint64_t)sh->short_n < n) n = (uint64_t)sh->short_n;
        uint64_t mmio0 = sh->mmio_count, irq0 = sh->irqs_taken, waits0 = c->wait_reads;
        sh->polling = 0;
        sh->poll_valid = 0;
        uint64_t pt = PT();
        uc_err err = UC_ERR_OK;
#ifdef CS_PROF
        if (cs_mode) {
        size_t ucount = (size_t)n;
        if (cs_mode == 1) { cs_budget = n; cs_exec = 0; ucount = 0; }
        else if (cs_mode == 2) { cs_budget = cs_cap; cs_exec = 0; ucount = 0; }
        else if (cs_mode == 3) {
            if (cs_rec_i >= cs_rec_n) { sh->uc_err = -1; status = 2; break; }
            n = cs_rec[2 * cs_rec_i++]; ucount = 0;
        }
        err = p_emu_start(uc, pc | ((cpsr & 0x20) ? 1u : 0u), 0xFFFFFFFFull, 0, ucount);
        if (cs_mode == 1 || cs_mode == 2) {
            /* the time advance n stays what the loop asked for (a slice that ends at a WFE or a
             * polled register leaves the rest of n as idle time, as with count=); a slice that ran
             * longer than n (mode 2) advances by what it ran */
            cs_real += cs_exec;
            if (cs_mode == 2) {
                if (cs_exec > n) n = cs_exec;
                if (cs_exec >= cs_cap) cs_cap_hits++;
                if (cs_rec_i < cs_rec_cap) { cs_rec[2 * cs_rec_i] = n; cs_rec[2 * cs_rec_i + 1] = cs_exec; cs_rec_i++; }
                cs_rec_n = cs_rec_i;
            }
        }
        } else
#endif
        {
        uint64_t ran = 0;
        if (c->spin_next && c->spin_on) {                  /* a loop that waits on RAM or a timer? (spin.c) */
            if (c->spin_skip) c->spin_skip--;
            else {
                ran = spin_run(c, n);
                c->spin_tries++;
                c->spin_insns += ran;
                if (ran * 8 >= n) { c->spin_slices++; c->spin_back = 1; }
                else { c->spin_skip = c->spin_back; if (c->spin_back < 64) c->spin_back *= 2; }
                if (ran) { p_reg_read(uc, UC_ARM_REG_PC, &pc); p_reg_read(uc, UC_ARM_REG_CPSR, &cpsr); }
            }
        }
        if (ran < n)
            err = p_emu_start(uc, pc | ((cpsr & 0x20) ? 1u : 0u), 0xFFFFFFFFull, 0, (size_t)(n - ran));
        }
        PADD(0, pt); PCNT(1);
#ifdef CS_PROF
        { uint64_t dt = __rdtsc() - pt;     /* by how the slice ended: 12/13 error (WFE), 14/15 polled register */
          if (err != UC_ERR_OK) { cs_prof[12] += dt; cs_prof[13]++; }
          else if (sh->polling) { cs_prof[14] += dt; cs_prof[15]++; }
          if (cs_st && cs_st_n < cs_st_cap) {
              uint64_t *q = &cs_st[5 * cs_st_n++];
              q[0] = dt; q[1] = cs_exec; q[2] = sh->mmio_count - mmio0; q[3] = err != UC_ERR_OK ? 1 : sh->polling ? 2 : 0; q[4] = n;
          } }
#endif
#ifdef CS_PROF
        { int k = 0; while (k < 31 && (n >> k) > 1) k++; cs_prof[16 + k]++; cs_prof[48 + k] += n; }
#endif
        if (err != UC_ERR_OK) {
            int size = 0;
            if (err == UC_ERR_INSN_INVALID) size = wait_hint(c);
            if (!size && err == UC_ERR_INSN_INVALID && cexc_vfp_off(uc)) {
                cexc_take_undef(c->exc);              /* MODEL_VERSION 15: a VFP instruction with the VFP off */
                size = -1;
            }
            if (!size) { sh->uc_err = (int32_t)err; status = 2; break; }
            if (size > 0) {
                uint32_t p;
                p_reg_read(uc, UC_ARM_REG_PC, &p);
                p += (uint32_t)size;
                p_reg_write(uc, UC_ARM_REG_PC, &p);
                sh->wait_hints++;
            }
        }
        if (err == UC_ERR_OK && !sh->polling && !sh->error && (rza_get(c->bus, STBCR1, 1) & 0x80)) at_wfi(c);
        if (sh->error) { status = 3; break; }
        if (sh->polling) sh->poll_skips++;
        if (sh->reprotect) {
            sh->reprotect = 0;
            uint64_t pr = PT();
            PYGEN(c); c->reprotect();
            PADD(10, pr);
        }
        done += n;
        uint64_t t = sh->tick_rest + n;
        sh->tick_rest = t % sh->ins_per_tick;
        uint64_t pa = PT();
        rza_advance(c->bus, (int64_t)(t / sh->ins_per_tick));      // OSTM, MTU2 (C), then the rest (Python)
        PADD(4, pa);
        pa = PT();
        {   /* C-2.2-14: the Python callback only when a gate has to run; the FIFO update (C) in its place */
            rza_bus *gb = c->bus;
            int sp = rza_gate_split(gb);
            if (sp < 0 || rza_gate_check(gb)) { PYGEN(c); c->rest(); }
            else {
                rza_gate_pre_run(gb);                      /* C-2.9 stage 4: the panel (C) */
                if (rza_gate_part(gb, rza_gate_pre(gb), sp)) { PYGEN(c); c->rest_part(1); }
                if (!sh->error) {
                    rza_fifo_update(gb);
                    int sp2 = rza_gate_split2(gb);           /* C-2.3: the DMA streams after part 2 */
                    if (sp2 < 0) {
                        if (rza_gate_part(gb, sp, rza_ngate(gb))) { PYGEN(c); c->rest_part(2); }
                    } else {
                        if (rza_gate_part(gb, sp, sp2)) { PYGEN(c); c->rest_part(2); }
                        if (!sh->error) {
                            rza_dma_update(gb);
                            if (!sh->error && rza_gate_part(gb, sp2, rza_ngate(gb))) { PYGEN(c); c->rest_part(3); }
                        }
                    }
                }
            }
        }
        PADD(5, pa);
        pa = PT();
        uint32_t irq = rza_gic_irq_line(c->bus);
        PADD(7, pa);
        if (sh->error) { status = 3; break; }
        p_reg_read(uc, UC_ARM_REG_CPSR, &cpsr);
        uint32_t taken = 0;
        if (irq && !(cpsr & 0x80)) {
            uint64_t pk = PT();
            take(c->exc, 5);
            PADD(8, pk);
            p_reg_read(uc, UC_ARM_REG_CPSR, &cpsr);
            sh->irqs_taken++;
            sh->irqs_total++;
            taken = 1;
        }
        uint32_t pc_was = pc_end;
        p_reg_read(uc, UC_ARM_REG_PC, &pc);
        pc_end = pc;
        /* two slices ended at the same place, with no register used but a timer's or a port's, and no WFE */
        c->spin_next = sh->mmio_count - mmio0 == c->wait_reads - waits0 && err == UC_ERR_OK && !taken && !sh->polling
                       && (sh->mmio_count == mmio0 ? pc - pc_was + 64 < 128 : pc - pc_was + 256 < 512);
        /* T-3: after an interrupt was taken, another one that waits only for this handler to end
         * (or for IRQ to be unmasked) is looked at again soon, not at the end of a long slice */
        if (taken) budget = sh->short_k;
        short_next = 0;
        if (budget > 0 && sh->short_n > 0 && rza_gic_waiting(c->bus)) { short_next = 1; budget--; }
        if (sh->chain_on) {
            uint64_t h = sh->chain_h;
            h = mix(h, (uint64_t)rza_now(c->bus));
            h = mix(h, pc);
            h = mix(h, irq ? 1 : 0);
            h = mix(h, taken);
            sh->chain_h = h;
        }
        /* After a short slice the length starts at `chunk` again: the short ones run in an interrupt's handler, and
         * a handler that touches no peripheral for a while (the IC-9700's timer interrupt copies RAM) is not quiet
         * time. Doubled over eight of them, the next slice went past the time the handler then wrote for its next
         * interrupt, and the timer came one round of its counter (2 ms) late: the program's milliseconds ran at 65 % */
        if (was_short) {
            span = chunk;
        } else if (sh->adaptive && sh->mmio_count == mmio0 && sh->irqs_taken == irq0) {
            span *= 2;
            if (span > sh->max_chunk) span = sh->max_chunk;
        } else {
            span = chunk;
        }
        slices++;
        if (slices % 8) continue;
        snap_t s;
        s.v[0] = pc;
        s.v[1] = (uint32_t)sh->irqs_taken;
        for (int i = 0; i < NREG; i++) p_reg_read(uc, GP[i], &s.v[2 + i]);
        hist[nh++] = s;
        if (nh > cap) {                      // history.pop(0), then len(set(history)) <= 3
            memmove(&hist[0], &hist[1], (size_t)(nh - 1) * sizeof(snap_t));
            nh--;
            if (distinct_le3(hist, nh)) { status = 1; break; }
        }
    }
    sh->done = done;
    PADD(9, pt_run);
    p_reg_read(uc, UC_ARM_REG_PC, &sh->pc_out);
    return status;
}
