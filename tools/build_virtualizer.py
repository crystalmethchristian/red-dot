#!/usr/bin/env python3
"""
build_virtualizer.py — Stage 3 of the RedDot-on-Linux port (Maurice).

Inserts the SPATIAL VIRTUALIZER into the live PipeWire smart-filter
chain as a 2x2 MIMO crossfeed network, at the reference surround-stack position
(after the surround decoder / regulator, before the final limiter).

Source of truth for parameters:
  Maurice tuning XML (50B6, personalize_user1):
    speaker_virtualizer_mode = 0        (legacy partial-surround virtualizer,
                                         NOT the advanced FFT one)
    output-mode-partial-surround-virtualizer-enable = 1
    surround-boost = 48                 (0..96 scale -> depth 0.5)
    virtualizer-front-speaker-angle = 6
    virtualizer-surround-speaker-angle = 6
    virtualizer-height/rear/rear-height-speaker-angle = 10
    virtualizer-start-band = 0          (inert)
    mi-virt-steering-enable = 0
    virtual-bass-mode = 0, virtual_bass_process_enable = 0  (inert)
  Laurie's Runtime.xml: svirt=1 (ON) for personalize/user1.

Model (documented assumptions — the reference algorithm is closed; the docs in
speaker-tuning-to-easyeffects describe it as an "FFT-domain HRTF-style
spatializer" whose only device-specific geometry is the speaker angles):

  Virtual speaker bed around the listener (2-speaker laptop):
    physical speakers      +/-20 deg   (T14 front-firing, narrow)
    virtual front          +/-31 deg   (24 + 1.2*front_angle)
    virtual surround       +/-96 deg   (72 + 4*surround_angle)
    (height: hvirt=0 on user1 -> skipped; rear: N/A on 2ch)

  Stereo -> virtual upmix:  FL<-L, FR<-R, SL<-SR<-S*d, S=(L-R)/2
  Virtual -> physical render: ipsilateral unity; contralateral path gets
    Woodworth ITD  tau = (a/c)*(theta + sin theta), a=8.75cm, c=343m/s
    head-shadow lowpass (2nd-order Butterworth, fc=2000 Hz)
  Collapsed to the 2x2 MIMO equivalent (linear, symmetric):
    out_L = L + k * F {R}
    out_R = R + k * F {L}
    F = frac_delay(0.427 ms) * LP(2 kHz)      (ITD + head shadow)
    k = 0.35  (crossfeed depth; surround-boost 48/96 = 0.5, scaled)
  Mono compatibility: out_L+out_R = (L+R)*(1+kF) — exact at every freq.
  Side gain |1-kF| peaks ~+2.5 dB near 1-2 kHz = the audible widening.

Implementation: 2x builtin convolver (channel 1 takes R, channel 0 takes L)
feeding LSP mixer_x4_stereo (stereo_in = direct path, mix_in1 = R->L
crossfeed, mix_in2 = L->R crossfeed), then into the existing limiter.

Outputs:
  out/pipewire-confd-personalize/RedDot_Virt_Crossfeed.irs   (stereo 48k f32)
  out/pipewire-confd-personalize/RedDot_Personalize_User1_GEQ_VIRT.conf
"""
import json
import re
import sys
from pathlib import Path

import numpy as np
import struct

FS = 48000
N_TAPS = 1024
TAU_MS = 0.427          # Woodworth ITD at the virtual surround angle
FC = 2000.0             # head-shadow lowpass corner
K_XF = 0.35             # crossfeed depth
IR_PATH = Path("/home/chad/reddot-port/out/pipewire-confd-personalize/RedDot_Virt_Crossfeed.irs")
BASE_CONF = Path("/home/chad/reddot-port/out/pipewire-confd-personalize/RedDot_Personalize_User1_GEQ.conf")
OUT_CONF = Path("/home/chad/reddot-port/out/pipewire-confd-personalize/RedDot_Personalize_User1_GEQ_VIRT.conf")

MIXER_URN = "http://lsp-plug.in/plugins/lv2/mixer_x4_stereo"


def synth_crossfeed_ir() -> np.ndarray:
    """F = fractional-delay * 2nd-order Butterworth LP; return k*F as stereo f32."""
    freqs = np.fft.rfftfreq(N_TAPS, 1.0 / FS)
    lp_mag = 1.0 / np.sqrt(1.0 + (freqs / FC) ** 4)
    tau = TAU_MS / 1000.0
    phase = np.exp(-2j * np.pi * freqs * tau)
    H = lp_mag * phase
    f = np.fft.irfft(H, N_TAPS)
    # Normalize DC gain to 1 (sum(f) = H[0] = 1 already; guard against drift).
    # NOTE: do NOT normalize by time-domain peak — the LP impulse peak is
    # ~2*fc/fs and peak-normalizing would inflate the LF crossfeed ~7x.
    f = f / f.sum()
    kf = (K_XF * f).astype(np.float32)
    return np.column_stack([kf, kf])            # stereo, both channels identical


def write_ir(ir: np.ndarray) -> None:
    IR_PATH.parent.mkdir(parents=True, exist_ok=True)
    ir = np.ascontiguousarray(ir, dtype=np.float32)
    nch = ir.shape[1] if ir.ndim > 1 else 1
    nsamp = ir.shape[0]
    data = ir.tobytes()
    byte_rate = FS * nch * 4
    block_align = nch * 4
    with open(IR_PATH, "wb") as fh:
        fh.write(b"RIFF")
        fh.write(struct.pack("<I", 36 + len(data)))
        fh.write(b"WAVE")
        fh.write(b"fmt ")
        fh.write(struct.pack("<IHHIIHH", 16, 3, nch, FS, byte_rate, block_align, 32))
        fh.write(b"data")
        fh.write(struct.pack("<I", len(data)))
        fh.write(data)
    print(f"IR  : {IR_PATH}  ({nsamp} taps, {nch}ch, {FS} Hz, float32)")


def load_conf(path: Path) -> dict:
    """Strip leading '#' comment lines and parse the JSON body.
    The body's first '{' is at column 0 (comments may contain braces)."""
    text = path.read_text()
    m = re.search(r"^\{", text, re.M)
    assert m, f"no JSON body found in {path}"
    return json.loads(text[m.start():])


def mixer_control() -> dict:
    c = {
        "enabled": 1, "mono": 0, "bal": 0.0,
        "dry": 1.0, "wet": 1.0, "g_out": 1.0,
        "ilm_l": 0.0, "ilm_r": 0.0, "olm_l": 0.0, "olm_r": 0.0,
    }
    for n in (1, 2, 3, 4):
        c.update({
            f"cs_{n}": 0, f"cm_{n}": 0, f"ci_{n}": 0,
            f"cp_{n}l": 0.0, f"cp_{n}r": 0.0,
            f"cb_{n}": 0.0, f"cg_{n}": 1.0 if n <= 2 else 0.0,
            f"cl_{n}l": 0.0, f"cl_{n}r": 0.0,
        })
    return c


def surgery(conf: dict) -> dict:
    graph = conf["context.modules"][0]["args"]["filter.graph"]
    nodes, links = graph["nodes"], graph["links"]

    # --- remove reg -> limiter links (virtualizer goes between) ---
    removed = [l for l in links
               if l["output"].startswith("reg:out_") and l["input"].startswith("limiter:in_")]
    assert len(removed) == 2, f"expected 2 reg->limiter links, got {len(removed)}"
    links = [l for l in links if l not in removed]

    # --- new nodes ---
    nodes.append({
        "type": "builtin", "name": "conv_xf_lr", "label": "convolver",
        "config": {"filename": str(IR_PATH), "channel": 1, "gain": 1},
    })
    nodes.append({
        "type": "builtin", "name": "conv_xf_rl", "label": "convolver",
        "config": {"filename": str(IR_PATH), "channel": 0, "gain": 1},
    })
    nodes.append({
        "type": "lv2", "name": "virt", "plugin": MIXER_URN,
        "control": mixer_control(),
    })

    # --- new links ---
    links += [
        {"output": "reg:out_l", "input": "conv_xf_rl:In"},
        {"output": "reg:out_r", "input": "conv_xf_lr:In"},
        {"output": "reg:out_l", "input": "virt:in_l"},
        {"output": "reg:out_r", "input": "virt:in_r"},
        {"output": "conv_xf_lr:Out", "input": "virt:in_1l"},
        {"output": "conv_xf_rl:Out", "input": "virt:in_2r"},
        {"output": "virt:out_l", "input": "limiter:in_l"},
        {"output": "virt:out_r", "input": "limiter:in_r"},
    ]

    graph["nodes"] = nodes
    graph["links"] = links
    conf["context.modules"][0]["args"]["node.description"] = "RedDot-Personalize_User1-GEQ-VIRT"
    conf["context.modules"][0]["args"]["media.name"] = "RedDot-Personalize_User1-GEQ-VIRT"
    return conf


HEADER = """# Generated by build_virtualizer.py (Stage 3, Red Dot port on Maurice)
# Base: RedDot_Personalize_User1_GEQ.conf + SPATIAL VIRTUALIZER stage.
# Virtualizer: 2x2 MIMO crossfeed (RedDot_Virt_Crossfeed.irs) via LSP
#   mixer_x4_stereo, inserted at the reference surround-stack position:
#   conv -> geq -> peq -> dialog -> autogain -> mbc -> reg -> VIRT -> limiter.
# Params from 50B6 XML personalize_user1: svirt=1, boost=48, angles
#   f=6 s=6 h=10 r=10; legacy mode (speaker_virtualizer_mode=0).
# Model: out_L = L + k*F{R}, out_R = R + k*F{L}; F = 0.427ms delay * LP 2kHz;
#   k=0.35. Virtual bed: phys +/-20deg, virt front +/-31, virt surr +/-96.
"""


def main() -> None:
    ir = synth_crossfeed_ir()
    write_ir(ir)
    conf = load_conf(BASE_CONF)
    conf = surgery(conf)
    body = json.dumps(conf, indent=4)
    OUT_CONF.write_text(HEADER + body + "\n")
    print(f"CONF: {OUT_CONF}")
    # quick sanity: node/link counts
    g = conf["context.modules"][0]["args"]["filter.graph"]
    print(f"nodes={len(g['nodes'])} links={len(g['links'])}")


if __name__ == "__main__":
    main()