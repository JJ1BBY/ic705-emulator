// SPDX-License-Identifier: GPL-2.0-only
// The sub-CPU emulator in C (emu_unicorn/subcpu.py, emu_unicorn/sublink.py, notes/sub-cpu-in-tools.md
// 3.2, 3.6, 3.8): the instruction count and the idle skip (block hook), exception entry and return,
// the MMIO windows to the peripheral models of tools/stm32l0/c (MIT, compiled into this DLL), the run
// loop (SubCpu.run) and the link to the main CPU (SubCpuLink.update), which the main's C slice loop
// runs as a gate without Python (rzabus rza_gate_set_ext).
//
// SubCpu counted the instructions it ran with a Python block hook (size / 2 per basic block,
// Thumb) and limited a run with emu_start(count=n), which makes Unicorn call a counting hook at
// every instruction. Here the block hook is in C: it adds the same size / 2 (at least 1) and stops
// the emulation once the limit is reached, so no per-instruction hook is needed. A run may go past
// the limit by the rest of one basic block.
//
// It calls Unicorn, so it lives in emu_unicorn/ (GPL-2.0-only); like cexc.c it looks the
// functions up in the unicorn.dll that the Python package has already loaded.
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>
#include <unicorn/unicorn.h>
#include "stm32l0.h"                 // tools/stm32l0/c (MIT): the peripheral models, built into this DLL

#define EXPORT __declspec(dllexport)

static uc_err (*p_emu_stop)(uc_engine *);
static uc_err (*p_hook_add)(uc_engine *, uc_hook *, int, void *, void *, uint64_t, uint64_t, ...);
static uc_err (*p_hook_del)(uc_engine *, uc_hook);
static uc_err (*p_reg_read)(uc_engine *, int, void *);
static uc_err (*p_reg_read_batch)(uc_engine *, int *, void **, int);
static uc_err (*p_reg_write)(uc_engine *, int, const void *);
static uc_err (*p_mem_write)(uc_engine *, uint64_t, const void *, uint64_t);
static uc_err (*p_emu_start)(uc_engine *, uint64_t, uint64_t, uint64_t, size_t);
static uc_err (*p_mem_read)(uc_engine *, uint64_t, void *, uint64_t);
static uc_err (*p_mmio_map)(uc_engine *, uint64_t, size_t, void *, void *, void *, void *);

EXPORT int subfast_init(void)
{
    HMODULE m = GetModuleHandleA("unicorn.dll");
    if (!m) return 100;
    int missing = 0;
#define GET(var, name) do { *(FARPROC *)&var = GetProcAddress(m, name); if (!var) missing++; } while (0)
    GET(p_emu_stop, "uc_emu_stop");
    GET(p_hook_add, "uc_hook_add");
    GET(p_hook_del, "uc_hook_del");
    GET(p_mmio_map, "uc_mmio_map");
    GET(p_reg_read, "uc_reg_read");
    GET(p_reg_read_batch, "uc_reg_read_batch");
    GET(p_mem_read, "uc_mem_read");
    GET(p_reg_write, "uc_reg_write");
    GET(p_mem_write, "uc_mem_write");
    GET(p_emu_start, "uc_emu_start");
#undef GET
    return missing;
}

// ---- the idle skip -----------------------------------------------------------------------------------
// At the main screen the sub-CPU never sleeps: its main loop polls the GPIO inputs, about 470
// instructions a round, 16 million a second (notes/sub-cpu-in-tools.md 3.5). Between two events (an
// exception, an access of a peripheral other than a GPIO read, a change of an input) every round is
// the same. The block hook finds that out by itself, without knowing the firmware:
//
//   - after an event (`dirty`, set by Python and cleared here) it copies the registers and the RAM at
//     the next block in thread mode (the anchor);
//   - when the anchor comes again with the same registers and RAM, and nothing has set `dirty` in
//     between, the CPU is in a loop that cannot leave by itself: its only inputs are GPIO reads
//     answered from the C copy (gpio_read below), and a change of that copy sets `dirty`. The number
//     of instructions between the two visits is the period;
//   - from then on, at a visit of the anchor in that state, whole periods are added to the count up
//     to the run's limit without being executed. The rest (less than a period) is executed, so the
//     run ends at the same instruction as without the skip.
//
// If the anchor does not come again within `bound` instructions (it was taken on a path that is not
// the loop, or the loop still changes state), a new anchor is taken with twice the bound, up to
// SKIP_MAX_BOUND; then it waits for the next event.
#define RAM_BASE 0x20000000u
#define RAM_SIZE 0x2000u
#define NREG 18
#define SKIP_FIRST_BOUND 1024
#define SKIP_MAX_BOUND 16384

typedef struct {
    uint64_t executed;      // instructions counted since the caller last set it (skipped ones too)
    uint64_t limit;         // stop once executed reaches this
    uc_engine *uc;
    uc_hook hook;
    int32_t skip_on;        // Python: the idle skip is enabled
    int32_t dirty;          // Python: an event since the last block (see above)
    int32_t probe;          // Python: thread mode (no exception being handled)
    int32_t have;           // an anchor is held
    int32_t period_known;   // the anchor came again in the same state
    int32_t pad;
    uint64_t total;         // instructions counted, never reset
    uint64_t anchor, snap_total, period, bound;
    uint64_t skipped, matches, snapshots;     // statistics
    uint32_t primask, pad2;                   // PRIMASK after the last subfast_run
    struct subcpu *owner;                     // the run loop whose books an exception return keeps
    uc_hook ret_hook;
    uint32_t ret_pc;                          // where the last exception return goes
    int32_t ret_stop;                         // the run was stopped at that return
    uint64_t ret_addr;                        // our exception return address (not counted)
    uint8_t *ramp;                            // the RAM itself (mapped by pointer), or NULL: uc_mem_read
    uint32_t regs[NREG];
    uint8_t ram[RAM_SIZE], tmp[RAM_SIZE];
} subfast_t;

static int REG_IDS[NREG] = {
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6,
    UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_R12,
    UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_XPSR, UC_ARM_REG_PRIMASK, UC_ARM_REG_CONTROL,
};

static int read_regs(subfast_t *c, uint32_t *out)
{
    void *ptrs[NREG];
    for (int i = 0; i < NREG; i++) { out[i] = 0; ptrs[i] = &out[i]; }
    return p_reg_read_batch(c->uc, REG_IDS, ptrs, NREG) == UC_ERR_OK;
}

static void take_anchor(subfast_t *c, uint64_t addr)
{
    c->have = 0;
    c->period_known = 0;
    if (!read_regs(c, c->regs)) return;
    if (c->ramp) memcpy(c->ram, c->ramp, RAM_SIZE);
    else if (p_mem_read(c->uc, RAM_BASE, c->ram, RAM_SIZE) != UC_ERR_OK) return;
    c->anchor = addr;
    c->snap_total = c->total;
    c->have = 1;
    c->snapshots++;
}

static int same_state(subfast_t *c)
{
    uint32_t r[NREG];
    if (!read_regs(c, r) || memcmp(r, c->regs, sizeof r)) return 0;
    if (c->ramp) return memcmp(c->ramp, c->ram, RAM_SIZE) == 0;
    if (p_mem_read(c->uc, RAM_BASE, c->tmp, RAM_SIZE) != UC_ERR_OK) return 0;
    return memcmp(c->tmp, c->ram, RAM_SIZE) == 0;
}

static void idle_skip(subfast_t *c, uint64_t addr)
{
    if (c->dirty) {
        c->dirty = 0;
        c->have = 0;
        c->period_known = 0;
        c->bound = SKIP_FIRST_BOUND;
    }
    if (!c->have) {
        if (c->bound <= SKIP_MAX_BOUND) take_anchor(c, addr);
        return;
    }
    if (c->period_known && c->executed + c->period > c->limit)
        return;                              // less than a period left in this run: nothing to skip
    // (the anchor is looked at before its block is counted: `total - snap_total` is one whole round)
    if (addr == c->anchor && same_state(c)) {
        if (!c->period_known) {
            c->period = c->total - c->snap_total;
            c->period_known = 1;
        }
        c->matches++;
        if (c->period && c->executed < c->limit) {
            uint64_t n = (c->limit - c->executed) / c->period * c->period;
            c->executed += n;
            c->total += n;
            c->skipped += n;
        }
        return;
    }
    if (!c->period_known && c->total - c->snap_total > c->bound) {
        c->bound *= 2;
        if (c->bound <= SKIP_MAX_BOUND) take_anchor(c, addr);
        else c->have = 0;
    }
}

// A block whose hook stops the emulation is not executed (measured: work/subcpu/cnt.py). So the limit
// is looked at before the block is counted: once it is reached the run stops here, and this block is
// counted (and looked at by the idle skip) when the next run executes it. Each run executes at least
// its first block, and the count is what was executed. (Before 2026-12-10 the block was counted, then
// the run stopped: every run counted one block it did not execute, and a run whose limit was smaller
// than its first block executed nothing; the idle skip then took a run restarting at the same block
// for a loop.) The block at our exception return address is not counted (the return hook pops the
// frame before any of it runs).
static void on_block(uc_engine *uc, uint64_t addr, uint32_t size, void *user)
{
    subfast_t *c = (subfast_t *)user;
    if (c->executed >= c->limit) {
        p_emu_stop(uc);
        return;
    }
    if (addr == c->ret_addr)
        return;
    if (c->skip_on && c->probe)
        idle_skip(c, addr);
    uint64_t n = size / 2 ? size / 2 : 1;
    c->executed += n;
    c->total += n;
}

EXPORT subfast_t *subfast_install(uc_engine *uc)
{
    subfast_t *c = (subfast_t *)calloc(1, sizeof *c);
    if (!c) return NULL;
    c->uc = uc;
    c->limit = UINT64_MAX;
    c->dirty = 1;
    c->bound = SKIP_FIRST_BOUND;
    if (p_hook_add(uc, &c->hook, UC_HOOK_BLOCK, (void *)on_block, c, 1, 0) != UC_ERR_OK) {
        free(c);
        return NULL;
    }
    return c;
}

// One run: at most about n instructions from pc (the block hook stops it; a WFI / WFE or the return
// address of an exception ends it earlier). Returns the PC it stopped at (Thumb bit set); *err = the
// uc_err. As SubCpu.run did with emu_start and reg_read, in one call.
EXPORT uint32_t subfast_run(subfast_t *c, uint32_t pc, uint64_t n, int32_t probe, int32_t *err)
{
    uint32_t r = 0, pm = 0;
    c->executed = 0;
    c->limit = n;
    c->probe = probe;
    c->ret_stop = 0;
    *err = (int32_t)p_emu_start(c->uc, pc, 0, 0, 0);
    p_reg_read(c->uc, UC_ARM_REG_PC, &r);
    if (c->ret_stop) r = c->ret_pc;
    p_reg_read(c->uc, UC_ARM_REG_PRIMASK, &pm);
    c->primask = pm & 1;
    return r | 1;
}

// Exception entry and return as SubCpu._enter / _return (an 8-word frame; LR = our return address
// instead of an EXC_RETURN value). Both return the new PC (Thumb bit set).
static const int FRAME_REGS[6] = { UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R12, UC_ARM_REG_LR };

EXPORT uint32_t subfast_enter(subfast_t *c, uint32_t exc, uint32_t vec_addr, uint32_t pc, uint32_t ret)
{
    uc_engine *uc = c->uc;
    uint32_t f[8], xpsr = 0, sp = 0, vec = 0, v;
    for (int i = 0; i < 6; i++) { f[i] = 0; p_reg_read(uc, FRAME_REGS[i], &f[i]); }
    p_reg_read(uc, UC_ARM_REG_XPSR, &xpsr);
    p_reg_read(uc, UC_ARM_REG_SP, &sp);
    uint32_t pad = sp & 4;
    sp = sp - 32 - pad;
    f[6] = pc & ~1u;
    f[7] = (xpsr | 1u << 24) | (pad ? 1u << 9 : 0);
    p_mem_write(uc, sp, f, 32);
    p_reg_write(uc, UC_ARM_REG_SP, &sp);
    v = ret | 1;
    p_reg_write(uc, UC_ARM_REG_LR, &v);
    v = (xpsr & ~0x1FFu) | exc | 1u << 24;
    p_reg_write(uc, UC_ARM_REG_XPSR, &v);
    p_mem_read(uc, vec_addr, &vec, 4);
    c->dirty = 1;
    return vec | 1;
}

EXPORT uint32_t subfast_return(subfast_t *c)
{
    uc_engine *uc = c->uc;
    uint32_t f[8] = {0}, sp = 0, v;
    p_reg_read(uc, UC_ARM_REG_SP, &sp);
    p_mem_read(uc, sp, f, 32);
    for (int i = 0; i < 6; i++) p_reg_write(uc, FRAME_REGS[i], &f[i]);
    sp += 32 + ((f[7] >> 9 & 1) ? 4 : 0);
    p_reg_write(uc, UC_ARM_REG_SP, &sp);
    v = f[7] & ~(1u << 9);
    p_reg_write(uc, UC_ARM_REG_XPSR, &v);
    c->dirty = 1;
    return f[6] | 1;
}

static int32_t books_return(struct subcpu *s);

// The return address of our exception frames (SubCpu.RETURN) is reached: pop the frame here and go
// on in the same run. The run loop keeps the books (books_return: the list of active exceptions,
// NVIC): bit 0 of its answer = stop the run (another exception may have to be taken now), bit 1 =
// thread mode.
static void on_return(uc_engine *uc, uint64_t addr, uint32_t size, void *user)
{
    subfast_t *c = (subfast_t *)user;
    (void)addr; (void)size;
    uint32_t pc = subfast_return(c);
    int32_t r = c->owner ? books_return(c->owner) : 1;
    c->probe = r >> 1 & 1;
    c->ret_pc = pc;
    if (r & 1) {
        c->ret_stop = 1;
        p_emu_stop(uc);
    } else {
        p_reg_write(uc, UC_ARM_REG_PC, &pc);
    }
}

static int subfast_hook_return(subfast_t *c, uint64_t addr)
{
    c->ret_addr = addr;
    return p_hook_add(c->uc, &c->ret_hook, UC_HOOK_CODE, (void *)on_return, c, addr, addr + 1) == UC_ERR_OK ? 0 : 1;
}

EXPORT void subfast_remove(subfast_t *c)
{
    if (!c) return;
    p_hook_del(c->uc, c->hook);
    if (c->ret_hook) p_hook_del(c->uc, c->ret_hook);
    free(c);
}


// ==== the whole sub-CPU in C (notes/sub-cpu-in-tools.md 3.8) ========================================
// The peripherals are the C models of tools/stm32l0/c/stm32l0.c (l0_bus); the run loop below is
// SubCpu.run of emu_unicorn/subcpu.py; the link further below is SubCpuLink.update of
// emu_unicorn/sublink.py. Python keeps them as the reference (IC705_SUB_C=0) and sees this state
// through ctypes (tools/stm32l0/cbus.py, SubCpu, SubCpuLink).

// the run loop's state (SubCpu's attributes); int64 words for Python
enum { C_PC, C_SLEEPING, C_PRECISE, C_STEPS, C_EXECUTED, C_PM /* -1: read PRIMASK */, C_NACTIVE, C_RETURN,
       C_SLICE, C_ERR, C_ACTIVE, C_ACTIVE_MAX = 32, C_N = C_ACTIVE + C_ACTIVE_MAX };

typedef struct subcpu {
    int64_t v[C_N];
    subfast_t *f;
    l0_bus *bus;
    struct win { struct subcpu *s; uint64_t base; } win[3];
} subcpu_t;

#define GPIO_BASE 0x50000000u

// The MMIO windows: every access goes to the C models. As before (when Python had the models), an
// access is an event for the idle skip (`dirty`) except a read of a GPIO port A-D, H and a word write
// to its ODR / BSRR / BRR that leaves ODR as it is (dropped: the model would change nothing).
static inline int gpio_port(uint64_t addr)
{
    if (addr < GPIO_BASE || addr >= GPIO_BASE + 0x2000) return -1;
    uint32_t page = (uint32_t)(addr - GPIO_BASE) >> 10;
    return page < 4 ? (int)page : page == 7 ? 4 : -1;
}

static uint64_t win_read(uc_engine *uc, uint64_t off, unsigned size, void *user)
{
    struct win *w = (struct win *)user;
    uint64_t addr = w->base + off;
    (void)uc;
    if (gpio_port(addr) < 0) w->s->f->dirty = 1;
    return l0_read(w->s->bus, (uint32_t)addr, size);
}

static void win_write(uc_engine *uc, uint64_t off, unsigned size, uint64_t value, void *user)
{
    struct win *w = (struct win *)user;
    subcpu_t *s = w->s;
    uint64_t addr = w->base + off;
    int port = gpio_port(addr);
    (void)uc;
    if (port >= 0 && size == 4 && (addr & 3) == 0) {
        uint32_t word = (uint32_t)(addr & 0x3FF) >> 2;
        uint32_t odr = (uint32_t)l0_scalars(s->bus)[L0_GPIO + G_N * port + G_ODR], v = (uint32_t)value, n;
        int known = 1;
        if (word == 5) n = v & 0xFFFF;                                   // ODR
        else if (word == 6) n = (odr | (v & 0xFFFF)) & ~(v >> 16);       // BSRR
        else if (word == 10) n = odr & ~(v & 0xFFFF);                    // BRR
        else known = 0;
        if (known && n == odr) return;
    }
    s->f->dirty = 1;
    l0_write(s->bus, (uint32_t)addr, size, value);
}

// DMA to and from memory (tools/stm32l0 Dma through the l0_bus's functions)
static int mem_rd(void *ctx, uint32_t addr, uint8_t *buf, uint32_t n)
{
    return p_mem_read(((subcpu_t *)ctx)->f->uc, addr, buf, n) != UC_ERR_OK;
}
static int mem_wr(void *ctx, uint32_t addr, uint8_t *buf, uint32_t n)
{
    return p_mem_write(((subcpu_t *)ctx)->f->uc, addr, buf, n) != UC_ERR_OK;
}

// The sub-CPU: the counting block hook (subfast_t), the exception return hook at `ret`, the C models
// and their windows. ramp: the RAM, mapped by pointer (the idle skip compares it).
EXPORT subcpu_t *subcpu_create(uc_engine *uc, uint8_t *ramp, uint32_t ret, int32_t skip_on, int64_t slice)
{
    subcpu_t *s = (subcpu_t *)calloc(1, sizeof *s);
    if (!s) return NULL;
    s->bus = l0_new();
    s->f = subfast_install(uc);
    if (!s->bus || !s->f) goto fail;
    s->f->ramp = ramp;
    s->f->skip_on = skip_on;
    s->f->owner = s;
    if (subfast_hook_return(s->f, ret)) goto fail;
    l0_set_mem(s->bus, mem_rd, mem_wr, s, &s->f->dirty);
    static const uint64_t W[3][2] = { {0x40000000, 0x30000}, {GPIO_BASE, 0x2000}, {0xE0000000, 0x100000} };
    for (int i = 0; i < 3; i++) {
        s->win[i].s = s;
        s->win[i].base = W[i][0];
        if (p_mmio_map(uc, W[i][0], (size_t)W[i][1], (void *)win_read, &s->win[i], (void *)win_write, &s->win[i]) != UC_ERR_OK)
            goto fail;
    }
    s->v[C_PM] = -1;
    s->v[C_RETURN] = ret;
    s->v[C_SLICE] = slice;
    return s;
fail:
    if (s->f) subfast_remove(s->f);
    l0_free(s->bus);
    free(s);
    return NULL;
}

EXPORT int64_t *subcpu_state(subcpu_t *s) { return s->v; }
EXPORT l0_bus *subcpu_bus(subcpu_t *s) { return s->bus; }
EXPORT subfast_t *subcpu_fast(subcpu_t *s) { return s->f; }

// SubCpu._c_return: the books of an exception return (see on_return)
static int32_t books_return(subcpu_t *s)
{
    int64_t *v = s->v;
    int exc = v[C_NACTIVE] > 0 ? (int)v[C_ACTIVE + --v[C_NACTIVE]] : 0;
    l0_returned(s->bus, exc);
    return (l0_next_exception(s->bus) >= 0 ? 1 : 0) | (v[C_NACTIVE] ? 0 : 2);
}

static int primask(subcpu_t *s)
{
    if (s->v[C_PM] >= 0) return (int)s->v[C_PM];
    uint32_t pm = 0;
    p_reg_read(s->f->uc, UC_ARM_REG_PRIMASK, &pm);
    return (int)(pm & 1);
}

// SubCpu._maybe_take and _enter
static int maybe_take(subcpu_t *s)
{
    int64_t *v = s->v;
    l0_bus *b = s->bus;
    int exc = l0_next_exception(b);
    if (exc < 0 || primask(s)) return 0;
    if (v[C_NACTIVE] && l0_exception_priority(b, exc) >= l0_exception_priority(b, (int)v[C_ACTIVE + v[C_NACTIVE] - 1]))
        return 0;
    if (v[C_NACTIVE] >= C_ACTIVE_MAX) { v[C_ERR] = -2; return 0; }
    uint32_t vtor = (uint32_t)l0_scalars(b)[L0_NV_VTOR];
    v[C_PC] = subfast_enter(s->f, (uint32_t)exc, vtor + 4u * (uint32_t)exc, (uint32_t)v[C_PC], (uint32_t)v[C_RETURN]);
    l0_taken(b, exc);
    v[C_ACTIVE + v[C_NACTIVE]++] = exc;
    v[C_SLEEPING] = 0;
    return 1;
}

static int at_sleep(subcpu_t *s)                // stopped right after a WFI or WFE (Unicorn halts on them)
{
    uint32_t pc = (uint32_t)s->v[C_PC] & ~1u;
    uint16_t prev = 0;
    if (p_mem_read(s->f->uc, pc - 2, &prev, 2) != UC_ERR_OK) return 0;
    return prev == 0xBF30 || prev == 0xBF20;
}

// SubCpu.waiting: nothing happens in the CPU until its next timer event or a change from outside
EXPORT int subcpu_waiting(subcpu_t *s)
{
    const int64_t *S = l0_scalars(s->bus);
    subfast_t *f = s->f;
    if (s->v[C_SLEEPING]) {
        if (S[L0_WAKE]) return 0;
    } else if (!(f->skip_on && f->period_known && f->have && !f->dirty && !s->v[C_NACTIVE])) {
        return 0;
    }
    return l0_next_exception(s->bus) < 0;
}

// SubCpu.run: about `cycles` core cycles (one instruction = one cycle). Returns 0, or the uc_err that
// stopped it (or -2: too many nested exceptions); the state stays where it stopped.
EXPORT int32_t subcpu_run(subcpu_t *s, int64_t cycles)
{
    int64_t *v = s->v;
    l0_bus *b = s->bus;
    int64_t *S = l0_scalars(b);
    int64_t end = S[L0_CYCLES] + cycles;
    while (S[L0_CYCLES] < end) {
        if ((S[L0_NV_PENDING] & S[L0_NV_ENABLED]) || S[L0_NV_PEND_SV] || S[L0_NV_PEND_SYSTICK]) {
            if (maybe_take(s)) continue;
            if (v[C_ERR]) return (int32_t)v[C_ERR];
        }
        if (v[C_SLEEPING]) {
            if (S[L0_WAKE]) {
                S[L0_WAKE] = 0;
                v[C_SLEEPING] = 0;
                continue;
            }
            int64_t step = l0_next_event(b), left = end - S[L0_CYCLES];
            step = step ? (left < step ? left : step) : left;
            l0_advance(b, step > 1 ? step : 1);
            continue;
        }
        int64_t n = end - S[L0_CYCLES];
        if (v[C_SLICE] < n) n = v[C_SLICE];
        if (v[C_PRECISE]) {                           // stop where the next timer event is due
            int64_t ev = l0_next_event(b);
            if (ev && ev < n) n = ev;
        }
        int32_t err = 0;
        v[C_PC] = subfast_run(s->f, (uint32_t)v[C_PC], (uint64_t)n, v[C_NACTIVE] ? 0 : 1, &err);
        int64_t ex = v[C_EXECUTED] = (int64_t)s->f->executed;
        v[C_PM] = s->f->primask;
        if (err) { v[C_ERR] = err; return err; }
        v[C_STEPS]++;
        l0_advance(b, ex > 1 ? ex : 1);
        if (ex < n && at_sleep(s)) v[C_SLEEPING] = 1;
    }
    return 0;
}

// ==== the link to the main CPU (emu_unicorn/sublink.py SubCpuLink) ====================================
#define P0_HZ 32000000
#define SUB_HZ 16000000
#define BYTE_TICKS 123
#define INF ((int64_t)1 << 62)

enum { K_T0, K_SUB_CYCLES, K_TX_SEEN, K_BYTES_OUT, K_RX_POS /* -2: None */, K_RX_ESC, K_LETTER /* -1: None */,
       K_ACTIVE_UNTIL, K_LAST_UPDATE, K_LAZY_UNTIL, K_LAZY_SET, K_LAZY_REQ, K_LAZY_WIN, K_LAZY_NTX, K_LAZY_SKIPS,
       K_LAZY, K_IDLE_TICKS, K_ACTIVE_TICKS, K_ACTIVE_STEP, K_LAZY_MAX, K_ERR, K_UPDATES,
       // the C bus (sublink_set_cbus)
       K_CBUS_ON, K_GATE, K_PD_ATTN, K_PD_ACK, K_SCIF_BASE, K_RD_STATE /* -1: unknown */, K_RUNS,
       K_N };

typedef struct { uint8_t *p; uint32_t n, cap; } bytes_t;

// what the link needs of the main CPU's C bus (tools/rza1h/c/rzabus.h), as function pointers
typedef struct {
    int64_t (*now)(void *);
    uint32_t (*buf_len)(void *, int);
    const uint8_t *(*buf_ptr)(void *, int);
    int (*buf_append)(void *, int, const uint8_t *, uint32_t);
    uint64_t (*get)(void *, uint32_t, uint32_t);
    void (*read_range)(void *, int, uint32_t, uint32_t);
    void (*set_pd)(void *, int, int, int, int, int, int64_t);
    uint16_t *p_out, *p_pm;
    void *bus;
} cbus_api;

typedef struct { int64_t *p; uint32_t n, cap; } ticks_t;

typedef struct {
    int64_t v[K_N];
    subcpu_t *s;
    bytes_t log[2];                    // every byte the main sent (0) and the sub sent (1), frames and all
    ticks_t at[2];                     // the main's tick of the update in which each frame ended (-1: not known)
    int64_t now;                       // the tick of the update running
    cbus_api api;
} sublink_t;

enum { SCIF3_TX = 9, SCIF3_RX = 10 };  // the C bus's FIFO ids (rzabus.py CScif: 3n, 3n + 1)

typedef struct {                       // the main's side as SubCpuLink.update reads it
    int64_t ticks;
    int32_t req, win;                  // P7_11, P5_3 as driven
    int64_t ntx;                       // bytes the main has written to SCIF3
    const uint8_t *tx;                 // tx[i - tx_base] is the i-th of them
    int64_t tx_base;
    int32_t re;                        // SCSCR RE
    int64_t rx_len;                    // bytes in SCIF3's receive FIFO
    uint8_t out[16];                   // bytes for that FIFO (nout)
    int32_t nout;
} mainview_t;

EXPORT sublink_t *sublink_new(subcpu_t *s)
{
    sublink_t *k = (sublink_t *)calloc(1, sizeof *k);
    if (!k) return NULL;
    k->s = s;
    k->v[K_RX_POS] = -2;
    k->v[K_LETTER] = -1;
    k->v[K_RD_STATE] = -1;
    return k;
}
EXPORT int64_t *sublink_state(sublink_t *k) { return k->v; }
EXPORT const uint8_t *sublink_log(sublink_t *k, int which, uint32_t *n) { *n = k->log[which].n; return k->log[which].p; }

static int log_add(sublink_t *k, int which, uint8_t x)
{
    bytes_t *b = &k->log[which];
    if (b->n == b->cap) {
        uint32_t cap = b->cap ? 2 * b->cap : 4096;
        uint8_t *p = (uint8_t *)realloc(b->p, cap);
        if (!p) { k->v[K_ERR] = -3; return -1; }
        b->p = p;
        b->cap = cap;
    }
    b->p[b->n++] = x;
    if (x == 0xFE) {
        ticks_t *t = &k->at[which];
        if (t->n == t->cap) {
            uint32_t cap = t->cap ? 2 * t->cap : 1024;
            int64_t *p = (int64_t *)realloc(t->p, cap * sizeof *p);
            if (!p) { k->v[K_ERR] = -3; return -1; }
            t->p = p;
            t->cap = cap;
        }
        t->p[t->n++] = k->now;
    }
    return 0;
}
EXPORT int sublink_log_set(sublink_t *k, int which, const uint8_t *d, uint32_t n)
{
    k->log[which].n = 0;
    k->at[which].n = 0;
    k->now = -1;
    for (uint32_t i = 0; i < n; i++)
        if (log_add(k, which, d[i])) return -1;
    return 0;
}
EXPORT const int64_t *sublink_frame_ticks(sublink_t *k, int which, uint32_t *n) { *n = k->at[which].n; return k->at[which].p; }

static inline int64_t ext_level(l0_bus *b, int port, int pin)       // Gpio.ext.get(pin): -1 for None
{
    const int64_t *g = &l0_scalars(b)[L0_GPIO + G_N * port];
    return (g[G_EXTP] >> pin & 1) && (g[G_EXTV] >> pin & 1) ? (g[G_EXTL] >> pin & 1) : -1;
}

// SubCpuLink._sync_inputs (within update: the main's lines as read at its start)
static void sync_inputs(sublink_t *k, const mainview_t *m)
{
    l0_bus *b = k->s->bus;
    int req = m->req;
    if (req && k->v[K_TX_SEEN] < m->ntx) req = 0;    // the sub ends a frame at this rising edge
    if (ext_level(b, 2, 13) != req) l0_set_input(b, 2, 13, req);
    if (ext_level(b, 1, 5) != m->win) l0_set_input(b, 1, 5, m->win);
}

static int run_sub(sublink_t *k, const mainview_t *m, int64_t cycles)   // SubCpuLink._run
{
    if (cycles <= 0) return 0;
    int32_t err = subcpu_run(k->s, cycles);
    if (err) { k->v[K_ERR] = err; return -1; }
    k->v[K_SUB_CYCLES] += cycles;
    sync_inputs(k, m);
    return 0;
}

static int rewrite(sublink_t *k, int b)               // SubCpuLink._rewrite
{
    int64_t *K = k->v;
    if (b == 0xFC) { K[K_RX_POS] = -1; K[K_RX_ESC] = 0; return b; }
    if (b == 0xFE || K[K_RX_POS] == -2) { K[K_RX_POS] = -2; return b; }
    if (b == 0xFF) { K[K_RX_ESC] = 1; return b; }
    if (K[K_RX_POS] == -1) { K[K_RX_POS] = b; return b; }
    int64_t pos = K[K_RX_POS]++;
    if (K[K_RX_ESC]) { K[K_RX_ESC] = 0; return b; }
    if (pos == 6 && K[K_LETTER] >= 0 && b == 'E') return (int)K[K_LETTER];
    return b;
}

static void activity(sublink_t *k, int64_t out[5])     // SubCpuLink._activity
{
    l0_bus *b = k->s->bus;
    out[0] = k->v[K_TX_SEEN];
    out[1] = k->v[K_BYTES_OUT];
    out[2] = l0_scalars(b)[L0_GPIO + G_N * 1 + G_ODR] & 0x90;
    out[3] = ext_level(b, 2, 13);
    out[4] = ext_level(b, 1, 5);
}

// SubCpuLink.update (and _update). Returns 1 when it ran, 0 when it returned at once (lazy), -1 on an
// error of the sub (K_ERR). m->out / nout: the bytes for SCIF3's receive FIFO.
static int link_update(sublink_t *k, mainview_t *m)
{
    int64_t *K = k->v;
    l0_bus *b = k->s->bus;
    int64_t ticks = m->ticks;
    m->nout = 0;
    if (K[K_ERR]) return -1;
    if (ticks < K[K_LAZY_UNTIL] && K[K_LAZY_SET] && K[K_LAZY_REQ] == m->req && K[K_LAZY_WIN] == m->win
            && K[K_LAZY_NTX] == m->ntx) {
        K[K_LAZY_SKIPS]++;
        return 0;
    }
    K[K_UPDATES]++;
    k->now = ticks;
    int64_t before[5], after[5];
    activity(k, before);
    // _update
    sync_inputs(k, m);
    int64_t target = (ticks - K[K_T0]) * SUB_HZ / P0_HZ;
    const int64_t step = (int64_t)BYTE_TICKS * SUB_HZ / P0_HZ;
    int rc = 0;
    while (K[K_TX_SEEN] < m->ntx) {                   // bytes the main has written: one per BYTE_TICKS
        if (K[K_SUB_CYCLES] + step > target) break;
        if (run_sub(k, m, step)) { rc = -1; goto out; }
        uint8_t x = m->tx[K[K_TX_SEEN] - m->tx_base];
        K[K_TX_SEEN]++;
        l0_spi_exchange(b, x);
        log_add(k, 0, x);
    }
    while (m->re && m->rx_len + m->nout < 16 && l0_sub_ready_to_send(b)) {   // the main receiving
        if (K[K_SUB_CYCLES] + step > target) break;
        if (run_sub(k, m, step)) { rc = -1; goto out; }
        uint8_t x = (uint8_t)rewrite(k, l0_spi_exchange(b, 0xFF));
        m->out[m->nout++] = x;
        K[K_BYTES_OUT]++;
        log_add(k, 1, x);
    }
    if (K[K_SUB_CYCLES] < target && run_sub(k, m, target - K[K_SUB_CYCLES])) rc = -1;
out:
    K[K_LAST_UPDATE] = ticks;
    activity(k, after);
    if (memcmp(before, after, sizeof before) || K[K_TX_SEEN] < m->ntx)
        K[K_ACTIVE_UNTIL] = ticks + K[K_ACTIVE_TICKS];
    K[K_LAZY_UNTIL] = 0;
    if (K[K_LAZY] && K[K_IDLE_TICKS]) {
        k->s->v[C_PRECISE] = 1;
        if (K[K_TX_SEEN] >= m->ntx && subcpu_waiting(k->s) && !l0_sub_ready_to_send(b)) {
            int64_t ev = l0_next_event(b);
            int64_t wait = ev ? ev * P0_HZ / SUB_HZ : K[K_LAZY_MAX];
            if (wait > K[K_LAZY_MAX]) wait = K[K_LAZY_MAX];
            K[K_LAZY_UNTIL] = ticks + (wait > 1 ? wait : 1);
            K[K_LAZY_SET] = 1;
            K[K_LAZY_REQ] = m->req; K[K_LAZY_WIN] = m->win; K[K_LAZY_NTX] = m->ntx;
        }
    }
    return rc < 0 ? -1 : 1;
}

// SubCpuLink.quiet: the main's tick at which update() has to run next (0: at the next slice)
EXPORT int64_t sublink_quiet(sublink_t *k, int64_t ticks)
{
    const int64_t *K = k->v;
    if (!K[K_IDLE_TICKS]) return 0;
    if (K[K_LAZY_UNTIL]) return K[K_LAZY_UNTIL];
    if (ticks < K[K_ACTIVE_UNTIL]) return K[K_ACTIVE_STEP] ? K[K_LAST_UPDATE] + K[K_ACTIVE_STEP] : 0;
    return K[K_LAST_UPDATE] + K[K_IDLE_TICKS];
}

// update() for a main on the Python bus (or a C bus without the gate below): the caller gathers the
// main's side and puts the returned bytes (out, *nout) into SCIF3's receive FIFO.
EXPORT int sublink_update(sublink_t *k, int64_t ticks, int32_t req, int32_t win, int64_t ntx, const uint8_t *tx,
                          int64_t tx_base, int32_t re, int64_t rx_len, uint8_t *out, int32_t *nout)
{
    mainview_t m;
    m.ticks = ticks; m.req = req; m.win = win; m.ntx = ntx; m.tx = tx; m.tx_base = tx_base;
    m.re = re; m.rx_len = rx_len;
    int r = link_update(k, &m);
    memcpy(out, m.out, (size_t)m.nout);
    *nout = m.nout;
    return r;
}

// ---- the main on the C bus: the link's gate runs here, from the main's slice loop, without Python ----
EXPORT void sublink_set_cbus(sublink_t *k, const void *const *fns, void *bus, uint16_t *p_out, uint16_t *p_pm,
                             int64_t gate, int64_t pd_attn, int64_t pd_ack, int64_t scif_base)
{
    cbus_api *a = &k->api;
    *(const void **)&a->now = fns[0];
    *(const void **)&a->buf_len = fns[1];
    *(const void **)&a->buf_ptr = fns[2];
    *(const void **)&a->buf_append = fns[3];
    *(const void **)&a->get = fns[4];
    *(const void **)&a->read_range = fns[5];
    *(const void **)&a->set_pd = fns[6];
    a->p_out = p_out; a->p_pm = p_pm; a->bus = bus;
    k->v[K_GATE] = gate; k->v[K_PD_ATTN] = pd_attn; k->v[K_PD_ACK] = pd_ack; k->v[K_SCIF_BASE] = scif_base;
    k->v[K_RD_STATE] = -1;
    k->v[K_CBUS_ON] = 1;
}

// The gate of the panel (arg 0) and of panel_hs (arg 1): both are this link (sublink.attach). Runs
// update() with the main's lines from the port arrays, puts the sub's bytes into SCIF3's receive FIFO,
// gives C the sub's attention and acknowledge pins for the main's port reads (the mirrored pull-downs
// P5_4 and P7_9, rzabus _sync_pd), sets whether the main's reads wake the gate (SubCpuLink._read_wake),
// and returns when the gate is due next (SubCpuLink.quiet; INF for panel_hs, as quiet_panel_hs).
EXPORT int64_t sublink_gate(sublink_t *k, int arg)
{
    cbus_api *a = &k->api;
    int64_t *K = k->v;
    void *bus = a->bus;
    mainview_t m;
    K[K_RUNS]++;
    m.ticks = a->now(bus);
    m.req = (a->p_pm[7] >> 11 & 1) ? 1 : (a->p_out[7] >> 11 & 1);
    m.win = (a->p_pm[5] >> 3 & 1) ? 1 : (a->p_out[5] >> 3 & 1);
    m.ntx = a->buf_len(bus, SCIF3_TX);
    m.tx = a->buf_ptr(bus, SCIF3_TX);
    m.tx_base = 0;
    m.re = (int32_t)(a->get(bus, (uint32_t)K[K_SCIF_BASE] + 0x08, 2) & 0x10);
    m.rx_len = a->buf_len(bus, SCIF3_RX);
    int r = link_update(k, &m);
    if (m.nout && a->buf_append(bus, SCIF3_RX, m.out, (uint32_t)m.nout)) K[K_ERR] = -3;
    if (r != 0) {
        uint32_t pb = l0_idr(k->s->bus, 1);
        int attn = pb >> 4 & 1, ack = pb >> 7 & 1;
        a->set_pd(bus, (int)K[K_PD_ATTN], 5, 4, attn, attn, INF);
        a->set_pd(bus, (int)K[K_PD_ACK], 7, 9, ack, ack, INF);
        if (K[K_LAZY] && K[K_IDLE_TICKS]) {
            int on = K[K_LAZY_UNTIL] == 0;
            if (K[K_RD_STATE] != on) {
                a->read_range(bus, (int)K[K_GATE], 0, on ? 0xFFFFFFFFu : 0);
                K[K_RD_STATE] = on;
            }
        }
    }
    return arg ? INF : sublink_quiet(k, m.ticks);
}
