"""Desktop pet cat that lives on your desktop, along the bottom edge of the screen.

It walks along the top of the Dock and steps down to the bottom of the screen where the Dock
ends. It sits behind your app windows, so it only shows on the bare desktop (the menu option
"Desktop only" changes that). By default it stays on the floor and is click-through: mouse clicks pass straight through
it to whatever is underneath. Hold Option (the alt key) while the pointer is over the cat to
grab it (drag, throw, right-click menu). A menu-bar icon offers Quit and the other options at
any time. Roaming up the screen edges is still available as the option "Roam screen edges".

Sprites (sit, walk1, walk2, stand, sleep, look_up, look_down, wave, stretch, loaf) are made
by slice_sprites.py and must sit next to this file.
"""
import ctypes
import json
import math
import os
import random
import sys
import time
from collections import deque

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QAction, QCursor, QGuiApplication, QIcon, QPainter, QPixmap, QTransform
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

HERE = os.path.dirname(os.path.abspath(__file__))
SIZE = 160                   # must match CANVAS in slice_sprites.py

# The Dock is treated as a platform: the cat walks on top of it and steps down to the bottom of the
# screen on either side. Size and position are estimated from the Dock's settings and the apps
# you have open; correct them here if the estimate is off (all values in screen points).
DOCK_HEIGHT_OVERRIDE = None   # how tall the Dock is, e.g. 62. None = estimate
DOCK_SPAN_OVERRIDE = None     # exact (left, right) edges of the Dock, e.g. (450, 1020). None = estimate
DOCK_WIDTH_ADJUST = 0         # added to the Dock width: positive = wider, negative = narrower
DOCK_ESTIMATE_MARGIN = 40     # extra points on each side when the width can only be estimated, so a
                              # cat that guesses wrong stays on the Dock instead of hiding behind it

SPRITE_NAMES = ("sit", "walk1", "walk2", "stand", "sleep",
                "look_up", "look_down", "wave", "stretch", "loaf")
# which way each sprite looks in the artwork: -1 = left, 1 = right
NATIVE_FACING = {n: -1 for n in SPRITE_NAMES}
NATIVE_FACING.update({"sleep": 1, "look_down": 1})
WALK_CYCLE = ("walk1", "stand", "walk2", "stand")

# Edges of the visible screen (the area above the Dock and below the menu bar).
# The cat travels counter-clockwise: floor -> right wall -> ceiling -> left wall.
FLOOR, RIGHT, CEIL, LEFT = 0, 1, 2, 3
ROT = (0, -90, 180, 90)                     # sprite rotation per edge (feet toward the edge)
NORMAL = ((0, -1), (-1, 0), (0, 1), (1, 0))  # direction pointing away from each edge
EDGE_PULL = 260              # cursor this close to an edge pulls the cat onto that edge

GRAVITY = 2200.0
ACCEL = 900.0
MAX_CHASE_SPEED = 380.0
WANDER_SPEED = 95.0
POUNCE_SPEED = 1500.0        # cursor speed (px/s) that triggers a pounce
LOOK_DEADZONE = 35
TURN_COOLDOWN = 0.25


LOG_PATH = os.path.join(HERE, "pet.log")


def log(msg):
    """Print to stderr and append to pet.log next to this file (a LaunchAgent hides stderr)."""
    line = time.strftime("%H:%M:%S ") + msg
    print(line, file=sys.stderr)
    try:
        with open(LOG_PATH, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


SETTINGS_PATH = os.path.join(HERE, "pet_settings.json")


def load_settings():
    try:
        with open(SETTINGS_PATH) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(data):
    try:
        with open(SETTINGS_PATH, "w") as f:
            json.dump(data, f)
    except OSError as exc:
        log(f"could not save settings: {exc!r}")


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _get(d, key):
    try:
        return d.objectForKey_(key)
    except Exception:
        return None


def dock_info():
    """Estimate (height, width) of the Dock in points from its settings and the running apps.

    Works while the Dock is auto-hidden too. width is None when it can't be estimated."""
    try:
        from Foundation import NSUserDefaults
        prefs = NSUserDefaults.alloc().initWithSuiteName_("com.apple.dock")
        t = prefs.objectForKey_("tilesize")
        tile = float(t) if t is not None else 64.0      # macOS default icon size
    except Exception:
        return 75, None
    height = int(tile + 22)                             # icons + shelf padding + gap to the edge
    try:
        pinned, slots = set(), 1.0                      # Finder is always there
        for item in prefs.objectForKey_("persistent-apps") or []:
            kind = _get(item, "tile-type")
            if kind == "small-spacer-tile":
                slots += 0.5
            else:
                slots += 1.0
                if kind != "spacer-tile":
                    pinned.add(_get(_get(item, "tile-data"), "bundle-identifier"))
        from AppKit import NSWorkspace
        for app in NSWorkspace.sharedWorkspace().runningApplications():
            bid = app.bundleIdentifier()
            if app.activationPolicy() == 0 and bid and bid not in pinned and bid != "com.apple.finder":
                pinned.add(bid)
                slots += 1.0                            # running app that isn't pinned
        recents = 0
        show = prefs.objectForKey_("show-recents")
        if show is None or bool(show):
            for item in prefs.objectForKey_("recent-apps") or []:
                bid = _get(_get(item, "tile-data"), "bundle-identifier")
                if bid not in pinned and recents < 3:
                    recents += 1
        slots += recents
        slots += len(prefs.objectForKey_("persistent-others") or []) + 1   # folders + the Trash
        dividers = 2 if recents else 1
        width = slots * tile * 1.1 + dividers * tile * 0.55 + tile * 0.3
    except Exception:
        width = None
    return height, width


def measure_dock(screen_w):
    """Read the Dock's real position from the window server (needs no permission).

    Returns (best, found): found = every window the Dock owns as (layer, x, y, width, height),
    best = the one that looks like the Dock bar itself, or None if none does."""
    found = []
    try:
        import objc
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cg.CGWindowListCopyWindowInfo.restype = ctypes.c_void_p
        cg.CGWindowListCopyWindowInfo.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        ptr = cg.CGWindowListCopyWindowInfo(0, 0)      # every window, also an auto-hidden Dock's
        if not ptr:
            return None, found
        try:
            for w in objc.objc_object(c_void_p=ctypes.c_void_p(ptr)):
                if w.get("kCGWindowOwnerName") != "Dock":
                    continue
                b = w.get("kCGWindowBounds")
                if b:
                    found.append((int(w.get("kCGWindowLayer", 0)), float(b["X"]), float(b["Y"]),
                                  float(b["Width"]), float(b["Height"])))
        finally:
            cf.CFRelease(ptr)
    except Exception as exc:
        log(f"measuring the Dock failed: {exc!r}")
        return None, found
    # the bar is wide but not screen-wide (that one is an invisible overlay); tooltips are short
    bars = [f for f in found if 200 <= f[3] <= 0.97 * screen_w and 50 <= f[4] <= 300]
    return (max(bars, key=lambda f: f[3]) if bars else None), found


def desktop_level():
    """NSWindow level just above the desktop icons: behind every app window, above the wallpaper."""
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cg.CGWindowLevelForKey.restype = ctypes.c_int32
        cg.CGWindowLevelForKey.argtypes = [ctypes.c_int32]
        return int(cg.CGWindowLevelForKey(18)) + 1      # 18 = kCGDesktopIconWindowLevelKey
    except Exception:
        return -2147483603 + 1


class Pet(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(SIZE, SIZE)

        self.base = self.load_sprites()
        self.cache = {}

        # mouse pass-through (set up for real in apply_macos_fix once the NSWindow exists)
        self.ns_window = None
        self._ignoring = None
        self.click_through = True
        self.tray = None
        self.desktop_only = True                # behind all app windows, visible on the bare desktop
        self.level_desktop = desktop_level()

        # saved settings (the Dock width correction set from the menu)
        self.settings = load_settings()
        try:
            self.dock_adjust = float(self.settings.get("dock_adjust", DOCK_WIDTH_ADJUST))
        except (TypeError, ValueError):
            self.dock_adjust = float(DOCK_WIDTH_ADJUST)

        # geometry of the loop the cat walks around; by default it stays on the floor only
        self.roam = False
        self.refresh_bounds()
        self.floor_off = self.offset_at(self.b[0] + self.W / 2 + SIZE / 2)   # starts on the Dock
        self.last_bounds = time.monotonic()
        self.s = self.W / 2                     # position along the loop (starts mid-floor)
        self.surface, self.pos_x, self.pos_y = self.s_to_pos(self.s)

        # physics (vel_x is speed along the loop while walking, screen px/s while airborne)
        self.vel_x = 0.0
        self.vel_y = 0.0
        self.facing = -1      # in the sprite's own frame: -1 = left, 1 = right
        self.last_turn = 0.0

        # behaviour
        self.chase = True
        self.state = "idle"   # idle walk wave stretch loaf sleep wake air drag
        self.state_since = time.monotonic()
        self.walk_mode = "chase"      # chase / wander / home
        self.walk_target = 0.0
        self.walk_phase = 0.0
        self.look = "sit"             # sit / look_up / look_down while idle
        self.air_sprite = "wave"
        self.breath = 0
        self.pounce_cd = 0.0
        self.wave_cd = 0.0
        self.last_interact = time.monotonic()
        self.enter_idle(time.monotonic())

        # cursor tracking
        cur = QCursor.pos()
        self.last_cur = (cur.x(), cur.y())
        self.cursor_speed = 0.0
        self.last_cursor_move = 0.0

        # drag / throw / click
        self.drag_dx = 0.0
        self.drag_dy = 0.0
        self.samples = deque(maxlen=8)
        self.press_time = 0.0
        self.press_pos = (0.0, 0.0)

        self.last_tick = time.monotonic()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        self.timer.start(16)

        self.setup_tray()

    # ---------- setup ----------
    def load_sprites(self):
        out = {}
        for name in SPRITE_NAMES:
            pm = QPixmap(os.path.join(HERE, name + ".png"))
            if pm.isNull():
                print(f"warning: could not load {name}.png", file=sys.stderr)
            out[name] = pm
        return out

    def get_pixmap(self, name, flip, rot):
        key = (name, flip, rot)
        pm = self.cache.get(key)
        if pm is None:
            pm = self.base[name]
            if flip:
                pm = pm.transformed(QTransform().scale(-1, 1))
            if rot:
                pm = pm.transformed(QTransform().rotate(rot), Qt.TransformationMode.FastTransformation)
            self.cache[key] = pm
        return pm

    def find_ns_window(self):
        """The NSWindow behind this widget, found in up to three different ways."""
        import objc
        wid = int(self.winId())
        try:
            view = objc.objc_object(c_void_p=ctypes.c_void_p(wid))
            win = view.window()
            if win is not None:
                return win
        except Exception as exc:
            log(f"view.window() lookup failed: {exc!r}")
        from AppKit import NSApplication
        wins = list(NSApplication.sharedApplication().windows())
        for w in wins:                                   # the window whose content view is ours
            try:
                cv = w.contentView()
                if cv is not None and objc.pyobjc_id(cv) == wid:
                    return w
            except Exception:
                pass
        for w in wins:                                   # last resort: the only SIZE x SIZE window
            try:
                fr = w.frame()
                if abs(fr.size.width - SIZE) < 2 and abs(fr.size.height - SIZE) < 2:
                    return w
            except Exception:
                pass
        return None

    def apply_macos_fix(self):
        try:
            win = self.find_ns_window()
            if win is None:
                log("could not find the cat's NSWindow: it will stay above all windows and block clicks")
                return
            # on every Space, stays put during Mission Control, not part of the window cycle
            win.setCollectionBehavior_((1 << 0) | (1 << 4) | (1 << 6))
            self.ns_window = win
            self.apply_level()
            self._ignoring = None          # force the pass-through state to be applied
            log(f"NSWindow found; level is now {win.level()} (wanted {self.level_desktop} for desktop only)")
        except Exception as exc:  # keep running even if AppKit misbehaves
            log(f"macOS window fix failed: {exc!r}")

    # ---------- click-through ----------
    def set_ignore_mouse(self, ignore):
        """True = every click goes to the window underneath the cat."""
        if ignore == self._ignoring:
            return
        self._ignoring = ignore
        if self.ns_window is not None:
            self.ns_window.setIgnoresMouseEvents_(ignore)
        else:
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, ignore)

    # ---------- window level ----------
    def apply_level(self):
        """Desktop only: just above the desktop icons (behind app windows). Otherwise above everything."""
        if self.ns_window is not None:
            self.ns_window.setLevel_(self.level_desktop if self.desktop_only else 25)

    def set_desktop_only(self, on):
        self.desktop_only = on
        self.apply_level()

    def nudge_dock(self, delta):
        """Widen (+) or narrow (-) the Dock platform by delta points; 0 resets. Saved for next start.

        Needed because minimised windows add icons to the Dock that can't be detected."""
        self.dock_adjust = float(DOCK_WIDTH_ADJUST) if delta == 0 else self.dock_adjust + delta
        self.settings["dock_adjust"] = self.dock_adjust
        save_settings(self.settings)
        self.refresh_bounds()
        log(f"Dock width correction is now {self.dock_adjust:+.0f}")

    def set_click_through(self, on):
        self.click_through = on

    def update_mouse_passthrough(self, cx, cy):
        if not self.click_through or self.state == "drag":
            self.set_ignore_mouse(False)
            return
        over = (self.pos_x <= cx < self.pos_x + SIZE) and (self.pos_y <= cy < self.pos_y + SIZE)
        grab = bool(QGuiApplication.queryKeyboardModifiers() & Qt.KeyboardModifier.AltModifier)
        self.set_ignore_mouse(not (grab and over))

    # ---------- menu-bar icon ----------
    def setup_tray(self):
        try:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                return
            self.tray = QSystemTrayIcon(QIcon(self.base["sit"]), self)
            self.tray_menu = QMenu()
            self.populate_menu(self.tray_menu)
            self.tray.setContextMenu(self.tray_menu)
            self.tray.setToolTip("Desktop cat")
            self.tray.show()
        except Exception as exc:
            print(f"menu-bar icon unavailable: {exc}", file=sys.stderr)

    def populate_menu(self, menu):
        free = ("idle", "walk", "wave", "stretch", "loaf")

        def add(text, fn, checkable=False, checked=False):
            act = QAction(text, menu)
            if checkable:
                act.setCheckable(True)
                act.setChecked(checked)
                act.toggled.connect(fn)
            else:
                act.triggered.connect(lambda _=False: fn())
            menu.addAction(act)

        add("Chase cursor", self.set_chase, checkable=True, checked=self.chase)
        add("Click-through (hold Option to grab)", self.set_click_through, checkable=True,
            checked=self.click_through)
        add("Desktop only (hide behind app windows)", self.set_desktop_only, checkable=True,
            checked=self.desktop_only)
        add("Dock area: wider (+30)", lambda: self.nudge_dock(30))
        add("Dock area: narrower (-30)", lambda: self.nudge_dock(-30))
        add("Dock area: reset", lambda: self.nudge_dock(0))
        add("Roam screen edges", self.set_roam, checkable=True, checked=self.roam)
        add("Wave", lambda: self.state in free and self.set_state("wave"))
        add("Stretch", lambda: self.state in free and self.set_state("stretch"))
        add("Take a nap", lambda: self.state in free and self.surface == FLOOR and self.set_state("sleep"))
        menu.addSeparator()
        add("Quit Pet", QApplication.quit)

    # ---------- screen geometry ----------
    def refresh_bounds(self):
        """Walkable area = the screen below the menu bar, down to the physical bottom edge.

        The Dock is a platform inside it: its height and left/right edges are kept in
        dock_h / dock_l / dock_r and read by offset_at()."""
        screen = QApplication.primaryScreen()
        ag = screen.availableGeometry()
        sg = screen.geometry()
        b = (ag.left(), ag.top(), ag.left() + ag.width(), sg.top() + sg.height())
        height, width = dock_info()
        if DOCK_HEIGHT_OVERRIDE is not None:
            height = DOCK_HEIGHT_OVERRIDE
        source = "override"
        if DOCK_SPAN_OVERRIDE is not None:
            self.dock_l, self.dock_r = DOCK_SPAN_OVERRIDE
        else:
            best, found = measure_dock(sg.width())
            seen = tuple(tuple(round(v) for v in f) for f in found)
            if seen != getattr(self, "_seen_sig", None):
                self._seen_sig = seen
                log(f"Dock windows seen (layer, x, y, width, height): {list(seen)}")
            if best is not None:                        # the real thing: use it
                self.dock_l = best[1] - self.dock_adjust / 2
                self.dock_r = best[1] + best[3] + self.dock_adjust / 2
                source = "measured"
            else:                                       # fall back to the estimate, on the safe side
                if width is None:
                    width = 0.55 * sg.width()
                width += self.dock_adjust + 2 * DOCK_ESTIMATE_MARGIN
                mid = sg.left() + sg.width() / 2
                self.dock_l, self.dock_r = mid - width / 2, mid + width / 2
                source = "estimated"
        self.dock_h = height
        sig = (round(self.dock_l), round(self.dock_r), self.dock_h)
        if sig != getattr(self, "_dock_sig", None):
            self._dock_sig = sig
            log(f"screen {b}; Dock height {sig[2]}, span {sig[0]}..{sig[1]} ({source})")
        changed = b != getattr(self, "b", None)
        self.b = b
        self.W = max(1.0, float(b[2] - b[0] - SIZE))   # horizontal travel
        self.H = max(1.0, float(b[3] - b[1] - SIZE))   # vertical travel
        self.P = 2 * (self.W + self.H)                  # length of the whole loop
        return changed

    def offset_at(self, cx):
        """How far the floor is raised above the screen bottom at horizontal position cx."""
        return float(self.dock_h) if self.dock_l <= cx <= self.dock_r else 0.0

    def s_to_pos(self, s):
        """Loop position -> (edge, window x, window y)."""
        left, top, right, bottom = self.b
        s %= self.P
        if s <= self.W:                                  # floor, heading right
            return FLOOR, left + s, bottom - SIZE - self.floor_off
        s -= self.W
        if s <= self.H:                                  # right wall, heading up
            return RIGHT, float(right - SIZE), bottom - SIZE - s
        s -= self.H
        if s <= self.W:                                  # ceiling, heading left
            return CEIL, right - SIZE - s, float(top)
        s -= self.W
        return LEFT, float(left), top + s                # left wall, heading down

    def pos_to_s(self, x, y):
        """Window position -> (loop position, distance to the nearest edge)."""
        left, top, right, bottom = self.b
        floor_y = bottom - SIZE - self.offset_at(x + SIZE / 2)
        d = (abs(y - floor_y), abs(x - (right - SIZE)), abs(y - top), abs(x - left))
        edge = d.index(min(d))
        if edge == FLOOR:
            s = clamp(x - left, 0, self.W)
        elif edge == RIGHT:
            s = self.W + clamp((bottom - SIZE) - y, 0, self.H)
        elif edge == CEIL:
            s = self.W + self.H + clamp((right - SIZE) - x, 0, self.W)
        else:
            s = 2 * self.W + self.H + clamp(y - top, 0, self.H)
        return s, d[edge]

    def cursor_target_s(self, cx, cy):
        """Where on the loop the cat should stand to be next to the cursor."""
        left, top, right, bottom = self.b
        if self.roam:
            d = (bottom - cy, right - cx, cy - top, cx - left)
            edge = d.index(min(d))
            if d[edge] > EDGE_PULL:        # cursor mid-screen: stay on the current edge
                edge = self.surface
        else:
            edge = FLOOR
        x, y = cx - SIZE / 2, cy - SIZE / 2           # window position centred on the cursor
        if edge == FLOOR:
            return clamp(x - left, 0, self.W)
        if edge == RIGHT:
            return self.W + clamp((bottom - SIZE) - y, 0, self.H)
        if edge == CEIL:
            return self.W + self.H + clamp((right - SIZE) - x, 0, self.W)
        return 2 * self.W + self.H + clamp(y - top, 0, self.H)

    def shortest_delta(self, target):
        return ((target - self.s + self.P / 2) % self.P) - self.P / 2

    def home_target(self):
        """Nearest point on the floor, reached the shortest way round."""
        s = self.s % self.P
        if s <= self.W:
            return s
        t = self.W - 60 if (s - self.W) < (self.P - s) else 60
        return clamp(t, 0, self.W)

    def local_vec(self, vx, vy):
        """Screen vector -> the cat's own frame (x along its back, y toward its feet)."""
        a = math.radians(ROT[self.surface])
        return vx * math.cos(a) + vy * math.sin(a), -vx * math.sin(a) + vy * math.cos(a)

    # ---------- state helpers ----------
    def set_state(self, state, now=None):
        self.state = state
        self.state_since = now if now is not None else time.monotonic()

    def enter_idle(self, now):
        self.set_state("idle", now)
        self.vel_x = 0.0
        self.next_wander = now + random.uniform(6, 14)
        self.loaf_after = random.uniform(15, 25)
        self.sleep_after = self.loaf_after + random.uniform(15, 25)

    def start_walk(self, mode, now):
        self.walk_mode = mode
        self.set_state("walk", now)

    def set_chase(self, on):
        self.chase = on

    def set_roam(self, on):
        self.roam = on

    def face_cursor(self, now, lx):
        if abs(lx) > LOOK_DEADZONE:
            want = 1 if lx > 0 else -1
            if want != self.facing and now - self.last_turn > TURN_COOLDOWN:
                self.facing = want
                self.last_turn = now

    def update_look(self, lx, ly):
        """Sit, look up or look down at the cursor (with hysteresis so it doesn't flicker)."""
        if self.look == "sit":
            if ly < -200 and abs(lx) < 600:
                self.look = "look_up"
            elif ly > 60 and abs(lx) < 400:
                self.look = "look_down"
        elif self.look == "look_up":
            if not (ly < -140 and abs(lx) < 700):
                self.look = "sit"
        elif self.look == "look_down":
            if not (ly > 30 and abs(lx) < 500):
                self.look = "sit"

    # ---------- main loop ----------
    def tick(self):
        now = time.monotonic()
        dt = min(now - self.last_tick, 0.05)
        self.last_tick = now
        if dt <= 0:
            return

        if now - self.last_bounds > 3.0:            # Dock resized / hidden, display changed...
            self.last_bounds = now
            x, y = self.pos_x, self.pos_y
            if self.refresh_bounds():
                self.s = self.pos_to_s(x, y)[0]
            self.apply_level()                       # in case anything nudged the window level

        cur = QCursor.pos()
        cx, cy = cur.x(), cur.y()
        moved = math.hypot(cx - self.last_cur[0], cy - self.last_cur[1])
        self.last_cur = (cx, cy)
        self.cursor_speed += (moved / dt - self.cursor_speed) * min(1.0, dt * 10)
        if moved > 2:
            self.last_cursor_move = now
        since_move = now - self.last_cursor_move
        self.update_mouse_passthrough(cx, cy)

        wx, wy = self.pos_x, self.pos_y
        if self.state == "air":
            self.update_air(dt, now)
            wx, wy = self.pos_x, self.pos_y
        elif self.state != "drag":
            self.update_ground(dt, now, cx, cy, since_move)
            # climb onto the Dock / step down off it, smoothly
            target = self.offset_at(self.pos_x + SIZE / 2)
            step = (260.0 if target > self.floor_off else 700.0) * dt
            self.floor_off += clamp(target - self.floor_off, -step, step)
            self.surface, self.pos_x, self.pos_y = self.s_to_pos(self.s)
            wx, wy = self.pos_x, self.pos_y
            if self.state == "walk" and abs(self.vel_x) > 8:
                hop = abs(math.sin(self.walk_phase * math.pi / 2)) * 2.0   # little bob
                nx, ny = NORMAL[self.surface]
                wx, wy = wx + nx * hop, wy + ny * hop

        self.breath = 1 if (self.state == "sleep" and math.sin(now * 1.5) > 0) else 0
        self.move(int(round(wx)), int(round(wy)))
        self.update()

    def update_air(self, dt, now):
        left, top, right, bottom = self.b
        self.vel_y += GRAVITY * dt
        self.pos_x += self.vel_x * dt
        self.pos_y += self.vel_y * dt
        if self.pos_x < left:
            self.pos_x = float(left)
            self.vel_x = abs(self.vel_x) * 0.4
        elif self.pos_x > right - SIZE:
            self.pos_x = float(right - SIZE)
            self.vel_x = -abs(self.vel_x) * 0.4
        if self.pos_y < top:
            self.pos_y = float(top)
            self.vel_y = abs(self.vel_y) * 0.3
        floor_y = bottom - SIZE - self.offset_at(self.pos_x + SIZE / 2)   # the Dock is a platform
        if self.pos_y >= floor_y and self.vel_y >= 0:
            self.pos_y = float(floor_y)
            self.floor_off = bottom - SIZE - floor_y
            self.vel_x = 0.0
            self.vel_y = 0.0
            self.s = self.pos_to_s(self.pos_x, self.pos_y)[0]
            self.last_interact = now
            self.enter_idle(now)

    def update_ground(self, dt, now, cx, cy, since_move):
        st = self.state
        inactivity = now - max(self.last_cursor_move, self.last_interact)
        on_floor = self.surface == FLOOR
        lx, ly = self.local_vec(cx - (self.pos_x + SIZE / 2), cy - (self.pos_y + SIZE / 2))

        if st == "sleep":
            if self.cursor_speed > 250 and abs(lx) < 500:
                self.set_state("wake", now)
            return

        if st == "loaf":
            if since_move < 0.4 and self.cursor_speed > 120:
                self.enter_idle(now)          # get up and look at what's going on
            elif inactivity > self.sleep_after and now - self.state_since > 8:
                self.set_state("sleep", now)
            return

        # pounce on fast swipes close to the cat (only from the floor)
        if (
            self.chase
            and on_floor
            and st in ("idle", "walk")
            and self.cursor_speed > POUNCE_SPEED
            and abs(lx) < 260
            and abs(ly) < 300
            and now > self.pounce_cd
        ):
            d = 1 if lx > 0 else -1
            self.facing = d
            self.vel_x = d * 260.0
            self.vel_y = -480.0
            self.pounce_cd = now + 5
            self.air_sprite = "stretch"
            self.set_state("air", now)
            return

        if st == "wake":                       # woke up: lift head, then stretch
            if now - self.state_since > 0.6:
                self.set_state("stretch", now)
        elif st in ("stretch", "wave"):
            self.face_cursor(now, lx)
            if now - self.state_since > (2.2 if st == "stretch" else 1.6):
                self.enter_idle(now)
        elif st == "idle":
            self.vel_x = 0.0
            self.face_cursor(now, lx)
            self.update_look(lx, ly)
            chase_delta = self.shortest_delta(self.cursor_target_s(cx, cy))
            if not self.roam and not on_floor:
                self.walk_target = self.home_target()
                self.start_walk("home", now)
            elif self.chase and since_move < 1.5 and abs(chase_delta) > 140:
                self.start_walk("chase", now)
            elif inactivity > self.loaf_after:
                if on_floor:
                    self.set_state("loaf", now)
                else:                          # only nap on solid ground: go back down first
                    self.walk_target = self.home_target()
                    self.start_walk("home", now)
            elif now > self.next_wander and since_move > 3:
                r = random.random()
                if r < 0.25:
                    self.set_state("stretch", now)
                    self.next_wander = now + random.uniform(6, 14)
                elif r < 0.40:
                    self.set_state("wave", now)
                    self.next_wander = now + random.uniform(6, 14)
                else:
                    if self.roam and random.random() < 0.5:
                        self.walk_target = random.uniform(0, self.P)   # anywhere around the screen
                    else:
                        self.walk_target = random.uniform(0, self.W)   # somewhere along the Dock
                    self.start_walk("wander", now)
        elif st == "walk":
            self.update_walk(dt, now, cx, cy)

    def update_walk(self, dt, now, cx, cy):
        mode = self.walk_mode
        if mode == "chase":
            if not self.chase:
                self.enter_idle(now)
                return
            target, stop_dist = self.cursor_target_s(cx, cy), 60
        else:
            target, stop_dist = self.walk_target, 6
        delta = self.shortest_delta(target)

        if abs(delta) <= stop_dist:
            desired = 0.0
        else:
            d = 1 if delta > 0 else -1
            speed = min(MAX_CHASE_SPEED, 70 + abs(delta) * 1.2) if mode == "chase" else WANDER_SPEED
            desired = d * speed

        if self.vel_x < desired:
            self.vel_x = min(desired, self.vel_x + ACCEL * dt)
        else:
            self.vel_x = max(desired, self.vel_x - ACCEL * dt)

        self.s = (self.s + self.vel_x * dt) % self.P

        if abs(self.vel_x) > 8:
            self.facing = 1 if self.vel_x > 0 else -1
            self.walk_phase += dt * (4.0 + abs(self.vel_x) / 60.0)   # frames per second

        if desired == 0.0 and abs(self.vel_x) < 8:
            self.vel_x = 0.0
            near = math.hypot(cx - (self.pos_x + SIZE / 2), cy - (self.pos_y + SIZE / 2)) < 300
            if mode == "chase" and near and now > self.wave_cd:   # reached you: say hi
                self.wave_cd = now + 25
                self.set_state("wave", now)
            else:
                self.enter_idle(now)

    # ---------- drawing ----------
    def current_sprite_name(self):
        st = self.state
        if st == "drag":
            return "wave"
        if st == "air":
            return self.air_sprite
        if st in ("sleep", "stretch", "wave", "loaf"):
            return st
        if st == "wake":
            return "loaf"
        if st == "walk":
            return WALK_CYCLE[int(self.walk_phase) % len(WALK_CYCLE)]
        return {"sit": "sit", "look_up": "look_up", "look_down": "look_down"}[self.look]

    def current_rotation(self):
        return 0 if self.state in ("air", "drag") else ROT[self.surface]

    def paintEvent(self, _event):
        name = self.current_sprite_name()
        pm = self.get_pixmap(name, self.facing != NATIVE_FACING[name], self.current_rotation())
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        p.drawPixmap(0, self.breath, pm)
        p.end()

    # ---------- mouse ----------
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            gp = e.globalPosition()
            self.drag_dx = gp.x() - self.pos_x
            self.drag_dy = gp.y() - self.pos_y
            self.vel_x = self.vel_y = 0.0
            self.samples.clear()
            self.press_time = time.monotonic()
            self.press_pos = (gp.x(), gp.y())
            self.samples.append((self.press_time, gp.x(), gp.y()))
            self.set_state("drag")
            e.accept()

    def mouseMoveEvent(self, e):
        if self.state == "drag":
            gp = e.globalPosition()
            self.pos_x = gp.x() - self.drag_dx
            self.pos_y = gp.y() - self.drag_dy
            self.samples.append((time.monotonic(), gp.x(), gp.y()))

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.state == "drag":
            now = time.monotonic()
            gp = e.globalPosition()
            travelled = math.hypot(gp.x() - self.press_pos[0], gp.y() - self.press_pos[1])
            self.last_interact = now
            if travelled < 6 and now - self.press_time < 0.35:
                # plain click: wave hello where it stood
                self.surface, self.pos_x, self.pos_y = self.s_to_pos(self.s)
                self.set_state("wave", now)
                return
            vx = vy = 0.0
            recent = [s for s in self.samples if now - s[0] < 0.1]
            if len(recent) >= 2:
                t0, x0, y0 = recent[0]
                t1, x1, y1 = recent[-1]
                if t1 > t0:
                    vx = (x1 - x0) / (t1 - t0)
                    vy = (y1 - y0) / (t1 - t0)
            if self.roam and math.hypot(vx, vy) < 400:
                s, dist = self.pos_to_s(self.pos_x, self.pos_y)
                if dist < 120:                      # let go next to an edge: cling to it
                    self.s = s
                    self.surface, self.pos_x, self.pos_y = self.s_to_pos(self.s)
                    self.enter_idle(now)
                    return
            self.vel_x = clamp(vx, -1800.0, 1800.0)
            self.vel_y = clamp(vy, -1800.0, 1800.0)
            self.pounce_cd = now + 2
            self.air_sprite = "wave"
            self.set_state("air", now)

    def contextMenuEvent(self, e):
        menu = QMenu(self)
        self.populate_menu(menu)
        menu.exec(e.globalPos())


def main():
    app = QApplication(sys.argv)
    try:
        from AppKit import NSApplication, NSApplicationActivationPolicyAccessory
        NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    except Exception:
        pass
    try:
        open(LOG_PATH, "w").close()                  # fresh log on every start
    except OSError:
        pass
    pet = Pet()
    pet.show()
    pet.apply_macos_fix()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()