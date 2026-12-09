#!/usr/bin/env python3
"""Port cmpunlocker origin/Gen3 pcie deltas onto HEAD's patch content.

Start: /tmp/gen3port/src-cur  = upstream 615.71.09 + PATCH_ORDER[0:6] + HEAD's
                               pcie-gen2.patch + pcie-gen2-probe-retrain.patch
End:   same tree with the Gen3 deltas (fuse-clamped target, XVE 0xA, CYA bit0,
       MAX_RATE from fuse, retrain fallback ladder).
Verifies each replacement hit exactly once.
"""
import pathlib, re

ROOT = pathlib.Path("/tmp/gen3port/src-cur")
KGSP = ROOT / "src/nvidia/src/kernel/gpu/gsp/kernel_gsp.c"
TU102 = ROOT / "src/nvidia/src/kernel/gpu/gsp/arch/turing/kernel_gsp_tu102.c"
NV = ROOT / "kernel-open/nvidia/nv.c"

def sub1(text, pat, repl, what, flags=0):
    new, n = re.subn(pat, repl, text, count=1, flags=flags)
    assert n == 1, f"{what}: {n} matches (want 1)"
    print(f"ok: {what}")
    return new

# ---- kernel_gsp.c mid-boot block ----
t = KGSP.read_text()
t = sub1(t,
    r"const NvU32 PCIE_GEN2_LINK_SPEED = 0x00000002U;",
    "const NvU32 PCIE_GEN2_LINK_SPEED =\n"
    "                (((GPU_REG_RD32(pGpu, 0x00820250U) & 1U) == 0U) ? 3U : 2U);",
    "kgsp: LINK_SPEED fuse-clamped")
t = sub1(t,
    r"cya0 = cya0 & ~\(1U << 2\);",
    "cya0 = cya0 & ~((1U << 2) | (1U << 0));",
    "kgsp: CYA_0 clears bit0 too")
t = sub1(t,
    r"linkCfg = \(linkCfg & ~0x000C0000U\) \| \(0x2U << 18\);",
    "linkCfg = (linkCfg & ~0x000C0000U) |\n"
    "                          (((PCIE_GEN2_LINK_SPEED >= 3U) ? 0x1U : 0x2U) << 18);",
    "kgsp: MAX_RATE fuse-clamped")
t = sub1(t,
    r"PCIe LINK_CONFIG_0 after MAX_RATE=2: 0x%08x",
    "PCIe LINK_CONFIG_0 after MAX_RATE=8G: 0x%08x",
    "kgsp: MAX_RATE log string")
t = sub1(t,
    r"GPU_REG_WR32\(pGpu, 0x0008872cU, 0x00000006U\);",
    "GPU_REG_WR32(pGpu, 0x0008872cU, 0x0000000AU);",
    "kgsp: XVE_OVR 0x6 -> 0xA")
KGSP.write_text(t)

# ---- kernel_gsp_tu102.c late block ----
t = TU102.read_text_text() if hasattr(TU102, "read_text_text") else TU102.read_text()
t = sub1(t,
    r"cyaLate = cyaLate & ~\(1U << 2\);",
    "cyaLate = cyaLate & ~((1U << 2) | (1U << 0));",
    "tu102: CYA_0 late clears bit0 too")
t = sub1(t,
    r"linkCfgLate = \(linkCfgLate & ~0x000C0000U\) \| \(0x2U << 18\);",
    "linkCfgLate = (linkCfgLate & ~0x000C0000U) |\n"
    "                              (((((GPU_REG_RD32(pGpu, 0x00820250U) & 1U) == 0U)\n"
    "                                 ? 0x1U : 0x2U)) << 18);",
    "tu102: late MAX_RATE fuse-clamped")
t = sub1(t,
    r"PCIe LINK_CONFIG_0 late MAX_RATE=2: 0x%08x",
    "PCIe LINK_CONFIG_0 late MAX_RATE=8G: 0x%08x",
    "tu102: late MAX_RATE log string")
t = sub1(t,
    r"GPU_REG_WR32\(pGpu, 0x0008872cU, 0x00000006U\);",
    "GPU_REG_WR32(pGpu, 0x0008872cU, 0x0000000AU);",
    "tu102: late XVE_OVR 0x6 -> 0xA")
TU102.write_text(t)

# ---- nv.c: replace the whole retrain function with Gen3's version ----
gen3_patch = pathlib.Path("/tmp/gen3-nv.patch").read_text()
lines = gen3_patch.splitlines()
start = next(i for i, l in enumerate(lines)
            if l.startswith("+") and "nv_cmp170hx_retrain_gen2(nv_state_t *nv)" in l)
while "static void" not in lines[start]:
    start -= 1
end = start
# function ends at the "+}" right before the comment " /* ... * Brings up ..."
while True:
    end += 1
    nxt = lines[end + 1] if end + 1 < len(lines) else ""
    nxt2 = lines[end + 2] if end + 2 < len(lines) else ""
    if lines[end].rstrip() == "+}" and "/*" in (nxt.lstrip(" +"), nxt2.lstrip(" +")) and "/*" not in lines[end]:
        break
func_lines = [l[1:] for l in lines[start:end + 1]]  # strip the leading '+'
gen3_func = "\n".join(func_lines) + "\n"
print("extracted Gen3 nv.c function: %d lines" % len(func_lines))

t = NV.read_text()
m = re.search(r"static void\nnv_cmp170hx_retrain_gen2\(nv_state_t \*nv\)\n\{.*?\n\}\n", t, re.S)
assert m, "nv.c: HEAD function not found"
print("ok: nv.c: HEAD function found (%d chars)" % len(m.group(0)))
t = t[:m.start()] + gen3_func + t[m.end():]
NV.write_text(t)
print("ok: nv.c: function replaced with Gen3 version")
print("PORT-DONE")