#!/usr/bin/env bash
# ============================================================================
# reddot-enable.sh — Red Dot smart-filter activation on MAURICE (stage 0.5 flow)
#
# ONE chain: Personalize_User1 (Laurie's 50B6 tuning) + her hand-drawn 20-band
# GEQ, attached as a WirePlumber SMART FILTER on the internal speaker sink:
#
#   stream -> conv -> 20-band GEQ -> PEQ -> dialog -> autogain -> mbc ->
#            regulator -> volmax/limiter -> alsa_output...Speaker__sink
#
# Apps keep playing to the NORMAL speaker sink (the default); WirePlumber's
# linking scripts insert the chain automatically. No per-app targeting.
#
# WHAT IT DOES (all user-level, no sudo):
#   1. Copies RedDot_Personalize_User1_GEQ.conf into
#      ~/.config/pipewire/pipewire.conf.d/ (backs up any RedDot_* already
#      there into ~/reddot-port/backups/).
#      The convolver IR stays at its ABSOLUTE path under ~/reddot-port/out/,
#      so the out/ tree must stay in place (it does).
#   2. Restarts user PipeWire + Pulse compat (WirePlumber follows).
#   3. Sets the default sink back to the hardware speakers.
#
# WHY NOT v1 VIRTUAL SINKS: WP 0.5.13 lists chain sinks under Filters, not
# Sinks, and never routes streams to them (see STAGE-0-NOTES.md stage 0.5).
# Smart-filter routing is the load-bearing path on WP 0.5+. One smart filter
# per target sink — extra chains on the same sink process in SERIES.
#
# REVERT: ./reddot-disable.sh     A/B with EasyEffects: STAGE-0-NOTES.md
# ============================================================================
set -euo pipefail

OUT=~/reddot-port/out/pipewire-confd-personalize
DEST=~/.config/pipewire/pipewire.conf.d
CONF=RedDot_Personalize_User1_GEQ.conf
SINK=alsa_output.pci-0000_04_00.6.HiFi__Speaker__sink
STAMP=$(date +%Y%m%d-%H%M%S)

echo "== Red Dot enable (smart-filter) =="

# 0. sanity: conf + its IR exist
[[ -f "$OUT/$CONF" ]] || { echo "MISSING: $OUT/$CONF (re-run the generator)"; exit 1; }
IR=$(grep -o '"[^"]*\.irs' "$OUT/$CONF" | head -1 | tr -d '"')
[[ -n "$IR" && -f "$IR" ]] || { echo "MISSING IR: $IR"; exit 1; }

mkdir -p "$DEST"

# 1. back up any Red Dot confs/irs already installed
shopt -s nullglob
old=( "$DEST"/RedDot_*.conf "$DEST"/RedDot_*.irs )
if (( ${#old[@]} )); then
    BK=~/reddot-port/backups/confd-$STAMP
    mkdir -p "$BK"
    mv "${old[@]}" "$BK"/
    echo "backed up ${#old[@]} file(s) -> $BK"
fi
cp -v "$OUT/$CONF" "$DEST/"

# 2. restart user PipeWire so the chain loads (brief audio drop)
echo "-- restarting user PipeWire --"
systemctl --user restart pipewire pipewire-pulse
sleep 4

# 3. default sink back to the hardware speakers (the chain intercepts)
SID=$(pw-dump | SINK="$SINK" python3 -c "
import json,sys,os
want=os.environ['SINK']
for o in json.load(sys.stdin):
    if o.get('type')=='PipeWire:Interface:Node':
        p=o.get('info',{}).get('props',{})
        if p.get('node.name')==want and p.get('media.class')=='Audio/Sink':
            print(o['id']); break
")
[[ -n "$SID" ]] || { echo "WARN: sink $SINK not found — check: wpctl status"; exit 1; }
wpctl set-default "$SID"

echo
echo "== Red Dot enabled =="
echo "conf   : $DEST/$CONF"
echo "sink   : $SINK (id $SID, default)"
echo "chains : $(pw-cli ls Node | grep -c effect_input) loaded"
echo
echo "Play anything — audio runs through the Red Dot chain automatically."
