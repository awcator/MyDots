#!/usr/bin/python3
# Tile camoufox (agent browser) windows on ws6: i3 tabs of <=10-window grids; re-grid on open/close.
# Only ws6 windows are tiled; ws7 (cf-alert captcha tabs) is left alone.
import math
import signal
import threading
import i3ipc
import Xlib.display
import Xlib.error
import Xlib.Xutil

WS = "6: 👽"
TABS = 10  # windows per i3 tab
i3 = i3ipc.Connection()      # events
cmd = i3ipc.Connection()     # commands from the timer thread
dpy = Xlib.display.Display()
dpy_lock = threading.Lock()


def clear_urgency(win_id):
    if not win_id:
        return
    with dpy_lock:
        try:
            w = dpy.create_resource_object("window", win_id)
            h = w.get_wm_hints()
            hints = {**h._data, "flags": h.flags & ~Xlib.Xutil.UrgencyHint} if h else {"flags": 0}
            w.set_wm_hints(hints=hints)
            dpy.sync()
        except Xlib.error.XError:
            pass


def clear_ws_urgency():
    for c in cmd.get_tree().leaves():
        if c.urgent:
            ws = c.workspace()
            if ws and ws.name in (WS, "_cftmp"):
                clear_urgency(c.window)


def windows():
    return sorted((c for c in cmd.get_tree().leaves()
                   if (c.window_class or "").lower() == "camoufox" and "on" not in (c.floating or "")
                   and c.workspace() and c.workspace().name in (WS, "_cftmp")),
                  key=lambda c: c.window)


def regrid(*_):
    w = [c.id for c in windows()]
    if not w:
        return
    groups = [w[i:i + TABS] for i in range(0, len(w), TABS)]   # one i3 tab per TABS windows
    q = lambda i, cmd: f"[con_id={i}] {cmd}"
    mv = lambda i, to: f"[con_id={to}] mark --add _cf{to}; [con_id={i}] move window to mark _cf{to}; [con_id={to}] unmark _cf{to}"
    # flatten via a throwaway workspace, then rebuild; one batch = one render, no flicker
    cmds = [q(i, "move container to workspace _cftmp") for i in w]
    cmds += [q(g[0], f'move container to workspace "{WS}"') for g in groups]
    cmds.append(q(w[0], "layout tabbed" if len(groups) > 1 else "layout splith"))
    for g in groups:                           # each tab = balanced grid
        cols = math.ceil(math.sqrt(len(g)))
        rows = [g[i:i + cols] for i in range(0, len(g), cols)]
        cmds.append(q(g[0], "split v"))
        for a, b in zip(rows, rows[1:]):       # stack row leaders vertically
            cmds.append(mv(b[0], a[0]))
        for r in rows:                         # then fill each row horizontally
            cmds.append(q(r[0], "split h"))
            for a, b in zip(r, r[1:]):
                cmds.append(mv(b, a))
    cmd.command("; ".join(cmds))
    clear_ws_urgency()


timer = None


def soon(_, e):
    # debounce: a burst of 40 tabs = 1 rebuild, not 40 (each rebuild remaps every window -> lag)
    global timer
    if (e.container.window_class or "").lower() != "camoufox":
        return
    if timer:
        timer.cancel()
    timer = threading.Timer(0.5, regrid)
    timer.start()


def on_usr1(*_):
    # cf-alert moved a captcha tab to/from ws7: re-grid ws6
    global timer
    if timer:
        timer.cancel()
    timer = threading.Timer(0.1, regrid)
    timer.start()


def on_urgent(_, e):
    if not e.container.urgent or not e.container.window:
        return
    c = cmd.get_tree().find_by_id(e.container.id)
    if not c:
        return
    ws = c.workspace()
    if ws and ws.name in (WS, "_cftmp"):
        clear_urgency(c.window)


signal.signal(signal.SIGUSR1, on_usr1)
regrid()
clear_ws_urgency()
i3.on(i3ipc.Event.WINDOW_NEW, soon)
i3.on(i3ipc.Event.WINDOW_CLOSE, soon)
i3.on(i3ipc.Event.WINDOW_URGENT, on_urgent)
i3.main()
