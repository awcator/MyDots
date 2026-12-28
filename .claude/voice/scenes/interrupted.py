"""Goofy cairo micro-scenes for the "interrupted" pill state.

Each scene draws only in the left icon area (~x 6..58, y 4..60) and never
sets text.  Interface: fn(cr, t, col, level) with t a frame counter.
"""
import math
import cairo

TAU = math.pi * 2
ROUND = cairo.LINE_CAP_ROUND
JOIN = cairo.LINE_JOIN_ROUND


def _rgba(col, a):
    return (col[0], col[1], col[2], a)


def _ell(cr, x, y, rx, ry):
    """Build an ellipse path (pycairo has no Context.ellipse)."""
    cr.save()
    cr.translate(x, y)
    cr.scale(rx, ry)
    cr.arc(0, 0, 1, 0, TAU)
    cr.restore()


def _rrect(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _burst(cr, cx, cy, n, r0, r1, phase, rgba, lw=1.5):
    cr.set_source_rgba(*rgba)
    cr.set_line_width(lw)
    cr.set_line_cap(ROUND)
    for i in range(n):
        a = phase + i * TAU / n
        cr.move_to(cx + math.cos(a) * r0, cy + math.sin(a) * r0)
        cr.line_to(cx + math.cos(a) * r1, cy + math.sin(a) * r1)
        cr.stroke()


def _capsule(cr, x1, y1, x2, y2, w, rgba):
    cr.set_line_width(w)
    cr.set_line_cap(ROUND)
    cr.set_source_rgba(*rgba)
    cr.move_to(x1, y1)
    cr.line_to(x2, y2)
    cr.stroke()


def scene_stop_sign(cr, t, col, level):
    cr.save()
    cr.translate(32, 31)
    cr.translate(math.sin(t * 1.7) * (0.5 + level), math.sin(t * 2.3) * 0.4)
    cr.rotate(math.sin(t * 0.9) * 0.10)
    r = 16
    cr.new_path()
    for i in range(8):
        a = math.pi / 8 + i * math.pi / 4
        x, y = math.cos(a) * r, math.sin(a) * r
        cr.line_to(x, y) if i else cr.move_to(x, y)
    cr.close_path()
    cr.set_source_rgba(*_rgba(col, 0.95))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.9)
    cr.set_line_width(2)
    cr.set_line_join(JOIN)
    cr.stroke()
    cr.set_source_rgba(1, 1, 1, 0.95)
    cr.rectangle(-8, -2.2, 16, 4.4)
    cr.fill()
    p = (t * 0.15) % 1.0
    cr.set_source_rgba(*_rgba(col, 0.5 * (1 - p) * (0.5 + level)))
    cr.set_line_width(1.6)
    cr.arc(0, 0, 17 + p * 7, 0, TAU)
    cr.stroke()
    cr.restore()


def scene_raised_hand(cr, t, col, level):
    cr.save()
    cr.translate(32, 33)
    cr.rotate(-0.08 + math.sin(t * 0.45) * (0.18 + 0.08 * level))
    cr.translate(0, math.sin(t * 0.45) * 1.2)
    for fx, ln in ((-7.5, -12), (-2.5, -15), (2.5, -14), (7.0, -10)):
        _capsule(cr, fx, 0, fx, ln, 4.6, _rgba(col, 0.95))
    _capsule(cr, -7, 4, -13, -2, 5.0, _rgba(col, 0.9))
    _ell(cr, 0, 5, 9, 8)
    cr.set_source_rgba(*_rgba(col, 0.92))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.55)
    cr.set_line_width(1.4)
    cr.stroke()
    for k in range(2):
        cr.set_source_rgba(1, 1, 1, 0.35 - k * 0.12)
        cr.set_line_width(1.5)
        cr.arc(-16 - k * 2, -4, 5 + k * 2, math.pi - 0.7, math.pi + 0.7)
        cr.stroke()
    cr.restore()


def scene_whistle(cr, t, col, level):
    cr.save()
    cr.translate(32, 32)
    cr.rotate(math.sin(t * 1.2) * 0.07 + level * 0.10)
    cr.set_source_rgba(*_rgba(col, 0.7))
    cr.set_line_width(2)
    cr.arc(1, -9, 4, math.pi * 0.9, math.pi * 2.2)
    cr.stroke()
    cr.set_source_rgba(*_rgba(col, 0.95))
    cr.rectangle(-16, -2.5, 13, 6)
    cr.fill()
    _ell(cr, 3, 1, 10, 8)
    cr.set_source_rgba(*_rgba(col, 0.95))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.75)
    cr.set_line_width(1.5)
    cr.stroke()
    cr.set_source_rgba(1, 1, 1, 0.85)
    _ell(cr, 7, 1, 2.2, 2.2)
    cr.fill()
    for k in range(3):
        flick = 0.30 + 0.70 * abs(math.sin(t * 0.8 + k * 1.7))
        y = -3 + k * 3
        x0 = -18 - (k % 2) * 2
        cr.set_source_rgba(1, 1, 1, 0.5 * flick)
        cr.set_line_width(1.6)
        cr.set_line_cap(ROUND)
        cr.move_to(x0, y)
        cr.line_to(x0 - 4, y)
        cr.stroke()
    cr.restore()


def scene_boxing_glove(cr, t, col, level):
    cr.save()
    cr.translate(32, 31)
    p = 0.5 + 0.5 * math.sin(t * 1.4)
    cr.scale(0.88 + 0.20 * p, 0.92 + 0.18 * p)
    cr.translate(math.sin(t * 2.6) * 0.8, 0)
    for k in range(3):
        y = -8 + k * 8
        cr.set_source_rgba(1, 1, 1, 0.15 + 0.25 * p)
        cr.set_line_width(1.4)
        cr.set_line_cap(ROUND)
        cr.move_to(-22, y)
        cr.line_to(-15, y)
        cr.stroke()
        cr.move_to(15, y)
        cr.line_to(22, y)
        cr.stroke()
    cr.save()
    cr.translate(-9, 4)
    cr.rotate(-0.5)
    _ell(cr, 0, 0, 4.8, 5.5)
    cr.set_source_rgba(*_rgba(col, 0.98))
    cr.fill()
    cr.restore()
    _ell(cr, 1, 1, 12, 11)
    cr.set_source_rgba(*_rgba(col, 0.98))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.8)
    cr.set_line_width(1.6)
    cr.stroke()
    cr.set_source_rgba(*_rgba(col, 0.72))
    _rrect(cr, -7, 9, 16, 7, 2.5)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.35)
    cr.set_line_width(1.2)
    for k in range(3):
        cr.move_to(-4 + k * 5, -6)
        cr.line_to(-4 + k * 5, -2.5)
        cr.stroke()
    cr.restore()


def scene_traffic_light(cr, t, col, level):
    cr.save()
    cr.translate(32, 32)
    cr.rotate(math.sin(t * 0.9) * 0.04)
    _rrect(cr, -10, -21, 20, 42, 6)
    cr.set_source_rgba(*_rgba(col, 0.22))
    cr.fill_preserve()
    cr.set_source_rgba(*_rgba(col, 0.9))
    cr.set_line_width(1.8)
    cr.stroke()
    blink = 0.55 + 0.45 * abs(math.sin(t * 0.35))
    glow = (t * 0.05) % 1.0
    cr.set_source_rgba(1, 0.85, 0.8, 0.35 * (1 - glow))
    cr.set_line_width(2)
    cr.arc(0, -12, 7 + glow * 6, 0, TAU)
    cr.stroke()
    cr.set_source_rgba(*_rgba(col, blink))
    _ell(cr, 0, -12, 5.5, 5.5)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.5)
    _ell(cr, -1.8, -13.8, 1.6, 1.6)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.14)
    _ell(cr, 0, 0, 5.5, 5.5)
    cr.fill()
    _ell(cr, 0, 12, 5.5, 5.5)
    cr.fill()
    cr.restore()


def scene_red_card(cr, t, col, level):
    cr.save()
    cr.translate(32, 34)
    lift = 2.5 + 2.5 * math.sin(t * 0.5)
    cr.rotate(-0.12 + 0.05 * math.sin(t * 0.5))
    cr.save()
    cr.translate(0, -lift)
    _rrect(cr, -8, -15, 16, 25, 2)
    cr.set_source_rgba(*_rgba(col, 0.97))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.85)
    cr.set_line_width(1.8)
    cr.stroke()
    cr.set_source_rgba(1, 1, 1, 0.22)
    cr.new_path()
    cr.move_to(-5, -13)
    cr.line_to(-1, -13)
    cr.line_to(-6, 7)
    cr.line_to(-8, 7)
    cr.close_path()
    cr.fill()
    cr.restore()
    cr.set_source_rgba(1, 1, 1, 0.9)
    _ell(cr, -4, 8, 4, 3)
    cr.fill()
    _ell(cr, 4, 8, 4, 3)
    cr.fill()
    for k in range(2):
        cr.set_source_rgba(1, 1, 1, 0.35 - k * 0.12)
        cr.set_line_width(1.4)
        cr.arc(0, 14, 7 + k * 2.5, 0.4, math.pi - 0.4)
        cr.stroke()
    cr.restore()


def scene_crossed_wires(cr, t, col, level):
    cr.save()
    cr.translate(32, 32)
    j = math.sin(t * 2.4) * 1.1
    cr.set_line_width(3.2)
    cr.set_line_cap(ROUND)
    cr.set_line_join(JOIN)
    cr.set_source_rgba(*_rgba(col, 0.9))
    cr.move_to(-21, 11)
    cr.line_to(-8, 11 + j)
    cr.line_to(-3, 3)
    cr.line_to(3, -3)
    cr.line_to(8, -11 - j)
    cr.line_to(21, -11)
    cr.stroke()
    cr.set_source_rgba(*_rgba(col, 0.6))
    cr.move_to(-21, -11)
    cr.line_to(-8, -11 - j)
    cr.line_to(-3, -3)
    cr.line_to(3, 3)
    cr.line_to(8, 11 + j)
    cr.line_to(21, 11)
    cr.stroke()
    r1 = 6 + 3 * abs(math.sin(t * 1.7))
    _burst(cr, 0, 0, 8, 3, r1, t * 0.5, (1, 0.95, 0.85, 0.95), 1.8)
    cr.set_source_rgba(1, 0.9, 0.75, 0.95)
    _ell(cr, 0, 0, 2.6, 2.6)
    cr.fill()
    for k in range(4):
        a = t * 0.9 + k * 1.9
        rr = 7 + 3 * math.sin(t * 1.3 + k)
        cr.set_source_rgba(1, 0.9, 0.8, 0.5 + 0.5 * math.sin(t * 2 + k))
        cr.arc(math.cos(a) * rr, math.sin(a) * rr, 1.1, 0, TAU)
        cr.fill()
    cr.restore()


def scene_zipper(cr, t, col, level):
    cr.save()
    cr.translate(32, 32)
    p = -20 + 40 * ((t * 0.04) % 1.0)
    cr.set_line_width(2.6)
    cr.set_line_cap(ROUND)
    cr.set_source_rgba(*_rgba(col, 0.55))
    cr.move_to(p, -1.5)
    cr.line_to(22, -9)
    cr.stroke()
    cr.move_to(p, 1.5)
    cr.line_to(22, 9)
    cr.stroke()
    cr.set_source_rgba(*_rgba(col, 0.85))
    cr.move_to(-22, 0)
    cr.line_to(p, 0)
    cr.stroke()
    cr.set_source_rgba(*_rgba(col, 0.95))
    x = -20.0
    while x < p - 1:
        cr.rectangle(x, -2.2, 2.4, 4.4)
        cr.fill()
        x += 3.4
    for k in range(4):
        q = (k + 1) / 5.0
        x = p + (22 - p) * q
        y = -9 * q
        cr.rectangle(x - 0.9, y - 1.2, 1.8, 2.4)
        cr.fill()
        cr.rectangle(x - 0.9, -y - 1.2, 1.8, 2.4)
        cr.fill()
    _rrect(cr, p - 3.2, -6.5, 6.4, 13, 2.2)
    cr.set_source_rgba(*_rgba(col, 1.0))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.9)
    cr.set_line_width(1.4)
    cr.stroke()
    cr.save()
    cr.translate(p, 6)
    cr.rotate(-0.2 + math.sin(t * 0.5) * 0.8)
    _capsule(cr, 0, 0, 0, 7, 3, (1, 1, 1, 0.85))
    cr.set_source_rgba(1, 1, 1, 0.5)
    cr.set_line_width(1.0)
    cr.arc(0, 3, 1.6, 0, TAU)
    cr.stroke()
    cr.restore()
    cr.restore()


def scene_push_back(cr, t, col, level):
    cr.save()
    cr.translate(32, 32)
    dx = 2.0 + 2.5 * abs(math.sin(t * 0.6)) + level
    for s in (1, -1):
        cr.save()
        cr.translate(s * dx, 0)
        cr.scale(s, 1)
        cr.new_path()
        cr.move_to(-18, 0)
        cr.line_to(-9, -6)
        cr.line_to(-9, -2.5)
        cr.line_to(2, -2.5)
        cr.line_to(2, 2.5)
        cr.line_to(-9, 2.5)
        cr.line_to(-9, 6)
        cr.close_path()
        cr.set_source_rgba(*_rgba(col, 0.95))
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.8)
        cr.set_line_width(1.4)
        cr.stroke()
        cr.restore()
    cr.set_source_rgba(1, 1, 1, 0.85)
    cr.set_line_width(3)
    cr.set_line_cap(ROUND)
    cr.move_to(0, -9)
    cr.line_to(0, 9)
    cr.stroke()
    for s in (1, -1):
        cr.set_source_rgba(1, 1, 1, 0.35 + 0.25 * abs(math.sin(t * 2)))
        cr.set_line_width(1.4)
        for yy in (-3, 3):
            cr.move_to(s * (15 + dx), yy)
            cr.line_to(s * (17.5 + dx), yy)
            cr.stroke()
    cr.restore()


def scene_alarm_bell(cr, t, col, level):
    cr.save()
    cr.translate(32, 29)
    cr.rotate(math.sin(t * 0.3) * (0.18 + 0.08 * level))
    for k in range(3):
        rr = 15 + k * 3.2 + 1.5 * abs(math.sin(t * 0.7))
        a = 0.5 * (1 - k / 3.0) * (0.5 + 0.5 * abs(math.sin(t * 0.7 - k)))
        cr.set_source_rgba(1, 1, 1, a)
        cr.set_line_width(1.6)
        cr.arc(0, -2, rr, -0.55, 0.55)
        cr.stroke()
        cr.arc(0, -2, rr, math.pi - 0.55, math.pi + 0.55)
        cr.stroke()
    cr.new_path()
    cr.arc(0, 0, 12, math.pi, TAU)
    cr.line_to(14, 8)
    cr.line_to(-14, 8)
    cr.close_path()
    cr.set_source_rgba(*_rgba(col, 0.95))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.8)
    cr.set_line_width(1.6)
    cr.stroke()
    cr.set_source_rgba(*_rgba(col, 0.85))
    cr.rectangle(-14, 8, 28, 3.4)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.85)
    cr.set_line_width(2.2)
    cr.arc(0, -13, 3.2, math.pi, TAU)
    cr.stroke()
    cr.set_source_rgba(1, 1, 1, 0.9)
    _ell(cr, 0, 13, 3.4, 3.0)
    cr.fill()
    cr.restore()


def scene_siren(cr, t, col, level):
    cr.save()
    cr.translate(32, 35)
    cr.save()
    cr.rotate(t * 0.11)
    cr.new_path()
    cr.move_to(0, 0)
    cr.line_to(20, -6.5)
    cr.line_to(20, 6.5)
    cr.close_path()
    cr.set_source_rgba(1, 1, 1, 0.16)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.22)
    cr.set_line_width(1.2)
    cr.stroke()
    cr.restore()
    _rrect(cr, -15, 6, 30, 8, 2.5)
    cr.set_source_rgba(*_rgba(col, 0.35))
    cr.fill_preserve()
    cr.set_source_rgba(*_rgba(col, 0.85))
    cr.set_line_width(1.5)
    cr.stroke()
    cr.new_path()
    cr.arc(0, 6, 12, math.pi, TAU)
    cr.close_path()
    cr.set_source_rgba(*_rgba(col, 0.9))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.8)
    cr.set_line_width(1.5)
    cr.stroke()
    glow = 0.55 + 0.45 * abs(math.sin(t * 0.6))
    cr.set_source_rgba(1, 0.9, 0.85, 0.25 * glow)
    _ell(cr, 0, 2, 9, 7)
    cr.fill()
    cr.set_source_rgba(1, 0.95, 0.9, 0.9 * glow)
    _ell(cr, -2, 1, 3.2, 2.8)
    cr.fill()
    for k in range(3):
        a = -2.4 + k * 0.35
        r0 = 14
        r1 = r0 + 5 * (0.5 + 0.5 * math.sin(t * 0.8 - k))
        cr.set_source_rgba(1, 1, 1, 0.35)
        cr.set_line_width(1.4)
        cr.move_to(math.cos(a) * r0, 6 + math.sin(a) * r0)
        cr.line_to(math.cos(a) * r1, 6 + math.sin(a) * r1)
        cr.stroke()
    cr.restore()


def scene_pie_face(cr, t, col, level):
    cr.save()
    cr.translate(32, 32)
    cr.rotate(math.sin(t * 0.9) * 0.05)
    cr.set_source_rgba(1, 0.93, 0.85, 0.95)
    _ell(cr, 0, 1, 13, 14)
    cr.fill()
    cr.set_source_rgba(*_rgba(col, 0.85))
    cr.set_line_width(1.6)
    _ell(cr, 0, 1, 13, 14)
    cr.stroke()
    cr.new_path()
    n = 10
    for i in range(n):
        a = i * TAU / n
        rr = 10.5 + 2.2 * math.sin(t * 0.8 + i * 2.1) + (3.0 if i % 2 == 0 else 0)
        x, y = math.cos(a) * rr, -2 + math.sin(a) * rr * 0.85
        cr.line_to(x, y) if i else cr.move_to(x, y)
    cr.close_path()
    cr.set_source_rgba(1, 0.99, 0.92, 1)
    cr.fill_preserve()
    cr.set_source_rgba(*_rgba(col, 0.35))
    cr.set_line_width(1.2)
    cr.stroke()
    for k in range(3):
        dx = -8 + k * 8
        ln = 3 + 3 * abs(math.sin(t * 1.1 + k))
        cr.set_source_rgba(1, 0.99, 0.92, 0.95)
        _ell(cr, dx, 8 + ln * 0.4, 2.0, ln * 0.7 + 1.5)
        cr.fill()
    for ex in (-4.5, 4.5):
        cr.set_source_rgba(1, 1, 1, 0.97)
        _ell(cr, ex, -1, 3.4, 3.6)
        cr.fill()
        cr.set_source_rgba(0.15, 0.1, 0.12, 0.95)
        _ell(cr, ex + 0.8, -0.5, 1.5, 1.7)
        cr.fill()
    cr.set_source_rgba(*_rgba(col, 0.9))
    cr.set_line_width(2.2)
    cr.arc(0, 4, 15, 0.35, math.pi - 0.35)
    cr.stroke()
    cr.restore()


def scene_exclaim(cr, t, col, level):
    cr.save()
    cr.translate(32, 53)
    cr.set_source_rgba(0, 0, 0, 0.28)
    _ell(cr, 0, 0, 7, 2.2)
    cr.fill()
    cr.restore()
    cr.save()
    cr.translate(32, 31)
    cr.translate(0, -abs(math.sin(t * 0.5)) * 6)
    sq = 1 + 0.16 * math.sin(t * 0.9)
    cr.scale(1.0 / max(sq, 0.5), sq)
    _burst(cr, 0, 0, 6, 15, 19, t * 0.4, (1, 1, 1, 0.35), 1.4)
    cr.set_line_width(8)
    cr.set_line_cap(ROUND)
    cr.set_source_rgba(*_rgba(col, 0.98))
    cr.move_to(0, -14)
    cr.line_to(0, -2)
    cr.stroke()
    _ell(cr, 0, 8, 4.2, 4.2)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.45)
    _ell(cr, -1.5, -12, 1.3, 3.0)
    cr.fill()
    _ell(cr, -1.4, 6.8, 1.2, 1.2)
    cr.fill()
    cr.restore()


def scene_door_slam(cr, t, col, level):
    cr.save()
    cr.translate(32, 32)
    th = 1.15 * (0.5 + 0.5 * math.cos(t * 0.18))
    near = max(0.0, 1.0 - th / 0.25)
    cr.translate(math.sin(t * 6.3) * near * 1.2, 0)
    cr.set_source_rgba(*_rgba(col, 0.10))
    cr.rectangle(-13, -20, 26, 40)
    cr.fill()
    cr.set_source_rgba(*_rgba(col, 0.75))
    cr.set_line_width(2.2)
    cr.rectangle(-13, -20, 26, 40)
    cr.stroke()
    fx = -13 + 24 * math.cos(th)
    cr.rectangle(-13, -17, max(0.5, fx + 13), 34)
    cr.set_source_rgba(*_rgba(col, 0.85))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.75)
    cr.set_line_width(1.4)
    cr.stroke()
    cr.set_source_rgba(1, 1, 1, 0.9)
    _ell(cr, fx - 2.5, 3, 1.8, 1.8)
    cr.fill()
    if near > 0.3:
        _burst(cr, 14, 0, 5, 3, 3 + 3.5 * near, t * 1.3, (1, 1, 1, 0.5 * near), 1.3)
    cr.restore()


def scene_hold_on_sticker(cr, t, col, level):
    cr.save()
    cr.translate(32, 32)
    cr.rotate(-0.12 + 0.07 * math.sin(t * 0.6))
    cr.translate(0, math.sin(t * 0.9))
    _rrect(cr, -18, -14, 36, 28, 5)
    cr.set_source_rgba(*_rgba(col, 0.9))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.9)
    cr.set_line_width(2.4)
    cr.stroke()
    cr.set_line_width(1)
    cr.set_source_rgba(1, 1, 1, 0.5)
    _rrect(cr, -14.5, -10.5, 29, 21, 3.5)
    cr.stroke()
    for fx, ln in ((-6, -7), (-2, -9), (2, -9), (6, -6)):
        _capsule(cr, fx, 3, fx, 3 + ln, 3.4, (1, 1, 1, 0.96))
    _capsule(cr, -6, 4, -11, 0, 3.4, (1, 1, 1, 0.96))
    cr.set_source_rgba(1, 1, 1, 0.96)
    _ell(cr, 0, 5, 7, 6)
    cr.fill()
    cr.new_path()
    cr.move_to(12, 14)
    cr.line_to(18, 14)
    cr.line_to(18, 8)
    cr.close_path()
    cr.set_source_rgba(1, 1, 1, 0.9)
    cr.fill()
    cr.set_source_rgba(*_rgba(col, 0.6))
    cr.set_line_width(1.2)
    cr.stroke()
    _burst(cr, -14, -15, 4, 1.5, 3.5, t * 0.5, (1, 1, 1, 0.5), 1.2)
    cr.restore()


def scene_scissors_wave(cr, t, col, level):
    cr.save()
    cr.translate(32, 30)
    snip = abs(math.sin(t * 0.55))
    a = 0.10 + 0.55 * snip
    for side in (-1, 1):
        cr.set_source_rgba(*_rgba(col, 0.8 if side < 0 else 0.8 - 0.35 * snip))
        cr.set_line_width(2.2)
        cr.set_line_cap(ROUND)
        x0, x1 = (-22, -2) if side < 0 else (2, 22)
        steps = 16
        for i in range(steps + 1):
            x = x0 + (x1 - x0) * i / steps
            y = 13 + 2.6 * math.sin(x * 0.55 - t * 0.15) + (0 if side < 0 else 2.5 * snip)
            cr.line_to(x, y) if i else cr.move_to(x, y)
        cr.stroke()
    cr.set_line_width(2.6)
    cr.set_source_rgba(*_rgba(col, 0.9))
    _ell(cr, -7.5, -8, 4.2, 5.0)
    cr.stroke()
    _ell(cr, 7.5, -8, 4.2, 5.0)
    cr.stroke()
    cr.set_line_width(2.2)
    cr.move_to(-7.5, -4)
    cr.line_to(0, -2)
    cr.stroke()
    cr.move_to(7.5, -4)
    cr.line_to(0, -2)
    cr.stroke()
    for s in (-1, 1):
        cr.save()
        cr.translate(0, -2)
        cr.rotate(s * a)
        cr.new_path()
        cr.move_to(-1.8, 0)
        cr.line_to(1.8, 0)
        cr.line_to(1.0, 15)
        cr.line_to(0, 18)
        cr.line_to(-1.0, 15)
        cr.close_path()
        cr.set_source_rgba(*_rgba(col, 0.95))
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.7)
        cr.set_line_width(1.0)
        cr.stroke()
        cr.restore()
    cr.set_source_rgba(1, 1, 1, 0.95)
    _ell(cr, 0, -2, 2.2, 2.2)
    cr.fill()
    cr.set_source_rgba(*_rgba(col, 0.9))
    cr.set_line_width(0.9)
    _ell(cr, 0, -2, 2.2, 2.2)
    cr.stroke()
    cr.restore()


def scene_pause_bars(cr, t, col, level):
    cr.save()
    cr.translate(32, 32)
    cr.translate(math.sin(t * 2.8) * 0.7, 0)
    p = (t * 0.05) % 1.0
    cr.set_source_rgba(1, 1, 1, 0.45 * (1 - p))
    cr.set_line_width(1.8)
    cr.arc(0, 0, 12 + p * 10, 0, TAU)
    cr.stroke()
    cr.set_source_rgba(*_rgba(col, 0.35 * (1 - p)))
    cr.arc(0, 0, 9 + p * 13, 0, TAU)
    cr.stroke()
    cr.set_line_cap(ROUND)
    cr.set_line_width(7.5)
    cr.set_source_rgba(*_rgba(col, 0.98))
    cr.move_to(-5.5, -12)
    cr.line_to(-5.5, 12)
    cr.stroke()
    cr.move_to(5.5, -12)
    cr.line_to(5.5, 12)
    cr.stroke()
    cr.set_source_rgba(1, 1, 1, 0.35)
    cr.set_line_width(1.6)
    cr.move_to(-6.8, -10)
    cr.line_to(-6.8, 10)
    cr.stroke()
    cr.move_to(4.2, -10)
    cr.line_to(4.2, 10)
    cr.stroke()
    cr.restore()


def scene_wagging_finger(cr, t, col, level):
    cr.save()
    cr.translate(32, 36)
    sw = math.cos(t * 0.8)
    cr.rotate(math.sin(t * 0.8) * 0.30)
    for k in range(2):
        cr.set_source_rgba(1, 1, 1, 0.35 - k * 0.12)
        cr.set_line_width(1.4)
        cx = (-1 if sw > 0 else 1) * (13 + k * 3)
        cr.arc(cx, -12, 4 + k * 2, -0.6, 0.6)
        cr.stroke()
    _capsule(cr, 0, 2, 0, -13, 5.2, _rgba(col, 0.95))
    _capsule(cr, -6, 2, -10, 7, 4.4, _rgba(col, 0.9))
    _ell(cr, 0, 7, 8.5, 7)
    cr.set_source_rgba(*_rgba(col, 0.95))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.7)
    cr.set_line_width(1.3)
    cr.stroke()
    cr.set_source_rgba(1, 1, 1, 0.35)
    cr.set_line_width(1.0)
    for k in range(2):
        cr.move_to(-4 + k * 3, 5)
        cr.line_to(-4 + k * 3, 11)
        cr.stroke()
    cr.restore()


# ---------------------------------------------------------------------------
# Slapstick families.  Each base drawer takes a parameter dict p (speed, scale,
# mirror, phase, pulse style, element count, jitter...) and is crossed with a
# set of parameter presets below, so every generated scene differs in both
# composition and motion.  The wrapper guarantees save/restore and never raises.
# ---------------------------------------------------------------------------

def _pulse(t, style):
    s = math.sin(t)
    if style == 0:
        return 0.5 + 0.5 * s
    if style == 1:
        return abs(s)
    if style == 2:
        return 1.0 - abs(s)
    return 0.5 + 0.5 * math.cos(t)


def _blob(cr, cx, cy, r_in, r_out, n, phase=0.0, rot=0.0):
    cr.new_path()
    for i in range(max(3, n) * 2):
        a = rot + phase + i * math.pi / max(3, n)
        r = r_out if i % 2 == 0 else r_in
        x, y = cx + math.cos(a) * r, cy + math.sin(a) * r
        cr.line_to(x, y) if i else cr.move_to(x, y)
    cr.close_path()


def _banana(cr, t, col, level, p):
    q = _pulse(t * 1.4, p["style"])
    j = p["jit"]
    n = 3 + p["n"] % 5
    cr.translate(math.sin(t * 6.0) * j * 0.5, 0)
    cr.set_line_cap(ROUND)
    for i in range(n):
        a = -math.pi * 0.88 + math.pi * 0.76 * i / (n - 1)
        rr = 12 + 2 * math.sin(t * 0.9 + i * 1.3) * q
        cr.set_line_width(3.0)
        cr.set_source_rgba(*_rgba(col, 0.9))
        cr.move_to(0, 13)
        cr.line_to(math.cos(a) * rr * 0.75, 13 + math.sin(a) * rr)
        cr.stroke()
        cr.set_source_rgba(1, 1, 1, 0.85)
        cr.arc(math.cos(a) * rr * 0.75, 13 + math.sin(a) * rr, 1.3, 0, TAU)
        cr.fill()
    cr.save()
    cr.translate(5, 6)
    cr.rotate(-0.7 + q * 0.9)
    _capsule(cr, 0, 0, 0, -13, 5.0, _rgba(col, 0.95))
    cr.set_source_rgba(1, 1, 1, 0.95)
    _ell(cr, 0, -16, 5.5, 3.2)
    cr.fill()
    cr.set_source_rgba(*_rgba(col, 0.8))
    cr.set_line_width(1.2)
    _ell(cr, 0, -16, 5.5, 3.2)
    cr.stroke()
    cr.restore()
    for k in range(n - 1):
        a = t * 0.7 + k * TAU / max(1, n - 1)
        rr = 9 + 3 * math.sin(t * 1.2 + k)
        x, y = math.cos(a) * rr, -12 + math.sin(a) * rr * 0.6
        cr.set_source_rgba(1, 1, 1, 0.6)
        cr.set_line_width(1.2)
        cr.move_to(x - 1.5, y)
        cr.line_to(x + 1.5, y)
        cr.move_to(x, y - 1.5)
        cr.line_to(x, y + 1.5)
        cr.stroke()


def _whoopee(cr, t, col, level, p):
    q = _pulse(t * 1.5, p["style"])
    n = p["n"]
    flat = 0.45 + 0.55 * q
    cr.translate(math.sin(t * 8) * p["jit"], 0)
    _ell(cr, 0, 7, 15, 4 + 9 * flat)
    cr.set_source_rgba(*_rgba(col, 0.95))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.7)
    cr.set_line_width(1.5)
    cr.stroke()
    cr.set_source_rgba(1, 1, 1, 0.35)
    cr.set_line_width(1.0)
    for k in range(n):
        yy = -3 + (k % 3) * 4
        xx = -8 + (k / max(n - 1, 1)) * 16
        cr.move_to(xx - 2, yy)
        cr.line_to(xx + 2, yy + 1.5)
        cr.stroke()
    _capsule(cr, -12, 7, -18, 3, 3.2, _rgba(col, 0.9))
    cr.set_source_rgba(1, 1, 1, 0.8)
    _ell(cr, -18, 3, 1.8, 1.8)
    cr.fill()
    for k in range(n):
        ph = (t * 0.25 + k / n) % 1.0
        x = -18 - ph * 1.5
        y = 3 - ph * 4 + math.sin(ph * 6 + k) * 1.5
        cr.set_source_rgba(1, 1, 1, 0.5 * (1 - ph))
        cr.set_line_width(1.2)
        cr.arc(x, y, 1.0 + ph * 1.5, 0, TAU)
        cr.stroke()
    ring = (t * 0.2) % 1
    cr.set_source_rgba(*_rgba(col, 0.4 * (1 - ring)))
    cr.set_line_width(1.4)
    _ell(cr, 0, 7, 10 + ring * 12, (4 + 9 * flat) * 0.8)
    cr.stroke()


def _record(cr, t, col, level, p):
    q = _pulse(t * 2.0, p["style"])
    n = p["n"]
    cr.translate(math.sin(t * 9) * p["jit"] * 0.6, math.cos(t * 7) * p["jit"] * 0.4)
    cr.save()
    cr.rotate(t * 0.25 * (0.3 + 0.7 * q))
    _ell(cr, 0, 0, 17, 17)
    cr.set_source_rgba(*_rgba(col, 0.18))
    cr.fill()
    cr.set_source_rgba(*_rgba(col, 0.85))
    cr.set_line_width(1.2)
    for k in range(3):
        _ell(cr, 0, 0, 14 - k * 3.5, 14 - k * 3.5)
        cr.stroke()
    _ell(cr, 0, 0, 5.2, 5.2)
    cr.set_source_rgba(*_rgba(col, 0.9))
    cr.fill()
    _ell(cr, 0, 0, 1.5, 1.5)
    cr.set_source_rgba(1, 1, 1, 0.95)
    cr.fill()
    cr.restore()
    cr.set_source_rgba(1, 1, 1, 0.9)
    cr.set_line_width(2.0)
    cr.set_line_join(JOIN)
    cr.move_to(-13, -3)
    for i in range(max(2, n)):
        xx = -13 + 26 * i / max(1, max(2, n) - 1)
        yy = -3 + (4 if i % 2 else -4)
        cr.line_to(xx, yy)
    cr.stroke()
    cr.set_line_width(3.0)
    cr.set_source_rgba(1, 1, 1, 0.85)
    cr.move_to(14, -15)
    cr.line_to(4, -5)
    cr.stroke()
    _ell(cr, 3, -4, 3.2, 2.2)
    cr.fill()
    _ell(cr, 14, -15, 3.4, 3.4)
    cr.set_source_rgba(*_rgba(col, 0.9))
    cr.fill()
    for k in range(max(2, n // 2)):
        y = 10 + k * 2.5
        cr.set_source_rgba(1, 1, 1, 0.35)
        cr.set_line_width(1.3)
        cr.move_to(-19, y)
        for i in range(3):
            cr.line_to(-14 + i * 2, y + (1.5 if i % 2 else -1.5))
        cr.stroke()


def _fuse(cr, t, col, level, p):
    q = _pulse(t * 1.3, p["style"])
    n = p["n"]
    cr.translate(math.sin(t * 11) * p["jit"] * 0.7, 0)
    _ell(cr, 0, 6, 12, 12)
    cr.set_source_rgba(*_rgba(col, 0.22))
    cr.fill_preserve()
    cr.set_source_rgba(*_rgba(col, 0.9))
    cr.set_line_width(1.8)
    cr.stroke()
    cr.set_source_rgba(1, 1, 1, 0.35)
    _ell(cr, -4, 2, 3.5, 2.5)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.8)
    cr.set_line_width(3.2)
    cr.set_line_cap(ROUND)
    cr.move_to(5, -5)
    cr.line_to(8, -9)
    cr.stroke()
    burn = 1 - 0.35 * q
    pts = ((8, -9), (11, -13), (13, -9), (14, -13))
    cr.set_source_rgba(1, 0.85, 0.5, 0.9)
    cr.set_line_width(1.8)
    cr.move_to(pts[0][0], pts[0][1])
    for x, y in pts[1:]:
        cr.line_to(x, y * burn)
    cr.stroke()
    sx, sy = 14, -13 * burn
    r1 = 3 + 2 * abs(math.sin(t * 3))
    _burst(cr, sx, sy, n, 1.2, r1, t * 0.8, (1, 0.95, 0.7, 0.95), 1.3)
    for k in range(n):
        ph = (t * 0.15 + k / n) % 1
        cr.set_source_rgba(1, 0.9, 0.5, 1 - ph)
        cr.arc(sx + math.sin(t * 2 + k) * 3 * ph, sy - ph * 10, 1.0, 0, TAU)
        cr.fill()
    ring = (t * 0.18) % 1
    cr.set_source_rgba(1, 0.85, 0.7, 0.4 * (1 - ring))
    cr.set_line_width(1.4)
    cr.arc(sx, sy, 2 + ring * 5, 0, TAU)
    cr.stroke()


def _ref(cr, t, col, level, p):
    q = _pulse(t * 1.8, p["style"])
    n = p["n"]
    cr.translate(math.sin(t * 13) * p["jit"] * 0.7, math.cos(t * 9) * p["jit"] * 0.4)
    for k in range(n):
        side = -1 if k % 2 else 1
        ph = (t * 0.12 + k / n) % 1
        ex = side * (12 + ph * 5)
        ey = -6 - ph * 9 + math.sin(t * 1.5 + k) * 1.5
        cr.set_source_rgba(1, 1, 1, 0.55 * (1 - ph))
        cr.set_line_width(1.4)
        cr.arc(ex, ey, 1.6 + ph * 2.2, 0, TAU)
        cr.stroke()
    _ell(cr, 0, 0, 13, 13)
    cr.set_source_rgba(*_rgba(col, 0.95))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.8)
    cr.set_line_width(1.6)
    cr.stroke()
    cr.set_source_rgba(0.12, 0.06, 0.08, 0.95)
    cr.set_line_width(2.2)
    cr.set_line_cap(ROUND)
    cr.move_to(-7.5, -5.5)
    cr.line_to(-2.5, -3.0)
    cr.stroke()
    cr.move_to(7.5, -5.5)
    cr.line_to(2.5, -3.0)
    cr.stroke()
    for ex in (-4.5, 4.5):
        cr.set_source_rgba(1, 1, 1, 0.97)
        _ell(cr, ex, -1.5, 2.8, 3.2)
        cr.fill()
        cr.set_source_rgba(0.1, 0.05, 0.08, 1)
        _ell(cr, ex, 0.5, 1.3, 1.6)
        cr.fill()
    cr.set_source_rgba(0.15, 0.05, 0.07, 0.95)
    _ell(cr, 0, 7, 4.0, 3.0 + 2.0 * q)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.8)
    _ell(cr, 0, 8, 2.0, 1.2 + 0.8 * q)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.5)
    cr.set_line_width(1.3)
    for k in range(2):
        cr.arc(10, 7, 4 + k * 3, -0.5, 0.8)
        cr.stroke()


def _karate(cr, t, col, level, p):
    q = _pulse(t * 2.2, p["style"])
    n = p["n"]
    cr.translate(math.sin(t * 17) * p["jit"] * 0.8, 0)
    gap = 1.5 + 6 * q
    cr.set_line_width(2.2)
    cr.set_line_cap(ROUND)
    for side in (-1, 1):
        cr.set_source_rgba(*_rgba(col, 0.85))
        x0, x1 = (-20, -gap) if side < 0 else (gap, 20)
        steps = 10
        for i in range(steps + 1):
            x = x0 + (x1 - x0) * i / steps
            y = 11 + 2.4 * math.sin(x * 0.8 + t * 0.2)
            cr.line_to(x, y) if i else cr.move_to(x, y)
        cr.stroke()
    hy = -8 + 16 * q
    cr.save()
    cr.translate(0, hy)
    cr.rotate(-0.1 + 0.2 * q)
    _capsule(cr, 0, -9, 0, 2, 5.0, _rgba(col, 0.95))
    _ell(cr, 0, 4, 3.2, 4.0)
    cr.set_source_rgba(*_rgba(col, 0.95))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.85)
    cr.set_line_width(1.3)
    cr.stroke()
    cr.restore()
    cr.set_source_rgba(1, 1, 1, 0.4)
    cr.set_line_width(1.3)
    cr.arc(0, hy - 8, 5, -2.4, -0.8)
    cr.stroke()
    if q > 0.65:
        _burst(cr, 0, 11, n, 1.5, 5 + 3 * q, t * 1.5, (1, 1, 1, 0.7 * (q - 0.5)), 1.3)
    for k in range(n):
        ph = (t * 0.2 + k / n) % 1
        cr.set_source_rgba(*_rgba(col, 0.7 * (1 - ph)))
        cr.arc((k - n / 2) * 2, 11 + ph * 6, 1.0, 0, TAU)
        cr.fill()


def _airbag(cr, t, col, level, p):
    q = _pulse(t * 2.0, p["style"])
    n = p["n"]
    cr.translate(math.sin(t * 15) * p["jit"] * 0.6, 0)
    cr.set_source_rgba(1, 1, 1, 0.7)
    cr.set_line_width(2.4)
    cr.arc(0, 14, 9, 0.15, math.pi - 0.15)
    cr.stroke()
    r = 6 + 6 * q
    _blob(cr, 0, -1, r, r * 1.45, n, phase=0.2, rot=t * 0.05)
    cr.set_source_rgba(1, 0.97, 0.9, 0.95)
    cr.fill_preserve()
    cr.set_source_rgba(*_rgba(col, 0.8))
    cr.set_line_width(1.6)
    cr.stroke()
    _blob(cr, 0, -1, r * 0.45, r * 0.7, max(3, n - 1), phase=t * 0.4)
    cr.set_source_rgba(*_rgba(col, 0.85))
    cr.fill()
    _burst(cr, 0, -1, n, r * 1.5, r * 1.5 + 4, -t * 0.5, (1, 1, 1, 0.6), 1.4)
    _rrect(cr, -4, 13, 8, 5, 1.5)
    cr.set_source_rgba(*_rgba(col, 0.9))
    cr.fill()


def _coffee(cr, t, col, level, p):
    q = _pulse(t * 1.6, p["style"])
    n = p["n"]
    cr.translate(math.sin(t * 7) * p["jit"] * 0.6, 0)
    cr.save()
    cr.translate(-3, -4)
    cr.rotate(-0.15 + 0.55 * q)
    _rrect(cr, -9, -9, 18, 18, 3)
    cr.set_source_rgba(1, 1, 1, 0.92)
    cr.fill_preserve()
    cr.set_source_rgba(*_rgba(col, 0.9))
    cr.set_line_width(1.8)
    cr.stroke()
    cr.set_source_rgba(*_rgba(col, 0.75))
    _ell(cr, 0, -5, 7, 2.4)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.9)
    cr.set_line_width(2.2)
    cr.arc(10, 2, 4.5, -1.3, 1.3)
    cr.stroke()
    cr.restore()
    _ell(cr, 5, 16, 13, 4)
    cr.set_source_rgba(*_rgba(col, 0.55))
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.4)
    _ell(cr, 2, 14.5, 4, 1.2)
    cr.fill()
    for k in range(n):
        ph = (t * 0.3 + k / n) % 1
        x = -8 + (k / max(n - 1, 1)) * 20
        y = 8 - math.sin(ph * math.pi) * (6 + 4 * (k % 3))
        cr.set_source_rgba(1, 1, 1, 0.9 * (1 - ph * 0.5))
        _ell(cr, x, y, 1.4, 2.0)
        cr.fill()
    for k in range(2):
        cr.set_source_rgba(1, 1, 1, 0.35)
        cr.set_line_width(1.2)
        x = -6 + k * 7
        cr.move_to(x, -14)
        for i in range(3):
            cr.line_to(x + (2 if i % 2 else -2), -14 + i * 3)
        cr.stroke()


def _spring_glove(cr, t, col, level, p):
    q = _pulse(t * 2.4, p["style"])
    n = p["n"]
    cr.translate(math.sin(t * 19) * p["jit"] * 0.6, 0)
    ext = 4 + 10 * q
    top = 4 - ext
    cr.set_source_rgba(1, 1, 1, 0.6)
    cr.set_line_width(1.8)
    cr.set_line_join(JOIN)
    cr.move_to(0, 17)
    for i in range(n * 2 + 1):
        y = 17 + (top - 17) * i / (n * 2 + 1)
        cr.line_to(5 if i % 2 else -5, y)
    cr.stroke()
    _ell(cr, 0, top - 3, 9, 8)
    cr.set_source_rgba(*_rgba(col, 0.97))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.8)
    cr.set_line_width(1.5)
    cr.stroke()
    _ell(cr, -8, top - 1, 3.5, 4)
    cr.set_source_rgba(*_rgba(col, 0.95))
    cr.fill()
    _rrect(cr, -6, top + 3, 12, 4, 1.5)
    cr.set_source_rgba(*_rgba(col, 0.7))
    cr.fill()
    for k in range(2):
        y = top - 10 - k * 4
        cr.set_source_rgba(1, 1, 1, 0.4)
        cr.set_line_width(1.2)
        cr.move_to(-10, y)
        cr.line_to(-6, y)
        cr.stroke()
        cr.move_to(6, y)
        cr.line_to(10, y)
        cr.stroke()


def _alarm_clock(cr, t, col, level, p):
    q = _pulse(t * 2.2, p["style"])
    n = p["n"]
    hop = abs(math.sin(t * 1.3)) * 5
    squash = 1 + 0.12 * math.sin(t * 2.6)
    cr.translate(math.sin(t * 10) * p["jit"] * 0.5, -hop)
    cr.set_source_rgba(1, 1, 1, 0.8)
    cr.set_line_width(2.2)
    cr.set_line_cap(ROUND)
    for sx in (-1, 1):
        cr.move_to(sx * 5, 10)
        cr.line_to(sx * 8, 17 - hop * 0.4)
        cr.stroke()
        _ell(cr, sx * 8, 17 - hop * 0.4, 3, 1.4)
        cr.fill()
    for sx in (-1, 1):
        _ell(cr, sx * 8, -10, 5, 4)
        cr.set_source_rgba(*_rgba(col, 0.9))
        cr.fill()
        cr.set_source_rgba(1, 1, 1, 0.6)
        cr.set_line_width(1.2)
        cr.stroke()
    for k in range(n):
        a = -math.pi / 2 + (k - (n - 1) / 2) * 0.25
        r0 = 13
        r1 = 13 + 3 * q
        cr.set_source_rgba(1, 1, 1, 0.5)
        cr.set_line_width(1.2)
        cr.move_to(math.cos(a) * r0, -2 + math.sin(a) * r0)
        cr.line_to(math.cos(a) * r1, -2 + math.sin(a) * r1)
        cr.stroke()
    cr.save()
    cr.scale(1.0 / max(squash, 0.5), squash)
    _ell(cr, 0, 0, 11, 11)
    cr.set_source_rgba(1, 1, 1, 0.93)
    cr.fill_preserve()
    cr.set_source_rgba(*_rgba(col, 0.9))
    cr.set_line_width(1.8)
    cr.stroke()
    _ell(cr, 0, 0, 8.5, 8.5)
    cr.set_source_rgba(*_rgba(col, 0.15))
    cr.fill()
    ticks = max(4, n)
    for k in range(ticks):
        a = k * TAU / ticks
        cr.set_source_rgba(1, 1, 1, 0.7)
        cr.set_line_width(0.9)
        cr.move_to(math.cos(a) * 6, math.sin(a) * 6)
        cr.line_to(math.cos(a) * 7.5, math.sin(a) * 7.5)
        cr.stroke()
    cr.set_source_rgba(0.12, 0.08, 0.1, 0.9)
    cr.set_line_width(1.6)
    cr.set_line_cap(ROUND)
    cr.move_to(0, 0)
    cr.line_to(math.cos(t * 0.35) * 5, math.sin(t * 0.35) * 5)
    cr.stroke()
    cr.move_to(0, 0)
    cr.line_to(math.cos(-t * 0.08) * 3.4, math.sin(-t * 0.08) * 3.4)
    cr.stroke()
    cr.restore()


def _jackbox(cr, t, col, level, p):
    q = _pulse(t * 2.6, p["style"])
    n = p["n"]
    cr.translate(math.sin(t * 12) * p["jit"] * 0.5, 0)
    _rrect(cr, -11, 7, 22, 12, 2)
    cr.set_source_rgba(1, 1, 1, 0.9)
    cr.fill_preserve()
    cr.set_source_rgba(*_rgba(col, 0.9))
    cr.set_line_width(1.6)
    cr.stroke()
    cr.set_source_rgba(*_rgba(col, 0.6))
    cr.set_line_width(1.2)
    cr.move_to(-8, 9)
    cr.line_to(8, 17)
    cr.stroke()
    cr.move_to(-8, 17)
    cr.line_to(8, 9)
    cr.stroke()
    cr.set_source_rgba(1, 1, 1, 0.85)
    cr.set_line_width(1.6)
    _ell(cr, 15, 13, 3, 3)
    cr.stroke()
    cr.move_to(15, 13)
    cr.line_to(18, 12)
    cr.stroke()
    hy = 4 - q * 12
    cr.set_source_rgba(1, 1, 1, 0.65)
    cr.set_line_width(1.6)
    cr.set_line_join(JOIN)
    cr.move_to(0, 7)
    for i in range(n * 2 + 1):
        y = 7 + (hy - 7) * i / (n * 2 + 1)
        cr.line_to(4 if i % 2 else -4, y)
    cr.stroke()
    _ell(cr, 0, hy - 5, 7.5, 7.5)
    cr.set_source_rgba(*_rgba(col, 0.95))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.8)
    cr.set_line_width(1.4)
    cr.stroke()
    for ex in (-2.6, 2.6):
        cr.set_source_rgba(0.1, 0.06, 0.08, 1)
        _ell(cr, ex, hy - 6, 1.4, 1.6)
        cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.9)
    cr.set_line_width(1.2)
    cr.arc(0, hy - 3.5, 2.2, 0.3, math.pi - 0.3)
    cr.stroke()
    cr.set_source_rgba(1, 1, 1, 0.9)
    _ell(cr, 0, hy - 12, 2.5, 2.5)
    cr.fill()


def _boot(cr, t, col, level, p):
    q = _pulse(t * 2.4, p["style"])
    n = p["n"]
    cr.translate(math.sin(t * 16) * p["jit"] * 0.6, 0)
    ext = 3 + 8 * q
    top = 4 - ext
    cr.set_source_rgba(1, 1, 1, 0.6)
    cr.set_line_width(1.8)
    cr.set_line_join(JOIN)
    cr.move_to(0, 18)
    for i in range(n * 2 + 1):
        y = 18 + (top - 18) * i / (n * 2 + 1)
        cr.line_to(5 if i % 2 else -5, y)
    cr.stroke()
    cr.save()
    cr.translate(2, top - 2)
    cr.rotate(-0.1 + 0.2 * q)
    cr.new_path()
    cr.move_to(-7, -6)
    cr.line_to(2, -6)
    cr.line_to(10, 0)
    cr.line_to(10, 4)
    cr.line_to(-7, 4)
    cr.close_path()
    cr.set_source_rgba(*_rgba(col, 0.95))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.8)
    cr.set_line_width(1.4)
    cr.stroke()
    cr.set_source_rgba(1, 1, 1, 0.85)
    cr.rectangle(-7, 4, 17, 2.5)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.6)
    cr.set_line_width(1.0)
    for k in range(2):
        cr.move_to(-4 + k * 3, -4)
        cr.line_to(-1 + k * 3, -1)
        cr.stroke()
    cr.restore()
    cr.set_source_rgba(1, 1, 1, 0.45)
    cr.set_line_width(1.3)
    for k in range(2):
        cr.move_to(14, top - 3 + k * 3)
        cr.line_to(19, top - 3 + k * 3)
        cr.stroke()


def _anvil(cr, t, col, level, p):
    q = _pulse(t * 1.8, p["style"])
    n = p["n"]
    drop = 10 - 16 * q
    for k in range(n):
        x = -8 + 16 * k / max(n - 1, 1)
        cr.set_source_rgba(1, 1, 1, 0.35)
        cr.set_line_width(1.2)
        y0 = drop - 12 - (k % 3) * 2
        cr.move_to(x, y0)
        cr.line_to(x, y0 + 5)
        cr.stroke()
    cr.save()
    cr.translate(math.sin(t * 20) * p["jit"] * 0.5, drop)
    cr.new_path()
    cr.move_to(-12, -6)
    cr.line_to(12, -6)
    cr.line_to(8, -1)
    cr.line_to(3, -1)
    cr.line_to(4, 3)
    cr.line_to(8, 6)
    cr.line_to(-8, 6)
    cr.line_to(-4, 3)
    cr.line_to(-3, -1)
    cr.line_to(-8, -1)
    cr.close_path()
    cr.set_source_rgba(*_rgba(col, 0.95))
    cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.8)
    cr.set_line_width(1.5)
    cr.stroke()
    cr.set_source_rgba(1, 1, 1, 0.3)
    cr.rectangle(-10, -5, 20, 2)
    cr.fill()
    cr.restore()
    cr.set_source_rgba(*_rgba(col, 0.7))
    cr.set_line_width(2.2)
    cr.set_line_cap(ROUND)
    cr.move_to(-18, 12)
    cr.line_to(-6, 11)
    cr.line_to(6, 11)
    cr.line_to(18, 12)
    cr.stroke()
    if q > 0.6:
        _burst(cr, 0, 12, n, 2, 5 + 3 * q, t * 1.6, (1, 1, 1, 0.7), 1.3)


def _cymbal(cr, t, col, level, p):
    q = _pulse(t * 3.0, p["style"])
    n = p["n"]
    cr.translate(math.sin(t * 22) * p["jit"] * 0.8, 0)
    sep = 2 + 9 * (1 - q)
    cr.set_source_rgba(1, 1, 1, 0.7)
    cr.set_line_width(2.0)
    cr.set_line_cap(ROUND)
    for s in (-1, 1):
        cr.move_to(s * (sep + 5), 12)
        cr.line_to(s * (sep + 9), 16)
        cr.stroke()
    for s in (-1, 1):
        cr.save()
        cr.translate(s * sep, -1)
        cr.rotate(s * (-0.5 + 0.25 * q))
        _ell(cr, 0, 0, 8.5, 4.5)
        cr.set_source_rgba(*_rgba(col, 0.9))
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.85)
        cr.set_line_width(1.4)
        cr.stroke()
        _ell(cr, 0, -1, 4.5, 1.8)
        cr.set_source_rgba(1, 1, 1, 0.4)
        cr.fill()
        cr.restore()
    _burst(cr, 0, -1, n, 2, 4 + 8 * q, t * 2.5, (1, 1, 1, 0.7), 1.4)
    cr.set_source_rgba(1, 1, 1, 0.25 * q)
    cr.set_line_width(1.4)
    _ell(cr, 0, -1, 9 + 5 * q, 6 + 2 * q)
    cr.stroke()


_BASES = [
    ("banana", _banana),
    ("whoopee", _whoopee),
    ("record", _record),
    ("fuse", _fuse),
    ("ref", _ref),
    ("karate", _karate),
    ("airbag", _airbag),
    ("coffee", _coffee),
    ("springglove", _spring_glove),
    ("clock", _alarm_clock),
    ("jackbox", _jackbox),
    ("boot", _boot),
    ("anvil", _anvil),
    ("cymbal", _cymbal),
]

_VARIANTS = [
    dict(spd=0.85, sc=0.86, mir=1, ph=0.0, style=0, jit=0.4, n=4, sway=0.0, swayamp=0.04, rot0=-0.03, off=-1),
    dict(spd=1.15, sc=1.00, mir=-1, ph=1.3, style=1, jit=1.0, n=5, sway=0.6, swayamp=0.08, rot0=-0.08, off=1),
    dict(spd=0.65, sc=1.10, mir=1, ph=2.1, style=2, jit=0.2, n=6, sway=0.0, swayamp=0.03, rot0=0.12, off=0),
    dict(spd=1.50, sc=0.90, mir=-1, ph=0.7, style=3, jit=1.4, n=3, sway=0.9, swayamp=0.12, rot0=0.04, off=2),
    dict(spd=1.00, sc=0.96, mir=1, ph=3.0, style=1, jit=0.7, n=7, sway=0.4, swayamp=0.05, rot0=0.05, off=-2),
    dict(spd=0.50, sc=1.05, mir=-1, ph=4.2, style=0, jit=0.0, n=8, sway=0.4, swayamp=0.06, rot0=-0.15, off=0),
    dict(spd=1.30, sc=0.88, mir=1, ph=5.1, style=2, jit=1.8, n=4, sway=1.1, swayamp=0.09, rot0=0.10, off=1),
]


def _make_scene(draw, name, params):
    def scene(cr, t, col, level):
        good = False
        try:
            cr.save()
            good = True
            cr.translate(32.0, 31.0 + params["off"])
            cr.rotate(params["rot0"] + math.sin(t * params["sway"] + params["ph"]) * params["swayamp"])
            cr.scale(params["sc"] * params["mir"], params["sc"])
            draw(cr, t * params["spd"], col, level, params)
        except Exception:
            pass
        finally:
            if good:
                try:
                    cr.restore()
                except Exception:
                    pass
    scene.__name__ = name
    return scene


_GENERATED = []
for _bname, _bfn in _BASES:
    for _i, _spec in enumerate(_VARIANTS):
        _p = dict(_spec)
        _GENERATED.append(_make_scene(_bfn, "%s_%02d" % (_bname, _i + 1), _p))
del _bname, _bfn, _i, _spec, _p

SCENES = [
    scene_stop_sign,
    scene_raised_hand,
    scene_whistle,
    scene_boxing_glove,
    scene_traffic_light,
    scene_red_card,
    scene_crossed_wires,
    scene_zipper,
    scene_push_back,
    scene_alarm_bell,
    scene_siren,
    scene_pie_face,
    scene_exclaim,
    scene_door_slam,
    scene_hold_on_sticker,
    scene_scissors_wave,
    scene_pause_bars,
    scene_wagging_finger,
] + _GENERATED
