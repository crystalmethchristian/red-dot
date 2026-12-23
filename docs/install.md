# Installing Red Dot on another ThinkPad

The control panel and conf builder are portable. The measured IRs and the
stock chain conf **are included** in this repo (`irs/` and `confs/`) — they
came from one ThinkPad's tuning XML and one set of speaker captures,
so they are tuned for that machine's speakers. This walk-through covers
running the port on your own machine: install the bundled artifacts first
(sections 2 and 3), or generate your own from your machine's tuning XML
(section 6) if you want the correction matched to your speakers.

## 0. Prerequisites

- PipeWire with WirePlumber 0.5+ — the chain is a **smart filter**, so the
  linking scripts do the routing. (On older WirePlumber the chain needs the
  v1 virtual-sink form, which the builder supports via its target-sink
  flag, but smart-filter is the tested path.)
- `lsp-plugins-lv2` — the chain uses `builtin`, `geq`, `peq`, `convolver`,
  `mixer_x4_stereo`, `limiter`, `autogain`, `mb_compressor_stereo`.
- `python3` + PyGObject (GTK4) for the panel.
- A tuning XML for the machine, if you are regenerating (ThinkPads
  ship these under the Realtek audio driver directory; any reference-format XML
  works with the converter).

**Set your home folder in the bundled conf** after copying it into
`~/.config/pipewire/pipewire.conf.d/` (PipeWire needs full paths):

```
sed -i "s#/home/YOUR_USER#$HOME#g" ~/.config/pipewire/pipewire.conf.d/RedDot_Dynamic_Warm_MIMO.conf
```

## 1. Runtime directories

The panel expects:

```
~/.local/share/red-dot/irs/      # runtime IRs (the installed conf references these)
~/.local/share/red-dot/backups/  # timestamped confd-* backups
~/.config/red-dot/state.json     # panel state
~/.config/pipewire/pipewire.conf.d/   # the installed chain conf (exactly one)
```

Why a runtime IR dir: the conf embeds absolute IR paths, and a conf that
points into the repo breaks on every repo move or config cleanup. The
builder's `--ir-dir` copies IRs there and rewrites the paths.

## 2. Build a chain conf

From the repo root:

```
python3 tools/reddot_conf_build.py \
  --profile Personalize_User1-Balanced \
  --virt mimo \
  --boost 48 --angles 6,6,10,10 \
  --geq on --band-gains 3.44,3.94,4.44,3.75,3.06,2.19,1.38,0.75,0.13,-0.25,-0.63,-0.06,0.50,1.25,2.06,2.56,3.06,3.56,4.06,4.06 \
  --virt-gain 1.0 \
  --out /tmp/RedDot_Build.conf --ir-dir ~/.local/share/red-dot/irs
```

- `--virt off|synth|mimo` picks the virtualizer stage (`synth` also takes
  `--k`).
- `--geq off` bakes unity gains (a bypassed Apply).
- The profile list comes from the `RedDot-<Profile>-<Voicing>.irs` files in
  the IR source dir.

## 3. Install

Either let the panel do it (Profile / Virtualizer / chain switch, then
**Apply** — it backs up the old conf, builds, installs, restarts, and
re-reads the graph), or by hand:

```
cp /tmp/RedDot_Build.conf ~/.config/pipewire/pipewire.conf.d/
systemctl --user restart pipewire pipewire-pulse   # ~4 s audio drop
wpctl set-default <speaker sink id>                # id resolves by node.name; it shifts across restarts
```

**Exactly one chain conf per target sink.** Two smart filters on the same
sink process in *series*, not offered as alternatives — that is why the
toggle scripts swap confs instead of stacking them.

The target sink is set by the conf's `filter.smart.target`. On the
development machine it is
`alsa_output.pci-0000_04_00.6.HiFi__Speaker__sink`; find yours with
`wpctl status` (a Speaker-port sink, not Headphones or HDMI) and edit the
conf if it differs.

## 4. Verify without making noise

The sink monitor tap is pre-mute, so you can capture the processed signal
silently:

```
wpctl set-mute <sink id> 1
pw-play /usr/share/sounds/... any wav ...
pw-record --target <sink monitor> /tmp/tap.wav
wpctl set-mute <sink id> 0
```

Ground truth for routing is the Link objects in `pw-dump` (stream ->
`effect_input.RedDot_*` ACTIVE, chain output -> speaker sink ACTIVE), not
`pw-top` single-frame snapshots. Benign journal noise: "control can not be
set" for `ilm/olm/cl_*` on the mixer (those keys don't exist in this
lsp-plugins version).

## 5. Live vs structural

- Sliders (GEQ bands, bypass, reset, width) write live into the running
  graph: `pw-cli set-param <effect-node> Props '{"params":["geq:gl_3",1.4, ...]}'`,
  debounced 220 ms, one call per flush. No restart, no drop.
- Everything else (chain on/off, profile, virt mode, synth geometry) is
  structural: Apply rebuilds the conf through `reddot_conf_build.py`, bakes
  the current live values in, installs, restarts, and re-reads the graph so
  sliders reflect reality.
- Rollback reinstalls the newest `confd-*` backup and restarts.

## 6. Regenerating from scratch (new machine)

1. Convert the machine's tuning XML with
   [`speaker-tuning-to-easyeffects`](https://github.com/antoinecellerier/speaker-tuning-to-easyeffects)
   (converter mode; `--list` shows profiles × voicings, `--enable autogain
   --enable dialog` matches the Runtime toggles) to get the base conf +
   speaker-correction IR.
2. Hand-build or rebuild the GEQ stage (`build_personalize_geq.py` shows
   the pattern: LSP `para_equalizer_x32_lr`, 20 bands, curve in dB).
3. Virtualizer:
   - **Synth** — `build_virtualizer.py` (Woodworth ITD + head-shadow LP
     crossfeed from the XML angles).
   - **MIMO** — capture ON/OFF × L/R-only sweeps of the Windows virtualizer
     with a loopback tap (`playrec.ps1`/`make_sweeps.py` on the Windows
     side), then `deconv_virt.py` (fix the R-pair alignment first — the
     `ALIGN_R` constant; uncorrected, the deconvolution is 100% negative-time
     chunk), then `build_virtualizer_mimo.py`.
4. Install per section 3.

## Caveats

- **GDK_BACKEND=x11** under GNOME Wayland for the panel window and for
  screenshots of it (`import -window`).
- MIMO bakes in the reference virtualizer's ~42.7 ms latency (it is in the IR);
  noticeable for video lip-sync, irrelevant for music.
- Per-app AutoProfile routing is not ported — one static chain, manual
  profile switching.
- The dev machine's hardcoded sink name appears in the enable/disable/virt
  scripts; the panel resolves any non-monitor `alsa_output...__sink` and
  prefers a Speaker sink.