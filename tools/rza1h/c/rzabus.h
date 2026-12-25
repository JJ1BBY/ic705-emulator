/* C-2.2-1: the peripheral register space of the RZ/A1H models in C.
 * Pure C: no Unicorn, no emulator headers (tests/test_license_boundary.py).
 * The CPU front end (any emulator) calls rza_read / rza_write for every access
 * to a peripheral window; hooks that are not modelled in C call back through
 * the function pointers set with rza_set_callbacks. */
#ifndef RZABUS_H
#define RZABUS_H
#include <stdint.h>

#ifdef _WIN32
#define RZA_EXPORT __declspec(dllexport)
#else
#define RZA_EXPORT
#endif

typedef struct rza_bus rza_bus;

typedef uint64_t (*rza_hook_read_fn)(uint32_t reg);                       /* fn() of on_read */
typedef void (*rza_hook_write_fn)(uint32_t reg, uint64_t value);          /* fn(value) of on_write */
typedef uint64_t (*rza_sized_read_fn)(uint32_t addr, uint32_t size);      /* on_read_sized */
typedef void (*rza_sized_write_fn)(uint32_t addr, uint64_t value, uint32_t size);
typedef void (*rza_notify_fn)(void);                                      /* write into the notify range */

/* handler 0: call the Python hook; otherwise a C model (RZA_H_*) with `arg` */
typedef struct { uint32_t addr, width, handler, arg; } rza_hook_row;      /* sorted by addr */
enum { RZA_H_PY = 0, RZA_H_GIC = 1, RZA_H_OSTM = 2, RZA_H_MTU2 = 3, RZA_H_SCIF = 4, RZA_H_RSPI = 5, RZA_H_PORT = 6, RZA_H_DMAC = 7, RZA_H_ADC = 8, RZA_H_GPU = 9, RZA_H_SYNC = 10, RZA_H_PHY = 11 };
/* C-2.2-15: kind 0..3 = a write of Pn / PSRn / PMn / PMSRn (mask, value as Ports passes them to out_writes),
 * kind 4 = Ports.level(n) (returned); 16..20 = the same, after C did it (IC705_C_PORT_CHECK) */
typedef uint64_t (*rza_port_fn)(int kind, int n, uint32_t mask, uint32_t value);
/* op 0 start(byte) -> ok, 1 write(byte) -> ok, 2 read() -> byte, 3 end() (peers.I2cTargets) */
typedef int64_t (*rza_i2c_fn)(int op, int byte);
/* C-2.3: op 0 receive source bytes of SSIF ch into buf (returns the length), 1 / 2 RAM read / write
 * through Python (no fast path), 3 / 4 a failed RAM read / write (Python raises); -1: error */
typedef int64_t (*rza_dma_fn)(int op, int ch, uint32_t addr, uint8_t *buf, uint32_t n);
typedef int (*rza_mrd_fn)(void *uc, uint64_t addr, void *buf, size_t n);          /* uc_mem_read */
typedef int (*rza_mwr_fn)(void *uc, uint64_t addr, const void *buf, size_t n);    /* uc_mem_write */

typedef struct { uint32_t addr; uint8_t kind, size; uint64_t value; } rza_log_ent;   /* kind 0 = R, 1 = W */
typedef int64_t (*rza_ext_fn)(void *ctx, int arg);                              /* rza_gate_set_ext */

RZA_EXPORT rza_bus *rza_create(int nwin, const uint32_t *base, const uint32_t *size);
RZA_EXPORT void rza_destroy(rza_bus *b);
RZA_EXPORT uint8_t *rza_window_ptr(rza_bus *b, int i);
RZA_EXPORT int rza_in_window(rza_bus *b, uint32_t addr);

RZA_EXPORT void rza_set_callbacks(rza_bus *b, rza_hook_read_fn rd, rza_hook_write_fn wr,
                                  rza_sized_read_fn srd, rza_sized_write_fn swr,
                                  rza_notify_fn notify);
RZA_EXPORT int rza_set_hooks(rza_bus *b, const rza_hook_row *rd, int nrd,
                             const rza_hook_row *wr, int nwr,
                             const uint32_t *srd, int nsrd, const uint32_t *swr, int nswr);
RZA_EXPORT void rza_set_notify_range(rza_bus *b, uint32_t lo, uint32_t hi);

RZA_EXPORT uint64_t rza_get(rza_bus *b, uint32_t addr, uint32_t size);
RZA_EXPORT void rza_put(rza_bus *b, uint32_t addr, uint32_t size, uint64_t value);
/* Bus.read / Bus.write of tools/rza1h/machine.py */
RZA_EXPORT uint64_t rza_read(rza_bus *b, uint32_t addr, uint32_t size);
RZA_EXPORT void rza_write(rza_bus *b, uint32_t addr, uint32_t size, uint64_t value);

/* access log and counts (Bus.log, Bus.log_limit, Bus.seen) */
RZA_EXPORT void rza_log_config(rza_bus *b, uint32_t limit, uint32_t already_logged);
RZA_EXPORT uint32_t rza_log_count(rza_bus *b);
RZA_EXPORT const rza_log_ent *rza_log_ptr(rza_bus *b);
RZA_EXPORT void rza_seen_add(rza_bus *b, int kind, uint32_t addr, uint32_t size, uint64_t n);
/* for the slice loop, which repeats the reads of a waiting loop by arithmetic. rza_read_plain: 1 = the
 * count of an OSTM channel that counts up freely (each read moves the clock on by one tick), 2 = the pins of a port
 * that is all in C and cannot change by itself before tick `until`, 0 = anything else. rza_read_again: n more reads
 * of such a register, their values not wanted */
RZA_EXPORT int rza_read_plain(rza_bus *b, uint32_t addr, uint32_t size, int64_t until);
RZA_EXPORT void rza_read_again(rza_bus *b, uint32_t addr, uint32_t size, uint64_t n);
RZA_EXPORT uint32_t rza_seen_count(rza_bus *b);
/* up to `max` entries: key[i] = addr << 8 | kind << 4 | size, cnt[i] */
RZA_EXPORT uint32_t rza_seen_export(rza_bus *b, uint64_t *key, uint64_t *cnt, uint32_t max);

/* GIC (class Gic of machine.py): ids 0..1023. The ticks of the trace are read from *ticks. */
RZA_EXPORT void rza_set_ticks_ptr(rza_bus *b, int64_t *ticks);
RZA_EXPORT void rza_gic_raise(rza_bus *b, uint32_t irq);
RZA_EXPORT int rza_gic_irq_line(rza_bus *b);
/* T-3: Gic.waiting(): an enabled pending interrupt below PMR that irq_line does not show only
 * because of the running priority (a handler is active); the CPU would take it after the EOI */
RZA_EXPORT int rza_gic_waiting(rza_bus *b);
RZA_EXPORT int rza_gic_is_active(rza_bus *b, uint32_t irq);
RZA_EXPORT int rza_gic_is_enabled(rza_bus *b, uint32_t irq);
/* state: flags[irq] bit0 enabled, bit1 pending; active in order; acks per id */
RZA_EXPORT void rza_gic_export(rza_bus *b, uint8_t *flags, uint16_t *active, uint32_t *nactive, uint64_t *acks);
RZA_EXPORT void rza_gic_import(rza_bus *b, const uint8_t *flags, const uint16_t *active, uint32_t nactive, const uint64_t *acks);
RZA_EXPORT uint32_t rza_gic_overflow(rza_bus *b);
typedef struct { int64_t ticks; uint16_t id; uint8_t ev; } rza_trace_ent;       /* ev 0 raise, 1 ack, 2 eoi */
RZA_EXPORT uint32_t rza_gic_trace_count(rza_bus *b);
RZA_EXPORT const rza_trace_ent *rza_gic_trace_ptr(rza_bus *b);
/* Time and the timers (Bus.advance, Ostm, Mtu2 of machine.py). advance adds `ticks` to *ticks and
 * runs update() of OSTM0, OSTM1 and MTU2 (the first three of Bus.advance); next_event is the
 * earliest of their next_event (-1: none). */
RZA_EXPORT void rza_advance(rza_bus *b, int64_t ticks);
RZA_EXPORT int64_t rza_now(rza_bus *b);
RZA_EXPORT int64_t rza_next_event(rza_bus *b);
/* ostm: [running, start, periods_signalled]; mtu2: [running mask (bit = index of 0, 3, 4),
 * tcnt x3, stamp x3, due_valid, due x3, pend_valid, npend, pend x14] */
RZA_EXPORT void rza_ostm_export(rza_bus *b, int i, int64_t *out);
RZA_EXPORT void rza_ostm_import(rza_bus *b, int i, const int64_t *in);
RZA_EXPORT void rza_mtu2_export(rza_bus *b, int64_t *out);
RZA_EXPORT void rza_mtu2_import(rza_bus *b, const int64_t *in);
/* Gates (C-2.2-5): the Python models whose update() does nothing until an access to their
 * registers or a time. A gate is dirty after any access (read or write, from the CPU or from
 * Python) to [lo, hi); rza_gate_run says whether the model has to run now (dirty, or
 * now >= due) and clears the dirty flag; the model's quiet_due() then sets the new due. */
RZA_EXPORT int rza_gate_add(rza_bus *b, uint32_t lo, uint32_t hi);
/* C-2.2-14: one more address range [lo, hi) that makes gate g dirty (up to 16 in all); 0 or -1 */
RZA_EXPORT int rza_gate_extend(rza_bus *b, int gate, uint32_t lo, uint32_t hi);
RZA_EXPORT void rza_gate_set_due(rza_bus *b, int gate, int64_t due);
RZA_EXPORT int rza_gate_run(rza_bus *b, int gate);
RZA_EXPORT void rza_gate_reset(rza_bus *b);
/* C-2.2-6: bitmask of the gates >= first that have to run now (clears their dirty flags), and
 * a counter that grows whenever a gate becomes dirty (so Python can tell when to scan again) */
RZA_EXPORT uint32_t rza_gate_scan(rza_bus *b, int first);
RZA_EXPORT int64_t *rza_gate_gen_ptr(rza_bus *b);
RZA_EXPORT int64_t *rza_py_gen_ptr(rza_bus *b);
RZA_EXPORT void rza_dmac_config(rza_bus *b, int check);       /* C-2.9: DMAC CHCTRL in C */
RZA_EXPORT void rza_dmac_stats(rza_bus *b, uint64_t *out);     /* compared, different (check) */
RZA_EXPORT void rza_adc_config(rza_bus *b, int on, int check, const uint16_t *v);   /* C-2.9: ADCSR in C */
RZA_EXPORT void rza_adc_stats(rza_bus *b, uint64_t *out);                 /* C-2.9: calls from C into Python */
/* C-2.2-14: mark the gates that cover addr dirty (a state change of a model that is not a CPU access) */
RZA_EXPORT void rza_gate_touch(rza_bus *b, uint32_t addr);
/* C-2.2-14: let the CPU front end skip the Python callback of the models when no gate has to run:
 * the plan is split at its one ungated entry (rza_fifo_update); gates [0, split) run before it,
 * [split, ngate) after it. gate check mode: always the full callback. */
RZA_EXPORT void rza_gate_set_split(rza_bus *b, int split, int check);
RZA_EXPORT int rza_gate_split(rza_bus *b);
RZA_EXPORT int rza_gate_check(rza_bus *b);
RZA_EXPORT int rza_ngate(rza_bus *b);
RZA_EXPORT int rza_gate_pending(rza_bus *b, int lo, int hi);
RZA_EXPORT uint32_t rza_gate_scan_range(rza_bus *b, int first, int last);
RZA_EXPORT void rza_gic_trace_clear(rza_bus *b);

/* C-2.2-4: the FIFO side of SCIF 0..7 and RSPI 0..4 (class Scif, class Rspi of machine.py).
 * Their register hooks and update() run in C; the RSPI peer (and select_end) are Python callbacks.
 * Buffers: id 3 i + {0 tx, 1 rx, 2 rx_paced} for SCIF i (i < 8), 24 + 2 j + {0 tx, 1 rx} for RSPI j.
 * scal: int64 [8 + 5][8], see rzabus.c. fifo_update runs the bus's SCIF channels then rspi0..4
 * (their order in Bus.advance); rza_scif_update / rza_rspi_update run one channel.
 * 3-2: rza_scif_config(n, rxi[n], txi[n]) says how many SCIF channels the bus has and their RXI / TXI
 * (0: none); a new bus has the IC-705's 0..4. */
RZA_EXPORT int rza_scif_config(rza_bus *b, int n, const uint32_t *rxi, const uint32_t *txi);
/* 4-3: a SCIF channel in clock-synchronous receive mode whose peer answers every receive with the same 4 bytes
 * (tools/rza1h/board7300.SyncRx._scr), on its SCSCR write hook (RZA_H_SYNC). int64 sy[16], see rzabus.c. A write
 * that needs Python (sy[SY_PYNEED], or a version request among the new transmitted words) calls the Python hook;
 * the others are done here, their words and receives kept as pending (rza_sync_cmds; Python takes them). */
RZA_EXPORT int64_t *rza_sync_ptr(rza_bus *b);
RZA_EXPORT const uint8_t *rza_sync_cmds(rza_bus *b, uint32_t *n);
RZA_EXPORT void rza_sync_clear(rza_bus *b);
/* The PHY behind ETHER's PIR (tools/rza1h/ether.py Phy: the program clocks MDIO by hand all the time), on its read
 * and write hooks (RZA_H_PHY). int64 ph[48], see rzabus.c PH_*. */
RZA_EXPORT int64_t *rza_phy_ptr(rza_bus *b);
typedef int (*rza_peer_fn)(int ch, int byte);
typedef void (*rza_end_fn)(int ch);
RZA_EXPORT void rza_fifo_set_callbacks(rza_bus *b, rza_peer_fn peer, rza_end_fn end);
/* C-2.2-15: ports (which 0 inputs, 1 out, 2 pm: uint16[12]) and the bit-banged I2C peer (int64[12]) */
RZA_EXPORT uint16_t *rza_port_ptr(rza_bus *b, int which);
RZA_EXPORT int64_t *rza_i2c_ptr(rza_bus *b);
RZA_EXPORT void rza_port_config(rza_bus *b, uint32_t pymask, uint32_t pdmask, int check);
RZA_EXPORT void rza_port_set_callbacks(rza_bus *b, rza_port_fn port, rza_i2c_fn i2c);
RZA_EXPORT void rza_i2c_changed(rza_bus *b);
/* data bytes in lumps: op 4 (n: at most) -> how many put in the read buffer, 5 (n) take the write buffer's,
 * 6 (n) n of the bytes given by 4 were read */
RZA_EXPORT void rza_i2c_flush(rza_bus *b);
RZA_EXPORT uint8_t *rza_i2c_lumps(rza_bus *b, int which, int on);
RZA_EXPORT void rza_port_set_pd(rza_bus *b, int i, int port, int bit, int vb, int va, int64_t at);
RZA_EXPORT void rza_port_set_npd(rza_bus *b, int n);
RZA_EXPORT uint32_t rza_port_peek(rza_bus *b, int n);
/* C-2.9 stage 4: peers.PanelLink in C (state int64[48], see rzabus.c PN_* / PF_*) */
RZA_EXPORT void rza_panel_update(rza_bus *b);
RZA_EXPORT int64_t rza_panel_due(rza_bus *b);
RZA_EXPORT void rza_panel_set_attn(rza_bus *b, int v);
RZA_EXPORT int64_t *rza_panel_ptr(rza_bus *b);
RZA_EXPORT uint8_t *rza_panel_status_ptr(rza_bus *b);
RZA_EXPORT const uint8_t *rza_panel_frames(rza_bus *b, uint32_t *n);
RZA_EXPORT int rza_panel_frames_set(rza_bus *b, const uint8_t *d, uint32_t n, int64_t count);
RZA_EXPORT void rza_panel_set_pd(rza_bus *b, int i);
/* C-2.13 stage 1: peers.DspVersionPeer in C; gates whose update() is in C */
RZA_EXPORT void rza_dsp_update(rza_bus *b);
RZA_EXPORT int64_t rza_dsp_due(rza_bus *b);
RZA_EXPORT int rza_dsp_byte(rza_bus *b, int x);
RZA_EXPORT int64_t *rza_dsp_ptr(rza_bus *b);
RZA_EXPORT uint8_t *rza_dsp_bytes_ptr(rza_bus *b);
RZA_EXPORT const uint8_t *rza_dsp_buf(rza_bus *b, int which, uint32_t *n);
RZA_EXPORT int rza_dsp_buf_set(rza_bus *b, int which, const uint8_t *src, uint32_t n);
RZA_EXPORT void rza_dsp_set_pd(rza_bus *b, int i);
RZA_EXPORT void rza_dsp_sync_pd(rza_bus *b);
RZA_EXPORT void rza_hs_write(rza_bus *b, int n, uint32_t mask, uint32_t val);   /* C-2.13 stage 2 */
RZA_EXPORT void rza_hs_update(rza_bus *b);
RZA_EXPORT int64_t rza_hs_due(rza_bus *b);
RZA_EXPORT int64_t *rza_hs_ptr(rza_bus *b);
RZA_EXPORT void rza_hs_set_pd(rza_bus *b, int i);
RZA_EXPORT void rza_hs_sync_pd(rza_bus *b);
RZA_EXPORT void rza_gate_set_cmask(rza_bus *b, uint32_t m);
RZA_EXPORT int64_t *rza_gp_ptr(rza_bus *b);                                     /* C-2.15 stage 1 */
RZA_EXPORT const uint8_t *rza_gp_regs(rza_bus *b, uint32_t *n);
RZA_EXPORT void rza_gp_regs_clear(rza_bus *b);
RZA_EXPORT int rza_gp_fifo(rza_bus *b, uint32_t v);
RZA_EXPORT void rza_dmac_fast_config(rza_bus *b, int on, int pend);                   /* C-2.15 stage 2 */
RZA_EXPORT int rza_dmac_predict(rza_bus *b, uint32_t base, uint32_t v, uint32_t *stat, uint8_t *data, uint32_t *n);
RZA_EXPORT const uint8_t *rza_dmac_tr(rza_bus *b, uint32_t *n);
RZA_EXPORT void rza_dmac_tr_clear(rza_bus *b);
RZA_EXPORT uint64_t rza_dmac_fastn(rza_bus *b);
RZA_EXPORT void rza_gate_read_range(rza_bus *b, int g, uint32_t lo, uint32_t hi);   /* C-2.13 stage 3 */
RZA_EXPORT int rza_gate_part(rza_bus *b, int lo, int hi);
RZA_EXPORT void rza_gate_set_pre(rza_bus *b, int pre);
RZA_EXPORT void rza_gate_set_ext(rza_bus *b, int g, rza_ext_fn fn, void *ctx, int arg);
RZA_EXPORT int rza_gate_pre(rza_bus *b);
RZA_EXPORT void rza_gate_pre_run(rza_bus *b);
/* C-2.3: continuous DMA streams and the SSIF transmit frames */
RZA_EXPORT int rza_dma_update(rza_bus *b);
RZA_EXPORT int64_t rza_dma_next(rza_bus *b);
RZA_EXPORT void rza_dma_set(rza_bus *b, int n, int on, uint32_t base, int set, int64_t due);
RZA_EXPORT void rza_dma_set_order(rza_bus *b, const int32_t *order, int k);
RZA_EXPORT void rza_dma_get(rza_bus *b, int n, int64_t *out);
RZA_EXPORT void rza_dma_config(rza_bus *b, uint32_t srcmask, double rate, uint32_t sink_limit, int check);
RZA_EXPORT void rza_dma_set_callbacks(rza_bus *b, rza_dma_fn fn);
RZA_EXPORT void rza_dma_set_mem(rza_bus *b, void *uc, rza_mrd_fn mrd, rza_mwr_fn mwr);
RZA_EXPORT int rza_tx_pending(rza_bus *b, uint8_t *out_order, uint32_t *n, uint64_t *total);
RZA_EXPORT void rza_tx_take(rza_bus *b, int ch, uint8_t *out);
RZA_EXPORT void rza_tx_clear(rza_bus *b);
RZA_EXPORT uint8_t *rza_dma_log(rza_bus *b, uint32_t *n);
RZA_EXPORT void rza_dma_log_clear(rza_bus *b);
RZA_EXPORT void rza_gate_set_split2(rza_bus *b, int split2);
RZA_EXPORT int rza_gate_split2(rza_bus *b);
RZA_EXPORT void rza_fifo_enable(rza_bus *b, int on);
RZA_EXPORT int64_t *rza_scal_ptr(rza_bus *b);
RZA_EXPORT uint32_t rza_buf_len(rza_bus *b, int id);
RZA_EXPORT const uint8_t *rza_buf_ptr(rza_bus *b, int id);
RZA_EXPORT int rza_buf_append(rza_bus *b, int id, const uint8_t *p, uint32_t n);
RZA_EXPORT void rza_buf_del(rza_bus *b, int id, uint32_t start, uint32_t end);
RZA_EXPORT void rza_buf_clear(rza_bus *b, int id);
RZA_EXPORT void rza_fifo_update(rza_bus *b);
RZA_EXPORT void rza_scif_update(rza_bus *b, int i);
RZA_EXPORT void rza_rspi_update(rza_bus *b, int j);
RZA_EXPORT void rza_seen_clear(rza_bus *b);
/* One row of vg.draw_image_argb / vg.draw_image (grey) into RGB565 pixels: pixel gx[i] of dst from pixel col[i]
 * of src; returns the pixels written (the transparent ones are left) */
RZA_EXPORT int rza_row_argb(uint8_t *dst, const uint8_t *src, const int32_t *gx, const int32_t *col, int n);
RZA_EXPORT int rza_row_grey(uint8_t *dst, const uint8_t *src, const int32_t *gx, const int32_t *col, int n);
RZA_EXPORT void rza_gic_trace_add(rza_bus *b, int64_t ticks, int ev, uint32_t id);   /* also: seeding from a Python list */
#endif
