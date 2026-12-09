# vfi-campaign tools

Control-host drivers for the 2026-11 CMP 170HX glitch/burn campaign. These ran on the
operator's workstation and drove the DUT (card host) over SSH; the DUT-side pieces
(`autoshot.py`, `readtemp.py`, the `/opt/vfi-bench` host package) are part of the bench
setup, not included here.

- `hunt.py` — adaptive cell-list glitch hunter (temp-gated, boot-aware classify,
  boundary majority-vote, bounce-on-wedge).
- `tempwatch.py` — temp-triggered re-fire of a known goldilocks cell, with retries.
- `sweep2.py` — post-burn window hunt: init-edge t_dip walk, poison-streak hard-stop,
  HOLD-and-report on a clean window (v6 found the burn window).
- `burn-driver.py` — full-auto bounce → goldilocks → verify gates → test-burn pipeline.
- `gen3-enable.py` — volatile BAR0-only PCIe Gen3 enable recipe (negative result).
- `gen3-port.py` — port of cmpunlocker `origin/Gen3` deltas onto the patched driver
  tree (negative result: broke the driver).
- `powercycle.sh` — AC power-cycle via a scripted smart plug (20 s off, ping wait,
  retries). The only sanctioned bounce path.

Hard-coded rig facts (BDF, serial port, md5 gates, temp bands) live at the top of each
script — retarget before any reuse. Read [docs/campaign-methods.md](../../docs/campaign-methods.md)
first: these tools assume driverless boots, temp-gated shots, boot-aware classification
and PGID-managed process control. None of them burn fuses except `burn-driver.py`, which
drives ffcalc's `burntool` and refuses to proceed unless its gates pass.