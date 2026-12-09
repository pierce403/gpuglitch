#!/usr/bin/env python3
"""burn-driver.py — FULL AUTO: bounce -> goldilocks -> gates -> TEST BURN row 304.

No human gates: if goldilocks is hit and all verify checks pass, the burn fires.
Retry policy: under/over -> refire the cell; wedge/safety-stop -> bounce via
powercycle.sh, re-preflight, continue. Caps: MAX_SHOTS attempts, MAX_WEDGES bounces.

Sequence:
  0.  AC bounce (powercycle.sh, 20 s) -> fresh DRIVERLESS power-on (BURNING.md §2:
      card has been enumerated this boot; the burn window needs a power-on that
      never bound a driver), wait for ssh + Pico
  0.5 autoshot.py md5 gate (must be the patched HOLD version 9c967d4b...)
  1.  preflight (read-only, retries while the card settles)
  LOOP:
    2. temp-wait: poll READ_TEMP1 raw until [TEMP_LO, TEMP_HI]; outside ->
       print HIGH/LOW + wait (owner adjusts the fan), no cap
    3. fire the goldilocks cell (321,197,-78) via patched autoshot.py
        - goldilocks/hit + held  -> break loop, go to gates
        - under/over             -> retry (counts toward MAX_SHOTS)
        - wedge / rc!=0          -> bounce + preflight (counts toward MAX_WEDGES)
  4. verify held state: record fields + LIVE DSOV==0, CRC 0x55, snap rc==0
  5. ffcalc verify (live re-capture, UUID+fingerprint)        rc=0 required
  6. restore BAR0, burntool status: write window OPEN           required
  7. BURN row 304 (burntool --rows 304 --yes): sim -> window -> CMD_SENSE ->
     per-row vs snapshot -> arm -> FUSEWDATA -> CMD_PROGRAM -> read-back == 0x420004c1
  8. post-burn status: CRC must still be 0x55
NEXT (manual, printed): AC cold boot, ffscan.sh, fingerprint/defective unchanged,
     SBFE=1 expected, plan regenerated (old plan void after any burn).

Run:   setsid python3 -u burn-driver.py > logs/burn-driver-<ts>.log 2>&1 &
Kill:  kill -TERM -<PGID>
Exit:  0 = test burn done + post-status OK; 1 = a gate failed; 2 = caps exhausted
"""
import json
import subprocess
import sys
import time

# ---- config ---------------------------------------------------------------
BDF = "0000:0a:00.0"
PORT = "/dev/serial/by-id/usb-Raspberry_Pi_Pico_E1B78C780C59FAB1-if00"
VFI_ENV = "export VFI_BDF=%s VFI_PORT=%s PYTHONPATH=/opt/vfi-bench; " % (BDF, PORT)
CELL = (321, 197, -78)          # goldilocks cell (v_dip, pw, t_dip)
TEMP_LO, TEMP_HI = 390, 402     # raw READ_TEMP1 window (hits: 393-401)
TEMP_POLL_S = 15
MAX_SHOTS = 40                  # total shot attempts
MAX_WEDGES = 4                  # total bounces (excluding the initial one)
AUTOSHOT_MD5 = "9c967d4b1792abc55a2df755d3344d31"
FFCALC_DIR = "/home/user/ffcalc-ship/cmp170hx-ffcalc"
PLAN = FFCALC_DIR + "/plans/ccaec6d8-20261121.burn.json"
DUMP = (FFCALC_DIR + "/cards/ccaec6d8-f454-f5ba-4795-4d4eb0ddcba6.json")
TEST_ROW = "304"
EXPECTED_RECORD = "0x420004c1"


def say(*a):
    print(*a, flush=True)


def hr(title):
    say("")
    say("=" * 72)
    say(title)
    say("=" * 72)


def dut(cmd, timeout=600):
    """Run a command on the DUT via dut.sh -r; returns (rc, combined output)."""
    r = subprocess.run(["./dut.sh", "-r", cmd],
                       capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def bounce():
    """AC power-cycle via powercycle.sh, then wait for ssh + serial."""
    hr("BOUNCE  AC power-cycle (powercycle.sh, 20 s window) + boot wait")
    say("  [%s] powercycle starting" % time.strftime("%H:%M:%S"))
    try:
        r = subprocess.run(["./powercycle.sh"], capture_output=True, text=True,
                           timeout=900)
        say((r.stdout or "").strip()[-400:])
        if r.stderr:
            say("  powercycle stderr:")
            say("    " + "\n    ".join(r.stderr.strip().splitlines()[-10:]))
        if r.returncode != 0:
            say("!! powercycle.sh rc=%d — STOP (manual bench check needed)" % r.returncode)
            return False
    except subprocess.TimeoutExpired:
        say("!! powercycle.sh timed out — STOP (manual bench check needed)")
        return False
    say("  [%s] power OK, waiting for ssh" % time.strftime("%H:%M:%S"))
    for _ in range(30):
        rc, out = dut("uptime", timeout=30)
        if rc == 0:
            say("  ssh up: %s" % out.strip().split("load")[0].strip())
            break
        time.sleep(10)
    else:
        say("!! ssh never came back — STOP")
        return False
    # wait for the Pico serial port to re-enumerate
    for _ in range(12):
        rc, out = dut("ls %s >/dev/null 2>&1 && echo PICO_OK" % PORT, timeout=30)
        if "PICO_OK" in out:
            say("  Pico enumerated")
            return True
        time.sleep(10)
    say("!! Pico serial never came back — STOP")
    return False


# ------------------------------------------------------------------ step 0.5
def step_autoshot_gate():
    hr("GATE  patched autoshot.py md5 == %s" % AUTOSHOT_MD5)
    rc, out = dut("md5sum /home/user/autoshot.py", timeout=30)
    say(out.strip())
    return AUTOSHOT_MD5 in out


# ------------------------------------------------------------------ step 1
def step_preflight(retries=20):
    hr("STEP 1  preflight (read-only)")
    for i in range(1, retries + 1):
        rc, out = dut(VFI_ENV + "python3 /opt/vfi-bench/tools/vfi_preflight.py "
                       "--bdf %s --port %s --enable-decode" % (BDF, PORT), timeout=180)
        if "PREFLIGHT OK" in out:
            say(out.strip())
            say("   preflight OK (attempt %d)" % i)
            return True
        say("  attempt %d: not ready (%s)" % (i, out.strip().splitlines()[-1][:80]
                                              if out.strip() else "no output"))
        time.sleep(15)
    say("!! preflight never passed — STOP")
    return False


# ------------------------------------------------------------------ step 2
def step_temp_wait():
    say("")
    say("--- temp wait: raw in [%d, %d] (HIGH/LOW -> adjust the fan) ---"
        % (TEMP_LO, TEMP_HI))
    for i in range(1, 10000):
        rc, out = dut("python3 /home/user/readtemp.py", timeout=60)
        try:
            t = int(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            t = None
        stamp = time.strftime("%H:%M:%S")
        if t is None:
            say("  [%s] temp read FAILED: %s" % (stamp, out.strip()[:60]))
        elif TEMP_LO <= t <= TEMP_HI:
            say("  [%s] raw %d -> IN RANGE" % (stamp, t))
            return t
        else:
            say("  [%s] raw %d -> %s" % (stamp, t,
                "HIGH (fan UP)" if t > TEMP_HI else "LOW (fan DOWN)"))
        time.sleep(TEMP_POLL_S)
    return None


# ------------------------------------------------------------------ step 3
def fire_cell():
    """One autoshot at the cell. Returns the record dict or None."""
    vd, pw, td = CELL
    rc, out = dut(VFI_ENV + "python3 /home/user/autoshot.py %d %d %d"
                  % (vd, pw, td), timeout=600)
    rec = None
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                pass
    if rec is None:
        say(out.strip()[-500:])
        say("!! no JSON record from autoshot (rc=%d)" % rc)
    else:
        say("  shot=%(shot)s dsov=%(dsov)s crc=%(crc)s held=%(held)s "
            "held_dsov=%(held_dsov)s snap=%(snap_1st)s temp=%(temp_raw)s"
            % {**{"held_dsov": "?", "held": "?", "snap_1st": "?"},
               **{k: rec.get(k) for k in rec}})
    return rec


# ------------------------------------------------------------------ step 4
def step_verify_held(rec):
    hr("STEP 4  verify held state (record + live read)")
    ok = True
    if rec.get("shot") not in ("goldilocks", "hit"):
        say("!! shot=%s — not goldilocks/hit" % rec.get("shot")); ok = False
    if not rec.get("gfw_ok"):
        say("!! gfw_ok missing — card not verified booted"); ok = False
    if not rec.get("held"):
        say("!! held flag missing — hold path did not run"); ok = False
    if rec.get("held_dsov") != 0:
        say("!! held_dsov=%s held_lost=%s — latch did not survive"
            % (rec.get("held_dsov"), rec.get("held_lost"))); ok = False
    else:
        say("   held_dsov = 0 (latch survived revert+restore)")
    if rec.get("snap_1st") == 0:
        say("   inline snap OK -> %s" % rec.get("snap_file"))
    elif rec.get("snap_retry") == 0:
        say("   inline snap OK on retry -> %s" % rec.get("snap_file"))
    else:
        say("!! inline snap failed (rc 1st=%s retry=%s) — held state unrecorded"
            % (rec.get("snap_1st"), rec.get("snap_retry"))); ok = False
    # live re-check right now (read-only)
    rc, out = dut(VFI_ENV + "python3 - <<'EOF'\n"
                  "from ga100vfi.bar0 import Bar0, restore\n"
                  "print('restore', restore('%s', wait_s=1.0))\n"
                  "with Bar0('%s') as b:\n"
                  "    print('DSOV', hex(b.rd32(0x820084)))\n"
                  "    print('CRC', hex(b.rd32(0x820070)))\n"
                  "    print('CTRL', hex(b.rd32(0x820000)))\n"
                  "    print('GFW', hex(b.rd32(0x118234) & 0xFF))\n"
                  "EOF" % (BDF, BDF), timeout=60)
    say(out.strip())
    live = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2:
            live[parts[0]] = parts[1]
    if live.get("DSOV", "") != "0x0":
        say("!! live DSOV=%s — latch GONE" % live.get("DSOV")); ok = False
    else:
        say("   live DSOV = 0")
    if live.get("CRC") != "0x55":
        say("!! live CRC=%s" % live.get("CRC")); ok = False
    if live.get("CTRL") != "0xe0040000":
        say("!! live FUSECTRL=%s (not IDLE)" % live.get("CTRL")); ok = False
    if live.get("GFW") != "0xff":
        say("!! live GFW=%s (not fully booted)" % live.get("GFW")); ok = False
    return ok


# ------------------------------------------------------------------ step 5
def step_ffcalc_verify():
    hr("STEP 5  ffcalc verify (live re-capture: UUID + fingerprint)")
    rc, out = dut("cd %s && PYTHONPATH=. python3 -m ffcalc verify %s "
                  "--dir collected" % (FFCALC_DIR, PLAN), timeout=600)
    say(out.strip())
    if rc != 0 or "OK: plan" not in out:
        say("!! ffcalc verify FAILED (rc=%d) — NOT clear to burn" % rc)
        return False
    return True


# ------------------------------------------------------------------ step 6
def step_burn_status():
    hr("STEP 6  burntool status (write window)")
    rc, out = dut("cd %s && PYTHONPATH=. python3 -m ffcalc.burntool "
                  "status --bdf %s" % (FFCALC_DIR, BDF), timeout=120)
    say(out.strip())
    if "window: OPEN" not in out:
        say("!! write window CLOSED (rc=%d) — NOT burning" % rc)
        return False
    return True


# ------------------------------------------------------------------ step 7
def step_test_burn():
    hr("STEP 7  *** TEST BURN row %s (IRREVERSIBLE — no human gate) ***" % TEST_ROW)
    rc, out = dut("cd %s && PYTHONPATH=. python3 -m ffcalc.burntool burn %s "
                  "--dump %s --bdf %s --rows %s --yes"
                  % (FFCALC_DIR, PLAN, DUMP, BDF, TEST_ROW), timeout=900)
    say(out.strip())
    if rc != 0:
        say("!! burntool exited rc=%d" % rc)
    return rc


# ------------------------------------------------------------------ step 8
def step_post_status():
    hr("STEP 8  post-burn burntool status (CRC must stay 0x55)")
    rc, out = dut("cd %s && PYTHONPATH=. python3 -m ffcalc.burntool "
                  "status --bdf %s" % (FFCALC_DIR, BDF), timeout=120)
    say(out.strip())
    if "0x00000055" not in out:
        say("!! CRC_STATUS not 0x55 in post-status — INVESTIGATE")
        return False
    return True


def main():
    t0 = time.time()
    say("burn-driver: FULL AUTO test burn row %s on %s — %s"
        % (TEST_ROW, BDF, time.strftime("%Y-%m-%d %H:%M:%S")))
    say("cell %s, temp window [%d,%d] raw, caps: %d shots / %d wedge-bounces"
        % (CELL, TEMP_LO, TEMP_HI, MAX_SHOTS, MAX_WEDGES))

    # ---- 0: fresh driverless power-on (burn window requirement)
    if not bounce():
        return 1
    if not step_autoshot_gate():
        return 1
    if not step_preflight():
        return 1

    # ---- hunt loop: temp-wait + fire until goldilocks held
    shots = 0
    wedges = 0
    rec = None
    while True:
        t = step_temp_wait()
        if t is None:
            return 2
        shots += 1
        if shots > MAX_SHOTS:
            say("!! MAX_SHOTS exhausted — stop (no burn)")
            return 2
        say("")
        say("--- shot attempt %d/%d ---" % (shots, MAX_SHOTS))
        rec = fire_cell()
        if rec and rec.get("shot") in ("goldilocks", "hit") \
           and not rec.get("wedged") and rec.get("held"):
            say("*** GOLDILOCKS HELD (attempt %d) — proceeding to gates ***" % shots)
            break
        if rec is None or rec.get("wedged") or rec.get("shot") in ("lost", "nack", "poisoned"):
            wedges += 1
            say("    -> WEDGE/safety-stop (%d/%d)" % (wedges, MAX_WEDGES))
            if wedges > MAX_WEDGES:
                say("!! MAX_WEDGES exhausted — stop (no burn)")
                return 2
            if not bounce() or not step_preflight():
                return 1
            continue
        say("    -> %s: refire" % rec.get("shot"))

    # ---- gates, then burn — no human gate
    if not step_verify_held(rec):
        return 1
    if not step_ffcalc_verify():
        return 1
    if not step_burn_status():
        return 1
    rc = step_test_burn()
    if rc != 0:
        return 1
    if not step_post_status():
        return 1

    hr("ALL DONE — test burn of row %s complete" % TEST_ROW)
    say("row %s should now read %s; CRC 0x55 held." % (TEST_ROW, EXPECTED_RECORD))
    say("NEXT (manual): AC cold boot (powercycle.sh), then ffscan.sh on the DUT:")
    say("  - CRC_STATUS 0x55, SBFE=1 expected (fingerprint shifts, defective part unchanged)")
    say("  - row 304 == 0x420004c1, GFW 0xff, decode on")
    say("  - regenerate the plan from the new snapshot (old plan is VOID after any burn)")
    say("elapsed: %.0f s" % (time.time() - t0))
    return 0


if __name__ == "__main__":
    sys.exit(main())