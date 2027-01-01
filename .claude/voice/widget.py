#!/usr/bin/env python3
"""Floating voice pill with goofy mini-scenes per state.
GTK3 + X11: always on top, sticky, no focus, click-through."""
import os, math, time, subprocess, gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gtk, Gdk, GLib

D = os.path.expanduser("~/.local/share/claude-voice")
STATE = os.path.join(D, "state")
SPEAKING = os.path.expanduser("~/.claude/voice-speaking")
DONE = os.path.expanduser("~/.claude/voice-done")
TURN = os.path.join(D, "turn-start")
BARGE = os.path.join(D, "barge")
LOOPPID = os.path.join(D, "loop.pid")
TEXT = os.path.join(D, "last-text")
W, H = 252, 64

def mtime(p):
    try: return os.path.getmtime(p)
    except OSError: return 0

_VOICE_DIR = os.path.dirname(os.path.abspath(__file__))
_busy = {"t": 0.0, "v": None}

def claude_busy():
    """True if the visible Claude pane shows 'esc to interrupt', False if idle, None if unknown."""
    now = time.time()
    if now - _busy["t"] < 0.4:
        return _busy["v"]
    v = None
    try:
        r = subprocess.run(
            ["bash", "-c", 'source "$1/deliver.sh"; tmux_pane_working', "_", _VOICE_DIR],
            capture_output=True, text=True, timeout=0.5)
        out = r.stdout.strip()
        if out in ("0", "1"):
            v = out == "1"
    except Exception:
        pass
    _busy["t"] = now; _busy["v"] = v
    return v

def read_state():
    try:
        parts = open(STATE).read().split()
        return (parts[0] if parts else "listening"), (float(parts[1]) if len(parts) > 1 else 0.0)
    except (OSError, ValueError):
        return "listening", 0.0

def rounded(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()

def scene_omelet(cr, t, col, level):
    cr.save(); cr.translate(32, 36)
    cr.rotate(math.sin(t * 0.12) * 0.12)
    cr.set_line_width(3); cr.set_source_rgba(0.75, 0.75, 0.80, 1)
    cr.arc(0, 0, 12, 0, 2 * math.pi); cr.stroke()          # pan
    cr.move_to(11, 0); cr.line_to(21, 2); cr.stroke()       # handle
    ph = (t * 0.06) % 1.0
    ey = -8 * abs(math.sin(ph * math.pi))
    cr.set_source_rgba(1, 0.96, 0.82, 1); cr.arc(-1, ey, 6, 0, 6.284); cr.fill()
    cr.set_source_rgba(1, 0.72, 0.15, 1); cr.arc(-1, ey - 1, 2.5, 0, 6.284); cr.fill()
    for k in range(3):                                       # sizzle
        a = t * 0.3 + k * 2
        cr.set_source_rgba(1, 0.85, 0.4, 0.6)
        cr.arc(math.cos(a) * 9, -10 - (t + k * 7) % 12, 1.2, 0, 6.284); cr.fill()
    cr.restore()

def scene_gears(cr, t, col, level):
    cr.save(); cr.translate(32, 32)
    for dx, dirn, r in ((-9, 1, 8), (8, -1, 6)):
        cr.save(); cr.translate(dx, 0); cr.rotate(t * 0.09 * dirn)
        cr.set_line_width(2.5); cr.set_source_rgba(*(col + (1,)))
        cr.arc(0, 0, r, 0, 6.284); cr.stroke()
        for k in range(6):
            a = k * math.pi / 3
            cr.move_to(math.cos(a) * r, math.sin(a) * r)
            cr.line_to(math.cos(a) * (r + 3), math.sin(a) * (r + 3)); cr.stroke()
        cr.restore()
    cr.restore()

def scene_typing(cr, t, col, level):
    cr.save(); cr.translate(32, 38)
    cr.set_line_width(1.2); cr.set_source_rgba(*(col + (0.9,)))
    cr.rectangle(-18, -10, 36, 18); cr.stroke()
    for row in range(2):
        for k in range(6):
            on = (t // 3 + row * 6 + k) % 7 == 0
            cr.set_source_rgba(*(col + ((1.0 if on else 0.3),)))
            cr.rectangle(-15 + k * 5.4, -7 + row * 6, 3.6, 3.6)
            cr.fill() if on else cr.stroke()
    cr.restore()

def scene_ear(cr, t, col, level):
    cr.save(); cr.translate(30, 32)
    cr.set_line_width(2.8); cr.set_source_rgba(*(col + (1,)))
    cr.arc(0, 0, 9, -0.9, 2.3); cr.stroke()                 # ear
    cr.arc(2, 1, 4.5, -0.6, 2.0); cr.stroke()               # inner curl
    cr.set_line_width(2)
    for k in range(3):                                       # sound arcs scale with mic
        r = 13 + k * 5
        cr.set_source_rgba(*(col + (0.25 + 0.75 * min(1.0, level * 6) * (1 - k / 4),)))
        cr.arc(6, 0, r, -0.55, 0.55); cr.stroke()
    cr.restore()

def ellipse_path(cr, x, y, rx, ry):
    cr.save(); cr.translate(x, y); cr.scale(rx, ry)
    cr.arc(0, 0, 1, 0, 6.284); cr.restore()

def scene_mouth(cr, t, col, level):
    cr.save(); cr.translate(30, 32)
    open_ = 2 + 5 * abs(math.sin(t * 0.4))
    cr.set_line_width(2.6); cr.set_source_rgba(*(col + (1,)))
    cr.arc(0, 0, 10, 0, 6.284); cr.stroke()                  # head
    cr.set_source_rgba(*(col + (0.9,)))
    ellipse_path(cr, 0, 3, 5, open_); cr.fill()               # mouth
    cr.restore()

def scene_stop(cr, t, col, level):
    cr.save(); cr.translate(32, 32); cr.rotate(math.sin(t * 0.08) * 0.1)
    cr.set_source_rgba(*(col + (1,)))
    cr.arc(0, 0, 12, 0, 6.284); cr.fill()                    # stop sign
    cr.set_source_rgba(1, 1, 1, 0.95)
    cr.rectangle(-7, -2, 14, 4); cr.fill()
    cr.restore()

SCENES = {"working": [scene_omelet, scene_gears, scene_typing],
          "listening": [scene_ear], "speaking": [scene_mouth], "interrupted": [scene_stop]}

import importlib.util

def _load_scenes(name):
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scenes", name + ".py")
    try:
        spec = importlib.util.spec_from_file_location("voice_scenes_" + name, p)
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return [f for f in getattr(m, "SCENES", []) if callable(f)]
    except Exception:
        return []

POOLS = dict(SCENES)
for _n in ("listening", "working", "interrupted", "speaking"):
    _extra = _load_scenes(_n)
    if _extra: POOLS[_n] = _extra

class Indicator(Gtk.Window):
    def __init__(self):
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.set_title("Claude Voice")
        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        self.set_app_paintable(True)
        vis = self.get_screen().get_rgba_visual()
        if vis: self.set_visual(vis)
        self.set_default_size(W, H)
        self.connect("draw", self.on_draw)
        self.connect("realize", self.on_realize)
        self.t = 0; self.amp = 0.0; self.smooth = 0.0; self.state = "listening"
        self.elapsed = 0.0; self.scene = 0
        self.was_working = False; self.work_since = time.time()
        self.set_opacity(0.96)
        GLib.timeout_add(40, self.tick)

    def on_realize(self, w):
        gdk = w.get_window()
        if gdk: gdk.set_pass_through(True)
        w.move(w.get_screen().get_width() - W - 24, 16)
        w.stick()

    def tick(self):
        name, amp = read_state()
        speaking = os.path.exists(SPEAKING)
        working = os.path.exists(TURN) and mtime(TURN) > mtime(DONE)
        busy = claude_busy()
        if busy is not None:
            working = busy   # status bar "esc to interrupt" tracks interrupts too (Stop hook doesn't fire on Esc)
        if name == "listening":
            self.state = "listening"   # user is actually talking: always show listening
            self.elapsed = 0.0
        elif os.path.exists(BARGE) and time.time() - mtime(BARGE) < 1.2:
            self.state = "interrupted"   # a short flash, then back to listening while you talk
        elif speaking:
            self.state = "speaking"
        elif working:
            self.state = "working"
            if not self.was_working: self.work_since = time.time()
            self.elapsed = max(0.0, time.time() - self.work_since)
            self.scene = int(self.work_since) % max(1, len(POOLS["working"]))   # different goofy scene per turn
        else:
            self.state = name
            self.elapsed = 0.0
        self.was_working = working
        self.amp = amp if name == "listening" else 0.0
        self.smooth += (self.amp - self.smooth) * 0.35
        self.t += 1
        self.queue_draw()
        return True

    def on_draw(self, w, cr):
        ww = w.get_allocated_width(); hh = w.get_allocated_height()
        cr.set_operator(1); cr.set_source_rgba(0, 0, 0, 0); cr.paint()
        cr.set_operator(2)
        rounded(cr, 2, 2, ww - 4, hh - 4, 16)
        cr.set_source_rgba(0.07, 0.07, 0.09, 0.94); cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.08); cr.set_line_width(1); cr.stroke()

        colors = {"listening": (0.40, 0.92, 0.62), "working": (0.99, 0.76, 0.34),
                  "speaking": (0.36, 0.76, 0.99), "interrupted": (1.0, 0.45, 0.45)}
        col = colors.get(self.state, (0.7, 0.7, 0.75))
        if self.state == "working":
            f = min(1.0, self.elapsed / 15.0)
            col = (0.99, 0.76 - 0.31 * f, 0.34)

        pool_key = "working" if self.state in ("working", "thinking") else self.state
        pool = POOLS.get(pool_key) or [scene_ear]
        if self.state == "working":
            idx = self.scene % len(pool)                      # one scene per turn
        elif self.state == "thinking":
            idx = (self.t // 100) % len(pool)                 # short "thinking" phase
        elif self.state == "interrupted":
            idx = (self.t // 12) % len(pool)                  # flash scene rotates fast
        elif self.state == "listening":
            idx = int(mtime(LOOPPID)) % len(pool)             # one scene for the whole session
        elif self.state == "speaking":
            idx = int(mtime(SPEAKING)) % len(pool)            # one scene per spoken reply
        else:
            idx = (self.t // 250) % len(pool)
        try:
            pool[idx](cr, self.t, col, self.smooth)
        except Exception:
            try: SCENES.get(self.state, [scene_ear])[0](cr, self.t, col, self.smooth)
            except Exception: pass

        label = self.state
        if self.state == "working":
            label += "." * (1 + (self.t // 5) % 3)
            if self.elapsed >= 2: label += f" {int(self.elapsed)}s"
        cr.select_font_face("Sans"); cr.set_font_size(11.5)
        cr.set_source_rgba(0.88, 0.88, 0.93, 0.95)
        cr.move_to(62, hh / 2 + 4)
        cr.show_text(label)

class TextBox(Gtk.Window):
    """Floating transcript box: shows the last thing the mic was transcribed as."""
    TW, TH = 520, 140

    def __init__(self):
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.set_title("Claude Voice Text")
        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        self.set_app_paintable(True)
        vis = self.get_screen().get_rgba_visual()
        if vis: self.set_visual(vis)
        self.set_default_size(self.TW, self.TH)
        box = Gtk.EventBox()
        box.set_name("voicebox")
        self.label = Gtk.Label()
        self.label.set_line_wrap(True)
        self.label.set_xalign(0)
        self.label.set_yalign(0)
        self.label.set_margin_start(16); self.label.set_margin_end(16)
        self.label.set_margin_top(12); self.label.set_margin_bottom(12)
        box.add(self.label)
        self.add(box)
        provider = Gtk.CssProvider()
        provider.load_from_data(b"""
            #voicebox { background-color: rgba(18,18,22,0.94); border-radius: 14px; }
            #voicebox label { color: #e8e8f0; font-size: 13px; }
        """)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.connect("realize", self.on_realize)
        self.set_opacity(0.97)
        GLib.timeout_add(500, self.reposition)
        GLib.timeout_add(250, self.tick)

    def reposition(self):
        self.move(self.get_screen().get_width() - self.TW - 24, 16 + H + 8)
        return False

    def on_realize(self, w):
        gdk = w.get_window()
        if gdk: gdk.set_pass_through(True)
        sw = w.get_screen().get_width()
        w.move(sw - self.TW - 24, 16 + H + 8)
        w.stick()

    def tick(self):
        # show whichever is newest: live partial (kept while whisper catches up) or final text
        txt, best_mt = "", 0.0
        now = time.time()
        for p, ttl in ((os.path.join(D, "partial"), 6), (TEXT, 30)):
            try:
                mt = os.path.getmtime(p)
                if now - mt < ttl and mt > best_mt:
                    t = open(p).read().strip()
                    if t: txt, best_mt = t, mt
            except OSError:
                pass
        if txt:
            if self.label.get_text() != txt:
                self.label.set_text(txt)
            self.show_all()
        else:
            self.hide()
        return True

win = Indicator()
win.connect("destroy", Gtk.main_quit)
win.show_all()
textwin = TextBox()
textwin.connect("destroy", Gtk.main_quit)
textwin.show_all()
textwin.hide()
Gtk.main()
