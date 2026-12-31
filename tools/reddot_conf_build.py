#!/usr/bin/env python3
"""
reddot_conf_build.py — 'Red Dot' filter-chain conf builder
(PipeWire smart-filter chain; the Red Dot port on Maurice, ThinkPad T14).

Generalizes build_virtualizer.py (synthetic crossfeed) and
build_virtualizer_mimo.py (measured MIMO) into one CLI that emits the full
filter-chain conf for any of the 27 profile IRs × 3 virtualizer variants:

    conv_l/conv_r (profile IR) -> geq -> peq -> dialog -> autogain -> mbc
      -> reg -> [VIRT] -> limiter

VIRT variants:
  off   reg:out_* straight to limiter (the Stage-0 GEQ conf)
  synth 2x builtin convolver (RedDot_Virt_Crossfeed.irs, synthesized here from
        k/fc/tau) -> LSP mixer_x4_stereo (dry=1, cg 1,2) at the reference
        surround-stack position (Stage 3)
  mimo  4x builtin convolver (measured RedDot_Virt_MIMO.irs ch0..3 =
        L->L, R->L, L->R, R->R) -> LSP mixer_x4_stereo, wet-only
        (Stage 4; the live conf)

Parameter mapping (RedDot-style, documented — the converter repo maps
surround-boost to no widening, so this follows the Stage-3 notes):
  k   = 0.7 * boost / 96            (boost 48 -> k 0.35, the Stage-3 value)
  tau = (a/c) * radians(72 + 4*surround_angle)
        a = 8.75 cm, c = 343 m/s    (surround 6 deg -> 96 deg -> 0.4274 ms)
  fc  = 2000 Hz head-shadow lowpass (fixed; --fc overrides)
  --k / --tau override the derived values.

GEQ: the geq stage is LSP para_equalizer_x32_lr; per-band gains are exposed
as controls gl_N / gr_N (linear). --band-gains takes 20 dB values and writes
10^(dB/20) to both. --geq off bypasses by setting all 20 bands to unity.

Base template: out/pipewire-confd-personalize/RedDot_Personalize_User1_GEQ.conf
(profile swap rewrites the conv IR paths, node.description, media.name,
capture.props node.name / filter.smart.name / node.link-group; chain nodes
are named RedDot_* under the new branding, effect_input.RedDot_*).

IRs: every IR the conf references (profile IR, MIMO IR, synth crossfeed) is
copied into --ir-dir and the conf points there, so the installed conf keeps
working when the repo moves.  Default --ir-dir: ~/.local/share/red-dot/irs.

Read-only on the live stack: writes only the --out conf and the IR copies
under --ir-dir.
"""
import argparse
import json
import math
import os
import re
import shutil
import struct
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
OUTD = ROOT / "out" / "pipewire-confd-personalize"
# release-repo layout: no out/ tree — fall back to the packaged confs/ + irs/
IRS_DIR = (ROOT / "out" / "irs") if (ROOT / "out" / "irs").exists() else (ROOT / "irs")
BASE_CONF = ((OUTD / "RedDot_Personalize_User1_GEQ.conf")
             if (OUTD / "RedDot_Personalize_User1_GEQ.conf").exists()
             else ROOT / "confs" / "RedDot_Personalize_User1_GEQ_base.conf")
MIMO_IR = ((OUTD / "RedDot_Virt_MIMO.irs") if (OUTD / "RedDot_Virt_MIMO.irs").exists()
           else ROOT / "irs" / "RedDot_Virt_MIMO.irs")
CROSSFEED_IR_NAME = "RedDot_Virt_Crossfeed.irs"
XDG_DATA = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
DEFAULT_IR_DIR = XDG_DATA / "red-dot" / "irs"

MIXER_URN = "http://lsp-plug.in/plugins/lv2/mixer_x4_stereo"

FS = 48000
N_TAPS = 1024
A_M = 0.0875          # Woodworth head radius, 8.75 cm
C_MS = 343.0          # speed of sound
K_SCALE = 0.7         # k = K_SCALE * boost/96  (48 -> 0.35)
FC_DEFAULT = 2000.0

GEQ_BANDS = 20
# Laurie's Runtime.xml personalize/user1 curve (1/16 dB -> dB), the base
# conf's defaults; used only when --band-gains is not given.
GEQ_FREQS = [47, 141, 234, 328, 469, 656, 844, 1031, 1313, 1688,
             2250, 3000, 3750, 4688, 5813, 7125, 9000, 11250, 13875, 19688]


# ---------------------------------------------------------------- helpers

def load_conf(path: Path) -> dict:
    """Strip leading '#' comment lines and parse the JSON body."""
    text = Path(path).read_text()
    m = re.search(r"^\{", text, re.M)
    assert m, f"no JSON body found in {path}"
    return json.loads(text[m.start():])


def graph_of(conf: dict) -> dict:
    return conf["context.modules"][0]["args"]["filter.graph"]


def args_of(conf: dict) -> dict:
    return conf["context.modules"][0]["args"]


def profile_ir(profile: str) -> Path:
    """IR path for e.g. Personalize_User1-Balanced.
    Preference: the clean-named copy in out/pipewire-confd-personalize/
    (RedDot_Personalize_User1_Balanced.irs — what the reference confs use),
    else out/irs/RedDot-<Profile>-<hash>.irs (the 27 converter outputs)."""
    clean = OUTD / ("RedDot_" + profile.replace("-", "_") + ".irs")
    if clean.exists():
        return clean
    hits = sorted(IRS_DIR.glob(f"RedDot-{profile}-*.irs"))
    if not hits:
        raise SystemExit(f"no profile IR for RedDot-{profile}-*.irs "
                         f"(looked in {OUTD} and {IRS_DIR})")
    if len(hits) > 1:
        print(f"warn: {len(hits)} IRs match {profile}, using {hits[0].name}")
    return hits[0]


def derive_k(boost: float) -> float:
    return K_SCALE * boost / 96.0


def derive_tau_s(surround_angle: float) -> float:
    """Woodworth-style ITD: (a/c) * theta_rad, theta = 72 + 4*surround_angle.
    surround 6 deg -> 96 deg -> 0.4274 ms (the Stage-3 TAU_MS = 0.427)."""
    theta = math.radians(72.0 + 4.0 * surround_angle)
    return (A_M / C_MS) * theta


def db_to_lin(db: float) -> float:
    return 10.0 ** (db / 20.0)


# ---------------------------------------------------------------- synth IR

def synth_crossfeed_ir(k: float, fc: float, tau_s: float) -> np.ndarray:
    """F = fractional delay * 2nd-order Butterworth LP; return k*F stereo f32.
    Same algorithm as build_virtualizer.py (DC-gain normalized, NOT peak)."""
    freqs = np.fft.rfftfreq(N_TAPS, 1.0 / FS)
    lp_mag = 1.0 / np.sqrt(1.0 + (freqs / fc) ** 4)
    phase = np.exp(-2j * np.pi * freqs * tau_s)
    H = lp_mag * phase
    f = np.fft.irfft(H, N_TAPS)
    f = f / f.sum()
    kf = (k * f).astype(np.float32)
    return np.column_stack([kf, kf])


def write_wav(path: Path, ir: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ir = np.ascontiguousarray(ir, dtype=np.float32)
    nch = ir.shape[1] if ir.ndim > 1 else 1
    data = ir.tobytes()
    byte_rate = FS * nch * 4
    block_align = nch * 4
    with open(path, "wb") as fh:
        fh.write(b"RIFF")
        fh.write(struct.pack("<I", 36 + len(data)))
        fh.write(b"WAVE")
        fh.write(b"fmt ")
        fh.write(struct.pack("<IHHIIHH", 16, 3, nch, FS, byte_rate, block_align, 32))
        fh.write(b"data")
        fh.write(struct.pack("<I", len(data)))
        fh.write(data)


# ---------------------------------------------------------------- conf surgery

def set_profile(conf: dict, profile: str, ir: Path, suffix: str) -> None:
    """Rewrite IR paths + names for a profile swap.
    suffix: '' (GEQ) | '-VIRT' (synth) | '-MIMO' (mimo)."""
    a = args_of(conf)
    g = graph_of(conf)
    for n in g["nodes"]:
        if n["type"] == "builtin" and n["name"] in ("conv_l", "conv_r"):
            n["config"]["filename"] = str(ir)
    profile_part = profile.rsplit("-", 1)[0]          # drop the voicing
    node_base = "RedDot_" + profile.replace("-", "_")  # RedDot_Personalize_User1_Balanced
    a["node.description"] = f"RedDot-{profile_part}-GEQ{suffix}"
    a["media.name"] = f"RedDot-{profile_part}-GEQ{suffix}"
    a["capture.props"]["node.name"] = f"effect_input.{node_base}"
    a["capture.props"]["filter.smart.name"] = node_base
    a["capture.props"]["node.link-group"] = f"{node_base}_smart_filter"
    a["playback.props"]["node.name"] = f"effect_output.{node_base}"
    a["playback.props"]["node.link-group"] = f"{node_base}_smart_filter"


def apply_geq(conf: dict, band_gains_db=None, bypass: bool = False) -> None:
    """Write per-band linear gains (gl_N/gr_N) on the geq node.
    band_gains_db=None and not bypass -> leave the base conf's Laurie curve
    untouched. bypass=True -> unity on all 20 bands."""
    if band_gains_db is None and not bypass:
        return
    g = graph_of(conf)
    geq = next(n for n in g["nodes"] if n["name"] == "geq")
    ctl = geq["control"]
    if bypass or band_gains_db is None:
        ctl["g_in"] = 1.0
    else:
        max_pos_db = max(0.0, max(band_gains_db))
        ctl["g_in"] = round(db_to_lin(-max_pos_db), 6)
    for i in range(GEQ_BANDS):
        if bypass or band_gains_db is None:
            lin = 1.0
        else:
            lin = db_to_lin(band_gains_db[i])
        ctl[f"gl_{i}"] = lin
        ctl[f"gr_{i}"] = lin


def mixer_control(dry: float, cg: list, g_out: float = 1.0) -> dict:
    """LSP mixer control dict (1-based groups 1-4).  Every name must be a
    real port of the LSP mixer, or PipeWire logs 'can not be set' at graph
    startup (ilm_l/ilm_r/olm_l/olm_r/cl_1l..cl_4r were never ports; LSP
    1.1 names the crossfeed pairs cp_nl/cp_nr)."""
    c = {
        "enabled": 1, "mono": 0, "bal": 0.0,
        "dry": dry, "wet": 1.0, "g_out": g_out,
    }
    for n in (1, 2, 3, 4):
        c.update({
            f"cs_{n}": 0, f"cm_{n}": 0, f"ci_{n}": 0,
            f"cp_{n}l": 0.0, f"cp_{n}r": 0.0,
            f"cb_{n}": 0.0, f"cg_{n}": cg[n - 1],
        })
    return c


def remove_reg_limiter_links(conf: dict) -> None:
    g = graph_of(conf)
    removed = [l for l in g["links"]
               if l["output"].startswith("reg:out_") and l["input"].startswith("limiter:in_")]
    assert len(removed) == 2, f"expected 2 reg->limiter links, got {len(removed)}"
    g["links"] = [l for l in g["links"] if l not in removed]


def virt_synth(conf: dict, ir_path: Path, g_out: float = 1.0) -> None:
    """Stage 3: 2x convolver (crossfeed IR) + mixer, dry=1, cg 1,2 active."""
    g = graph_of(conf)
    remove_reg_limiter_links(conf)
    g["nodes"].append({
        "type": "builtin", "name": "conv_xf_lr", "label": "convolver",
        "config": {"filename": str(ir_path), "channel": 1, "gain": 1},
    })
    g["nodes"].append({
        "type": "builtin", "name": "conv_xf_rl", "label": "convolver",
        "config": {"filename": str(ir_path), "channel": 0, "gain": 1},
    })
    g["nodes"].append({"type": "lv2", "name": "virt", "plugin": MIXER_URN,
                       "control": mixer_control(0.78, [0.78, 0.78, 0.0, 0.0], g_out)})
    g["links"] += [
        {"output": "reg:out_l", "input": "conv_xf_rl:In"},
        {"output": "reg:out_r", "input": "conv_xf_lr:In"},
        {"output": "reg:out_l", "input": "virt:in_l"},
        {"output": "reg:out_r", "input": "virt:in_r"},
        {"output": "conv_xf_lr:Out", "input": "virt:in_1l"},
        {"output": "conv_xf_rl:Out", "input": "virt:in_2r"},
        {"output": "virt:out_l", "input": "limiter:in_l"},
        {"output": "virt:out_r", "input": "limiter:in_r"},
    ]


def virt_mimo(conf: dict, g_out: float = 1.0, ir_path: Path = None) -> None:
    """Stage 4: 4x convolver (measured MIMO IR) + mixer, wet-only, cg all 1."""
    g = graph_of(conf)
    remove_reg_limiter_links(conf)
    ir_path = ir_path or MIMO_IR
    convs = [
        ("conv_ll", 0, "reg:out_l", "virt:in_1l"),
        ("conv_rl", 1, "reg:out_r", "virt:in_2l"),
        ("conv_lr", 2, "reg:out_l", "virt:in_3r"),
        ("conv_rr", 3, "reg:out_r", "virt:in_4r"),
    ]
    for name, ch, _src, _dst in convs:
        g["nodes"].append({
            "type": "builtin", "name": name, "label": "convolver",
            "config": {"filename": str(ir_path), "channel": ch, "gain": 1},
        })
    g["nodes"].append({"type": "lv2", "name": "virt", "plugin": MIXER_URN,
                       "control": mixer_control(0.0, [1.0, 1.0, 1.0, 1.0], g_out)})
    for name, _ch, src, dst in convs:
        g["links"].append({"output": src, "input": f"{name}:In"})
        g["links"].append({"output": f"{name}:Out", "input": dst})
    g["links"] += [
        {"output": "virt:out_l", "input": "limiter:in_l"},
        {"output": "virt:out_r", "input": "limiter:in_r"},
    ]


SUFFIX = {"off": "", "synth": "-VIRT", "mimo": "-MIMO"}


def tame_mbc_subbass(conf: dict, mk0: float = 1.0) -> None:
    """Prevent the multiband compressor's +4 dB band-0 makeup gain from
    restoring sub-bass energy (<100 Hz) that causes cone buzz/clipping on
    small ThinkPad laptop speakers even when the GEQ cuts it. Also steepen
    the existing peq band-0 high-pass to 24 dB/oct @ 110 Hz."""
    g = graph_of(conf)
    for n in g["nodes"]:
        if n["name"] == "mbc":
            n["control"]["mk_0"] = mk0
        elif n["name"] == "peq":
            c = n["control"]
            c.update({
                "ftl_0": 2, "ftr_0": 2,
                "fml_0": 0, "fmr_0": 0,
                "sl_0": 3, "sr_0": 3,
                "fl_0": 110, "fr_0": 110,
                "ql_0": 0.707, "qr_0": 0.707,
            })


def build(profile: str, virt: str, k, fc, tau_s, boost, angles,
          geq_on: bool, band_gains_db, out: Path, ir_dir: Path,
          virt_gain: float = 1.0) -> dict:
    conf = load_conf(BASE_CONF)
    ir_dir = Path(ir_dir)
    ir_dir.mkdir(parents=True, exist_ok=True)
    # runtime IR copies: the conf must not point into the repo
    src_ir = profile_ir(profile)
    ir = ir_dir / src_ir.name
    if ir.resolve() != src_ir.resolve():
        shutil.copy2(str(src_ir), str(ir))
    set_profile(conf, profile, ir, SUFFIX[virt])
    apply_geq(conf, band_gains_db, bypass=not geq_on)
    tame_mbc_subbass(conf, 1.0)
    if virt == "synth":
        kk = derive_k(boost) if k is None else k
        tt = derive_tau_s(angles[1]) if tau_s is None else tau_s
        ffc = FC_DEFAULT if fc is None else fc
        ir_path = ir_dir / CROSSFEED_IR_NAME
        write_wav(ir_path, synth_crossfeed_ir(kk, ffc, tt))
        virt_synth(conf, ir_path, virt_gain)
        print(f"IR  : {ir_path}  (k={kk:.4f} fc={ffc:.0f} tau={tt*1000:.4f} ms, "
              f"{N_TAPS} taps, 2ch, {FS} Hz, float32)")
    elif virt == "mimo":
        mim = ir_dir / MIMO_IR.name
        if not mim.exists():
            shutil.copy2(str(MIMO_IR), str(mim))
        virt_mimo(conf, virt_gain, mim)
    # off: base conf already has reg -> limiter
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(conf, indent=4) + "\n")
    g = graph_of(conf)
    print(f"CONF: {out}")
    print(f"nodes={len(g['nodes'])} links={len(g['links'])} virt={virt}")
    return conf


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--profile", default="Personalize_User1-Balanced",
                    help="RedDot-<Profile>-<Variant>, e.g. Personalize_User1-Balanced "
                         "(27 available in out/irs/)")
    ap.add_argument("--virt", choices=["off", "mimo", "synth"], default="mimo")
    ap.add_argument("--k", type=float, default=None,
                    help="synth crossfeed depth (default: 0.7*boost/96)")
    ap.add_argument("--fc", type=float, default=None,
                    help="synth head-shadow lowpass Hz (default: 2000)")
    ap.add_argument("--tau", type=float, default=None,
                    help="synth crossfeed delay, SECONDS (default: derived from "
                         "surround angle: (a/c)*rad(72+4*surround))")
    ap.add_argument("--boost", type=float, default=48.0,
                    help="surround boost 0-96 (Red Dot scale; 48 on this machine)")
    ap.add_argument("--angles", default="6,6,10,10",
                    help="front,surround,height,rear speaker angles in degrees")
    ap.add_argument("--geq", choices=["on", "off"], default="on")
    ap.add_argument("--virt-gain", type=float, default=1.0,
                    help="virtualizer mixer output gain g_out 0-1.5 (default: 1.0; "
                         "the control panel's WIDTH slider writes this live)")
    ap.add_argument("--band-gains", default=None,
                    help="20 comma-separated dB gains (default: base conf's Laurie curve)")
    ap.add_argument("--out", default=str(XDG_DATA / "red-dot" / "staging"
                                         / "red-dot.conf"))
    ap.add_argument("--ir-dir", default=None,
                    help=f"where the conf's IRs are copied/referenced "
                         f"(default: {DEFAULT_IR_DIR})")
    a = ap.parse_args()

    angles = [float(x) for x in a.angles.split(",")]
    assert len(angles) == 4, "--angles needs front,surround,height,rear"
    gains = None
    if a.band_gains:
        gains = [float(x) for x in a.band_gains.split(",")]
        assert len(gains) == GEQ_BANDS, f"--band-gains needs {GEQ_BANDS} values"
    ir_dir = Path(a.ir_dir) if a.ir_dir else DEFAULT_IR_DIR

    build(a.profile, a.virt, a.k, a.fc, a.tau, a.boost, angles,
          a.geq == "on", gains, Path(a.out), ir_dir, a.virt_gain)


if __name__ == "__main__":
    main()