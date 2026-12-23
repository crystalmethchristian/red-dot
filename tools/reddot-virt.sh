#!/usr/bin/env bash
# ============================================================================
# reddot-virt.sh on|off — Stage 3 A/B toggle for the SPATIAL VIRTUALIZER
# (Maurice, ThinkPad T14, PipeWire smart-filter chain)
#
# ONE chain per sink; the toggle swaps WHICH chain conf sits in conf.d:
#   off -> RedDot_Personalize_User1_GEQ.conf
#          conv -> geq -> peq -> dialog -> autogain -> mbc -> reg -> limiter
#   on  -> RedDot_Personalize_User1_GEQ_VIRT.conf
#          conv -> geq -> peq -> dialog -> autogain -> mbc -> reg -> VIRT -> limiter
#   (VIRT = 2x2 MIMO crossfeed: 2x builtin convolver [RedDot_Virt_Crossfeed.irs]
#    -> LSP mixer_x4_stereo, inserted at the reference surround-stack position.)
#   mimo-> RedDot_Personalize_User1_GEQ_MIMO.conf
#          ... reg -> VIRT -> limiter, VIRT = 4x builtin convolver
#          [RedDot_Virt_MIMO.irs ch0..3 = L->L, R->L, L->R, R->R] -> LSP
#          mixer_x4_stereo (buses 1,2 left -> out_l; buses 3,4 right -> out_r;
#          wet-only: the measured IR already contains the direct path + the
#          42.7 ms reference svirt latency, dry would comb).
#
# WHAT IT DOES (reddot-enable.sh pattern, all user-level, no sudo):
#   1. Backs up any RedDot_*.conf already in conf.d -> ~/reddot-port/backups/
#   2. Copies the chosen variant into ~/.config/pipewire/pipewire.conf.d/
#      (exactly ONE Red Dot conf may be installed — two smart filters on the
#      same sink would process in SERIES, not A/B)
#   3. Restarts user PipeWire + Pulse compat (WirePlumber follows)
#   4. Sets the default sink back to the hardware speakers (id resolved by
#      node.name after restart — it shifts)
#
# SILENT VERIFICATION (no audible sound): the sink monitor tap is PRE-MUTE,
# so: wpctl set-mute <sink> 1; pw-play tone; pw-record --target <sink> ...;
# wpctl set-mute <sink> 0. Capture is unaffected by the mute.
#
# REVERT: ./reddot-virt.sh off     (or the original ./reddot-enable.sh /
# ./reddot-disable.sh for the whole chain)
# ============================================================================
set -euo pipefail

OUT=~/reddot-port/out/pipewire-confd-personalize
DEST=~/.config/pipewire/pipewire.conf.d
SINK=alsa_output.pci-0000_04_00.6.HiFi__Speaker__sink
STAMP=$(date +%Y%m%d-%H%M%S)
MODE="${1:-}"

case "$MODE" in
    on)   CONF=RedDot_Personalize_User1_GEQ_VIRT.conf ;;
    off)  CONF=RedDot_Personalize_User1_GEQ.conf ;;
    mimo) CONF=RedDot_Personalize_User1_GEQ_MIMO.conf ;;
    *)    echo "usage: $0 on|off|mimo"; exit 1 ;;
esac

echo "== Red Dot virtualizer toggle: $MODE =="

# 0. sanity: chosen conf + its IRs exist
[[ -f "$OUT/$CONF" ]] || { echo "MISSING: $OUT/$CONF"; exit 1; }
while IFS= read -r IR; do
    [[ -f "$IR" ]] || { echo "MISSING IR: $IR"; exit 1; }
done < <(grep -o '"[^"]*\.irs' "$OUT/$CONF" | tr -d '"' | sort -u)

mkdir -p "$DEST"

# 1. back up any Red Dot confs already installed (exactly one expected)
shopt -s nullglob
old=( "$DEST"/RedDot_*.conf )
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
echo "== Red Dot virtualizer $MODE =="
echo "conf   : $DEST/$CONF"
echo "sink   : $SINK (id $SID, default)"
echo "chains : $(pw-cli ls Node | grep -c effect_input) loaded (expect 1)"
echo
echo "Play anything — audio runs through the chain automatically."