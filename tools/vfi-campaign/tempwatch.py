#!/usr/bin/env python3
"""tempwatch.py — wait for READ_TEMP1 raw to hit TARGET (falling), then fire the
goldilocks cell; retry on 'under' up to MAX_RETRIES. Stop on goldilocks/hit (snap)
or count wedges (bounce each, up to MAX_WEDGES).

Run: setsid python3 -u tempwatch.py > logs/tempwatch-<ts>.log
Kill: kill -TERM -<PGID of this python>
"""
import json
import subprocess
import sys
import time

BDF = "0000:0a:00.0"
PORT = "/dev/serial/by-id/usb-Raspberry_Pi_Pico_E1B78C780C59FAB1-if00"
VFI_ENV = f"export VFI_BDF={BDF} VFI_PORT={PORT} PYTHONPATH=/opt/vfi-bench; "

TARGET = 393          # raw temp to trigger at (falling)
CELL = (321, 197, -78)
MAX_RETRIES = 10      # 'under' retries
MAX_WEDGES = 4
POLL_S = 15


def ssh(cmd, timeout=600):
    r = subprocess.run(["./dut.sh", "-r", cmd], capture_output=True,
                       text=True, timeout=600)
    return r.stdout + r.stderr


def read_temp():
    try:
        return int(ssh("python3 /home/user/readtemp.py", timeout=60).strip().splitlines()[-1])
    except (ValueError, IndexError, subprocess.SubprocessError):
        return None


def fire():
    vd, pw, td = CELL
    out = ssh(VFI_ENV + f"python3 /home/user/autoshot.py {vd} {pw} {td}")
    rec = None
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                pass
    return rec


def outcome(rec):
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


def main():
    wedges = 0
    print(f"=== tempwatch: waiting for READ_TEMP1 raw <= {TARGET} (fan cooling), "
          f"cell {CELL}, up to {MAX_RETRIES} retries ===", flush=True)
    while True:
        t = read_temp()
        now = time.strftime("%H:%M:%S")
        print(f"  [{now}] temp {t}", flush=True)
        if t is not None and t <= TARGET:
            break
        time.sleep(POLL_S)
    print(f"  *** temp {t} <= {TARGET}: firing ***", flush=True)
    for k in range(1, MAX_RETRIES + 1):
        rec = fire()
        o = outcome(rec)
        print(f"  [{k}/{MAX_RETRIES}] -> {o}  (ledger temp {rec.get('temp_raw') if rec else '?'}) "
              f"crc={hex(rec.get('crc')) if rec and isinstance(rec.get('crc'), int) else '?'} "
              f"priv={hex(rec.get('priv')) if rec and isinstance(rec.get('priv'), int) else '?'}", flush=True)
        if o in ("goldilocks", "hit"):
            print(f"*** {o.upper()} at {CELL} on retry {k} — STOP, snapping ***", flush=True)
            print("  record:", json.dumps(rec) if rec else None, flush=True)
            snap("tempwatch-hit")
            return 0
        if o == "wedge":
            wedges += 1
            print(f"  wedge ({wedges}/{MAX_WEDGES}) -> bounce", flush=True)
            if wedges >= MAX_WEDGES:
                print("  wedge cap — stop", flush=True)
                return 1
            r = subprocess.run(["./powercycle.sh"], capture_output=True, text=True, timeout=600)
            print("  powercycle:", "complete" if r.returncode == 0 else f"FAILED rc={r.returncode}", flush=True)
            if r.returncode != 0:
                return 1
            time.sleep(30)
        # 'under' or 'over': retry at current temp (owner wants retries on under)
    print(f"=== done: {MAX_RETRIES} retries exhausted, no goldilocks ===", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())