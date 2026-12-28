"""Goofy listening-state animations for the floating voice pill.

Each scene draws inside x in [6, 58], y in [4, 60] (left icon area) using
only cairo primitives and `math`. Signature: fn(cr, t, col, level).

The _scene wrapper guarantees save/restore and swallows any exception so a
bad frame can never break the running voice loop.
"""
import math
import cairo

TAU = math.tau


def _clamp01(v):
    return 0.0 if v < 0.0 else 1.0 if v > 1.0 else v


def _ellipse(cr, cx, cy, rx, ry):
    """pycairo has no Context.ellipse: fake it with translate/scale/arc."""
    cr.save()
    cr.translate(cx, cy)
    cr.scale(rx, ry)
    cr.arc(0.0, 0.0, 1.0, 0.0, TAU)
    cr.restore()


def _rrect(cr, x, y, w, h, r):
    cr.new_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
    cr.close_path()


def _stroke(cr, col, a=1.0, w=2.2):
    cr.set_source_rgba(col[0], col[1], col[2], a)
    cr.set_line_width(w)
    cr.stroke()


def _fill(cr, col, a=1.0):
    cr.set_source_rgba(col[0], col[1], col[2], a)
    cr.fill()


def _shape(cr, col, fill_a, width, stroke_a=1.0):
    """Fill the current path, then stroke it."""
    cr.set_source_rgba(col[0], col[1], col[2], fill_a)
    cr.fill_preserve()
    cr.set_source_rgba(col[0], col[1], col[2], stroke_a)
    cr.set_line_width(width)
    cr.stroke()


def _star(cr, x, y, r):
    cr.new_path()
    for i in range(8):
        a = i * math.pi / 4.0 - math.pi / 2.0
        rr = r if i % 2 == 0 else r * 0.38
        px, py = x + rr * math.cos(a), y + rr * math.sin(a)
        if i == 0:
            cr.move_to(px, py)
        else:
            cr.line_to(px, py)
    cr.close_path()


def _note(cr, x, y, s, col, a):
    """One cartoon musical note (head, stem, flag)."""
    cr.save()
    cr.translate(x, y)
    cr.scale(s, s)
    cr.rotate(-0.28)
    _ellipse(cr, 0.0, 0.0, 3.2, 2.4)
    _fill(cr, col, a)
    cr.new_path()
    cr.move_to(2.7, -0.9)
    cr.line_to(2.7, -13.0)
    cr.move_to(2.7, -13.0)
    cr.curve_to(7.5, -13.0, 9.0, -8.5, 5.8, -6.5)
    _stroke(cr, col, a, 1.6)
    cr.restore()


def _scene(fn):
    """Save/restore around every scene and never let it raise."""
    def wrapped(cr, t, col, level):
        cr.save()
        cr.new_path()
        try:
            fn(cr, t, col, _clamp01(float(level)))
        except Exception:
            pass
        finally:
            cr.restore()
            cr.new_path()
    wrapped.__name__ = fn.__name__
    wrapped.__doc__ = fn.__doc__
    wrapped.__wrapped__ = fn
    return wrapped


# --------------------------------------------------------------------------

@_scene
def giant_ear(cr, t, col, level):
    """Giant ear with wiggling lobes; sound waves pour into it."""
    cx, cy = 29.0, 32.0 + math.sin(t * 0.08) * 1.5
    for k in range(3):
        ph = (t * 0.022 + k * 0.33) % 1.0
        r = 5.0 + ph * 13.0
        a = (1.0 - ph) * (0.25 + 0.75 * level)
        cr.new_path()
        cr.arc(cx, cy, r, -1.15, 1.15)
        _stroke(cr, col, a, 2.0)
    _ellipse(cr, cx, cy, 15.0, 21.0)
    _shape(cr, col, 0.18, 3.0)
    _ellipse(cr, cx - 1.0, cy - 1.0, 7.0, 13.0)
    _stroke(cr, col, 0.7, 1.6)
    cr.new_path()
    cr.arc(cx - 1.0, cy - 1.0, 4.0, -2.5, 0.6)
    _stroke(cr, col, 0.5, 1.4)
    wig = math.sin(t * 0.4) * 3.0 * (0.4 + 0.6 * level)
    _ellipse(cr, cx - 11.5 + wig, cy + 16.0, 4.5, 5.0)
    _fill(cr, col, 0.9)


@_scene
def radar_sweep(cr, t, col, level):
    """Radar scope with a spinning sweep and blips."""
    cx, cy, R = 32.0, 33.0, 20.0
    cr.new_path()
    cr.arc(cx, cy, R, 0, TAU)
    _stroke(cr, col, 0.4, 2.0)
    cr.new_path()
    for r in (R * 0.64, R * 0.32):
        cr.move_to(cx + r, cy)
        cr.arc(cx, cy, r, 0, TAU)
    cr.move_to(cx - R, cy)
    cr.line_to(cx + R, cy)
    cr.move_to(cx, cy - R)
    cr.line_to(cx, cy + R)
    _stroke(cr, col, 0.16, 1.0)
    ang = -t * 0.05 - math.pi / 2.0
    cr.new_path()
    cr.move_to(cx, cy)
    cr.arc(cx, cy, R, ang - 0.75, ang)
    cr.close_path()
    _fill(cr, col, 0.2 + 0.15 * level)
    cr.new_path()
    cr.move_to(cx, cy)
    cr.line_to(cx + R * math.cos(ang), cy + R * math.sin(ang))
    _stroke(cr, col, 1.0, 2.0)
    for a, r in ((0.4, 13.0), (2.4, 8.5), (-1.5, 16.0)):
        glow = max(0.0, math.cos((ang - a) % TAU)) ** 6
        if glow > 0.06:
            cr.new_path()
            cr.arc(cx + r * math.cos(a), cy + r * math.sin(a), 2.4, 0, TAU)
            _fill(cr, col, glow * (0.4 + 0.6 * level))
    cr.new_path()
    cr.arc(cx, cy, 2.0, 0, TAU)
    _fill(cr, col, 1.0)


@_scene
def antenna_boing(cr, t, col, level):
    """A little head with two boinging antennae."""
    by = 50.0 + math.sin(t * 0.12) * 1.5
    _ellipse(cr, 32.0, by, 13.0, 8.0)
    _shape(cr, col, 0.16, 2.2)
    for ex in (27.0, 37.0):
        cr.new_path()
        cr.arc(ex, by - 1.0, 1.6, 0, TAU)
        _fill(cr, col, 0.95)
    amp = 3.0 + 7.0 * level
    for side in (-1, 1):
        ph = math.sin(t * 0.42 + (0.0 if side < 0 else 1.4))
        tx = 32.0 + side * (8.0 + 3.0 * ph)
        ty = 16.0 + amp * ph * 0.5
        cr.new_path()
        cr.move_to(32.0 + side * 6.0, by - 6.0)
        cr.curve_to(32.0 + side * 7.0, by - 16.0,
                    tx + side * 2.0, ty + 10.0, tx, ty)
        _stroke(cr, col, 0.95, 2.4)
        cr.new_path()
        cr.arc(tx, ty, 3.0 + 3.0 * level, 0, TAU)
        _shape(cr, col, 0.25 + 0.35 * level, 1.8)


@_scene
def satellite_dish(cr, t, col, level):
    """Dish scanning the sky, ringing with signal."""
    ang = -0.55 + 0.1 * math.sin(t * 0.05) + 0.2 * level
    cr.save()
    cr.translate(30.0, 36.0)
    cr.rotate(ang)
    cr.new_path()
    cr.move_to(-12.0, 15.0)
    cr.line_to(-12.0, 20.0)
    cr.move_to(12.0, 15.0)
    cr.line_to(12.0, 20.0)
    cr.move_to(0.0, 17.0)
    cr.line_to(0.0, 21.0)
    _stroke(cr, col, 0.65, 1.8)
    cr.save()
    cr.scale(15.0, 17.0)
    cr.arc(0.0, 0.0, 1.0, 0.0, math.pi)
    cr.restore()
    cr.set_source_rgba(col[0], col[1], col[2], 0.18)
    cr.fill_preserve()
    _stroke(cr, col, 1.0, 2.6)
    cr.new_path()
    cr.move_to(0.0, 0.0)
    cr.line_to(0.0, -13.0)
    _stroke(cr, col, 0.9, 1.6)
    cr.new_path()
    cr.arc(0.0, -14.0, 2.5, 0, TAU)
    _fill(cr, col, 1.0)
    for k in range(3):
        ph = (t * 0.02 + k * 0.3) % 1.0
        r = 4.0 + ph * 9.0 + 2.0 * level
        a = (1.0 - ph) * (0.3 + 0.7 * level)
        cr.new_path()
        cr.arc(0.0, -14.0, r, -math.pi / 2.0 - 0.8, -math.pi / 2.0 + 0.8)
        _stroke(cr, col, a, 1.7)
    cr.restore()


@_scene
def periscope(cr, t, col, level):
    """Periscope peeking around, eye on the prowl."""
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    top = 27.0 + math.sin(t * 0.06) * 1.2
    _ellipse(cr, 36.0, 56.0, 9.0, 2.4)
    _fill(cr, col, 0.55)
    cr.new_path()
    cr.move_to(36.0, 56.0)
    cr.line_to(36.0, top)
    cr.line_to(25.0, top)
    cr.set_source_rgba(col[0], col[1], col[2], 0.22)
    cr.set_line_width(9.0)
    cr.stroke()
    cr.set_source_rgba(col[0], col[1], col[2], 1.0)
    cr.set_line_width(5.0)
    cr.stroke()
    _ellipse(cr, 25.0, top, 7.0, 6.0)
    _shape(cr, col, 0.14, 2.0)
    if (t % 90) < 5:
        cr.new_path()
        cr.move_to(21.0, top)
        cr.line_to(29.0, top)
        _stroke(cr, col, 1.0, 1.8)
    else:
        px = 25.0 + math.sin(t * 0.07) * 2.2
        cr.new_path()
        cr.arc(px, top, 2.1, 0, TAU)
        _fill(cr, col, 1.0)
    for k in range(2):
        ph = (t * 0.03 + k * 0.5) % 1.0
        r = 9.0 + ph * 7.0
        a = (1.0 - ph) * (0.3 + 0.7 * level)
        cr.new_path()
        cr.arc(25.0, top, r, math.pi - 0.55, math.pi + 0.55)
        _stroke(cr, col, a, 1.6)


@_scene
def dog_ear_flop(cr, t, col, level):
    """Puppy head, ears flapping with excitement."""
    bob = math.sin(t * 0.14) * 1.6
    hx, hy = 32.0, 36.0 + bob
    flop = math.sin(t * 0.35) * (0.18 + 0.35 * level)
    for side in (-1, 1):
        cr.save()
        cr.translate(hx + side * 10.0, hy - 2.0)
        cr.rotate(side * (0.5 + flop))
        _ellipse(cr, 0.0, 7.0, 5.5, 12.0)
        _shape(cr, col, 0.28, 2.0)
        cr.restore()
    _ellipse(cr, hx, hy, 14.0, 13.0)
    _shape(cr, col, 0.16, 2.4)
    _ellipse(cr, hx, hy + 7.0, 8.0, 5.5)
    _stroke(cr, col, 0.5, 1.8)
    _ellipse(cr, hx, hy + 4.0, 3.0, 2.2)
    _fill(cr, col, 1.0)
    for ex in (-5.0, 5.0):
        if (t % 110) < 5:
            cr.new_path()
            cr.move_to(hx + ex - 2.0, hy - 4.0)
            cr.line_to(hx + ex + 2.0, hy - 4.0)
            _stroke(cr, col, 1.0, 1.6)
        else:
            cr.new_path()
            cr.arc(hx + ex, hy - 4.0, 1.8, 0, TAU)
            _fill(cr, col, 1.0)
    cr.new_path()
    cr.arc(hx, hy + 8.0, 2.6, 0.3, math.pi - 0.3)
    _stroke(cr, col, 0.9, 1.6)
    for k in range(2):
        ph = (t * 0.03 + k * 0.5) % 1.0
        r = 5.0 + ph * 6.0
        a = (1.0 - ph) * (0.2 + 0.8 * level)
        cr.new_path()
        cr.arc(49.0, 26.0, r, -0.9, 0.9)
        _stroke(cr, col, a, 1.5)


@_scene
def cat_ear_twitch(cr, t, col, level):
    """Cat ears swivelling toward the sound."""
    bob = math.sin(t * 0.1)
    hx, hy = 32.0, 38.0 + bob
    tw = math.sin(t * 0.5) * (0.06 + 0.22 * level)
    for side in (-1, 1):
        cr.save()
        cr.translate(hx + side * 7.0, hy - 7.0)
        cr.rotate(side * tw)
        cr.new_path()
        cr.move_to(-7.0, 2.0)
        cr.line_to(0.0, -17.0)
        cr.line_to(7.0, 2.0)
        cr.close_path()
        _shape(cr, col, 0.22, 2.2)
        cr.new_path()
        cr.move_to(-3.5, -1.0)
        cr.line_to(0.0, -11.0)
        cr.line_to(3.5, -1.0)
        cr.close_path()
        _stroke(cr, col, 0.6, 1.4)
        cr.restore()
    _ellipse(cr, hx, hy, 12.0, 11.5)
    _shape(cr, col, 0.14, 2.4)
    for ex in (-4.5, 4.5):
        _ellipse(cr, hx + ex, hy - 2.0, 1.2, 2.6)
        _fill(cr, col, 1.0)
    cr.new_path()
    cr.move_to(hx - 2.4, hy + 3.0)
    cr.line_to(hx + 2.4, hy + 3.0)
    cr.line_to(hx, hy + 5.0)
    cr.close_path()
    _fill(cr, col, 0.9)
    cr.new_path()
    cr.arc(hx, hy + 6.0, 2.2, 0.35, math.pi - 0.35)
    _stroke(cr, col, 0.8, 1.3)
    for side in (-1, 1):
        for k in range(3):
            y = hy + 1.0 + k * 2.5
            cr.new_path()
            cr.move_to(hx + side * 7.0, y)
            cr.line_to(hx + side * (16.0 - k * 1.2), y - 1.5 + k * 1.5)
            _stroke(cr, col, 0.5, 1.0)
    for k in range(2):
        ph = (t * 0.03 + k * 0.5) % 1.0
        r = 4.0 + ph * 5.0
        a = (1.0 - ph) * (0.2 + 0.8 * level)
        cr.new_path()
        cr.arc(43.0, 23.0, r, -0.7, 0.7)
        _stroke(cr, col, a, 1.4)


@_scene
def sound_net(cr, t, col, level):
    """A butterfly net scooping up stray sound dots."""
    cx, cy, R = 28.0, 26.0, 13.0
    wob = math.sin(t * 0.25) * 1.2 + level * 2.0 * math.sin(t * 0.8)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.new_path()
    cr.move_to(cx + R * 0.72, cy + R * 0.72)
    cr.line_to(48.0, 54.0)
    _stroke(cr, col, 1.0, 3.0)
    _ellipse(cr, cx, cy, R + wob, R - wob * 0.5)
    _stroke(cr, col, 0.5, 2.2)
    cr.save()
    _ellipse(cr, cx, cy, R - 1.0, R - 1.0)
    cr.clip()
    cr.new_path()
    for k in range(-2, 3):
        o = k * 6.0
        cr.move_to(cx - R, cy + o - R * 0.3)
        cr.line_to(cx + R, cy + o + R * 0.3)
        cr.move_to(cx + o - R * 0.3, cy - R)
        cr.line_to(cx + o + R * 0.3, cy + R)
    _stroke(cr, col, 0.3, 1.0)
    cr.restore()
    for k in range(4):
        ph = (t * 0.012 + k * 0.27) % 1.0
        u = 1.0 - ph
        x0, y0 = 54.0, 11.0 + k * 8.0
        x = x0 + (cx - x0) * u
        y = y0 + (cy - y0) * u
        a = (0.25 + 0.75 * level) * (0.35 + 0.65 * ph)
        cr.new_path()
        cr.arc(x, y, 1.6 + level, 0, TAU)
        _fill(cr, col, a)
    cr.new_path()
    cr.arc(cx + wob, cy + R * 0.2, 2.0, 0, TAU)
    _fill(cr, col, 0.3 + 0.7 * level)


@_scene
def bat_listening(cr, t, col, level):
    """Bat with huge ears, eyes shut, echolocating."""
    bob = math.sin(t * 0.09) * 1.2
    hx, hy = 32.0, 36.0 + bob
    tw = math.sin(t * 0.55) * (0.05 + 0.2 * level)
    for side in (-1, 1):
        cr.save()
        cr.translate(hx + side * 8.0, hy - 6.0)
        cr.rotate(side * (0.25 + tw))
        cr.new_path()
        cr.move_to(-5.0, 2.0)
        cr.curve_to(-9.0, -8.0, -3.0, -21.0, 0.0, -24.0)
        cr.curve_to(4.0, -18.0, 6.0, -6.0, 5.0, 2.0)
        cr.close_path()
        _shape(cr, col, 0.25, 2.2)
        cr.new_path()
        cr.move_to(-2.5, -1.0)
        cr.curve_to(-4.5, -7.0, -2.0, -15.0, 0.0, -18.0)
        cr.curve_to(2.0, -13.0, 3.0, -5.0, 2.5, -1.0)
        _stroke(cr, col, 0.5, 1.2)
        cr.restore()
    _ellipse(cr, hx, hy, 12.0, 11.0)
    _shape(cr, col, 0.14, 2.4)
    for ex in (-4.5, 4.5):
        cr.new_path()
        cr.arc(hx + ex, hy - 3.0, 2.2, 0.2, math.pi - 0.2)
        _stroke(cr, col, 0.95, 1.6)
    cr.new_path()
    cr.arc(hx, hy + 3.0, 3.5, 0.25, math.pi - 0.25)
    _stroke(cr, col, 0.9, 1.6)
    for side in (-1, 1):
        cr.new_path()
        cr.move_to(hx + side * 2.0, hy + 4.5)
        cr.line_to(hx + side * 2.0, hy + 7.5)
        cr.close_path()
        _fill(cr, col, 0.9)
    for k in range(3):
        ph = (t * 0.025 + k * 0.33) % 1.0
        r = 4.0 + ph * 9.0
        a = (1.0 - ph) * (0.25 + 0.75 * level)
        cr.new_path()
        cr.arc(20.0, 42.0, r, 2.0, 4.3)
        _stroke(cr, col, a, 1.6)


@_scene
def stethoscope(cr, t, col, level):
    """Stethoscope with a heartbeat pulse."""
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.new_path()
    cr.move_to(22.0, 11.0)
    cr.curve_to(22.0, 22.0, 27.0, 26.0, 32.0, 31.0)
    cr.move_to(42.0, 11.0)
    cr.curve_to(42.0, 22.0, 37.0, 26.0, 32.0, 31.0)
    _stroke(cr, col, 0.9, 2.2)
    cr.new_path()
    cr.move_to(32.0, 31.0)
    cr.curve_to(32.0, 38.0, 35.0, 39.0, 36.0, 42.0)
    _stroke(cr, col, 0.9, 2.2)
    for ex in (22.0, 42.0):
        cr.new_path()
        cr.arc(ex, 10.0, 2.8, 0, TAU)
        _fill(cr, col, 1.0)
    beat = 1.0 + (0.12 + 0.3 * level) * math.sin(t * 0.25)
    _ellipse(cr, 36.0, 44.0, 7.0 * beat, 6.0 * beat)
    _shape(cr, col, 0.18, 2.2)
    _ellipse(cr, 36.0, 44.0, 3.0, 2.6)
    _stroke(cr, col, 0.8, 1.4)
    for k in range(2):
        ph = (t * 0.018 + k * 0.5) % 1.0
        r = 8.0 + ph * 5.0
        a = (1.0 - ph) * (0.25 + 0.75 * level)
        cr.new_path()
        cr.arc(36.0, 44.0, r, 0, TAU)
        _stroke(cr, col, a, 1.6)


@_scene
def wizard_hat(cr, t, col, level):
    """Wizard hat with a bent tip catching sound, stars twinkling."""
    sway = math.sin(t * 0.1) * (2.0 + 5.0 * level)
    cr.new_path()
    cr.move_to(10.0, 46.0)
    cr.curve_to(20.0, 42.0, 44.0, 42.0, 54.0, 46.0)
    _stroke(cr, col, 0.9, 3.0)
    cr.new_path()
    cr.move_to(14.0, 44.0)
    cr.curve_to(20.0, 30.0, 27.0, 17.0, 34.0 + sway * 0.4, 11.0)
    cr.curve_to(38.0 + sway * 0.8, 7.0, 44.0 + sway, 11.0, 41.0 + sway, 17.0)
    cr.curve_to(37.0, 24.0, 42.0, 34.0, 50.0, 44.0)
    cr.close_path()
    _shape(cr, col, 0.15, 2.4)
    cr.new_path()
    cr.move_to(16.0, 41.0)
    cr.curve_to(26.0, 38.0, 38.0, 38.0, 48.0, 41.0)
    _stroke(cr, col, 0.55, 1.4)
    for k, (sx, sy, sr) in enumerate(((16.0, 20.0, 3.0), (49.0, 30.0, 2.5), (25.0, 11.0, 2.0))):
        a = (0.4 + 0.6 * level) * (0.45 + 0.55 * math.sin(t * 0.18 + k * 2.1))
        _star(cr, sx, sy, sr)
        _fill(cr, col, max(0.0, a))
    for k in range(2):
        ph = (t * 0.03 + k * 0.5) % 1.0
        r = 4.0 + ph * 3.0
        a = (1.0 - ph) * (0.25 + 0.75 * level)
        cr.new_path()
        cr.arc(42.0 + sway, 16.0, r, -0.9, 0.9)
        _stroke(cr, col, a, 1.4)


@_scene
def mic_face(cr, t, col, level):
    """Microphone with a goofy face; mouth opens with your voice."""
    bob = math.sin(t * 0.15)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.new_path()
    cr.move_to(32.0, 43.0)
    cr.line_to(32.0, 54.0)
    cr.move_to(24.0, 54.0)
    cr.line_to(40.0, 54.0)
    _stroke(cr, col, 0.8, 2.2)
    cr.new_path()
    cr.move_to(26.0, 43.0)
    cr.curve_to(27.0, 39.5, 37.0, 39.5, 38.0, 43.0)
    _stroke(cr, col, 0.6, 1.6)
    _ellipse(cr, 32.0, 28.0 + bob, 10.0 + level, 14.0)
    _shape(cr, col, 0.16, 2.4)
    for gy in (19.0, 22.5):
        cr.new_path()
        cr.move_to(25.0, gy + bob)
        cr.line_to(39.0, gy + bob)
        _stroke(cr, col, 0.4, 1.2)
    for ex in (28.0, 36.0):
        if (t % 72) < 5:
            cr.new_path()
            cr.move_to(ex - 2.0, 29.0 + bob)
            cr.line_to(ex + 2.0, 29.0 + bob)
            _stroke(cr, col, 1.0, 1.6)
        else:
            cr.new_path()
            cr.arc(ex, 29.0 + bob, 1.9, 0, TAU)
            _fill(cr, col, 1.0)
    _ellipse(cr, 32.0, 35.0 + bob, 3.6, 1.0 + 3.6 * level)
    _fill(cr, col, 0.95)
    if level > 0.5:
        for ex in (20.0, 44.0):
            cr.new_path()
            cr.arc(ex, 24.0 + bob, 4.0 + 3.0 * level, 0, TAU)
            _stroke(cr, col, 0.35, 1.2)


@_scene
def musical_notes(cr, t, col, level):
    """Sound waves as musical notes floating upward."""
    for k in range(4):
        ph = (t * 0.012 + k * 0.25) % 1.0
        x = 16.0 + k * 8.0 + math.sin(t * 0.05 + k * 1.7) * 2.0
        y = 56.0 - ph * 34.0
        a = math.sin(ph * math.pi) * (0.45 + 0.55 * level)
        _note(cr, x, y, 0.85 + 0.25 * level, col, a)
    for k in range(2):
        r = 3.0 + k * 2.5 + 2.0 * level * (0.5 + 0.5 * math.sin(t * 0.3))
        cr.new_path()
        cr.arc(32.0, 56.0, r, math.pi + 0.35, TAU - 0.35)
        _stroke(cr, col, 0.3 + 0.3 * level, 1.4)


@_scene
def robot_ears(cr, t, col, level):
    """Robot head with blinking ear lights."""
    bob = math.sin(t * 0.12) * 0.8
    cr.new_path()
    cr.move_to(32.0, 22.0 + bob)
    cr.line_to(32.0, 12.0 + bob)
    _stroke(cr, col, 0.9, 1.8)
    cr.new_path()
    cr.arc(32.0, 11.0 + bob, 2.4, 0, TAU)
    _fill(cr, col, 0.45 + 0.55 * (0.5 + 0.5 * math.sin(t * 0.4)))
    _rrect(cr, 19.0, 24.0 + bob, 26.0, 26.0, 6.0)
    _shape(cr, col, 0.12, 2.2)
    for i, ex in enumerate((17.0, 47.0)):
        b = 0.5 + 0.5 * math.sin(t * 0.35 + i * math.pi)
        _ellipse(cr, ex, 36.0 + bob, 5.5, 5.5)
        _shape(cr, col, 0.2, 2.0)
        cr.new_path()
        cr.arc(ex, 36.0 + bob, 1.8 + 1.2 * level * b, 0, TAU)
        _fill(cr, col, 0.25 + 0.75 * b * (0.3 + 0.7 * level))
    blink = (t % 80) < 6
    for ex in (27.0, 37.0):
        if blink or (t % 80) < 9:
            cr.new_path()
            cr.move_to(ex - 2.5, 34.0 + bob)
            cr.line_to(ex + 2.5, 34.0 + bob)
            _stroke(cr, col, 1.0, 1.8)
        else:
            cr.new_path()
            cr.arc(ex, 34.0 + bob, 2.2, 0, TAU)
            _fill(cr, col, 1.0)
    cr.new_path()
    for i in range(4):
        mx = 26.0 + i * 4.0
        cr.move_to(mx, 43.0 + bob)
        cr.line_to(mx, 46.0 + bob)
    _stroke(cr, col, 0.7, 1.4)


@_scene
def sonar_sub(cr, t, col, level):
    """Little submarine pinging sonar, bubbles rising."""
    for k in range(3):
        ph = (t * 0.02 + k * 0.33) % 1.0
        r = 4.0 + ph * 9.0
        a = (1.0 - ph) * (0.25 + 0.75 * level)
        cr.new_path()
        cr.arc(20.0, 41.0, r, 0, TAU)
        _stroke(cr, col, a, 1.6)
    for k in range(4):
        ph = (t * 0.01 + k * 0.24) % 1.0
        bx = 48.0 + k * 2.0 + math.sin(t * 0.13 + k) * 1.2
        by = 46.0 - ph * 28.0
        cr.new_path()
        cr.arc(bx, by, 1.0 + (k % 2) * 0.8, 0, TAU)
        _stroke(cr, col, 0.5 * (1.0 - ph) + 0.15, 1.0)
    cr.new_path()
    cr.move_to(50.0, 41.0)
    cr.line_to(56.0, 36.0)
    cr.move_to(50.0, 41.0)
    cr.line_to(56.0, 41.0)
    cr.move_to(50.0, 41.0)
    cr.line_to(56.0, 46.0)
    _stroke(cr, col, 0.85, 1.8)
    _ellipse(cr, 33.0, 41.0, 17.0, 8.0)
    _shape(cr, col, 0.18, 2.2)
    _rrect(cr, 36.0, 27.0, 10.0, 14.0, 4.0)
    _shape(cr, col, 0.25, 2.0)
    cr.new_path()
    cr.move_to(43.0, 27.0)
    cr.line_to(43.0, 16.0)
    cr.move_to(41.0, 16.0)
    cr.line_to(45.0, 16.0)
    _stroke(cr, col, 0.9, 1.6)
    _ellipse(cr, 27.0, 41.0, 3.5, 3.5)
    _stroke(cr, col, 0.9, 1.8)
    cr.new_path()
    cr.move_to(27.0, 37.5)
    cr.line_to(27.0, 44.5)
    cr.move_to(23.5, 41.0)
    cr.line_to(30.5, 41.0)
    _stroke(cr, col, 0.6, 1.0)


@_scene
def tuning_fork(cr, t, col, level):
    """Tuning fork buzzing, waves radiating from both sides."""
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    vib = math.sin(t * 0.9) * (0.6 + 3.4 * level)
    lx, rx = 24.0 + vib, 40.0 - vib
    cr.new_path()
    cr.move_to(lx, 12.0)
    cr.line_to(lx, 27.0)
    cr.curve_to(lx, 35.0, rx, 35.0, rx, 27.0)
    cr.line_to(rx, 12.0)
    _stroke(cr, col, 1.0, 3.0)
    cr.new_path()
    cr.move_to(32.0, 33.0)
    cr.line_to(32.0, 52.0)
    _stroke(cr, col, 0.9, 2.4)
    _ellipse(cr, 32.0, 54.0, 7.0, 2.2)
    _fill(cr, col, 0.5)
    for k in range(3):
        ph = (t * 0.025 + k * 0.33) % 1.0
        r = 9.0 + ph * 10.0
        a = (1.0 - ph) * (0.2 + 0.8 * level)
        for a0, a1 in ((-0.75, 0.75), (math.pi - 0.75, math.pi + 0.75)):
            cr.new_path()
            cr.arc(32.0, 24.0, r, a0, a1)
            _stroke(cr, col, a, 1.6)
    for side in (-1, 1):
        cr.new_path()
        cr.arc(32.0 + side * 14.0, 20.0, 4.0, 0.4, 2.7)
        _stroke(cr, col, 0.35 + 0.4 * level, 1.3)


# --------------------------------------------------------------------------
# Comedy specials: slapstick listening gags

@_scene
def gossip_ear_spring(cr, t, col, level):
    """Gossipy neighbour ear bouncing on a doorbell spring."""
    top = 37.0 + math.sin(t * 0.25) * 2.0
    cr.new_path()
    for i in range(25):
        u = i / 24.0
        sx = 32.0 + math.sin(u * math.pi * 5.0 + t * 0.16) * (6.0 - 1.5 * u)
        sy = 56.0 + (top - 56.0) * u
        if i == 0:
            cr.move_to(sx, sy)
        else:
            cr.line_to(sx, sy)
    _stroke(cr, col, 0.8, 1.5)
    _ellipse(cr, 32.0, 56.5, 8.0, 2.0)
    _fill(cr, col, 0.5)
    lean = math.sin(t * 0.3) * 0.18
    cr.save()
    cr.translate(32.0, 24.0)
    cr.rotate(lean)
    _ellipse(cr, 0.0, 0.0, 13.0, 15.0)
    _shape(cr, col, 0.18, 2.6)
    _ellipse(cr, -1.0, -1.0, 6.0, 9.0)
    _stroke(cr, col, 0.6, 1.5)
    cr.new_path()
    cr.arc(-4.0, -2.0, 2.4, 0, TAU)
    _stroke(cr, col, 0.95, 1.5)
    cr.new_path()
    cr.arc(-3.0, -2.0, 1.0, 0, TAU)
    _fill(cr, col, 1.0)
    cr.new_path()
    cr.move_to(-8.0, -6.0)
    cr.line_to(-3.0, -7.5)
    _stroke(cr, col, 0.8, 1.3)
    mouth = 1.0 + 2.2 * level + 0.5 * math.sin(t * 1.1)
    _ellipse(cr, -1.0, 8.0, 4.0, max(0.8, mouth))
    _fill(cr, col, 0.95)
    cr.new_path()
    cr.move_to(-5.0, 6.5)
    cr.line_to(3.0, 6.5)
    _stroke(cr, col, 0.9, 1.2)
    cr.restore()
    for k in range(2):
        ph = (t * 0.03 + k * 0.5) % 1.0
        r = 5.0 + ph * 7.0
        a = (1.0 - ph) * (0.25 + 0.75 * level)
        cr.new_path()
        cr.arc(45.0, 28.0, r, -0.8, 0.8)
        _stroke(cr, col, a, 1.6)


@_scene
def tin_can_phone(cr, t, col, level):
    """Two tin cans and a saggy string buzzing with voice."""
    for cx, cy, rot in ((14.0, 20.0, -0.35), (48.0, 17.0, 0.4)):
        cr.save()
        cr.translate(cx, cy)
        cr.rotate(rot)
        _rrect(cr, -5.0, -6.0, 10.0, 12.0, 2.5)
        _shape(cr, col, 0.22, 2.0)
        _ellipse(cr, 0.0, -6.0, 4.5, 1.8)
        _stroke(cr, col, 0.8, 1.3)
        cr.restore()
    x0, y0 = 15.5, 25.5
    x1, y1 = 46.5, 23.0
    qx = 32.0
    qy = 38.0 + math.sin(t * 0.2) * 2.0
    cr.new_path()
    cr.move_to(x0, y0)
    cr.curve_to(qx, qy, qx, qy, x1, y1)
    cr.set_source_rgba(col[0], col[1], col[2], 0.7)
    cr.set_line_width(1.4)
    cr.stroke()
    for k in range(3):
        u = (t * 0.013 + k / 3.0) % 1.0
        uu = 1.0 - u
        px = uu * uu * x0 + 2.0 * uu * u * qx + u * u * x1
        py = uu * uu * y0 + 2.0 * uu * u * qy + u * u * y1
        cr.new_path()
        cr.arc(px, py, 1.8 + level * 1.5, 0, TAU)
        _fill(cr, col, 0.3 + 0.7 * level)
    for k in range(2):
        r = 4.0 + k * 2.5 + 2.0 * level * (0.5 + 0.5 * math.sin(t * 0.4))
        cr.new_path()
        cr.arc(50.0, 15.0, r, -0.9, 0.9)
        _stroke(cr, col, 0.35 + 0.4 * level, 1.4)


@_scene
def cat_dish(cr, t, col, level):
    """Cat wearing a satellite dish, scanning for snacks."""
    bob = math.sin(t * 0.12) * 1.5
    tilt = 0.12 * math.sin(t * 0.2) + 0.15 * level * math.sin(t * 0.8)
    cr.save()
    cr.translate(30.0, 23.0)
    cr.rotate(-0.5 + tilt)
    cr.save()
    cr.scale(10.0, 11.0)
    cr.arc(0.0, 0.0, 1.0, 0.0, math.pi)
    cr.restore()
    cr.set_source_rgba(col[0], col[1], col[2], 0.18)
    cr.fill_preserve()
    _stroke(cr, col, 1.0, 2.2)
    cr.new_path()
    cr.move_to(0.0, 0.0)
    cr.line_to(0.0, -9.0)
    _stroke(cr, col, 0.9, 1.4)
    cr.new_path()
    cr.arc(0.0, -10.0, 2.0, 0, TAU)
    _fill(cr, col, 1.0)
    for k in range(2):
        ph = (t * 0.025 + k * 0.5) % 1.0
        r = 3.0 + ph * 4.0 + level
        cr.new_path()
        cr.arc(0.0, -10.0, r, -math.pi / 2 - 0.7, -math.pi / 2 + 0.7)
        _stroke(cr, col, (1.0 - ph) * (0.3 + 0.7 * level), 1.3)
    cr.restore()
    tw = 0.08 * math.sin(t * 0.4) * (0.4 + level)
    for side in (-1, 1):
        cr.save()
        cr.translate(32.0 + side * 7.0, 36.0 + bob)
        cr.rotate(side * (0.12 + tw))
        cr.new_path()
        cr.move_to(-6.0, 2.0)
        cr.line_to(0.0, -14.0)
        cr.line_to(6.0, 2.0)
        cr.close_path()
        _shape(cr, col, 0.22, 2.0)
        cr.restore()
    _ellipse(cr, 32.0, 43.0 + bob, 12.0, 10.5)
    _shape(cr, col, 0.14, 2.4)
    for ex in (-4.5, 4.5):
        cr.new_path()
        cr.arc(32.0 + ex, 41.0 + bob, 2.0, 0, TAU)
        _fill(cr, col, 1.0)
    cr.new_path()
    cr.move_to(30.0, 45.0 + bob)
    cr.line_to(34.0, 45.0 + bob)
    cr.line_to(32.0, 47.0 + bob)
    cr.close_path()
    _fill(cr, col, 0.9)
    cr.new_path()
    cr.arc(32.0, 48.0 + bob, 2.2, 0.3, math.pi - 0.3)
    _stroke(cr, col, 0.8, 1.2)


@_scene
def sneaky_ear_legs(cr, t, col, level):
    """Giant ear tiptoeing around, shifty-eyed."""
    sneak = 0.25 * math.sin(t * 0.18)
    y = 28.0 + math.sin(t * 0.36) * 1.5
    for side in (-1, 1):
        step = math.sin(t * 0.45 + (0.0 if side < 0 else math.pi)) * 4.0
        cr.new_path()
        cr.move_to(32.0 + side * 5.0, y + 17.0)
        cr.line_to(32.0 + side * 7.0 + step, 54.0)
        _stroke(cr, col, 0.9, 2.1)
        _ellipse(cr, 32.0 + side * 7.0 + step, 55.0, 3.0, 1.3)
        _fill(cr, col, 0.9)
    cr.save()
    cr.translate(32.0, y)
    cr.rotate(sneak)
    _ellipse(cr, 0.0, 0.0, 13.0, 18.0)
    _shape(cr, col, 0.18, 2.6)
    _ellipse(cr, -1.0, -1.0, 6.0, 11.0)
    _stroke(cr, col, 0.55, 1.4)
    for ex in (-5.0, 4.0):
        _ellipse(cr, ex, -4.0, 3.0, 3.2)
        _stroke(cr, col, 0.9, 1.5)
        px = ex + 1.6 * math.sin(t * 0.18 + ex)
        cr.new_path()
        cr.arc(px, -4.0, 1.4, 0, TAU)
        _fill(cr, col, 1.0)
        cr.new_path()
        cr.move_to(ex - 3.0, -9.0)
        cr.line_to(ex + 2.0, -10.5)
        _stroke(cr, col, 0.85, 1.4)
    cr.restore()
    for k in range(2):
        ph = (t * 0.03 + k * 0.5) % 1.0
        cr.new_path()
        cr.arc(48.0, 24.0, 4.0 + ph * 5.0, -0.7, 0.7)
        _stroke(cr, col, (1.0 - ph) * (0.2 + 0.8 * level), 1.4)


@_scene
def tinfoil_antenna(cr, t, col, level):
    """Foil hat with a crinkled antenna picking up the mothership."""
    bob = math.sin(t * 0.15) * 1.0
    tx = 34.0 + 3.0 * math.sin(t * 0.6) * (0.4 + level)
    ty = 14.0 + 2.0 * math.sin(t * 0.8) * (0.3 + level)
    cr.new_path()
    pts = [(32.0, 28.0 + bob), (28.0, 24.0), (35.0, 21.0),
           (30.0, 18.0), (36.0, 15.0), (tx, ty)]
    cr.move_to(*pts[0])
    for px, py in pts[1:]:
        cr.line_to(px, py)
    _stroke(cr, col, 0.9, 1.5)
    r = 2.5 + 1.5 * level
    cr.new_path()
    cr.arc(tx, ty, r, 0, TAU)
    _shape(cr, col, 0.3 + 0.4 * level, 1.6)
    for k in range(3):
        a = t * 0.08 + k * 2.1
        cr.new_path()
        cr.arc(tx + r * math.cos(a), ty + r * math.sin(a), 1.3, 0, TAU)
        _fill(cr, col, 0.5 + 0.5 * level)
    cr.new_path()
    for i in range(11):
        a = math.pi + i * math.pi / 10.0
        rr = 14.0 + (2.0 if i % 2 == 0 else -0.5)
        px = 32.0 + rr * math.cos(a)
        py = 37.0 + rr * math.sin(a) * 0.85
        if i == 0:
            cr.move_to(px, py)
        else:
            cr.line_to(px, py)
    cr.close_path()
    _shape(cr, col, 0.3, 2.0)
    for k in range(3):
        cr.new_path()
        cr.move_to(24.0 + k * 3.0, 30.0 + bob)
        cr.line_to(27.0 + k * 3.0, 36.0 + bob)
        _stroke(cr, col, 0.35, 1.0)
    _ellipse(cr, 32.0, 43.0 + bob, 12.0, 8.0)
    _shape(cr, col, 0.14, 2.2)
    for ex in (-4.0, 4.0):
        cr.new_path()
        cr.arc(32.0 + ex, 41.0 + bob, 1.8, 0, TAU)
        _fill(cr, col, 1.0)
    cr.new_path()
    cr.arc(32.0, 45.0 + bob, 2.5, 0.3, math.pi - 0.3)
    _stroke(cr, col, 0.85, 1.3)


@_scene
def wax_pop_ear(cr, t, col, level):
    """Ear with a wax plug that keeps popping out."""
    cr.save()
    cr.translate(28.0, 32.0)
    cr.rotate(0.05 * math.sin(t * 0.2))
    _ellipse(cr, 0.0, 0.0, 14.0, 19.0)
    _shape(cr, col, 0.18, 2.8)
    _ellipse(cr, -1.0, -1.0, 6.5, 11.0)
    _stroke(cr, col, 0.65, 1.5)
    cr.new_path()
    cr.arc(11.0, 2.0, 4.0, -1.2, 1.2)
    _stroke(cr, col, 0.9, 2.0)
    cr.new_path()
    cr.arc(-5.0, -3.0, 2.4, 0, TAU)
    _fill(cr, col, 0.95)
    sw = (t * 0.02) % 1.0
    _ellipse(cr, -12.0, -8.0 + sw * 10.0, 1.8, 2.6)
    _fill(cr, col, 0.6 * (1.0 - sw))
    cr.restore()
    ph = (t * (0.016 + 0.01 * level)) % 1.0
    travel = math.sin(ph * math.pi) ** 0.7
    px = 39.0 + travel * (7.0 + 3.0 * level)
    py = 34.0 - travel * 2.0
    if travel > 0.08:
        _ellipse(cr, px, py, 3.0 + travel, 4.0 + travel * 0.6)
        _shape(cr, col, 0.75, 1.1)
        if travel > 0.75:
            for ang in (-0.9, 0.0, 0.9):
                cr.new_path()
                cr.move_to(px + 5.0 * math.cos(ang), py + 6.0 * math.sin(ang))
                cr.line_to(px + 8.0 * math.cos(ang), py + 9.0 * math.sin(ang))
                _stroke(cr, col, 0.9, 1.4)


@_scene
def nosey_periscope(cr, t, col, level):
    """Periscope peeking over the pill's bottom edge, eyebrow raised."""
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    top = 24.0 + math.sin(t * 0.14) * 2.0
    cr.new_path()
    cr.move_to(46.0, 55.5)
    cr.line_to(46.0, top)
    cr.line_to(36.0, top)
    cr.set_source_rgba(col[0], col[1], col[2], 0.2)
    cr.set_line_width(9.0)
    cr.stroke()
    cr.set_source_rgba(col[0], col[1], col[2], 1.0)
    cr.set_line_width(4.5)
    cr.stroke()
    _ellipse(cr, 36.0, top, 8.0, 7.0)
    _shape(cr, col, 0.14, 1.8)
    _ellipse(cr, 36.0, top, 5.5, 5.0)
    _stroke(cr, col, 0.5, 1.2)
    if (t % 100) < 5:
        cr.new_path()
        cr.move_to(31.0, top)
        cr.line_to(41.0, top)
        _stroke(cr, col, 1.0, 1.8)
    else:
        px = 36.0 + 2.5 * math.sin(t * 0.13)
        py = top + 1.5 * math.sin(t * 0.05)
        cr.new_path()
        cr.arc(px, py, 2.6, 0, TAU)
        _fill(cr, col, 1.0)
    cr.new_path()
    cr.move_to(31.0, top - 7.0)
    cr.line_to(40.0, top - 9.0)
    _stroke(cr, col, 0.9, 1.6)
    sw = (t * 0.015) % 1.0
    _ellipse(cr, 29.0, top + 8.0 + sw * 10.0, 1.7, 2.6)
    _fill(cr, col, 0.7 * (1.0 - sw))
    for k in range(2):
        ph = (t * 0.03 + k * 0.5) % 1.0
        r = 8.0 + ph * 5.0
        cr.new_path()
        cr.arc(28.0, top + 1.0, r, math.pi - 0.5, math.pi + 0.5)
        _stroke(cr, col, (1.0 - ph) * (0.25 + 0.75 * level), 1.4)


@_scene
def cheese_ears(cr, t, col, level):
    """Cheese wedge with ears listening for crackers."""
    wig = (0.15 + 0.2 * level) * math.sin(t * 0.3)
    for side in (-1, 1):
        cr.save()
        cr.translate(32.0 + side * 9.0, 26.0)
        cr.rotate(side * (0.2 + wig))
        _ellipse(cr, 0.0, -5.0, 5.0, 9.0)
        _shape(cr, col, 0.22, 2.0)
        cr.restore()
    cr.new_path()
    cr.move_to(17.0, 50.0)
    cr.line_to(47.0, 50.0)
    cr.curve_to(45.0, 40.0, 44.0, 33.0, 39.0, 29.0)
    cr.curve_to(34.0, 25.0, 28.0, 26.0, 24.0, 31.0)
    cr.curve_to(21.0, 35.0, 18.0, 44.0, 17.0, 50.0)
    cr.close_path()
    _shape(cr, col, 0.2, 2.4)
    for hx, hy, hr in ((26.0, 44.0, 3.0), (35.0, 46.0, 2.2),
                       (39.0, 38.0, 1.8), (22.0, 40.0, 1.6)):
        cr.new_path()
        cr.arc(hx, hy, hr, 0, TAU)
        _stroke(cr, col, 0.6, 1.3)
    for ex in (28.0, 36.0):
        cr.new_path()
        cr.arc(ex, 33.0, 1.8, 0, TAU)
        _fill(cr, col, 1.0)
    cr.new_path()
    cr.arc(32.0, 38.0, 3.0, 0.3, math.pi - 0.3)
    _stroke(cr, col, 0.9, 1.4)
    if level > 0.4:
        for k in range(3):
            cy = 48.0 + ((t * 0.5 + k * 4.0) % 8.0)
            _ellipse(cr, 20.0 + k * 3.0, cy, 1.0, 1.0)
            _fill(cr, col, 0.5)


@_scene
def spring_eyeball(cr, t, col, level):
    """Snooping eyeball on a coiled spring."""
    ey = 24.0 + 2.5 * math.sin(t * 0.2)
    cr.new_path()
    for i in range(25):
        u = i / 24.0
        sx = 32.0 + math.sin(u * math.pi * 5.0 + t * 0.14) * (7.0 - 2.0 * u)
        sy = 56.0 + (ey + 10.0 - 56.0) * u
        if i == 0:
            cr.move_to(sx, sy)
        else:
            cr.line_to(sx, sy)
    _stroke(cr, col, 0.8, 1.5)
    _ellipse(cr, 32.0, 56.5, 9.0, 2.2)
    _fill(cr, col, 0.5)
    _ellipse(cr, 32.0, ey, 10.0, 10.0)
    _shape(cr, col, 0.2, 2.4)
    ang = t * 0.06
    px = 32.0 + math.cos(ang) * 3.4
    py = ey + math.sin(ang) * 3.0
    ir = 4.5 + 1.5 * level
    _ellipse(cr, px, py, ir, ir)
    _stroke(cr, col, 0.95, 1.8)
    _ellipse(cr, px, py, 1.9, 1.9)
    _fill(cr, col, 1.0)
    for k in range(3):
        a = -math.pi / 2.0 + (k - 1) * 0.5
        cr.new_path()
        cr.move_to(32.0 + 10.0 * math.cos(a), ey + 10.0 * math.sin(a))
        cr.line_to(32.0 + 13.0 * math.cos(a), ey + 13.0 * math.sin(a))
        _stroke(cr, col, 0.8, 1.2)
    if (t % 110) < 6:
        cr.new_path()
        cr.move_to(23.0, ey)
        cr.line_to(41.0, ey)
        _stroke(cr, col, 1.0, 2.0)


@_scene
def elephant_ear(cr, t, col, level):
    """Elephant flapping one enormous ear at the conversation."""
    flap = (0.15 + 0.25 * level) * math.sin(t * 0.25)
    cr.save()
    cr.translate(36.0, 30.0)
    cr.rotate(-0.2 + flap)
    _ellipse(cr, 7.0, 0.0, 9.0, 19.0)
    _shape(cr, col, 0.18, 2.4)
    _ellipse(cr, 7.0, 0.0, 4.5, 13.0)
    _stroke(cr, col, 0.55, 1.4)
    cr.restore()
    _ellipse(cr, 29.0, 37.0, 10.0, 9.0)
    _shape(cr, col, 0.16, 2.2)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.new_path()
    cr.move_to(24.0, 39.0)
    cr.curve_to(15.0, 43.0, 12.0, 51.0, 19.0, 54.0)
    cr.curve_to(23.0, 56.0, 26.0, 52.0, 22.0, 49.0)
    _stroke(cr, col, 0.95, 3.2)
    cr.new_path()
    cr.arc(27.0, 34.0, 1.8, 0, TAU)
    _fill(cr, col, 1.0)
    cr.new_path()
    cr.move_to(24.0, 30.0)
    cr.line_to(30.0, 30.0)
    _stroke(cr, col, 0.7, 1.4)
    cr.new_path()
    cr.arc(25.0, 44.0, 3.5, 0.2, 1.2)
    _stroke(cr, col, 0.8, 1.8)


@_scene
def dog_head_cock(cr, t, col, level):
    """Dog cocking its head with maximum cartoon confusion."""
    tilt = 0.35 * math.sin(t * 0.14) + 0.08 * math.sin(t * 0.42)
    cr.save()
    cr.translate(32.0, 36.0)
    cr.rotate(tilt)
    flop = 0.2 * math.sin(t * 0.32) * (0.5 + level)
    for side in (-1, 1):
        cr.save()
        cr.translate(side * 11.0, 0.0)
        cr.rotate(side * (0.4 + flop))
        _ellipse(cr, 0.0, 7.0, 5.5, 13.0)
        _shape(cr, col, 0.26, 2.0)
        cr.restore()
    _ellipse(cr, 0.0, 0.0, 14.0, 12.5)
    _shape(cr, col, 0.15, 2.4)
    _ellipse(cr, 0.0, 7.0, 8.0, 5.0)
    _stroke(cr, col, 0.5, 1.8)
    _ellipse(cr, 0.0, 4.0, 3.0, 2.2)
    _fill(cr, col, 1.0)
    cr.new_path()
    cr.arc(-5.0, -4.0, 2.0, 0, TAU)
    _fill(cr, col, 1.0)
    _ellipse(cr, 5.0, -4.0, 2.6, 3.0)
    _stroke(cr, col, 0.95, 1.5)
    cr.new_path()
    cr.move_to(2.0, -9.0)
    cr.line_to(8.0, -10.0)
    _stroke(cr, col, 0.9, 1.6)
    tg = 0.3 + 0.7 * (0.5 + 0.5 * math.sin(t * 0.3)) * (0.4 + 0.6 * level)
    _ellipse(cr, 1.0, 10.0, 2.5, 2.0 + 2.5 * tg)
    _fill(cr, col, 0.9)
    cr.restore()


@_scene
def radar_runaway(cr, t, col, level):
    """Radar blip with legs, fleeing the sweep."""
    cx, cy, R = 32.0, 33.0, 20.0
    cr.new_path()
    cr.arc(cx, cy, R, 0, TAU)
    _stroke(cr, col, 0.4, 2.0)
    cr.new_path()
    cr.arc(cx, cy, R * 0.62, 0, TAU)
    cr.move_to(cx - R, cy)
    cr.line_to(cx + R, cy)
    cr.move_to(cx, cy - R)
    cr.line_to(cx, cy + R)
    _stroke(cr, col, 0.14, 1.0)
    ang = -t * (0.035 + 0.02 * level) - math.pi / 2.0
    cr.new_path()
    cr.move_to(cx, cy)
    cr.arc(cx, cy, R, ang - 0.6, ang)
    cr.close_path()
    _fill(cr, col, 0.2)
    cr.new_path()
    cr.move_to(cx, cy)
    cr.line_to(cx + R * math.cos(ang), cy + R * math.sin(ang))
    _stroke(cr, col, 0.95, 2.0)
    ba = ang - 1.0 - 0.2 * math.sin(t * 0.3)
    bx = cx + 13.0 * math.cos(ba)
    by = cy + 13.0 * math.sin(ba)
    for k in (-1, 1):
        lg = 3.0 * math.sin(t * 0.9 + k * 1.5)
        cr.new_path()
        cr.move_to(bx, by + 2.5)
        cr.line_to(bx + k * 2.0 + lg * 0.3, by + 6.0)
        _stroke(cr, col, 0.9, 1.4)
    cr.new_path()
    cr.arc(bx, by, 3.2, 0, TAU)
    _shape(cr, col, 0.9, 1.4)
    for k in (1, 2):
        cr.new_path()
        cr.arc(cx, cy, 13.0, ba + 0.18 * k, ba + 0.18 * k + 0.1)
        _stroke(cr, col, 0.4 / k, 1.2)
    if level > 0.5:
        _ellipse(cr, bx - 2.0, by - 6.0, 1.2, 2.0)
        _fill(cr, col, 0.7)


@_scene
def sub_bloop(cr, t, col, level):
    """Submarine sends up one enormous bloop bubble."""
    bob = math.sin(t * 0.18) * 1.5
    ph = (t * 0.01) % 1.0
    bx = 40.0 + math.sin(t * 0.08) * 2.0
    by = 32.0 - ph * 14.0
    r = 2.0 + ph * 4.5 + level * 1.5
    cr.new_path()
    cr.arc(bx, by, r, 0, TAU)
    _stroke(cr, col, 0.85, 1.8)
    if ph > 0.86:
        for k in range(4):
            a = k * math.pi / 2.0 + 0.4
            cr.new_path()
            cr.move_to(bx + r * math.cos(a), by + r * math.sin(a))
            cr.line_to(bx + (r + 4.0) * math.cos(a), by + (r + 4.0) * math.sin(a))
            _stroke(cr, col, (1.0 - ph) * 6.0, 1.2)
    _ellipse(cr, 25.0, 45.0 + bob, 14.0, 7.0)
    _shape(cr, col, 0.18, 2.2)
    _rrect(cr, 28.0, 31.0 + bob, 8.0, 9.0, 3.0)
    _shape(cr, col, 0.24, 1.8)
    cr.new_path()
    cr.move_to(35.0, 31.0 + bob)
    cr.line_to(35.0, 25.0 + bob)
    _stroke(cr, col, 0.9, 1.5)
    _ellipse(cr, 37.0, 45.0 + bob, 3.0, 3.0)
    _stroke(cr, col, 0.9, 1.5)
    _ellipse(cr, 33.0, 44.0 + bob, 2.6, 2.6)
    _fill(cr, col, 0.9)
    for k in range(3):
        p2 = (t * 0.02 + k * 0.3) % 1.0
        cr.new_path()
        cr.arc(44.0 + k * 3.0, 42.0 - p2 * 18.0, 1.0 + 0.5 * (k % 2), 0, TAU)
        _stroke(cr, col, 0.3 * (1.0 - p2) + 0.1, 1.0)
    for k in range(2):
        p3 = (t * 0.02 + k * 0.5) % 1.0
        cr.new_path()
        cr.arc(11.0, 45.0, 3.0 + p3 * 4.0, -0.7, 0.7)
        _stroke(cr, col, (1.0 - p3) * 0.5, 1.4)


# --------------------------------------------------------------------------
# Parametric families: each base sketch crossed with varied presets.

def _make(name, fn, params):
    def scene(cr, t, col, level):
        fn(cr, t, col, level, params)
    scene.__name__ = name
    return _scene(scene)


def _ear_sketch(cr, t, col, level, p):
    n = p.get('n', 1)
    style = p.get('style', 'round')
    rx = p.get('rx', 15.0)
    ry = p.get('ry', 20.0)
    sep = p.get('sep', 0.0)
    tilt = p.get('tilt', 0.0)
    osc = p.get('osc', 0.12)
    speed = p.get('speed', 0.08)
    legs = p.get('legs', 0)
    spring = p.get('spring', 0)
    waves = p.get('waves', 3)
    wside = p.get('wside', 1)
    lobes = p.get('lobes', 1)
    hop = p.get('hop', 2.0)
    jitter = p.get('jitter', 0.0)
    squash = p.get('squash', 0.0)
    eyes = p.get('eyes', 0)
    base_y = p.get('base_y', 30.0)
    phase = p.get('phase', 0.0)
    bottom = base_y + ry * 0.8
    if spring:
        cr.new_path()
        for i in range(25):
            u = i / 24.0
            sx = 32.0 + math.sin(u * math.pi * 5.0 + t * 0.16) * (6.0 - 2.0 * u)
            sy = 56.0 + (bottom + 2.0 - 56.0) * u
            if i == 0:
                cr.move_to(sx, sy)
            else:
                cr.line_to(sx, sy)
        _stroke(cr, col, 0.8, 1.5)
        _ellipse(cr, 32.0, 56.5, 8.0, 2.0)
        _fill(cr, col, 0.45)
    for i in range(legs):
        lx = 32.0 + (i - (legs - 1) / 2.0) * 7.0
        step = math.sin(t * 0.45 + i * 1.7) * 2.5
        cr.new_path()
        cr.move_to(lx, bottom)
        cr.line_to(lx + step, 55.0)
        _stroke(cr, col, 0.9, 1.9)
        _ellipse(cr, lx + step, 56.2, 2.7, 1.2)
        _fill(cr, col, 0.9)
    gap = sep if n > 1 else 0.0
    for e in range(n):
        ex = 32.0 + (e - (n - 1) / 2.0) * gap
        rot = tilt + osc * math.sin(t * speed + phase + e * 0.8)
        bob = hop * math.sin(t * speed * 0.8 + phase + e * 1.3)
        sq = 1.0 + squash * math.sin(t * speed * 1.6 + phase + e)
        cr.save()
        cr.translate(ex + jitter * math.sin(t * 1.9 + e * 2.1), base_y + bob)
        cr.rotate(rot)
        cr.scale(sq, 2.0 - sq)
        if style == 'pointy':
            cr.new_path()
            cr.move_to(-rx, ry * 0.5)
            cr.curve_to(-rx * 0.9, -ry * 0.4, -rx * 0.35, -ry * 0.95, 0.0, -ry)
            cr.curve_to(rx * 0.35, -ry * 0.95, rx * 0.9, -ry * 0.4, rx, ry * 0.5)
            cr.curve_to(rx * 0.3, ry * 0.25, -rx * 0.3, ry * 0.25, -rx, ry * 0.5)
            cr.close_path()
            _shape(cr, col, 0.2, 2.4)
            cr.new_path()
            cr.move_to(-rx * 0.55, ry * 0.25)
            cr.curve_to(-rx * 0.5, -ry * 0.25, -rx * 0.2, -ry * 0.6, 0.0, -ry * 0.7)
            _stroke(cr, col, 0.6, 1.3)
        elif style == 'floppy':
            cr.save()
            cr.rotate(0.7)
            _ellipse(cr, 0.0, ry * 0.35, rx * 0.55, ry * 0.75)
            _shape(cr, col, 0.22, 2.2)
            _ellipse(cr, 0.0, ry * 0.35, rx * 0.25, ry * 0.5)
            _stroke(cr, col, 0.5, 1.2)
            cr.restore()
        else:
            if style == 'long':
                _ellipse(cr, 0.0, 0.0, rx * 0.65, ry)
            elif style == 'wide':
                _ellipse(cr, 0.0, 0.0, rx, ry * 0.72)
            else:
                _ellipse(cr, 0.0, 0.0, rx, ry)
            _shape(cr, col, 0.18, 2.6)
            _ellipse(cr, -1.0, -1.0, rx * 0.45, ry * 0.62)
            _stroke(cr, col, 0.6, 1.4)
            for k in range(lobes):
                lx = (k - (lobes - 1) / 2.0) * rx * 0.4
                wig = math.sin(t * 0.4 + k * 1.7) * 2.0 * (0.4 + 0.6 * level)
                _ellipse(cr, lx + wig, ry * 0.92, rx * 0.2, rx * 0.22)
                _fill(cr, col, 0.85)
        if eyes:
            for exi in (-0.3, 0.3):
                cr.new_path()
                cr.arc(rx * exi, -ry * 0.15, max(1.3, rx * 0.1), 0, TAU)
                _fill(cr, col, 0.95)
        cr.restore()
    if waves:
        wc = 32.0 + wside * ((n - 1) / 2.0 * gap + rx - 2.0)
        a0 = -0.9 if wside > 0 else math.pi - 0.9
        a1 = 0.9 if wside > 0 else math.pi + 0.9
        for k in range(waves):
            ph = (t * 0.02 + k * 0.25 + phase) % 1.0
            r = 3.0 + ph * (4.5 if n > 1 else 5.0)
            a = (1.0 - ph) * (0.25 + 0.75 * level)
            cr.new_path()
            cr.arc(wc, base_y - 3.0, r, a0, a1)
            _stroke(cr, col, a, 1.6)


def _radar_sketch(cr, t, col, level, p):
    R = p.get('r', 20.0)
    cx = p.get('cx', 32.0)
    cy = p.get('cy', 33.0)
    spd = p.get('speed', 0.05)
    dirn = p.get('dir', -1)
    rings = p.get('rings', 2)
    grid = p.get('grid', 1)
    wedge = p.get('wedge', 0.75)
    sweeps = p.get('sweeps', 1)
    center = p.get('center', 0)
    drift = p.get('drift', 0.0)
    wob = p.get('wob', 0.0)
    Rr = R * (1.0 + wob * math.sin(t * 0.1))
    cr.new_path()
    cr.arc(cx, cy, Rr, 0, TAU)
    _stroke(cr, col, 0.4, 2.0)
    cr.new_path()
    for i in range(rings):
        rr = Rr * (i + 1) / (rings + 1)
        cr.move_to(cx + rr, cy)
        cr.arc(cx, cy, rr, 0, TAU)
    if grid:
        cr.move_to(cx - Rr, cy)
        cr.line_to(cx + Rr, cy)
        cr.move_to(cx, cy - Rr)
        cr.line_to(cx, cy + Rr)
    _stroke(cr, col, 0.16, 1.0)
    for s in range(sweeps):
        ang = dirn * (t * spd) - math.pi / 2.0 + s * math.pi
        cr.new_path()
        cr.move_to(cx, cy)
        cr.arc(cx, cy, Rr, ang - wedge, ang)
        cr.close_path()
        _fill(cr, col, 0.17 + 0.13 * level)
        cr.new_path()
        cr.move_to(cx, cy)
        cr.line_to(cx + Rr * math.cos(ang), cy + Rr * math.sin(ang))
        _stroke(cr, col, 0.95, 2.0)
        for i, (a0, r0, sz) in enumerate(p.get('blips', ())):
            a = a0 + drift * t * (1 if i % 2 == 0 else -1)
            r = r0
            amul = 1.0
            if p.get('flee'):
                ph = (t * 0.012 + i * 0.37) % 1.0
                r = r0 + ph * max(0.0, Rr - 2.0 - r0)
                amul = 1.0 - ph
            glow = max(0.0, math.cos((ang - a) % TAU)) ** 6
            if glow > 0.05:
                cr.new_path()
                cr.arc(cx + r * math.cos(a), cy + r * math.sin(a), sz, 0, TAU)
                _fill(cr, col, glow * amul * (0.45 + 0.55 * level))
    if center == 1:
        _ellipse(cr, cx, cy, 6.0, 4.5)
        _shape(cr, col, 0.2, 1.6)
        px = cx + math.sin(t * 0.07) * 2.5
        py = cy + math.sin(t * 0.11) * 1.5
        cr.new_path()
        cr.arc(px, py, 2.2, 0, TAU)
        _fill(cr, col, 1.0)
    elif center == 2:
        _star(cr, cx, cy, 5.0 + level * 2.0)
        _fill(cr, col, 0.9)
    else:
        cr.new_path()
        cr.arc(cx, cy, 2.0, 0, TAU)
        _fill(cr, col, 1.0)


def _dish_sketch(cr, t, col, level, p):
    rx = p.get('rx', 15.0)
    ry = p.get('ry', 17.0)
    legs = p.get('legs', 1)
    waves = p.get('waves', 3)
    scan = p.get('scan', 0.1)
    speed = p.get('speed', 0.05)
    tilt0 = p.get('tilt0', -0.55)
    sparkle = p.get('sparkle', 0)
    squash = p.get('squash', 0.0)
    cx = p.get('cx', 30.0)
    cy = p.get('cy', 36.0)
    ang = tilt0 + scan * math.sin(t * speed) + 0.12 * level * math.sin(t * 0.4)
    ang = max(-1.05, min(0.45, ang))
    cr.save()
    cr.translate(cx, cy)
    cr.rotate(ang)
    sq = 1.0 + squash * math.sin(t * 0.3)
    cr.scale(sq, 2.0 - sq)
    if legs:
        cr.new_path()
        cr.move_to(-12.0, 15.0)
        cr.line_to(-12.0, 20.0)
        cr.move_to(12.0, 15.0)
        cr.line_to(12.0, 20.0)
        cr.move_to(0.0, 17.0)
        cr.line_to(0.0, 21.0)
        _stroke(cr, col, 0.65, 1.8)
    cr.save()
    cr.scale(rx, ry)
    cr.arc(0.0, 0.0, 1.0, 0.0, math.pi)
    cr.restore()
    cr.set_source_rgba(col[0], col[1], col[2], 0.18)
    cr.fill_preserve()
    _stroke(cr, col, 1.0, 2.6)
    cr.new_path()
    cr.move_to(0.0, 0.0)
    cr.line_to(0.0, -13.0)
    _stroke(cr, col, 0.9, 1.6)
    cr.new_path()
    cr.arc(0.0, -14.0, 2.5, 0, TAU)
    _fill(cr, col, 1.0)
    for k in range(waves):
        ph = (t * 0.02 + k * 0.3) % 1.0
        r = 4.0 + ph * 4.0 + 0.5 * level
        a = (1.0 - ph) * (0.3 + 0.7 * level)
        cr.new_path()
        cr.arc(0.0, -14.0, r, -math.pi / 2.0 - 0.8, -math.pi / 2.0 + 0.8)
        _stroke(cr, col, a, 1.7)
    if sparkle:
        _star(cr, 9.0, -9.0, 2.5)
        _fill(cr, col, 0.3 + 0.5 * level)
    cr.restore()


def _antenna_sketch(cr, t, col, level, p):
    heights = p.get('heights', (32.0, 26.0))
    bend = p.get('bend', 6.0)
    ball = p.get('ball', 3.0)
    brx = p.get('brx', 13.0)
    bry = p.get('bry', 8.0)
    eyes = p.get('eyes', 0)
    speed = p.get('speed', 0.42)
    spread_phase = p.get('spread_phase', 1.2)
    sparkle = p.get('sparkle', 0)
    squash = p.get('squash', 0.0)
    by = 50.0 + math.sin(t * 0.12) * 1.0
    sq = 1.0 + squash * math.sin(t * speed * 2.0)
    cr.save()
    cr.translate(32.0, by)
    cr.scale(sq, 2.0 - sq)
    _ellipse(cr, 0.0, 0.0, brx, bry)
    _shape(cr, col, 0.16, 2.2)
    if eyes:
        for ex in (-brx * 0.35, brx * 0.35):
            cr.new_path()
            cr.arc(ex, -1.0, 1.7, 0, TAU)
            _fill(cr, col, 0.95)
    n = len(heights)
    for i, h in enumerate(heights):
        if n == 2:
            side = -1 if i == 0 else 1
        elif i == 0:
            side = -1
        elif i == n - 1:
            side = 1
        else:
            side = 0
        ph = math.sin(t * speed + i * spread_phase)
        tx = side * 12.0 + 4.0 * ph if side else 2.5 * ph
        ty = -h + 2.0 * math.sin(t * speed * 0.8 + i * spread_phase)
        cr.new_path()
        cr.move_to(side * 4.0, -bry + 2.0)
        cr.curve_to(side * (4.0 + bend * 0.6), -h * 0.45,
                    tx - side * bend, ty + h * 0.35, tx, ty)
        _stroke(cr, col, 0.95, 2.2)
        r = ball * (0.85 + 0.35 * level)
        cr.new_path()
        cr.arc(tx, ty, r, 0, TAU)
        _shape(cr, col, 0.28 + 0.3 * level, 1.6)
        if sparkle:
            _star(cr, tx + 4.0, ty - 2.0, 2.0)
            _fill(cr, col, 0.4 + 0.5 * level)
    cr.restore()


def _sonar_sketch(cr, t, col, level, p):
    m = p.get('facing', -1)
    sc = p.get('scale', 1.0)
    speed = p.get('speed', 0.02)
    rings = p.get('rings', 3)
    bubbles = p.get('bubbles', 3)
    tower = p.get('tower', 1)
    fin = p.get('fin', 0)
    porthole = p.get('porthole', 0)
    tilt = p.get('tilt', 0.0) + 0.04 * math.sin(t * 0.09)
    cx = 33.5 if m < 0 else 27.0
    cy = 41.0
    front = cx + m * (15.0 * sc + 1.0)
    cr.save()
    cr.translate(32.0, cy)
    cr.rotate(tilt)
    cr.translate(-32.0, -cy)
    rmax = (56.5 - front) if m > 0 else (front - 8.0)
    rmax = max(3.5, min(13.5, rmax))
    for k in range(rings):
        ph = (t * speed + k / max(1, rings)) % 1.0
        r = 3.0 + ph * (rmax - 3.0)
        a = (1.0 - ph) * (0.25 + 0.75 * level)
        cr.new_path()
        cr.arc(front, cy, r, 0, TAU)
        _stroke(cr, col, a, 1.5)
    for k in range(bubbles):
        ph = (t * 0.01 + k * 0.23) % 1.0
        bx = cx - m * (8.0 + (k % 3) * 2.0) + math.sin(t * 0.13 + k) * 1.2
        by = 36.0 - ph * 16.0
        cr.new_path()
        cr.arc(bx, by, 1.0 + 0.7 * (k % 2), 0, TAU)
        _stroke(cr, col, 0.5 * (1.0 - ph) + 0.12, 1.0)
    bx = cx - m * (15.0 * sc + 1.0)
    cr.new_path()
    for bb in (-0.6, 0.0, 0.6):
        ex = bx - m * 4.0 * math.cos(bb)
        ex = max(8.5, ex) if m > 0 else min(55.5, ex)
        cr.move_to(bx, cy)
        cr.line_to(ex, cy + 4.0 * math.sin(bb))
    _stroke(cr, col, 0.8, 1.6)
    if fin:
        cr.new_path()
        cr.move_to(cx + m * 3.0, cy - 6.0 * sc)
        cr.line_to(cx + m * 9.0, cy - 12.0 * sc)
        cr.line_to(cx + m * 11.0, cy - 3.0 * sc)
        cr.close_path()
        _shape(cr, col, 0.2, 1.8)
    _ellipse(cr, cx, cy, 15.0 * sc, 7.5 * sc)
    _shape(cr, col, 0.18, 2.2)
    if tower:
        tt = cy - 7.5 * sc - 9.0
        _rrect(cr, cx - 3.0, tt, 9.0, 10.0, 3.0)
        _shape(cr, col, 0.25, 1.8)
        cr.new_path()
        cr.move_to(cx + 4.0, tt)
        cr.line_to(cx + 4.0, tt - 8.0)
        _stroke(cr, col, 0.9, 1.5)
        cr.new_path()
        cr.arc(cx + 4.0, tt - 9.0, 2.0, 0, TAU)
        _fill(cr, col, 0.8)
    if porthole == 1:
        ex = cx - m * 5.0
        _ellipse(cr, ex, cy, 3.5, 3.5)
        _stroke(cr, col, 0.95, 1.8)
        cr.new_path()
        cr.arc(ex + math.sin(t * 0.1) * 1.2, cy, 1.4, 0, TAU)
        _fill(cr, col, 1.0)
    else:
        px = cx - m * 5.0
        cr.new_path()
        cr.arc(px, cy, 3.2, 0, TAU)
        _stroke(cr, col, 0.9, 1.6)
        cr.new_path()
        cr.move_to(px - 3.0, cy)
        cr.line_to(px + 3.0, cy)
        cr.move_to(px, cy - 3.0)
        cr.line_to(px, cy + 3.0)
        _stroke(cr, col, 0.6, 1.0)
    cr.restore()


def _net_sketch(cr, t, col, level, p):
    R = p.get('r', 13.0)
    oval = p.get('oval', 1.0)
    cx = p.get('cx', 28.0)
    cy = p.get('cy', 26.0)
    side = p.get('handle', 1)
    mesh = p.get('mesh', 5)
    catches = p.get('catches', 4)
    wob = p.get('wobble', 1.0)
    sparkle = p.get('sparkle', 0)
    speed = p.get('speed', 1.0)
    w = wob * math.sin(t * 0.25 * speed) + level * 1.5 * math.sin(t * 0.8)
    ry = R * oval
    hx = 32.0 + side * 16.0
    hy = 54.0
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.new_path()
    cr.move_to(cx + side * R * 0.72 * 0.707, cy + ry * 0.707)
    cr.line_to(hx, hy)
    _stroke(cr, col, 1.0, 3.0)
    _ellipse(cr, cx, cy, R + w, ry - w * 0.5)
    _stroke(cr, col, 0.5, 2.2)
    cr.save()
    _ellipse(cr, cx, cy, R - 1.0, ry - 1.0)
    cr.clip()
    cr.new_path()
    for k in range(-mesh // 2, mesh // 2 + 1):
        o = k * (2.0 * R / mesh)
        cr.move_to(cx - R, cy + o - R * 0.3)
        cr.line_to(cx + R, cy + o + R * 0.3)
        cr.move_to(cx + o - R * 0.3, cy - ry)
        cr.line_to(cx + o + R * 0.3, cy + ry)
    _stroke(cr, col, 0.3, 1.0)
    cr.restore()
    if catches:
        src_x = cx - side * (R + 6.0)
        src_x = max(9.5, min(55.0, src_x))
        for k in range(catches):
            ph = (t * 0.012 * speed + k / catches) % 1.0
            u = 1.0 - ph
            y0 = 8.0 + k * max(1.0, 34.0 / catches)
            x = src_x + (cx - src_x) * u
            y = y0 + (cy - y0) * u
            a = (0.25 + 0.75 * level) * (0.35 + 0.65 * ph)
            cr.new_path()
            cr.arc(x, y, 1.5 + level, 0, TAU)
            _fill(cr, col, a)
    if sparkle:
        _star(cr, cx + R * 0.3, cy + ry * 0.7, 2.5)
        _fill(cr, col, 0.3 + 0.5 * level)


def _creature_sketch(cr, t, col, level, p):
    rx = p.get('rx', 13.0)
    ry = p.get('ry', 12.0)
    ear = p.get('ear', 'tri')
    n = p.get('n', 2)
    eang = p.get('ear_angle', 0.0)
    eyes = p.get('eyes', 'dots')
    mouth = p.get('mouth', 'smile')
    antenna = p.get('antenna', 0)
    blush = p.get('blush', 0)
    speed = p.get('speed', 0.12)
    tiltA = p.get('tilt', 0.1)
    bounce = p.get('bounce', 1.5)
    cr.save()
    cr.translate(32.0, 38.0 + bounce * math.sin(t * speed * 0.7))
    cr.rotate(tiltA * math.sin(t * speed * 0.9))
    if ear != 'none':
        for i in range(n):
            if n == 2:
                side = -1 if i == 0 else 1
            else:
                side = 0
            wob = eang + (0.12 + 0.25 * level) * math.sin(t * speed * 2.0 + i * 1.7)
            cr.save()
            cr.translate(side * rx * 0.62, -ry + 2.0)
            cr.rotate(side * wob)
            if ear == 'tri':
                cr.new_path()
                cr.move_to(-6.0, 2.0)
                cr.line_to(0.0, -16.0)
                cr.line_to(6.0, 2.0)
                cr.close_path()
                _shape(cr, col, 0.22, 2.0)
            elif ear == 'pointy':
                cr.new_path()
                cr.move_to(-5.0, 2.0)
                cr.curve_to(-5.0, -8.0, -2.0, -13.0, 0.0, -16.0)
                cr.curve_to(2.0, -13.0, 5.0, -8.0, 5.0, 2.0)
                cr.close_path()
                _shape(cr, col, 0.22, 2.0)
            elif ear == 'round':
                _ellipse(cr, 0.0, -4.0, 5.5, 5.5)
                _shape(cr, col, 0.22, 2.0)
            else:
                cr.rotate(0.35)
                _ellipse(cr, 0.0, 3.0, 4.5, 10.0)
                _shape(cr, col, 0.24, 1.8)
            cr.restore()
    if antenna:
        cr.new_path()
        cr.move_to(0.0, -ry)
        cr.line_to(2.0, -ry - 9.0)
        _stroke(cr, col, 0.9, 1.5)
        ax = 2.0 + math.sin(t * speed * 1.5) * 3.0
        cr.new_path()
        cr.arc(ax, -ry - 10.0, 2.5 + 1.5 * level, 0, TAU)
        _shape(cr, col, 0.35 + 0.4 * level, 1.4)
    _ellipse(cr, 0.0, 0.0, rx, ry)
    _shape(cr, col, 0.14, 2.4)
    for ex in (-rx * 0.33, rx * 0.33):
        if eyes == 'dots':
            cr.new_path()
            cr.arc(ex, -ry * 0.15, max(1.5, rx * 0.13), 0, TAU)
            _fill(cr, col, 1.0)
        elif eyes == 'wide':
            _ellipse(cr, ex, -ry * 0.18, 3.4, 3.9)
            _stroke(cr, col, 0.95, 1.6)
            cr.new_path()
            cr.arc(ex + math.sin(t * 0.09) * 1.3, -ry * 0.15, 1.5, 0, TAU)
            _fill(cr, col, 1.0)
        elif eyes == 'sleepy':
            cr.new_path()
            cr.arc(ex, -ry * 0.05, 3.0, math.pi + 0.3, TAU - 0.3)
            _stroke(cr, col, 0.95, 1.5)
        else:
            _ellipse(cr, ex, -ry * 0.15, 0.9, 3.0)
            _fill(cr, col, 1.0)
    if blush:
        for ex in (-rx * 0.65, rx * 0.65):
            cr.new_path()
            cr.arc(ex, ry * 0.3, 2.6, 0, TAU)
            _fill(cr, col, 0.25)
    if mouth == 'smile':
        cr.new_path()
        cr.arc(0.0, ry * 0.15, rx * 0.3, 0.35, math.pi - 0.35)
        _stroke(cr, col, 0.9, 1.5)
    elif mouth == 'open':
        _ellipse(cr, 0.0, ry * 0.42, rx * 0.22, 1.2 + 3.0 * level)
        _fill(cr, col, 0.9)
    elif mouth == 'tooth':
        cr.new_path()
        cr.arc(0.0, ry * 0.1, rx * 0.3, 0.3, math.pi - 0.3)
        _stroke(cr, col, 0.9, 1.5)
        cr.new_path()
        cr.move_to(-2.5, ry * 0.5)
        cr.line_to(0.0, ry * 0.75)
        cr.line_to(2.5, ry * 0.5)
        cr.close_path()
        _fill(cr, col, 0.9)
    cr.restore()


def _peri_sketch(cr, t, col, level, p):
    side = p.get('side', -1)
    tx = p.get('x', 36.0)
    top0 = p.get('top', 27.0)
    amp = p.get('amp', 2.0)
    speed = p.get('speed', 0.07)
    hrx = p.get('hrx', 7.0)
    hry = p.get('hry', 6.0)
    waves = p.get('waves', 2)
    blink = p.get('blink', 90)
    top = top0 + amp * math.sin(t * speed)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    ex = tx + side * 11.0
    cr.new_path()
    cr.move_to(tx, 56.0)
    cr.line_to(tx, top)
    cr.line_to(ex, top)
    cr.set_source_rgba(col[0], col[1], col[2], 0.2)
    cr.set_line_width(9.0)
    cr.stroke()
    cr.set_source_rgba(col[0], col[1], col[2], 1.0)
    cr.set_line_width(4.5)
    cr.stroke()
    _ellipse(cr, ex, top, hrx, hry)
    _shape(cr, col, 0.14, 1.8)
    if (t % blink) < 4:
        cr.new_path()
        cr.move_to(ex - hrx * 0.6, top)
        cr.line_to(ex + hrx * 0.6, top)
        _stroke(cr, col, 1.0, 1.8)
    else:
        px = ex + math.sin(t * 0.08 * (1.0 + 2.0 * level)) * hrx * 0.35
        cr.new_path()
        cr.arc(px, top, 2.0, 0, TAU)
        _fill(cr, col, 1.0)
    for k in range(waves):
        ph = (t * 0.03 + k * 0.4) % 1.0
        r = 8.0 + ph * 5.0
        a = (1.0 - ph) * (0.25 + 0.75 * level)
        a0 = -0.6 if side > 0 else math.pi - 0.6
        a1 = 0.6 if side > 0 else math.pi + 0.6
        cr.new_path()
        cr.arc(ex, top, r, a0, a1)
        _stroke(cr, col, a, 1.5)


_EAR_RECIPES = [
    dict(n=1, style='round', rx=15, ry=20, osc=0.12, speed=0.08, waves=3, wside=1, lobes=1, hop=2),
    dict(n=2, style='round', rx=10, ry=15, sep=16, osc=0.25, speed=0.12, waves=2, wside=1, lobes=1, hop=3, squash=0.08, eyes=1, phase=0.4),
    dict(n=1, style='pointy', rx=13, ry=20, osc=0.18, speed=0.1, legs=2, waves=0, lobes=0, hop=3),
    dict(n=1, style='long', rx=10, ry=19, tilt=-0.2, osc=0.3, speed=0.15, spring=1, waves=2, wside=-1, lobes=2, hop=2, eyes=1, base_y=28),
    dict(n=2, style='pointy', rx=9, ry=16, sep=18, tilt=0.1, osc=0.4, speed=0.2, legs=4, waves=0, lobes=0, hop=2, jitter=0.6, squash=0.1, eyes=1),
    dict(n=1, style='round', rx=14, ry=18, tilt=0.35, osc=0.5, speed=0.25, spring=1, waves=1, wside=1, lobes=3, hop=3, eyes=1, base_y=28),
    dict(n=1, style='wide', rx=17, ry=14, osc=0.1, speed=0.07, legs=2, waves=4, wside=-1, lobes=2, hop=1, squash=0.06, eyes=1),
    dict(n=2, style='floppy', rx=9, ry=15, sep=16, tilt=0.15, osc=0.35, speed=0.3, waves=1, wside=-1, lobes=1, hop=2, jitter=1, eyes=1, phase=1.0),
    dict(n=1, style='pointy', rx=12, ry=19, tilt=-0.4, osc=0.35, speed=0.18, waves=2, wside=1, lobes=0, hop=2, squash=0.12, eyes=1),
    dict(n=1, style='long', rx=9, ry=22, tilt=0.5, osc=0.6, speed=0.35, legs=2, waves=0, lobes=2, hop=0.5),
    dict(n=2, style='round', rx=8, ry=12, sep=20, osc=0.15, speed=0.11, spring=1, waves=2, wside=1, lobes=1, hop=3, eyes=1, base_y=24),
    dict(n=1, style='round', rx=16, ry=16, osc=0.55, speed=0.4, waves=3, wside=-1, lobes=4, hop=3, jitter=1.5, squash=0.15, eyes=1),
    dict(n=1, style='pointy', rx=14, ry=18, tilt=0.2, osc=0.2, speed=0.09, legs=4, waves=1, wside=1, lobes=0, hop=4),
    dict(n=2, style='long', rx=7, ry=17, sep=22, tilt=0.3, osc=0.5, speed=0.28, legs=2, waves=1, wside=-1, lobes=2, hop=2, jitter=0.3, eyes=1),
]

_RADAR_RECIPES = [
    dict(r=16, speed=0.12, dir=-1, rings=1, grid=0, wedge=0.5, center=1, drift=0.06, blips=((0.2, 9, 2.0), (1.8, 12, 1.7), (3.6, 6, 2.2), (5.1, 10, 1.6))),
    dict(r=19, speed=0.07, dir=1, rings=2, grid=1, sweeps=2, wedge=0.5, blips=((0.6, 11, 2.2), (2.9, 7, 1.8), (4.6, 14, 2.0))),
    dict(r=21, speed=0.06, dir=-1, rings=2, grid=1, flee=1, center=1, blips=((0.4, 9, 2.2), (2.2, 13, 1.9), (4.9, 6, 2.0))),
    dict(r=18, speed=0.09, dir=1, rings=3, grid=0, center=2, wob=0.03, blips=((0.1, 8, 1.6), (1.4, 12, 1.5), (2.8, 5, 1.8), (4.2, 10, 1.4), (5.6, 7, 1.6))),
    dict(r=14, speed=0.15, dir=1, rings=1, grid=0, wedge=0.4, center=1, blips=((0.8, 7, 1.8), (3.4, 9, 1.6))),
    dict(r=19, speed=0.04, dir=-1, rings=2, grid=1, center=2, drift=0.12, cx=34, cy=31, blips=((0.3, 10, 2.0), (1.9, 6, 1.7), (3.7, 12, 1.8), (5.2, 8, 1.6))),
    dict(r=22, speed=0.03, dir=1, rings=3, grid=0, wedge=1.0, flee=1, blips=((0.5, 10, 2.4), (2.7, 14, 2.0), (4.8, 7, 2.2))),
    dict(r=17, speed=0.2, dir=-1, rings=2, grid=1, flee=1, center=1, blips=((0.2, 8, 1.8), (1.3, 11, 1.6), (2.5, 6, 1.9), (3.8, 12, 1.5), (5.0, 9, 1.7))),
    dict(r=20, speed=0.045, dir=1, rings=4, grid=0, center=2, drift=0.05, blips=((0.7, 12, 2.0), (2.2, 8, 1.8), (3.9, 14, 1.7), (5.5, 9, 1.9))),
]

_DISH_RECIPES = [
    dict(rx=12, ry=14, legs=0, waves=2, scan=0.25, speed=0.12, tilt0=-0.2),
    dict(rx=17, ry=12, legs=1, waves=4, scan=0.05, speed=0.03, tilt0=-0.8, sparkle=1),
    dict(rx=10, ry=16, legs=0, waves=3, scan=0.4, speed=0.2, tilt0=0.1, squash=0.08),
    dict(rx=14, ry=14, legs=1, waves=2, scan=0.15, speed=0.08, tilt0=-0.35, sparkle=1),
    dict(rx=16, ry=9, legs=1, waves=3, scan=0.3, speed=0.15, tilt0=-1.0),
    dict(rx=9, ry=13, legs=0, waves=4, scan=0.6, speed=0.25, tilt0=-0.9, squash=0.12),
    dict(rx=13, ry=18, legs=1, waves=1, scan=0.2, speed=0.1, tilt0=0.0, sparkle=1),
]

_ANT_RECIPES = [
    dict(heights=(32, 26), bend=4, ball=3, brx=13, bry=8, eyes=1, speed=0.42, spread_phase=0.0),
    dict(heights=(28, 36, 24), bend=8, ball=2, brx=12, bry=7, speed=0.55, spread_phase=1.2, sparkle=1),
    dict(heights=(34, 34), bend=12, ball=4, brx=14, bry=8.5, eyes=1, speed=0.3, spread_phase=2.0),
    dict(heights=(24, 32), bend=2, ball=5, brx=11, bry=8, eyes=1, speed=0.7, spread_phase=0.5, squash=0.08),
    dict(heights=(22, 28, 22), bend=6, ball=3, brx=13, bry=9, eyes=1, speed=0.9, spread_phase=1.7, sparkle=1),
    dict(heights=(34, 18), bend=15, ball=2, brx=12, bry=7, speed=0.5, spread_phase=3.0),
    dict(heights=(36, 30), bend=0, ball=6, brx=15, bry=8.5, eyes=1, speed=0.25, spread_phase=1.0),
    dict(heights=(32, 32, 18), bend=10, ball=4, brx=12, bry=8, eyes=1, speed=0.6, spread_phase=2.4, sparkle=1),
    dict(heights=(26, 26), bend=20, ball=3, brx=14, bry=7, eyes=1, speed=1.2, spread_phase=0.8, squash=0.12),
    dict(heights=(28, 36), bend=6, ball=3, brx=10, bry=6, speed=0.35, spread_phase=1.5),
]

_SONAR_RECIPES = [
    dict(facing=-1, scale=1.0, speed=0.02, rings=3, bubbles=4, tower=1, porthole=0),
    dict(facing=1, scale=0.9, speed=0.035, rings=2, bubbles=2, tower=1, fin=1, porthole=1, tilt=0.05),
    dict(facing=-1, scale=1.1, speed=0.015, rings=4, bubbles=0, tower=0, fin=1, porthole=1, tilt=-0.04),
    dict(facing=1, scale=1.0, speed=0.05, rings=3, bubbles=6, tower=0, porthole=0, tilt=0.08),
    dict(facing=-1, scale=0.85, speed=0.06, rings=2, bubbles=3, tower=1, porthole=1),
    dict(facing=1, scale=1.15, speed=0.025, rings=4, bubbles=2, tower=1, fin=1, porthole=0, tilt=-0.06),
    dict(facing=-1, scale=1.0, speed=0.01, rings=5, bubbles=5, tower=0, porthole=1),
    dict(facing=1, scale=0.95, speed=0.045, rings=3, bubbles=4, tower=0, fin=1, porthole=1, tilt=0.1),
]

_NET_RECIPES = [
    dict(r=11, cx=31, cy=24, handle=-1, mesh=4, catches=3, wobble=2.0, sparkle=1),
    dict(r=15, cx=26, cy=27, handle=1, mesh=6, catches=5, wobble=0.5, speed=1.5),
    dict(r=12, cx=30, cy=22, handle=1, mesh=3, catches=2, oval=0.7, sparkle=1),
    dict(r=10, cx=24, cy=28, handle=1, mesh=4, catches=6, wobble=3.0),
    dict(r=14, cx=29, cy=25, handle=-1, mesh=5, catches=3, oval=1.2),
    dict(r=12, cx=27, cy=29, handle=1, mesh=7, catches=2, sparkle=1),
    dict(r=13, cx=30, cy=23, handle=-1, mesh=4, catches=5, wobble=2.0, oval=0.85),
]

_CREATURE_RECIPES = [
    dict(rx=13, ry=12, tilt=0.1, speed=0.12, ear='tri', eyes='dots', mouth='smile'),
    dict(rx=14, ry=11, tilt=0.25, speed=0.2, ear='round', eyes='wide', mouth='open', antenna=1, blush=1),
    dict(rx=12, ry=13, tilt=0.4, speed=0.3, ear='pointy', eyes='sleepy', mouth='tooth'),
    dict(rx=15, ry=9, tilt=0.15, speed=0.18, ear='floppy', eyes='dots', mouth='smile', blush=1),
    dict(rx=11, ry=14, tilt=0.5, speed=0.25, ear='tri', eyes='slits', mouth='none', antenna=1),
    dict(rx=13, ry=13, tilt=0.05, speed=0.1, ear='none', eyes='wide', mouth='open', antenna=1),
    dict(rx=14, ry=12, tilt=-0.3, speed=0.35, ear='round', eyes='slits', mouth='tooth', blush=1),
    dict(rx=12, ry=11, tilt=0.6, speed=0.4, ear='floppy', eyes='sleepy', mouth='smile'),
    dict(rx=13, ry=14, tilt=0.2, speed=0.15, ear='pointy', eyes='dots', mouth='none', antenna=1),
    dict(rx=15, ry=10, tilt=-0.2, speed=0.22, ear='tri', eyes='wide', mouth='tooth', antenna=1, blush=1),
    dict(rx=11, ry=12, tilt=0.35, speed=0.5, ear='round', eyes='dots', mouth='open'),
    dict(rx=14, ry=13, tilt=0.0, speed=0.08, ear='floppy', eyes='wide', mouth='smile', antenna=1, blush=1),
]

_PERI_RECIPES = [
    dict(side=1, x=26, top=32, amp=4, speed=0.12, hrx=6, hry=5, waves=3),
    dict(side=-1, x=40, top=22, amp=6, speed=0.2, hrx=8, hry=7, waves=0),
    dict(side=1, x=22, top=36, amp=1, speed=0.04, hrx=7, hry=5, waves=2),
    dict(side=-1, x=34, top=30, amp=3, speed=0.15, hrx=6, hry=7, waves=4),
    dict(side=1, x=30, top=25, amp=5, speed=0.1, hrx=9, hry=6, waves=1),
]


SCENES = [
    # Handcrafted originals.
    giant_ear,
    radar_sweep,
    antenna_boing,
    satellite_dish,
    periscope,
    dog_ear_flop,
    cat_ear_twitch,
    sound_net,
    bat_listening,
    stethoscope,
    wizard_hat,
    mic_face,
    musical_notes,
    robot_ears,
    sonar_sub,
    tuning_fork,
    # Comedy specials.
    gossip_ear_spring,
    tin_can_phone,
    cat_dish,
    sneaky_ear_legs,
    tinfoil_antenna,
    wax_pop_ear,
    nosey_periscope,
    cheese_ears,
    spring_eyeball,
    elephant_ear,
    dog_head_cock,
    radar_runaway,
    sub_bloop,
]

for _i, _p in enumerate(_EAR_RECIPES, 1):
    SCENES.append(_make("ear_preset_%02d" % _i, _ear_sketch, _p))
for _i, _p in enumerate(_RADAR_RECIPES, 1):
    SCENES.append(_make("radar_preset_%02d" % _i, _radar_sketch, _p))
for _i, _p in enumerate(_DISH_RECIPES, 1):
    SCENES.append(_make("dish_preset_%02d" % _i, _dish_sketch, _p))
for _i, _p in enumerate(_ANT_RECIPES, 1):
    SCENES.append(_make("antenna_preset_%02d" % _i, _antenna_sketch, _p))
for _i, _p in enumerate(_SONAR_RECIPES, 1):
    SCENES.append(_make("sonar_preset_%02d" % _i, _sonar_sketch, _p))
for _i, _p in enumerate(_NET_RECIPES, 1):
    SCENES.append(_make("net_preset_%02d" % _i, _net_sketch, _p))
for _i, _p in enumerate(_CREATURE_RECIPES, 1):
    SCENES.append(_make("creature_preset_%02d" % _i, _creature_sketch, _p))
for _i, _p in enumerate(_PERI_RECIPES, 1):
    SCENES.append(_make("peri_preset_%02d" % _i, _peri_sketch, _p))
