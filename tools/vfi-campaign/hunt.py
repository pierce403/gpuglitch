#!/usr/bin/env python3
"""hunt.py — adaptive cell-list glitch hunter (the one consolidated rig driver).

Supersedes adaptivehunt.py / gridprobe.py / hitwindow.py / cellprobe.py.

Policy (each rule is a paid-for lesson from 2026-11-21):
- TEMP GATE: wait for READ_TEMP1 raw >= TEMP_LO before EVERY shot
  (the wedge band was <= 331 raw; clean classify/hit band 335-347).
- PREFLIGHT: at start and after classify-confirmed wedges ONLY — never
  per-shot. This card idle-drops BAR0 seconds after a clean park; a
  per-shot preflight turns that into manufactured bounces (and each
  bounce cools the card toward the wedge band).
- BOUNCE: only on a real wedge (autoshot exit 6 / wedged=True record).
- ADAPTIVE CELLS: kind "interior" stops at the first clean classify
  (under or over are both conclusive there); kind "boundary" spends its
  full budget and majority-votes (the oracle is ~50/50 noisy at boundary
  cells — single shots there prove nothing).
- STOP ON HIT/GOLDILOCKS: snap the held state for review, exit 0.
Budgets: MAX_SHOTS shots, MAX_WEDGES bounces, per-boot caps still enforced
by autoshot's own ledger. Every shot lands in the DUT ledger (fsync'd).

Run (own session so the group is killable):
  setsid python3 -u hunt.py | tee -a logs/hunt-$(date +%Y%m%d-%H%M).log
Kill: kill -TERM -<PGID>   (ps -o pgid= -p <pid>)
"""
import json
import subprocess
import sys
import time

BDF = "0000:0a:00.0"
PORT = "/dev/serial/by-id/usb-Raspberry_Pi_Pico_E1B78C780C59FAB1-if00"
VFI_ENV = f"export VFI_BDF={BDF} VFI_PORT={PORT} PYTHONPATH=/opt/vfi-bench; "

TEMP_LO = 335            # fire only at/above this raw temp
POLL_S = 15              # temp poll period
TEMP_TIMEOUT_S = 900     # give up waiting -> fire anyway (with warning)
MAX_SHOTS = 14
MAX_WEDGES = 8

# (v_dip, pw, t_dip), budget, kind — chasing the temp-drifted goldilocks boundary:
# 321/-78 hit goldilocks at 393 raw, read under x3 at 397-401. Walk one code
# deeper (320 @ -78, yesterday's hit cell) at current temp to re-cross the edge.
CELLS = [
    ((320, 197, -78), 3, "boundary"),
]

shots = wedges = 0
tally = {}
per_shot = []


def ssh(cmd, timeout=600):
    """Run a command on the DUT as root; return stdout."""
    return subprocess.run(["./dut.sh", "-r", cmd], capture_output=True,
                          text=True, timeout=timeout).stdout


def read_temp():
    try:
        return int(ssh("python3 /home/user/readtemp.py", timeout=60).strip().splitlines()[-1])
    except (ValueError, IndexError, subprocess.SubprocessError):
        return None


def wait_band():
    """Block until READ_TEMP1 raw >= TEMP_LO (or timeout -> fire anyway)."""
    t0 = time.monotonic()
    while True:
        t = read_temp()
        if t is not None and t >= TEMP_LO:
            return t, True
        if time.monotonic() - t0 > TEMP_TIMEOUT_S:
            print(f"    temp {t} never reached {TEMP_LO} in {TEMP_TIMEOUT_S}s: firing anyway", flush=True)
            return t, False
        time.sleep(POLL_S)


def preflight():
    return "PREFLIGHT OK" in ssh(VFI_ENV + "python3 /opt/vfi-bench/tools/vfi_preflight.py --enable-decode",
                                  timeout=120)


def bounce():
    print("    bouncing power", flush=True)
    return subprocess.run(["./powercycle.sh"], capture_output=True, text=True,
                          timeout=600).returncode == 0


def fire(cell):
    """One autoshot at a cell; returns the parsed ledger record (or None)."""
    vd, pw, td = cell
    out = ssh(VFI_ENV + f"python3 /home/user/autoshot.py {vd} {pw} {td}")
    rec = None
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                pass
    if rec is None:
        print(f"    !! no JSON record from autoshot {cell}; stdout tail: {out[-300:]}", flush=True)
    return rec


def outcome(rec):
    """Record -> policy symbol. 'over' without a confirmed boot is a wedge."""
    if rec is None:
        return "wedge"
    s = rec.get("shot")
    if s in ("goldilocks", "hit"):
        return s
    if rec.get("wedged") or s in ("lost", "nack", "poisoned"):
        return "wedge"
    if s == "under":
        return "under"
    if s == "over":
        return "over" if rec.get("gfw_ok") else "wedge"
    return "wedge"


def snap(label):
    ssh(VFI_ENV + "setpci -s " + BDF + " COMMAND=0x0007")
    out = ssh(VFI_ENV + f"python3 /opt/vfi-bench/tools/vfi_snap.py --rows --label {label}", timeout=300)
    print("  snap:", out.strip().splitlines()[-3:], flush=True)


def recover():
    """After a real wedge: bounce + preflight. Returns True if card is healthy."""
    global wedges
    wedges += 1
    if not bounce():
        return False
    time.sleep(25)
    return preflight()


def main():
    global shots
    print(f"=== hunt.py: {[c[0] for c in CELLS]}, temp gate >= {TEMP_LO}, "
          f"budget {MAX_SHOTS} shots / {MAX_WEDGES} wedges ===", flush=True)
    print("--- policy: preflight at start + after real wedges only; per shot: temp-gate -> fire -> classify", flush=True)
    if not preflight():
        print("  initial preflight FAILED — not firing; bounce + retry manually", flush=True)
        return 1
    for cell, n, kind in CELLS:
        if shots >= MAX_SHOTS or wedges >= MAX_WEDGES:
            print(f"  budget reached ({shots} shots / {wedges} wedges) — stopping", flush=True)
            break
        print(f"--- cell {cell} x{n} [{kind}] (shots {shots}, wedges {wedges})", flush=True)
        votes = []
        for k in range(n):
            if shots >= MAX_SHOTS or wedges >= MAX_WEDGES:
                break
            t, in_band = wait_band()
            print(f"  temp {t} ({'in band' if in_band else 'OUT OF BAND'}) -> firing", flush=True)
            rec = fire(cell)
            shots += 1
            o = outcome(rec)
            votes.append(o)
            per_shot.append({"cell": cell, "temp": rec.get("temp_raw") if rec else t, "outcome": o})
            tally[cell] = tally.get(cell, {})
            tally[cell][o] = tally[cell].get(o, 0) + 1
            print(f"  [{k+1}/{n}] -> {o}  (ledger temp {rec.get('temp_raw') if rec else '?'})", flush=True)
            if o in ("goldilocks", "hit"):
                print(f"*** {o.upper()} at {cell} — STOP, snapping held state ***", flush=True)
                print("  record:", json.dumps(rec) if rec else None, flush=True)
                snap("hunt-hit")
                print(f"=== done early: {shots} shots, {wedges} wedges; HIT at {cell} ===", flush=True)
                report(tally, per_shot)
                return 0
            if o == "wedge":
                print("  real wedge (classify-confirmed) -> bounce", flush=True)
                if not recover():
                    print("  recover FAILED — abort", flush=True)
                    return 1
                # boundary cells keep sampling the same cell after the bounce
            elif kind == "interior":
                print("  interior cell: clean classify -> done with this cell", flush=True)
                break
        if votes and kind == "boundary":
            maj = max(set(votes), key=votes.count)
            print(f"  cell {cell} majority: {maj} (votes {votes})", flush=True)
    print(f"=== done: {shots} shots, {wedges} wedges ===", flush=True)
    report(tally, per_shot)
    return 0


def report(tally, per_shot):
    print("tally:", json.dumps({str(k): v for k, v in tally.items()}, indent=1), flush=True)
    print("per-shot:", json.dumps([{"cell": list(p["cell"]), **{k2: v2 for k2, v2 in p.items() if k2 != "cell"}}
                                    for p in per_shot]), flush=True)


if __name__ == "__main__":
    sys.exit(main())