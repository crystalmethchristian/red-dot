#!/usr/bin/env bash
# ============================================================================
# reddot-disable.sh — Red Dot smart-filter revert on MAURICE: raw speakers back.
#
#   1. Moves RedDot_*.conf/.irs out of ~/.config/pipewire/pipewire.conf.d/
#      into ~/reddot-port/backups/confd-removed-<stamp>/.
#   2. Restarts user PipeWire + Pulse compat.
#   3. Default sink -> hardware speakers.
#
# EasyEffects / filter-chain.service were never touched. For A/B afterwards:
# launch the EasyEffects app (it makes its own "Easy Effects Sink" device)
# and point apps that allow output selection at it — do NOT enable EE
# autoload on the same speaker sink (the chains would process in series).
# ============================================================================
set -euo pipefail

DEST=~/.config/pipewire/pipewire.conf.d
SINK=alsa_output.pci-0000_04_00.6.HiFi__Speaker__sink
STAMP=$(date +%Y%m%d-%H%M%S)

echo "== Red Dot disable =="

# 1. remove installed Red Dot confs/irs (masters live in out/ regardless)
shopt -s nullglob
old=( "$DEST"/RedDot_*.conf "$DEST"/RedDot_*.irs )
if (( ${#old[@]} )); then
    BK=~/reddot-port/backups/confd-removed-$STAMP
    mkdir -p "$BK"
    mv "${old[@]}" "$BK"/
    echo "removed ${#old[@]} file(s) -> $BK"
else
    echo "(no Red Dot confs installed — already off)"
fi

# 2. restart user PipeWire
echo "-- restarting user PipeWire --"
systemctl --user restart pipewire pipewire-pulse
sleep 4

# 3. default sink -> hardware speakers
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
echo "== Red Dot disabled — raw $SINK (id $SID, default) =="
