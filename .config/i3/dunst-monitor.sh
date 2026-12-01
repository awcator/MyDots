#!/bin/bash
# Show dunst notifications on an external monitor if connected, else the laptop panel
CONNECTED=$(xrandr | awk '/ connected/{print $1}')
OUTPUT=$(grep -vE '^(eDP|LVDS)' <<<"$CONNECTED" | head -1)
[ -z "$OUTPUT" ] && OUTPUT=$(head -1 <<<"$CONNECTED")

# dunst's key is "monitor" (accepts a name); also migrate any old "output =" line
sed -i -E "s/^(\s*)(output|monitor) = .*/\1monitor = $OUTPUT/" ~/.config/dunst/dunstrc
killall dunst 2>/dev/null
nohup dunst &>/dev/null &
exit 0
