// SPDX-License-Identifier: GPL-2.0-only
// C-2.1: take ARMv7-A exceptions in C (the same steps as UnicornMachine._exception
// in emu_unicorn/run.py): new mode, LR, SPSR, I (and A, F) masked, T from
// SCTLR.TE, PC = VBAR (or high vectors) + offset. Unicorn reports exceptions
// through UC_HOOK_INTR but does not take them.
//
// Each exception taken (or not, for an unknown intno) is recorded as
// (pc, intno, cpsr) in a growable buffer; Python drains it after every slice
// into UnicornMachine.exceptions, in the same order.
//
// It calls Unicorn, so it lives in emu_unicorn/ (GPL-2.0-only). It does not
// link against unicorn.lib: cexc_init() looks the functions up in the
// unicorn.dll that the Python package has already loaded.
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>
#include <unicorn/unicorn.h>

#define EXPORT __declspec(dllexport)

static uc_err (*p_emu_stop)(uc_engine *);
static uc_err (*p_reg_read)(uc_engine *, int, void *);
static uc_err (*p_reg_write)(uc_engine *, int, const void *);
static uc_err (*p_hook_add)(uc_engine *, uc_hook *, int, void *, void *, uint64_t, uint64_t, ...);
static uc_err (*p_hook_del)(uc_engine *, uc_hook);

EXPORT int cexc_init(void)
{
    HMODULE m = GetModuleHandleA("unicorn.dll");
    if (!m) return 100;
    int missing = 0;
#define GET(var, name) do { *(FARPROC *)&var = GetProcAddress(m, name); if (!var) missing++; } while (0)
    GET(p_emu_stop, "uc_emu_stop");
    GET(p_reg_read, "uc_reg_read");
    GET(p_reg_write, "uc_reg_write");
    GET(p_hook_add, "uc_hook_add");
    GET(p_hook_del, "uc_hook_del");
#undef GET
    return missing;
}

typedef struct {
    uc_engine *uc;
    uc_hook hook;
    uint32_t *rec;      // triples: pc, intno, cpsr
    uint32_t n, cap;    // entries (triples) used / allocated
    int oom;            // set if the buffer could not grow
} cexc_t;

// mode, vector offset, LR adjustment, indexed by QEMU EXCP_* number
// (1 UDEF, 2 SWI, 3 PREFETCH_ABORT, 4 DATA_ABORT, 5 IRQ, 6 FIQ)
static const uint32_t EXC_MODE[7] = {0, 0x1B, 0x13, 0x17, 0x17, 0x12, 0x11};
static const uint32_t EXC_OFF[7]  = {0, 0x04, 0x08, 0x0C, 0x10, 0x18, 0x1C};
static const uint32_t EXC_ADJ[7]  = {0, 0, 0, 4, 8, 4, 4};

static uint32_t cp15(uc_engine *uc, uint32_t crn, uint32_t crm, uint32_t opc1, uint32_t opc2)
{
    uc_arm_cp_reg r;
    memset(&r, 0, sizeof r);
    r.cp = 15; r.is64 = 0; r.sec = 0;
    r.crn = crn; r.crm = crm; r.opc1 = opc1; r.opc2 = opc2;
    p_reg_read(uc, UC_ARM_REG_CP_REG, &r);
    return (uint32_t)r.val;
}

static void record(cexc_t *c, uint32_t pc, uint32_t intno, uint32_t cpsr)
{
    if (c->n == c->cap) {
        uint32_t cap = c->cap ? c->cap * 2 : 4096;
        uint32_t *p = realloc(c->rec, (size_t)cap * 3 * sizeof(uint32_t));
        if (!p) { c->oom = 1; return; }
        c->rec = p; c->cap = cap;
    }
    c->rec[3 * c->n + 0] = pc;
    c->rec[3 * c->n + 1] = intno;
    c->rec[3 * c->n + 2] = cpsr;
    c->n++;
}

static void take(cexc_t *c, uint32_t intno)
{
    uc_engine *uc = c->uc;
    uint32_t pc = 0, cpsr = 0;
    p_reg_read(uc, UC_ARM_REG_PC, &pc);
    p_reg_read(uc, UC_ARM_REG_CPSR, &cpsr);
    record(c, pc, intno, cpsr);
    if (intno < 1 || intno > 6) {
        p_emu_stop(uc);
        return;
    }
    uint32_t lr = pc + EXC_ADJ[intno];
    uint32_t sctlr = cp15(uc, 1, 0, 0, 0);
    uint32_t nw = (cpsr & ~0x1Fu & ~0x20u) | EXC_MODE[intno] | 0x80u;
    if (intno >= 3) nw |= 0x100u;          // 3, 4, 5, 6: A masked
    if (intno == 6) nw |= 0x40u;           // FIQ: F masked
    if (sctlr & (1u << 30)) nw |= 0x20u;   // SCTLR.TE: Thumb
    p_reg_write(uc, UC_ARM_REG_CPSR, &nw);
    p_reg_write(uc, UC_ARM_REG_LR, &lr);
    p_reg_write(uc, UC_ARM_REG_SPSR, &cpsr);
    uint32_t vbar = cp15(uc, 12, 0, 0, 0);
    if (sctlr & (1u << 13)) vbar = 0xFFFF0000u;   // SCTLR.V: high vectors
    uint32_t newpc = (vbar + EXC_OFF[intno]) | ((nw & 0x20u) ? 1u : 0u);
    p_reg_write(uc, UC_ARM_REG_PC, &newpc);
}

static void intr_cb(uc_engine *uc, uint32_t intno, void *user)
{
    (void)uc;
    take((cexc_t *)user, intno);
}

// Install the native UC_HOOK_INTR for this engine. Returns a context, or NULL.
EXPORT cexc_t *cexc_install(uc_engine *uc)
{
    cexc_t *c = calloc(1, sizeof *c);
    if (!c) return NULL;
    c->uc = uc;
    if (p_hook_add(uc, &c->hook, UC_HOOK_INTR, (void *)intr_cb, c, 1, 0) != UC_ERR_OK) {
        free(c);
        return NULL;
    }
    return c;
}

// Enter the IRQ exception from Python (as UnicornMachine.take_irq does).
EXPORT void cexc_take_irq(cexc_t *c) { take(c, 5); }
// MODEL_VERSION 15 (C-2.10): is the VFP off (CPACR.cp10 not full access)? Then an instruction that
// Unicorn rejects (UC_ERR_INSN_INVALID: it stops at an UNDEF instead of calling UC_HOOK_INTR) is a VFP
// instruction the firmware's RTOS wants to see as UNDEF (its lazy VFP switch, Unicorn patch 0007).
EXPORT int cexc_vfp_off(uc_engine *uc) { return ((cp15(uc, 1, 0, 0, 2) >> 20) & 3) != 3; }
// Take that UNDEF: PC is the undefined instruction; LR = its address + 4 (ARM) or + 2 (Thumb).
EXPORT void cexc_take_undef(cexc_t *c)
{
    uint32_t pc = 0, cpsr = 0;
    p_reg_read(c->uc, UC_ARM_REG_PC, &pc);
    p_reg_read(c->uc, UC_ARM_REG_CPSR, &cpsr);
    pc += (cpsr & 0x20) ? 2 : 4;
    pc |= (cpsr & 0x20) ? 1u : 0u;              // Unicorn takes the Thumb state from bit 0 of a PC write
    p_reg_write(c->uc, UC_ARM_REG_PC, &pc);
    take(c, 1);
}
// For the self-check only: take exception `intno` as the hook would.
EXPORT void cexc_take_test(cexc_t *c, uint32_t intno) { take(c, intno); }

// Number of recorded entries waiting to be drained.
EXPORT uint32_t cexc_pending(cexc_t *c) { return c->n; }
EXPORT int cexc_oom(cexc_t *c) { return c->oom; }

// Copy up to `max` entries (triples) into `out`, oldest first; returns how many.
// The copied entries are removed.
EXPORT uint32_t cexc_drain(cexc_t *c, uint32_t *out, uint32_t max)
{
    uint32_t k = c->n < max ? c->n : max;
    memcpy(out, c->rec, (size_t)k * 3 * sizeof(uint32_t));
    memmove(c->rec, c->rec + 3 * k, (size_t)(c->n - k) * 3 * sizeof(uint32_t));
    c->n -= k;
    return k;
}

EXPORT void cexc_remove(cexc_t *c)
{
    if (!c) return;
    p_hook_del(c->uc, c->hook);
    free(c->rec);
    free(c);
}
