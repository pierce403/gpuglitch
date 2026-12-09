# Campaign methods: getting a CMP 170HX to goldilocks and burning it open

This documents the working methods of the 2026-11-20 → 11-23 campaign that unlocked
this card's 80 GB / 108 SM potential. It is a lab notebook, not a recommendation: every
cell, voltage and timing below was measured on **one card** (`10de:20c2` rev a1) on one
rig, and the boundaries moved with both card state and temperature. Re-derive everything
for a new specimen; nothing here transfers blindly. [Campaign record](../runs/2026-11-20_23-cmp170hx-campaign.md)

## The one-line method

Vary **timings** (`t_dip`) as deliberately as voltages (`v_dip`), temp-gate every shot,
classify only after the card is verifiably booted, and treat "goldilocks" as a
**runtime latch** you trade for a burn window — never as a state to keep.

## Rig

DUT hosting the card + a Raspberry Pi Pico (same `fw=lab-psr1` firmware as the handoff
era: dalzyu/pico-ga100vfi `e1ebd97` + the three 8gb-vfi-tools patches, flashed via
**physical BOOTSEL + UF2 copy** — never flash this Pico over the serial `b` route, it
wedges the RP2350). Driverless boots for hunting (`pci-stub.ids=10de:20c2`,
`pci=noaer`, nvidia blacklisted with `install nvidia /bin/true`); AC bounce via a
Home-Assistant-scripted smart plug, driven only through `powercycle.sh` (20 s off,
ping wait, 3 retries).

## Definitions (as used by the campaign tools)

- **under** — DSOV=1, CRC `0x55`: dip too shallow, nothing corrupted, card boots clean.
- **dirty over** — DSOV=0, CRC `0x00`: whole fuse block read as zeros; card boots but
  the chain is invalid; nothing unlockable.
- **clean over / goldilocks** — DSOV=0 **and** CRC `0x55`, privilege mask full
  (`0xffffffff`), FPF row readable, DSOV write-back works: the *selective* flip. The
  fuse write window opens in this state.
- **marker** — DSOV=1 with a nonzero partial CRC (`0x57` = block0 fail, `0x75` = block2,
  `0x77` = both): the pulse grazed the read cycle but not the DSOV row; a *map edge*,
  not an outcome.
- **wedge** — GFW never reaches `0xFF`, BAR0 dead, config space garbage
  (`b76000a1`-style): card bricked until a full AC cycle. **A wedge is not a datum**;
  never classify (or count) a shot without boot-aware gating.

## The two working cells

| | Cell 1 (pre-burn) | Cell 2 (post row-304 burn) |
|---|---|---|
| `v_dip` | 321 | 375 |
| `pw` | 197 | 198 |
| `t_dip` | −78 | **+59** |
| `fast` | 1 | 0 |
| `temp raw` | 393 | 397 |
| found by | t_dip walk (−80→−75 boundary hunt) | init-edge t_dip walk (57→61, s1 −58) |

Cell 1's window is in the **read phase** (t_dip negative). Cell 2's is in the
**init phase** — first ~50 µs post-PEX_RST. That is the campaign's central finding:
the fuse row that decides DSOV is sampled **early**, and after the card's fuse state
changes (the row-304 burn), the reachable window moved to a different phase entirely.
The pre-burn cell was dead post-burn (32 straight unders).

## Boundaries and drift

All of this moves with temperature (~1 `v_dip` code per 5-10 raw counts, ~1 µs edges):

- **Grid (11-21, bootable card, t_dip −60):** poison at v_dip ≤317; clean overs
  318-321 × pw 195-197; under ≥322. pw edge between 197 and 198 µs.
- **t_dip axis (320/197):** −120..−80 under; −80/−75 boundary; −75..−70 clean over;
  −65 and −20..0 wedge; +20 poison.
- **Post-burn (unbootable card):** markers at 381-388 (0x57/0x77); clean window at
  375 × pw 198 × +59 (fast 0, slow ramp shifts the effective trough ~1 VID step).
- **Temp gate:** fired only inside `[390, 402]` raw (cell 1) / `[386, 400]` (cell 2);
  wedge band ≤331, under band ≥397.

## Burn-window criteria (ffcalc `ffmacro.in_write_window`)

`FUSECTRL IDLE ∧ FUSEDEBUG=0 ∧ CRC_STATUS=0x55 ∧ EFP=1 ∧ DSOV=0`. Sequence per
BURNING.md: `status` → `CMD_SENSE` (DSOV must stay 0) → per-row `CMD_READ` vs snapshot →
arm (SBFE_SHADOW, WDATA_WR_SECURE cleared, seven assertions) → per record: row blank →
lock-row check → **FUSEWDATA `0x82000C`** (NOT FUSEDATA `0x820008` — read-only, writes
drop) → `CMD_PROGRAM` → IDLE ≤10 s → read-back == record. Poison (`FUSECTRL 0xBADFxxxx`):
stop all reads, full power-off, CMD_SENSE, reassess.

13 rows in one latch held through every `CMD_PROGRAM`; every read-back byte-exact.

## Tooling (tools/vfi-campaign/)

Each script's docstring is its operating manual; the policy comments inside them are
the paid-for lessons (temp gates, boot-aware classify, preflight cadence, PGID kills,
bounce-retry policy). Short version:

- **`hunt.py`** — adaptive cell-list hunter (temp gate → fire → boot-aware classify →
  boundary majority-vote / interior first-clean-stop; bounce only on real wedges).
- **`tempwatch.py`** — waits for the raw temp to cross the target (falling), then fires
  the known cell with retries; for re-entering a temp-ordered window on demand.
- **`sweep2.py`** — the post-burn window hunt: init-edge t_dip walk over a
  (v_dip × t_dip) grid with tight temp gate, poison-streak hard-stop, HOLD-and-report
  on a clean window. **v6 found the burn window.**
- **`burn-driver.py`** — full-auto pipeline: bounce → driverless boot → autoshot md5
  gate → preflight → temp window → fire the cell until goldilocks holds → verify gates
  (ffcalc verify + burntool status OPEN) → test burn → post-status.
- **`gen3-enable.py` / `gen3-port.py`** — the Gen3 attempt (volatile BAR0 recipe; port of
  the cmpunlocker `origin/Gen3` deltas onto the patched driver). Negative result: the
  port broke the driver; PCIe 3.0 unfinished.
- **`powercycle.sh`** — the AC bounce (HA-scripted smart plug): 20 s off, ping wait,
  3 retries. The only sanctioned way to bounce.

## Safety invariants (all learned the hard way)

- A driver must never touch a glitched card (driverless/pci-stub before any campaign).
- Never drive PEX_RST high; no SBR — it has damaged a card.
- Never glitch, pulse PEX_RST, or FLR while GFW boot status is `0x01`; never
  power-cycle mid-boot.
- Burns are permanent. Never burn without: fresh snapshot, `sim` + `verify` green,
  owner's explicit OK. A wrong FF record bricks the card.
- Poison: stop all BAR0 reads, full AC power-off, CMD_SENSE, reassess.
- Kill probes by PGID, never the wrapper PID; let in-flight bounces finish.
- Card-identifying data (snaps, dumps, goldilocks logs) stays out of public repos.