#!/usr/bin/env python3
"""Build the Stage-0 'personalize' artifacts for the Red Dot port on Maurice.

Laurie's Runtime.xml carries the hand-drawn 20-band GEQ (1/16 dB units) that
the converter's XML does not (personalize_user1 ships graphic-equalizer-bands
= array_20_zero). The converter has no custom-GEQ flag, so we:

  1. Take the generated RedDot_Personalize_User1_Balanced.conf (regenerated
     with --enable autogain --enable dialog to match Laurie's Runtime toggles)
     and insert a `geq` stage — LSP para_equalizer_x32_lr (32 bands, installed
     on Maurice) — carrying Laurie's 20 GEQ bands, wired conv -> geq -> peq.
  2. Take the generated RedDot-Personalize_User1-Balanced.json EE preset and
     add the same 20 bands as `equalizer#2` for GUI A/B.

GEQ band frequencies: the XML's band_20_freq fs_48000 constant.
GEQ gains: Runtime.xml graphic-equalizer-bands / 16.0 (DB_FIXED_POINT_SCALE).
Bell, RLC (BT), slope x1, Q=1.0 (approximation of Red Dot's GEQ width; noted
in the stage-0 notes).

Read-only on the live stack: writes only into out/ dirs.
"""
import json
import re
import sys
from pathlib import Path

OUT = Path("/home/chad/reddot-port/out")
CONF_SRC = OUT / "pipewire-confd-personalize" / "RedDot_Personalize_User1_Balanced.conf"
IRS_SRC = OUT / "pipewire-confd-personalize" / "RedDot_Personalize_User1_Balanced.irs"
CONF_DST = OUT / "pipewire-confd-personalize" / "RedDot_Personalize_User1_GEQ.conf"
EE_SRC = OUT / "ee-presets" / "RedDot-Personalize_User1-Balanced.json"
EE_DST = OUT / "ee-presets" / "RedDot-Personalize_User1-GEQ.json"

# Laurie's Runtime.xml (sha256 764d7324...), personalize/user1:
GEQ_RAW = "55,63,71,60,49,35,22,12,2,-4,-10,-1,8,20,33,41,49,57,65,65"
# band_20_freq fs_48000 from the 50B6 XML <constant> block:
GEQ_FREQS = [47, 141, 234, 328, 469, 656, 844, 1031, 1313, 1688,
             2250, 3000, 3750, 4688, 5813, 7125, 9000, 11250, 13875, 19688]
SCALE = 16.0  # DB_FIXED_POINT_SCALE (converter parse module)

X32_URI = "http://lsp-plug.in/plugins/lv2/para_equalizer_x32_lr"
X32_BANDS = 32
# LSP enum ints (lib/pipewire/plugins.py tables): Bell=1, RLC (BT)=0, x1=0
FT_BELL, FM_RLC_BT, SLOPE_X1 = 1, 0, 0


def db_to_lin(db: float) -> float:
    return 10.0 ** (db / 20.0)


def geq_bands():
    raw = [float(v) for v in GEQ_RAW.split(",")]
    assert len(raw) == len(GEQ_FREQS) == 20, (len(raw), len(GEQ_FREQS))
    return [(f, g / SCALE) for f, g in zip(GEQ_FREQS, raw)]


def build_x32_node():
    control = {"mode": 0, "g_in": 1.0, "g_out": 1.0}
    bands = geq_bands()
    for i in range(X32_BANDS):
        if i < len(bands):
            freq, gain_db = bands[i]
            for side in "lr":
                control[f"ft{side}_{i}"] = FT_BELL
                control[f"fm{side}_{i}"] = FM_RLC_BT
                control[f"s{side}_{i}"] = SLOPE_X1
                control[f"f{side}_{i}"] = float(freq)
                control[f"g{side}_{i}"] = db_to_lin(gain_db)
                control[f"q{side}_{i}"] = 1.0
                control[f"w{side}_{i}"] = 4.0
                control[f"xm{side}_{i}"] = 0
                control[f"xs{side}_{i}"] = 0
        else:
            control[f"ftl_{i}"] = 0
            control[f"ftr_{i}"] = 0
    return {"type": "lv2", "name": "geq", "plugin": X32_URI, "control": control}


def parse_conf(text: str):
    """Normalize spa-json to strict JSON via spa-json-dump (subprocess)."""
    import subprocess
    proc = subprocess.run(["spa-json-dump", "-"], input=text, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"spa-json-dump failed: {proc.stderr}")
    return json.loads(proc.stdout)


def render_conf(doc, header: str) -> str:
    return header + json.dumps(doc, indent=4) + "\n"


def insert_geq_stage(doc):
    graph = doc["context.modules"][0]["args"]["filter.graph"]
    nodes, links = graph["nodes"], graph["links"]
    names = [n["name"] for n in nodes]
    assert "geq" not in names, "geq already present"
    # insert geq node right after conv_r
    idx = names.index("conv_r") + 1
    nodes.insert(idx, build_x32_node())
    # rewire: conv_*:Out -> geq:in_*, geq:out_* -> (whatever conv fed before)
    old_conv_out = [l for l in links if l["output"].startswith("conv_")]
    assert old_conv_out, "no convolver output links found"
    new_links = []
    for l in links:
        if l["output"].startswith("conv_"):
            ch = l["output"].split("_")[1][0]  # conv_l -> l, conv_r -> r
            new_links.append({"output": f"conv_{ch}:Out", "input": f"geq:in_{ch}"})
            new_links.append({"output": f"geq:out_{ch}", "input": l["input"]})
        else:
            new_links.append(l)
    graph["links"] = new_links
    return graph


def main():
    # ---- 1. PipeWire conf ----
    text = CONF_SRC.read_text()
    doc = parse_conf(text)
    doc["context.modules"][0]["args"]["node.description"] = "RedDot-Personalize_User1-GEQ"
    doc["context.modules"][0]["args"]["media.name"] = "RedDot-Personalize_User1-GEQ"
    graph = insert_geq_stage(doc)
    header = (
        "# Generated by build_personalize_geq.py (Stage 0, Red Dot port on Maurice)\n"
        "# Base: RedDot_Personalize_User1_Balanced.conf (reddot_to_pipewire.py\n"
        "#   v2026.11.1-17-gfd1a6c5, --profile personalize_user1 --enable autogain\n"
        "#   --enable dialog) + Laurie's Runtime.xml personalize/user1 20-band GEQ\n"
        "#   (sha256 764d7324ea0cac0b8965025b4f3e18c9659565afbe8cbbce65ab79c6f4d152e6)\n"
        "#   as an LSP para_equalizer_x32_lr stage: conv -> geq -> peq -> dialog ->\n"
        "#   autogain -> mbc -> reg -> limiter.\n"
        "# GEQ: 20 bands, 1/16 dB -> dB, Bell RLC(BT) x1 Q=1.0 (width approximated).\n"
    )
    CONF_DST.write_text(render_conf(doc, header))
    print(f"wrote {CONF_DST}")
    print(f"  nodes: {[n['name'] for n in graph['nodes']]}")
    print(f"  links: {len(graph['links'])}")

    # ---- 2. EasyEffects preset with the same GEQ as equalizer#2 ----
    preset = json.loads(EE_SRC.read_text())
    out = preset["output"]
    assert "equalizer#2" not in out
    bands = geq_bands()
    eq = {
        "bypass": False,
        "input-gain": 0.0,
        "output-gain": 0.0,
        "mode": "IIR",
        "num-bands": 20,
        "split-channels": True,
    }
    for side in ("left", "right"):
        eq[side] = {}
        for i, (freq, gain_db) in enumerate(bands):
            eq[side][f"band{i}"] = {
                "frequency": float(freq),
                "gain": round(gain_db, 4),
                "mode": "RLC (BT)",
                "mute": False,
                "q": 1.0,
                "slope": "x1",
                "solo": False,
                "type": "Bell",
                "width": 4.0,
            }
    out["equalizer#2"] = eq
    order = out["plugins_order"]
    # place the GEQ right after the speaker PEQ (equalizer#0)
    pos = order.index("equalizer#0") + 1
    order.insert(pos, "equalizer#2")
    preset["_generator"] = ("build_personalize_geq.py — RedDot-Personalize_User1-Balanced "
                            "(tuning-to-easyeffects converter v2026.11.1-17-gfd1a6c5) + Laurie "
                            "Runtime.xml personalize/user1 20-band GEQ as equalizer#2")
    EE_DST.write_text(json.dumps(preset, indent=4))
    print(f"wrote {EE_DST}")
    print(f"  plugins_order: {order}")

    # ---- 3. sanity: GEQ table ----
    print("\nGEQ table (freq Hz, raw 1/16dB, dB):")
    for (f, g), raw in zip(bands, GEQ_RAW.split(",")):
        print(f"  {f:>6}  {raw:>4}  {g:+.3f} dB")


if __name__ == "__main__":
    main()