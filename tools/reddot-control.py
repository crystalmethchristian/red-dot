#!/usr/bin/env python3
"""
reddot-control.py — 'Red Dot' GTK4 panel for the Red Dot PipeWire port
(Maurice, ThinkPad T14, smart-filter chain).

Two kinds of changes:
  LIVE   written straight into the running graph via
         pw-cli set-param <effect-node> Props '{"params":["geq:gl_3",1.4,...]}'
         (debounced 220 ms, batched, one call per flush).  No restart, no
         audio drop.  Controls: the 20 GEQ bands (gl_N/gr_N), GEQ bypass
         (unity/curve), virtualizer width (virt:g_out).
  STRUCTURAL  rebuilt through tools/reddot_conf_build.py + installed into
         pipewire.conf.d + PipeWire restarted: chain on/off, profile IR,
         virtualizer mode, synth depth k / boost / speaker angles.
         Apply bakes the current LIVE values into the conf too, so they
         survive the restart.

The effect node is the smart-filter chain's effect_input.* sink-side node,
resolved via pw-dump by link-group (brand-independent); live values are read
back from the
graph on startup (fallback: state.json -> installed conf -> Laurie's
curve).  Runtime IRs live in ~/.local/share/red-dot/irs so the installed
conf survives repo moves and config cleanups.

State persists to ~/.config/red-dot/state.json.
Launch: python3 reddot-control.py   (no args)
"""
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, GLib, Gdk  # noqa: E402

HOME = Path.home()
XDG_DATA = Path(os.environ.get("XDG_DATA_HOME", HOME / ".local" / "share"))
ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
BUILDER = TOOLS / "reddot_conf_build.py"
IRS_DIR = ROOT / "out" / "irs"          # source IRs (repo assets)
IR_DIR = XDG_DATA / "red-dot" / "irs"   # runtime IRs (conf references these)
CONF_D = HOME / ".config" / "pipewire" / "pipewire.conf.d"
BACKUPS = XDG_DATA / "red-dot" / "backups"
LEGACY_BACKUPS = ROOT / "backups"       # pre-XDG backup confs (rollback reads both)
STATE_DIR = HOME / ".config" / "red-dot"
LEGACY_STATE_FILE = HOME / ".config" / "reddot-control" / "state.json"
STATE_FILE = STATE_DIR / "state.json"
STAGING = STATE_DIR / "staging"
SINK_NODE = "alsa_output.pci-0000_04_00.6.HiFi__Speaker__sink"
SINK_RE = re.compile(r"^alsa_output\..*__sink$")

GEQ_BANDS = 20
GEQ_FREQS = [47, 141, 234, 328, 469, 656, 844, 1031, 1313, 1688,
             2250, 3000, 3750, 4688, 5813, 7125, 9000, 11250, 13875, 19688]
K_SCALE = 0.7  # k = 0.7 * boost/96 (Stage-3 mapping; 48 -> 0.35)
DEBOUNCE_MS = 220

# Default speaker-safe spatial/Dolby curve (dB) — rolls off sub-bass that
# causes excursion distortion on ThinkPad laptop speakers while keeping
# warm upper-bass and airy highs.
LAURIE = [-6.00, -2.50, 0.50, 1.20, 1.50, 1.20, 0.80, 0.50, 0.00, -0.25,
          -0.63, -0.06, 0.50, 1.25, 2.06, 2.56, 3.06, 3.30, 3.50, 3.50]

VIRT_LABELS = [("off", "Off"), ("mimo", "MIMO (measured)"), ("synth", "Synth (crossfeed)")]

GOLD = "#e6b23c"

CSS = f"""
/* ---------------- Red Dot dark theme ---------------- */
window.win, .win {{ background-color: #131316; }}
label {{ color: #c6c6d0; }}

.brand  {{ color: {GOLD}; font-size: 22px; font-weight: 800; letter-spacing: 8px; }}
.nub    {{ color: #e2231a; font-size: 13px;
           text-shadow: 0 0 7px rgba(226, 35, 26, 0.55); }}
.sub    {{ color: #62626e; font-size: 9px;  font-weight: 600; letter-spacing: 3px; }}
.ctitle {{ color: #8f8f9e; font-size: 10px; font-weight: 700; letter-spacing: 2.5px; }}
.dim    {{ color: #74747f; font-size: 10px; }}
.val    {{ color: #b9b9c6; font-size: 8px;  font-weight: 600; }}
.freg   {{ color: #5f5f6a; font-size: 8px; }}
.badge  {{ font-size: 9px; font-weight: 700; letter-spacing: 1.5px; }}
.badge.live {{ color: #5ec26e; }}
.badge.warn {{ color: {GOLD}; }}
.status {{ color: #7c7c88; font-size: 10px; }}

.card {{
  background-color: #1b1b22;
  border: 1px solid #26262f;
  border-radius: 14px;
  padding: 12px 14px;
}}

/* ---- scales ---- */
scale trough {{ background-color: #2a2a34; border-radius: 999px; border: none; }}
scale highlight {{ background-color: #7a6220; border-radius: 999px; }}
scale slider {{
  background-color: {GOLD}; border: none; border-radius: 999px;
}}
scale.veq trough {{ min-width: 7px;  min-height: 150px; }}
scale.veq slider {{ min-width: 20px; min-height: 20px; }}
scale.hsl trough {{ min-height: 6px; }}
scale.hsl slider {{ min-width: 20px; min-height: 20px; }}

/* ---- buttons ---- */
button {{
  background-color: #23232c; color: #c9c9d4;
  border: 1px solid #30303b; border-radius: 9px; padding: 5px 14px;
}}
button:hover  {{ background-color: #2a2a35; }}
button:active {{ background-color: #1f1f28; }}
button.suggested-action {{
  background-color: {GOLD}; color: #17171b;
  border-color: {GOLD}; font-weight: 700;
  background-image: none; box-shadow: none;
}}
button.suggested-action:hover {{ background-color: #f2c14e; }}
button.suggested-action label, button.seg:checked label {{ color: #17171b; }}
button.seg {{
  background-color: #1e1e27; color: #9a9aa8; font-size: 11px;
  padding: 4px 13px; border-radius: 8px;
}}
button.seg:checked, button.seg:checked:hover {{
  background-color: {GOLD}; color: #17171b; font-weight: 700;
  border-color: {GOLD}; background-image: none; box-shadow: none;
}}

/* ---- dropdown ---- */
dropdown button {{
  background-color: #23232c; color: #d5d5df;
  border: 1px solid #30303b; border-radius: 9px; min-height: 28px;
}}
dropdown button:hover {{ background-color: #2a2a35; }}
popover {{ background-color: #20202a; border: 1px solid #30303b; }}
popover button {{ background: none; border: none; color: #c9c9d4; }}
popover button:hover {{ background-color: #2c2c38; }}

/* ---- checkbutton / switch ---- */
checkbutton {{ color: #b9b9c6; font-size: 11px; }}
checkbutton check {{
  background-color: #2a2a34; border: 1px solid #3a3a47;
  border-radius: 6px; min-width: 15px; min-height: 15px;
}}
checkbutton:checked check {{ background-color: {GOLD}; border-color: {GOLD}; }}
switch {{
  background-color: #2a2a34; border: 1px solid #3a3a47;
  border-radius: 999px; min-width: 44px; min-height: 24px;
}}
switch:checked {{ background-color: {GOLD}; border-color: {GOLD}; }}
switch > slider {{
  background-color: #8b8b98; border-radius: 999px;
  min-width: 18px; min-height: 18px;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.5);
}}
switch:checked > slider {{ background-color: #17171b; }}
"""


# ---------------------------------------------------------------- helpers

def freq_short(f: int) -> str:
    return str(f) if f < 1000 else f"{f / 1000:.1f}k"


def db_to_lin(db: float) -> float:
    return 10.0 ** (db / 20.0)


def lin_to_db(lin: float) -> float:
    return 20.0 * math.log10(lin) if lin > 0.0005 else -66.0


def load_conf_json(path: Path):
    text = Path(path).read_text()
    m = re.search(r"^\{", text, re.M)
    return json.loads(text[m.start():])


def _is_chain_conf(p):
    """True if a conf is a smart-filter chain conf (brand-independent)."""
    try:
        return "smart_filter" in p.read_text(errors="ignore")
    except OSError:
        return False


def reddot_confs():
    """Installed chain confs: content-matched, so legacy-era confs are seen
    without naming them."""
    return [p for p in sorted(CONF_D.glob("*.conf")) if _is_chain_conf(p)]


def list_profiles():
    """27 profile names 'Profile-Variant' from out/irs filenames."""
    out = []
    for p in sorted(IRS_DIR.glob("RedDot-*.irs")):
        m = re.match(r"RedDot-(.+)-([0-9a-f]{8})\.irs$", p.name)
        if m:
            out.append(m.group(1))
    return out


def conf_band_gains_db():
    """gl_0..gl_19 from the installed conf (newest first, any readable one),
    else the base GEQ conf, else Laurie's curve."""
    srcs = list(reversed(reddot_confs()))
    srcs.append(ROOT / "out" / "pipewire-confd-personalize"
                / "RedDot_Personalize_User1_GEQ.conf")
    for src in srcs:
        try:
            doc = load_conf_json(src)
            geq = next(n for n in doc["context.modules"][0]["args"]["filter.graph"]["nodes"]
                       if n["name"] == "geq")
            return [lin_to_db(geq["control"][f"gl_{i}"]) for i in range(GEQ_BANDS)]
        except Exception:
            continue
    return list(LAURIE)


def live_virt_mode():
    """Detect the installed conf's virt variant from its node names."""
    confs = reddot_confs()
    if not confs:
        return "off"
    try:
        names = [n["name"] for n in
                 load_conf_json(confs[-1])["context.modules"][0]["args"]["filter.graph"]["nodes"]]
    except Exception:
        return "off"
    if "conv_ll" in names:
        return "mimo"
    if "conv_xf_lr" in names:
        return "synth"
    return "off"


def resolve_sink_id():
    """Default-sink id: the preferred name, else any non-monitor alsa_output
    sink (Speaker preferred over Headphones).  Portable across machines."""
    try:
        out = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=15).stdout
        objs = json.loads(out)
    except Exception:
        return None
    fb = []
    for o in objs:
        if o.get("type") != "PipeWire:Interface:Node":
            continue
        p = o.get("info", {}).get("props", {})
        if p.get("media.class") != "Audio/Sink":
            continue
        name = p.get("node.name", "")
        if name == SINK_NODE:
            return o["id"]
        if SINK_RE.match(name) and "Monitor" not in name and "HDMI" not in name:
            fb.append((0 if "Speaker" in name else 1, name, o["id"]))
    if fb:
        fb.sort()
        return fb[0][2]
    return None


def resolve_effect_node():
    """Node id of the smart-filter chain's effect_input.* sink-side node that
    hosts the graph (matched by link-group, brand-independent)."""
    try:
        out = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=15).stdout
        for o in json.loads(out):
            if o.get("type") == "PipeWire:Interface:Node":
                props = o.get("info", {}).get("props", {})
                n = props.get("node.name", "")
                if n.startswith("effect_input.") and \
                        props.get("node.link-group", "").endswith("_smart_filter"):
                    return o["id"]
    except Exception:
        pass
    return None


def _enum_params_once(node_id):
    """One `pw-cli enum-params <node> 2` pass (the Props param) -> {name: float}."""
    try:
        out = subprocess.run(["pw-cli", "enum-params", str(node_id), "2"],
                             capture_output=True, text=True, timeout=25).stdout
    except Exception:
        return {}
    vals, name = {}, None
    for line in out.splitlines():
        line = line.strip()
        m = re.match(r'String "([^"]+)"', line)
        if m:
            name = m.group(1)
            continue
        m = re.match(r"Float ([0-9.eE+-]+)", line)
        if m and name is not None:
            try:
                vals[name] = float(m.group(1))
            except ValueError:
                pass
            name = None
    return vals


def live_control_values(node_id):
    """Parse the Props param with a retry: seconds after a restart the
    filter-chain graph is still being built and Params can be partial
    (missing geq/virt keys, g_out reading 0 mid-construction), which would
    otherwise paint the sliders from the fallback curve."""
    if node_id is None:
        return {}
    vals = _enum_params_once(node_id)
    tries = 0
    while tries < 4 and (
        not any(k.startswith("geq:") for k in vals)
        or vals.get("virt:g_out") == 0.0
    ):
        tries += 1
        time.sleep(0.7)
        vals = _enum_params_once(node_id)
    return vals


def set_control_pairs(pairs, node_id):
    """One pw-cli set-param call. Returns (rc, stderr)."""
    js = json.dumps({"params": pairs})
    try:
        r = subprocess.run(["pw-cli", "set-param", str(node_id), "Props", js],
                           capture_output=True, text=True, timeout=15)
    except FileNotFoundError:
        return 127, "pw-cli not found in PATH"
    except Exception as e:
        return 127, str(e)
    return r.returncode, r.stderr


def restart_pipewire():
    subprocess.run(["systemctl", "--user", "restart", "pipewire", "pipewire-pulse"],
                   capture_output=True, text=True)
    time.sleep(4)


def set_default_sink():
    sid = resolve_sink_id()
    if sid is None:
        return None
    subprocess.run(["wpctl", "set-default", str(sid)], capture_output=True, text=True)
    return sid


def effect_input_count():
    try:
        out = subprocess.run(["pw-cli", "ls", "Node"], capture_output=True, text=True).stdout
        return out.count("effect_input")
    except Exception:
        return -1


def backup_installed():
    """Move any chain confs in conf.d to <backups>/confd-<stamp>. Returns dir|None."""
    old = reddot_confs()
    if not old:
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    bk = BACKUPS / f"confd-{stamp}"
    bk.mkdir(parents=True, exist_ok=True)
    for f in old:
        shutil.move(str(f), str(bk / f.name))
    return bk


def install_conf(conf_path: Path):
    """reddot-virt.sh flow: backup -> copy -> restart -> set-default -> verify."""
    CONF_D.mkdir(parents=True, exist_ok=True)
    bk = backup_installed()
    shutil.copy2(str(conf_path), str(CONF_D / conf_path.name))
    restart_pipewire()
    sid = set_default_sink()
    n = effect_input_count()
    return bk, sid, n


def remove_chain():
    """Chain OFF: back up + remove chain confs, restart, set-default."""
    bk = backup_installed()
    restart_pipewire()
    sid = set_default_sink()
    return bk, sid


def latest_backup_conf():
    """Newest confd-*/ dir (XDG or legacy) containing a chain conf."""
    dirs = sorted(set(BACKUPS.glob("confd-*")) | set(LEGACY_BACKUPS.glob("confd-*")),
                  key=lambda p: p.name)
    for d in reversed(dirs):
        confs = [p for p in sorted(d.glob("*.conf")) if _is_chain_conf(p)]
        if confs:
            return d, confs
    return None, None


# ---------------------------------------------------------------- window

class RedDotControl(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Red Dot")
        self.set_default_size(800, 880)
        self.add_css_class("win")

        provider = Gtk.CssProvider.new()
        provider.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        self.k_dirty = False
        self.applying = False
        self._closing = False
        self._syncing = False
        self._pending_geq = {}
        self._vl_dirty = False
        self._debounce_id = None
        self._applied = None

        state = self.load_state()
        profiles = list_profiles()
        if not profiles:
            profiles = ["Personalize_User1-Balanced"]

        # live graph state
        self._node = resolve_effect_node()
        self._live = live_control_values(self._node)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_margin_top(14); root.set_margin_bottom = 12
        root.set_margin_start(16); root.set_margin_end(16)
        self.set_child(root)

        # ---------------- header ----------------
        hdr = Gtk.Box(spacing=12)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        brow = Gtk.Box(spacing=9)
        nub = Gtk.Label(label="●")
        nub.add_css_class("nub"); nub.set_valign(Gtk.Align.CENTER)
        brand = Gtk.Label(label="RED DOT", xalign=0.0)
        brand.add_css_class("brand")
        brow.append(nub); brow.append(brand)
        sub = Gtk.Label(label="PIPEWIRE SMART-FILTER CONTROL", xalign=0.0)
        sub.add_css_class("sub")
        left.append(brow); left.append(sub)
        hdr.append(left)
        hdr.append(Gtk.Box(hexpand=True))
        chain_lbl = Gtk.Label(label="CHAIN")
        chain_lbl.add_css_class("dim")
        hdr.append(chain_lbl)
        self.chain_on = Gtk.Switch()
        self.chain_on.set_active(state.get("chain_on", True))
        self.chain_on.set_valign(Gtk.Align.CENTER)
        self.chain_on.connect("notify::active", lambda *a: self._check_dirty())
        hdr.append(self.chain_on)
        root.append(hdr)

        # ---------------- source card: profile + virt mode ----------------
        src = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        src.add_css_class("card")
        srow = Gtk.Box(spacing=10)
        plbl = Gtk.Label(label="PROFILE", xalign=0.0)
        plbl.add_css_class("ctitle")
        srow.append(plbl)
        self.profile = Gtk.StringList.new(profiles)
        self.profile_dd = Gtk.DropDown.new(self.profile, None)
        self.profile_dd.set_hexpand(True)
        cur = state.get("profile", "Personalize_User1-Balanced")
        if cur in profiles:
            self.profile_dd.set_selected(profiles.index(cur))
        self.profile_dd.connect("notify::selected", lambda *a: self._check_dirty())
        srow.append(self.profile_dd)
        src.append(srow)
        vrow = Gtk.Box(spacing=10)
        vlbl = Gtk.Label(label="VIRTUALIZER", xalign=0.0)
        vlbl.add_css_class("ctitle")
        vrow.append(vlbl)
        seg = Gtk.Box(spacing=6)
        self._virt_btns = []
        want = state.get("virt", live_virt_mode())
        self._cur_virt = want if any(v == want for v, _ in VIRT_LABELS) else "off"
        for value, label in VIRT_LABELS:
            b = Gtk.ToggleButton(label=label)
            b.add_css_class("seg")
            b.virt_value = value
            b.connect("toggled", self.on_virt_toggled)
            seg.append(b)
            self._virt_btns.append(b)
            if value == want:
                b.set_active(True)
        vrow.append(seg)
        src.append(vrow)
        root.append(src)

        # ---------------- geometry card (synth only) ----------------
        geo = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        geo.add_css_class("card")
        glbl = Gtk.Label(label="SPEAKER GEOMETRY", xalign=0.0)
        glbl.add_css_class("ctitle")
        geo.append(glbl)
        grid = Gtk.Grid(row_spacing=4, column_spacing=14)
        geo.append(grid)

        def add_slider(r, label, lo, hi, step, val, digits=2, col=0):
            lab = Gtk.Label(label=label, xalign=0.0)
            lab.set_size_request(128, -1)
            grid.attach(lab, col * 2, r, 1, 1)
            sc = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, step)
            sc.set_draw_value(True)
            sc.set_digits(digits)
            sc.set_hexpand(True)
            sc.set_value(val)
            sc.add_css_class("hsl")
            grid.attach(sc, col * 2 + 1, r, 1, 1)
            return sc

        r = 0
        self.scale_k = add_slider(r, "Depth k", 0.0, 0.6, 0.01,
                                  state.get("k", 0.35), col=0); r += 1
        self.scale_k.connect("value-changed", self.on_k_changed)
        self.scale_boost = add_slider(0, "Surround boost", 0, 96, 1,
                                      state.get("boost", 48), digits=0, col=1)
        self.scale_boost.connect("value-changed", self.on_boost_changed)
        ang = state.get("angles", [6, 6, 10, 10])
        self.scale_front = add_slider(r, "Front angle", 0, 45, 1, ang[0], 0, col=0); r += 1
        self.scale_surround = add_slider(r, "Surround angle", 0, 45, 1, ang[1], 0, col=1)
        self.scale_height = add_slider(r, "Height angle", 0, 45, 1, ang[2], 0, col=0); r += 1
        self.scale_rear = add_slider(r, "Rear angle", 0, 45, 1, ang[3], 0, col=1)
        for s in (self.scale_front, self.scale_surround, self.scale_height,
                  self.scale_rear):
            s.connect("value-changed", lambda *a: self._check_dirty())
        self.geo_note = Gtk.Label(xalign=0.0)
        self.geo_note.add_css_class("dim")
        self.geo_note.set_wrap(True)
        geo.append(self.geo_note)
        root.append(geo)

        # ---------------- equalizer card ----------------
        eq = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        eq.add_css_class("card")
        ehdr = Gtk.Box(spacing=8)
        etitle = Gtk.Label(label="EQUALIZER · 20-BAND", xalign=0.0)
        etitle.add_css_class("ctitle")
        ehdr.append(etitle)
        lb = Gtk.Label(label="● LIVE")
        lb.add_css_class("badge"); lb.add_css_class("live")
        ehdr.append(lb)
        ehdr.append(Gtk.Box(hexpand=True))
        self.geq_bypass = Gtk.CheckButton(label="Bypass")
        self.geq_bypass.set_active(state.get("geq_bypass", False))
        self.geq_bypass.connect("toggled", self.on_bypass)
        ehdr.append(self.geq_bypass)
        self.btn_reset = Gtk.Button(label="Reset curve")
        self.btn_reset.connect("clicked", self.on_reset)
        ehdr.append(self.btn_reset)
        eq.append(ehdr)

        gains = state.get("band_gains") or conf_band_gains_db()
        self.band_scales, self.band_labels = [], []
        row = Gtk.Box(spacing=5)
        for i in range(GEQ_BANDS):
            colb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            colb.set_size_request(30, -1)
            vl = Gtk.Label(label="+0.0")
            vl.add_css_class("val")
            colb.append(vl)
            sc = Gtk.Scale.new_with_range(Gtk.Orientation.VERTICAL, -15, 15, 0.1)
            sc.set_draw_value(False)
            sc.set_inverted(True)          # up = +dB
            sc.set_size_request(-1, 150)
            sc.set_halign(Gtk.Align.CENTER)
            sc.add_css_class("veq")
            v = gains[i] if i < len(gains) else 0.0
            live = self._live.get(f"geq:gl_{i}")
            if live is not None and live > 0.0005:
                v = round(lin_to_db(live), 2)   # the graph is the truth
            sc.set_value(round(v, 2))
            sc.connect("value-changed", self.on_band_changed, i)
            colb.append(sc)
            fl = Gtk.Label(label=freq_short(GEQ_FREQS[i]))
            fl.add_css_class("freg")
            colb.append(fl)
            row.append(colb)
            self.band_scales.append(sc)
            self.band_labels.append(vl)
        eq.append(row)
        root.append(eq)

        # ---------------- virtualizer width card ----------------
        vc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        vc.add_css_class("card")
        vhdr = Gtk.Box(spacing=8)
        vtitle = Gtk.Label(label="VIRTUALIZER WIDTH", xalign=0.0)
        vtitle.add_css_class("ctitle")
        vhdr.append(vtitle)
        lb2 = Gtk.Label(label="● LIVE")
        lb2.add_css_class("badge"); lb2.add_css_class("live")
        vhdr.append(lb2)
        vc.append(vhdr)
        vrow2 = Gtk.Box(spacing=10)
        self.scale_virt = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.5, 0.01)
        self.scale_virt.set_draw_value(False)
        self.scale_virt.set_hexpand(True)
        self.scale_virt.add_css_class("hsl")
        lv = self._live.get("virt:g_out")
        if lv is None or lv <= 0.0005:
            lv = state.get("virt_level", 1.0)
        if lv is None or float(lv) <= 0.0005:
            lv = 1.0
        self.scale_virt.set_value(round(float(lv), 3))
        self.scale_virt.connect("value-changed", self.on_virt_level)
        vrow2.append(self.scale_virt)
        self.virt_val_lbl = Gtk.Label(label=f"{self.scale_virt.get_value():.2f}")
        self.virt_val_lbl.add_css_class("val")
        self.virt_val_lbl.set_size_request(34, -1)
        vrow2.append(self.virt_val_lbl)
        vc.append(vrow2)
        root.append(vc)

        # ---------------- footer ----------------
        btns = Gtk.Box(spacing=8)
        self.btn_apply = Gtk.Button(label="Apply")
        self.btn_apply.add_css_class("suggested-action")
        self.btn_apply.connect("clicked", self.on_apply)
        btns.append(self.btn_apply)
        self.btn_rollback = Gtk.Button(label="Rollback")
        self.btn_rollback.connect("clicked", self.on_rollback)
        btns.append(self.btn_rollback)
        btns.append(Gtk.Box(hexpand=True))
        self.dirty_lbl = Gtk.Label(label="● APPLY NEEDED — structural change")
        self.dirty_lbl.add_css_class("badge"); self.dirty_lbl.add_css_class("warn")
        self.dirty_lbl.set_visible(False)
        btns.append(self.dirty_lbl)
        root.append(btns)

        self.status = Gtk.Label(label="Ready.", xalign=0.0)
        self.status.add_css_class("status")
        self.status.set_wrap(True)
        self.status.set_selectable(True)
        root.append(self.status)

        self._update_band_labels()
        self.on_virt_toggled(None)   # sensitivity + geometry note
        self._applied = self._struct_snapshot()
        self._check_dirty()
        n_live = len(self._live)
        node_s = f"node {self._node}" if self._node else "no chain running"
        self.set_status(f"Ready · {node_s} · {n_live} live params · "
                        f"virt={self._cur_virt} · "
                        f"profile={self.profile.get_string(self.profile_dd.get_selected())}")

        self.connect("close-request", self.on_close_request)
        if self.chain_on.get_active():
            n_chains = effect_input_count()
            if n_chains != 1:
                GLib.idle_add(self._auto_enable_on_open)

    def _auto_enable_on_open(self):
        if self.chain_on.get_active() and not self.applying and not self._closing:
            self.on_apply(None)
        return False

    def on_close_request(self, _win):
        if self._closing:
            return False
        self._closing = True
        if self._debounce_id:
            GLib.source_remove(self._debounce_id)
            self._debounce_id = None
        self.save_state()
        if reddot_confs() or effect_input_count() > 0:
            self.set_visible(False)
            def _cleanup():
                try:
                    remove_chain()
                finally:
                    GLib.idle_add(self.get_application().quit)
            threading.Thread(target=_cleanup, daemon=True).start()
            return True
        return False

    # -- state --
    def load_state(self):
        for f in (STATE_FILE, LEGACY_STATE_FILE):
            try:
                return json.loads(f.read_text())
            except Exception:
                continue
        return {}

    def save_state(self):
        st = {
            "chain_on": self.chain_on.get_active(),
            "profile": self.profile.get_string(self.profile_dd.get_selected()),
            "virt": self.current_virt(),
            "k": round(self.scale_k.get_value(), 3),
            "boost": round(self.scale_boost.get_value(), 1),
            "angles": [round(s.get_value(), 1) for s in
                       (self.scale_front, self.scale_surround,
                        self.scale_height, self.scale_rear)],
            "geq_bypass": self.geq_bypass.get_active(),
            "virt_level": round(self.scale_virt.get_value(), 3),
            "band_gains": [round(s.get_value(), 2) for s in self.band_scales],
        }
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(json.dumps(st, indent=2))
        except Exception as e:
            self.set_status(f"state save failed: {e}")

    def current_virt(self):
        return self._cur_virt

    def set_status(self, text):
        self.status.set_label(text)

    def _status(self, text):
        """Thread-safe status set (worker threads)."""
        GLib.idle_add(self.set_status, text)

    # -- live writes --
    def _schedule(self):
        if self._debounce_id:
            GLib.source_remove(self._debounce_id)
        self._debounce_id = GLib.timeout_add(DEBOUNCE_MS, self._flush)

    def _flush(self):
        self._debounce_id = None
        pairs, what = [], []
        n_geq = len(self._pending_geq)
        if n_geq:
            for i in sorted(self._pending_geq):
                lin = round(db_to_lin(self._pending_geq.pop(i)), 6)
                pairs += [f"geq:gl_{i}", lin, f"geq:gr_{i}", lin]
            what.append(f"GEQ {n_geq} band(s)")
        if self._vl_dirty:
            self._vl_dirty = False
            pairs += ["virt:g_out", round(self.scale_virt.get_value(), 4)]
            what.append("width")
        if not pairs:
            return False
        msg = " · ".join(what)
        threading.Thread(target=self._write_pairs, args=(pairs, msg),
                         daemon=True).start()
        return False

    def _write_pairs(self, pairs, what):
        node = self._node
        if node is None:
            node = self._node = resolve_effect_node()
        if node is None:
            GLib.idle_add(self.set_status,
                          "live write skipped — no Red Dot chain node (chain off?)")
            return
        rc, err = set_control_pairs(pairs, node)
        if rc != 0:
            node = self._node = resolve_effect_node()   # graph restarted?
            if node is None:
                GLib.idle_add(self.set_status, "live write failed — chain node gone")
                return
            rc, err = set_control_pairs(pairs, node)
            if rc != 0:
                GLib.idle_add(self.set_status,
                              f"live write failed: {err.strip()[:140]}")
                return
        GLib.idle_add(self.set_status,
                      f"live ✓ {what} · {len(pairs) // 2} param(s) · node {node}")

    def on_band_changed(self, sc, i):
        if self._syncing:
            return
        self.band_labels[i].set_text(f"{sc.get_value():+.1f}")
        self._pending_geq[i] = sc.get_value()
        self._schedule()

    def on_virt_level(self, sc):
        if self._syncing:
            return
        self.virt_val_lbl.set_text(f"{sc.get_value():.2f}")
        self._vl_dirty = True
        self._schedule()

    def on_bypass(self, _w):
        if self._syncing:
            return
        # cancel any pending debounced band writes so bypass/restore can't
        # interleave with them
        if self._debounce_id:
            GLib.source_remove(self._debounce_id)
            self._debounce_id = None
        self._pending_geq = {}
        pairs = []
        if self.geq_bypass.get_active():
            for i in range(GEQ_BANDS):
                pairs += [f"geq:gl_{i}", 1.0, f"geq:gr_{i}", 1.0]
            what = "GEQ bypass → unity (live)"
        else:
            for i in range(GEQ_BANDS):
                lin = round(db_to_lin(self.band_scales[i].get_value()), 6)
                pairs += [f"geq:gl_{i}", lin, f"geq:gr_{i}", lin]
            what = "GEQ curve restored (live)"
        threading.Thread(target=self._write_pairs, args=(pairs, what),
                         daemon=True).start()

    def on_reset(self, _b):
        if self.geq_bypass.get_active():
            # Bypass lit + reset = curve written under a flat graph with the
            # badge still on. Drop the bypass first; the pending write below
            # restores the curve live.
            self._syncing = True
            self.geq_bypass.set_active(False)
            self._syncing = False
        self._syncing = True
        for i, s in enumerate(self.band_scales):
            s.set_value(LAURIE[i])
        self._syncing = False
        self._update_band_labels()
        self._pending_geq = {i: LAURIE[i] for i in range(GEQ_BANDS)}
        self._schedule()

    def _update_band_labels(self):
        for i, s in enumerate(self.band_scales):
            self.band_labels[i].set_text(f"{s.get_value():+.1f}")

    # -- structural dirty tracking --
    def _struct_snapshot(self):
        return (self.chain_on.get_active(),
                self.profile.get_string(self.profile_dd.get_selected()),
                self._cur_virt,
                round(self.scale_k.get_value(), 3),
                round(self.scale_boost.get_value(), 1),
                tuple(round(s.get_value(), 1) for s in
                      (self.scale_front, self.scale_surround,
                       self.scale_height, self.scale_rear)))

    def _check_dirty(self):
        if self._syncing or getattr(self, "_applied", None) is None:
            return
        self.dirty_lbl.set_visible(self._struct_snapshot() != self._applied)

    # -- widget callbacks --
    def on_virt_toggled(self, btn):
        if btn is not None:
            if btn.get_active():
                self._syncing = True
                for b in self._virt_btns:
                    if b is not btn:
                        b.set_active(False)
                self._syncing = False
                self._cur_virt = btn.virt_value
            elif not any(b.get_active() for b in self._virt_btns):
                self._syncing = True      # user unchecked the active one: snap back
                btn.set_active(True)
                self._syncing = False
        if not hasattr(self, "scale_k"):
            return  # fired during __init__ before sliders exist
        self.scale_k.set_sensitive(self._cur_virt == "synth")
        self.scale_virt.set_sensitive(self._cur_virt != "off")
        if self._cur_virt == "synth":
            self.geo_note.set_label("Feeds the synthetic crossfeed IR "
                                    "(k from depth/boost, tau from surround angle). "
                                    "Structural — baked on Apply.")
        elif self._cur_virt == "mimo":
            self.geo_note.set_label("MIMO uses the measured IR — depth, boost and "
                                    "angles are inert here; they only matter in Synth mode.")
        else:
            self.geo_note.set_label("Virtualizer off — GEQ chain only. "
                                    "Depth, boost and angles are inert.")
        self._check_dirty()

    def on_k_changed(self, _sc):
        self.k_dirty = True
        self._check_dirty()

    def on_boost_changed(self, _sc):
        if not self.k_dirty:
            self.scale_k.set_value(K_SCALE * self.scale_boost.get_value() / 96.0)
        self._check_dirty()

    # -- apply / rollback --
    def on_apply(self, _btn):
        if self.applying:
            return
        self.applying = True
        self.btn_apply.set_sensitive(False)
        self.btn_rollback.set_sensitive(False)
        t = threading.Thread(target=self._apply_worker, daemon=True)
        t.start()

    def _apply_worker(self):
        try:
            virt = self._cur_virt
            if not self.chain_on.get_active():
                self._status("Chain OFF: removing chain conf, restarting PipeWire...")
                bk, sid = remove_chain()
                msg = "Chain OFF. "
                if bk:
                    msg += f"backed up -> {bk.name}. "
                msg += f"sink {sid}, chains={effect_input_count()} (expect 0)"
                self._done(msg)
                return

            self._status("Building conf...")
            self._last_geq_on = not self.geq_bypass.get_active()
            IR_DIR.mkdir(parents=True, exist_ok=True)
            prof = self.profile.get_string(self.profile_dd.get_selected())
            conf_name = "RedDot_" + prof.replace("-", "_")
            suffix = {"off": "", "synth": "_VIRT", "mimo": "_MIMO"}[virt]
            out_conf = STAGING / f"{conf_name}{suffix}.conf"
            cmd = [sys.executable, str(BUILDER),
                   "--profile", prof, "--virt", virt,
                   "--boost", str(self.scale_boost.get_value()),
                   "--angles", ",".join(str(s.get_value()) for s in
                                        (self.scale_front, self.scale_surround,
                                         self.scale_height, self.scale_rear)),
                   "--geq", "off" if self.geq_bypass.get_active() else "on",
                   "--band-gains", ",".join(f"{s.get_value():.3f}" for s in self.band_scales),
                   "--virt-gain", f"{self.scale_virt.get_value():.3f}",
                   "--out", str(out_conf), "--ir-dir", str(IR_DIR)]
            if virt == "synth":
                cmd += ["--k", str(self.scale_k.get_value())]
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0:
                self._done(f"BUILD FAILED:\n{r.stderr.strip()}", ok=False)
                return

            self._status("Installing + restarting PipeWire (~5 s)...")
            bk, sid, n = install_conf(out_conf)
            msg = f"Applied {out_conf.name} (virt={virt}). "
            if bk:
                msg += f"backup -> {bk.name}. "
            msg += f"sink {sid}, chains={n} (expect 1)"
            self._done(msg, ok=(n == 1))
        except Exception as e:
            self._done(f"APPLY ERROR: {e}", ok=False)

    def _after_restart(self):
        """Re-resolve the graph node and refresh sliders from live values."""
        self._node = resolve_effect_node()
        self._live = live_control_values(self._node)
        self._syncing = True
        # a bypassed Apply bakes unity gains into the conf; the flat graph
        # must not wipe the user's curve (or the saved state) on restart
        if getattr(self, "_last_geq_on", True):
            for i, s in enumerate(self.band_scales):
                v = self._live.get(f"geq:gl_{i}")
                if v is not None and v > 0.0005:
                    s.set_value(round(lin_to_db(v), 2))
        lv = self._live.get("virt:g_out")
        if lv is not None and lv > 0.0005:
            self.scale_virt.set_value(round(lv, 3))
        self._syncing = False
        self._update_band_labels()
        self.virt_val_lbl.set_text(f"{self.scale_virt.get_value():.2f}")
        self._applied = self._struct_snapshot()
        self._check_dirty()

    def _done(self, msg, ok=True):
        GLib.idle_add(self._finish, msg, ok)

    def _finish(self, msg, ok=True):
        self.set_status(("✓ " if ok else "✗ ") + msg)
        self._after_restart()
        self.save_state()
        self.applying = False
        self.btn_apply.set_sensitive(True)
        self.btn_rollback.set_sensitive(True)
        return False

    def on_rollback(self, _btn):
        if self.applying:
            return
        self.applying = True
        self.btn_apply.set_sensitive(False)
        self.btn_rollback.set_sensitive(False)
        threading.Thread(target=self._rollback_worker, daemon=True).start()

    def _rollback_worker(self):
        try:
            d, confs = latest_backup_conf()
            if not d:
                self._done("Rollback: no backup confs found.")
                return
            src = confs[0]
            CONF_D.mkdir(parents=True, exist_ok=True)
            backup_installed()
            shutil.copy2(str(src), str(CONF_D / src.name))
            self._status(f"Rolling back to {src.name}, restarting...")
            restart_pipewire()
            sid = set_default_sink()
            n = effect_input_count()
            self._done(f"Rolled back to {src.name} (from {d.name}). "
                       f"sink {sid}, chains={n}")
        except Exception as e:
            self._done(f"ROLLBACK ERROR: {e}", ok=False)


def main():
    GLib.set_prgname("red-dot")
    GLib.set_application_name("Red Dot")

    class RedDotApp(Gtk.Application):
        def __init__(self):
            super().__init__(application_id="org.reddot.control")

        def do_activate(self):
            win = self.get_active_window()
            if win is None:
                win = RedDotControl(self)
            win.present()

    sys.exit(RedDotApp().run(sys.argv))


if __name__ == "__main__":
    main()