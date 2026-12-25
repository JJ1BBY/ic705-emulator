<!-- SPDX-License-Identifier: GPL-2.0-only -->
# Unicorn 2.1.4 patches

`emu_unicorn` uses the patched Unicorn (patches 0002 to 0009 below, built by hand into
`work/unicorn/patched/unicorn.dll`); a git worktree without one uses the main checkout's. When there is none, the
`unicorn` package from PyPI (2.1.4) is used, and says so: one notice on stderr, and in the window for as long as it is
open. With it the emulated machine is several times slower, and **its calculations can be wrong**: a VFP instruction
never traps there, so the RTOS never saves a thread's d0-d31 and all threads share them (0007). What the patches do:
stores to RAM about 10 times faster (0002); no TLB flush on every task switch (0004); `count=` counted in the translated
code (0005) and once per block (0008); no stop check after every load and store (0006); a VFP instruction is UNDEF while
CPACR denies it (0007); less work between the blocks (0009). Choice:

* `IC705_UNICORN=pip`: the PyPI version, asked for by name (no notice on stderr).
* `IC705_UNICORN=patched`: the patched version; without it an error.
* `LIBUNICORN_PATH=<dir>`: an explicit directory of a `unicorn.dll`; wins over both.
* `IC705_UNICORN_DIR=<dir>`: the patched one's folder, and no other place; without it an error.

See `emu_unicorn/unicorn_select.py` (it runs when `emu_unicorn` is imported, before `unicorn` is). The
Python binding looks in `LIBUNICORN_PATH` first; `emu_unicorn/cfast/*.c` use whatever `unicorn.dll` the
process loaded. Unicorn is GPL-2.0 (QEMU parts under their own GPL-compatible licenses); the patches are
GPL-2.0-only. The Unicorn source tree and the built DLLs are **not** in Git (`work/unicorn/`).

## Build (by hand, on Windows)

1. `git clone --depth 1 --branch 2.1.4 https://github.com/unicorn-engine/unicorn.git work/unicorn/src`
   (commit 8028ec436f2d9376525352dd38ed9ed6b9f6be10).
2. In `work/unicorn/src`, apply the patches (the clone has CRLF line ends on Windows):
   `git apply --ignore-whitespace <repo>/emu_unicorn/unicorn-patches/0002-*.patch <repo>/emu_unicorn/unicorn-patches/0003-*.patch <repo>/emu_unicorn/unicorn-patches/0004-*.patch <repo>/emu_unicorn/unicorn-patches/0005-*.patch <repo>/emu_unicorn/unicorn-patches/0006-*.patch <repo>/emu_unicorn/unicorn-patches/0007-*.patch` and then, in this order, `0008-*.patch` and `0009-*.patch`
3. Copy `emu_unicorn/unicorn-patches/build.bat` to `work/unicorn/build.bat` and run
   `work\unicorn\build.bat patched` (needs Visual Studio 2022 with the C++ tools; its CMake and Ninja are
   used). The output is `work\unicorn\patched\unicorn.dll` (ARM only, 0.9 MB). A "failed to create
   symbolic link unicorn.o" message at the end (no privilege for symbolic links) is about `unicorn.lib`
   and can be ignored.
   **Build in `work/unicorn/src` itself** (any output folder is fine): the same source copied to a
   folder with another name built a DLL whose code was laid out differently (the source paths embedded
   in it have other lengths) and that ran about 25 % slower on the main screen (C-2.4). If the DLL in
   `patched` is in use (an emulator is running), the link fails (LNK1104): build into another folder
   and copy `unicorn.dll` when it is free.
4. Check: `python -m unittest emu_unicorn.test_unicorn_patch emu_unicorn.test_vfp_lazy emu_unicorn.test_page_links` (also run by
   `python -m unittest discover -s emu_unicorn -t .`). `test_vfp_lazy` fails (2 of its 3 tests) with a
   DLL built before 0007: when a patch is added, every working tree's `work/unicorn/patched` has to be
   built again (it is not in Git).
   Reproduced on 2026-12-02 (C-2.13): a fresh worktree of commit 8028ec4 with 0002-0007 applied by the
   command of step 2 gives the same 12 changed files, byte for byte apart from line ends, as the source
   the current `patched` DLL was built from (the DLL itself was not rebuilt for that check).

## Profile-guided builds (optional, not tried in this repository)

`build.bat` also has profile-guided modes. In the original project they made the DLL faster again
(MSVC PGO about 8-10 %, clang-cl with ThinLTO and a profile a little more), with exactly the same
behaviour of the emulated machine (the `compare` dumps and the `test_count_exact` digest were the same as
the plain build's). Only the code layout and inlining change. The training runs used scenes that are
not part of this repository; with this repository, train with any representative runs, for example the
boot check (`emu_unicorn.bootcheck`, section 5 of the top README) and a session in the window. This
procedure has not been tried with this repository.

* MSVC: `work\unicorn\build.bat build-pgo pgo-gen` (an instrumented DLL; copy `pgort140.dll` from the
  MSVC `bin\Hostx64\x64` folder next to it, or it does not load and the PyPI Unicorn is used instead),
  run the training with `LIBUNICORN_PATH=work\unicorn\build-pgo`, then `work\unicorn\build.bat build-pgo
  pgo-use`, and copy `build-pgo\unicorn.dll` to `work\unicorn\patched\`.
* clang-cl (needs the "C++ Clang tools for Windows" component of Visual Studio 2022; `build.bat` stops with
  an error naming the missing part otherwise; the repository path must have no spaces):
  `work\unicorn\build.bat build-clangpgo clang-pgo-gen`, run the training with
  `LIBUNICORN_PATH=work\unicorn\build-clangpgo` and `LLVM_PROFILE_FILE=work\unicorn\build-clangpgo\unicorn-%p.profraw`,
  merge with Visual Studio's `llvm-profdata merge -o work\unicorn\build-clangpgo\unicorn.profdata
  work\unicorn\build-clangpgo\*.profraw`, then `work\unicorn\build.bat build-clangpgo clang-pgo-use`.

After any of them, run the checks of step 4 above and `python -m unittest emu_unicorn.test_count_exact`.

## Why

C-2.2-10 / C-2.2-11 found that stores to RAM cost 40-75 ns each (loads 4-6 ns): Unicorn 2.1.4 stubs
the dirty tracking (`cpu_physical_memory_is_clean()` is always `true`), so every RAM page's write TLB
entry carries `TLB_NOTDIRTY` and every store goes through `store_helper`. `notdirty_write` cleans the
entry only if `addr_code == -1` (never true for a RAM page the guest may execute) and no memory hook of
any kind is installed (`uc_mem_hook_installed`: also `UNMAPPED` and `READ_PROT`, which
`UnicornMachine` installs).

## Files

| file | what |
|---|---|
| `build.bat` | builds `unicorn.dll` (ARM only) with the Visual Studio 2022 Community that is installed on the machine (MSVC 14.44, CMake 3.31.6 and Ninja that come with it; for the `clang-pgo-*` modes its LLVM 19): `work\unicorn\build.bat <dir> [mode]` with the source in `work\unicorn\src`. No new tool was installed. |
| `0001-prototype-A-is-clean-false-NOT-CORRECT.patch` | prototype A of C-2.2-12: `cpu_physical_memory_is_clean()` returns `false`. Stores become as fast as loads, but a store to a page with translated code is not seen: **self-modifying code runs the old translation** (the `smc` test). Only to show that the diagnosis is right. Do not apply. |
| `0002-write-fast-path-except-pages-with-code.patch` | the store fix (prototype B of C-2.2-12): see below. |
| `0004-contextidr-flush-only-when-the-asid-changes.patch` | a write to CONTEXTIDR flushes the TLB only when the ASID (bits [7:0]) changes (C-2.4). QEMU flushed on any change of the register; the IC-705 RTOS writes a new PROCID (bits [31:8], used by the debug and trace logic only) on every task switch with the ASID always 0, so the whole TLB was flushed about 2 700 times per 10^8 instructions. ARMv7-A/R ARM (DDI0406C), "CONTEXTIDR, Context ID Register, VMSA": the ASID identifies the process-specific translation table entries. See below. |
| `0005-count-compiled-into-the-translated-code.patch` | `uc_emu_start(count=n)` without a helper call per instruction (C-2.5): when no other `UC_HOOK_CODE` hook exists (ARM), each instruction's translation reads, decrements and writes back a counter in `uc_struct` and calls a helper only when it goes below 0. Stops at the same instruction as Unicorn's count hook. See below. |
| `0006-stop-taken-in-the-slow-path-not-after-every-access.patch` | no `helper_check_exit_request` call after every load and store (C-2.9): a stop requested during an access (an MMIO callback, a memory hook) is taken at the end of the slow-path access, back at the start of the instruction. Applied after 0005. See below. |
| `0008-count-per-block.patch` | the count of `count=` taken once per translated block, with the same stops as 0005 (C-2.16): see below. Applied after 0007. |
| `0009-fewer-block-lookups.patch` | less work between the translated blocks: the stop test inline, a better jump cache, jumps to another page linked, a larger TLB. Applied after 0008. See below. |
| `c24-stats-counters.py`, `c24-contextidr-asid-only.py` | measurement only (C-2.4): counters in the softmmu slow path (on a copy of the source), and the experiment form of 0004. |
| `0003-flush-translated-blocks-when-a-memory-hook-is-added.patch` | `uc_hook_add` drops the translated blocks when a `UC_HOOK_MEM_READ` / `READ_AFTER` / `WRITE` hook is added (C-2.2-13). Needed with 0002: blocks translated before the hook have the fast path compiled in and would not call it (found by `test_unicorn_patch.MemWriteHookOnFirmware`: 17 366 of 708 275 stores seen). |

## Patch 0002

* `uc_ram_write_slow(uc, ram_addr, mr)` (`exec-all.h`) = snapshot active, or region not writable, or the
  physical page holds translated code (`uc_page_has_tb`, `translate-all.c`: `PageDesc.first_tb`).
  `tlb_set_page_with_attrs` sets `TLB_NOTDIRTY` on a write entry only then (the stub `is_clean` is no longer used).
* `tlb_protect_code` (called when the first translated block is added to a page) now also sets
  `TLB_NOTDIRTY` on every TLB entry that maps that physical page, whatever the virtual address
  (`tlb_protect_ram_page`, by `iotlb.addr`), so a fast entry made earlier cannot miss a later store to code.
* `notdirty_write`: after `tb_invalidate_phys_page_fast`, the entry is cleaned (`tlb_set_dirty`) when
  `uc_ram_write_slow()` is false (no translated code left in the page), instead of the old condition
  (`addr_code == -1` and no memory hook at all).
* Memory hooks `UC_HOOK_MEM_READ` / `READ_AFTER` / `WRITE` still force the slow path for every access
  (`tcg_uc_has_hookmem`, unchanged). `UNMAPPED` / `READ_PROT` / `WRITE_PROT`: unmapped and read-protected
  accesses are detected on a TLB miss; a region without `UC_PROT_WRITE` keeps `TLB_NOTDIRTY` (slow path,
  permission check and `WRITE_PROT` hook).
* Not changed: `uc.mem_write` (from outside) does not drop translations in either Unicorn; the emulator
  must call `uc.ctl_flush_tb()` after it where it writes code.

## Tests

* `python -m unittest emu_unicorn.test_unicorn_patch`: self-modifying code (a guest store, `uc.mem_write`
  + `ctl_flush_tb`), `UC_HOOK_MEM_WRITE` sees every store (also a hook added after the code ran: on the
  firmware, needs `work/snap_main_now.bin`), and the choice of the library.

## Patch 0004

* `contextidr_write` (`qemu/target/arm/helper.c`): `tlb_flush` only when `(old ^ new) & 0xff` (the ASID of
  the Short-descriptor format) is not 0, instead of when the register value changes at all. With the
  Long-descriptor format (LPAE) the register holds no ASID and nothing is flushed, as before.
* Why it is right: the TLB entries of a translation depend on the ASID (for process-specific entries,
  nG = 1) but not on PROCID, which the architecture uses for debug and trace only. The IC-705 firmware
  maps everything global (no nG entry in its one translation table, C-2.4), so even an ASID change would
  not need a flush there; 0004 still flushes on it, as QEMU's TLB has no ASID tags.
* Measured (C-2.4): the main screen had 8 242 flushes of about 1 024 entries per 3 * 10^8 instructions and
  1.2 million page-table walks of about 106 ns; with 0004 no flush. Main screen -10 %, boot -12 %;
  compare IDENTICAL with the DLL before 0004 (snapshot 3 * 10^8, power-on 2.4 * 10^9).

## Patch 0005

Unicorn counts `count=` with a `UC_HOOK_CODE` hook (`hook_count_cb`) that runs before every instruction, and
then calls `helper_check_exit_request`: two calls per instruction, about 4.9 ns (C-2.6). 0005 keeps that way
when another code hook exists and otherwise (`count_mode` 2, ARM only) compiles the count into the code:

* `uc_emu_start`: `count_left = n`; switching between the two ways flushes the translated blocks.
* translation (`target/arm/translate.c`, ARM and Thumb): the PC is written as before, then `gen_uc_count`
  (`tcg/tcg-op.c`): `count_left -= 1`; if it is below 0, `helper_uc_count_exit` (stop request, then the same
  exit as `helper_check_exit_request`: back to the start of this instruction). In an ARM IT block
  (`no_exit_request`) `helper_uc_count_it` only withdraws a pending stop, as `helper_uc_tracecode` does with
  `UC_HOOK_FLAG_NO_STOP`; a used-up count stops at the first instruction after the block, as before.
* `uc_emu_stop` (also from an MMIO callback, or the timeout thread) subtracts `UC_COUNT_BIAS` (2^60) from
  `count_left` once, so the next instruction's check stops, as `check_exit_request` did; `revert_uc_emu_stop`
  adds it back. A stop from another thread that loses the race with the generated read-modify-write is still
  taken at the next block start (`cpu_exit`).
* `uc_hook_add` of another code hook while the count is compiled in: from then on the count hook counts, in
  the same `count_left` (`count_unified`: the rest of the running block still has the compiled count), and
  the blocks are translated again. A code hook added in the middle of a run is therefore seen from then on
  (with only the count hook, unpatched Unicorn calls it straight from the translated code and does not see
  a hook added later until the blocks are translated again).
* Checks (`emu_unicorn/test_count_exact.py`): ARM, Thumb with IT blocks (the count runs out at every
  position), MMIO reads that call `emu_stop` (inside and after an IT block), WFE, self-modifying code, a code
  hook added between and inside runs, the timeout stop. The state after every `emu_start` is the same with
  the compiled count and with the count hook, and the same with the DLLs of 0004, 0005 and the PyPI Unicorn.

## Patch 0006

Unicorn's translator emits `helper_check_exit_request` after every guest load and store (`tcg-op.c`,
`tcg_gen_qemu_ld/st_i32/i64`), so that a stop asked for during the access (`uc_emu_stop` from an MMIO
callback or a memory hook) is taken before the next instruction. On the firmware that is about 12 % of the
wall time (C-2.8, `c28split`). A RAM access on the fast path calls nothing that could ask for a stop; only
the slow path (`load_helper` / `store_helper` in `cputlb.c`: MMIO, memory hooks, unmapped or protected
pages, `TLB_NOTDIRTY`) can. 0006:

* removes the 6 helper calls after the loads and stores (the check at the start of every block stays);
* wraps `load_helper` / `store_helper`: `access_depth` counts nested slow-path accesses (an unaligned access
  is done as two or more); when the outermost one ends and a stop is pending (`cpu_loop_exit_requested`),
  `uc_exit_after_access` restores the CPU state from `retaddr` and leaves with `cpu_loop_exit_restore`, back at
  the start of the instruction, as `helper_check_exit_request` did (the instruction is done again on the next
  `emu_start`, with its access; the same as before). Code fetches (`code_read`) are not checked;
* in an ARM IT block the translator never emitted that check (`no_exit_request`): if the restored state is
  inside an IT block, the PC, `condexec_bits` and the exception syndrome that `cpu_restore_state` wrote are
  put back and nothing else is done (the stop is taken at the next block start, as before);
* `access_depth` is set to 0 by `uc_emu_start` and at `cpu_exec`'s `sigsetjmp` landing (an exception or a
  stop that leaves an access by longjmp).

Checks (`emu_unicorn/test_count_exact.py`, 11 scenarios): besides the 0005 ones, MMIO writes that stop
(ARM; Thumb with `strne` inside an IT block and `str` after it) and MMIO reads and writes that both stop.
The state after every `emu_start` is the same with the DLLs of 0005 and 0006 (and the count hook). Since
the review of C-2.9 stage 1, `work/unicorn/patched` is this DLL (also kept as `patched-0006`; the one before
is `patched-0005`).

## Patch 0007

Unicorn's `fp_exception_el()` (`qemu/target/arm/helper.c`) returns 0: every VFP / Advanced SIMD
instruction runs whatever CPACR says. The firmware's RTOS switches the VFP lazily (C-2.10, MODEL_VERSION 15):
the switch (0x200057AC) saves FPSCR and d0-d31 of the outgoing thread only while CPACR.cp10 / cp11 give
full access, and for an incoming thread that is not marked as a VFP user it turns that access off; the
thread's first VFP instruction is then UNDEF, and the UNDEF handler (0x200050DC -> 0x2012574C, cp10 / cp11
instructions only -> 0x200054DC) turns the VFP on and marks the thread (+0x25 bit 2), so its registers are
saved and restored from then on. Without the UNDEF no thread was ever marked and all threads shared d0-d31:
a title drawn by the display task with its pen position in VFP registers broke when another thread
that uses the VFP (woken by the audio interrupt) ran in between.

0007 puts back the A-profile AArch32 part of QEMU's check: CPACR.cp10 = 0 or 2 is UNDEF at PL0 / PL1
(1: at PL0), and in Non-secure state with NSACR.CP10 = 0 too. Two more changes are in the emulator, not in
Unicorn:

* Unicorn runs the firmware in Non-secure state (SCR.NS = 1); with NSACR = 0 the firmware's CPACR reads
  give 0 and its writes are ignored. `emu_unicorn/run.py` (`_nsacr_vfp`) sets NSACR.CP10 / CP11 at start and
  after loading a snapshot (older snapshots have NSACR = 0). The CPU is not switched to Secure state (banked
  registers).
* Unicorn stops at an UNDEF with `UC_ERR_INSN_INVALID` (`arm_stop_interrupt`: no `UC_HOOK_INTR`). The run
  loops (`run.py`, `cfast/cslice.c`) enter the UNDEF exception when the VFP is off and the instruction is
  not WFE / WFI: `cexc_take_undef` (`cfast/cexc.c`), LR = the instruction + 4 (ARM) or + 2 (Thumb), as the
  architecture says (the PC written with bit 0 set in Thumb state: Unicorn takes the Thumb state from it).

Checks: `emu_unicorn/test_vfp_lazy.py` (ARM and Thumb: the VFP turned off with `mcr`, one UNDEF, LR, the
handler turns the VFP on and the instruction runs again; with the VFP on, no UNDEF; skipped with a Unicorn
without 0007). Since C-2.10, `work/unicorn/patched` is this DLL (also kept as `patched-0007`).

## Patch 0008

`0008-count-per-block.patch` (C-2.16 stage B; applied after 0007): the count of `uc_emu_start(count=n)`
(0005) is taken once per translated block instead of once per instruction, with the same stops as 0005
(compare IDENTICAL with the 0007 DLL on the firmware; `test_count_exact` digests the same). The count means
what it meant: at the k-th instruction's start `count_left` = n - k (an instruction that raises an exception,
or that is done again after a stop, counts once each time it starts); a condition-failed instruction in a
Thumb IT block is not counted (0005 emits its count after the condition skip).

* At the first instruction of a block (after `insn_start`; on Thumb before the IT condition skip) the
  translator compares `count_left` with the block's number of instructions (a placeholder filled in by
  `gen_tb_end`, as QEMU's icount does). If the count covers the block, the number of its instructions
  outside IT blocks is subtracted and the block is recorded as the running one (`count_tb`). An
  instruction inside an IT block keeps 0005's own count (after its condition skip; a pending stop is
  withdrawn there, as 0005 did).
* If the count does not cover the block (or a stop is pending), `helper_uc_count_block` stops before the
  block as 0005 would (nothing left outside an IT block, or a stop pending outside one), withdraws a stop
  inside an IT block, or goes back to `cpu_exec` to run a block cut to the instructions left
  (`CF_UC_SHORT`, extended to the end of an IT block). Cut blocks are kept like other blocks (the flag and
  the count are in `CF_HASH_MASK`), so a slice that ends at the same place again translates nothing.
* A block left in the middle gives back the instructions that did not start: through `cpu_restore_state`
  (the instruction's index is known: data aborts, 0006's MMIO stop, helpers with a return address), and
  at `cpu_exec`'s `sigsetjmp` landing for an exception raised without one (the index is found from the PC,
  which is written before every instruction; SVC leaves the PC at the end of the block). `count_tb` is
  cleared when a block ends normally, at the next block's start (`helper_check_exit_request`) and by the
  count helper. `uc_ic705_count_stats(uc, out[2])` (exported) gives the exits whose instruction was not
  found (must stay 0) and the number of cut blocks run.
* Unchanged: 0006's stop in the slow path; a stop from another thread at the next block start; a code hook
  added in the middle of a run (`count_unified`: the running block's count was taken in advance).

* Inside or outside an IT block is decided twice: when translating (`no_exit_request`, i.e.
  `condexec_mask != 0`) and when giving back (the low 4 bits of `insn_start`'s second word,
  `condexec_cond << 4 | condexec_mask >> 1`). They agree for every instruction: `condexec_mask`'s bit 0 is
  0 at every `insn_start` (it is set from `condexec_bits << 1` at a block start, shifted left after every
  Thumb instruction including the IT instruction, and set to 0 by SG), so `(mask >> 1) & 0xf` is non-zero
  exactly when `mask` is; both read the same `DisasContext` fields, which nothing changes between
  `insn_start` and the count. An instruction that does not reach the count (`uc_addr_is_exit`) is left out
  of both.

Checks: `emu_unicorn/test_count_exact.py` (16 scenarios: 0005 and 0006's, and the count cut at every
position of an ARM loop, SVC / UDF / a conditional SVC in the middle of ARM and Thumb blocks, MMIO stops
before and after an IT block in the same Thumb block, data aborts in the middle of ARM blocks with the MMU on
and an invalid section descriptor; no mid-block exit loses its instruction, `test_no_count_lost`, skipped
without 0008). With a `UC_HOOK_INTR` hook Unicorn does not enter the exception (the emulator's `cexc.c` does),
so the test's hook steps over the aborted load. Effect in the original project: the emulator about 15-17 %
faster than with 0002-0007.

## Patch 0009

`0009-fewer-block-lookups.patch` (2026-12-25, for the IC-9700's speed; applied after 0008). Sampling the
instruction pointer on the main screen of the IC-9700 showed 56 % of the time in `unicorn.dll`, two functions
of it called at every block taking 35 %: `helper_check_exit_request` (18 %) and `helper_lookup_tb_ptr` (17 %).
The same two were at the top on the IC-7300. What a block does, and where a slice stops, do not change.

* **The stop test at the start of a block** (`gen_tb_start`) is in the translated code (a load of
  `icount_decr` and a branch); the helper is called only when a stop is asked for. `count_tb = NULL` (0008) is
  left out where the block's own count writes it a moment later. Not for the targets with a delay slot.
* **The jump cache** (address to block): QEMU's hash keeps a page's blocks together so that a page flush
  clears a part. On the IC-9700 a fifth of the 4.15 million lookups per emulated second missed, nine of ten
  of them because another address held the entry, without a single flush. Now a multiplicative hash over 8,192
  entries (4,096 before), two per address: 856,000 misses per second became 175,000. A page flush clears it all.
* **Jumps to another page are linked** like those inside a page. 42 % of the lookups were jumps to a fixed
  address in another page, which QEMU looks up every time because the mapping may change. It cannot change
  without a TLB flush, and the jump cache the lookup reads is valid until the same flush. The links are noted
  (`uc_page_link_add`) and all taken back at a flush (`uc_page_links_drop`). The three radios flush 11
  times in the first second after power-on, and not again on the main screen.
* **The link words in 64 bits:** on Windows, Unicorn wrote `jmp_dest` (a pointer) through `long *`, 32 bits.
* **The TLB starts with 1,024 entries** (256 before) and does not get smaller: QEMU resizes it only at a flush.
* **The end address of `uc_emu_start`** was looked up in the page tables and its blocks invalidated after every
  call (60,000 per emulated second). Now not when it is the address done last and no block was translated up
  to an end address since.

Checks: `test_page_links.py` (the mapping of a linked function changes with TLBIALL and TLBIMVA, its code or its
caller's code is overwritten; slices of 7, 100 and 100,000 instructions; it fails with a DLL that does not take
the links back, and passes with the PyPI library), `test_count_exact` (same output as 0008's DLL),
`test_unicorn_patch`, `test_vfp_lazy`; `compare` on the three radios (4e8 instructions with the panel used, 21
cuts) and the first 8 s after power-on (RAM and registers every 0.25 s): the same as 0008's DLL.
Speed on the development PC, against 0008's DLL: about 1.4 times faster on all three radios.
