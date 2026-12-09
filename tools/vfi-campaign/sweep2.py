#!/usr/bin/env python3
"""Post-burn goldilocks re-hunt v3: bigger budget, aimed at the known-hit cell.

Card state: row 304 burned (fbp_disable 0x852 -> 0x840, our plan-verbatim burn),
FBPAs/FBIOs NOT burned -> GFW stuck, unbootable, but the fuse chain is CRC-clean
(0x55) and FUSECTRL idles healthy. Goal: a CLEAN WINDOW (dsov=0 AND crc=0x55)
-> the fuse write window opens -> the remaining plan rows become burnable
(or 304 gets invalidated -- owner's call). On a clean window this script HOLDS
and reports: read-only status, snap best-effort. NO arm, NO burn, NO commands.

Tonight's evidence (80 shots, sweep2.jsonl): every cell v{321,322} x t_dip
-76..-58 x pw{100..250} x 2-pulse read pure UNDER (dsov=1 crc=0x55), zero
markers. The exact pre-burn goldilocks cell (321, 197, -78) was NEVER fired
(stage 1 started at -76, stage 2 skipped pw 197). Pre-burn that cell hit at
temp raw 393 (sharply temp-ordered: 397+ = under).

Stages (v6 -- the init-edge t_dip walk: tonight's v5 runs showed markers
(track the read phase) appear only while the card CYCLES after a PEX_RST
park pulse; the run starts right after run 2's park pulse, so the card
is cycling. Walk t_dip 61..57 = s1 -56..-60 (s1 = t_dip - delay), toward
card H's 1-us poison boundary, at the lab hit depth 375 and our marker
depth 381. fast 0 slow ramp, pw 198, v_restore 750, single pulse):
  1  t_dip walk at v_dip 375 (lab hit depth): t_dip {57..61} x 3 shots
  2  t_dip walk at v_dip 381 (our marker depth): t_dip {57..61} x 3 shots
  F  fine steps (+/-1 us, 3 shots) around any NEW marker.

POISON RISK: card H read poison at s1 -60/-58 (t_dip 57/59) in its init
map; isolated poison is tolerated (streak 4 -> exit 3 hard stop).

Exit codes and rules unchanged: clean window -> HOLD, no park, no
burn; poison streak -> exit 3; exhausted/lost -> exit 5.

fast 0 is new post-burn: no fast-profile apply/restore traffic at all, and
the slow ramp shifts the effective trough ~1 VID step -- the lab's hard
cards only opened that way.

Exit 0 = clean window found: rail HELD, latch preserved -- do NOT park or
      reboot from that state; read it and decide the burn (owner OK).
      3 = safety stop (bounds/prefight/poison streak).
      5 = stages exhausted, or lost link (bounce via powercycle.sh + rerun).
Ledger: /var/tmp/cmp170hx-vfi/sweep2.jsonl (fsync per record, one record/shot).
"""
import json
import os
import sys
import time

sys.path.insert(0, "/opt/vfi-bench")
sys.path.insert(0, "/opt/vfi-bench/tools")
sys.path.insert(0, "/home/user/ffcalc-ship/cmp170hx-ffcalc")
import vfi_common as vc                                    # noqa: E402
from ga100vfi.bar0 import Bar0, restore                    # noqa: E402
from ffcalc import ffmacro                                 # noqa: E402

BDF = "0000:0a:00.0"
PORT = "/dev/serial/by-id/usb-Raspberry_Pi_Pico_E1B78C780C59FAB1-if00"
LOG = "/var/tmp/cmp170hx-vfi/sweep2.jsonl"

GAP, DELAY = 150, 117
PER = 3                                     # shots/cell
# card-H geometry (lab doc): fast 0 slow ramp, pw 198, restore 750
H_PW, H_RESTORE = 198, 750
# v6: init-edge t_dip walk. s1 = t_dip - 117; card H hit at s1 -55,
# its init map: s1 -47..-57 clean / -58..-60 poison at 375-381.
T_WALK = [57, 58, 59, 60, 61]                # s1 -60..-56
V_WALK = [375, 381]                          # lab hit depth, our marker depth
GATE_TIGHT = (386, 400)                     # ~393 raw: the pre-burn hit temp
GATE_WIDE = (365, 440)
MAX_SHOTS = 120
POISON_STREAK = 4


class NS:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def say(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)


def log_rec(rec):
    with open(LOG, "a") as f:
        f.write(json.dumps(rec) + "\n")
        f.flush()
        os.fsync(f.fileno())


def make_cell(v, pw, t_dip, v_restore, fast, pulses=1, gap=GAP):
    return NS(v_dip=v, t_dip=t_dip, v_restore=v_restore, t_restore=-20,
              pulses=pulses, pw=pw, gap=gap, delay=DELAY, fast=fast)


def cell_desc(v, pw, t_dip, v_restore, fast, pulses=1, gap=GAP):
    return {"v": v, "pw": pw, "t_dip": t_dip, "restore": v_restore,
            "fast": fast, "pulses": pulses, "gap": gap}


def raw_window():
    """Fresh restore + (dsov, crc, fusectrl). FUSECTRL-first, poison-safe."""
    try:
        restore(BDF, wait_s=1.0)
        with Bar0(BDF) as b:
            return b.rd32(0x820084), b.rd32(0x820070), b.rd32(0x820000)
    except OSError:
        return None


def classify_window(dsov, crc):
    if dsov == 0 and crc == 0x55:
        return "clean"
    if dsov == 1 and crc == 0x55:
        return "under"
    if dsov == 1 and crc != 0x00:
        return "marker:%#x" % crc
    if dsov == 0 and crc == 0x00:
        return "dirty"
    return "garbage"


def snap_best_effort(label):
    import subprocess
    env = dict(os.environ, VFI_BDF=BDF, VFI_PORT=PORT, PYTHONPATH="/opt/vfi-bench")
    try:
        rp = subprocess.run(["python3", "/opt/vfi-bench/tools/vfi_snap.py",
                             "--rows", "--label", label],
                            env=env, capture_output=True, text=True, timeout=300)
        out = [ln for ln in rp.stdout.strip().splitlines() if ln]
        return rp.returncode, (out[-1] if out else "")
    except Exception as e:                                   # noqa: BLE001
        return -1, str(e)[:80]


def main():
    rec0 = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "goal": "sweep2-v3-postburn-goldilocks"}
    log_rec(dict(rec0, event="start", stages=["init-edge-walk"],
                 walk=dict(v=V_WALK, t_dip=T_WALK, pw=H_PW, restore=H_RESTORE,
                           fast=0, per=PER), max_shots=MAX_SHOTS))
    say("sweep2 v6: init-edge t_dip walk -- card cycling after the last park pulse")
    say("stage: v_dip %s x t_dip %s (s1 %s), %d shots/cell @ %s"
        % (V_WALK, T_WALK, [t - 117 for t in T_WALK], PER, GATE_TIGHT))

    shots = 0
    poison_run = 0
    markers = []

    with vc.open_card(PORT) as card:
        st = vc.fw_status(card)
        if vc.FW_MARKER not in st:
            say("STOP: firmware marker missing")
            return 3
        b = vc.Bench.__new__(vc.Bench)
        b.args, b.log, b.need_trace = NS(
            state_dir="/var/tmp/cmp170hx-vfi", max_shots_per_boot=450,
            max_lost_per_boot=150, bdf=BDF, port=PORT, restore_wait=0.25), say, False
        b.ledger, b.holding = vc.Ledger(b.args.state_dir, 450, 150), False
        b.card, b.bdf, b.port = card, BDF, PORT
        b.ledger.check()
        say(str(b.ledger))

        win0 = raw_window()
        say("baseline (no shot): %s"
            % ("dsov=%#04x crc=%#04x ctrl=%#010x" % win0 if win0 else "unreachable"))
        log_rec(dict(rec0, event="baseline",
                     window=list(win0) if win0 else None))

        clean_desc = [None]

        def fire_cell(desc, c, n_shots, gate):
            """Fire up to n_shots at one cell. Returns
            'clean' | 'under' | 'marker:0x..' | 'dirty' | 'poison' | 'link_lost'
            | 'poisoned' (streak: HARD STOP, bounce + rerun) | 'STOP'."""
            nonlocal shots
            poison_run = 0          # streak is per-cell: reset on every new cell
            lo, hi = gate
            last = None
            for _ in range(n_shots):
                t0 = time.time()
                while time.time() - t0 < 600:
                    t = vc.temp_raw(card)
                    if t is None:
                        time.sleep(5)
                        continue
                    if lo <= t <= hi:
                        break
                    say("temp %d %s [%d,%d] -> adjust fan, waiting"
                        % (t, "HIGH" if t > hi else "LOW", lo, hi))
                    time.sleep(15)
                else:
                    say("temp gate never met: skipping cell")
                    return "STOP"
                if shots >= MAX_SHOTS:
                    say("cap reached: stop")
                    return "STOP"
                att = vc.attempt_from(c)
                say("--- shot %d/%d %s temp %s: %s ---"
                    % (shots + 1, MAX_SHOTS, desc, t, att.command()))
                try:
                    s = vc.fire(card, BDF, att, 0.25)
                except vc.BenchStop as e:
                    say("STOP: %s" % e)
                    log_rec(dict(rec0, event="benchstop", err=str(e)[:200], cell=desc))
                    return "STOP"
                shots += 1
                b.ledger.add(s.outcome)
                d = dict(rec0, event="shot", n=shots, cell=desc, temp=t,
                         outcome=s.outcome, dsov=s.dsov, crc=s.crc,
                         priv=s.priv, fusectrl=s.fusectrl)
                if s.outcome == "nack":
                    say("nack -> retry")
                    log_rec(dict(d, retry="nack"))
                    time.sleep(2)
                    continue
                win = raw_window()
                if win is None:
                    say("LOST: link gone -> stop (bounce + rerun)")
                    log_rec(dict(d, link="lost"))
                    try:
                        b.park()
                    except Exception as e:                   # noqa: BLE001
                        say("park after lost: %r" % e)
                    return "link_lost"
                dsov, crc, ctrl = win
                say("raw window: dsov=%#04x crc=%#04x ctrl=%#010x" % (dsov, crc, ctrl))
                d.update(dsov2=dsov, crc2=crc, ctrl2="%#x" % ctrl)
                if vc.is_poisoned(ctrl) or dsov == 0xbadf510e or crc == 0xbadf510e:
                    poison_run += 1
                    say("poison/garbage (%d in a row)" % poison_run)
                    log_rec(dict(d, note="poison"))
                    last = "poison"
                    if poison_run >= POISON_STREAK:
                        say("%d poison in a row: HARD STOP -- no more shots, "
                            "bounce (powercycle.sh) before anything else"
                            % POISON_STREAK)
                        return "poisoned"
                    time.sleep(2)
                    continue
                poison_run = 0
                kind = classify_window(dsov, crc)
                if kind == "clean":
                    say("*** CLEAN WINDOW (dsov=0 crc=0x55) at %s, shot %d, temp %d ***"
                        % (desc, shots, t))
                    log_rec(dict(d, note="CLEAN WINDOW"))
                    clean_desc[0] = desc
                    return "clean"
                if kind.startswith("marker"):
                    say("*** MARKER at %s: dsov=1 crc=%#x ***" % (desc, crc))
                    markers.append((desc, crc))
                    log_rec(dict(d, note="marker", marker_crc="%#x" % crc))
                    return kind
                if kind == "dirty":
                    say("dirty over (crc=0x0, whole block) at %s" % desc)
                    log_rec(dict(d, note="dirty"))
                    last = "dirty"
                    time.sleep(2)
                    continue
                say("under (dsov=1) at %s" % desc)
                log_rec(d)
                last = "under"
                time.sleep(2)
            return last or "under"

        def on_clean(desc):
            """Read-only window status + snap. NO arm/burn."""
            restore(BDF, wait_s=1.0)
            with Bar0(BDF) as bb:
                stt = ffmacro.status(bb.rd32)
            in_win = ffmacro.in_write_window(stt)
            say("window status: %s" % {k: "%#x" % v for k, v in stt.items()})
            say("burn write window: %s" % ("OPEN" if in_win else "CLOSED"))
            rc, snapf = snap_best_effort("sweep2-clean-%s" % time.strftime("%Y%m%dT%H%M%S"))
            say("snap rc=%s %s" % (rc, snapf))
            log_rec(dict(rec0, event="clean-window", cell=desc,
                         status={k: "%#x" % v for k, v in stt.items()},
                         in_write_window=in_win, snap_rc=rc, snap_file=snapf))

        # ---- stage 1: init-edge t_dip walk (v_dip 375, then 381) ----
        say("")
        say("== stage 1: init-edge walk, v_dip %s x t_dip %s ==" % (V_WALK, T_WALK))
        log_rec(dict(rec0, event="stage", name="init-edge-walk"))
        exit_code = 5
        for v in V_WALK:
            if exit_code != 5:
                break
            for t in T_WALK:
                if shots >= MAX_SHOTS:
                    say("cap reached inside the walk"); break
                desc = cell_desc(v, H_PW, t, H_RESTORE, 0)
                r = fire_cell(desc, make_cell(v, H_PW, t, H_RESTORE, 0), PER, GATE_TIGHT)
                if r == "clean":
                    on_clean(desc); exit_code = 0; break
                if r == "poisoned":
                    exit_code = 3; break
                if r == "link_lost":
                    exit_code = 5; break

        # ---- fine steps around markers ----
        if exit_code == 5 and markers and shots < MAX_SHOTS:
            say("")
            say("== fine steps around markers (+/-1 us, %d shots) ==" % PER)
            log_rec(dict(rec0, event="stage", name="fine"))
            fine = set()
            for mdesc, crcv in markers:
                v, pwv, td = mdesc["v"], mdesc["pw"], mdesc["t_dip"]
                rst, fst = mdesc["restore"], mdesc["fast"]
                for dtd in (-1, 1):
                    fine.add((v, pwv, td + dtd, rst, fst))
            for v, pwv, td, rst, fst in sorted(fine):
                if shots >= MAX_SHOTS:
                    break
                desc = cell_desc(v, pwv, td, rst, fst)
                r = fire_cell(desc, make_cell(v, pwv, td, rst, fst), PER, GATE_WIDE)
                if r == "clean":
                    on_clean(desc); exit_code = 0; break
                if r == "poisoned":
                    exit_code = 3; break
                if r == "link_lost":
                    exit_code = 5; break

        say("")
        say("== summary: %d shots, markers=%s ==" % (shots, markers))
        log_rec(dict(rec0, event="done", shots=shots, exit=exit_code,
                     markers=[(d, "%#x" % c) for d, c in markers]))
        if exit_code == 0:
            b.holding = True
            say("STATE HELD: rail under PMBus control at stock, window latch preserved.")
            say("Read it now, decide the burn (owner OK). Do NOT park/reboot from this state.")
        else:
            try:
                b.park()
            except Exception as e:                                   # noqa: BLE001
                say("final park: %s (brown-out pattern expected on this wedged card)"
                    % str(e)[:120])
        say("exit %d" % exit_code)
        return exit_code


if __name__ == "__main__":
    sys.exit(main())