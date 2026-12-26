#!/usr/bin/env python3
"""Self-check for cl_picker multi-word token filtering."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cl_picker import filter_items

ITEMS = [
    ("devin/claude-opus-4-6", "devin", "", "", "Coding models · strongest first"),
    ("copilot/claude-opus-4-6", "copilot", "", "", "Coding models · strongest first"),
    ("devin/gpt-5.4", "devin", "", "", "Coding models · strongest first"),
    ("opus-devin-proxy", "custom", "", "", "Unknown / new models · unranked"),
]

ids = lambda q, mm=True: [m[0] for m in filter_items(ITEMS, q, model_mode=mm)]

assert ids("") == [m[0] for m in ITEMS]
assert ids("   ") == [m[0] for m in ITEMS]
assert ids("devin opus") == ["devin/claude-opus-4-6", "opus-devin-proxy"]
assert ids("opus devin") == ["devin/claude-opus-4-6", "opus-devin-proxy"]
assert ids("DEVIN   OPUS 4-6") == ["devin/claude-opus-4-6"]
assert ids("op dev") == ["devin/claude-opus-4-6", "opus-devin-proxy"]
assert ids("d o", mm=False) == ["devin/claude-opus-4-6", "copilot/claude-opus-4-6", "opus-devin-proxy"]
assert ids("d o", mm=True) == [m[0] for m in ITEMS]  # "Coding" contains "o"
assert ids("custom opus", mm=False) == ["opus-devin-proxy"]
assert ids("unknown opus", mm=True) == ["opus-devin-proxy"]
assert ids("unknown opus", mm=False) == []
assert ids("devin sonnet") == []

print("OK: cl_picker filter_items")
