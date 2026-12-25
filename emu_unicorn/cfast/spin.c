// SPDX-License-Identifier: GPL-2.0-only
// Loops that wait on RAM, on a timer or on a pin (2026-12-25). Included by cslice.c.
//
// Firmware waits for an interrupt handler by reading a byte of RAM again and again ("1: ldrb; cmp; blo 1b"), and for
// time to pass by reading the count of a timer. Nothing in such a loop changes the machine, and nothing outside it
// can before the slice ends. So one round of it is run here, by an interpreter of the instructions such loops are
// made of, and the whole rounds after it are skipped by arithmetic:
//   - RAM only: it has come round to the same registers and flags, so every later round does too.
//   - with a timer: each read of the count is one tick later than the one before (machine.Ostm READ_STEP), so in each
//     round a register that comes from the count is larger by the number of reads in a round. The round is followed
//     with that in mind (trk_t): the count may be moved, have a constant added or taken away, and be compared with a
//     constant. As long as each comparison says the same, the rounds go the same way; how many do is a division. A
//     round that uses the count in any other way, or a value left over from the round before, is not skipped.
// The last round is always run, not skipped, so registers, flags, the clock and the counts of register reads end as
// they would. No stores; ARM state only. At anything else the interpreter stops and Unicorn runs the rest of the
// slice. The machine ends the slice in the same state, bit for bit, with the same instruction count
// (emu_unicorn/test_spin.py).
//
// The programs' "wait n microseconds" works the time out in double precision in every round (about 200 ns in Unicorn;
// the emulated CPU takes 80): switching off, starting and loading the settings are full of it. Addresses are
// physical = virtual, as everywhere in this emulator.

#define SPIN_LOOK 512                   // instructions to look for a round before giving up

typedef struct {
    uint32_t r[16];                     // r[15] = address of the instruction to run
    uint32_t nf, zf, cf, vf;            // each 0 or 1
    uint32_t fpscr;
    int32_t vfp;                        // 0: d and fpscr not read yet, 1: here, -1: not to be used
    uint64_t d[16];
} arm_t;

static inline uint32_t ror32(uint32_t v, unsigned s) { s &= 31; return s ? (v >> s) | (v << (32 - s)) : v; }

static inline int cond_ok(const arm_t *a, uint32_t cond)
{
    int v;
    switch (cond >> 1) {
    case 0: v = a->zf; break;
    case 1: v = a->cf; break;
    case 2: v = a->nf; break;
    case 3: v = a->vf; break;
    case 4: v = a->cf && !a->zf; break;
    case 5: v = a->nf == a->vf; break;
    case 6: v = !a->zf && a->nf == a->vf; break;
    default: return 1;
    }
    return (cond & 1) ? !v : v;
}

// A register operand shifted by an immediate amount; *co = the shifter's carry out.
static inline uint32_t shift_imm(uint32_t v, unsigned type, unsigned n, uint32_t cf, uint32_t *co)
{
    switch (type) {
    case 0: if (!n) { *co = cf; return v; } *co = v >> (32 - n) & 1; return v << n;
    case 1: if (!n) { *co = v >> 31; return 0; } *co = v >> (n - 1) & 1; return v >> n;
    case 2: if (!n) { *co = v >> 31; return (uint32_t)((int32_t)v >> 31); }
            *co = v >> (n - 1) & 1; return (uint32_t)((int32_t)v >> n);
    default: if (!n) { *co = v & 1; return (cf << 31) | (v >> 1); }
             *co = v >> (n - 1) & 1; return ror32(v, n);
    }
}

static inline int in_ram(cs_t *c, uint32_t addr, uint32_t size)
{
    return addr - c->ram_base < c->ram_size && addr - c->ram_base + size <= c->ram_size;
}

// What of the present round comes from a timer's count.
typedef struct {
    uint32_t fresh, set, live;          // registers with a count read in this round / written in it / read before that
    int ffresh, fset, flive;            // the flags, the same
    uint32_t ft, fx;                    // fresh flags: they are of "ft compared with fx" (fswap: fx with ft)
    int fswap, bad;                     // bad: the round cannot be skipped
    int nread, timers;                  // register reads of the round, and how many of them were a timer's count
    struct { uint32_t addr, size; } rd[8];
    int ncon;
    struct { uint32_t t, x; int strict; } con[8];       // the way changes when t grows to x (strict: past x)
} trk_t;

static inline void reads(trk_t *k, uint32_t reg) { k->live |= 1u << reg & ~k->set; }
static inline void uses(trk_t *k, uint32_t reg) { reads(k, reg); if (k->fresh >> reg & 1) k->bad = 1; }
static inline void sets(trk_t *k, uint32_t reg, int fresh)
{
    k->set |= 1u << reg;
    if (fresh) k->fresh |= 1u << reg; else k->fresh &= ~(1u << reg);
}
static inline void reads_flags(trk_t *k) { k->flive |= !k->fset; }
static inline void uses_flags(trk_t *k) { reads_flags(k); if (k->ffresh) k->bad = 1; }

// An instruction asks `cond` of flags that come from a count: when would the answer change?
static void ask(trk_t *k, uint32_t cond)
{
    int strict;
    reads_flags(k);
    if (!k->ffresh || k->bad) return;
    if ((cond >> 1) == 1) strict = k->fswap;             // CS, CC: t >= x; swapped x >= t
    else if ((cond >> 1) == 4) strict = !k->fswap;       // HI, LS: t > x; swapped x > t
    else { k->bad = 1; return; }
    if (k->ncon == 8) { k->bad = 1; return; }
    k->con[k->ncon].t = k->ft; k->con[k->ncon].x = k->fx; k->con[k->ncon++].strict = strict;
}

// The rounds after this one that are sure to go the same way, for `d` ticks a round.
static uint64_t same_way(const trk_t *k, const arm_t *a, uint32_t d)
{
    uint64_t least = ~0ull;
    for (int i = 0; i < k->ncon; i++) {
        uint64_t t = k->con[i].t, end = (uint64_t)k->con[i].x + k->con[i].strict;
        if (t >= end) end = 1ull << 32;                  // past it already: the same until the count wraps
        uint64_t j = (end - t + d - 1) / d - 1;          // t + j * d < end
        if (j < least) least = j;
    }
    for (int i = 0; i < 15; i++)
        if (k->fresh >> i & 1) { uint64_t j = (0xFFFFFFFFull - a->r[i]) / d; if (j < least) least = j; }
    return least;
}

// VFP: the double precision a time is worked out with. Done with the PC's own arithmetic, which is the same for
// ordinary numbers; anything special (not finite, too small, an invalid conversion) is left to Unicorn.
#define FPSCR_IXC 0x10u
#define FPSCR_OTHER 0x00F79F00u          // another rounding, vectors, traps
static int vfp_load(cs_t *c, arm_t *a)
{
    uint32_t en = 0;
    if (a->vfp) return a->vfp > 0;
    a->vfp = -1;
    p_reg_read(c->uc, UC_ARM_REG_FPEXC, &en);
    if (!(en >> 30 & 1) || cexc_vfp_off(c->uc)) return 0;
    p_reg_read(c->uc, UC_ARM_REG_FPSCR, &a->fpscr);
    if (a->fpscr & FPSCR_OTHER) return 0;
    for (int i = 0; i < 16; i++) p_reg_read(c->uc, UC_ARM_REG_D0 + i, &a->d[i]);
    a->vfp = 1;
    return 1;
}
static inline double as_double(uint64_t v) { double x; memcpy(&x, &v, 8); return x; }
static inline int ordinary(uint64_t v)
{
    uint32_t e = v >> 52 & 0x7FF;
    return e ? e != 0x7FF : !(v << 1);                   // a normal number or a zero
}
// x / y or x * y, to nearest, and the PC's flags of just that operation. In assembly: a compiler is free to work
// out both and choose, or to move the operation past the reading of the flags.
static double fp_op(int divide, double x, double y, unsigned *flags)
{
    uint32_t was, mode = 0x1F80, got;                    // nearest, no traps, no flag set
    if (divide)
        __asm__ volatile("stmxcsr %1\n\tldmxcsr %3\n\tdivsd %4, %0\n\tstmxcsr %2\n\tldmxcsr %1"
                         : "+x"(x), "=&m"(was), "=&m"(got) : "m"(mode), "x"(y));
    else
        __asm__ volatile("stmxcsr %1\n\tldmxcsr %3\n\tmulsd %4, %0\n\tstmxcsr %2\n\tldmxcsr %1"
                         : "+x"(x), "=&m"(was), "=&m"(got) : "m"(mode), "x"(y));
    *flags = got & 0x3F;
    return x;
}
// 1 done, 0 not handled (nothing changed)
static int vfp_step(cs_t *c, arm_t *a, uint32_t op, uint32_t pc, trk_t *k)
{
    uint32_t vd = op >> 12 & 15, vn = op >> 16 & 15, vm = op & 15, rt = vd;
    if ((op & 0x0F800000u) != 0x0D800000u && (op & 0x0F000000u) != 0x0E000000u) return 0;
    if (!vfp_load(c, a)) return 0;
    uint32_t *s = (uint32_t *)a->d;
    if ((op & 0x0FE00F7Fu) == 0x0E000A10u && rt != 15) {     // VMOV Sn, Rt and back
        uint32_t sn = vn << 1 | (op >> 7 & 1);
        if (op >> 20 & 1) { a->r[rt] = s[sn]; sets(k, rt, 0); }
        else { uses(k, rt); s[sn] = a->r[rt]; }
    } else if ((op & 0x0FFF0F00u) == 0x0D9F0B00u) {          // VLDR Dd, [pc, #+imm]
        uint32_t addr = pc + 8 + ((op & 0xFF) << 2);
        if (!in_ram(c, addr, 8)) return 0;
        memcpy(&a->d[vd], c->ram + (addr - c->ram_base), 8);
    } else if ((op & 0x0FFF0FD0u) == 0x0EB80B40u) {          // VCVT.F64.U32 Dd, Sm: always exact
        double v = s[vm << 1 | (op >> 5 & 1)];
        memcpy(&a->d[vd], &v, 8);
    } else if ((op & 0x0FBF0FF0u) == 0x0EBC0BC0u) {          // VCVT.U32.F64 Sd, Dm, towards zero
        double v = as_double(a->d[vm]);
        if (!ordinary(a->d[vm]) || !(v >= 0 && v < 4294967296.0)) return 0;
        uint32_t w = (uint32_t)v;
        if ((double)w != v) a->fpscr |= FPSCR_IXC;
        s[vd << 1 | (op >> 22 & 1)] = w;
    } else if ((op & 0x0FF00FF0u) == 0x0E200B00u || (op & 0x0FF00FF0u) == 0x0E800B00u) {     // VMUL.F64, VDIV.F64
        if (!ordinary(a->d[vn]) || !ordinary(a->d[vm])) return 0;
        unsigned f;
        double w = fp_op(op >> 23 & 1, as_double(a->d[vn]), as_double(a->d[vm]), &f);
        uint64_t v;
        memcpy(&v, &w, 8);
        if ((f & ~0x20u) || !ordinary(v)) return 0;
        if (f) a->fpscr |= FPSCR_IXC;
        a->d[vd] = v;
    } else return 0;
    return 1;
}

// A read of a timer's count or of a port's pins, as mmio_read does it; 0: some other register.
static int spin_mmio(cs_t *c, uint32_t addr, uint32_t size, uint32_t *v, trk_t *k)
{
    cs_shared *sh = &c->sh;
    int kind;
    if ((addr & 0xFFFFF000u) != 0xFCFEC000u && (addr & 0xFFFFFFC0u) != 0xFCFE3200u) return 0;
    if (k->nread == 8 || !(kind = rza_read_plain(c->bus, addr, size, 0))) return 0;
    if (sh->skip_polls && kind == 2 && sh->poll_valid && sh->poll_addr == addr && sh->poll_n + 1 >= (uint32_t)sh->poll_repeat)
        return 0;                                        // this read may end the slice: Unicorn's
    *v = (uint32_t)bus_read(c, addr, size);
    k->rd[k->nread].addr = addr; k->rd[k->nread++].size = size;
    k->timers += kind == 1;
    return kind;
}

// The instruction at a->r[15]: 1 done, 0 not handled here (nothing changed).
static int arm_step(cs_t *c, arm_t *a, trk_t *k)
{
    uint32_t *r = a->r, pc = r[15], op, next = pc + 4;
    if ((pc & 3) || !in_ram(c, pc, 4)) return 0;
    memcpy(&op, c->ram + (pc - c->ram_base), 4);
    uint32_t cond = op >> 28, rn = op >> 16 & 15, rd = op >> 12 & 15, rm = op & 15;
#define REG(i) ((i) == 15 ? pc + 8 : r[i])
    if (cond < 14) ask(k, cond);
    if (cond == 15) {
        if ((op & 0xFFFFFFC0u) != 0xF57FF040u || (op & 0x30) == 0x30) return 0;             // DSB, DMB, ISB
    } else if (!cond_ok(a, cond)) {
        // (whatever it is, it does nothing)
    } else if ((op & 0x0E000000u) == 0x0A000000u) {      // B, BL
        next = pc + 8 + (uint32_t)((int32_t)(op << 8) >> 6);
        if (op >> 24 & 1) { r[14] = pc + 4; sets(k, 14, 0); }
    } else if ((op & 0x0FFFFFF0u) == 0x012FFF10u) {      // BX, to ARM code
        next = REG(rm);
        if (next & 3) return 0;
        uses(k, rm);
    } else if ((op & 0x0F100000u) == 0x05100000u) {      // LDR, LDRB: immediate offset, no write-back
        uint32_t size = (op >> 22 & 1) ? 1 : 4, off = op & 0xFFF, v = 0;
        int kind = 0;
        if ((op >> 21 & 1) || rd == 15) return 0;
        uint32_t addr = (op >> 23 & 1) ? REG(rn) + off : REG(rn) - off;
        if (in_ram(c, addr, size)) memcpy(&v, c->ram + (addr - c->ram_base), size);
        else if ((addr & (size - 1)) || !(kind = spin_mmio(c, addr, size, &v, k))) return 0;
        uses(k, rn);
        r[rd] = v;
        sets(k, rd, kind == 1);
    } else if ((op & 0x0F7000F0u) == 0x015000B0u) {      // LDRH, the same
        uint32_t off = (op >> 4 & 0xF0) | rm, addr = (op >> 23 & 1) ? REG(rn) + off : REG(rn) - off, v = 0;
        if (rd == 15) return 0;
        if (in_ram(c, addr, 2)) memcpy(&v, c->ram + (addr - c->ram_base), 2);
        else if ((addr & 1) || !spin_mmio(c, addr, 2, &v, k)) return 0;
        uses(k, rn);
        r[rd] = v;
        sets(k, rd, 0);
    } else if ((op & 0x0FFFFFFFu) == 0x0320F000u || (op & 0x0FFFFFFFu) == 0x0320F004u) {     // NOP, SEV
    } else if (!(op & 0x0C000000u)) {                    // data processing
        unsigned o = op >> 21 & 15, s = op >> 20 & 1, moves = (o & 13) == 13, tests = o >= 8 && o <= 11;
        uint32_t b, co = a->cf, x = REG(rn), v, vf = a->vf;
        uint64_t t;
        if ((tests && (!s || rd)) || (moves && rn) || (!tests && rd == 15))
            return 0;                                    // other instructions, a field that has to be 0, a jump
        int plain = 1, fb = 0, fx = !moves && (k->fresh >> rn & 1);
        if (op >> 25 & 1) {
            unsigned rot = (op >> 8 & 15) * 2;
            b = ror32(op & 0xFF, rot);
            if (rot) co = b >> 31;
        } else if (op & 0x10) return 0;                  // shifts by a register, multiplies, ...
        else {
            b = shift_imm(REG(rm), op >> 5 & 3, op >> 7 & 31, a->cf, &co);
            plain = !(op & 0xFF0);
            fb = k->fresh >> rm & 1;
            reads(k, rm);
            if ((op & 0xFF0) == 0x060) uses_flags(k);    // RRX
        }
        if (!moves) reads(k, rn);
        if (o >= 5 && o <= 7) uses_flags(k);
#define ADDC(p, q, ci) (t = (uint64_t)(uint32_t)(p) + (uint32_t)(q) + (ci), v = (uint32_t)t, co = (uint32_t)(t >> 32), \
                        vf = ((~((uint32_t)(p) ^ (uint32_t)(q)) & ((uint32_t)(p) ^ v)) >> 31))
        switch (o) {
        case 0: case 8: v = x & b; break;                // AND, TST
        case 1: case 9: v = x ^ b; break;                // EOR, TEQ
        case 2: case 10: ADDC(x, ~b, 1); break;          // SUB, CMP
        case 3: ADDC(b, ~x, 1); break;                   // RSB
        case 4: case 11: ADDC(x, b, 0); break;           // ADD, CMN
        case 5: ADDC(x, b, a->cf); break;                // ADC
        case 6: ADDC(x, ~b, a->cf); break;               // SBC
        case 7: ADDC(b, ~x, a->cf); break;               // RSC
        case 12: v = x | b; break;                       // ORR
        case 13: v = b; break;                           // MOV and the shifts
        case 14: v = x & ~b; break;                      // BIC
        default: v = ~b; break;                          // MVN
        }
#undef ADDC
        // a count may be moved, have a constant added or taken from it, or be compared; nothing else
        int fresh = fx | fb;
        if (fresh && !(plain && ((o == 13 && !s) || (o == 4 && !s && fx != fb) || (o == 2 && fx && !fb) || (o == 10 && fx != fb))))
            k->bad = 1;
        if (!tests) { r[rd] = v; sets(k, rd, fresh); }
        if (s) {
            if (o >= 2 && o <= 11 && o != 8 && o != 9) {
                k->fset = 1; k->ffresh = fresh;
                if (fresh) { k->ft = fx ? x : b; k->fx = fx ? b : x; k->fswap = !fx; }
            } else uses_flags(k);                        // it leaves V, and maybe C, as they were (and is no `set`)
            a->nf = v >> 31; a->zf = !v; a->cf = co; a->vf = vf;
        }
    } else if (!vfp_step(c, a, op, pc, k)) return 0;
#undef REG
    r[15] = next;
    return 1;
}

// A round after `mark` has ended: is it the same state, but for what a timer's count is in, and does nothing of
// that go into the next round?
static int came_round(const arm_t *mark, const arm_t *a, const trk_t *k)
{
    arm_t m = *mark;
    if (k->bad || (k->fresh & k->live) || (k->ffresh && k->flive)) return 0;
    for (int i = 0; i < 15; i++) if (k->fresh >> i & 1) m.r[i] = a->r[i];
    if (k->ffresh) { m.nf = a->nf; m.zf = a->zf; m.cf = a->cf; m.vf = a->vf; }
    return memcmp(&m, a, sizeof m) == 0;
}

// Up to n instructions; returns how many were run or skipped.
static uint64_t arm_run(cs_t *c, arm_t *a, uint64_t n)
{
    uint64_t done = 0, mark_done = 0;
    arm_t mark;
    trk_t k = {0};
    int marked = 0, other = 0;
    while (done < n) {
        uint32_t pc = a->r[15];
        if (!arm_step(c, a, &k)) break;
        done++;
        if (a->r[15] > pc) continue;
        if (marked && a->r[15] != mark.r[15] && ++other < 8) continue;       // another jump back, inside the round
        if (marked && k.timers == 0 && k.nread == 0 && came_round(&mark, a, &k)) {
            uint64_t round = done - mark_done;           // the same state after every whole round
            done += (n - done) / round * round;
            while (done < n && arm_step(c, a, &k)) done++;   // the part of a round that is left
            break;
        }
        if (marked && k.timers && came_round(&mark, a, &k)) {
            uint64_t round = done - mark_done, m = (n - done) / round, w = same_way(&k, a, (uint32_t)k.timers);
            if (w < m) m = w;
            if (m > 1) {
                m--;                                     // the last of them is run
                int64_t until = rza_now(c->bus) + (int64_t)(m * (uint64_t)k.timers);
                for (int i = 0; i < k.nread; i++) if (!rza_read_plain(c->bus, k.rd[i].addr, k.rd[i].size, until)) m = 0;
                for (int i = 0; m && i < k.nread; i++) rza_read_again(c->bus, k.rd[i].addr, k.rd[i].size, m);
                c->sh.mmio_count += m * (uint64_t)k.nread;
                c->wait_reads += m * (uint64_t)k.nread;
                done += m * round;
            }
            k = (trk_t){ .bad = 1 };                     // the rest of the slice, or of the wait, one by one
            for (uint64_t left = 4 * round; left && done < n; left--, done++) if (!arm_step(c, a, &k)) return done;
            break;
        }
        if (done > SPIN_LOOK) break;
        mark = *a; marked = 1; mark_done = done; other = 0;
        k = (trk_t){0};
    }
    return done;
}

static const int ARM_REGS[16] = {
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6,
    UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_R12,
    UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC};

// Run up to n instructions of the CPU here, if it is in ARM state; the registers go from and to Unicorn.
static uint64_t spin_run(cs_t *c, uint64_t n)
{
    arm_t a = {0}, was;
    uint32_t cpsr = 0;
    if (!c->ram) return 0;
    p_reg_read(c->uc, UC_ARM_REG_CPSR, &cpsr);
    if (cpsr & 0x01000020u) return 0;                   // Thumb, Jazelle
    for (int i = 0; i < 16; i++) p_reg_read(c->uc, ARM_REGS[i], &a.r[i]);
    a.nf = cpsr >> 31; a.zf = cpsr >> 30 & 1; a.cf = cpsr >> 29 & 1; a.vf = cpsr >> 28 & 1;
    was = a;
    uint64_t d_was[16];
    uint64_t done = arm_run(c, &a, n);
    if (!done) return 0;
    uint32_t now = (cpsr & 0x0FFFFFFFu) | a.nf << 31 | a.zf << 30 | a.cf << 29 | a.vf << 28;
    if (now != cpsr) p_reg_write(c->uc, UC_ARM_REG_CPSR, &now);
    if (a.vfp > 0) {
        uint32_t f = 0;
        for (int i = 0; i < 16; i++) {
            p_reg_read(c->uc, UC_ARM_REG_D0 + i, &d_was[i]);
            if (a.d[i] != d_was[i]) p_reg_write(c->uc, UC_ARM_REG_D0 + i, &a.d[i]);
        }
        p_reg_read(c->uc, UC_ARM_REG_FPSCR, &f);
        if (a.fpscr != f) p_reg_write(c->uc, UC_ARM_REG_FPSCR, &a.fpscr);
    }
    for (int i = 0; i < 16; i++) if (a.r[i] != was.r[i]) p_reg_write(c->uc, ARM_REGS[i], &a.r[i]);
    return done;
}
