"""Goofy speaking-state animations for the floating voice pill.

Each scene draws inside x in [6, 58], y in [4, 60] (left icon area) using
only cairo primitives and `math`. Signature: fn(cr, t, col, level).

The _scene wrapper guarantees save/restore, clips to the icon box, and
swallows any exception so a bad frame can never break the running loop.
"""
import math

TAU = 2.0 * math.pi


# --- plumbing ---------------------------------------------------------------

def _scene(fn, p):
    def wrap(cr, t, col, level):
        cr.save()
        wrap.last_exc = None
        try:
            cr.new_path()
            cr.rectangle(6, 4, 52, 56)
            cr.clip()
            cr.set_line_join(1)
            cr.set_line_cap(1)
            if p.get("mirror", 1) < 0:
                cr.translate(64, 0)
                cr.scale(-1, 1)
            fn(cr, t, col, level, p)
        except Exception as e:
            wrap.last_exc = e
        finally:
            cr.restore()
    wrap.__name__ = p["name"]
    return wrap


def _c(cr, col, a=1.0):
    cr.set_source_rgba(col[0], col[1], col[2], a)


def _ell(cr, x, y, rx, ry):
    cr.save()
    cr.translate(x, y)
    cr.scale(max(rx, 0.01), max(ry, 0.01))
    cr.arc(0.0, 0.0, 1.0, 0.0, TAU)
    cr.restore()


def _rrect(cr, x, y, w, h, r):
    r = max(0.01, min(r, abs(w) * 0.5, abs(h) * 0.5))
    cr.new_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
    cr.close_path()


def _stroke(cr, col, a=1.0, w=2.0):
    _c(cr, col, a)
    cr.set_line_width(w)
    cr.stroke()


def _fill(cr, col, a=1.0):
    _c(cr, col, a)
    cr.fill()


def _shape(cr, col, fill_a, w, stroke_a=1.0):
    _c(cr, col, fill_a)
    cr.fill_preserve()
    _c(cr, col, stroke_a)
    cr.set_line_width(w)
    cr.stroke()


def _star(cr, x, y, r, rot=0.0):
    cr.new_path()
    for i in range(8):
        a = rot + i * math.pi / 4.0
        rr = r if i % 2 == 0 else r * 0.38
        px, py = x + rr * math.cos(a), y + rr * math.sin(a)
        if i == 0:
            cr.move_to(px, py)
        else:
            cr.line_to(px, py)
    cr.close_path()


def _note(cr, x, y, s, col, a):
    cr.save()
    cr.translate(x, y)
    cr.scale(s, s)
    cr.rotate(-0.25)
    _ell(cr, 0.0, 0.0, 3.0, 2.2)
    _fill(cr, col, a)
    cr.new_path()
    cr.move_to(2.6, -0.8)
    cr.line_to(2.6, -11.5)
    _stroke(cr, col, a, 1.6)
    cr.new_path()
    cr.move_to(2.6, -11.5)
    cr.curve_to(6.0, -10.0, 6.5, -7.0, 4.5, -5.5)
    _stroke(cr, col, a, 1.6)
    cr.restore()


# --- motion -----------------------------------------------------------------

def _phase(p, t, off=0.0):
    return (t * p["speed"] * 0.06 + p["rot"] + off) % 1.0


def _wave(p, t, off=0.0):
    ph = _phase(p, t, off)
    w = p["wave"] % 5
    if w == 0:
        return 0.5 - 0.5 * math.cos(TAU * ph)
    if w == 1:
        return 1.0 - abs(2.0 * ph - 1.0)
    if w == 2:
        return 1.0 if ph < 0.5 else 0.0
    if w == 3:
        return ph
    return abs(math.sin(math.pi * ph))


def _shake(p, t):
    return math.sin(t * 0.9 + p["rot"] * 11.0) * p["jitter"]


def _energy(level):
    return 0.25 + 0.75 * (level if level is not None else 0.0)


# --- base sketches ----------------------------------------------------------

def _mouth_flap(cr, t, col, level, p):
    w = _wave(p, t)
    e = _energy(level)
    n = p["n"]
    cr.save()
    cr.translate(32 + _shake(p, t), 32 + p["yoff"])
    cr.scale(p["size"], p["size"])
    cr.rotate(math.sin(t * p["speed"] * 0.4) * 0.04 * p["sway"])
    # face, squashing as it hollers
    _ell(cr, 0, 0, 19.5 * (1 + 0.07 * w), 19.5 * (1 - 0.06 * w))
    _shape(cr, col, 0.10, 2.2, 0.85)
    # eyes bulge
    for sx in (-7.0, 7.0):
        _ell(cr, sx, -8.0, 2.8, 3.2 + 0.8 * w)
        _fill(cr, col, 0.9)
    # mouth
    mo = 1.5 + (9.0 + 2.0 * e) * w
    mw = 11.0 + 1.8 * n
    _ell(cr, 0, 5, mw, mo)
    _fill(cr, col, 0.78)
    # two rows of teeth
    tw = 2.0 * mw / n
    for sy in (5 - mo + 1.4, 5 + mo - 1.4):
        for i in range(n):
            x = -mw + tw * (i + 0.5)
            _rrect(cr, x - tw * 0.30, sy - 1.4, tw * 0.60, 2.8, 0.5)
            _shape(cr, col, 0.15, 1.0, 0.95)
    # tongue
    _ell(cr, 0, 5 + mo * 0.35, mw * 0.45, max(0.6, mo * 0.32))
    _fill(cr, col, 0.45)
    cr.restore()


def _megaphone(cr, t, col, level, p):
    w = _wave(p, t)
    e = _energy(level)
    cr.save()
    cr.translate(32 + _shake(p, t), 32 + p["yoff"])
    cr.scale(p["size"], p["size"])
    cr.rotate(math.sin(t * p["speed"] * 0.35 + p["rot"] * TAU) * 0.07 * p["sway"])
    # handle + trigger grip
    cr.new_path()
    cr.move_to(-2, 7)
    cr.line_to(-2, 17)
    cr.line_to(9, 17)
    cr.line_to(9, 8)
    _stroke(cr, col, 0.6, 2.4)
    cr.new_path()
    cr.move_to(-13, 4)
    cr.line_to(-17, 12)
    cr.move_to(-10, 4)
    cr.line_to(-14, 12)
    _stroke(cr, col, 0.7, 2.0)
    # cone
    cr.new_path()
    cr.move_to(-16, -4)
    cr.line_to(6, -11 - 2 * w)
    cr.line_to(6, 11 + 2 * w)
    cr.line_to(-16, 4)
    cr.close_path()
    _shape(cr, col, 0.12 + 0.15 * e, 2.0, 0.9)
    # bell rim
    _ell(cr, 6, 0, 2.6, 11 + 2 * w)
    _stroke(cr, col, 0.95, 2.2)
    # blast rings
    n = p["n"] + 1
    for k in range(n):
        ph = _phase(p, t, k / n)
        rr = 5 + ph * 22
        a = (1 - ph) * (0.12 + 0.75 * e)
        cr.new_path()
        cr.arc(7, 0, rr, -0.65, 0.65)
        _stroke(cr, col, a, 2.0)
    # tiny breath dots
    for k in range(2):
        ph = _phase(p, t, k * 0.5)
        _ell(cr, 10 + ph * 16, math.sin(ph * TAU) * 6, 1.3, 1.3)
        _fill(cr, col, (1 - ph) * 0.55)
    cr.restore()


def _radio(cr, t, col, level, p):
    w = _wave(p, t)
    e = _energy(level)
    n = p["n"]
    cr.save()
    cr.translate(32 + _shake(p, t), 32 + p["yoff"])
    cr.scale(p["size"], p["size"])
    # bouncing antenna
    ax = 9 + math.sin(t * p["speed"] * 0.4 + p["rot"] * TAU) * 5 * p["sway"]
    cr.new_path()
    cr.move_to(9, -10)
    cr.line_to(ax, -23)
    _stroke(cr, col, 0.85, 1.8)
    _ell(cr, ax, -24, 1.9, 1.9)
    _fill(cr, col, 0.95)
    # body
    _rrect(cr, -17, -11, 34, 23, 3.5)
    _shape(cr, col, 0.12, 2.0, 0.9)
    # speaker
    _ell(cr, -8, 1, 6.5, 6.5)
    _shape(cr, col, 0.25 + 0.25 * w, 1.6, 0.8)
    for rr in (2.5, 4.5):
        cr.new_path()
        cr.arc(-8, 1, rr, 0, TAU)
        _stroke(cr, col, 0.45 + 0.3 * e, 1.0)
    # dial + knob
    cr.new_path()
    cr.move_to(1, -6)
    cr.line_to(13, -6)
    _stroke(cr, col, 0.8, 1.4)
    _ell(cr, 5 + 8 * w, -6, 1.7, 1.7)
    _fill(cr, col, 1.0)
    # grille
    for i in range(n):
        y = -1 + i * 18.0 / max(1, n)
        cr.new_path()
        cr.move_to(1, y)
        cr.line_to(13, y)
        _stroke(cr, col, 0.4 + 0.3 * w, 1.0)
    # feet
    cr.new_path()
    cr.move_to(-12, 12)
    cr.line_to(-13, 15)
    cr.move_to(12, 12)
    cr.line_to(13, 15)
    _stroke(cr, col, 0.7, 2.0)
    cr.restore()


def _parrot(cr, t, col, level, p):
    w = _wave(p, t)
    e = _energy(level)
    n = p["n"]
    cr.save()
    cr.translate(32 + _shake(p, t), 32 + p["yoff"])
    cr.scale(p["size"], p["size"])
    cr.rotate(math.sin(t * p["speed"] * 0.3) * 0.05 * p["sway"])
    # tail
    cr.new_path()
    cr.move_to(8, 10)
    cr.line_to(21, 21)
    cr.line_to(15, 8)
    cr.line_to(22, 15)
    cr.line_to(12, 4)
    _shape(cr, col, 0.15, 1.6, 0.7)
    # body
    _ell(cr, 2, 6, 10.5, 12)
    _shape(cr, col, 0.18, 2.0, 0.9)
    # wing flaps
    cr.save()
    cr.translate(8, 5)
    cr.rotate(math.sin(t * p["speed"] * 0.7) * 0.4 * p["sway"])
    _ell(cr, 0, 0, 4.5, 8)
    _fill(cr, col, 0.35 + 0.25 * e)
    cr.restore()
    # head
    _ell(cr, -8, -8, 7.5, 7.0)
    _shape(cr, col, 0.28, 2.0, 0.9)
    # crest feathers
    for i in range(n):
        a = -2.5 + i * 0.32 + math.sin(t * 0.25 + i) * 0.12
        cr.new_path()
        cr.move_to(-11, -13)
        cr.line_to(-11 - 1.0 * i + 6.5 * math.cos(a), -13 + 6.5 * math.sin(a))
        _stroke(cr, col, 0.75, 2.0)
    # beak, upper and lower
    gap = 0.5 + 3.5 * w * e
    cr.new_path()
    cr.move_to(-14, -9)
    cr.line_to(-23, -7 - gap)
    cr.line_to(-14, -5)
    cr.close_path()
    _shape(cr, col, 0.55, 1.4, 1.0)
    cr.new_path()
    cr.move_to(-14, -5)
    cr.line_to(-22, -3 + gap)
    cr.line_to(-13, -2)
    cr.close_path()
    _shape(cr, col, 0.4, 1.4, 1.0)
    # eye
    _ell(cr, -9, -10, 2.4, 2.4)
    _fill(cr, col, 1.0)
    # squawk arcs
    for k in range(3):
        ph = _phase(p, t, k * 0.3)
        cr.new_path()
        cr.arc(-24, -8, 5 + ph * 9, -1.0, 1.0)
        _stroke(cr, col, (1 - ph) * 0.6 * e, 1.4)
    cr.restore()


def _rubber_chicken(cr, t, col, level, p):
    w = _wave(p, t)
    e = _energy(level)
    bob = math.sin(t * p["speed"] * 0.5 + p["rot"] * TAU) * p["sway"]
    cr.save()
    cr.translate(32 + _shake(p, t), 32 + p["yoff"])
    cr.scale(p["size"] * (1 + 0.08 * w), p["size"] * (1 - 0.06 * w))
    # legs
    cr.new_path()
    cr.move_to(-3, 12)
    cr.line_to(-5, 19)
    cr.move_to(3, 12)
    cr.line_to(5, 19)
    _stroke(cr, col, 0.8, 1.8)
    for sx in (-5, 5):
        cr.new_path()
        cr.move_to(sx, 19)
        cr.line_to(sx - 2, 21)
        cr.move_to(sx, 19)
        cr.line_to(sx + 2, 21)
        _stroke(cr, col, 0.7, 1.4)
    # body blob
    _ell(cr, 2, 6, 10, 9)
    _shape(cr, col, 0.18, 2.0, 0.9)
    # tail feathers
    cr.new_path()
    cr.move_to(10, 2)
    cr.line_to(18, -3 + bob)
    cr.line_to(16, 4)
    cr.line_to(19, 2 + bob)
    cr.line_to(13, 9)
    _stroke(cr, col, 0.8, 2.0)
    # neck spring
    cr.new_path()
    cr.move_to(-2, 0)
    cr.curve_to(-7, -6 + bob, -11, -8, -12, -12 + bob)
    _stroke(cr, col, 0.9, 3.0)
    # head
    _ell(cr, -12, -13 + bob, 5.2, 5.6)
    _shape(cr, col, 0.3, 1.8, 0.9)
    # wattle
    _ell(cr, -16, -9 + bob, 2.2, 3.0)
    _fill(cr, col, 0.5 + 0.4 * e)
    # beak
    gap = 0.5 + 2.5 * w * e
    cr.new_path()
    cr.move_to(-16, -14 + bob)
    cr.line_to(-23, -13 + bob - gap)
    cr.line_to(-16, -12 + bob)
    cr.close_path()
    _fill(cr, col, 0.85)
    cr.new_path()
    cr.move_to(-16, -12 + bob)
    cr.line_to(-22, -10 + bob + gap)
    cr.line_to(-15, -10.5 + bob)
    cr.close_path()
    _fill(cr, col, 0.85)
    # eye
    _ell(cr, -13, -15 + bob, 1.5, 1.5)
    _fill(cr, col, 1.0)
    # squeak arcs
    for k in range(3):
        ph = _phase(p, t, k * 0.3)
        cr.new_path()
        cr.arc(-20, -17 + bob, 4 + ph * 7, 2.0, 4.2)
        _stroke(cr, col, (1 - ph) * 0.55 * e, 1.3)
    cr.restore()


def _karaoke_mic(cr, t, col, level, p):
    w = _wave(p, t)
    e = _energy(level)
    n = p["n"]
    bob = math.sin(t * p["speed"] * 0.5 + p["rot"] * TAU) * p["sway"]
    cr.save()
    cr.translate(32 + _shake(p, t), 32 + p["yoff"])
    cr.scale(p["size"], p["size"])
    cr.rotate(math.sin(t * p["speed"] * 0.3) * 0.08 * p["sway"])
    # cable
    cr.new_path()
    cr.move_to(-2, 17)
    cr.curve_to(-2, 25, -12, 23, -14, 31)
    _stroke(cr, col, 0.6 + 0.3 * e, 1.6)
    # handle
    _rrect(cr, -3.5, 0, 7, 18, 3)
    _shape(cr, col, 0.22, 1.8, 0.9)
    # capsule
    _ell(cr, 0, -3, 7, 8)
    _shape(cr, col, 0.3 + 0.15 * w, 2.0, 1.0)
    # grille
    for y in (-7.0, -4.0, -1.0):
        cr.new_path()
        cr.move_to(-5, y)
        cr.line_to(5, y)
        _stroke(cr, col, 0.7, 1.0)
    # button
    _rrect(cr, -1.5, 6, 3, 4, 1)
    _fill(cr, col, 0.7)
    # bouncing note
    _note(cr, 9, -17 - abs(bob) * 3, 1.1, col, 0.95)
    # sparkles
    for k in range(n):
        ph = _phase(p, t, k * 0.17)
        a = math.sin(ph * TAU) * 0.5 + 0.5
        _star(cr, -12 + (k * 9) % 26, -18 + (k * 7) % 12, 1.2 + 1.6 * a,
              ph * TAU)
        _fill(cr, col, 0.35 + 0.5 * a * e)
    cr.restore()


def _tongue_wag(cr, t, col, level, p):
    w = _wave(p, t)
    e = _energy(level)
    n = p["n"]
    wag = math.sin(t * p["speed"] * 0.45 + p["rot"] * TAU) * 0.55 * p["sway"]
    cr.save()
    cr.translate(32 + _shake(p, t), 32 + p["yoff"])
    cr.scale(p["size"], p["size"])
    # face
    _ell(cr, 0, -4, 18.5, 15)
    _shape(cr, col, 0.08, 2.2, 0.75)
    # eyes
    for sx in (-7.0, 7.0):
        _ell(cr, sx, -9, 3.0, 3.6)
        _fill(cr, col, 0.9)
    # open mouth
    mo = 2.0 + 5.0 * w * e
    _ell(cr, 0, 4, 13, mo)
    _fill(cr, col, 0.8)
    # top teeth
    tw = 26.0 / (n + 3)
    for i in range(n + 3):
        x = -13 + tw * (i + 0.5)
        _rrect(cr, x - tw * 0.3, 4 - mo, tw * 0.6, 2.2, 0.4)
        _shape(cr, col, 0.2, 0.9, 0.95)
    # lolling tongue
    cr.save()
    cr.translate(0, 6)
    cr.rotate(wag)
    _ell(cr, 0, 6 + 3 * w, 6.5, 9 + 4 * w)
    _shape(cr, col, 0.42, 1.5, 0.9)
    cr.new_path()
    cr.move_to(0, 3)
    cr.line_to(0, 13 + 4 * w)
    _stroke(cr, col, 0.8, 1.0)
    cr.restore()
    # drool droplets
    for k in range(max(1, n - 1)):
        ph = _phase(p, t, k * 0.33)
        _ell(cr, -5 + k * 7, 14 + ph * 11, 1.4, 2.0)
        _fill(cr, col, (1 - ph) * 0.7)
    # sound arcs
    for k in range(2):
        ph = _phase(p, t, k * 0.4)
        cr.new_path()
        cr.arc(-18, 0, 6 + ph * 9, 2.2, 4.1)
        _stroke(cr, col, (1 - ph) * 0.4 * e, 1.4)
    cr.restore()


def _teeth_chatter(cr, t, col, level, p):
    w = _wave(p, t)
    e = _energy(level)
    n = p["n"] + 3
    hop = -abs(math.sin(t * p["speed"] * 0.6 + p["rot"] * TAU)) * 3.0 * p["sway"]
    cr.save()
    cr.translate(32 + _shake(p, t), 32 + p["yoff"] + hop)
    cr.scale(p["size"], p["size"])
    gap = 0.8 + 5.0 * w * e
    # jaws
    _rrect(cr, -13, -9 - gap, 26, 8, 3)
    _shape(cr, col, 0.22, 1.8, 1.0)
    _rrect(cr, -13, 1 + gap, 26, 8, 3)
    _shape(cr, col, 0.22, 1.8, 1.0)
    # chattering cusps
    sp = 26.0 / n
    for i in range(n):
        x = -13 + sp * (i + 0.5)
        cr.new_path()
        cr.move_to(x - sp * 0.34, -1 - gap)
        cr.line_to(x, -1 - gap + 2.6)
        cr.line_to(x + sp * 0.34, -1 - gap)
        cr.close_path()
        _fill(cr, col, 0.9)
        cr.new_path()
        cr.move_to(x - sp * 0.34, 1 + gap)
        cr.line_to(x, 1 + gap - 2.6)
        cr.line_to(x + sp * 0.34, 1 + gap)
        cr.close_path()
        _fill(cr, col, 0.9)
    # root bumps
    for i in range(n):
        x = -13 + sp * (i + 0.5)
        _ell(cr, x, -9 - gap, sp * 0.22, 1.4)
        _stroke(cr, col, 0.7, 1.0)
        _ell(cr, x, 9 + gap, sp * 0.22, 1.4)
        _stroke(cr, col, 0.7, 1.0)
    # eyes on the upper jaw
    for sx in (-6.0, 6.0):
        _ell(cr, sx, -6 - gap, 1.8, 1.8)
        _fill(cr, col, 1.0)
    # wind-up key
    ang = t * p["speed"] * 0.9 + p["rot"] * TAU
    cr.save()
    cr.translate(14, 0)
    cr.rotate(ang)
    _rrect(cr, 0, -1.5, 9, 3, 1.5)
    _stroke(cr, col, 0.9, 1.6)
    _ell(cr, 0, 0, 1.6, 1.6)
    _fill(cr, col, 0.95)
    cr.restore()
    # hopping feet
    cr.new_path()
    cr.move_to(-8, 9 + gap)
    cr.line_to(-10, 15)
    cr.move_to(8, 9 + gap)
    cr.line_to(10, 15)
    _stroke(cr, col, 0.7, 2.0)
    # rattle sparks
    for k in range(2):
        ph = _phase(p, t, k * 0.5)
        _star(cr, -18 - ph * 6, -12 + k * 20, 1.6 + 1.2 * w, ph * TAU)
        _fill(cr, col, (1 - ph) * 0.7)
    cr.restore()


def _duck_quack(cr, t, col, level, p):
    w = _wave(p, t)
    e = _energy(level)
    n = p["n"]
    bob = math.sin(t * p["speed"] * 0.5 + p["rot"] * TAU) * 1.8 * p["sway"]
    cr.save()
    cr.translate(32 + _shake(p, t), 32 + p["yoff"])
    cr.scale(p["size"], p["size"])
    # ripples
    for k in range(n + 1):
        ph = _phase(p, t, k * 0.2)
        cr.new_path()
        cr.arc(-2, 17, 6 + ph * 13, 0.15, math.pi - 0.15)
        _stroke(cr, col, (1 - ph) * 0.35, 1.2)
    # body
    _ell(cr, 2, 7, 13, 8.5)
    _shape(cr, col, 0.16, 2.0, 0.9)
    # wing
    _ell(cr, 6, 6, 5, 4)
    _fill(cr, col, 0.4)
    # tail
    cr.new_path()
    cr.move_to(13, 5)
    cr.line_to(20, 0 + bob)
    cr.line_to(19, 9)
    cr.close_path()
    _stroke(cr, col, 0.8, 1.8)
    # head
    _ell(cr, -8, -5 + bob, 7, 7)
    _shape(cr, col, 0.28, 1.8, 0.9)
    # eye
    _ell(cr, -9, -8 + bob, 1.6, 1.6)
    _fill(cr, col, 1.0)
    # bill
    gap = 0.4 + 2.4 * w * e
    cr.new_path()
    cr.move_to(-13, -7 + bob)
    cr.line_to(-23, -8 + bob - gap)
    cr.line_to(-22, -4 + bob)
    cr.line_to(-13, -4 + bob)
    cr.close_path()
    _shape(cr, col, 0.6, 1.4, 1.0)
    cr.new_path()
    cr.move_to(-13, -4 + bob)
    cr.line_to(-21, -2 + bob + gap)
    cr.line_to(-13, -1 + bob)
    cr.close_path()
    _shape(cr, col, 0.45, 1.4, 1.0)
    # quack arcs
    for k in range(3):
        ph = _phase(p, t, k * 0.33)
        cr.new_path()
        cr.arc(-24, -7 + bob, 4.5 + ph * 9, -1.1, 1.1)
        _stroke(cr, col, (1 - ph) * 0.6 * e, 1.4)
    cr.restore()


def _trombone(cr, t, col, level, p):
    w = _wave(p, t)
    e = _energy(level)
    n = p["n"]
    cr.save()
    cr.translate(32 + _shake(p, t), 32 + p["yoff"])
    cr.scale(p["size"], p["size"])
    cr.rotate(0.06 * math.sin(t * p["speed"] * 0.25) * p["sway"])
    # mouthpiece
    _ell(cr, -21, -6, 1.8, 2.6)
    _fill(cr, col, 0.9)
    # main tubes
    cr.new_path()
    cr.move_to(-20, -7)
    cr.line_to(7, -7)
    cr.move_to(-20, -3)
    cr.line_to(7, -3)
    _stroke(cr, col, 0.9, 2.0)
    # bell
    cr.new_path()
    cr.move_to(7, -6)
    cr.line_to(18, -15)
    cr.line_to(18, 9)
    cr.line_to(7, -1)
    cr.close_path()
    _shape(cr, col, 0.14 + 0.12 * e, 2.0, 0.9)
    _ell(cr, 18, -3, 2.0, 12)
    _stroke(cr, col, 0.95, 2.0)
    # moving slide
    x = 2 - 15 * w
    cr.new_path()
    cr.move_to(7, 1)
    cr.line_to(x + 3, 1)
    cr.curve_to(x, 1, x, 5, x + 3, 5)
    cr.line_to(7, 5)
    _stroke(cr, col, 0.8, 1.8)
    cr.new_path()
    cr.move_to(x + 3, 1)
    cr.line_to(x + 3, 5)
    _stroke(cr, col, 0.9, 2.6)
    # valve dots
    for k in range(3):
        _ell(cr, -6 + k * 4, -5, 1.2, 1.2)
        _fill(cr, col, 0.7)
    # note puffs
    for k in range(n):
        ph = _phase(p, t, k * 0.24)
        _note(cr, 21 + ph * 10, -6 - ph * 9 + math.sin(ph * TAU + k) * 2,
              0.6, col, (1 - ph) * 0.85)
    # wobble arcs at bell
    for k in range(2):
        ph = _phase(p, t, k * 0.45)
        cr.new_path()
        cr.arc(19, -3, 4 + ph * 8, -0.9, 0.9)
        _stroke(cr, col, (1 - ph) * 0.55 * e, 1.4)
    cr.restore()


def _opera_singer(cr, t, col, level, p):
    w = _wave(p, t)
    e = _energy(level)
    n = p["n"]
    vib = math.sin(t * 1.25 + p["rot"] * 9.0) * (0.8 + p["jitter"])
    cr.save()
    cr.translate(32 + _shake(p, t), 32 + p["yoff"])
    cr.scale(p["size"], p["size"])
    cr.rotate(math.sin(t * p["speed"] * 0.3) * 0.05 * p["sway"])
    # shoulders
    cr.new_path()
    cr.move_to(-15, 23)
    cr.curve_to(-13, 8, -6, 4, 0, 4)
    cr.curve_to(6, 4, 13, 8, 15, 23)
    _shape(cr, col, 0.10, 2.2, 0.85)
    # head
    _ell(cr, 0, -5, 8.5, 9.5)
    _shape(cr, col, 0.14, 2.0, 0.9)
    # hair bun + swaying strand
    _ell(cr, 8, -10, 3.2, 3.2)
    _stroke(cr, col, 0.85, 1.8)
    cr.new_path()
    cr.move_to(8, -8)
    cr.curve_to(15, -6, 15, 2, 19 + vib * 0.5, 4)
    _stroke(cr, col, 0.9, 2.4)
    # closed eye
    cr.new_path()
    cr.move_to(-5, -7)
    cr.curve_to(-3.5, -5.5, -1.5, -5.5, 0, -7)
    _stroke(cr, col, 0.9, 1.5)
    # singing mouth
    _ell(cr, 1.5, 2, 2.6, 2.0 + 3.5 * w * e)
    _fill(cr, col, 0.85)
    # high note, vibrating
    _note(cr, 12 + vib, -20 + vib * 0.4, 1.15, col, 0.95)
    # vibration arcs
    for k in range(n):
        ph = _phase(p, t, k * 0.22)
        rr = 4 + ph * 7
        cr.new_path()
        cr.arc(14, -18, rr, -1.2, 1.2)
        _stroke(cr, col, (0.55 - 0.4 * ph) * e, 1.2)
    # little held-note star
    _star(cr, 19, -25, 2.4 + 0.6 * w, t * 0.08)
    _fill(cr, col, 0.7)
    cr.restore()


def _speech_bubble(cr, t, col, level, p):
    w = _wave(p, t)
    e = _energy(level)
    n = p["n"]
    bob = math.sin(t * p["speed"] * 0.5 + p["rot"] * TAU) * 2.0 * p["sway"]
    cr.save()
    cr.translate(32 + _shake(p, t), 29 + p["yoff"] + bob)
    cr.scale(p["size"] * (1 + 0.05 * w), p["size"] * (1 - 0.04 * w))
    # tail, wiggling
    cr.new_path()
    cr.move_to(-10, 9)
    cr.line_to(-17 - 2 * w, 20 + 3 * w)
    cr.line_to(-4, 9)
    cr.close_path()
    _shape(cr, col, 0.16, 1.8, 0.9)
    # bubble
    _rrect(cr, -18, -16, 36, 26, 8)
    _shape(cr, col, 0.10, 2.0, 0.95)
    # three hopping dots
    for i in range(3):
        ph = _phase(p, t, i * 0.23)
        dx = -9 + i * 9
        dy = -3 - abs(math.sin(ph * TAU)) * 5
        _ell(cr, dx, dy, 2.8, 2.8 + 0.6 * w)
        _fill(cr, col, 0.45 + 0.5 * e)
    # little emphasis marks outside
    for k in range(n):
        ph = _phase(p, t, k * 0.19)
        a = math.sin(ph * TAU) * 0.5 + 0.5
        ang = -2.5 + k * 1.1
        _star(cr, 17 + 4 * math.cos(ang), -10 + 4 * math.sin(ang),
              1.1 + 1.4 * a, ang)
        _fill(cr, col, (0.25 + 0.6 * a) * e)
    cr.restore()


def _boombox(cr, t, col, level, p):
    w = _wave(p, t)
    e = _energy(level)
    n = p["n"] + 3
    cr.save()
    cr.translate(32 + _shake(p, t), 32 + p["yoff"])
    cr.scale(p["size"], p["size"])
    cr.rotate(math.sin(t * p["speed"] * 0.4) * 0.03 * p["sway"])
    # handle
    cr.new_path()
    cr.arc(0, -9, 9, math.pi, TAU)
    _stroke(cr, col, 0.85, 2.2)
    # body
    _rrect(cr, -19, -9, 38, 22, 3)
    _shape(cr, col, 0.12, 2.0, 0.95)
    # speakers
    for cx in (-10.0, 10.0):
        _ell(cr, cx, 2, 6.5, 6.5)
        _shape(cr, col, 0.22 + 0.25 * w * e, 1.6, 0.85)
        for rr in (2.6, 4.2):
            cr.new_path()
            cr.arc(cx, 2, rr, 0, TAU)
            _stroke(cr, col, 0.5 + 0.3 * e, 1.0)
        # pumping woofer
        _ell(cr, cx, 2, 1.6 + 1.2 * w, 1.6 + 1.2 * w)
        _fill(cr, col, 0.75)
    # cassette window
    _rrect(cr, -5, -6, 10, 5, 1)
    _shape(cr, col, 0.45, 1.0, 0.9)
    for k in range(2):
        _ell(cr, -2 + k * 4, -3.5, 1.2, 1.2)
        _stroke(cr, col, 0.9, 0.9)
    # equalizer bars
    bw = 30.0 / n
    for i in range(n):
        h = 2 + 7 * abs(math.sin(t * p["speed"] * 0.5 + i * 0.8 +
                                p["rot"] * TAU))
        _rrect(cr, -15 + i * bw, 11 - h, bw * 0.62, h, 0.5)
        _fill(cr, col, 0.35 + 0.55 * e)
    # feet
    cr.new_path()
    cr.move_to(-14, 13)
    cr.line_to(-15, 16)
    cr.move_to(14, 13)
    cr.line_to(15, 16)
    _stroke(cr, col, 0.7, 2.0)
    cr.restore()


def _squeaky_toy(cr, t, col, level, p):
    w = _wave(p, t)
    e = _energy(level)
    n = p["n"]
    cr.save()
    cr.translate(32 + _shake(p, t), 32 + p["yoff"])
    cr.scale(p["size"] * (1 + 0.18 * w), p["size"] * (1 - 0.15 * w))
    # ears
    for sx in (-9.0, 9.0):
        _ell(cr, sx, -12, 4, 4.5)
        _shape(cr, col, 0.25, 1.6, 0.9)
    # body
    _ell(cr, 0, 1, 15, 14)
    _shape(cr, col, 0.13, 2.2, 0.95)
    # eyes
    for sx in (-5.0, 5.0):
        _ell(cr, sx, -4, 2.2, 3.0)
        _fill(cr, col, 0.95)
    # mouth
    _ell(cr, 0, 4, 4, 1.2 + 4 * w * e)
    _fill(cr, col, 0.75)
    # blush dots
    for sx in (-9.0, 9.0):
        _ell(cr, sx, 3, 2.0, 1.4)
        _fill(cr, col, 0.35)
    # feet
    for sx in (-7.0, 7.0):
        _ell(cr, sx, 14, 4, 2.5)
        _fill(cr, col, 0.5)
    # squeak rays
    for k in range(n):
        ph = _phase(p, t, k * 0.25)
        cr.new_path()
        cr.arc(17, -1, 5 + ph * 8, -0.7, 0.7)
        _stroke(cr, col, (1 - ph) * 0.7 * e, 1.5)
    # little stars
    _star(cr, -17, -10, 2.0 + 0.8 * w, t * 0.1)
    _fill(cr, col, 0.6)
    cr.restore()


def _announcer_bell(cr, t, col, level, p):
    w = _wave(p, t)
    e = _energy(level)
    n = p["n"]
    sw = math.sin(t * p["speed"] * 0.5 + p["rot"] * TAU) * p["sway"]
    cr.save()
    cr.translate(32 + _shake(p, t), 32 + p["yoff"])
    cr.scale(p["size"], p["size"])
    cr.rotate(0.03 * sw)
    # torso
    cr.new_path()
    cr.move_to(-12, 22)
    cr.line_to(-8, 6)
    cr.line_to(8, 6)
    cr.line_to(12, 22)
    cr.close_path()
    _shape(cr, col, 0.10, 2.0, 0.85)
    # bow tie
    cr.new_path()
    cr.move_to(0, 9)
    cr.line_to(-6, 6.5)
    cr.line_to(-6, 11.5)
    cr.close_path()
    cr.move_to(0, 9)
    cr.line_to(6, 6.5)
    cr.line_to(6, 11.5)
    cr.close_path()
    _fill(cr, col, 0.85)
    # head
    _ell(cr, -2, -8, 8, 8)
    _shape(cr, col, 0.13, 2.0, 0.9)
    # hair tuft
    cr.new_path()
    cr.move_to(-5, -16)
    cr.curve_to(-2, -21, 3, -20, 4, -16)
    _stroke(cr, col, 0.9, 2.0)
    # eye
    _ell(cr, -5, -10, 1.7, 1.7)
    _fill(cr, col, 1.0)
    # mouth
    _ell(cr, -2, -3, 2.0, 1.0 + 3.0 * w * e)
    _fill(cr, col, 0.85)
    # raised arm
    cr.new_path()
    cr.move_to(6, 10)
    cr.line_to(13, 0)
    _stroke(cr, col, 0.9, 2.2)
    # bell, swinging
    cr.save()
    cr.translate(14, -5)
    cr.rotate(sw * 0.3)
    cr.new_path()
    cr.move_to(-4.5, 4)
    cr.curve_to(-4.5, -4, -2.5, -6.5, 0, -6.5)
    cr.curve_to(2.5, -6.5, 4.5, -4, 4.5, 4)
    cr.close_path()
    _shape(cr, col, 0.2, 1.6, 0.95)
    cr.new_path()
    cr.move_to(-5, 4)
    cr.line_to(5, 4)
    _stroke(cr, col, 1.0, 2.0)
    cr.new_path()
    cr.move_to(0, 4)
    cr.line_to(0, 6.5)
    _stroke(cr, col, 0.9, 1.2)
    _ell(cr, 0 + sw * 1.2, 7.2, 1.5, 1.5)
    _fill(cr, col, 0.9)
    cr.restore()
    # bell rings
    for k in range(n):
        ph = _phase(p, t, k * 0.25)
        cr.new_path()
        cr.arc(14, -5, 5 + ph * 9, -1.3, 0.5)
        _stroke(cr, col, (1 - ph) * 0.65 * e, 1.4)
    cr.restore()


# --- presets ----------------------------------------------------------------

_PRESETS = [
    {"speed": 0.55, "size": 1.00, "wave": 0, "n": 3, "jitter": 0.0,
     "sway": 1.0, "rot": 0.00, "yoff": 0.0},
    {"speed": 1.10, "size": 1.00, "wave": 0, "n": 4, "jitter": 0.8,
     "sway": 0.6, "rot": 0.13, "yoff": 0.0, "mirror": -1},
    {"speed": 0.30, "size": 1.16, "wave": 1, "n": 3, "jitter": 0.0,
     "sway": 1.3, "rot": 0.27, "yoff": -2.0},
    {"speed": 0.80, "size": 0.86, "wave": 2, "n": 5, "jitter": 1.4,
     "sway": 0.5, "rot": 0.41, "yoff": 3.0},
    {"speed": 0.45, "size": 1.05, "wave": 3, "n": 2, "jitter": 0.4,
     "sway": 1.6, "rot": 0.58, "yoff": 1.0, "mirror": -1},
    {"speed": 0.70, "size": 0.94, "wave": 4, "n": 5, "jitter": 1.0,
     "sway": 0.9, "rot": 0.72, "yoff": -3.0},
    {"speed": 0.40, "size": 1.10, "wave": 1, "n": 4, "jitter": 0.2,
     "sway": 1.1, "rot": 0.86, "yoff": 2.0, "mirror": -1},
]


def _build():
    out = []
    families = (
        ("mouth_flap", _mouth_flap),
        ("megaphone", _megaphone),
        ("radio", _radio),
        ("parrot", _parrot),
        ("rubber_chicken", _rubber_chicken),
        ("karaoke_mic", _karaoke_mic),
        ("tongue_wag", _tongue_wag),
        ("teeth_chatter", _teeth_chatter),
        ("duck_quack", _duck_quack),
        ("trombone", _trombone),
        ("opera_singer", _opera_singer),
        ("speech_bubble", _speech_bubble),
        ("boombox", _boombox),
        ("squeaky_toy", _squeaky_toy),
        ("announcer_bell", _announcer_bell),
    )
    for base, fn in families:
        for i, p in enumerate(_PRESETS):
            q = dict(p)
            q["name"] = "%s_%02d" % (base, i)
            out.append(_scene(fn, q))
    return out


SCENES = _build()


# --- self-test --------------------------------------------------------------

if __name__ == "__main__":
    import cairo

    W, H = 252, 64
    X0, Y0, X1, Y1 = 6, 4, 58, 60          # allowed drawing box
    col = (0.36, 0.76, 0.99)
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
    bad, blanks, leaked = [], [], []
    samples = 0
    for fn in SCENES:
        for t in (0, 7, 100, 1000):
            for lv in (0.0, 0.3, 1.0):
                samples += 1
                cr = cairo.Context(surf)
                cr.set_operator(cairo.OPERATOR_CLEAR)
                cr.paint()
                cr.set_operator(cairo.OPERATOR_OVER)
                fn(cr, t, col, lv)
                if getattr(fn, "last_exc", None) is not None:
                    bad.append((fn.__name__, t, lv, repr(fn.last_exc)))
                    continue
                surf.flush()
                data = bytes(surf.get_data())
                stride = surf.get_stride()
                inside = 0
                out = False
                for y in range(H):
                    row = y * stride
                    for x in range(W):
                        a = data[row + x * 4 + 3]
                        if a:
                            if X0 <= x < X1 and Y0 <= y < Y1:
                                inside += 1
                            else:
                                out = True
                if out:
                    leaked.append((fn.__name__, t, lv))
                if t == 100 and not inside:
                    blanks.append((fn.__name__, lv))
    print("scenes:", len(SCENES), "samples:", samples)
    print("exceptions:", len(bad), bad[:3])
    print("out-of-bounds:", len(leaked), leaked[:3])
    print("blank @ t=100:", len(blanks), blanks[:3])
    assert len(SCENES) >= 100
    assert not bad and not leaked and not blanks
    print("OK")
