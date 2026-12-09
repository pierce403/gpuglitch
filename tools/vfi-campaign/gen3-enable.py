#!/usr/bin/env python3
"""Volatile Gen3 enable for CMP 170HX (one-shot, no burn, falls back one gen).

Recipe from the lab's measured commits (cmpunlocker origin/Gen3, 80966db + ba82a70):
  1. check OPT_DISABLE_GEN3_SPEED fuse (BAR0 0x820250) is clear -> Gen3 legal
  2. advertise first: NV_XVE_FUSE_OVERRIDE (BAR0 0x8872c) 0x6 -> 0xA
     (0xA = BOOT_GEN23_DIS_OVR|VAL + BOOT_GEN3_DIS_OVR|VAL, all 'allow')
  3. verify LINK_CAP now advertises speed 3 before touching the rate
  4. raise PHY ceiling: NV_XP_PL_LINK_CONFIG_0 (BAR0 0x8c040) MAX_LINK_RATE
     bits 19:18 -> 1 (encoding 0=16000,1=8000,2=5000,3=2500 MT/s)
  5. clear PL_CYA_0 (0x8c2c0) bit 0 (AUTO_DISABLE_GEN3_SPEED)
  6. LNKCTL2 target speed = 3 on GPU + upstream root port (found dynamically)
  7. Retrain Link from the root port, poll LNKSTA speed, fall back 3->2 if no take
"""
import os, mmap, struct, subprocess, sys, time

GPU = "0000:0a:00.0"
B0 = "/sys/bus/pci/devices/%s/resource0" % GPU

def run(cmd):
    return subprocess.check_output(cmd, text=True).strip()

def pci16(bdf, off):
    return int(run(["setpci", "-s", bdf, "CAP_EXP+%s.w" % off]), 16)

def w16(bdf, off, val):
    subprocess.check_call(["setpci", "-s", bdf, "CAP_EXP+%s.w=%04x" % (off, val)])

def bar():
    fd = os.open(B0, os.O_RDWR | os.O_SYNC)
    m = mmap.mmap(fd, os.path.getsize(B0), access=mmap.ACCESS_WRITE)
    return fd, m

def r32(m, off): return struct.unpack_from("<I", m, off)[0]
def w32(m, off, val): struct.pack_into("<I", m, off, val & 0xFFFFFFFF)

def die(msg):
    print("gen3: " + msg + "; STOP, nothing further touched")
    raise SystemExit(1)

# upstream root port = real parent of the GPU, dynamic (retrain.sh's 09:01.0 is stale here)
UP = os.path.basename(os.path.dirname(os.readlink("/sys/bus/pci/devices/" + GPU)))
print("gen3: upstream port = %s" % UP)

fd, m = bar()
if r32(m, 0) == 0xFFFFFFFF:
    die("BAR0 dead")
fuse_gen3 = r32(m, 0x820250)
fuse_gen23 = r32(m, 0x82057c)
fuse_boot3 = r32(m, 0x820580)
xve = r32(m, 0x8872c)
lc = r32(m, 0x8c040)
cap = r32(m, 0x88084)
cap2 = r32(m, 0x880a4)
cya = r32(m, 0x8c2c0)
print("gen3: pre fuse(0x820250)=%08x gen23(0x82057c)=%08x boot3(0x820580)=%08x"
      % (fuse_gen3, fuse_gen23, fuse_boot3))
print("gen3: pre XVE=%08x LINK_CONFIG=%08x MAX_RATE=%d CAP=%08x speed=%d CAP2=%08x CYA=%08x"
      % (xve, lc, (lc >> 18) & 3, cap, cap & 0xF, cap2, cya))
if fuse_gen3 & 0x202:
    die("OPT_DISABLE_GEN3_SPEED fuse SET (0x820250=%08x) - Gen3 illegal on this die" % fuse_gen3)

# 1. advertise first: XVE 0x6 -> 0xA (keep any unrelated bits)
want = (xve & ~0xF) | 0xA
w32(m, 0x8872c, want)
time.sleep(0.05)
xve = r32(m, 0x8872c)
cap = r32(m, 0x88084); cap2 = r32(m, 0x880a4)
print("gen3: XVE now %08x CAP=%08x speed=%d CAP2=%08x" % (xve, cap, cap & 0xF, cap2))
if (cap & 0xF) < 3:
    m.close(); os.close(fd)
    die("LINK_CAP still advertises speed %d after XVE=0xA - refusing to raise rate" % (cap & 0xF))

# 2. raise the PHY ceiling 8000 MT/s (bits 19:18 = 1) + clear AUTO_DISABLE_GEN3 (CYA bit0)
w32(m, 0x8c040, (r32(m, 0x8c040) & ~0xC0000) | (1 << 18))
w32(m, 0x8c2c0, r32(m, 0x8c2c0) & ~1)
time.sleep(0.05)
lc = r32(m, 0x8c040); cya = r32(m, 0x8c2c0)
print("gen3: LINK_CONFIG=%08x MAX_RATE=%d CYA=%08x bit0=%d"
      % (lc, (lc >> 18) & 3, cya, cya & 1))
m.close(); os.close(fd)

# 3. target speed on both ends, then retrain from the root port; fall back Gen3->Gen2
for gen, rate in ((3, 8), (2, 5)):
    print("gen3: attempting Gen%d (LNKCTL2 target=%d, %d GT/s)" % (gen, gen, rate))
    g = pci16(GPU, "30") & ~0xF
    u = pci16(UP, "30") & ~0xF
    w16(GPU, "30", g | gen)
    w16(UP, "30", u | gen)
    time.sleep(0.2)
    ctl = pci16(UP, "10")
    w16(UP, "10", ctl | 0x20)  # Retrain Link (downstream port bit5)
    ok = False
    for _ in range(40):  # 2 s poll
        time.sleep(0.05)
        sta = pci16(GPU, "12")
        spd = sta & 0xF
        if spd == gen:
            ok = True
            break
    print("gen3: poll done ok=%s LNKSTA=%04x speed=%d width=x%d" % (ok, sta, spd, (sta >> 4) & 0x3F))
    if ok:
        print("gen3: LINK AT GEN%d x%d" % (gen, (sta >> 4) & 0x3F))
        break
    print("gen3: Gen%d did not take; falling back" % gen)