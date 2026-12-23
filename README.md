# ● RED DOT

Red Dot-class spatial audio for PipeWire on ThinkPad laptop speakers — a
measured 2×2 MIMO virtualizer, a 20-band parametric EQ, and a live GTK4
control panel. Named for the red nub.

![Red Dot control panel: EQ sweep, bypass, virtualizer width and modes](docs/demo.gif)

> **What's in the box:** the whole package. The measured speaker-correction
> IR (`irs/RedDot-Dynamic-Warm-*.irs`), the 2×2 MIMO virtualizer matrix
> (`irs/RedDot_Virt_MIMO.irs`), a ready-made chain conf
> (`confs/RedDot_Dynamic_Warm_MIMO.conf`) and ready-made EasyEffects
> presets (speaker + headphone variants of the Red Dot tuning profiles, in
> `presets/`) are all included — every one of
> them deconvolved from Red Dot tuning and ON/OFF capture runs on this
> ThinkPad. Install and enable; nothing to generate. Running it on a
> different machine? The `tools/` build scripts regenerate everything from
> that machine's tuning XML — see
> [docs/install.md](docs/install.md#6-regenerating-from-scratch-new-machine).

The whole thing is one WirePlumber smart filter chain sitting on the
internal speaker sink: an IR convolver stage carrying the machine's
tuning, a hand-drawn 20-band GEQ, dialog enhancer, autogain, multiband
compressor, regulator, and the virtualizer, ending in a limiter. Apps keep
playing to the normal hardware sink; WirePlumber inserts the chain
automatically. No sudo, no kernel modules, no virtual-sink hacks.

## Features

- **20-band GEQ with live sliders** — every band writes straight into the
  running graph via `pw-cli` (220 ms debounced, batched). No restart, no
  audio drop.
- **Virtualizer width control** — live `virt:g_out` knob, 0 to 1.5.
- **Bypass + reset with guards** — GEQ bypass drops all bands to unity and
  back without racing the debounced writes; reset restores the source curve
  even while bypass is lit.
- **Profile switching** — picks from whatever speaker-correction IRs you
  generate (nine profiles × three voicings on the development machine).
- **Rollback** — every structural change backs up the installed chain conf
  first; Rollback reinstalls the newest backup and restarts.
- **Measured MIMO crossfeed** — a 2×2 impulse-response matrix deconvolved
  from real ON/OFF capture runs of the Windows reference virtualizer, installed
  as the virtualizer stage.

## Requirements

- PipeWire with WirePlumber 0.5+ (smart-filter routing)
- `lsp-plugins` (builtin, geq, peq, convolver, mixer_x4_stereo, limiter)
- `python3` + PyGObject (GTK4) for the control panel
- Under GNOME Wayland, the panel and screenshots need `GDK_BACKEND=x11`

## Install

Follow the full walkthrough in [docs/install.md](docs/install.md). In short:

1. Install the audio data: copy the bundled `irs/` and `confs/` into place
   per the walkthrough — or, on a different machine, generate your own from
   its tuning XML (section 6) and put the IRs in `out/irs/`.
2. Build a chain conf (section 2) and install it into
   `~/.config/pipewire/pipewire.conf.d/` — exactly **one** chain conf per
   sink; two smart filters on the same sink process in series, not as
   alternatives.
3. Restart user PipeWire:
   `systemctl --user restart pipewire pipewire-pulse` (brief audio drop).
4. Set the default sink back to the hardware speakers.
5. Launch the panel: `python3 tools/reddot-control.py`

The confs are generated, not hand-kept — `tools/reddot_conf_build.py` builds
a chain conf from a profile, virtualizer mode, GEQ curve and virtualizer
gain, and rewrites IR paths to the runtime directory. The
`reddot-enable.sh` / `reddot-disable.sh` / `reddot-virt.sh on|off|mimo`
scripts do the same install/revert flow by hand for the stock variants.

## Controls

The panel splits changes into two kinds:

**Live** (written into the running graph, debounced 220 ms, one batched
`pw-cli set-param` per flush):

- The 20 GEQ sliders (±15 dB, 47 Hz – 19.7 kHz)
- GEQ **Bypass** (all bands to unity, curve restored on un-bypass)
- **Reset curve** (back to the source profile's curve, live)
- Virtualizer **Width** (`virt:g_out`, 0–1.5)

**Structural** (baked into a new conf by `reddot_conf_build.py`, installed,
PipeWire restarted; the current live values are baked in at the same time
so they survive the restart):

- **Chain** on/off
- **Profile** dropdown (27 profiles)
- **Virtualizer** mode: Off / MIMO (measured) / Synth (crossfeed)
- Synth geometry: depth k, surround boost, front/surround/height/rear
  angles (inert in MIMO mode — the measured IR carries everything)
- **Apply** and **Rollback**

State persists to `~/.config/red-dot/state.json`. On startup the panel
reads slider values back from the live graph — the graph is the truth — and
backs up every conf it replaces before touching it.

## How it works

Chain order:

```
conv → geq → peq → dialog → autogain → mbc → reg → VIRT → limiter
```

- **conv** — the machine's Red Dot speaker-correction IR (per-speaker, which
  is also why the laptop's L/R level split is pre-existing and correct).
- **geq** — LSP 20-band GEQ carrying the hand-drawn curve from the Red Dot
  tuning XML.
- **peq / dialog / autogain / mbc / reg** — the rest of the reference chain in
  the same order Red Dot runs it.
- **VIRT** — the virtualizer, in reference virtualizer's surround-stack position (after the
  regulator, before the final limiter).

Two VIRT variants ship:

- **Synth** — a parametric 2×2 crossfeed model derived from the tuning
  XML's speaker angles: a Woodworth ITD delay and head-shadow lowpass on
  each cross path, mixed by a depth factor from surround-boost.
- **MIMO (measured)** — the real thing. L/R-only sweep captures of the
  Windows reference virtualizer running ON and OFF, loopback-tapped, deconvolved
  into a 2×2 matrix and windowed to an 8192-tap, 4-channel IR
  (`L→L, R→L, L→R, R→R`). The R excitation pair needed a 24576-sample
  alignment fix (capture jitter); corrected, cross-channel energy is about
  −36 dB and the forward prediction error is under −29 dB. The mixer runs
  **wet-only** (`dry=0`): the IR already contains the direct path, so a dry
  signal would comb it. The reference virtualizer's ~42.7 ms processing latency
  is baked into the IR — worth knowing for video sync.

Per-app profile routing (Red Dot's AutoProfile) is not ported — switching
profiles is manual, one chain at a time.

## Layout

```
tools/
  reddot-control.py        # the GTK4 panel
  reddot_conf_build.py     # chain-conf builder (profile/virt/GEQ/virt-gain)
  build_personalize_geq.py# builds the stock GEQ chain conf
  build_virtualizer.py    # synth crossfeed IR + conf
  build_virtualizer_mimo.py # measured MIMO IR + conf
  deconv_virt.py          # sweep captures -> 2x2 MIMO IR (ALIGN_R fix)
  reddot-enable.sh         # install the stock chain
  reddot-disable.sh        # remove it
  reddot-virt.sh           # on|off|mimo virtualizer toggle
docs/
  install.md
```
---

**Not affiliated** — Red Dot is an independent project: own code, own
measurements, own branding. No connection to any audio vendor; every
name in this repo is our own.
