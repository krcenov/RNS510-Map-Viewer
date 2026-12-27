"""The on-screen menus drawn from the head unit's own firmware screens
(research/hmi_firmware.py): exact layouts, HighLine skin images, VW Thesis
fonts and English texts from firmware 1500's A_HDD.frg, with the actions of
rns510_hmi. The viewer's only menus: without that firmware image the
viewer does not bring up the map.

Details: wiki Map Viewer Tool."""

import math
import os
import pickle
import re
import sys
import threading
import time
import tkinter as tk

from PIL import Image, ImageTk

import hmi_firmware as hfw
import native_core
import rns510_hmi as hmi

T = hmi.T
HERE = os.path.dirname(os.path.abspath(__file__))
# Newest firmware first; the first image present is used.
FIRMWARE_CANDIDATES = [os.path.join(HERE, "BASE", "Firmware", v, "APPS", "SILVER_1", "RNSMIDEC", "PROG", n)
                       for v, n in (("6276_MOD_C14", "A_HDD.FRG"), ("1500", "A_HDD.frg"))]
DEFAULT_FIRMWARE = next((p for p in FIRMWARE_CANDIDATES if os.path.exists(p)), FIRMWARE_CANDIDATES[0])
SKIN_NAMES = ("HighLine/Day", "Skoda/Day", "Sport/Day", "Touareg/Day", "Touareg/Night")
DEFAULT_DAY_SKIN, DEFAULT_NIGHT_SKIN = "Touareg/Day", "Touareg/Night"
ROW_TEMPLATE_SCREEN = "Menu_NAV_DEST_INPUT_CITY_LIST"   # single-text list rows
SETUP_DISABLED = {2680, 2682, 2683, 2686, 2687}          # Media, Telephone, Radio, Video, Voice control


class FwHmi:
    """Firmware screens and skin, loaded once."""

    def __init__(self, path, skin=DEFAULT_DAY_SKIN):
        self.fw = hfw.HmiFirmware(path)
        self._skins = {}
        self.set_skin(skin)
        self.screens = self.fw.screens()
        self._tpl = {}

    def set_skin(self, name):
        """Switch to firmware skin `name` (resources/VWModelTarget/<name>)."""
        if name not in self._skins:
            self._skins[name] = hfw.HmiSkin(self.fw, name)
        self.skin = self._skins[name]
        self.skin_name = name

    def templates(self, screen, list_name="List_1"):
        key = (screen, list_name)
        if key not in self._tpl:
            self._tpl[key] = hfw.list_templates(self.fw, self.screens[screen], list_name)
        return self._tpl[key]

    def row_template(self):
        return self.templates(ROW_TEMPLATE_SCREEN)

    def text(self, idx, *args):
        """Firmware text `idx` with %1, %2 ... replaced by `args`."""
        if not hasattr(self, "_texts"):
            self._texts = self.fw.texts()
        t = self._texts[idx] if 0 <= idx < len(self._texts) else ""
        for i in range(len(args), 0, -1):          # %10 before %1
            t = t.replace("%%%d" % i, str(args[i - 1]))
        return t

    def rule_text(self, screen, nargs, k=0, need=None):
        """The k-th text a screen's Rules class formats that takes exactly
        %1..%nargs (and contains `need`, if given), or None."""
        if not hasattr(self, "_texts"):
            self._texts = self.fw.texts()
        cache = self.__dict__.setdefault("_rule_ids", {})
        if screen not in cache:
            cache[screen] = self.fw.rule_text_ids(screen)
        hits = []
        for i in cache[screen]:
            t = self._texts[i] if 0 <= i < len(self._texts) else ""
            n = len(set(re.findall(r"%(\d+)", t)))
            if n == nargs and all("%%%d" % j in t for j in range(1, nargs + 1)) and (need is None or need in t):
                hits.append(i)
        return hits[k] if k < len(hits) else None


def start_loading(app, path=None, skin=DEFAULT_DAY_SKIN):
    """Load the firmware HMI on a worker thread; app.hmi_fw is set when done
    (None if the firmware image is missing or unreadable)."""
    path = path or DEFAULT_FIRMWARE
    app.hmi_fw = None
    app.hmi_fw_error = None
    if not os.path.exists(path):
        app.hmi_fw_error = "firmware image not found: %s" % path
        return None

    def work():
        try:
            app.hmi_fw = FwHmi(path, skin)
        except Exception as e:  # keep the simple menus on any failure
            app.hmi_fw_error = "%s: %s" % (type(e).__name__, e)
    t = threading.Thread(target=work, name="fw-hmi", daemon=True)
    t.start()
    return t


def available(app):
    return getattr(app, "hmi_fw", None) is not None


def _fit(w, h):
    s = min(w / 800.0, h / 480.0) if w > 1 and h > 1 else 1.0
    return s, (w - 800 * s) / 2.0, (h - 480 * s) / 2.0


class _Dispatch:
    """Click handling shared by full-screen panels and map overlays."""

    def _init_dispatch(self, app, screen, handlers, texts, states, hidden, shown, lists, on_back):
        self.app = app
        self.fwh = app.hmi_fw
        self.screen = screen
        self.tree = self.fwh.screens[screen] if isinstance(screen, str) else screen
        self.handlers = dict(handlers or {})
        self.texts = dict(texts or {})
        self.states = dict(states or {})
        self.hidden = set(hidden or ())
        self.shown = set(shown or ())
        self.lists = lists or {}
        self.on_back = on_back
        self.hotspots = []

    def hit(self, x, y):
        for name, ev, X, Y, W, H, state in self.hotspots:
            if X <= x < X + W and Y <= y < Y + H:
                if name in self.hidden:
                    continue
                return name, ev, state
        return None

    def dispatch(self, x, y):
        h = self.hit(x, y)
        if h is None:
            # a tap on no button: screens that take taps on their picture
            tap = getattr(self, "on_background_tap", None)
            if tap:
                tap(x, y)
            return
        name, ev, state = h
        if state == "disabled":
            return
        if isinstance(name, tuple):
            fn = self.handlers.get(name[0])
            self.last_event = ev           # which button of the row (rows with several)
            if fn:
                fn(name[1])
            return
        if ev in ("ScrollBar_Up", "ScrollBar_Down"):
            self.scroll(-1 if ev == "ScrollBar_Up" else 1)
            return
        fn = self.handlers.get(name) or self.handlers.get(ev)
        if fn:
            fn()
        elif ev in ("TopRow_Button", "CLOSE_BUTTON", "SpellerButton_Close"):
            self.back()

    def scroll(self, direction):
        for name, spec in self.lists.items():
            node = hfw.find_node(self.tree, name)
            pm = next((c for c in (node or {}).get("children", []) if c.get("cls") == "VWListLayoutFixPositions"),
                      None) if node else None
            page = len((pm or {}).get("AnchorsY") or [1]) or 1
            rows = len(spec.get("rows", []))
            off = spec.get("offset", 0) + direction * page
            spec["offset"] = max(0, min(off, max(0, rows - page)))
        self.refresh()

    def set_content(self, texts=None, states=None, hidden=None, lists=None):
        if texts:
            self.texts.update(texts)
        if states:
            self.states.update(states)
        if hidden is not None:
            self.hidden = set(hidden)
        if lists:
            self.lists.update(lists)
        self.refresh()

    def back(self):
        if self.on_back:
            self.on_back()
        else:
            self.destroy()


class FwOverlay(_Dispatch):
    """A firmware screen, or parts of one, drawn with OpenGL into the map
    canvas (MapGLFrame.set_screen_overlay): each region (a rectangle of the
    800x480 screen) becomes a textured quad with its alpha, so the map stays
    visible and draggable everywhere else. Clicks come from the map canvas
    (App._on_drag_start -> canvas_hit)."""

    def __init__(self, app, screen, regions, handlers=None, texts=None, states=None, hidden=(), shown=(),
                 on_back=None, origin=(0, 0), lists=None, opaque=False, parent=None, extra=None):
        self._init_dispatch(app, screen, handlers, texts, states, hidden, shown, lists, on_back)
        self.regions = regions
        self.origin = origin
        self.opaque = opaque      # a full screen: black behind, swallows every click
        self.extra = extra        # callable(cw, ch) -> more (image, x, y, w, h) quads
        self._alive = True
        self._shown = True
        self._geom = (1.0, 1.0, 0, 0)
        app.hmi_register(self)
        if parent is not None:
            parent.bind("<Destroy>", lambda e: e.widget is parent and self.destroy(), add="+")
        self.refresh()

    # hmi_register() expects a widget-like object
    def bind(self, *a, **k):
        return None

    def winfo_exists(self):
        return self._alive

    def winfo_ismapped(self):
        return self._alive and self._shown

    def place_forget(self):
        self._shown = False
        self.app.canvas.set_screen_overlay(id(self), [])

    def place(self, **kw):
        self._shown = True
        self.refresh()

    def lift(self):
        if self._alive and self._shown:
            self.app.canvas.set_screen_overlay(id(self), [])
            self.refresh()

    def render_image(self, base=None):
        base = Image.new("RGBA", (800, 480), (0, 0, 0, 255) if self.opaque else (0, 0, 0, 0))
        img, self.hotspots = self.fwh.skin.render(self.tree, self.texts, self.states, self.hidden, self.lists,
                                                  img=base, origin=self.origin, shown=self.shown)
        return img

    def _inputs(self):
        """Everything the screen's picture is drawn from, as bytes: equal
        bytes, equal picture (pickle writes the values, nested lists and
        row pictures included; sets are sorted first)."""
        return pickle.dumps((self.tree, self.texts, self.states, sorted(self.hidden, key=str),
                             sorted(self.shown, key=str), self.lists, self.origin, self.opaque,
                             self.regions, id(self.fwh.skin)), pickle.HIGHEST_PROTOCOL)

    def refresh(self):
        if not (self._alive and self._shown):
            return
        # The regions' pictures are drawn again only when what they are drawn
        # from changed (the map bar's clock, a typed letter ...); else the
        # same images go back to OpenGL, which keeps their textures.
        key = self._inputs()
        if key != getattr(self, "_drawn", None):
            img = self.render_image()
            # the unit's 800x480 pixels; OpenGL stretches each to its quad
            self._parts = [img if r == (0, 0, 800, 480) else img.crop((r[0], r[1], r[0] + r[2], r[1] + r[3]))
                           for r in map(tuple, self.regions)]
            self._drawn = key
        cv = self.app.canvas
        cw, ch = max(cv.winfo_width(), 1), max(cv.winfo_height(), 1)
        sx, sy = cw / 800.0, ch / 480.0
        self._geom = (sx, sy, 0, 0)
        items = [(part, int(round(x * sx)), int(round(y * sy)),
                  max(1, int(round(w * sx))), max(1, int(round(h * sy))))
                 for part, (x, y, w, h) in zip(self._parts, self.regions)]
        self._region_items = items
        cv.set_screen_overlay(id(self), items + (self.extra(cw, ch) if self.extra else []))

    def refresh_extra(self):
        """Redraw only the extra quads (a moving crosshair), reusing the
        rendered screen regions."""
        if not (self._alive and self._shown) or not hasattr(self, "_region_items"):
            return self.refresh()
        cv = self.app.canvas
        cw, ch = max(cv.winfo_width(), 1), max(cv.winfo_height(), 1)
        cv.set_screen_overlay(id(self), self._region_items + (self.extra(cw, ch) if self.extra else []))

    def canvas_hit(self, cx, cy):
        """A click at canvas pixel (cx, cy): dispatch it if it falls on one
        of this overlay's regions; True if the click was taken."""
        if not (self._alive and self._shown):
            return False
        sx, sy = self._geom[0], self._geom[1]
        x, y = cx / sx, cy / sy
        for (rx, ry, rw, rh) in self.regions:
            if rx <= x < rx + rw and ry <= y < ry + rh:
                self.dispatch(x, y)
                return True
        return False

    def destroy(self):
        if not self._alive:
            return
        self._alive = False
        try:
            self.app.canvas.set_screen_overlay(id(self), [])
        except Exception:
            pass
        if self in self.app.hmi_widgets:
            self.app.hmi_widgets.remove(self)
        for fn in getattr(self, "_on_destroy", []):
            fn()
        # The screen now on top shows the current state (NAV main after the
        # route changed in a sub-screen, the tour plan after a delete ...).
        top = next((w for w in reversed(self.app.hmi_widgets)
                    if isinstance(w, FwOverlay) and w.winfo_exists() and not getattr(w, "is_map_bar", False)),
                   None)
        fn = getattr(top, "refresh_state", None)
        if fn is not None:
            try:
                fn()
            except Exception:
                pass


class FwPanel(FwOverlay):
    """A firmware screen covering the whole unit screen (OpenGL layer)."""

    def __init__(self, app, screen, handlers=None, texts=None, states=None, hidden=(), shown=(), lists=None,
                 on_back=None, parent=None):
        super().__init__(app, screen, [(0, 0, 800, 480)], handlers, texts, states, hidden, shown, on_back,
                         lists=lists, opaque=True, parent=parent)


def blank_screen(app):
    """"Switch off display": a black screen until it is clicked."""
    tree = {"cls": "MGraphicPresSpace", "name": "DisplayOff", "children": []}
    ov = FwPanel(app, tree)
    ov.canvas_hit = lambda cx, cy: (ov.destroy(), True)[1]
    return ov


def refresh_all(app):
    """Redraw every open firmware screen (after a skin change)."""
    for w in list(getattr(app, "hmi_widgets", [])):
        targets = [w, getattr(w, "fw_panel", None)]
        for t in targets:
            if isinstance(t, (FwPanel, FwOverlay)) and t.winfo_exists():
                t.refresh()


def refresh_overlays(app):
    """Re-place map overlays after the unit's screen is resized."""
    for w in list(getattr(app, "hmi_widgets", [])):
        if isinstance(w, FwOverlay):
            w.refresh()


def _button_tree(app, name, text, x, y, w, h):
    """A copy of a real firmware button (Address entry's Save button) with
    new bounds and text, so its look follows the firmware and skin."""
    import copy
    src = hfw.find_node(app.hmi_fw.screens[ADDRESS_SCREEN], "Button_Save_1")
    node = copy.deepcopy(src)
    node["name"], node["EventSender"], node["Bounds"] = name, name, [x, y, w, h]
    for c in node.get("children", []):
        c["name"] = name + "_" + (c.get("name") or "")
        if c.get("cls") == "WLabel":
            c.pop("LabelIdx", None)
            c["Text"] = text
            c["HorizontalAlignment"] = 1
            c["Bounds"] = [20, c["Bounds"][1], w - 40, c["Bounds"][3]]
        else:
            c["Bounds"] = [0, 0, w, h]
    return node


# Buttons and rows the viewer adds to open firmware screens that no menu on
# the unit opens (the screens are the firmware's, only the button isn't):
# their text is red and says so.
UNREAL_COLOR = (235, 45, 45, 255)
UNREAL_NOTE = "button not in firmware"


def unreal_text(text):
    return "%s  (%s)" % (text, UNREAL_NOTE)


def _unreal_button(app, name, text, x, y, w, h):
    """A firmware-looking button the unit doesn't have: red text noting it."""
    # narrow buttons: the note on a second line
    node = _button_tree(app, name, unreal_text(text) if w >= 600 else "%s\n(%s)" % (text, UNREAL_NOTE),
                        x, y, w, h)
    for c in node.get("children", []):
        if c.get("cls") == "WLabel":
            c["ForceColor"] = UNREAL_COLOR
            if w < 600:
                c["Bounds"] = [c["Bounds"][0], 4, c["Bounds"][2], h - 8]
    return node


def _tree_with(app, screen, nodes):
    """A copy of `screen`'s tree with extra button nodes on top."""
    import copy
    t = copy.deepcopy(app.hmi_fw.screens[screen])
    t["children"][0]["children"][:0] = nodes
    return t


def pushup(app, items, bottom=395):
    """Push-up menu of skin buttons above the bottom row: items are
    (text, callback, enabled). A choice or a click elsewhere closes it."""
    for w in list(app.hmi_widgets):
        if getattr(w, "is_pushup", False):
            w.destroy()
            return None
    n = len(items) + 1
    h = 80 * n
    y0 = max(0, bottom - h)
    children = []
    handlers, states = {}, {}
    for k, item in enumerate(items):
        text, cb, enabled = item[:3]
        name = "PushUp_%d" % k
        unreal = len(item) > 3 and item[3]      # an item the unit doesn't have
        children.append((_unreal_button if unreal else _button_tree)(app, name, text, 200, y0 + 80 * k, 400, 80))
        if not enabled:
            states[name] = "disabled"
    children.append(_button_tree(app, "PushUp_close", T(349), 200, y0 + 80 * len(items), 400, 80))
    tree = {"cls": "MGraphicPresSpace", "name": "PushUp", "children": children}
    ov = FwOverlay(app, tree, [(200, y0, 400, h)], states=states)
    ov.is_pushup = True
    for k, item in enumerate(items):
        ov.handlers["PushUp_%d" % k] = (lambda c=item[1]: (ov.destroy(), c()))
    ov.handlers["PushUp_close"] = ov.destroy
    return ov


def _label_of(tree, button):
    node = hfw.find_node(tree, button)
    stack = [node] if node else []
    while stack:
        t = stack.pop()
        if t.get("cls", "").startswith(("WLabel", "VWGUITextfield")):
            return t.get("name")
        stack.extend(t.get("children", []))
    return None


# --------------------------------------------------------------------- NAV

def nav_screen(app):
    """The NAV main screen for the route state: Menu_NAV_MAIN_<GUIDANCE|
    NOGUIDANCE>_<SINGLEDESTMODE|TOURMODE> (guidance running or not; tour
    mode with stopovers)."""
    if app.hmi.wp_mode:
        if getattr(app, "wp_recording", None) is not None:
            return "Menu_NAV_MAIN_RECORDING_WPMODE"
        return "Menu_NAV_MAIN_GUIDANCE_WPMODE" if getattr(app, "wp_guiding", False) else \
            "Menu_NAV_MAIN_NOGUIDANCE_WPMODE"
    guid = "GUIDANCE" if (app.hmi.guidance and app.hmi.destination) else "NOGUIDANCE"
    mode = "TOURMODE" if (app.hmi.stopovers and app.hmi.destination) else "SINGLEDESTMODE"
    return "Menu_NAV_MAIN_%s_%s" % (guid, mode)


def tour_text(app, screen):
    """Text_2 of a tour-mode NAV main screen: the screen's own "Tour: %1 /
    Destination: %2 / Next stopover destination: %3" text (Rules)."""
    fwh = app.hmi_fw
    d, stops = app.hmi.destination, app.hmi.stopovers
    idx = fwh.rule_text(screen, 3)
    if idx is None:
        return T(1048, d["name"])
    return fwh.text(idx, app.hmi.tour_name or "—", d["name"], stops[0]["name"] if stops else "—")


def nav_main(app):
    """The NAV main screen (nav_screen): Start / Stop guidance, the tour
    text (tap it: the tour plan), memory, route, extras."""
    def texts():
        d = app.hmi.destination
        lon, lat = app.hmi_view_center()
        if p.screen.endswith("WPMODE"):
            return wp_texts(app, p.screen)
        if p.screen.endswith("TOURMODE"):
            t2 = tour_text(app, p.screen)
        else:
            t2 = T(1048, d["name"]) if d else T(1048, "—")
        return {"Text_2": t2, "Text_3": app.hmi_place_name(lon, lat)}

    def refresh():
        name = nav_screen(app)
        if name != p.screen:
            p.screen, p.tree = name, app.hmi_fw.screens[name]
        wp = p.screen.endswith("WPMODE")
        p.set_content(texts(), {"Button_6": "normal" if (wp or app.hmi.destination) else "disabled",
                                "Button_Save_1": "normal" if (wp or app.hmi.destination) else "disabled"})

    def start_stop():
        if p.screen == "Menu_NAV_MAIN_RECORDING_WPMODE":
            return wp_save_recording(app)
        if p.screen == "Menu_NAV_MAIN_GUIDANCE_WPMODE":
            app.wp_stop_guidance()
            return refresh()
        if p.screen == "Menu_NAV_MAIN_NOGUIDANCE_WPMODE":
            return wp_start_tour(app) if getattr(app, "wp_tour", None) else wp_load_list(app)
        if p.screen.startswith("Menu_NAV_MAIN_GUIDANCE"):
            app.hmi_stop_guidance()
            refresh()
        else:
            app.hmi_start_guidance()

    def text_area():
        if p.screen.endswith("TOURMODE"):
            tour_plan(app)
        elif p.screen.endswith("WPMODE") and getattr(app, "wp_tour", None):
            wp_tour_plan(app)                    # "Edit": the waypoint tour plan

    def route_menu():
        """Route: route options and blocked routes; with guidance the
        manoeuvre list and route list too; in waypoint mode the "Waypoint
        tour" menu."""
        if p.screen.endswith("WPMODE"):
            return wp_tour_menu(app)
        items = [(T(973), lambda: route_options(app), True),
                 (screen_title(app, "Menu_NAV_ROUTE_PERMANENT_MAIN"), lambda: blocked_routes(app), True)]
        if getattr(app, "route", None) is not None and p.screen.startswith("Menu_NAV_MAIN_GUIDANCE"):
            items += [(screen_title(app, "Menu_NAV_ROUTE_MANEUVERLIST_LIST"), lambda: maneuver_list(app), True),
                      (screen_title(app, "Menu_NAV_ROUTE_ROUTELIST_LIST"), lambda: route_list(app), True)]
        pushup(app, items)

    def save():
        if app.hmi.destination:
            app.hmi.add_to_memory(app.hmi.destination)
            app._set_status("%s: %s" % (T(811), app.hmi.destination["name"]))

    def memory():
        if p.screen.endswith("WPMODE"):
            return wp_memory_menu(app)
        if p.screen.endswith("TOURMODE"):
            # Tour mode: Load tour / Save tour / Edit tour memory.
            pushup(app, [(screen_title(app, "Menu_NAV_LOAD_TOUR_LIST"), lambda: load_tour_list(app), True),
                         (tour_save_label(app), lambda: save_tour(app), True),
                         (screen_title(app, "Menu_NAV_TOUR_MEM_MANAGE_MAIN"), lambda: tour_memory(app), True)])
            return
        pushup(app, [(T(799), lambda: dest_list(app, "memory"), True),
                     (T(811), save, app.hmi.destination is not None),
                     (T(804), lambda: mem_manage(app), True),
                     (app.hmi_fw.text(605), lambda: sd_import(app), True),
                     (screen_title(app, "Menu_NAV_LOAD_TOUR_LIST"), lambda: load_tour_list(app),
                      bool(app.hmi.tours))])

    def extras():
        wp_title = wp_mode_label(app)
        if p.screen.endswith("WPMODE"):
            def leave():
                app.hmi.wp_mode = False
                app.hmi.save()
                app.wp_guiding = False
                refresh()
            pushup(app, [(T(327), leave, getattr(app, "wp_recording", None) is None),
                         (T(817), lambda: curr_pos(app), True)])
            return

        def enter():
            app.hmi.wp_mode = True
            app.hmi.save()
            refresh()
        pushup(app, [(T(817), lambda: curr_pos(app), True), (T(846), lambda: home(app), True),
                     (T(2716), lambda: route_options(app), True), (wp_title, enter, True)])

    p = FwPanel(app, nav_screen(app), handlers={
        "Button_1": lambda: dest_input(app), "Button_2": memory, "Button_4": route_menu,
        "Button_5": extras, "Button_6": start_stop, "Text_Area_BTNField_1": text_area,
        "Button_Act_Pos_1": lambda: curr_pos(app), "Button_Route_Opt_1": lambda: route_options(app),
        "Button_Save_1": lambda: ((wp_manual_point(app) if (app.wp_recording or {}).get("manual")
                                   else app.wp_add_point()), refresh())
        if p.screen == "Menu_NAV_MAIN_RECORDING_WPMODE" else save(),
        "Button_NextWP_1": lambda: (app.wp_next(1), refresh()), "Button_PrevWP_1": lambda: (app.wp_next(-1), refresh()),
        "Button_Return_1": lambda: (app.wp_turn_around(), refresh()),
        "Button_SelectWP_1": lambda: wp_select(app, app.wp_tour)})
    p.refresh_state = refresh
    refresh()
    return p


# ---------------------------------------------------------------- tour plan

def tour_plan(app):
    """Menu_NAV_TP_MAIN "Tour plan": the starting point (current position),
    the stopovers and the destination; a row opens its details."""
    fwh = app.hmi_fw
    title_idx = fwh.rule_text("Menu_NAV_TP_MAIN", 1)

    def rows():
        lon, lat = app.hmi_view_center()
        return [app.hmi_place_name(lon, lat).split(" (")[0]] + [e["name"] for e in app.hmi.tour()]

    def reload():
        if not p.winfo_exists():
            return
        if not app.hmi.destination:
            p.destroy()
            return
        p.set_content(lists={"List_1": dict(p.lists["List_1"], rows=rows())})
    p = single_list(app, "Menu_NAV_TP_MAIN", fwh.text(title_idx, "—") if title_idx is not None else None,
                    rows(), lambda r: tour_detail(app, r, reload))
    p.refresh_state = reload
    return p


def tour_detail(app, k, on_change=None):
    """Menu_NAV_TP_MAIN_DETAIL for row k of the tour plan (0 = starting
    point): Prev / Next, show on map, delete (with confirmation), move to
    another position, new stopover, start guidance. The stopover type
    (direct / nearby) needs routing and stays greyed out."""
    fwh = app.hmi_fw
    screen = "Menu_NAV_TP_MAIN_DETAIL"
    cur = [k]

    def items():
        lon, lat = app.hmi_view_center()
        start = hmi.HmiState.entry(app.hmi_place_name(lon, lat).split(" (")[0], lon, lat)
        return [start] + app.hmi.tour()

    def body(e):
        return "%s\n%s  %s" % (e["name"], hmi.format_dms(e["lat"], "N", "S"), hmi.format_dms(e["lon"], "E", "W"))

    def leg_info(i):
        """(time text, distance text, "Remaining time" / "Arrival time") to
        tour item i from the route, or None without one."""
        r = getattr(app, "route", None)
        if r is None or i - 1 >= len(r.leg_end):
            return None
        from rns510_route import format_distance
        along = app.route_along()
        end = r.leg_end[i - 1]
        secs = max(0.0, r.time_at(end) - r.time_at(along))
        if app.hmi.settings.get("time_display") == "Remaining time":
            when, need = "%d:%02d h" % (secs // 3600, (secs % 3600) // 60), "Remaining time"
        else:
            when, need = time.strftime("%H:%M", time.localtime(time.time() + secs)), "Arrival time"
        return when, format_distance(max(0.0, end - along)), need

    def texts():
        its = items()
        i = cur[0]
        e = its[i]
        if i == 0:
            idx = fwh.rule_text(screen, 1, 1)                      # "Tour starting point:\n%1"
            return {"Text_2": fwh.text(idx, body(e)) if idx is not None else body(e)}
        li = leg_info(i)
        if i == len(its) - 1:
            if li:                                                 # "Destination: %1\n<time>: %2\nDistance: %3"
                idx = fwh.rule_text(screen, 3, 0, need=li[2])
                if idx is not None:
                    return {"Text_2": fwh.text(idx, body(e), li[0], li[1])}
            idx = fwh.rule_text(screen, 1, 0)                      # "Destination:\n%1"
            return {"Text_2": fwh.text(idx, body(e)) if idx is not None else body(e)}
        if li:                                                     # "Stopover destination %1 (direct):\n%2\n<time>..."
            idx = fwh.rule_text(screen, 4, 0, need=li[2])
            if idx is not None:
                return {"Text_2": fwh.text(idx, i, body(e), li[0], li[1])}
        idx = fwh.rule_text(screen, 2, 0)                          # "Stopover destination %1 (direct):\n%2"
        return {"Text_2": fwh.text(idx, i, body(e)) if idx is not None else body(e)}

    def states():
        n = len(items())
        st = {"PrevBtn_1": "normal" if cur[0] > 0 else "disabled",
              "NextBtn_1": "normal" if cur[0] < n - 1 else "disabled", "Type_1": "disabled"}
        for b in ("Delete_1", "Move_1"):
            st[b] = "disabled" if cur[0] == 0 else "normal"
        st["Move_1"] = "disabled" if cur[0] == 0 or n < 3 else "normal"
        return st

    def update():
        if not app.hmi.destination:
            p.destroy()
        else:
            cur[0] = max(0, min(cur[0], len(items()) - 1))
            p.set_content(texts(), states())
        if on_change:
            on_change()

    def step(d):
        cur[0] = max(0, min(len(items()) - 1, cur[0] + d))
        p.set_content(texts(), states())

    def delete():
        e = items()[cur[0]]

        def ok():
            tour = app.hmi.tour()
            del tour[cur[0] - 1]
            app.hmi.set_tour(tour)
            app._redraw()
            app.hmi_route_changed()
            update()
        pop = popup(app, "Overlay_PO_NAV_TP_INTDEST_DELETE_CONFIRM", {"Button1_1": ok})
        idx = fwh.rule_text("Overlay_PO_NAV_TP_INTDEST_DELETE_CONFIRM", 1)
        pop.set_content({"Text_1": fwh.text(idx, e["name"]) if idx is not None else e["name"]})

    def move():
        tour = app.hmi.tour()
        src = cur[0] - 1

        def pick(r):
            e = tour.pop(src)
            tour.insert(r, e)
            app.hmi.set_tour(tour)
            cur[0] = r + 1
            sel.destroy()
            app._redraw()
            app.hmi_route_changed()
            update()
        sel = single_list(app, "Menu_NAV_TP_INTDEST_MOVE_SEL", None, [e["name"] for e in tour], pick)

    def show():
        e = items()[cur[0]]
        preview_map(app, "Menu_NAV_TOURPLAN_INFO_MAP", e, e["name"])

    def start():
        app.hmi_start_guidance()
    p = FwPanel(app, screen, handlers={
        "PrevBtn_1": lambda: step(-1), "NextBtn_1": lambda: step(1), "Delete_1": delete, "Move_1": move,
        "Map_1": show, "New_1": lambda: dest_input(app), "Start_1": start},
        texts=texts(), states=states())
    p.refresh_state = update
    return p


def dest_input(app):
    """Menu_NAV_DEST_INPUT_MAIN_EU ("New destination")."""
    def home_():
        if app.hmi.home:
            app.hmi_go_to_destination(app.hmi.home)
        else:
            home(app)

    def poi():
        lon, lat = app.hmi_view_center()
        poi_location(app, lon, lat, T(708))
    return FwPanel(app, "Menu_NAV_DEST_INPUT_MAIN_EU", handlers={
        "Address_1": app.hmi_open_address_entry, "Poi_1": poi,
        "Map_GPS_1": lambda: map_gps(app, app.hmi_go_to_destination), "Home_1": home_,
        "Last_Dest_1": lambda: dest_list(app, "last"), "Top_Dest_1": lambda: dest_list(app, "fav"),
        "Dest_Memory_1": lambda: dest_list(app, "memory"), "SD_Card_pictures_1": lambda: sd_destinations(app)})


def single_list(app, screen, title_text, rows, on_pick, extra_handlers=None, title_widget=None):
    """A firmware list screen filled with one text per row."""
    tpl = app.hmi_fw.row_template()
    texts = {}
    if title_text is not None:
        lab = title_widget or _label_of(app.hmi_fw.screens[screen], "Title_2")
        if lab:
            texts[lab] = title_text
    handlers = {"List_1": lambda r: on_pick(r) if r < len(rows) else None}
    handlers.update(extra_handlers or {})
    return FwPanel(app, screen, handlers=handlers, texts=texts,
                   lists={"List_1": {"templates": tpl, "rows": [r if isinstance(r, str) else r[0] for r in rows],
                                     "offset": 0}})


def list_search(app, lst, labels, speller, notfound, button, search_text, all_text, min_rows=0):
    """A list's Search button: the free speller `speller`, then only the
    rows whose text holds what was typed (any case) and the button reads
    `all_text` (back to the whole list); nothing found: the `notfound`
    pop-up. Rows above `min_rows` only (fewer: the button is hidden).
    lst.row_map maps shown rows to `labels` indices."""
    lab = _label_of(lst.tree, button)
    lst.row_map = list(range(len(labels)))
    lst.search_text = ""

    def show(idx, text):
        lst.row_map, lst.search_text = idx, text
        hidden = set(lst.hidden)
        if len(labels) > min_rows or text:
            hidden.discard(button)
        else:
            hidden.add(button)
        lst.set_content({lab: all_text if text else search_text}, hidden=hidden,
                        lists={"List_1": dict(lst.lists["List_1"], rows=[labels[i] for i in idx], offset=0)})

    def press():
        if lst.search_text:                 # "Show all"
            show(list(range(len(labels))), "")
            return

        def ok(text):
            q = text.strip().upper()
            if not q:
                return
            idx = [i for i, s in enumerate(labels) if q in s.upper()]
            if not idx:
                popup(app, notfound)
                return
            show(idx, text)
        text_speller(app, speller, "", ok)
    lst.handlers[button] = press
    lst.shown = set(lst.shown) | {button}      # some start invisible
    show(lst.row_map, "")
    return lst


def dest_list(app, which):
    """Last destinations / Dest. memory / Fav. destinations: pick = the
    entry's details (Select goes there). More than 5 entries: Search
    (Menu_NAV_SELECT_<..>_SPELLER) filters the list, then "Show all"
    (Menu_NAV_SELECT_DESTMEM_LISTRules)."""
    titles = {"last": 1056, "memory": 1051, "fav": 1060}
    entries = app.hmi.list_named(which)

    def pick(r):
        dest_details(app, which, entries, p.row_map[r] if r < len(p.row_map) else r)
    title = T(titles[which])
    key = DEST_SCREENS[which]
    screen = "Menu_NAV_SELECT_%s_LIST" % key
    names = [e["name"] for e in entries]
    p = single_list(app, screen, title, names, pick,
                    title_widget=_label_of(app.hmi_fw.screens[screen], "Title_2"))
    p.set_content(hidden={"Search_Button_1", "ListOrder_ControlDropDown_1", "Button_1"})
    tx = app.hmi_fw.text
    list_search(app, p, names, "Menu_NAV_SELECT_%s_SPELLER" % key, "Overlay_PO_NAV_SELECT_%s_NOTFOUND" % key,
                "Search_Button_1", tx(775), tx(776), min_rows=5)
    return p


DEST_SCREENS = {"last": "LASTDEST", "memory": "DESTMEM", "fav": "TOPDEST"}

# VIP categories of a memory entry (Menu_NAV_EDIT_DEST_SEL_VIP, list item
# VWList_Item_1_83): (key, text index, skin icon); the map draws
# map/VIP_<key>.png at the entry.
VIP_CATEGORIES = [("None", 654, 14413), ("Business", 645, 14410), ("Infrastructure", 646, 14411),
                  ("Misc", 647, 14412), ("Private", 648, 14414), ("Recreation", 649, 14415),
                  ("Restaurant", 650, 14416), ("Shopping", 651, 14417), ("Sightseeing", 652, 14418),
                  ("Sport", 653, 14419)]


def mem_manage(app):
    """Menu_NAV_MEM_MANAGE_MAIN "Edit memory": the destination memory and
    last destinations lists to edit, and deleting either list whole
    (Overlay_PO_NAV_DEL_DEST_MEM_CONFIRM / _DEL_LASTDEST_MEM_CONFIRM)."""
    def states():
        return {"Button_1_1": "normal" if app.hmi.memory else "disabled",
                "Button_2_1": "normal" if app.hmi.last else "disabled",
                "Button_3_1": "normal" if app.hmi.memory else "disabled",
                "Button_4_1": "normal" if app.hmi.last else "disabled"}

    def clear(which, overlay):
        def ok():
            app.hmi.list_named(which).clear()
            app.hmi.save()
            p.set_content(states=states())
            app.hmi_map_option_changed()
        popup(app, overlay, {"Button1_1": ok})
    p = FwPanel(app, "Menu_NAV_MEM_MANAGE_MAIN", handlers={
        "Button_1_1": lambda: modify_list(app, "memory"),
        "Button_2_1": lambda: modify_list(app, "last"),
        "Button_3_1": lambda: clear("memory", "Overlay_PO_NAV_DEL_DEST_MEM_CONFIRM"),
        "Button_4_1": lambda: clear("last", "Overlay_PO_NAV_DEL_LASTDEST_MEM_CONFIRM")}, states=states())
    p.refresh_state = lambda: p.set_content(states=states())
    return p


def modify_list(app, which):
    """Menu_NAV_MODIFY_DEST_MEM_LIST / _LASTDEST_MEM_LIST: a row offers (as a
    push-up, with the firmware's texts) Edit/save entry (memory only),
    Destination data, Show on map and Delete."""
    screen = "Menu_NAV_MODIFY_DEST_MEM_LIST" if which == "memory" else "Menu_NAV_MODIFY_LASTDEST_MEM_LIST"
    base = screen[:-4]
    entries = app.hmi.list_named(which)

    def refresh():
        if lst.winfo_exists():
            lst.set_content(lists={"List_1": dict(lst.lists["List_1"], rows=[e["name"] for e in entries])})
        app.hmi_map_option_changed()

    def delete(e):
        def ok():
            if e in entries:
                entries.remove(e)
                app.hmi.save()
                refresh()
        pu = popup(app, "Overlay_PO_NAV_DEL_DEST_CONFIRM", {"Button1_1": ok})
        pu.set_content({"Text_1": app.hmi_fw.text(1578, e["name"])})

    def pick(r):
        e = entries[r]
        tx = app.hmi_fw.text
        items = [(tx(631), lambda: dest_edit_form(app, e, refresh), True)] if which == "memory" else []
        items += [(tx(623), lambda: modify_detail(app, base, e), True),
                  (tx(616), lambda: preview_map(app, base + "INFO_MAP", e, e["name"]), True),
                  (tx(656), lambda: delete(e), True)]
        pushup(app, items)
    lst = single_list(app, screen, None, [e["name"] for e in entries], pick)
    lst.set_content(hidden={"ListOrder_ControlDropDown_1"})
    return lst


def modify_detail(app, base, e):
    """Menu_NAV_MODIFY_<DEST|LASTDEST>_MEM_INFO_DETAIL: the entry's data,
    Show on map."""
    return FwPanel(app, base + "INFO_DETAIL", handlers={
        "ButtonSave_1": lambda: preview_map(app, base + "INFO_MAP", e, e["name"])},
        texts={"Text_2": "%s\n\n%s" % (e["name"], _object_text(app, e))})


def dest_edit_form(app, e, on_change=None, work=None):
    """Menu_NAV_EDIT_DEST_FORM "Edit/save entry" for a memory entry: Name
    (Menu_NAV_EDIT_DEST_NAME speller), VIP status (Menu_NAV_EDIT_DEST_SEL_VIP,
    its icon on the button), Save, Delete (Overlay_PO_NAV_DEL_DEST_CONFIRM_
    DELETE). Changes are kept in `work` until Save. Voice tags need voice
    control and are greyed out."""
    import copy
    work = dict(e) if work is None else work
    icons = {k: img for k, _t, img in VIP_CATEGORIES}
    tree = copy.deepcopy(app.hmi_fw.screens["Menu_NAV_EDIT_DEST_FORM"])
    for n in _walk(tree):
        if n.get("name") == "Icon_6":
            n["Image"] = icons.get(work.get("vip", "None"), 14413)

    def texts():
        data = "%s\n%s" % (app.hmi_fw.text(633, work["name"]), _object_text(app, work))
        return {"Text_2": data, "Text_3": work["name"]}

    def name():
        def ok(v):
            if v.strip():
                work["name"] = v.strip()
                p.set_content(texts())
        text_speller(app, "Menu_NAV_EDIT_DEST_NAME", work["name"], ok)

    def vip():
        def chosen(r):
            work["vip"] = VIP_CATEGORIES[r][0]
            lst.destroy()
            p.destroy()
            dest_edit_form(app, e, on_change, work)
        lst = single_list(app, "Menu_NAV_EDIT_DEST_SEL_VIP", None,
                          [app.hmi_fw.text(t) for _k, t, _i in VIP_CATEGORIES], chosen)

    def done():
        p.destroy()
        if on_change:
            on_change()

    def save():
        e.update(work)
        app.hmi.memory.sort(key=lambda x: x["name"].upper())
        app.hmi.save()
        done()

    def delete():
        def ok():
            if e in app.hmi.memory:
                app.hmi.memory.remove(e)
                app.hmi.save()
            done()
        pu = popup(app, "Overlay_PO_NAV_DEL_DEST_CONFIRM_DELETE", {"Button1_1": ok})
        pu.set_content({"Text_1": app.hmi_fw.text(1579, work["name"])})
    p = FwPanel(app, tree, handlers={"Button_Name_1": name, "Button_VIP_1": vip,
                                     "Button_OK_1": save, "Button_Delete_1": delete},
                texts=texts(), states={"Button_1": "disabled"})
    p.work = work
    return p


def dest_details(app, which, entries, k):
    """Menu_NAV_SELECT_<LASTDEST|DESTMEM|TOPDEST>_DETAILS: one entry with
    Prev / Next, Show on map (the list's _MAP screen) and Select."""
    base = "Menu_NAV_SELECT_%s_" % DEST_SCREENS[which]
    cur = [k]

    def texts():
        e = entries[cur[0]]
        return {"Text_2": "%s\n\n%s" % (e["name"], _object_text(app, e))}

    def states():
        return {"PrevBtn_1": "normal" if cur[0] > 0 else "disabled",
                "NextBtn_1": "normal" if cur[0] < len(entries) - 1 else "disabled"}

    def step(d):
        cur[0] = max(0, min(len(entries) - 1, cur[0] + d))
        p.set_content(texts(), states())
    p = FwPanel(app, base + "DETAILS", handlers={
        "PrevBtn_1": lambda: step(-1), "NextBtn_1": lambda: step(1),
        "MAPBtn_1": lambda: preview_map(app, base + "MAP", entries[cur[0]], entries[cur[0]]["name"]),
        "SelectBtn_1": lambda: app.hmi_go_to_destination(entries[cur[0]])},
        texts=texts(), states=states())
    return p


def home(app):
    """Menu_NAV_SETUP_HOME_MAIN."""
    def text():
        h = app.hmi.home
        return T(1081, h["name"]) if h else T(1076)

    def store(entry):
        app.hmi.home = hmi.HmiState.entry(entry["name"], entry["lon"], entry["lat"])
        app.hmi.save()
        app._set_status(T(1546, entry["name"]).replace("\n", " "))
        if p.winfo_exists():
            p.set_content({"Text_2": text()}, {"Button_2_1": "normal"})

    def current():
        lon, lat = app.hmi_view_center()
        store(hmi.HmiState.entry(app.hmi_place_name(lon, lat), lon, lat))

    def delete():
        app.hmi.home = None
        app.hmi.save()
        p.set_content({"Text_2": text()}, {"Button_2_1": "disabled"})

    def modify():
        pushup(app, [(T(626), lambda: app.hmi_open_address_entry(on_done=store), True),
                     (T(632), lambda: map_gps(app, store), True)])
    p = FwPanel(app, "Menu_NAV_SETUP_HOME_MAIN", handlers={"Button_1_1": current, "Button_2_1": delete,
                                                          "Button_3_1": modify},
                texts={"Text_2": text()}, states={"Button_2_1": "normal" if app.hmi.home else "disabled"})
    return p


def curr_pos(app):
    """Menu_NAV_CURR_POS_MAIN: the map centre stands in for the car."""
    lon, lat = app.hmi_view_center()
    name = app.hmi_place_name(lon, lat)
    entry = hmi.HmiState.entry(name, lon, lat)
    # Rows of the firmware's label column (string 538): Country, City,
    # Street, -, Elevation, GPS, Satellites.
    value = "—\n%s\n—\n\n—\n%s  %s\n—" % (name.split(" (")[0], hmi.format_dms(lat, "N", "S"),
                                          hmi.format_dms(lon, "E", "W"))

    def save():
        app.hmi.add_to_memory(entry)
        app._set_status(T(1531, name).replace("\n", " "))
    return FwPanel(app, "Menu_NAV_CURR_POS_MAIN", handlers={"ButtonSave_1": save},
                   texts={"TextField_Right_1": value})


def route_options(app):
    """Menu_NAV_ROUTE_OPTIONS: Route and Dynamic route cycle their values;
    the avoid boxes toggle; "Excluded rds." (RouteCriteriaPermBlockedRoutes)
    switches avoiding the excluded street sections, greyed out without any.
    Every change recalculates the route."""
    s = app.hmi.settings
    tree = app.hmi_fw.screens["Menu_NAV_ROUTE_OPTIONS"]
    route_vals = [("Fastest", 957), ("Shortest", 959), ("Most economic", 956)]
    dyn_vals = [("Off", 965), ("Manual", 963), ("Automatic", 961)]
    boxes = {"Highways_1": "avoid_motorways", "Ferry_1": "avoid_ferries", "Tollroads_1": "avoid_tolls",
             "Tunnel_1": "avoid_tunnels"}
    r_lab, d_lab = _label_of(tree, "ButtonRight_1"), _label_of(tree, "ButtonRight_2")

    def label(vals, key):
        return T(dict(vals).get(s.get(key), vals[0][1]))

    def texts():
        return {r_lab: label(route_vals, "route"), d_lab: label(dyn_vals, "dynamic_route")}

    def states():
        st = {b: "checked" if not s.get(k) else "normal" for b, k in boxes.items()}
        st["BlockedRouts_1"] = (("checked" if s.get("avoid_excluded", True) else "normal")
                                if app.hmi.permanent_blocks else "disabled")
        return st

    def cycle(vals, key):
        keys = [k for k, _ in vals]
        cur = s.get(key, keys[0])
        s[key] = keys[(keys.index(cur) + 1) % len(keys)] if cur in keys else keys[0]
        app.hmi.save()
        p.set_content(texts())
        app.hmi_route_changed()

    def toggle(b):
        s[boxes[b]] = not s.get(boxes[b])
        app.hmi.save()
        p.set_content(states=states())
        app.hmi_route_changed()
    handlers = {"ButtonLeft_1": lambda: cycle(route_vals, "route"),
                "ButtonRight_1": lambda: cycle(route_vals, "route"),
                "ButtonLeft_2": lambda: cycle(dyn_vals, "dynamic_route"),
                "ButtonRight_2": lambda: cycle(dyn_vals, "dynamic_route")}
    for b in boxes:
        handlers[b] = (lambda b=b: toggle(b))
    def excluded():
        if not app.hmi.permanent_blocks:
            return
        s["avoid_excluded"] = not s.get("avoid_excluded", True)
        app.hmi.save()
        p.set_content(states=states())
        app.hmi_route_changed()
    handlers["BlockedRouts_1"] = excluded
    p = FwPanel(app, "Menu_NAV_ROUTE_OPTIONS", handlers=handlers, texts=texts(), states=states())
    p.refresh_state = lambda: p.set_content(states=states())
    return p


# ----------------------------------------------------------------- Map/GPS

def map_gps(app, on_ok, title=None):
    """Menu_NAV_DEST_INPUT_MAP_GPS_MAIN over the live map, with a crosshair;
    drag the map to place it, or (the viewer's "Map/GPS joystick" option)
    hold the crosshair away from the centre to scroll, as the unit's WMap
    MAPType 1 does (App._joy_*)."""
    regions = [(0, 0, 800, 75), (10, 75, 100, 80), (10, 315, 100, 160), (700, 75, 100, 400)]
    tree = app.hmi_fw.screens["Menu_NAV_DEST_INPUT_MAP_GPS_MAIN"]
    title_lab = _label_of(tree, "Title_2")

    def pos_text():
        lon, lat = app.hmi_view_center()
        return "%s  %s" % (hmi.format_dms(lat, "N", "S"), hmi.format_dms(lon, "E", "W"))

    def point():
        lon, lat = app.hmi_view_center()
        return hmi.HmiState.entry(app.hmi_place_name(lon, lat), lon, lat)

    def ok():
        e = point()
        ov.destroy()
        on_ok(e)

    def save():
        e = point()
        app.hmi.add_to_memory(e)
        app._set_status("%s: %s" % (T(338), e["name"]))

    def gps():
        lon, lat = app.hmi_view_center()
        pushup(app, [(T(637), lambda: gps_speller(app, "lat", lat, lambda v: app.hmi_show_on_map(lon, v)), True),
                     (T(638), lambda: gps_speller(app, "lon", lon, lambda v: app.hmi_show_on_map(v, lat)), True)])
    texts = {"Text_1": pos_text()}
    if title and title_lab:
        texts[title_lab] = title
    ov = FwOverlay(app, "Menu_NAV_DEST_INPUT_MAP_GPS_MAIN", regions, handlers={
        "OK_Button_1": ok, "Save_Button_1": save, "GPS_Button_1": gps,
        "ZoomPlus_Button_1": lambda: app.on_knob_zoom(1), "ZoomMinus_Button_1": lambda: app.on_knob_zoom(-1),
        "RocketZoom_Button_1": app.hmi_overview}, texts=texts,
        extra=lambda cw, ch: _crosshair(app, getattr(app, "_drag_start", None) is not None
                                        or getattr(app, "_joy", None) is not None))
    # This screen's map has its own centre point (400, 265): the crosshair
    # sits there while it is open.
    app.set_map_focus(MAP_GPS_SCREEN)
    app._map_gps_overlay = ov
    ov._on_destroy = [lambda: app.set_map_focus(MAP_SCREEN), lambda: setattr(app, "_map_gps_overlay", None)]
    ov.refresh()
    last = [None, False]

    def tick():
        if not ov.winfo_exists():
            return
        t = pos_text()
        dragging = getattr(app, "_drag_start", None) is not None or getattr(app, "_joy", None) is not None
        if t != last[0]:
            last[0] = t
            ov.set_content({"Text_1": t})
        elif dragging != last[1]:
            ov.refresh()
        last[1] = dragging
        app.root.after(200 if dragging else 400, tick)
    tick()
    return ov


def _crosshair(app, pressed=False):
    """The Map/GPS graticule at the map's centre point (one GL quad): the
    skin image its WMap names (GraticuleAppearanceUp, or ...Pressed while
    the map is dragged), scaled with the screen; moved by the joystick
    offset while it is held."""
    node = hfw.find_node(app.hmi_fw.screens[MAP_GPS_SCREEN], "Map_1") or {}
    img = app.hmi_fw.skin.image(node.get("GraticuleAppearancePressed" if pressed else "GraticuleAppearanceUp",
                                         11006 if pressed else 11007))
    if img is None:
        return []
    cv = app.canvas
    sx, sy = max(cv.winfo_width(), 1) / 800.0, max(cv.winfo_height(), 1) / 480.0
    w, h = max(1, int(round(img.width * sx))), max(1, int(round(img.height * sy)))
    fx, fy = app.map_focus_px()
    joy = getattr(app, "_joy", None)
    if joy:
        fx += joy["off"][0] * sx
        fy += joy["off"][1] * sy
    key = (id(img), w, h)
    cache = app.__dict__.setdefault("_crosshair_cache", {})
    if key not in cache:
        cache.clear()
        cache[key] = img.convert("RGBA").resize((w, h), Image.LANCZOS)
    return [(cache[key], int(round(fx - w / 2.0)), int(round(fy - h / 2.0)), w, h)]


def joystick_spec(app, screen):
    """The joystick of a WMap with MAPType 1 (Map/GPS), from its properties
    and WMap$MouseInputHandler: a press on the graticule ("size", its image)
    moves it with the finger up to "max" (MaxRange) from the centre point;
    while it is outside the "neutral" box (Neutral) the map scrolls at
    "speed" (SpeedFactorX/Y, taken as screen pixels per second); released,
    it returns to the centre after "timeout" ms (TimeoutCenter). All in
    800x480 screen pixels. None for any other map."""
    n = map_node(app, screen)
    if n.get("MAPType") != 1:
        return None

    def pair(v):
        return (v[0], v[1]) if isinstance(v, list) and len(v) >= 2 else (0, 0)
    img = app.hmi_fw.skin.image(n.get("GraticuleAppearanceUp", 11007))
    return {"max": pair(n.get("MaxRange")), "neutral": pair(n.get("Neutral")),
            "speed": (n.get("SpeedFactorX", 0), n.get("SpeedFactorY", 0)),
            "size": (img.width, img.height) if img is not None else (0, 0),
            "timeout": n.get("TimeoutCenter", 10)}


# --------------------------------------------------------------------- POI

def poi_location(app, lon, lat, area_label):
    """Menu_NAV_DEST_INPUT_POI_LOCATION_MAIN."""
    state = {"lon": lon, "lat": lat, "label": area_label}

    def set_area(lon_, lat_, label):
        state.update(lon=lon_, lat=lat_, label=label)
        p.set_content({"Text_2": label}, p._states())

    def categories():
        if app.data is None or not getattr(app.data, "poi_ready", False):
            app._set_status(T(658) + " (POI database)")
            return
        if state["lon"] is None:            # along the route
            poi_categories(app, None, None, state["label"], search=lambda: poi_search_route(app))
        else:
            poi_categories(app, state["lon"], state["lat"], state["label"])
    def ready():
        if app.data is None or not getattr(app.data, "poi_ready", False):
            app._set_status(T(658) + " (POI database)")
            return False
        return True

    def by_name():
        if not ready():
            return

        def ok(text):
            found = poi_find(app, state["lon"], state["lat"], name=text)
            poi_results(app, "%s: %s" % (state["label"], text), found)
        text_speller(app, "Menu_NAV_DEST_INPUT_POI_SEARCHSTRING", "", ok)

    def by_phone():
        if not ready():
            return

        def ok(text):
            found = poi_find(app, state["lon"], state["lat"], phone=text)
            poi_results(app, "%s: %s" % (state["label"], text), found)
        text_speller(app, "Menu_NAV_DEST_INPUT_POI_SEARCHNUMBER", "", ok, keyboard="Numbers")

    def states():
        st = "normal" if state["lon"] is not None else "disabled"     # not along the route
        return {"Button_Name_1": st, "Button_Phone_1": st}
    p = FwPanel(app, "Menu_NAV_DEST_INPUT_POI_LOCATION_MAIN", handlers={
        "Button_Category_1": categories, "Button_OK_1": categories,
        "Button_SearchArea_1": lambda: poi_area(app, set_area),
        "Button_Name_1": by_name, "Button_Phone_1": by_phone},
        texts={"Text_1": T(714), "Text_2": area_label, "Text_3": "", "Text_4": ""},
        states=states())
    p._states = states
    return p


# POI name / phone search: the matches nearest the search area, within this
# radius (the viewer's choice; the category search widens to it too).
POI_FIND_RADIUS_KM = 200.0


def poi_find(app, lon, lat, name=None, phone=None):
    """POIs near (lon, lat) whose name contains `name` (any case) or whose
    phone number ends with the digits of `phone` (a local number without the
    country code, or the whole number); nearest first."""
    import math
    import numpy as np
    c = app.data.poi_cache
    d_deg = POI_FIND_RADIUS_KM / 111.0
    near = np.nonzero((np.abs(c["lat"] - lat) <= d_deg) &
                      (np.abs(c["lon"] - lon) <= d_deg / max(math.cos(math.radians(lat)), 0.1)))[0]
    if name:
        hits, _total = native_core.find(c["name_upper_blob"], name.strip().upper())
        near = np.intersect1d(near, hits)
    elif phone:
        digits = "".join(ch for ch in phone if ch.isdigit())
        nums = c.get("phone")
        if not digits or nums is None:
            return []
        v = int(digits)
        sub = nums[near]
        near = near[(sub > 0) & ((sub % (10 ** len(digits))) == v)]
    if not len(near):
        return []
    dist = hmi.lonlat_dist_km(lon, lat, c["lon"][near], c["lat"][near])
    keep = dist <= POI_FIND_RADIUS_KM
    return hmi_results(app, near[keep], dist[keep], None)


def poi_area(app, set_area):
    """Menu_NAV_DEST_INPUT_POI_AREA_MAIN."""
    dest = app.hmi.destination
    lon, lat = app.hmi_view_center()

    def choose(lon_, lat_, label):
        p.destroy()
        set_area(lon_, lat_, label)

    def point_on_map():
        app.hmi_hide_screens_temporarily()
        map_gps(app, lambda e: (app.hmi_restore_screens(), choose(e["lon"], e["lat"], T(721, e["name"]))),
                title=T(711))
    p = FwPanel(app, "Menu_NAV_DEST_INPUT_POI_AREA_MAIN", handlers={
        "Button_NearPos_1": lambda: choose(lon, lat, T(708)),
        "Button_NearDest_1": lambda: choose(dest["lon"], dest["lat"], T(721, dest["name"])) if dest else None,
        "Button_NearCityCenter_1": lambda: poi_city_centre(app, lambda lo, la, lab: choose(lo, la, lab)),
        "Button_PointInMap_1": point_on_map,
        "Button_Route_1": lambda: choose(None, None, T(712))},
        texts={"Text_1": dest["name"] if dest else "", "Text_2": app.hmi_place_name(lon, lat),
               "Text_3": app.hmi.settings.get("poi_city", "")},
        states={"Button_NearDest_1": "normal" if dest else "disabled",
                "Button_Route_1": "normal" if getattr(app, "route", None) is not None else "disabled"})
    return p


def poi_city_centre(app, choose):
    """Menu_NAV_DEST_INPUT_POI_AREA_CITYCENTER "Please enter city centre:":
    Country and City with the address spellers (live narrowing); OK searches
    near the city's centre (MapData.resolve_address)."""
    viewer = sys.modules[type(app).__module__]
    st = app.hmi.settings
    state = {"country": st.get("poi_country", ""), "city": st.get("poi_city", "")}

    def texts():
        return {"Text_1": state["country"], "Text_2": state["city"]}

    def speller(field):
        def opened():
            def confirm(text):
                state[field] = text
                if field == "country":
                    state["city"] = ""
                p.set_content(texts())
            viewer.SpellerDialog(app, field, state[field], confirm, country_name=state["country"])
        if field == "city" and not state["country"]:
            return
        if not app.data.address_data_ready:
            app._hmi_load_address_data(then=opened)
        else:
            opened()

    def ok():
        if not state["city"]:
            return
        r = app.data.resolve_address(state["country"], state["city"], "", "")
        if r is None:
            app._set_status("%s: not found." % state["city"])
            return
        st["poi_country"], st["poi_city"] = state["country"], state["city"]
        app.hmi.save()
        p.destroy()
        choose(r["lon"], r["lat"], T(721, state["city"]))
    p = FwPanel(app, "Menu_NAV_DEST_INPUT_POI_AREA_CITYCENTER", handlers={
        "CountryButton_1": lambda: speller("country"), "CityButton_1": lambda: speller("city"),
        "OKButton_1": ok}, texts=texts())
    return p


def poi_categories(app, lon, lat, area_label, search=None):
    """Categories with POIs near the search point (radius widens until 20
    are found) or along the route (`search`), then POIs by distance, then
    details."""
    idx, dist, radius, rows = search() if search else poi_search(app, lon, lat)
    if not rows:
        app._set_status("No POIs found.")
        return None

    def pick(r):
        name, pids = rows[r]
        results = hmi_results(app, idx, dist, pids)
        poi_results(app, name.rsplit(" (", 1)[0], results)
    p = single_list(app, "Menu_NAV_SELECT_POIDEST_LIST", T(661), [r[0] for r in rows], pick)
    app._set_status("%s %d km - %s" % (T(724), radius, area_label))
    return p


def poi_search(app, lon, lat):
    import math
    import numpy as np
    c = app.data.poi_cache
    named = np.array([pid for pid, m in c["partitions"].items() if m.get("category_name")])
    idx = dist = None
    radius = 0
    for r in hmi.POI_RADII_KM:
        d_deg = r / 111.0
        near = np.nonzero((np.abs(c["lat"] - lat) <= d_deg) &
                          (np.abs(c["lon"] - lon) <= d_deg / max(math.cos(math.radians(lat)), 0.1)))[0]
        near = near[np.isin(c["partition_id"][near], named)] if len(near) else near
        if len(near):
            dd = hmi.lonlat_dist_km(lon, lat, c["lon"][near], c["lat"][near])
            keep = dd <= r
            idx, dist, radius = near[keep], dd[keep], r
            if len(idx) >= 20:
                break
    rows = []
    if idx is not None and len(idx):
        pids, counts = np.unique(c["partition_id"][idx], return_counts=True)
        names = {}
        for pid, n in zip(pids.tolist(), counts.tolist()):
            names.setdefault(c["partitions"][pid]["category_name"], []).append((pid, n))
        rows = [(T(714) + " (%d)" % len(idx), None)]
        for name in sorted(names):
            rows.append(("%s (%d)" % (name, sum(n for _, n in names[name])), [p for p, _ in names[name]]))
    return idx, dist, radius, rows


# Along the route: POIs this close to the route, this far ahead (the viewer's
# choice).
ROUTE_POI_CORRIDOR_KM, ROUTE_POI_AHEAD_KM = 1.0, 200.0


def poi_search_route(app):
    """POIs within ROUTE_POI_CORRIDOR_KM of the route ahead of the car
    (next ROUTE_POI_AHEAD_KM), with the distance along the route to their
    nearest point: (idx, dist km, corridor km, category rows) like
    poi_search()."""
    import numpy as np
    r = getattr(app, "route", None)
    c = app.data.poi_cache
    if r is None or c is None:
        return None, None, 0, []
    along = app.route_along()
    stops = np.arange(along, min(r.length, along + ROUTE_POI_AHEAD_KM * 1000.0), 250.0)
    if not len(stops):
        return None, None, 0, []
    pts = np.array([r.point_at(a)[:2] for a in stops.tolist()])
    named = np.array([pid for pid, m in c["partitions"].items() if m.get("category_name")])
    pad = ROUTE_POI_CORRIDOR_KM / 111.0
    k = np.cos(np.radians(pts[:, 1].mean()))
    lo, hi = pts.min(axis=0) - (pad / k, pad), pts.max(axis=0) + (pad / k, pad)
    cand = np.nonzero((c["lon"] >= lo[0]) & (c["lon"] <= hi[0]) & (c["lat"] >= lo[1]) & (c["lat"] <= hi[1]))[0]
    cand = cand[np.isin(c["partition_id"][cand], named)] if len(cand) else cand
    keep, along_km = [], []
    for ch in range(0, len(cand), 4000):
        part = cand[ch:ch + 4000]
        dx = (c["lon"][part][:, None] - pts[None, :, 0]) * k
        dy = c["lat"][part][:, None] - pts[None, :, 1]
        d = np.hypot(dx, dy) * 111.32
        j = d.argmin(axis=1)
        ok = d[np.arange(len(part)), j] <= ROUTE_POI_CORRIDOR_KM
        keep.append(part[ok])
        along_km.append((stops[j[ok]] - along) / 1000.0)
    idx = np.concatenate(keep) if keep else np.zeros(0, int)
    dist = np.concatenate(along_km) if along_km else np.zeros(0)
    rows = []
    if len(idx):
        pids, counts = np.unique(c["partition_id"][idx], return_counts=True)
        names = {}
        for pid, n in zip(pids.tolist(), counts.tolist()):
            names.setdefault(c["partitions"][pid]["category_name"], []).append((pid, n))
        rows = [(T(714) + " (%d)" % len(idx), None)]
        for name in sorted(names):
            rows.append(("%s (%d)" % (name, sum(n for _, n in names[name])), [p for p, _ in names[name]]))
    return idx, dist, ROUTE_POI_CORRIDOR_KM, rows


def hmi_results(app, idx, dist, pids):
    import numpy as np
    c = app.data.poi_cache
    if pids is not None:
        keep = np.isin(c["partition_id"][idx], np.array(pids))
        idx, dist = idx[keep], dist[keep]
    out = []
    for k in np.argsort(dist)[:hmi.POI_RESULT_LIMIT].tolist():
        i = int(idx[k])
        cat = c["partitions"].get(int(c["partition_id"][i]), {}).get("category_name") or ""
        out.append({"name": c["name"][i] or cat or "POI", "lon": float(c["lon"][i]), "lat": float(c["lat"][i]),
                    "dist_km": float(dist[k]), "category": cat, "partition_id": int(c["partition_id"][i])})
    return out


def poi_results(app, title, results):
    # The first ten results are marked on the map with pins A-J.
    app.hmi_poi_pins = results[:10]
    app.hmi_poi_selected = None
    rows = ["%s   %.1f km" % (r["name"], r["dist_km"]) for r in results]
    return single_list(app, "Menu_NAV_SELECT_POIDEST_LIST", title, rows,
                       lambda r: poi_detail(app, results, r))


def poi_detail(app, results, k):
    """Menu_NAV_SELECT_POIDEST_DETAIL with Prev / Next / Save / Map / OK."""
    cur = [k]

    def texts():
        r = results[cur[0]]
        return {"LabelText_1": r["name"],
                "Text_2": "%s\n\n%s  %s\n%s  %s\n%.1f km" % (r["category"], T(252), hmi.format_dms(r["lat"], "N", "S"),
                                                         T(253), hmi.format_dms(r["lon"], "E", "W"), r["dist_km"])}

    def entry():
        r = results[cur[0]]
        return hmi.HmiState.entry(r["name"], r["lon"], r["lat"])

    def step(d):
        cur[0] = max(0, min(len(results) - 1, cur[0] + d))
        p.set_content(texts())

    def show():
        r = results[cur[0]]
        app.hmi_poi_selected = r
        ov = preview_map(app, "Menu_NAV_SELECT_POIDEST_MAP", r, r["name"], r.get("partition_id"))
        ov._on_destroy.append(lambda: setattr(app, "hmi_poi_selected", None))

    def save():
        app.hmi.add_to_memory(entry())
        app._set_status("%s: %s" % (T(1069), results[cur[0]]["name"]))
    p = FwPanel(app, "Menu_NAV_SELECT_POIDEST_DETAIL", handlers={
        "PrevBtn_1": lambda: step(-1), "NextBtn_1": lambda: step(1), "SaveBtn_1": save, "MapBtn_1": show,
        "OKBtn_1": lambda: app.hmi_go_to_destination(entry())},
        texts=texts(), states={"CallBtn_1": "disabled"})
    return p


def preview_map(app, screen, entry, title, poi_partition=None):
    """Menu_NAV_SELECT_<POIDEST|DESTMEM|LASTDEST>_MAP: `entry` on the live
    map at the screen's own centre point (387, 225), with overview, centre
    on the object, zoom +/- and Details (back). The screens underneath are
    hidden meanwhile and come back when it closes."""
    tree = app.hmi_fw.screens[screen]
    app.hmi_hide_screens_temporarily()
    prev_focus = getattr(app, "map_focus_screen", MAP_SCREEN)
    app.set_map_focus(screen)
    app.hmi_show_on_map(entry["lon"], entry["lat"])

    def title_icon(cw, ch):
        # The POI screen's Icon_1 (34x39 in the title): the category icon.
        node = hfw.find_node(tree, "Icon_1")
        img = app._get_poi_icon(poi_partition) if (node and poi_partition is not None) else None
        if img is None:
            return []
        sx, sy = cw / 800.0, ch / 480.0
        x, y, w, h = node["Bounds"]
        sw, sh = max(1, int(round(w * sx))), max(1, int(round(h * sy)))
        return [(img.convert("RGBA").resize((sw, sh), Image.LANCZOS), int(round(x * sx)), int(round(y * sy)), sw, sh)]
    texts = {}
    lab = _label_of(tree, "Title_2")
    if lab:
        texts[lab] = title
    ov = FwOverlay(app, screen, [(0, 0, 800, 75), (10, 75, 100, 160), (10, 315, 100, 160), (690, 395, 100, 80)],
                   handlers={"ZoomPlus_Button_1": lambda: app.on_knob_zoom(1),
                             "ZoomMinus_Button_1": lambda: app.on_knob_zoom(-1),
                             "RocketZoom_Button_1": app.hmi_overview,
                             "BT_Auto_Zoom_1": lambda: app.hmi_show_on_map(entry["lon"], entry["lat"]),
                             "BT_Show_Details_1": lambda: ov.destroy()},
                   texts=texts, extra=title_icon)
    ov._on_destroy = [lambda: (app.set_map_focus(prev_focus), app.hmi_restore_screens())]
    return ov


def cross_list(app, street, crossings, on_pick):
    """Menu_NAV_DEST_INPUT_CROSS_LIST."""
    def pick(r):
        p.destroy()
        on_pick(crossings[r])
    p = single_list(app, "Menu_NAV_DEST_INPUT_CROSS_LIST", None, [c["name"] for c in crossings], pick)
    return p


# --------------------------------------------------------------------- MAP

MAP_SCREEN = "Menu_MAP_MAIN"
MAP_GPS_SCREEN = "Menu_NAV_DEST_INPUT_MAP_GPS_MAIN"


# Menu_MAP_MAINRules moves the map's centre point at run time: CenterPointY
# 240 north up (2D), 330 heading up; CenterPointX 600 with the split screen
# on the left (visible area 400.75.300.320), 200 on the right, 400 without.
MAP_MAIN_Y_NORTH_UP, MAP_MAIN_Y_HEADING_UP = 240, 330
MAP_MAIN_X_SPLIT_LEFT, MAP_MAIN_X_FULL = 600, 400


def centre_point(app, screen):
    """The (CenterPointX, CenterPointY) of the map in a firmware screen: the
    point of the 800x480 screen the map is centred on. Menu_MAP_MAIN's
    depends on the orientation and the split screen (see above)."""
    if screen == MAP_SCREEN:
        north = app.hmi.settings.get("north_up", True) and not app.hmi.settings.get("view_3d")
        x = MAP_MAIN_X_SPLIT_LEFT if split_screen_on(app) else MAP_MAIN_X_FULL
        return x, (MAP_MAIN_Y_NORTH_UP if north else MAP_MAIN_Y_HEADING_UP)
    stack = [app.hmi_fw.screens[screen]]
    while stack:
        n = stack.pop()
        if "CenterPointX" in n and "CenterPointY" in n:
            return n["CenterPointX"], n["CenterPointY"]
        stack.extend(n.get("children", []))
    return 400, 240


def map_node(app, screen):
    """The WMap of a firmware screen (its properties), or {}."""
    stack = [app.hmi_fw.screens[screen]]
    while stack:
        n = stack.pop()
        if n.get("cls") == "WMap":
            return n
        stack.extend(n.get("children", []))
    return {}


def drag_threshold(app, screen):
    """WMap DragDetectionThreshold in 800x480 screen pixels: a touch only
    becomes a drag once it moves further than this in x or y (WMap$
    MouseInputHandler.mouseDragged); otherwise it is a click. Menu_MAP_MAIN
    10, the list-entry maps 4."""
    return map_node(app, screen).get("DragDetectionThreshold", 10)


def map_clicked(app, cx, cy):
    """A touch on the map (SystemEvent_MAP_CLICKED): the objects under it
    open their options screen (one), Menu_MAP_SEL_OBJECT (several) or
    Overlay_PO_MAP_CLICKED_NO_OBJECTS (none). A touch on the lane plate
    (SystemEvent_MAP_LANEGUIDANCE_CLICKED) asks to switch lane guidance off."""
    r = getattr(app, "_lane_plate_rect", None)
    if r and r[0] <= cx <= r[2] and r[1] <= cy <= r[3]:
        return lane_guidance_off_popup(app)
    objs = app.hmi_map_objects(cx, cy)
    state = {"cancelled": False}

    def cancel():
        state["cancelled"] = True
        popup(app, "Overlay_PO_MAP_CLICKED_CANCELLED")
    # Overlay_PO_MAP_CLICKED_WAIT ("Collecting information ...", Cancel)
    # stays up until the search has finished (SystemEvent_MAP_CLICKED_
    # SEARCH_FINISHED); the viewer's search is instant, so it shows briefly.
    wait = popup(app, "Overlay_PO_MAP_CLICKED_WAIT", {"Button1_1": cancel})

    def finished():
        if state["cancelled"] or not wait.winfo_exists():
            return
        wait.destroy()
        if not objs:
            popup(app, "Overlay_PO_MAP_CLICKED_NO_OBJECTS")
        elif len(objs) == 1:
            object_options(app, objs[0])
        else:
            single_list(app, "Menu_MAP_SEL_OBJECT", None, [o["name"] for o in objs],
                        lambda r: object_options(app, objs[r]))
    app.root.after(MAP_CLICK_WAIT_MS, finished)
    return wait


MAP_CLICK_WAIT_MS = 350   # how long the "Collecting information" pop-up shows


def popup(app, screen, handlers=None):
    """A firmware pop-up (Overlay_PO_*) over whatever is shown; its buttons
    close it unless a handler says otherwise. The rest of the screen is
    inactive while it is up."""
    ov = FwOverlay(app, screen, [(0, 0, 800, 480)])
    tree = ov.tree
    stack = [tree]
    while stack:
        n = stack.pop()
        if n.get("cls") == "VWPushButton":
            name = n.get("name")
            fn = (handlers or {}).get(name)
            ov.handlers[name] = (lambda f=fn: (ov.destroy(), f() if f else None))
        stack.extend(n.get("children", []))
    return ov


def _object_text(app, o):
    lines = [o["category"]] if o.get("category") else []
    lines += [app.hmi_place_name(o["lon"], o["lat"]).split(" (")[0], "",
              "%s  %s" % (T(252), hmi.format_dms(o["lat"], "N", "S")),
              "%s  %s" % (T(253), hmi.format_dms(o["lon"], "E", "W"))]
    return "\n".join(lines)


def object_options(app, o):
    """Menu_MAP_OBJECT_OPTIONS_<POI|FAV>_NOGUIDANCE or _DESTINATION for one
    map object."""
    def entry():
        return hmi.HmiState.entry(o["name"], o["lon"], o["lat"])

    def start():
        p.destroy()
        d = app.hmi.destination
        if d and (d["lon"], d["lat"]) == (o["lon"], o["lat"]):
            app.hmi_show_on_map(o["lon"], o["lat"])   # already the destination
        else:
            app.hmi_go_to_destination(entry())

    def save():
        app.hmi.add_to_memory(entry())
        app._set_status("%s: %s" % (T(1069), o["name"]))
        p.set_content(states={"ButtonSave_1": "disabled"})
    if o["type"] == "tmc":
        # A highlighted TMC location: there is no broadcast message, so the
        # text names the location; no route, so Bypass is greyed out.
        return FwPanel(app, "Menu_MAP_OBJECT_OPTIONS_TRAFFICEVENT_TMC",
                       handlers={"ButtonRoute_1": lambda: route_options(app)},
                       texts={"Text_Area_1": "%s\n\n%s" % (o["name"], _object_text(app, o)), "Source_1": "TMC"},
                       states={"ButtonBypass_1": "disabled"})
    if o["type"] == "dest":
        p = FwPanel(app, "Menu_MAP_OBJECT_OPTIONS_DESTINATION", handlers={"Start_1": start},
                    texts={"Text_2": "%s\n\n%s" % (o["name"], _object_text(app, o))},
                    states={"PrevBtn_1": "disabled", "NextBtn_1": "disabled"})
        return p
    kind = "FAV" if o["type"] == "fav" else "POI"
    if app.hmi.destination:
        # A route is set: the _TOUR screen, "Stopover" or "As dest.".
        screen = "Menu_MAP_OBJECT_OPTIONS_%s_TOUR" % kind

        def stopover():
            p.destroy()
            app.hmi_add_stopover(entry())

        def as_dest():
            p.destroy()
            app.hmi_go_to_destination(entry(), ask=False)
        idx = app.hmi_fw.rule_text(screen, 1)          # "POI: %1" / "Favourite: %1"
        full = len(app.hmi.stopovers) >= hmi.STOPOVER_LIMIT
        p = FwPanel(app, screen, handlers={"ButtonInermDest_1": stopover, "ButtonDestination_1": as_dest,
                                           "ButtonSave_1": save},
                    texts={"LabelText_1": app.hmi_fw.text(idx, o["name"]) if idx is not None else o["name"],
                           "Text_2": _object_text(app, o)},
                    states={"ButtonDial_1": "disabled", "ButtonInermDest_1": "disabled" if full else "normal"})
        return p
    screen = "Menu_MAP_OBJECT_OPTIONS_%s_NOGUIDANCE" % kind
    p = FwPanel(app, screen, handlers={"ButtonGuidance_1": start, "ButtonSave_1": save},
                texts={"LabelText_1": o["name"], "Text_2": _object_text(app, o)},
                states={"ButtonDial_1": "disabled"})
    return p


class MapBar:
    """ControlBar_Map along the bottom of the map and the north-up button
    (Menu_MAP_MAIN), shown on the map. As on the unit: the clock sits on the
    audio button's face (no source playing), the scale button shows the
    number with its unit and bar (the magnifier only with auto zoom), and
    the View button shows the map mode."""

    def __init__(self, app):
        import copy
        self.app = app
        bar_y = 480 - 94
        tree = copy.deepcopy(app.hmi_fw.screens["ControlBar_Map"])
        panel = hfw.find_node(tree, "Buttons_1") or tree

        def by_event(ev, root=panel):
            stack = [root]
            while stack:
                t = stack.pop()
                if t.get("EventSender") == ev:
                    return t
                stack.extend(t.get("children", []))
            return {}
        # Widget numbers differ between firmware versions: find the buttons
        # by event sender.
        scale = by_event("ControlBar_Scale")
        kids = scale.get("children", [])
        self.scale_value = next((c.get("name") for c in kids
                                 if isinstance(c.get("Text"), str) and c["Text"].startswith("%")), None)
        self.scale_unit = next((c.get("name") for c in kids if c.get("cls") == "WLabel" and "LabelIdx" in c), None)
        for c in kids:
            # The firmware's own next image is the plain bar without the
            # auto-zoom magnifier.
            if c.get("name", "").startswith("LabelBitmap") and isinstance(c.get("Image"), int):
                c["Image"] = c["Image"] - (0 if app.hmi.settings.get("auto_zoom") else 1)
        view = by_event("ControlBar_View")
        icon = next((c for c in view.get("children", []) if c.get("name", "").startswith("Icon")), None)
        view2d = hfw.find_node(app.hmi_fw.screens["Menu_MAP_POSITIONMAP_OPT"],
                               "Button_3" if app.hmi.settings.get("view_3d") else "Button_4") or {}
        img2d = next((c.get("Image") for c in view2d.get("children", []) if "Image" in c), None)
        if icon is not None and isinstance(img2d, int):
            icon["Image"] = img2d
        audio = hfw.find_node(panel, "ControlBar_Button4_1") or {}
        other = hfw.find_node(audio, "Other_Source_Button_1")
        self.clock_label = None
        if other is not None:
            audio["children"] = [other]
            other_btn = next(iter(hfw._buttons(other)), None)
            self.clock_label = _label_of(other, other_btn) if other_btn else None
        clock_hidden = {"Text_Clock_1"} if self.clock_label else set()
        navc = hfw.find_node(panel, "ControlBar_Button3_1") or {}
        # The Navigation button's variant for the route state: NoGuidance_1,
        # GuidanceSingle_1 or GuidanceTour_1 (flag icon and "distance /
        # arrival" text).
        self.variant = nav_variant(app)
        self.view3d = bool(app.hmi.settings.get("view_3d"))
        nav = hfw.find_node(navc, self.variant) or hfw.find_node(navc, "NoGuidance_1") or {}
        nav_btn = next((n for n in hfw._buttons(nav) if n != self.variant), None)
        self.nav_label = None
        if self.variant != "NoGuidance_1":
            self.nav_label = next((c.get("name") for c in _walk(nav) if c.get("Text") == "%F"), None)
        hidden = {"Minimized_1", "Zoom_1", "Animation_2"} | clock_hidden
        if not self.clock_label:
            hidden.add("ControlBar_Button4_1")
        hidden |= {c.get("name") for c in navc.get("children", []) if c.get("name") != self.variant}
        handlers = {view.get("name"): lambda: position_map_options(app),
                    by_event("ControlBar_FktButton").get("name"): self.extras,
                    scale.get("name"): self.scale, by_event("ControlBar_Minimize").get("name"): self.close}
        if nav_btn:
            handlers[nav_btn] = lambda: nav_pushup(app)
        self.bar = FwOverlay(app, tree, [(0, bar_y, 800, 94)], handlers=handlers,
                             texts=self.texts(), hidden=hidden, shown={"Text_Clock_1", self.variant},
                             origin=(0, bar_y))
        self.bar.is_map_bar = True
        self.bar.map_bar = self
        self.north_tree = copy.deepcopy(app.hmi_fw.screens["Menu_MAP_MAIN"])
        self.north_icon = compass_image(app)
        _set_compass(self.north_tree, self.north_icon)

        def toggle():
            app.hmi_toggle_orientation()
            self._update_compass()
        self.north = FwOverlay(app, self.north_tree, [(700, 5, 100, 80)], handlers={
            "MapOrientation_Button_1": toggle},
            hidden={"CarCenter_Button_1", "Control_LaneGuidance_1", "Text_1"})
        self.north.is_map_bar = True
        self.carc = None
        self._tick()

    def _update_compass(self):
        icon = compass_image(self.app)
        if icon != self.north_icon and self.north.winfo_exists():
            self.north_icon = icon
            _set_compass(self.north_tree, icon)
            self.north.refresh()

    def _car_centre_button(self):
        """CarCenter_Button_1 under the north button, shown while the map is
        moved away from the current position; it re-centres the map."""
        app = self.app
        off = app.map_is_moved()
        if off and self.carc is None:
            def centre():
                app.hmi_car_centre()
                self._car_centre_button()
            self.carc = FwOverlay(app, "Menu_MAP_MAIN", [(700, 85, 100, 80)],
                                  handlers={"CarCenter_Button_1": centre},
                                  hidden={"MapOrientation_Button_1", "Control_LaneGuidance_1", "Text_1"})
            self.carc.is_map_bar = True
        elif not off and self.carc is not None:
            self.carc.destroy()
            self.carc = None

    def texts(self):
        try:
            label = self.app.scale_text_var.get()
        except Exception:
            label = ""
        parts = label.split()
        value, unit = (parts[0], parts[1]) if len(parts) == 2 else (label, "")
        out = {"Text_Clock_1": time.strftime("%H:%M")}
        if getattr(self, "clock_label", None):
            out[self.clock_label] = time.strftime("%H:%M")
        if getattr(self, "scale_value", None):
            out[self.scale_value] = value
        if getattr(self, "scale_unit", None):
            out[self.scale_unit] = unit
        if getattr(self, "nav_label", None):
            out[self.nav_label] = guidance_summary(self.app)
        return out

    def _tick(self):
        if self.bar.winfo_exists() and (nav_variant(self.app) != self.variant
                                        or bool(self.app.hmi.settings.get("view_3d")) != self.view3d):
            # The route state changed: a new bar (made by the map-bar watch).
            self.bar.destroy()
            self.north.destroy()
        if not self.bar.winfo_exists():
            if self.carc is not None:
                self.carc.destroy()
                self.carc = None
            if self.north.winfo_exists():
                self.north.destroy()
            if getattr(self, "limit", None) is not None:
                self.limit.destroy()
                self.limit = None
            return
        t = self.texts()
        if t != {k: self.bar.texts.get(k) for k in t}:
            self.bar.set_content(t)
        self._car_centre_button()
        self._update_compass()
        self._update_lanes()
        self._update_speed_limit()
        self.app.root.after(300, self._tick)

    def _update_speed_limit(self):
        """Menu_MAP_MAIN's SpeedLimit_Icon_1 (under the car-centre button's
        place) with the limit of the car's road, while Setup's "Show speed
        limitation" is on (Nav_PositionInfo_SpeedLimitInfoOn)."""
        app = self.app
        lim = getattr(app, "road_info", {}).get("limit", 0)
        want = lim if (lim and app.show_speed_limits_var.get()) else 0
        if want == getattr(self, "_limit_shown", 0):
            return
        self._limit_shown = want
        old = getattr(self, "limit", None)
        if old is not None:
            old.destroy()
            self.limit = None
        if not want:
            return
        node = hfw.find_node(app.hmi_fw.screens[MAP_SCREEN], "Control_MapOrientation_1") or {}
        icon = hfw.find_node(node, "SpeedLimit_Icon_1") or {}
        px, py = (node.get("Bounds") or [700, 5])[:2]
        ix, iy, iw, ih = icon.get("Bounds") or [0, 160, 100, 90]
        hidden = {c.get("name") for c in node.get("children", []) if c.get("name") != "SpeedLimit_Icon_1"}
        self.limit = FwOverlay(app, MAP_SCREEN, [(px + ix, py + iy, iw, ih)], texts={"Text_1": str(want)},
                               hidden=hidden, shown={"SpeedLimit_Icon_1"})
        self.limit.is_map_bar = True

    def _update_lanes(self):
        """The lane plate on the map (Control_LaneGuidance_1, centred in its
        bounds) while a manoeuvre with lane arrows is near."""
        app = self.app
        masks = tuple(app.guidance_info().get("lanes") or ()) if lane_guidance_shown(app) else ()
        if masks == getattr(self, "_lanes_shown", ()):
            return
        self._lanes_shown = masks
        cv = app.canvas
        plate = lane_plate(app, list(masks))
        if plate is None:
            cv.set_screen_overlay("lane_plate", [])
            app._lane_plate_rect = None
            return
        x, y, w, h = lane_plate_node(app).get("Bounds") or [250, 15, 300, 52]
        cw, ch = max(cv.winfo_width(), 1), max(cv.winfo_height(), 1)
        sx, sy = cw / 800.0, ch / 480.0
        k = min(1.0, w / float(plate.width), h / float(plate.height))
        pw, ph = plate.width * k, plate.height * k
        px, py = x + (w - pw) / 2.0, y + (h - ph) / 2.0
        sw, sh = max(1, int(round(pw * sx))), max(1, int(round(ph * sy)))
        cv.set_screen_overlay("lane_plate", [(plate.resize((sw, sh), Image.LANCZOS),
                                              int(round(px * sx)), int(round(py * sy)), sw, sh)])
        # a tap on the plate asks to switch lane guidance off (map_clicked)
        app._lane_plate_rect = (px * sx, py * sy, (px + pw) * sx, (py + ph) * sy)

    def extras(self):
        return map_extras(self.app)

    def scale(self):
        app = self.app
        pushup(app, [("+", lambda: app.on_knob_zoom(1), True), ("−", lambda: app.on_knob_zoom(-1), True),
                     (T(368), app.hmi_overview, True)], bottom=480 - 94)

    def close(self):
        """Minimise: hide the bar until the MAP key brings it back."""
        if getattr(self, "limit", None) is not None:
            self.limit.destroy()
            self.limit = None
        self._limit_shown = 0
        self.app.canvas.set_screen_overlay("lane_plate", [])
        self._lanes_shown = ()
        self.app._map_bar_hidden = True
        self.bar.destroy()
        self.north.destroy()
        if self.carc is not None:
            self.carc.destroy()
            self.carc = None


# Menu_MAP_MAINRules: north up shows image 14263; heading up one of 16
# compass images, 14243 + the first of these limits above the direction of
# north on the screen (degrees clockwise, Nav_PositionInfo_NorthDirectionValue).
COMPASS_NORTH_UP = 14263
COMPASS_FIRST = 14243
COMPASS_LIMITS = (23, 45, 67, 90, 112, 135, 157, 180, 202, 225, 247, 270, 292, 315, 337, 360)


def compass_image(app):
    """The MapOrientation_Button_1 image for the map's orientation."""
    if app.hmi.settings.get("north_up", True):
        return COMPASS_NORTH_UP
    north = int(app.north_direction()) % 360
    return COMPASS_FIRST + next((k for k, lim in enumerate(COMPASS_LIMITS) if north < lim), 0)


def _set_compass(tree, image):
    btn = hfw.find_node(tree, "MapOrientation_Button_1") or {}
    for c in btn.get("children", []):
        if c.get("name", "").startswith("LabelBitmap"):
            c["Image"] = image


def _walk(tree):
    stack = [tree]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(n.get("children", []))


def nav_variant(app):
    """The map bar's Navigation button variant (ControlBar_Map)."""
    if app.hmi.wp_mode:
        if getattr(app, "wp_recording", None) is not None:
            return "RecordWP_1"
        return "GuidanceWP_1" if getattr(app, "wp_guiding", False) else "NoGuidanceWP_1"
    if not (app.hmi.guidance and app.hmi.destination):
        return "NoGuidance_1"
    return "GuidanceTour_1" if app.hmi.stopovers else "GuidanceSingle_1"


def guidance_summary(app):
    """The guidance Navigation button's text: the distance to the
    destination and, below, the arrival time or the time left (Setup's time
    display), as Nav_Guidance_DistanceToDestination /
    Nav_Guidance_EstimatedTimeOfArrival."""
    from rns510_route import format_distance
    if app.hmi.wp_mode:
        if getattr(app, "wp_recording", None) is not None:
            return "%d" % len(app.wp_recording["points"])
        info = app.guidance_info()
        t = getattr(app, "wp_tour", None)
        if getattr(app, "wp_guiding", False) and t and info.get("distance") is not None:
            return "%s\n%d / %d" % (format_distance(info["distance"]), app.wp_target + 1, len(t["points"]))
        return ""
    r = getattr(app, "route", None)
    if r is None:
        return ""
    along = app.route_along()
    left = max(0.0, r.length - along)
    secs = max(0.0, r.time - r.time_at(along))
    if app.hmi.settings.get("time_display") == "Remaining time":
        when = "%d:%02d h" % (secs // 3600, (secs % 3600) // 60)
    else:
        when = time.strftime("%H:%M", time.localtime(time.time() + secs))
    return "%s\n%s" % (format_distance(left), when)


# The Navigation button's push-up items (Menu_MAP_MAINRules item ids): each
# item is a list-item class whose initialize() loads its text (sipush); the
# classes are found by the id string they hold.
NAV_PUSHUP_ITEMS = {
    "NoGuidance_1": ("NOGUIDANCE_NAV_1", "NOGUIDANCE_NAV_2", "NOGUIDANCE_NAV_3"),
    "GuidanceSingle_1": ("GUIDANCE_NAV_SINGLE_1", "GUIDANCE_NAV_SINGLE_2", "GUIDANCE_NAV_SINGLE_3",
                         "GUIDANCE_NAV_SINGLE_4"),
    "GuidanceTour_1": ("GUIDANCE_NAV_TOUR_1", "GUIDANCE_NAV_TOUR_3", "GUIDANCE_NAV_TOUR_6",
                       "GUIDANCE_NAV_TOUR_4", "GUIDANCE_NAV_TOUR_5"),
    "GuidanceWP_1": ("GUIDANCE_NAV_WP_1", "GUIDANCE_NAV_WP_2", "GUIDANCE_NAV_WP_3"),
    "RecordWP_1": ("RECORD_NAV_WP_1", "RECORD_NAV_WP_2"),
    "NoGuidanceWP_1": ("NOGUIDANCE_NAV_WP",),
}


def _pushup_labels(app):
    """{item id: [text index, ...]} for every VWList_Item class holding a
    (NO)GUIDANCE_NAV_* id, read once."""
    fwh = app.hmi_fw
    cached = getattr(fwh, "_nav_pushup", None)
    if cached is not None:
        return cached
    import struct
    import zlib
    data = fwh.fw.data
    out = {}
    # one pass over the zip entries of the list-item classes
    for m in re.finditer(rb"vdo/rns/uig/xbc/list/VWList_Item_[0-9_]+\.class", data):
        h = m.start() - 30
        if h < 0 or data[h:h + 4] != b"PK\x03\x04":
            continue
        method, = struct.unpack_from("<H", data, h + 8)
        nlen, xlen = struct.unpack_from("<HH", data, h + 26)
        start = h + 30 + nlen + xlen
        try:
            blob = zlib.decompressobj(-15).decompress(data[start:start + 400000]) if method == 8 else None
        except zlib.error:
            blob = None
        if not blob or blob[:4] != b"\xca\xfe\xba\xbe":
            continue
        ids = set(m.group(1).decode() for m in re.finditer(
            rb"((?:NO)?GUIDANCE_NAV_[A-Z0-9_]+|RECORD_NAV_WP_[0-9]+)", blob))
        if not ids:
            continue
        cp, methods = hfw.parse_class(blob)
        code = next((c for m, c in methods.items() if m.startswith("initialize")), b"")
        vals = [struct.unpack_from(">h", code, i + 1)[0] for i in range(len(code) - 2) if code[i] == 0x11]
        for i in ids:
            out.setdefault(i, vals)
    fwh._nav_pushup = out
    return out


def nav_pushup(app):
    """The map bar's Navigation push-up for the route state, with the
    firmware's item texts: start / stop guidance, new destination or
    stopover, congestion ahead (no traffic data: greyed out), route options,
    the tour plan and saving the tour."""
    variant = nav_variant(app)
    labels = _pushup_labels(app)

    def text(item, k=0, fallback=""):
        vals = [v for v in labels.get(item, []) if 0 <= v < 10000]
        return app.hmi_fw.text(vals[k]) if len(vals) > k else fallback

    def stopover():
        app._next_dest_stopover = True
        dest_input(app)
    acts = {
        "NOGUIDANCE_NAV_1": (app.hmi_start_guidance, bool(app.hmi.destination)),
        "NOGUIDANCE_NAV_2": (lambda: dest_input(app), True),
        "NOGUIDANCE_NAV_3": (lambda: route_options(app), True),
        "GUIDANCE_NAV_SINGLE_1": (app.hmi_stop_guidance, True),
        "GUIDANCE_NAV_SINGLE_2": (stopover, len(app.hmi.stopovers) < hmi.STOPOVER_LIMIT),
        "GUIDANCE_NAV_SINGLE_3": (lambda: congestion_ahead(app), getattr(app, "route", None) is not None),
        "GUIDANCE_NAV_SINGLE_4": (lambda: route_options(app), True),
        "GUIDANCE_NAV_TOUR_1": (app.hmi_stop_guidance, True),
        "GUIDANCE_NAV_TOUR_3": (lambda: congestion_ahead(app), getattr(app, "route", None) is not None),
        "GUIDANCE_NAV_TOUR_6": (lambda: tour_plan(app), True),
        "GUIDANCE_NAV_TOUR_4": (lambda: route_options(app), True),
        "GUIDANCE_NAV_TOUR_5": (lambda: save_tour(app), True),
    }
    if variant in ("GuidanceWP_1", "RecordWP_1", "NoGuidanceWP_1"):
        return pushup(app, _wp_pushup_items(app, variant, text), bottom=480 - 94)
    items = []
    for item in NAV_PUSHUP_ITEMS[variant]:
        fn, ok = acts[item]
        items.append((text(item, fallback=item), fn or (lambda: None), ok))
    if variant == "GuidanceTour_1":
        # the tour's first item class also holds "Enter stopover destination"
        items.insert(1, (text("GUIDANCE_NAV_TOUR_1", 1, "Stopover"), stopover,
                         len(app.hmi.stopovers) < hmi.STOPOVER_LIMIT))
    return pushup(app, items, bottom=480 - 94)


def _wp_pushup_items(app, variant, text):
    """The waypoint push-up items (GUIDANCE_NAV_WP_1: Stop route guidance;
    _2: Next / Previous; _3: Turn around waypoint tour; NOGUIDANCE_NAV_WP:
    Start waypoint tour). The recording items hold no texts: the recording
    screen's own buttons give them."""
    if variant == "GuidanceWP_1":
        return [(text("GUIDANCE_NAV_WP_1", 0, "Stop"), app.wp_stop_guidance, True),
                (text("GUIDANCE_NAV_WP_2", 0, "Next"), lambda: app.wp_next(1), True),
                (text("GUIDANCE_NAV_WP_2", 1, "Previous"), lambda: app.wp_next(-1), True),
                (text("GUIDANCE_NAV_WP_3", 0, "Turn around"), app.wp_turn_around, True)]
    if variant == "RecordWP_1":
        tree = app.hmi_fw.screens.get("Menu_NAV_MAIN_RECORDING_WPMODE", {})

        def label(button, fallback):
            lab = next((n for n in _walk(hfw.find_node(tree, button) or {}) if isinstance(n.get("LabelIdx"), int)),
                       None)
            return app.hmi_fw.text(lab["LabelIdx"]).replace("\n", " ") if lab else fallback
        return [(label("Button_Save_1", "Save waypoint"),
                 lambda: wp_manual_point(app) if (app.wp_recording or {}).get("manual") else app.wp_add_point(), True),
                (label("Button_6", "Stop recording"), lambda: wp_save_recording(app), True)]
    return [(text("NOGUIDANCE_NAV_WP", 0, "Start"),
             lambda: wp_start_tour(app) if app.wp_tour else wp_load_list(app), bool(app.hmi.wp_tours))]


def map_bar_open(app):
    return any(getattr(w, "is_map_bar", False) for w in app.hmi_widgets)


def position_map_options(app):
    """Menu_MAP_POSITIONMAP_OPT: 2D / 3D (the tilted view), Topographic =
    land & water layer, auto zoom, zoom +/-."""
    def states():
        d3 = bool(app.hmi.settings.get("view_3d"))
        return {"Button_4": "normal" if d3 else "selected", "Button_3": "selected" if d3 else "normal",
                "Button_2": "selected" if app.show_land_water_var.get() else "normal",
                "Button_5": "selected" if app.hmi.settings.get("auto_zoom") else "normal"}

    def topo():
        app.show_land_water_var.set(not app.show_land_water_var.get())
        app.hmi_map_option_changed()
        p.set_content(states=states())

    def auto():
        app.hmi.settings["auto_zoom"] = not app.hmi.settings.get("auto_zoom")
        app.hmi.save()
        p.set_content(states=states())
    import copy
    tree = copy.deepcopy(app.hmi_fw.screens["Menu_MAP_POSITIONMAP_OPT"])
    _set_compass(tree, compass_image(app))
    # Off-road vehicle information: a screen no menu on the unit opens
    tree["children"][0]["children"][:0] = [
        _unreal_button(app, "Button_Offroad_1", app.hmi_fw.text(232), 400, 395, 390, 80)]
    title = _label_of(tree, "Title_2")

    def orientation():
        app.hmi_toggle_orientation()
        _set_compass(tree, compass_image(app))
        p.refresh()
    def view(on):
        app.hmi_set_3d(on)
        p.set_content(states=states())
    p = FwPanel(app, tree, handlers={
        "Button_4": lambda: view(False), "Button_3": lambda: view(True),
        "Button_2": topo, "Button_5": auto, "ZoomPlus_Button_1": lambda: app.on_knob_zoom(1),
        "ZoomMinus_Button_1": lambda: app.on_knob_zoom(-1),
        "MapOrientation_Button_1": orientation, "Button_Offroad_1": lambda: offroad_info(app)},
        texts={title: T(366) + " - " + T(955)} if title else {}, states=states(),
        hidden={"CarCenter_Button_1", "Text_1"})
    return p


# ----------------------------------------------------------------- TRAFFIC

def traffic(app):
    """TRAFFIC: the messages (Menu_TRAFFIC_TMC_OVERVIEW, a row opens
    Menu_TRAFFIC_TMC_MSG) or "No message available." (..._NO_MSG)."""
    events = getattr(app, "traffic_events", [])
    if not events:
        return FwPanel(app, "Menu_TRAFFIC_TMC_NO_MSG", handlers={"Title_2": lambda: setup_traffic(app)},
                       texts={"LabelText_1": T(3283)})
    rows = ["%s: %s" % (traffic_road(app, e), e["text"]) for e in events]
    title = _label_of(app.hmi_fw.screens["Menu_TRAFFIC_TMC_OVERVIEW"], "Title_2")
    return single_list(app, "Menu_TRAFFIC_TMC_OVERVIEW", "%s (%d)" % (T(3283), len(events)), rows,
                       lambda r: traffic_message(app, r), title_widget=title)


def traffic_road(app, e):
    """The road an event is on (the name at its middle), else its place."""
    try:
        hit = app._router.nearest(e["lon"], e["lat"], max_m=20.0) if app._router else None
    except Exception:
        hit = None
    name = hit[0].name(hit[1]) if hit else ""
    return name or app.hmi_place_name(e["lon"], e["lat"]).split(" (")[0]


def traffic_message(app, k):
    """Menu_TRAFFIC_TMC_MSG: one message (road, event, length, place) with
    its icon, Prev / Next, source TMC."""
    from rns510_route import format_distance
    events = app.traffic_events
    cur = [k]
    tree = app.hmi_fw.screens["Menu_TRAFFIC_TMC_MSG"]
    title = _label_of(tree, "Title_2") or "LabelText_1"

    def texts():
        e = events[cur[0]]
        return {"Text_Area_1": "%s\n%s\n%s\n%s" % (traffic_road(app, e), e["text"], format_distance(e["length"]),
                                                    app.hmi_place_name(e["lon"], e["lat"]).split(" (")[0]),
                "Source_1": "TMC %s %d" % (e["code"], e["number"]),
                title: "%s %d/%d" % (T(3283), cur[0] + 1, len(events))}

    def states():
        return {"Prev_Button_1": "normal" if cur[0] > 0 else "disabled",
                "Next_Button_1": "normal" if cur[0] < len(events) - 1 else "disabled"}

    def icon(cw, ch):
        node = hfw.find_node(tree, "Traffic_Icon_1") or {}
        name = app.traffic_icon_name(events[cur[0]])
        got = app._fw_icon_image(name) if name else None
        img = got[0] if isinstance(got, tuple) else got
        if img is None or not node:
            return []
        x, y, w, h = node["Bounds"]
        sx, sy = cw / 800.0, ch / 480.0
        sw, sh = max(1, int(round(w * sx))), max(1, int(round(h * sy)))
        return [(img.convert("RGBA").resize((sw, sh), Image.LANCZOS), int(round(x * sx)), int(round(y * sy)), sw, sh)]

    def step(d):
        cur[0] = max(0, min(len(events) - 1, cur[0] + d))
        p.set_content(texts(), states())
    p = FwPanel(app, "Menu_TRAFFIC_TMC_MSG", handlers={"Prev_Button_1": lambda: step(-1),
                                                     "Next_Button_1": lambda: step(1)},
                texts=texts(), states=states())
    p.extra = icon
    p.refresh()
    return p


# ------------------------------------------------------------------- SETUP

def setup_main(app):
    """Menu_SETUP_MAIN: 10 entries; those outside the map viewer are greyed out."""
    order = [2678, 2679, 2680, 2681, 2682, 2683, 2684, 2685, 2686, 2687]
    actions = {2678: setup_display, 2679: setup_map, 2681: setup_nav, 2684: setup_system, 2685: setup_traffic}
    tpl = app.hmi_fw.templates("Menu_SETUP_MAIN")

    def pick(r):
        fn = actions.get(order[r])
        if fn:
            fn(app)
    return FwPanel(app, "Menu_SETUP_MAIN", handlers={"List_1": pick},
                   lists={"List_1": {"templates": tpl, "rows": [T(i) for i in order],
                                     "states": {k: "disabled" for k, i in enumerate(order) if i in SETUP_DISABLED}}})


def _settings_page(app, screen, rows):
    """A Setup list: rows are (kind, label, key/values/callback) with kind
    "check" (setting key or BooleanVar), "choice" (key, [(value, text idx)]),
    "push" (callback) or "unreal" (callback; a row the unit doesn't have,
    drawn in red)."""
    tpl = app.hmi_fw.templates(screen)
    s = app.hmi.settings

    def row_texts():
        out = []
        for kind, label, arg in rows:
            if kind == "choice":
                key, vals = arg
                cur = s.get(key, vals[0][0])
                out.append((label, T(dict(vals).get(cur, vals[0][1]))))
            else:
                out.append((label,))
        return out

    def row_states():
        st = {}
        for k, (kind, label, arg) in enumerate(rows):
            if kind == "check":
                on = arg.get() if hasattr(arg, "get") else s.get(arg)
                st[k] = "checked" if on else "normal"
            elif kind == "off":
                st[k] = "disabled"
        return st

    def pick(r):
        kind, label, arg = rows[r]
        if kind == "check":
            if hasattr(arg, "get"):
                arg.set(not arg.get())
                app.hmi_map_option_changed()
            else:
                s[arg] = not s.get(arg)
                app.hmi.save()
        elif kind == "choice":
            key, vals = arg
            keys = [v for v, _ in vals]
            cur = s.get(key, keys[0])
            s[key] = keys[(keys.index(cur) + 1) % len(keys)] if cur in keys else keys[0]
            app.hmi.save()
            if key == "day_night":
                app.hmi_apply_day_night()
        elif kind in ("push", "unreal"):
            arg()
            return
        p.set_content(lists={"List_1": dict(p.lists["List_1"], rows=row_texts(), states=row_states())})
    colors = {k: UNREAL_COLOR for k, r in enumerate(rows) if r[0] == "unreal"}
    p = FwPanel(app, screen, handlers={"List_1": pick},
                lists={"List_1": {"templates": tpl, "rows": row_texts(), "states": row_states(), "colors": colors}})
    return p


# Menu_MAP_SETUP_POI_SELECT: the categories drawn on the map. Its icon row
# (ListIcon_1) has 10 places; adding an 11th gives
# Overlay_PO_MAP_SETUP_POI_SELECT_FULL.
POI_SELECT_MAX = 10
POI_BRAND_VW = 4      # Category_BaseAttributes.brand bit of the VW tree


def poi_category_tree(app):
    """POI.DB3's category tree (poi cache "categories") and the root of the
    VW tree, or (None, None) before the POI data is loaded."""
    c = getattr(app.data, "poi_cache", None) if app.data is not None else None
    cats = (c or {}).get("categories")
    if not cats:
        return None, None
    roots = [k for k, v in cats.items() if not v["parents"] and v["children"]]
    root = next((k for k in roots if cats[k]["brand"] == POI_BRAND_VW), roots[0] if roots else None)
    return cats, root


def _poi_leaves(cats, root):
    """Every category with POIs under `root`, by name."""
    out, stack, seen = set(), [root], set()
    while stack:
        k = stack.pop()
        if k in seen:
            continue
        seen.add(k)
        if cats[k]["partitions"]:
            out.add(k)
        stack.extend(cats[k]["children"])
    return sorted(out, key=lambda k: cats[k]["name"] or "")


def poi_selected(app):
    """The selected category ids (setting "poi_categories"; None = never
    changed: every category is drawn)."""
    cats, root = poi_category_tree(app)
    sel = app.hmi.settings.get("poi_categories")
    if cats is None:
        return []
    if sel is None:
        return _poi_leaves(cats, root)
    return [k for k in sel if k in cats]


def poi_partition_filter(app):
    """The POI partitions to draw (from the selected categories), or None
    for all."""
    sel = app.hmi.settings.get("poi_categories")
    cats, _root = poi_category_tree(app)
    if sel is None or cats is None:
        return None
    out = set()
    for k in sel:
        out.update(cats.get(k, {}).get("partitions", ()))
    return out


def poi_select(app):
    """Menu_MAP_SETUP_POI_SELECT (Setup Map "Select map details", Extras
    "POI"): a browser of POI.DB3's category tree - groups open, categories
    tick on / off - with the selected categories' icons below."""
    cats, root = poi_category_tree(app)
    if cats is None:
        app._set_status(T(658) + " (POI database)")
        return None
    fw = app.hmi_fw.fw
    comp = lambda cls: fw.component("vdo/rns/uig/xbc/list/%sComponent" % cls)
    tpl_cat, tpl_group, tpl_icon = comp("VWItemCategory_1_354"), comp("VWItemGroup_1_355"), comp("VWList_Item_1_356")
    path = [root]
    st = app.hmi.settings

    def icon(k):
        parts = cats[k]["partitions"]
        return app._get_poi_icon(parts[0]) if parts else None

    def entries():
        return [k for k in cats[path[-1]]["children"] if cats[k]["children"] or cats[k]["partitions"]]

    def lists(offset=0):
        sel = set(poi_selected(app))
        ks = entries()
        rows, tpls, states = [], [], {}
        for r, k in enumerate(ks):
            if cats[k]["children"]:
                rows.append({"LabelText_2": cats[k]["name"]})
                tpls.append(tpl_group)
            else:
                rows.append({"LabelText_3": cats[k]["name"], "LabelCanvas_2": icon(k)})
                tpls.append(tpl_cat)
                if k in sel:
                    states[r] = "checked"
        chosen = poi_selected(app)
        icons = [{"Icon_2": icon(k)} for k in chosen[:POI_SELECT_MAX]]
        return {"Browser_1": {"rows": rows, "row_templates": tpls, "states": states, "offset": offset},
                "ListIcon_1": {"templates": [tpl_icon], "rows": icons}}

    def refresh(offset=None):
        off = p.lists["Browser_1"].get("offset", 0) if offset is None else offset
        p.set_content(states=states(), lists=lists(off))

    def states():
        return {"Up_Button_1": "disabled" if len(path) == 1 else "normal",
                "Button_DeselectAll_1": "normal" if poi_selected(app) else "disabled"}

    def pick(r):
        ks = entries()
        if r >= len(ks):
            return
        k = ks[r]
        if cats[k]["children"]:
            path.append(k)
            refresh(0)
            return
        sel = poi_selected(app)
        if k in sel:
            sel.remove(k)
        elif len(sel) >= POI_SELECT_MAX:
            popup(app, "Overlay_PO_MAP_SETUP_POI_SELECT_FULL")
            return
        else:
            sel.append(k)
        st["poi_categories"] = sel
        app.hmi.save()
        refresh()
        app.hmi_map_option_changed()

    def up():
        if len(path) > 1:
            path.pop()
            refresh(0)

    def deselect_all():
        st["poi_categories"] = []
        app.hmi.save()
        refresh()
        app.hmi_map_option_changed()
    p = FwPanel(app, "Menu_MAP_SETUP_POI_SELECT", handlers={
        "Browser_1": pick, "Up_Button_1": up, "Button_DeselectAll_1": deselect_all},
        states=states(), hidden={"More_1"}, lists=lists())
    p.poi_path = path
    return p


DAY_NIGHT = ("day_night",[("Automatic", 2612), ("Day", 2614), ("Night", 2616)])


def setup_map(app):
    return _settings_page(app, "Menu_SETUP_MAIN_MAP", [
        ("choice", T(2718), ("guidance_symbol", [("2D", 2719), ("3D", 2721)])),
        ("choice", T(2611), DAY_NIGHT),
        ("push", T(2723), lambda: poi_select(app)),
        ("check", T(2724), app.show_speed_limits_var),
        ("check", T(2738), "vip_symbols"),
        ("unreal", unreal_text(app.hmi_fw.text(171)), lambda: own_map(app))])


def setup_nav(app):
    return _settings_page(app, "Menu_SETUP_MAIN_NAV", [
        ("check", T(2730), "alt_routes"),
        ("choice", T(2732), ("time_display", [("Time of arrival", 2733), ("Remaining time", 2735)])),
        ("choice", T(2708), ("announcements", [("Off", 965), ("On", 2711), ("Dynamic", 2713)])),
        ("push", T(2715), lambda: home(app)),
        ("push", T(2716), lambda: nav_setup_ext(app))])


def nav_setup_ext(app):
    return _settings_page(app, "Menu_NAV_SETUP_EXT", [
        ("check", T(1411), "demo_mode"),
        ("push", T(973), lambda: route_options(app)),
        ("choice", T(529), ("avg_speed", [("Fast", 530), ("Medium", 532), ("Slow", 534)]))])


def setup_traffic(app):
    return _settings_page(app, "Menu_SETUP_MAIN_TRAFFIC", [
        ("choice", T(2957), ("tmc_filter", [("All", 2959), ("On route", 2961)])),
        ("off", T(2955), None),
        ("check", T(2963), "tp")])


def setup_display(app):
    return _settings_page(app, "Menu_SETUP_MAIN_DISPLAY", [
        ("push", T(2664), app.hmi_display_off),
        ("choice", T(2600), ("brightness", [("Medium", 2601), ("Brighter", 2603), ("Brightest", 2607),
                                            ("Darkest", 2609), ("Darker", 2605)])),
        ("choice", T(2611), DAY_NIGHT),
        ("choice", T(2618), ("touch_feedback", [("On", 2621), ("Off", 2619)]))])


def setup_system(app):
    """Version info for the viewer, on the POI detail screen layout."""
    p = FwPanel(app, "Menu_NAV_SELECT_POIDEST_DETAIL", texts={"LabelText_1": T(3280),
                                                              "Text_2": app.hmi_about_text()},
                hidden={"PrevBtn_1", "NextBtn_1", "SaveBtn_1", "MapBtn_1", "CallBtn_1", "OKBtn_1"})
    return p


# ----------------------------------------------------------------- speller

SPELLER_SCREENS = {"country": "Menu_NAV_DEST_INPUT_COUNTRY_SPELLER", "city": "Menu_NAV_DEST_INPUT_CITY_SPELLER",
                   "street": "Menu_NAV_DEST_INPUT_STREET_SPELLER"}
LIST_SCREENS = {"country": "Menu_NAV_DEST_INPUT_COUNTRY_LIST", "city": "Menu_NAV_DEST_INPUT_CITY_LIST",
                "street": "Menu_NAV_DEST_INPUT_STREET_LIST"}
KEY_TEMPLATES = {"LetterButton": "LetterButton_1", "ButtonDel": "ButtonDel_1", "ButtonOK": "ButtonOK_1",
                 "UmlautButton": "UmlautButton_1", "CursorButton": "CursorButton_1",
                 # the narrower keys of the Cyrillic layouts
                 "LetterButtonSmall": "LetterButtonSmall_1", "ButtonDelSmall": "ButtonDelSmall_1",
                 "ButtonOKSmall": "ButtonOKSmall_1", "UmlautButtonSmall": "UmlautButtonSmall_1",
                 "CursorButtonSmall": "CursorButtonSmall_1", "SpCharButtonSmall": "SpCharButtonSmall_1"}
# The special-character layouts' key back to the letters.
LETTERS_KEY = "A-Z"


def _speller_tree(fwh, screen, keys):
    """The speller screen with its key templates replaced by the keys of an
    .alf keyboard, plus a label for the typed text in the entry field."""
    import copy
    tree = copy.deepcopy(fwh.screens[screen])
    cont = hfw.find_node(tree, "ButtonContainer_1")
    temps = {k: hfw.find_node(cont, v) for k, v in KEY_TEMPLATES.items()}
    has_sub = set()
    for i, k in enumerate(keys):
        base = [j for j in range(i) if not keys[j]["sub"]]
        if k["sub"] and base:           # a sub-key belongs to the main key before it
            has_sub.add(base[-1])
    made = []
    for i, k in enumerate(keys):
        if k["sub"]:
            continue
        t = temps.get(k["template"])
        if t is None:
            continue
        node = copy.deepcopy(t)
        node["name"] = "Key_%d" % i
        node["Bounds"] = [k["x"], k["y"], k["w"], k["h"]]
        for c in node.get("children", []):
            nm = c.get("name", "")
            if c.get("cls") == "WLabel":
                # a key without a label shows its icon (Shift, "$..% 0..9") or,
                # without one, its value ("A-Z")
                c["Text"] = k["label"] or ("" if k.get("icons") else (k["value"] or ""))
                c["HorizontalAlignment"] = 0
                c["Bounds"] = [0, c.get("Bounds", [0, 15])[1], k["w"], c.get("Bounds", [0, 15, 0, 50])[3]]
            elif nm.startswith("LabelBitmap") and k.get("icons"):
                c["Image"] = k["icons"][0]
            elif nm.startswith("SubSpellerSymbolBitmap") and i not in has_sub:
                c["Visible"] = 0
        made.append(node)
    keep = [c for c in cont.get("children", []) if c.get("name") not in KEY_TEMPLATES.values()
            and not c.get("name", "").endswith("Small_1") and c.get("name") not in ("SubSpeller_1", "InactiveArea_1")]
    cont["children"] = made + keep
    entry = hfw.find_node(tree, "EntryField_1")
    if entry is not None:
        # The entry field's own background image, colour and font.
        entry["Image"] = entry.get("BackgroundImage", -1)
        entry.setdefault("children", []).append(
            {"cls": "WLabel", "name": "EntryText", "Bounds": [16, 6, entry["Bounds"][2] - 32, 52], "Text": "",
             "Foreground": entry.get("Foreground", 69),
             "FontNameIdx": entry.get("FontNameIdx", 1), "FontSizeIdx": entry.get("FontSizeIdx", 4),
             "HorizontalAlignment": entry.get("HorizontalAlignment", 1), "VerticalAlignment": 1})
    return tree


def sub_keys(keys, i):
    """Indices of key i's accent keys (the sub-keys right after it)."""
    out = []
    for j in range(i + 1, len(keys)):
        if not keys[j]["sub"]:
            break
        out.append(j)
    return out


def accent_popup(app, screen, keys, i, on_value, enabled=None):
    """The accent pop-up (VWGUISubSpeller) of speller key i: its sub-keys in
    their .alf rows / columns, placed over the key; a key types its letter
    (`on_value`), a tap elsewhere closes it. `enabled`: the letters that may
    follow (others greyed), None for all."""
    import copy
    subs = sub_keys(keys, i)
    if not subs:
        return None
    k0 = keys[i]
    xs = [keys[j]["x"] for j in subs]
    ys = [keys[j]["y"] for j in subs]
    w = max(keys[j]["x"] + keys[j]["w"] for j in subs) - min(xs)
    h = max(keys[j]["y"] + keys[j]["h"] for j in subs) - min(ys)
    left = min(max(0, k0["x"]), 800 - w)
    top = min(max(0, k0["y"] + k0["h"] - h), 480 - h)
    pseudo = [dict(keys[j], sub=False, x=left + keys[j]["x"] - min(xs), y=top + keys[j]["y"] - min(ys))
              for j in subs]
    full = _speller_tree(app.hmi_fw, screen, pseudo)
    made = [c for c in hfw.find_node(full, "ButtonContainer_1")["children"]
            if (c.get("name") or "").startswith("Key_")]
    tree = {"cls": "MGraphicPresSpace", "name": "SubSpeller",
            "children": [{"cls": "WRootPane", "name": "defaultPanel", "Bounds": [0, 0, 800, 480],
                          "children": copy.deepcopy(made)}]}
    states = {}
    if enabled is not None:
        for n, q in enumerate(pseudo):
            if q["value"].upper() not in enabled:
                states["Key_%d" % n] = "disabled"

    def press(n):
        ov.destroy()
        on_value(pseudo[n]["value"])
    ov = FwOverlay(app, tree, [(0, 0, 800, 480)], states=states,
                   handlers={"Key_%d" % n: (lambda n=n: press(n)) for n in range(len(pseudo))})
    ov.on_background_tap = lambda x, y: ov.destroy()
    ov.accent_values = [q["value"] for q in pseudo]
    return ov


def _add_entry_label(tree, field, name):
    """A text label inside a speller entry field, in the field's own style."""
    entry = hfw.find_node(tree, field)
    if entry is None:
        return None
    if isinstance(entry.get("BackgroundImage"), int):
        entry["Image"] = entry["BackgroundImage"]
    entry.setdefault("children", []).append(
        {"cls": "WLabel", "name": name, "Bounds": [10, 6, entry["Bounds"][2] - 20, entry["Bounds"][3] - 12],
         "Text": "", "Foreground": entry.get("Foreground", 69),
         "FontNameIdx": entry.get("FontNameIdx", 1), "FontSizeIdx": entry.get("FontSizeIdx", 4),
         "HorizontalAlignment": entry.get("HorizontalAlignment", 1), "VerticalAlignment": 1})
    return name


def _keyboard(app, name):
    fwh = app.hmi_fw
    boards = getattr(fwh, "_keyboards", None)
    if boards is None:
        boards = fwh._keyboards = fwh.fw.keyboards()
    return boards.get(name, [])


def number_speller(app, value, on_ok, numbers=None):
    """Menu_NAV_DEST_INPUT_HOUSENUMBER_SPELLER with the Numbers keyboard.
    `numbers` (the street's house numbers, strings): only digits leading to
    one of them can be pressed, OK only on one of them."""
    keys = _keyboard(app, "Numbers")
    tree = _speller_tree(app.hmi_fw, "Menu_NAV_DEST_INPUT_HOUSENUMBER_SPELLER", keys)
    text = [value or ""]
    prefixes = None
    if numbers is not None:
        prefixes = {n[:k] for n in numbers for k in range(len(n) + 1)}
        numbers = set(numbers)

    def states():
        if prefixes is None:
            return {}
        st = {}
        for i, k in enumerate(keys):
            if k["template"].startswith("ButtonOK"):
                st["Key_%d" % i] = "normal" if text[0] in numbers else "disabled"
            elif k["value"] and not k["template"].startswith("ButtonDel"):
                st["Key_%d" % i] = "normal" if text[0] + k["value"] in prefixes else "disabled"
        return st

    def press(i):
        k = keys[i]
        if k["template"].startswith("ButtonDel"):
            text[0] = text[0][:-1]
        elif k["template"].startswith("ButtonOK"):
            p.destroy()
            on_ok(text[0])
            return
        elif k["value"]:
            text[0] += k["value"]
        p.set_content({"EntryText": text[0]}, states())
    handlers = {"Close_Button_1": lambda: p.destroy()}
    for i in range(len(keys)):
        handlers["Key_%d" % i] = (lambda i=i: press(i))
    p = FwPanel(app, tree, handlers=handlers, texts={"EntryText": text[0], "LabelText_12": ""}, states=states())
    return p


# The unit lists the house numbers (Menu_NAV_DEST_INPUT_HOUSENUMBER_LIST)
# instead of the speller when a street has this many or fewer
# (Menu_NAV_DEST_INPUT_ADDRESS_MAIN_EURules: NumberListItemCount > 5 -> speller).
HOUSE_NUMBER_LIST_MAX = 5


def house_numbers(app, values):
    """The entered street's house numbers (strings, in order) from eeuz.prd's
    ranges; [] if it has none."""
    ranges = app.data.house_number_ranges(values.get("country", ""), values.get("city", ""),
                                          values.get("street", ""))
    nums = set()
    for lo, hi, _lon, _lat in ranges:
        nums.update(range(max(lo, 1), hi + 1))
    return [str(n) for n in sorted(nums)]


def house_number_entry(dlg):
    """"House number": once eeuz.prd's ranges are in, the street's numbers
    as a list (5 or fewer) or the number speller; the choice goes back to
    Address entry."""
    app = dlg.app

    def done(v):
        dlg.intersection = None
        dlg.values["number"] = v
        dlg.value_vars["number"].set(v)

    def opened():
        if not dlg.winfo_exists():
            return
        nums = house_numbers(app, dlg.values)
        if 0 < len(nums) <= HOUSE_NUMBER_LIST_MAX:
            house_number_list(app, nums, done)
        else:
            number_speller(app, "", done, numbers=nums or None)
    if not app.data.house_numbers_ready:
        app._set_status(T(658) + " (house numbers)")
    app._hmi_load_house_numbers(then=opened)


def house_number_list(app, numbers, on_pick):
    """Menu_NAV_DEST_INPUT_HOUSENUMBER_LIST "Select house number"."""
    def pick(r):
        p.destroy()
        on_pick(numbers[r])
    p = single_list(app, "Menu_NAV_DEST_INPUT_HOUSENUMBER_LIST", None, numbers, pick)
    return p


def address_followup(dlg, field):
    """Menu_NAV_DEST_INPUT_<CITY|STREET>_FOLLOWUP_EU: after OK in the city
    or street speller - the next step of the address, the map, Finish
    (back to Address entry) or Start route guidance. Its top row goes back
    to the speller."""
    app = dlg.app
    screen = "Menu_NAV_DEST_INPUT_%s_FOLLOWUP_EU" % field.upper()

    def then(fn):
        def go():
            p.destroy()
            fn()
        return go

    def back():
        p.destroy()
        dlg._open_speller(field)
    if field == "city":
        handlers = {"Button_1_1": then(lambda: dlg._open_speller("street")),
                    "Button_2_1": then(dlg._on_poi)}
        title = dlg.values.get("city", "")
    else:
        handlers = {"Button_1_1": then(lambda: house_number_entry(dlg)),
                    "Button_2_1": then(dlg._on_intersect)}
        title = dlg.values.get("street", "")
        app._hmi_load_house_numbers()        # ready by the time a number is typed
    handlers.update({"Button_3_1": then(dlg._on_map), "Button_5_1": then(dlg._on_start),
                     "Close_Button_1": back, "Title_2": back})
    p = FwPanel(app, screen, handlers=handlers, texts={"LabelText_1": title}, on_back=back)
    p.handlers["Button_4_1"] = p.destroy          # Finish destination entry
    p.followup_field = field
    return p


def gps_speller(app, which, value, on_ok, screen=None):
    """Menu_NAV_DEST_INPUT_MAP_GPS_LAT / _LON (or `screen`, a speller with
    the same fields, e.g. Menu_MAP_SETUP_USERMAP_CALIBRATE_LAT) with the
    GPS_LAT / GPS_LON keyboard: hemisphere, degrees, minutes and seconds
    fields; the cursor keys move between them and full fields advance."""
    import copy
    screen = screen or ("Menu_NAV_DEST_INPUT_MAP_GPS_LAT" if which == "lat" else "Menu_NAV_DEST_INPUT_MAP_GPS_LON")
    keys = _keyboard(app, "GPS_LAT" if which == "lat" else "GPS_LON")
    tree = _speller_tree(app.hmi_fw, screen, keys)
    fields = ["EntryField_1", "EntryField_Hours_1", "EntryField_Minutes_1", "EntryField_Longitude_1"]
    labels = [_add_entry_label(tree, f, f + "_text") for f in fields]
    v = abs(value)
    d = int(v)
    m = int((v - d) * 60)
    sec = int(round(((v - d) * 60 - m) * 60))
    hemi = ("N" if value >= 0 else "S") if which == "lat" else ("E" if value >= 0 else "W")
    vals = [hemi, str(d), "%02d" % m, "%02d" % min(sec, 59)]
    limits = [1, 2 if which == "lat" else 3, 2, 2]
    cur = [1]
    fresh = [True]
    title = _label_of(tree, "Title_2")

    def texts():
        out = {lab: vals[k] + ("_" if k == cur[0] else "") for k, lab in enumerate(labels) if lab}
        if title:
            out[title] = T(637) if which == "lat" else T(638)
        return out

    def press(i):
        k = keys[i]
        cursors = [j for j, x in enumerate(keys) if x["template"] == "CursorButton"]
        if k["template"].startswith("ButtonOK"):
            try:
                deg = int(vals[1] or 0) + int(vals[2] or 0) / 60.0 + int(vals[3] or 0) / 3600.0
            except ValueError:
                return
            if deg > (90 if which == "lat" else 180):
                app._set_status(T(345).replace("\n", " ") if 345 in hmi.HMI_TEXT else "Invalid coordinate.")
                return
            p.destroy()
            on_ok(-deg if vals[0] in ("S", "W") else deg)
            return
        if k["template"] == "CursorButton":
            step = -1 if cursors and i == cursors[0] else 1
            cur[0] = max(0, min(3, cur[0] + step))
            fresh[0] = True
        elif k["value"] in ("N", "S", "E", "W"):
            vals[0] = k["value"]
        elif k["value"]:
            if cur[0] == 0:
                cur[0] = 1
            if fresh[0]:
                vals[cur[0]] = ""
                fresh[0] = False
            vals[cur[0]] = (vals[cur[0]] + k["value"])[-limits[cur[0]]:]
            if len(vals[cur[0]]) >= limits[cur[0]] and cur[0] < 3:
                cur[0] += 1
                fresh[0] = True
        p.set_content(texts())
    handlers = {}
    for i in range(len(keys)):
        handlers["Key_%d" % i] = (lambda i=i: press(i))
    p = FwPanel(app, tree, handlers=handlers, texts=texts())
    return p


def speller_panel(sp):
    """The firmware speller (Upper_Match keyboard) inside a SpellerDialog;
    keys enable/disable from the dialog's live name index."""
    app = sp.app
    fwh = app.hmi_fw
    boards = getattr(fwh, "_keyboards", None)
    if boards is None:
        boards = fwh._keyboards = fwh.fw.keyboards()
    layout = {"name": "Upper_Match"}
    screen = SPELLER_SCREENS.get(sp.field_key, "Menu_NAV_DEST_INPUT_CITY_SPELLER")

    def keys():
        return boards.get(layout["name"]) or boards.get("Upper_Match", [])

    def key_states():
        index = sp._backing_index()
        prefix = sp.text_var.get()
        enabled = index.enabled_next_chars(prefix) if index is not None else None
        st = {}
        for i, k in enumerate(keys()):
            if (k["sub"] or not k["template"].startswith("LetterButton") or not k["value"]
                    or k.get("target") or k["value"] == LETTERS_KEY):
                continue
            if enabled is not None and k["value"].upper() not in enabled:
                st["Key_%d" % i] = "disabled"
        return st

    def texts():
        return {"EntryText": sp.text_var.get(), "LabelText_12": sp.count_var.get()}

    def press(i):
        k = keys()[i]
        if k.get("target") or k["value"] == LETTERS_KEY:
            if "SpecialChar" not in layout["name"]:
                layout["letters"] = layout["name"]
            layout["name"] = k["target"] or layout.get("letters", "Upper_Match")
            rebuild()
        elif k["template"].startswith("ButtonDel"):
            sp._backspace()
        elif k["template"].startswith("ButtonOK"):
            sp._on_ok()
        elif k["template"].startswith("UmlautButton"):
            # "ÃÄÆ": the next letter with accents opens its pop-up
            layout["accent"] = not layout.get("accent")
            p.set_content(states={"Key_%d" % i: "selected" if layout["accent"] else "normal"})
        elif layout.get("accent") and sub_keys(keys(), i):
            layout["accent"] = False
            p.states = key_states()
            p.refresh()
            index = sp._backing_index()
            enabled = index.enabled_next_chars(sp.text_var.get()) if index is not None else None

            def typed(v):
                sp.text_var.set(sp.text_var.get() + v)
                sp._recompute()
            p.accent = accent_popup(app, screen, keys(), i, typed, enabled=enabled)
        else:
            sp.text_var.set(sp.text_var.get() + k["value"])
            sp._recompute()

    def hits():
        index = sp._backing_index()
        names = index.matches(sp.text_var.get(), limit=500) if index is not None else []
        if not names:
            return

        def pick(r):
            lst.destroy()
            sp.text_var.set(names[r])
            sp._on_ok()
        lst = single_list(app, LIST_SCREENS.get(sp.field_key, ROW_TEMPLATE_SCREEN), None, names, pick)

    def handlers():
        h = {"Close_Button_1": sp.destroy, "Hits_Button_1": hits}
        for i in range(len(keys())):
            h["Key_%d" % i] = (lambda i=i: press(i))
        return h

    def rebuild():
        p.tree = _speller_tree(fwh, screen, keys())
        p.handlers = handlers()
        p.set_content(texts(), key_states())
    p = FwPanel(app, _speller_tree(fwh, screen, keys()), handlers=handlers(), texts=texts(),
                states=key_states(), on_back=sp.destroy, parent=sp)

    def refresh_keys():
        if not p.winfo_exists():
            return
        # Like the head unit: once only one name is left, fill it in.
        index = sp._backing_index()
        prefix = sp.text_var.get()
        if index is not None and prefix and index.count_matches(prefix) == 1:
            full = index.matches(prefix, limit=1)[0]
            if full != prefix.upper():
                sp.text_var.set(full)
                sp._recompute()
                return
        p.states = key_states()
        p.set_content(texts())
    p.refresh_keys = refresh_keys
    return p


# ----------------------------------------------------------- address entry

ADDRESS_SCREEN = "Menu_NAV_DEST_INPUT_ADDRESS_MAIN_EU"


def address_panel(dlg):
    """The firmware Address entry screen inside an AddressEntryDialog."""
    app = dlg.app

    def texts():
        num = dlg.values.get("number", "")
        return {"Text_1": dlg.values.get("country", ""), "Text_2": dlg.values.get("city", ""),
                "Text_3": dlg.values.get("street", ""), "Text_4": num}

    def states():
        has = {k: bool(dlg.values.get(k, "").strip()) for k in ("country", "city", "street")}
        return {"Button_City_1": "normal" if has["country"] else "disabled",
                "Button_Street_1": "normal" if has["city"] else "disabled",
                "Button_Number_1": "normal" if has["street"] else "disabled",
                "Button_Cross_1": "normal" if has["street"] else "disabled"}

    def number():
        house_number_entry(dlg)
    handlers = {"Button_Country_1": lambda: dlg._open_speller("country"),
                "Button_City_1": lambda: dlg._open_speller("city"),
                "Button_Street_1": lambda: dlg._open_speller("street"),
                "Button_Number_1": number, "Button_Cross_1": dlg._on_intersect,
                "Button_Save_1": dlg._on_save, "Button_POI_1": dlg._on_poi, "Button_MAP_1": dlg._on_map,
                "Button_OK_1": dlg._on_start}
    tree = app.hmi_fw.screens[ADDRESS_SCREEN]
    ok_lab = _label_of(tree, "Button_OK_1")
    extra = {ok_lab: T(581)} if dlg.on_done and ok_lab else {}
    p = FwPanel(app, ADDRESS_SCREEN, handlers=handlers, texts=dict(texts(), **extra), states=states(),
                on_back=dlg.destroy, parent=dlg)

    def changed(*_a):
        if p.winfo_exists():
            p.set_content(dict(texts(), **extra), states())
    for var in dlg.value_vars.values():
        var.trace_add("write", changed)
    dlg.status_var.trace_add("write", lambda *_a: dlg.status_var.get() and app._set_status(dlg.status_var.get()))
    return p


# ---------------------------------------------------------------- guidance

def _guidance(app, variant="VWHU_2D"):
    fwh = app.hmi_fw
    cache = fwh.__dict__.setdefault("_guidance_sets", {})
    if variant not in cache:
        cache[variant] = fwh.fw.guidance_pictograms(variant)
    return cache[variant]


# The compass is the round dial of the 2.5D set; everything else the 2D set.
COMPASS_VARIANT = "VWHU_25D"


def pictogram_image(app, name, groups=(0,), variant=None):
    """Firmware guidance pictogram `name` (Turn-090_r, Follow, Arrived ...)
    as a 400x250 RGBA image in the guidance canvas's coordinates, or None."""
    if variant is None:
        variant = COMPASS_VARIANT if name.startswith("Compass-") else "VWHU_2D"
    g = _guidance(app, variant)
    pid = g["names"].get(name)
    if pid is None:
        return None
    cache = app.hmi_fw.__dict__.setdefault("_picto_cache", {})
    k = (app.hmi_fw.skin_name, variant, pid, tuple(groups))
    if k not in cache:
        cache[k] = app.hmi_fw.skin.pictogram(g["layers"].get(pid, []), groups=groups)
    return cache[k]


PICTO_JUNCTION = (174, 124)     # the junction in the turn pictograms' coordinates


def arm_groups(app, name, arms, tolerance=30.0):
    """The optional layer groups of pictogram `name` that draw the side
    roads in `arms` (directions relative to arriving, +right): each group's
    direction runs from the junction to its image's farthest corner; groups
    whose image lies far from the junction are not arms."""
    if not arms or not name.startswith("Turn-"):
        return ()
    g = _guidance(app, "VWHU_2D")
    pid = g["names"].get(name)
    if pid is None:
        return ()
    cx, cy = PICTO_JUNCTION
    dirs = {}
    for grp, _img, x, y, w, h in g["layers"].get(pid, []):
        if grp == 0 or math.hypot(x + w / 2.0 - cx, y + h / 2.0 - cy) > 60:
            continue
        fx, fy = max(((x, y), (x + w, y), (x, y + h), (x + w, y + h)),
                     key=lambda c: (c[0] - cx) ** 2 + (c[1] - cy) ** 2)
        dirs[grp] = math.degrees(math.atan2(fx - cx, cy - fy))
    out = set()
    for a in arms:      # each road lights its nearest group
        near = [(abs((a - d + 180.0) % 360.0 - 180.0), grp) for grp, d in dirs.items()]
        if near:
            diff, grp = min(near)
            if diff <= tolerance:
                out.add(grp)
    return tuple(sorted(out))


def guidance_node(app):
    """The VWGUICanvasGuidance (NavSymbol_1 of Splitscreen_Container)."""
    return hfw.find_node(app.hmi_fw.screens.get("Splitscreen_Container", {}), "NavSymbol_1") or {}


# The distance bar counts down the last BAR_RANGE_M before a manoeuvre, in
# the DistanceBar pictogram's 13 steps (the viewer's choice of range).
BAR_RANGE_M = 300.0


def guidance_canvas(app, info):
    """The guidance display as the firmware lays it out (VWGUICanvasGuidance
    properties): the pictogram, the distance bar in Bargraph2DBounds, the
    distance in Distance2DBounds, the destination on top
    (DestStreet2DBounds) and the road at the bottom (CurrentStreet2DBounds),
    in the canvas's colours and font. `info`: {"pictogram", "distance" (m or
    None), "street", "dest"}. RGBA image of the canvas's size (400x309)."""
    from PIL import ImageDraw
    node = guidance_node(app)
    W, H = (node.get("Bounds") or [0, 0, 400, 309])[2:]
    img = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    name = info.get("pictogram") or "Follow"
    pic = pictogram_image(app, name, groups=(0,) + arm_groups(app, name, info.get("arms") or []))
    if pic is not None:
        pic = pic.crop((0, 0, min(W, pic.width), min(H, pic.height)))
        dx = dy = 0
        if name.startswith("Compass-"):
            # The pictograms sit in the arrow area left of the distance bar;
            # the compass (nothing else drawn with it) is centred on the
            # canvas, measured on its solid pixels (not the faint shadow).
            import numpy as np
            solid = np.asarray(pic.split()[3]) > 128
            ys, xs = np.nonzero(solid)
            if len(xs):
                dx = int(round((W - (xs.max() + 1 - xs.min())) / 2.0 - xs.min()))
                dy = int(round((H - (ys.max() + 1 - ys.min())) / 2.0 - ys.min()))
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        layer.paste(pic, (dx, dy))
        img.alpha_composite(layer)
    dist = info.get("distance")
    bx, by, bw, bh = node.get("Bargraph2DBounds") or [337, 60, 32, 166]
    bar_shown = False
    if dist is not None and dist <= BAR_RANGE_M and info.get("pictogram") not in ("Follow", None):
        steps = max(1, min(13, int(math.ceil(dist / BAR_RANGE_M * 13))))
        bar = pictogram_image(app, "DistanceBar", groups=(0, steps))
        if bar is not None:
            img.alpha_composite(bar.crop((0, 0, bw, bh)), (bx, by))
            bar_shown = True
    skin = app.hmi_fw.skin
    draw = ImageDraw.Draw(img)

    def text(key, value):
        b = node.get(key + "2DBounds")
        if not b or not value:
            return
        x, y, w, h = b
        font = skin.font(node.get(key + "FontNameIdx2D", node.get("CurrentStreetFontNameIdx2D", 1)),
                         node.get(key + "FontSizeIdx2D", 0))
        col = skin.color(node.get(key + "Foreground2D", 64)) or (192, 192, 192, 255)
        align = node.get(key + "2DAlignment", 0)
        while draw.textlength(value, font=font) > w and len(value) > 3:
            value = value[:-2].rstrip() + "…" if not value.endswith("…") else value[:-2] + "…"
        tw = draw.textlength(value, font=font)
        tx = x + (w - tw if align == 2 else (w - tw) / 2 if align == 1 else 0)
        draw.text((tx, y + h / 2), value, fill=tuple(col), font=font, anchor="lm")
    plate = lane_plate(app, info.get("lanes") or [])
    if plate is not None:
        # the lanes on the top line, in the destination's place
        dx_, dy_, dw_, dh_ = node.get("DestStreet2DBounds") or [20, 6, 360, 41]
        k = min(1.0, dw_ / float(plate.width), (dh_ + 6) / float(plate.height))
        pw, ph = max(1, int(plate.width * k)), max(1, int(plate.height * k))
        img.alpha_composite(plate.resize((pw, ph), Image.LANCZOS),
                            (int(dx_ + (dw_ - pw) / 2), int(dy_ + (dh_ - ph) / 2)))
        info = dict(info, dest="")
    from rns510_route import format_distance
    if bar_shown:
        # The firmware's distance box reaches into the bar: end it before.
        node = dict(node, Distance2DBounds=[node.get("Distance2DBounds", [235, 194, 145, 41])[0], 194,
                                            bx - 8 - node.get("Distance2DBounds", [235])[0], 41])
    text("Distance", format_distance(dist) if dist is not None else "")
    text("CurrentStreet", info.get("street") or "")
    text("DestStreet", info.get("dest") or "")
    return img


def lane_plate(app, masks):
    """The lane guidance plate as LaneManager.paintLaneGuidance draws it: an
    end piece, the lanes' tiles (Lane.info images for each firmware lane
    mask) with the separator between them, and the other end piece. RGBA
    image, or None without lanes."""
    if not masks:
        return None
    fwh = app.hmi_fw
    info = getattr(fwh, "_lane_images", None)
    if info is None:
        info = fwh._lane_images = fwh.fw.lane_images()
    sk = fwh.skin
    tiles = [sk.image(info["lane"].get(m, info["lane"].get(LANE_NONE, 142))) for m in masks]
    tiles = [t for t in tiles if t is not None]
    if not tiles:
        return None
    left, right = sk.image(info["end"].get(2, 138)), sk.image(info["end"].get(8, 139))
    sep = sk.image(info["separator"]) if info["separator"] is not None else None
    parts = [left]
    for i, t in enumerate(tiles):
        parts.append(t)
        if sep is not None and i < len(tiles) - 1:
            parts.append(sep)
    parts.append(right)
    parts = [q for q in parts if q is not None]
    H = max(q.height for q in parts)
    img = Image.new("RGBA", (sum(q.width for q in parts), H), (0, 0, 0, 0))
    x = 0
    for q in parts:
        img.alpha_composite(q.convert("RGBA"), (x, (H - q.height) // 2))
        x += q.width
    return img


LANE_NONE = 512


def lane_plate_node(app):
    """Menu_MAP_MAIN's VWGUICanvasLaneGuidancePlate (Control_LaneGuidance_1)."""
    return hfw.find_node(app.hmi_fw.screens.get(MAP_SCREEN, {}), "Control_LaneGuidance_1") or {}


def split_screen_on(app):
    """Setup Map "Split-screen" is on and the map is shown."""
    return bool(getattr(app, "hmi", None) and app.hmi.settings.get("split_screen")
                and getattr(app, "_split_screen", None) is not None)


# Split-screen contents (Splitscreen_ContainerRules, DropDownItem "Name"):
# (item, button text, list text, panel). The panels the firmware fills from
# the navigation; NavSymbol_1 is the guidance canvas.
SPLIT_ITEMS = [("NAV_SYMBOL", 215, 216, "NavSymbol_1"), ("WAYPOINT_LIST", 217, 218, "WaypointList_1"),
               ("MANEUVER_LIST", 219, 220, "ManeuverList_1"), ("COMPASS", 221, 222, "Compass_1"),
               ("POSITION_MAP", 223, 224, "PositionMap_1"), ("OVERALL_MAP", 225, 226, "OverallMap_1"),
               ("GPS_VIEWER", 228, 229, "GPSViewer_1"), ("OFFROAD_CAR_INFO", 231, 232, "OffroadCarInfo_1")]
SPLIT_PANELS = ("Tourplan_1", "OffroadCarInfo_1", "GPSViewer_1", "OverallMap_1", "PositionMap_1",
                "Compass_1", "ManeuverList_1", "WaypointList_1", "NavSymbol_1")
# the split maps are redrawn at most this often (s) while the car moves
SPLIT_MAP_REFRESH_S = 2.0


def split_items(app):
    """The split-screen contents offered now: the guidance ones with a
    route, the waypoint list in waypoint mode."""
    guided = getattr(app, "route", None) is not None
    out = []
    for item in SPLIT_ITEMS:
        if item[0] in ("NAV_SYMBOL", "MANEUVER_LIST") and not guided:
            continue
        if item[0] == "WAYPOINT_LIST" and not (app.hmi.wp_mode and getattr(app, "wp_tour", None)):
            continue
        out.append(item)
    return out


def split_content(app):
    """The split screen's content: the chosen one (setting "split_content",
    first the NAV symbol) when offered now, else the compass."""
    want = app.hmi.settings.get("split_content", "NAV_SYMBOL")
    ids = [i[0] for i in split_items(app)]
    return want if want in ids else "COMPASS"


class SplitScreen:
    """Splitscreen_Container on the left of the map (Menu_MAP_MAIN with
    Nav_SplitScreen_Content <= 1: the map's centre point moves to x 600).
    Its drop-down (GUI_DropDown_Map_SplitScreen) picks the content: NAV
    symbol, waypoint list, manoeuvre list, compass, position map, overview,
    GPS viewer, off-road info. A tap on a split map opens its options
    (Menu_MAP_OVERALLMAP_OPT). Its close button turns the split screen off."""

    def __init__(self, app):
        import copy
        self.app = app
        self.fw_tree = copy.deepcopy(app.hmi_fw.screens["Splitscreen_Container"])
        self.node = guidance_node(app)
        comp = lambda c: app.hmi_fw.fw.component("vdo/rns/uig/xbc/list/%sComponent" % c)
        self.tpl_man, self.tpl_wp = comp("VWList_Item_3_175"), comp("VWList_Item_2_176")

        def close():
            app.hmi.settings["split_screen"] = False
            app.hmi.save()
            app.hmi_split_screen_changed()
        self.ov = FwOverlay(app, self.fw_tree, [(0, 0, 400, 384)],
                            handlers={"Close_Button_1": close, "Button_1": self.dropdown},
                            shown={"Splitscreen_Container_1"}, extra=self._extra)
        self.ov.is_map_bar = True
        self.ov.on_background_tap = self._tap
        self.ov._on_destroy = [lambda: setattr(app, "_split_screen", None)]
        self._last = None
        self._map = (None, 0.0, None)          # (image, time, key)
        self.show()

    # content --------------------------------------------------------------
    def content(self):
        return split_content(self.app)

    def _texts_lists(self, item):
        app = self.app
        tx = app.hmi_fw.text
        label = dict((i[0], i[1]) for i in SPLIT_ITEMS)
        texts = {"LabelTextDropDown_1": tx(label[item])}
        lists = {}
        if item == "COMPASS":
            lon, lat = app.car_position()
            texts["CurrentStreet_1"] = app.hmi_place_name(lon, lat) if lon is not None else ""
        elif item == "GPS_VIEWER":
            lon, lat = app.car_position()
            texts.update({"Latetude_1": hmi.format_dms(lat, "N", "S") if lat is not None else "",
                          "Longitude_1": hmi.format_dms(lon, "E", "W") if lon is not None else "",
                          "Altitude_1": "", "Satellites_1": tx(133, "-", "-"), "Mode_1": tx(130)})
        elif item == "MANEUVER_LIST":
            lists["List_2"] = {"templates": [self.tpl_man], "rows": self._maneuver_rows()}
        elif item == "WAYPOINT_LIST":
            lists["List_1"] = {"templates": [self.tpl_wp], "rows": self._waypoint_rows()}
        return texts, lists

    def _maneuver_rows(self):
        from rns510_route import format_distance
        app = self.app
        route = getattr(app, "route", None)
        if route is None:
            return []
        along = app.route_along()
        rows = []
        for m in [m for m in route.maneuvers if m["at"] >= along][:3]:
            rows.append({"LabelText_1_2": format_distance(m["at"] - along), "LabelText_3_1": m["name"] or "",
                         "LabelBitmap_10": pictogram_image(app, m["pictogram"])})
        return rows

    def _waypoint_rows(self):
        from rns510_route import dist_m, format_distance
        app = self.app
        tour = getattr(app, "wp_tour", None)
        if not tour:
            return []
        lon, lat = app.car_position()
        start = getattr(app, "wp_target", 0)
        rows = []
        for k, pt in list(enumerate(tour["points"]))[start:start + 3]:
            rows.append({"LabelText_0_1": str(k + 1),
                         "LabelText_1_1": pt.get("name") or app.hmi_place_name(pt["lon"], pt["lat"]),
                         "LabelText_2_1": format_distance(dist_m(lon, lat, pt["lon"], pt["lat"]))})
        return rows

    def show(self):
        item = self.content()
        panel = dict((i[0], i[3]) for i in SPLIT_ITEMS)[item]
        hidden = {p for p in SPLIT_PANELS if p != panel}
        texts, lists = self._texts_lists(item)
        self.ov.hidden = hidden
        self.ov.shown = {"Splitscreen_Container_1", panel}
        self.ov.texts.update(texts)
        self.ov.lists = lists
        self.ov.refresh()

    # drop-down --------------------------------------------------------------
    def dropdown(self):
        app = self.app
        items = split_items(app)
        tpl = app.hmi_fw.fw.component("vdo/rns/uig/xbc/list/VWList_Item_1_177Component")
        rows = [{"LabelText_2": app.hmi_fw.text(i[2])} for i in items]

        def pick(r):
            dd.destroy()
            if r < len(items):
                app.hmi.settings["split_content"] = items[r][0]
                app.hmi.save()
                self._map = (None, 0.0, None)
                self.show()
        dd = FwOverlay(app, "GUI_DropDown_Map_SplitScreen", [(0, 0, 800, 480)], handlers={"DropDownList_1": pick},
                       lists={"DropDownList_1": {"templates": [tpl], "rows": rows}})
        dd.is_map_bar = True                  # the split screen stays
        dd.on_background_tap = lambda x, y: dd.destroy()
        return dd

    def _tap(self, x, y):
        """A tap on a split map: Menu_MAP_OVERALLMAP_OPT."""
        if self.content() in ("POSITION_MAP", "OVERALL_MAP") and 15 <= x < 385 and 78 <= y < 374:
            split_map_options(self.app)

    # drawing ----------------------------------------------------------------
    def _extra(self, cw, ch):
        app = self.app
        item = self.content()
        sx, sy = cw / 800.0, ch / 480.0

        def place(img, x, y, w, h):
            sw, sh = max(1, int(round(w * sx))), max(1, int(round(h * sy)))
            return [(img.resize((sw, sh), Image.LANCZOS), int(round(x * sx)), int(round(y * sy)), sw, sh)]
        if item == "NAV_SYMBOL":
            x, y, w, h = self.node.get("Bounds") or [0, 75, 400, 309]
            return place(guidance_canvas(app, app.guidance_info()), x, y, w, h)
        if item == "COMPASS":
            heading = getattr(app, "car_heading", 0.0) or 0.0
            comp = pictogram_image(app, "Compass-%03d" % (int(round(heading / 22.5)) % 16 * 225 // 10),
                                   variant="VWHU_25D")
            if comp is None:
                return []
            comp = comp.copy()
            comp.thumbnail((360, 150))
            canvas = Image.new("RGBA", (400, 158), (0, 0, 0, 0))
            canvas.alpha_composite(comp, ((400 - comp.width) // 2, (158 - comp.height) // 2))
            return place(canvas, 0, 80, 400, 158)
        if item in ("POSITION_MAP", "OVERALL_MAP"):
            img = self._map_image("position" if item == "POSITION_MAP" else "overview")
            return place(img, 15, 78, 370, 296) if img is not None else []
        if item == "OFFROAD_CAR_INFO":
            return place(offroad_image(app, 400, 304), 0, 80, 400, 304)
        return []

    def _map_image(self, kind):
        import time as _time
        view = self.app.hmi.settings.get("split_map_view", "2D")
        key = (kind, view, getattr(self.app, "route", None) is not None)
        img, t, k = self._map
        if img is None or k != key or _time.time() - t >= SPLIT_MAP_REFRESH_S:
            img = self.app.split_map_image(kind, 370, 296, view=view)
            self._map = (img, _time.time(), key)
        return img

    def update(self):
        info = self.app.guidance_info()
        item = self.content()
        key = (item, tuple(sorted((k, str(v)) for k, v in info.items())), self.app.car_position())
        if key != self._last and self.ov.winfo_exists():
            changed_item = self._last is None or self._last[0] != item
            self._last = key
            if changed_item or item in ("COMPASS", "GPS_VIEWER", "MANEUVER_LIST", "WAYPOINT_LIST"):
                self.show()
            else:
                self.ov.refresh_extra()

    def destroy(self):
        self.ov.destroy()


def split_map_options(app):
    """Menu_MAP_OVERALLMAP_OPT "Split-screen map options": the split map in
    2D / 3D (Nav_MapSplit_Perspective) and Topographic, beside the map."""
    st = app.hmi.settings

    def states():
        v = st.get("split_map_view", "2D")
        return {"Button_4": "selected" if v == "2D" else "normal",
                "Button_3": "selected" if v == "3D" else "normal",
                "Button_2": "checked" if st.get("split_map_topo") else "normal"}

    def view(v):
        st["split_map_view"] = v
        app.hmi.save()
        p.set_content(states=states())
        split = getattr(app, "_split_screen", None)
        if split is not None:
            split._map = (None, 0.0, None)

    def topo():
        st["split_map_topo"] = not st.get("split_map_topo")
        app.hmi.save()
        p.set_content(states=states())

    def map_img(cw, ch):
        split = getattr(app, "_split_screen", None)
        kind = "position" if split is None or split.content() == "POSITION_MAP" else "overview"
        img = app.split_map_image(kind, 370, 296, view=st.get("split_map_view", "2D"))
        if img is None:
            return []
        sx, sy = cw / 800.0, ch / 480.0
        sw, sh = max(1, int(370 * sx)), max(1, int(296 * sy))
        return [(img.resize((sw, sh), Image.LANCZOS), int(15 * sx), int(78 * sy), sw, sh)]
    p = FwOverlay(app, "Menu_MAP_OVERALLMAP_OPT", [(0, 0, 800, 480)], opaque=True, extra=map_img,
                  handlers={"Button_4": lambda: view("2D"), "Button_3": lambda: view("3D"), "Button_2": topo},
                  states=states())
    return p


def maneuver_list(app):
    """Menu_NAV_ROUTE_MANEUVERLIST_LIST: the route's manoeuvres, each "in
    <distance> <pictogram>: <road>"; a row opens the details (669 / 670)."""
    route = getattr(app, "route", None)
    if route is None:
        return None
    from rns510_route import format_distance
    along = app.route_along()
    mans = [m for m in route.maneuvers if m["at"] >= along]
    words = {"Turn-045_r": "slight right", "Turn-045_l": "slight left", "Turn-090_r": "right",
             "Turn-090_l": "left", "Turn-135_r": "sharp right", "Turn-135_l": "sharp left",
             "U-Turn-Left": "U-turn", "U-Turn-Right": "U-turn", "Exit_R": "exit right",
             "Exit_L": "exit left", "Arrived": "destination"}
    rows = ["%s  %s  %s" % (format_distance(m["at"] - along), words.get(m["pictogram"], m["pictogram"]),
                            m["name"]) for m in mans]

    def pick(r):
        m = mans[r]
        idx = app.hmi_fw.rule_text("Menu_NAV_ROUTE_MANEUVERLIST_DETAIL", 3)
        body = app.hmi_fw.text(idx, format_distance(m["at"] - along), words.get(m["pictogram"], ""),
                               m["name"] or "—") if idx is not None else rows[r]
        p = FwPanel(app, "Menu_NAV_ROUTE_MANEUVERLIST_DETAIL", texts={"Text_2": body})

        def icon(cw, ch, name=m["pictogram"]):
            pic = pictogram_image(app, name)
            node = hfw.find_node(app.hmi_fw.screens["Menu_NAV_ROUTE_MANEUVERLIST_DETAIL"], "Icon_5") or {}
            if pic is None or not node:
                return []
            bbox = pic.getbbox() or (0, 0, pic.width, pic.height)
            x, y, w, h = node["Bounds"]
            sx, sy = cw / 800.0, ch / 480.0
            sw, sh = max(1, int(w * 2 * sx)), max(1, int(h * 2 * sy))
            return [(pic.crop(bbox).resize((sw, sh), Image.LANCZOS), int(x * sx), int(y * sy), sw, sh)]
        p.extra = icon
        p.refresh()
        return p
    return single_list(app, "Menu_NAV_ROUTE_MANEUVERLIST_LIST", None, rows, pick)


def route_list(app):
    """Menu_NAV_ROUTE_ROUTELIST_LIST: the roads of the route with their
    lengths, then the destination."""
    route = getattr(app, "route", None)
    if route is None:
        return None
    from rns510_route import format_distance
    rows, cur, acc = [], None, 0.0
    for leg in route.legs:
        for st in leg.steps:
            name = st.name or "—"
            if cur is not None and name == cur:
                acc += st.length
                continue
            if cur is not None:
                rows.append("%s  %s" % (format_distance(acc), cur))
            cur, acc = name, st.length
    if cur is not None:
        rows.append("%s  %s" % (format_distance(acc), cur))
    d = app.hmi.destination
    idx = app.hmi_fw.rule_text("Menu_NAV_ROUTE_ROUTELIST_LIST", 1)
    if d:
        rows.append((app.hmi_fw.text(idx, d["name"]) if idx is not None else d["name"]).replace("\n", " "))
    return single_list(app, "Menu_NAV_ROUTE_ROUTELIST_LIST", None, rows, lambda r: None)


# ------------------------------------------------------- instrument cluster

CLUSTER_PHOTO = os.path.join(HERE, "assets", "cluster_photo.png")
# The middle display of the cluster photo, in a 1600x1200 photo's pixels
# (scaled to the photo's real size).
CLUSTER_SCREEN_BOX = (622, 396, 966, 648)


CLUSTER_OUTLINE = os.path.join(HERE, "assets", "cluster_photo_outline.png")
# The photo is taken turned 1.14 degrees clockwise (its housing's bottom edge
# drops 0.0198 px per px); it and the outline are turned back by this much.
CLUSTER_PHOTO_TILT_DEG = 1.14


def _straight(img):
    """`img` (the cluster photo or its outline copy) turned level."""
    return img.rotate(CLUSTER_PHOTO_TILT_DEG, resample=Image.BICUBIC, fillcolor=(255, 255, 255))


def _cluster_mask(photo):
    """The cluster's screen as a mask (L image, photo size): the inside of
    the red outline drawn on a copy of the photo (cluster_photo_outline.png)
    when there is one, else the dark pixels inside CLUSTER_SCREEN_BOX, so
    the dial rims that overlap the screen stay in front."""
    import numpy as np
    from PIL import ImageDraw
    fx, fy = photo.width / 1600.0, photo.height / 1200.0
    x0, y0, x1, y1 = [int(round(v * f)) for v, f in zip(CLUSTER_SCREEN_BOX, (fx, fy, fx, fy))]
    if os.path.exists(CLUSTER_OUTLINE):
        o = np.asarray(_straight(Image.open(CLUSTER_OUTLINE).convert("RGB")).resize(photo.size)).astype(int)
        orig = np.asarray(photo).astype(int)
        # the drawn line: red where the copy differs from the photo (the
        # dial needles are red in both)
        red = ((o[..., 0] > 190) & (o[..., 1] < 80) & (o[..., 2] < 80)
               & (np.abs(o - orig).sum(axis=2) > 60))
        if red.sum() > 50:
            wall = Image.fromarray((red * 255).astype(np.uint8), "L").copy()
            ys, xs = np.nonzero(red)
            seed = (int(xs.mean()), int(ys.mean()))
            filled = wall.copy()
            ImageDraw.floodfill(filled, seed, 128)
            m = np.asarray(filled)
            return Image.fromarray(((m == 128) | red).astype(np.uint8) * 255, "L")
    g = np.asarray(photo.convert("L")).astype(int)
    mask = np.zeros_like(g, dtype=np.uint8)
    box = g[y0:y1, x0:x1]
    mask[y0:y1, x0:x1] = np.where(box < 70, 255, 0)
    from PIL import ImageFilter
    return Image.fromarray(mask, "L").filter(ImageFilter.MedianFilter(5))


# The two big dials of the cluster photo (turned level, 1600x1200 pixels):
# hub centre, needle length, and the scale labels' positions with their
# values (the speedometer's scale is not linear: angles are interpolated
# between the labels). Measured on the photo.
CLUSTER_GAUGES = {
    "speed": {"hub": (1175, 640), "needle": 168, "unit": "mph", "labels": [
        (0, (1078, 743)), (10, (1055, 720)), (20, (1043, 681)), (30, (1030, 643)), (40, (1042, 605)),
        (50, (1054, 567)), (60, (1080, 540)), (70, (1113, 512)), (80, (1152, 505)), (90, (1188, 505)),
        (100, (1228, 520)), (110, (1268, 540)), (120, (1283, 576)), (130, (1298, 607)), (140, (1300, 643)),
        (160, (1298, 680)), (180, (1277, 713)), (200, (1252, 745))]},
    "rpm": {"hub": (435, 640), "needle": 168, "unit": "1/min x 1000", "labels": [
        (0, (343, 743)), (1000, (293, 646)), (2000, (338, 547)), (3000, (435, 505)), (4000, (533, 547)),
        (5000, (575, 650)), (6000, (525, 742))]},
}
NEEDLE_COLOR = (225, 30, 25)


def _gauge_angles(g):
    """[(value, angle in degrees clockwise from up)] of a dial's labels,
    angles made increasing."""
    hx, hy = g["hub"]
    out, prev = [], None
    for v, (x, y) in g["labels"]:
        a = math.degrees(math.atan2(x - hx, hy - y))
        if prev is not None:
            while a < prev:
                a += 360.0
        out.append((v, a))
        prev = a
    return out


def gauge_angle(g, value):
    pts = _gauge_angles(g)
    value = max(pts[0][0], min(pts[-1][0], value))
    for (v0, a0), (v1, a1) in zip(pts, pts[1:]):
        if value <= v1:
            return a0 + (a1 - a0) * (value - v0) / float(v1 - v0 or 1)
    return pts[-1][1]


def _erase_needles(photo):
    """The photo with its own needles (red, resting near 0) filled in: the
    needle's axis is fitted through its red pixels, and a band along it is
    blended across from the dial face on either side."""
    import numpy as np
    a = np.asarray(photo).astype(float)
    out = a.copy()
    H, W = a.shape[:2]
    yy, xx = np.mgrid[0:H, 0:W]
    red = (a[..., 0] - a[..., 1] > 50) & (a[..., 0] > 110)
    half, side = 16, 20         # band half width (needle + its shadow), face sample
    for g in CLUSTER_GAUGES.values():
        hx, hy = g["hub"]
        rest = gauge_angle(g, g["labels"][0][0])
        r = np.hypot(xx - hx, yy - hy)
        ang = np.degrees(np.arctan2(xx - hx, hy - yy))
        diff = (ang - rest + 180.0) % 360.0 - 180.0
        ys, xs = np.nonzero(red & (r > 25) & (r < g["needle"] + 20) & (np.abs(diff) < 25))
        if len(xs) < 20:
            continue
        mx, my = xs.mean(), ys.mean()
        cov = np.cov(np.vstack((xs - mx, ys - my)))
        ux, uy = np.linalg.eigh(cov)[1][:, -1]
        if ux * (mx - hx) + uy * (my - hy) < 0:
            ux, uy = -ux, -uy
        px, py = -uy, ux
        tt = (xs - hx) * ux + (ys - hy) * uy
        # the fitted axis, through the needle's pixels, from near the hub out
        ox, oy = mx - ux * ((mx - hx) * ux + (my - hy) * uy), my - uy * ((mx - hx) * ux + (my - hy) * uy)

        def at(t, sft):
            x = int(round(ox + ux * t + px * sft))
            y = int(round(oy + uy * t + py * sft))
            return min(max(x, 0), W - 1), min(max(y, 0), H - 1)
        for t10 in range(int(max(20, tt.min() - 2) * 10), int((tt.max() + 6) * 10)):
            t = t10 / 10.0
            xl, yl = at(t, -side)
            xr, yr = at(t, side)
            cl, cr = a[yl, xl], a[yr, xr]
            for s10 in range(-half * 10, half * 10 + 1, 5):
                sft = s10 / 10.0
                x, y = at(t, sft)
                f = (sft + side) / (2.0 * side)
                out[y, x] = cl * (1 - f) + cr * f
    img = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), "RGB")
    # The resting needles lay across the "0" of each scale: put it back.
    from PIL import ImageDraw, ImageFont
    try:
        font = ImageFont.truetype("arialbd.ttf", 34)
    except OSError:
        font = ImageFont.load_default()
    d = ImageDraw.Draw(img)
    for g in CLUSTER_GAUGES.values():
        v, (x, y) = g["labels"][0]
        d.text((x, y), str(v), fill=(236, 236, 236), font=font, anchor="mm")
    return img


def _cluster_base(app, width, background):
    """The cluster at display width, cached: the photo turned level, its own
    needles painted over, cropped to the cluster, the white surround in
    `background`; with the screen mask and box, the hub patches and the
    photo-to-display transform."""
    import numpy as np
    from PIL import ImageDraw, ImageFilter
    cache = app.__dict__.setdefault("_cluster_bases", {})
    key = (width, background)
    if key in cache:
        return cache[key]
    photo = getattr(app, "_cluster_photo", None)
    if photo is None:
        photo = app._cluster_photo = _straight(Image.open(CLUSTER_PHOTO).convert("RGB"))
        app._cluster_mask = _cluster_mask(photo)
    clean = _erase_needles(photo)
    g = np.asarray(photo.convert("L"))
    ys, xs = np.nonzero(g < 235)
    crop = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1) if len(xs) else \
        (0, 0, photo.width, photo.height)
    out = clean.crop(crop)
    if background:
        # the photo's white surround in the colour behind the cluster (the
        # light area joined to the photo's corners, so the chrome highlights
        # inside the cluster stay; .copy(): an image over a numpy buffer
        # ignores floodfill)
        a = np.asarray(out).copy()
        light = Image.fromarray(((a.min(axis=2) > 190) * 255).astype(np.uint8), "L").copy()
        for corner in ((0, 0), (light.width - 1, 0), (0, light.height - 1),
                       (light.width - 1, light.height - 1)):
            if light.getpixel(corner) == 255:
                ImageDraw.floodfill(light, corner, 128)
        ring = Image.fromarray(((np.asarray(light) == 128) * 255).astype(np.uint8), "L")
        surround = np.asarray(ring.filter(ImageFilter.MaxFilter(3))) == 255
        a[surround] = Image.new("RGB", (1, 1), background).getpixel((0, 0))
        out = Image.fromarray(a, "RGB")
    k = width / float(out.width)
    size = (width, max(1, int(round(out.height * k))))
    base = out.resize(size, Image.LANCZOS)
    mask = app._cluster_mask.crop(crop).resize(size, Image.LANCZOS)
    box = mask.getbbox() or (0, 0, size[0], size[1])

    def to_disp(x, y):
        return (x - crop[0]) * k, (y - crop[1]) * k
    hubs = []
    for gname, gg in CLUSTER_GAUGES.items():
        hx, hy = to_disp(*gg["hub"])
        r = 26 * k
        patch_box = tuple(int(round(v)) for v in (hx - r, hy - r, hx + r, hy + r))
        patch = base.crop(patch_box)
        pm = Image.new("L", patch.size, 0)
        ImageDraw.Draw(pm).ellipse((0, 0, patch.size[0] - 1, patch.size[1] - 1), fill=255)
        hubs.append((patch, patch_box[:2], pm))
    cache[key] = {"img": base, "mask": mask, "box": box, "k": k, "to_disp": to_disp, "hubs": hubs}
    return cache[key]


def _draw_needles(app, base, img, values):
    """Needles at `values` {"speed": mph, "rpm": 1/min}, drawn 3x
    supersampled, with the photo's hub caps put back on top."""
    from PIL import ImageDraw
    S = 3
    W, H = img.size
    over = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(over)
    k = base["k"]
    for gname, g in CLUSTER_GAUGES.items():
        a = math.radians(gauge_angle(g, values.get(gname, 0.0)))
        hx, hy = base["to_disp"](*g["hub"])
        L = g["needle"] * k
        ux, uy = math.sin(a), -math.cos(a)
        px, py = -uy, ux
        w0, w1 = 4.5 * k, 1.4 * k
        pts = [(hx + px * w0, hy + py * w0), (hx + ux * L + px * w1, hy + uy * L + py * w1),
               (hx + ux * L - px * w1, hy + uy * L - py * w1), (hx - px * w0, hy - py * w0)]
        d.polygon([(x * S, y * S) for x, y in pts], fill=NEEDLE_COLOR + (255,))
    over = over.resize((W, H), Image.LANCZOS)
    img.paste(over, (0, 0), over)
    for patch, pos, pm in base["hubs"]:
        img.paste(patch, pos, pm)


def trip_canvas(app, trip):
    """The cluster's trip page (the viewer's own; the head unit's firmware has
    no cluster pages): driving time, distance and average speed of the
    simulated drive, in the skin's font and colours. 400x309 RGBA."""
    from PIL import ImageDraw
    img = Image.new("RGBA", (400, 309), (0, 0, 0, 255))
    d = ImageDraw.Draw(img)
    sk = app.hmi_fw.skin
    big, small = sk.font(1, 4), sk.font(1, 0)
    col = tuple(sk.color(64) or (192, 192, 192, 255))
    secs = trip.get("time_s", 0.0)
    km = trip.get("dist_m", 0.0) / 1000.0
    avg = km / (secs / 3600.0) if secs > 1 else 0.0
    rows = (("Trip", ""), ("Driving time", "%d:%02d h" % (secs // 3600, (secs % 3600) // 60)),
            ("Distance", "%.1f km" % km), ("Average speed", "%d km/h" % round(avg)))
    d.text((200, 30), rows[0][0], fill=col, font=big, anchor="mm")
    for k, (label, value) in enumerate(rows[1:]):
        y = 100 + 62 * k
        d.text((30, y), label, fill=col, font=small, anchor="lm")
        d.text((370, y), value, fill=col, font=big, anchor="rm")
    return img


def cluster_image(app, info, width=900, background=None, gauges=None, screen_img=None):
    """The instrument cluster: the photo with the guidance display (the
    firmware pictogram, bar, distance and road) in its middle screen
    (_cluster_mask()); `info` None = the screen off. `gauges` {"speed": mph,
    "rpm": 1/min} sets the needles (0 when missing). A plain dark frame if
    the photo is missing. PIL RGB."""
    if screen_img is not None:
        canvas = screen_img.convert("RGB")
    else:
        canvas = (guidance_canvas(app, info) if info else Image.new("RGBA", (400, 309), (0, 0, 0, 255))).convert("RGB")
    if os.path.exists(CLUSTER_PHOTO):
        base = _cluster_base(app, width, background)
        img = base["img"].copy()
        if info or screen_img is not None:
            bx0, by0, bx1, by1 = base["box"]
            sw, sh = bx1 - bx0, by1 - by0
            k = min(sw / float(canvas.width), sh / float(canvas.height))
            cw, ch = max(1, int(canvas.width * k)), max(1, int(canvas.height * k))
            screen = Image.new("RGB", (sw, sh), (0, 0, 0))
            screen.paste(canvas.resize((cw, ch), Image.LANCZOS), ((sw - cw) // 2, (sh - ch) // 2))
            img.paste(screen, (bx0, by0), base["mask"].crop((bx0, by0, bx1, by1)))
        _draw_needles(app, base, img, gauges or {})
        return img
    base = Image.new("RGB", (width, int(width * 0.42)), (24, 24, 26))
    x0, y0 = int(width * 0.36), int(width * 0.06)
    x1, y1 = int(width * 0.64), int(width * 0.36)
    sw, sh = x1 - x0, y1 - y0
    k = min(sw / float(canvas.width), sh / float(canvas.height))
    cw, ch = int(canvas.width * k), int(canvas.height * k)
    base.paste(canvas.resize((cw, ch), Image.LANCZOS), (x0 + (sw - cw) // 2, y0 + (sh - ch) // 2))
    return base


# ------------------------------------------------------------- tour memory

def screen_title(app, screen):
    """The text of a screen's title (its Title_2 label)."""
    tree = app.hmi_fw.screens.get(screen) or {}
    node = hfw.find_node(tree, "Title_2") or {}
    stack = [node]
    while stack:
        n = stack.pop()
        if isinstance(n.get("LabelIdx"), int):
            return app.hmi_fw.text(n["LabelIdx"]).replace("\n", " ")
        stack.extend(n.get("children", []))
    return screen


def tour_save_label(app):
    """"Save tour": no screen has it as its title, so it is the firmware
    text "Save <word>" matching the "Load <word>" title of the tour list."""
    fwh = app.hmi_fw
    load = screen_title(app, "Menu_NAV_LOAD_TOUR_LIST")
    texts = fwh.__dict__.get("_texts") or fwh.fw.texts()
    words = load.split()
    for t in texts:
        if t and t != load and len(t) < 20 and len(t.split()) == len(words) and t.split()[-1] == words[-1] \
                and t.split()[0].lower().startswith("sav"):
            return t
    return "Save " + words[-1] if words else "Save"


def _fill_lines(text, args):
    """Fill %1.. in `text`; lines still holding a placeholder are dropped."""
    for i in range(len(args), 0, -1):
        text = text.replace("%%%d" % i, str(args[i - 1]))
    return "\n".join(line for line in text.split("\n") if not re.search(r"%\d", line))


def tour_lines(app, screen, tour_name, entries):
    """A tour as the screen's Rules format it ("Tour: %1 / Destination: %2
    / Stopover dest. 1: %3 ..."), using the text with enough places."""
    fwh = app.hmi_fw
    if not hasattr(fwh, "_texts"):
        fwh._texts = fwh.fw.texts()
    ids = fwh.__dict__.setdefault("_rule_ids", {}).get(screen)
    if ids is None:
        ids = fwh._rule_ids[screen] = fwh.fw.rule_text_ids(screen)
    need = 2 + max(0, len(entries) - 1)
    best = None
    for i in ids:
        t = fwh._texts[i] if 0 <= i < len(fwh._texts) else ""
        n = len(set(re.findall(r"%(\d+)", t)))
        if n >= need and (best is None or n < best[0]):
            best = (n, t)
    args = [tour_name, entries[-1]["name"] if entries else "—"] + [e["name"] for e in entries[:-1]]
    if best is None:
        return "\n".join([tour_name] + [e["name"] for e in entries])
    return _fill_lines(best[1], args)


def text_speller(app, screen, value, on_ok, keyboard="Free_Upper_Latin"):
    """A free-text speller screen (VWGUISpellerFree, e.g.
    Menu_NAV_EDIT_TOUR_NAME) with an .alf keyboard; OK returns the text.
    Keys with a target layout (Shift, "$..% 0..9", "ABC") switch to it."""
    board = {"name": keyboard if _keyboard(app, keyboard) else "Upper"}
    board["letters"] = board["name"]
    text = [value or ""]

    def keys_now():
        return _keyboard(app, board["name"])

    def handlers():
        h = {"Close_Button_1": lambda: p.destroy()}
        for i in range(len(keys_now())):
            h["Key_%d" % i] = (lambda i=i: press(i))
        return h

    def type_value(v):
        text[0] += v
        p.set_content({"EntryText": text[0]})

    def press(i):
        keys = keys_now()
        k = keys[i]
        if k["template"].startswith("UmlautButton"):
            # "ÃÄÆ": the next letter with accents opens its pop-up
            board["accent"] = not board.get("accent")
            p.set_content(states={"Key_%d" % i: "selected" if board["accent"] else "normal"})
            return
        if board.get("accent") and sub_keys(keys, i):
            board["accent"] = False
            p.states = {n: v for n, v in p.states.items() if v != "selected"}
            p.refresh()
            accent_popup(app, screen, keys, i, type_value)
            return
        if k.get("target") or k["value"] == LETTERS_KEY:
            if "SpecialChar" not in board["name"]:
                board["letters"] = board["name"]
            board["name"] = k["target"] or board["letters"]
            p.tree = _speller_tree(app.hmi_fw, screen, keys_now())
            p.handlers = handlers()
            p.keyboard = board["name"]
            p.set_content({"EntryText": text[0]})
            return
        if k["template"].startswith("ButtonDel"):
            text[0] = text[0][:-1]
        elif k["template"].startswith("ButtonOK"):
            if text[0].strip():
                p.destroy()
                on_ok(text[0].strip())
            return
        elif k["value"]:
            text[0] += k["value"]
        p.set_content({"EntryText": text[0]})
    p = FwPanel(app, _speller_tree(app.hmi_fw, screen, keys_now()), handlers={}, texts={"EntryText": text[0]})
    p.handlers = handlers()
    p.typed = text
    p.keyboard = board["name"]
    return p


def save_tour(app):
    """Save tour: Menu_NAV_EDIT_TOUR_NAME for the name (the current one
    proposed), then "Tour saved." (Overlay_PO_NAV_TOUR_SAVED_SUCCESS)."""
    if not app.hmi.destination:
        return None

    def ok(name):
        app.hmi.save_tour(name)
        popup(app, "Overlay_PO_NAV_TOUR_SAVED_SUCCESS")
        refresh_all(app)
    return text_speller(app, "Menu_NAV_EDIT_TOUR_NAME", app.hmi.tour_name or "", ok)


def load_tour_list(app):
    """Menu_NAV_LOAD_TOUR_LIST: the saved tours; a row opens its details."""
    tours = app.hmi.tours
    return single_list(app, "Menu_NAV_LOAD_TOUR_LIST", None, [t["name"] for t in tours],
                       lambda r: load_tour_detail(app, r))


def load_tour_detail(app, k):
    """Menu_NAV_LOAD_TOUR_DETAIL: a saved tour's stops with Next / Prev and
    Select, which makes it the current tour and starts guidance."""
    tours = app.hmi.tours
    cur = [k]
    screen = "Menu_NAV_LOAD_TOUR_DETAIL"

    def texts():
        t = tours[cur[0]]
        return {"Text_2": tour_lines(app, screen, t["name"], t["entries"])}

    def states():
        return {"Button_Prev_1": "normal" if cur[0] > 0 else "disabled",
                "Button_Next_1": "normal" if cur[0] < len(tours) - 1 else "disabled"}

    def step(d):
        cur[0] = max(0, min(len(tours) - 1, cur[0] + d))
        p.set_content(texts(), states())

    def select():
        app.hmi.load_tour(tours[cur[0]])
        app.hmi_close_all()
        app.hmi_car_centre()
        app._redraw()
        app.hmi_route_changed()
        app._set_status("NAV: tour %s loaded." % tours[cur[0]]["name"])
    p = FwPanel(app, screen, handlers={"Button_Prev_1": lambda: step(-1), "Button_Next_1": lambda: step(1),
                                       "Button_Select_1": select}, texts=texts(), states=states())
    return p


def tour_memory(app):
    """Menu_NAV_TOUR_MEM_MANAGE_MAIN: "%1 tour(s) in memory", Delete all
    tours (confirmed) and Delete/rename tours."""
    screen = "Menu_NAV_TOUR_MEM_MANAGE_MAIN"
    idx = app.hmi_fw.rule_text(screen, 1)

    def texts():
        n = len(app.hmi.tours)
        return {"Text_1": app.hmi_fw.text(idx, n) if idx is not None else str(n)}

    def states():
        st = "normal" if app.hmi.tours else "disabled"
        return {"Button_1_1": st, "Button_2_1": st}

    def refresh():
        p.set_content(texts(), states())

    def delete_all():
        def ok():
            app.hmi.tours = []
            app.hmi.save()
            refresh()
        popup(app, "Overlay_PO_NAV_DEL_TOUR_MEM_CONFIRM", {"Button1_1": ok})

    def modify():
        tours = app.hmi.tours

        def pick(r):
            t = tours[r]

            def rename():
                def ok(name):
                    t["name"] = name
                    app.hmi.tours.sort(key=lambda x: x["name"].upper())
                    app.hmi.save()
                    lst.set_content(lists={"List_1": dict(lst.lists["List_1"], rows=[x["name"] for x in tours])})
                text_speller(app, "Menu_NAV_EDIT_TOUR_NAME_MODIFY", t["name"], ok)

            def delete():
                def ok():
                    tours.remove(t)
                    app.hmi.save()
                    lst.set_content(lists={"List_1": dict(lst.lists["List_1"], rows=[x["name"] for x in tours])})
                pop = popup(app, "Overlay_PO_NAV_DEL_TOUR_CONFIRM", {"Button1_1": ok})
                pop.set_content({"Text_1": t["name"]})
            pushup(app, [(T(1079), rename, True), (T(1078), delete, True)])
        lst = single_list(app, "Menu_NAV_MODIFY_TOUR_LIST", None, [t["name"] for t in tours], pick)
        return lst
    p = FwPanel(app, screen, handlers={"Button_2_1": delete_all, "Button_1_1": modify},
                texts=texts(), states=states())
    p.refresh_state = refresh
    return p


# ------------------------------------------------------- congestion ahead

CONGESTION_LENGTHS_M = (500, 1000, 2000, 3000, 5000, 10000, 20000)


def congestion_ahead(app):
    """Menu_MAP_ROUTE_CONGESTION_AHEAD "Set length of congestion": the
    stretch ahead on the route shown in the blocked-road colour; tapping the
    length field steps the length, OK blocks it and calculates a new route
    (Overlay_PO_MAP_ROUTE_CHANGED_HINT)."""
    from rns510_route import format_distance
    if getattr(app, "route", None) is None:
        return None
    k = [1]

    def preview():
        r = app.route
        if r is None:
            return
        a0 = app.route_along()
        app.congestion_preview = r.stretch(a0, a0 + CONGESTION_LENGTHS_M[k[0]])[1]
        app._redraw()
        ov.set_content({"Text_1": format_distance(CONGESTION_LENGTHS_M[k[0]])})

    def step():
        k[0] = (k[0] + 1) % len(CONGESTION_LENGTHS_M)
        preview()

    def ok():
        L = CONGESTION_LENGTHS_M[k[0]]
        ov.destroy()
        if app.hmi_block_ahead(L):
            popup(app, "Overlay_PO_MAP_ROUTE_CHANGED_HINT")

    def closed():
        app.congestion_preview = None
        if app.center_lon is not None:
            app._redraw()
    ov = FwOverlay(app, "Menu_MAP_ROUTE_CONGESTION_AHEAD",
                   [(0, 0, 800, 75), (10, 75, 100, 160), (10, 315, 100, 160), (110, 395, 590, 80),
                    (700, 315, 100, 160)],
                   handlers={"FieldClickResolver_1": step, "OK_Button_1": ok,
                             "ZoomPlus_Button_1": lambda: app.on_knob_zoom(1),
                             "ZoomMinus_Button_1": lambda: app.on_knob_zoom(-1),
                             "RocketZoom_Button_1": app.hmi_overview,
                             "CenterPosition_Button_1": app.hmi_car_centre})
    ov._on_destroy = [closed]
    preview()
    return ov


def block_list(app):
    """Menu_NAV_ROUTE_DEL_TEMP_CONGESTION_LIST "Remove exclusion": the
    blocked stretches; a row asks to delete it (confirmation pop-up)."""
    from rns510_route import format_distance
    blocks = app.blocks

    def rows():
        return ["%s  %s" % (format_distance(b["length"]), b["name"]) for b in blocks]

    def pick(r):
        idx = app.hmi_fw.rule_text("Overlay_PO_NAV_ROUTE_DEL_TEMP_CONGESTION_CONFIRM", 1)

        def ok():
            app.hmi_remove_block(r)
            if lst.winfo_exists():
                lst.set_content(lists={"List_1": dict(lst.lists["List_1"], rows=rows())})
        pop = popup(app, "Overlay_PO_NAV_ROUTE_DEL_TEMP_CONGESTION_CONFIRM", {"Button1_1": ok})
        pop.set_content({"Text_1": app.hmi_fw.text(idx, rows()[r]) if idx is not None else rows()[r]})
    lst = single_list(app, "Menu_NAV_ROUTE_DEL_TEMP_CONGESTION_LIST", None, rows(), pick)
    return lst


def alternative_routes(app):
    """Setup "Suggest 3 alternative routes": a push-up of the fastest,
    shortest and most economic routes with length and time (the firmware's
    route-type texts); the one picked becomes the route. The firmware has no
    screen of its own for this."""
    from rns510_route import format_distance, format_duration
    names = {"fastest": T(957), "shortest": T(959), "economic": T(956)}
    items = []
    for k, (mode, r) in enumerate(app.route_alternatives):
        label = "%s: %s, %s" % (names.get(mode, mode), format_distance(r.length), format_duration(r.time))
        items.append((label, lambda k=k: app.hmi_pick_route(k), True))
    if not items:
        return None
    ov = pushup(app, items)
    if ov is not None:
        # closing without a choice keeps the fastest
        # (deferred: a choice runs after the push-up closes)
        ov._on_destroy = [lambda: app.root.after(50, lambda: app.route_alternatives and app.hmi_pick_route(0))]
    return ov


# -------------------------------------------------------------- waypoints

def wp_mode_label(app):
    """"Waypoint navigation": the waypoint NAV screen's own title."""
    node = hfw.find_node(app.hmi_fw.screens.get("Menu_NAV_MAIN_NOGUIDANCE_WPMODE", {}), "Titel_1") or {}
    return app.hmi_fw.text(node["LabelIdx"]) if isinstance(node.get("LabelIdx"), int) else "Waypoints"


def wp_texts(app, screen):
    """The waypoint NAV screens' texts: tour, from, to, next waypoint (the
    %F beside the firmware's "Tour: / From: / To: / Next Waypoint:"), or the
    recording's waypoints."""
    if screen == "Menu_NAV_MAIN_RECORDING_WPMODE":
        rec = getattr(app, "wp_recording", None) or {"points": []}
        last = rec["points"][-1] if rec["points"] else None
        where = app.hmi_place_name(last["lon"], last["lat"]).split(" (")[0] if last else ""
        return {"Text_1": "%s\n%d\n%s" % (wp_mode_label(app), len(rec["points"]), where)}
    t = getattr(app, "wp_tour", None)
    if not t or not t["points"]:
        return {"Text2_1": "—\n—\n—\n—"}
    pts = t["points"]
    name = lambda q: app.hmi_place_name(q["lon"], q["lat"]).split(" (")[0]
    nxt = "%d / %d" % (app.wp_target + 1, len(pts)) if getattr(app, "wp_guiding", False) else "—"
    first, last = (pts[0], pts[-1]) if getattr(app, "wp_step", 1) > 0 else (pts[-1], pts[0])
    return {"Text2_1": "%s\n%s\n%s\n%s" % (t["name"], name(first), name(last), nxt)}


def wp_tour_menu(app):
    """Waypoint mode's Route push-up (Menu_NAV_MAIN_*_WPMODERules
    "Route_Text_Button"): Record waypoint tour (Menu_NAV_WP_START_REC_MAIN),
    Edit waypoint tour (Menu_NAV_WP_TP_MAIN)."""
    tx = app.hmi_fw.text
    return pushup(app, [
        (tx(590), lambda: wp_start_record(app), getattr(app, "wp_recording", None) is None),
        (tx(580), lambda: wp_tour_plan(app), bool(getattr(app, "wp_tour", None)))])


def wp_memory_menu(app):
    """Waypoint mode's Memory push-up ("Memory_Text_Button"): Load waypoint
    tour, Edit waypoint tour memory."""
    tx = app.hmi_fw.text
    return pushup(app, [(tx(583), lambda: wp_load_list(app), bool(app.hmi.wp_tours)),
                        (tx(584), lambda: wp_memory(app), True)])


def wp_start_record(app):
    """Menu_NAV_WP_START_REC_MAIN: New tour, or Extend existing tour
    (Menu_NAV_WP_START_REC_SEL_TOUR: Current tour / Select tour); then the
    recording mode."""
    def extend():
        def chosen(t):
            app.hmi_close_all()
            wp_rec_mode(app, t)
        cur = getattr(app, "wp_tour", None)
        sel = FwPanel(app, "Menu_NAV_WP_START_REC_SEL_TOUR", handlers={
            "Button_22_1": lambda: chosen(cur),
            "Button_21_1": lambda: single_list(app, "Menu_NAV_WP_LOAD_TOUR_LIST", None,
                                               [t["name"] for t in app.hmi.wp_tours],
                                               lambda r: chosen(app.hmi.wp_tours[r]))},
            states={"Button_22_1": "normal" if cur else "disabled",
                    "Button_21_1": "normal" if app.hmi.wp_tours else "disabled"})
        return sel
    return FwPanel(app, "Menu_NAV_WP_START_REC_MAIN", handlers={
        "Button_21_1": lambda: (app.hmi_close_all(), wp_rec_mode(app, None)), "Button_22_1": extend},
        states={"Button_22_1": "normal" if app.hmi.wp_tours else "disabled"})


def wp_rec_mode(app, base):
    """Menu_NAV_WP_START_REC_SEL_MODE: Automatic (a waypoint every
    WP_AUTO_M) or Manual ("Add waypoint" only); recording starts, extending
    `base` if given."""
    def go(manual):
        app.hmi_close_all()
        app.wp_start_recording(base=base, manual=manual)
        nav_main(app)
    return FwPanel(app, "Menu_NAV_WP_START_REC_SEL_MODE", handlers={
        "Button_21_1": lambda: go(False), "Button_22_1": lambda: go(True)})


def wp_manual_point(app):
    """Menu_NAV_WP_REC_NEWWP_MANUAL_CONFIRM "New waypoint" (manual
    recording): Save, Do not save, or Rename and save (Menu_NAV_WP_WAYPOINT_NAME)."""
    lon, lat = app.car_position()
    where = app.hmi_place_name(lon, lat).split(" (")[0]

    def save(name=None):
        p.destroy()
        app.wp_add_point(name)
        refresh_all(app)

    def rename():
        text_speller(app, "Menu_NAV_WP_WAYPOINT_NAME", where, save)
    p = FwPanel(app, "Menu_NAV_WP_REC_NEWWP_MANUAL_CONFIRM", handlers={
        "Button_12_1": save, "Button_11_1": lambda: p.destroy(), "Button_22_1": rename},
        texts={"Text_1": where})
    return p


def options_dropdown(app, screen, items, on_pick):
    """An Options drop-down (GUI_DropDown_TextN) with `items` (texts); a row
    calls on_pick(index), a tap outside closes it."""
    tree = app.hmi_fw.screens[screen]
    tpl = hfw.list_templates(app.hmi_fw.fw, tree, "DropDownList_1")
    lab = None
    for n in _walk(tpl[0] if tpl else {}):
        if n.get("cls") == "WLabel":
            lab = n.get("name")
    rows = [{lab: t} for t in items]

    def pick(r):
        dd.destroy()
        if r < len(items):
            on_pick(r)
    dd = FwOverlay(app, screen, [(0, 0, 800, 480)], handlers={"DropDownList_1": pick},
                   lists={"DropDownList_1": {"templates": tpl, "rows": rows}})
    dd.on_background_tap = lambda x, y: dd.destroy()
    return dd


def _wp_point_name(app, q):
    return q.get("name") or app.hmi_place_name(q["lon"], q["lat"]).split(" (")[0]


def wp_tour_plan(app):
    """Menu_NAV_WP_TP_MAIN "Tour plan: <tour>": the current tour's waypoints;
    a row shows it on the map (Menu_NAV_WP_TP_MAP), its Options (Show on
    map, Delete, Move, Add, Rename) edit the tour."""
    t = getattr(app, "wp_tour", None)
    if t is None:
        return None
    tx = app.hmi_fw.text
    tpl = app.hmi_fw.templates("Menu_NAV_WP_TP_MAIN")
    pts = t["points"]

    def rows():
        return [{"LabelText_2": "%d  %s" % (i + 1, _wp_point_name(app, q))} for i, q in enumerate(pts)]

    def changed():
        app.hmi.save()
        if p.winfo_exists():
            p.set_content(lists={"List_1": dict(p.lists["List_1"], rows=rows())})
        if app.center_lon is not None:
            app._redraw()

    def show(r):
        q = pts[r]
        preview_map(app, "Menu_NAV_WP_TP_MAP", dict(q, name=_wp_point_name(app, q)), _wp_point_name(app, q))

    def delete(r):
        def ok():
            if len(pts) > 1:
                del pts[r]
                app.wp_target = min(getattr(app, "wp_target", 0), len(pts) - 1)
                changed()
        popup(app, "Overlay_PO_NAV_WP_WAYPOINT_DELETE_CONFIRM", {"Button1_1": ok})

    def move(r):
        def chosen(k):
            q = pts.pop(r)
            pts.insert(k + 1 if k < r else k, q)
            changed()

        def sel():
            others = [i for i in range(len(pts)) if i != r]
            lst = single_list(app, "Menu_NAV_WP_WAYPOINT_MOVE_SEL", None,
                              ["%d  %s" % (i + 1, _wp_point_name(app, pts[i])) for i in others],
                              lambda k: (lst.destroy(), chosen(others[k])))
        popup(app, "Overlay_PO_NAV_WP_WAYPOINT_MOVE_HINT", {"Button1_1": sel})

    def add(r):
        def put(lon, lat, name=None):
            q = {"lon": round(lon, 6), "lat": round(lat, 6)}
            if name:
                q["name"] = name
            pts.insert(r + 1, q)
            changed()

        def here():
            new.destroy()
            put(*app.car_position())

        def on_map():
            new.destroy()
            app.hmi_hide_screens_temporarily()
            map_gps(app, lambda e: (app.hmi_restore_screens(), put(e["lon"], e["lat"])), title=tx(908))
        new = FwPanel(app, "Menu_NAV_WP_WAYPOINT_NEW_MAIN", handlers={
            "Button_Normal_Mode_1": here, "Button_Demo_Mode_1": on_map})

    def rename(r):
        def ok(name):
            if any(q.get("name") == name for i, q in enumerate(pts) if i != r):
                popup(app, "Overlay_PO_NAV_WP_WAYPOINT_NAME_HINT")
                return
            pts[r]["name"] = name
            changed()
        text_speller(app, "Menu_NAV_WP_WAYPOINT_NAME", _wp_point_name(app, pts[r]), ok)

    def pick(r):
        if r >= len(pts):
            return
        if getattr(p, "last_event", None) != "ListButton":           # the row's Options button
            acts = [show, delete, move, add, rename]
            options_dropdown(app, "GUI_DropDown_Text23", [tx(903), tx(900), tx(901), tx(899), tx(902)],
                             lambda k: acts[k](r))
        else:
            show(r)
    p = FwPanel(app, "Menu_NAV_WP_TP_MAIN", handlers={"List_1": pick},
                texts={"LabelText_1": tx(855, t["name"])},
                lists={"List_1": {"templates": tpl, "rows": rows()}})
    return p


def wp_save_recording(app):
    """Stop recording: the tour's name (Menu_NAV_WP_TOUR_NAME speller)."""
    def ok(name):
        app.wp_stop_recording(name)
        refresh_all(app)
    n = len(app.hmi.wp_tours) + 1
    rec = getattr(app, "wp_recording", None) or {}
    return text_speller(app, "Menu_NAV_WP_TOUR_NAME", rec.get("base") or "TOUR %d" % n, ok)


def wp_load_list(app):
    """Menu_NAV_WP_LOAD_TOUR_LIST: the saved waypoint tours."""
    tours = app.hmi.wp_tours
    return single_list(app, "Menu_NAV_WP_LOAD_TOUR_LIST", None, [t["name"] for t in tours],
                       lambda r: wp_tour_detail(app, r))


def wp_tour_detail(app, k):
    """Menu_NAV_WP_LOAD_TOUR_DETAIL: a tour (its waypoints) with Next /
    Previous / Select (to the start choice)."""
    tours = app.hmi.wp_tours
    cur = [k]

    def texts():
        t = tours[cur[0]]
        pts = t["points"]
        name = lambda q: app.hmi_place_name(q["lon"], q["lat"]).split(" (")[0]
        return {"Text_1": "%s\n%d\n%s\n%s" % (t["name"], len(pts), name(pts[0]), name(pts[-1]))}

    def states():
        return {"Button_Prev_1": "normal" if cur[0] > 0 else "disabled",
                "Button_Next_1": "normal" if cur[0] < len(tours) - 1 else "disabled"}

    def step(d):
        cur[0] = max(0, min(len(tours) - 1, cur[0] + d))
        p.set_content(texts(), states())

    def select():
        app.wp_tour = tours[cur[0]]
        app.hmi_close_all()
        wp_start_tour(app)
    p = FwPanel(app, "Menu_NAV_WP_LOAD_TOUR_DETAIL", handlers={
        "Button_Prev_1": lambda: step(-1), "Button_Next_1": lambda: step(1), "Button_Select_1": select},
        texts=texts(), states=states())
    return p


def wp_start_tour(app):
    """Menu_NAV_WP_START_TOUR_MAIN "Start from which waypoint tour?": from
    the first, from the closest, turned around, or a chosen waypoint."""
    t = app.wp_tour
    if t is None:
        return None
    return FwPanel(app, "Menu_NAV_WP_START_TOUR_MAIN", handlers={
        "Button_22_1": lambda: app.wp_start_guidance(t, 0, 1),
        "Button_11_1": lambda: app.wp_start_guidance(t, app.wp_closest(t), 1),
        "Button_12_1": lambda: app.wp_start_guidance(t, len(t["points"]) - 1, -1),
        "Button_21_1": lambda: wp_select(app, t)},
        texts={"Text_1": "%s\n%d" % (t["name"], len(t["points"]))})


def wp_select(app, t):
    """Menu_NAV_WP_SEL_NEXT_WP: pick the next waypoint."""
    if t is None:
        return None
    rows = ["%d  %s" % (i + 1, app.hmi_place_name(q["lon"], q["lat"]).split(" (")[0])
            for i, q in enumerate(t["points"])]
    return single_list(app, "Menu_NAV_WP_SEL_NEXT_WP", None, rows,
                       lambda r: app.wp_start_guidance(t, r, getattr(app, "wp_step", 1)))


def _wp_tour_args(app, t):
    pts = t["points"]
    return (t["name"], _wp_point_name(app, pts[0]), _wp_point_name(app, pts[-1]), str(len(pts)))


def wp_memory(app):
    """Menu_NAV_WP_TOUR_MEM_MANAGE_MAIN "Waypoint tour memory": tours and
    waypoints in memory, Delete waypoint tours (all, after
    Overlay_PO_NAV_WP_TOUR_DEL_ALL_TOURS_CONFIRM), Edit waypoint tour(s)."""
    tx = app.hmi_fw.text
    tours = app.hmi.wp_tours

    def texts():
        return {"Text_1": tx(891, str(len(tours)), str(sum(len(t["points"]) for t in tours)))}

    def states():
        st = "normal" if tours and getattr(app, "wp_recording", None) is None else "disabled"
        return {"Button_2_1": st, "Button_1_1": st}

    def delete_all():
        def ok():
            tours.clear()
            app.wp_tour = None
            app.wp_guiding = False
            app.hmi.save()
            p.set_content(texts(), states())
        popup(app, "Overlay_PO_NAV_WP_TOUR_DEL_ALL_TOURS_CONFIRM", {"Button1_1": ok})
    p = FwPanel(app, "Menu_NAV_WP_TOUR_MEM_MANAGE_MAIN", handlers={
        "Button_2_1": delete_all, "Button_1_1": lambda: wp_modify_list(app, lambda: p.set_content(texts(), states()))},
        texts=texts(), states=states())
    p.refresh_state = lambda: p.set_content(texts(), states())
    return p


def wp_modify_list(app, on_change=None):
    """Menu_NAV_WP_TOUR_MODIFY_LIST "Waypoint tours": a row shows the tour's
    details (Menu_NAV_WP_TOUR_DETAIL); its Options: Tour details, Delete
    (Overlay_PO_NAV_WP_TOUR_DELETE_CONFIRM), Rename (Menu_NAV_WP_TOUR_NAME)."""
    tx = app.hmi_fw.text
    tours = app.hmi.wp_tours
    tpl = app.hmi_fw.templates("Menu_NAV_WP_TOUR_MODIFY_LIST")

    def changed():
        app.hmi.save()
        if lst.winfo_exists():
            lst.set_content(lists={"List_1": dict(lst.lists["List_1"], rows=[t["name"] for t in tours])})
        if on_change:
            on_change()

    def details(r):
        args = _wp_tour_args(app, tours[r])
        d = FwPanel(app, "Menu_NAV_WP_TOUR_DETAIL", texts={"Text_1": "%s\n%s\n%s\n%s" % args})
        d.handlers["Button_Select_1"] = d.destroy          # "Back"

    def delete(r):
        t = tours[r]

        def ok():
            tours.remove(t)
            if app.wp_tour is t:
                app.wp_tour = None
                app.wp_guiding = False
            changed()
        pop = popup(app, "Overlay_PO_NAV_WP_TOUR_DELETE_CONFIRM", {"Button1_1": ok})
        pop.set_content({"Text_1": tx(881 if app.wp_tour is t else 880, *_wp_tour_args(app, t))})

    def rename(r):
        t = tours[r]

        def ok(name):
            if any(x["name"] == name for x in tours if x is not t):
                popup(app, "Overlay_PO_NAV_WP_TOUR_NAME_HINT")
                return
            t["name"] = name
            tours.sort(key=lambda x: x["name"].upper())
            changed()
        text_speller(app, "Menu_NAV_WP_TOUR_NAME", t["name"], ok)

    def pick(r):
        if r >= len(tours):
            return
        if getattr(lst, "last_event", None) != "ListButton":         # Options
            acts = [details, delete, rename]
            options_dropdown(app, "GUI_DropDown_Text22", [tx(894), tx(892), tx(893)], lambda k: acts[k](r))
        else:
            details(r)
    lst = FwPanel(app, "Menu_NAV_WP_TOUR_MODIFY_LIST", handlers={"List_1": pick},
                  lists={"List_1": {"templates": tpl, "rows": [t["name"] for t in tours]}})
    return lst


# --------------------------------------------------------- blocked routes

def blocked_routes(app):
    """Menu_NAV_ROUTE_PERMANENT_MAIN "Manage blocked routes": add an excluded
    street section, delete one, delete temporary congestion."""
    def states():
        return {"Button_2_1": "normal" if app.hmi.permanent_blocks else "disabled",
                "Button_3_1": "normal" if app.blocks else "disabled",
                "Button_AADel_1": "normal" if app.hmi.avoided_areas else "disabled"}

    def clear_areas():
        app.hmi.avoided_areas[:] = []
        app.hmi.save()
        p.set_content(states=states())
        app.hmi_route_changed()
        app.hmi_map_option_changed()
    tree = _tree_with(app, "Menu_NAV_ROUTE_PERMANENT_MAIN", [
        _unreal_button(app, "Button_AA_1", AVOIDED_AREAS_TEXT, 10, 315, 780, 80),
        _unreal_button(app, "Button_AADel_1", AVOIDED_AREAS_DELETE_TEXT, 10, 395, 780, 80)])
    p = FwPanel(app, tree, handlers={
        "Button_AA_1": lambda: avoided_area(app), "Button_AADel_1": clear_areas,
        "Button_1_1": lambda: popup(app, "Overlay_PO_NAV_ROUTE_BLOCK_BEGIN_HINT", {
            "Button1_1": lambda: block_section_point(app, "Menu_NAV_ROUTE_BLOCK_BEGIN_MAP", None)}),
        "Button_2_1": lambda: permanent_block_list(app),
        "Button_3_1": lambda: block_list(app)}, states=states())
    p.refresh_state = lambda: p.set_content(states=states())
    return p


def _block_point_chosen(app, first, point):
    """The begin (first is None) or end of an excluded section was chosen:
    after the begin the end hint and the end map; after the end its name
    (Menu_NAV_ROUTE_PERMANENT_NAME_EDIT), then the section is added."""
    if first is None:
        popup(app, "Overlay_PO_NAV_ROUTE_BLOCK_END_HINT", {
            "Button1_1": lambda: block_section_point(app, "Menu_NAV_ROUTE_BLOCK_END_MAP", point)})
        return

    def named(name):
        if app.hmi_add_permanent_block(first, point, name):
            popup(app, "Overlay_PO_NAV_ROUTE_CHANGED_HINT")
        else:
            app._set_status("No road between those points.")
    text_speller(app, "Menu_NAV_ROUTE_PERMANENT_NAME_EDIT", "", named)


def block_section_point(app, screen, first):
    """Menu_NAV_ROUTE_BLOCK_BEGIN_MAP / _END_MAP: place the begin, then the
    end of the section under the map's centre (the Map/GPS graticule marks
    it), OK. Select (the list icon, with a route) picks it from the route's
    street list instead (Menu_NAV_ROUTE_BLOCK_BEGIN_LIST / _END_LIST)."""
    app.hmi_hide_screens_temporarily()

    def ok():
        point = app.hmi_view_center()
        ov.destroy()
        if first is None:
            app._block_begin_along = 0.0
        _block_point_chosen(app, first, point)

    def select():
        if getattr(app, "route", None) is None:
            return
        ov.destroy()
        block_route_list(app, first)
    ov = FwOverlay(app, screen, [(0, 0, 800, 75), (10, 75, 100, 160), (10, 315, 100, 160),
                                 (700, 75, 100, 80), (700, 315, 100, 160)],
                   handlers={"OK_Button_1": ok, "Select_Button_1": select,
                             "ZoomPlus_Button_1": lambda: app.on_knob_zoom(1),
                             "ZoomMinus_Button_1": lambda: app.on_knob_zoom(-1),
                             "RocketZoom_Button_1": app.hmi_overview,
                             "CenterPosition_Button_1": app.hmi_car_centre},
                   extra=lambda cw, ch: _crosshair(app, False))
    ov._on_destroy = [app.hmi_restore_screens]
    return ov


def route_roads(route):
    """The route's roads in order: [(name, along start m, along end m)],
    consecutive steps on the same road joined."""
    roads, along = [], 0.0
    for leg in route.legs:
        for st in leg.steps:
            name = st.name or "—"
            if roads and roads[-1][0] == name:
                roads[-1] = (name, roads[-1][1], along + st.length)
            else:
                roads.append((name, along, along + st.length))
            along += st.length
    return roads


def block_route_list(app, first):
    """Menu_NAV_ROUTE_BLOCK_BEGIN_LIST / _END_LIST: the route's streets; the
    begin of the chosen street starts the section, the end of the chosen
    street ends it (the end list starts at the begin's street)."""
    from rns510_route import format_distance
    route = app.route
    roads = route_roads(route)
    if first is not None:
        # only streets from the begin's onwards
        begin_along = getattr(app, "_block_begin_along", 0.0)
        roads = [r for r in roads if r[2] > begin_along]
    rows = ["%s  %s" % (format_distance(b - a), name) for name, a, b in roads]
    screen = "Menu_NAV_ROUTE_BLOCK_BEGIN_LIST" if first is None else "Menu_NAV_ROUTE_BLOCK_END_LIST"

    def pick(r):
        name, a, b = roads[r]
        lst.destroy()
        if first is None:
            app._block_begin_along = a
            _block_point_chosen(app, None, route.point_at(a + 1.0)[:2])
        else:
            _block_point_chosen(app, first, route.point_at(max(b - 1.0, 0.0))[:2])
    lst = single_list(app, screen, None, rows, pick)
    return lst


def permanent_block_list(app):
    """Menu_NAV_ROUTE_DEL_PERMANENT_CONGESTION_MAIN: the excluded sections; a
    row asks to delete it (Overlay_PO_NAV_ROUTE_DEL_PERMANENT_CONGESTION_CONFIRM)."""
    blocks = app.hmi.permanent_blocks

    def pick(r):
        def ok():
            app.hmi_remove_permanent_block(r)
            if lst.winfo_exists():
                lst.set_content(lists={"List_1": dict(lst.lists["List_1"], rows=[b["name"] for b in blocks])})
        pop = popup(app, "Overlay_PO_NAV_ROUTE_DEL_PERMANENT_CONGESTION_CONFIRM", {"Button1_1": ok})
        idx = app.hmi_fw.rule_text("Overlay_PO_NAV_ROUTE_DEL_PERMANENT_CONGESTION_CONFIRM", 1)
        pop.set_content({"Text_1": app.hmi_fw.text(idx, blocks[r]["name"]) if idx is not None else blocks[r]["name"]})
    lst = single_list(app, "Menu_NAV_ROUTE_DEL_PERMANENT_CONGESTION_MAIN", None, [b["name"] for b in blocks], pick)
    return lst


# ------------------------------------------------------ SD destinations

def sd_destinations(app):
    """SD destinations: Menu_NAV_SD_DEST_VCARDS_CHOOSER with the vCards of
    the SD-card folder (hmi.read_vcards(): those with a position, at most
    98, Overlay_PO_NAV_DEST_INPUT_VCARDS_HINT when there are more); a row
    becomes the destination. The switch button goes to the GPS pictures."""
    cards, more = hmi.read_vcards(app.sd_folder())
    if not cards:
        # the chooser's own "This list is empty."
        app._set_status("SD destinations: no vCards with a position in %s." % app.sd_folder())
    rows = ["%s  %s" % (c["name"], c["address"]) if c["address"] else c["name"] for c in cards]

    def switch():
        lst.destroy()
        picture_chooser(app)
    def pick(r):
        c = cards[lst.row_map[r]]
        app.hmi_go_to_destination(hmi.HmiState.entry(c["name"], c["lon"], c["lat"]))
    lst = single_list(app, "Menu_NAV_SD_DEST_VCARDS_CHOOSER", None, rows, pick,
                      extra_handlers={"Button_Switch_1": switch})
    tx = app.hmi_fw.text
    # Search -> Menu_NAV_SD_DEST_SEARCH_SEARCHSPELLER, then "All" (Menu_NAV_SD_DEST_VCARDS_LISTRules)
    list_search(app, lst, rows, "Menu_NAV_SD_DEST_SEARCH_SEARCHSPELLER", "Overlay_PO_NAV_SD_DEST_SEARCH_NOTFOUND",
                "Button_Search_1", tx(800), tx(798))
    if more:
        popup(app, "Overlay_PO_NAV_DEST_INPUT_VCARDS_HINT")
    return lst


# Destination memory size for the import's "Free memory" (the unit reports
# its own at runtime; this is the viewer's choice).
DEST_MEMORY_LIMIT = 250
# The import list marks a chosen vCard with this in front of its name.
IMPORT_MARK = "+ "


def sd_import(app):
    """Memory -> Import destinations: Overlay_PO_NAV_MEM_MANAGE_SD_IMPORT_HINT
    (free memory), then Menu_NAV_MEM_MANAGE_SD_IMPORT_CHOOSER with the SD
    folder's vCards: a row toggles it, Select all / Deselect all, OK imports
    them into the destination memory and shows the result
    (Menu_NAV_MEM_SD_IMPORT_MORE_SUCCESS)."""
    cards, more = hmi.read_vcards(app.sd_folder())
    free = max(0, DEST_MEMORY_LIMIT - len(app.hmi.memory))
    chosen = set()

    def rows():
        return [(IMPORT_MARK if k in chosen else "") + c["name"] for k, c in enumerate(cards)]

    def show():
        lst.set_content(lists={"List_1": dict(lst.lists["List_1"], rows=rows())})

    def toggle(r):
        chosen.symmetric_difference_update({r})
        show()

    def select_all(on):
        chosen.clear()
        if on:
            chosen.update(range(min(len(cards), free)))
        show()

    def ok():
        picked = [cards[k] for k in sorted(chosen)][:free]
        n0 = len(app.hmi.memory)
        for c in picked:
            app.hmi.add_to_memory(hmi.HmiState.entry(c["name"], c["lon"], c["lat"]))
        done = len(app.hmi.memory) - n0
        lst.destroy()
        names = "\n".join(c["name"] for c in picked)
        res = FwPanel(app, "Menu_NAV_MEM_SD_IMPORT_MORE_SUCCESS",
                      texts={"Text_2": app.hmi_fw.text(612, done, len(picked), names)})
        res.handlers["ButtonSave_1"] = res.destroy
        app.hmi_map_option_changed()

    def open_list():
        nonlocal lst
        lst = single_list(app, "Menu_NAV_MEM_MANAGE_SD_IMPORT_CHOOSER", None, rows(), toggle, extra_handlers={
            "SelectAll_1": lambda: select_all(True), "DeselectAll_1": lambda: select_all(False), "OK_1": ok})
        lst.set_content(states={"Button_Search_1": "disabled"})
        lst.chosen = chosen
    lst = None
    hint = popup(app, "Overlay_PO_NAV_MEM_MANAGE_SD_IMPORT_HINT", {"Button1_1": open_list})
    hint.set_content({"Text_1": app.hmi_fw.text(1136 if more else 1137, free)})
    return hint


def picture_chooser(app):
    """Menu_NAV_DEST_INPUT_PICTURE_CHOOSER "Select a picture:": the JPEG
    photos of the SD-card folder with a GPS position (hmi.read_gps_pictures);
    a row opens the picture; the switch button goes back to the vCards."""
    pics = hmi.read_gps_pictures(app.sd_folder())
    if not pics:
        app._set_status("SD destinations: no pictures with a GPS position in %s." % app.sd_folder())

    def switch():
        lst.destroy()
        sd_destinations(app)
    lst = single_list(app, "Menu_NAV_DEST_INPUT_PICTURE_CHOOSER", None, [e["name"] for e in pics],
                      lambda r: picture_view(app, pics, r), extra_handlers={"Button_Switch_1": switch})
    lst.set_content(states={"Button_Search_1": "disabled"})
    lst.pictures = pics
    return lst


def _with_area(app, screen, area, y=75):
    """`screen`'s tree with the screen area `area` (e.g. ScreenArea_NAV_DEST_
    INPUT_PICTURE_VIEW, 800x400) placed under its title row."""
    import copy
    t = copy.deepcopy(app.hmi_fw.screens[screen])
    a = copy.deepcopy(app.hmi_fw.screens[area])
    root_t, root_a = t["children"][0], a["children"][0]
    root_t["children"].insert(0, {"cls": "WPanel", "name": "Area_1", "Bounds": [0, y, 800, 400],
                                  "children": root_a.get("children", [])})
    return t


# Play: the slide show's time per picture (the viewer's choice).
PICTURE_SLIDE_MS = 3000


def picture_view(app, pics, k, info=False):
    """Menu_NAV_DEST_INPUT_PICTURE_VIEW (with ScreenArea_..._VIEW) or, with
    info, _PICTURE_INFO (with ScreenArea_..._INFO1): the picture or its data,
    "%1/%2" at the top right, Prev / Next, Play (a slide show), Info / View
    to switch, Start = the picture's position becomes the destination."""
    cur = [k]
    screen = "Menu_NAV_DEST_INPUT_PICTURE_INFO" if info else "Menu_NAV_DEST_INPUT_PICTURE_VIEW"
    area = "ScreenArea_NAV_DEST_INPUT_PICTURE_INFO1" if info else "ScreenArea_NAV_DEST_INPUT_PICTURE_VIEW"
    tree = _with_area(app, screen, area)
    cache = {}

    def picture(cw, ch):
        if info:
            return []
        e = pics[cur[0]]
        sx, sy = cw / 800.0, ch / 480.0
        bw, bh = int(600 * sx), int(400 * sy)
        key = (e["path"], bw, bh)
        if key not in cache:
            cache.clear()
            try:
                img = Image.open(e["path"])
                img.thumbnail((bw, bh), Image.LANCZOS)
                cache[key] = img.convert("RGBA")
            except Exception:
                cache[key] = None
        img = cache[key]
        if img is None:
            return []
        x = int((bw - img.width) / 2)
        y = int(75 * sy + (bh - img.height) / 2)
        return [(img, x, y, img.width, img.height)]

    def texts():
        e = pics[cur[0]]
        t = {"LabelText_1": e["name"], "LabelText_2": app.hmi_fw.text(428, cur[0] + 1, len(pics))}
        if info:
            data = "%s\n%s\n\n%s" % (e["name"], e.get("taken", ""), _object_text(app, e))
            t["Text_2"] = app.hmi_fw.text(429, data).strip()
        return t

    def states():
        return {"PrevBtn_1": "normal" if cur[0] > 0 else "disabled",
                "NextBtn_1": "normal" if cur[0] < len(pics) - 1 else "disabled"}

    def step(d):
        cur[0] = max(0, min(len(pics) - 1, cur[0] + d))
        p.set_content(texts(), states())

    def play():
        if getattr(p, "_slide", None):
            app.root.after_cancel(p._slide)
            p._slide = None
            return

        def tick():
            if not p.winfo_exists():
                return
            step(1 if cur[0] < len(pics) - 1 else -cur[0])
            p._slide = app.root.after(PICTURE_SLIDE_MS, tick)
        p._slide = app.root.after(PICTURE_SLIDE_MS, tick)

    def switch():
        p.destroy()
        picture_view(app, pics, cur[0], info=not info)

    def start():
        e = pics[cur[0]]
        app.hmi_go_to_destination(hmi.HmiState.entry(e["name"], e["lon"], e["lat"]))
    p = FwOverlay(app, tree, [(0, 0, 800, 480)], handlers={
        "PrevBtn_1": lambda: step(-1), "NextBtn_1": lambda: step(1), "Play_1": play,
        "Info_1": switch, "View_1": switch, "Start_1": start},
        texts=texts(), states=states(), opaque=True, extra=picture)
    p.current = cur
    return p


# ------------------------------------------- screens no menu on the unit opens
# The firmware holds these screens, but no button on the unit leads to them;
# the viewer reaches them with red "button not in firmware" buttons.

AVOIDED_AREAS_TEXT = "Avoided areas"
AVOIDED_AREAS_DELETE_TEXT = "Delete avoided areas"
# Avoided areas kept at once (the viewer's choice; the firmware's
# Overlay_PO_NAV_ROUTE_AVOIDED_AREA_MEM_FULL says when they are full).
AVOIDED_AREA_LIMIT = 5


def avoided_area(app, first=None):
    """Mark an avoided area (Menu_NAV_ROUTE_AVOIDED_AREA_TOPLEFT_MAP, then
    _BOTTOMRIGHT_MAP, each after its hint pop-up): two corners placed under
    the map's centre with the Map/GPS graticule. Routes then avoid roads in
    the rectangle (a segment with an end inside costs 25 times as much)."""
    if first is None and len(app.hmi.avoided_areas) >= AVOIDED_AREA_LIMIT:
        return popup(app, "Overlay_PO_NAV_ROUTE_AVOIDED_AREA_MEM_FULL")
    hint = "Overlay_PO_NAV_ROUTE_AVOIDED_AREA_TOPLEFT_HINT" if first is None else \
        "Overlay_PO_NAV_ROUTE_AVOIDED_AREA_BOTTOMRIGHT_HINT"
    screen = "Menu_NAV_ROUTE_AVOIDED_AREA_TOPLEFT_MAP" if first is None else \
        "Menu_NAV_ROUTE_AVOIDED_AREA_BOTTOMRIGHT_MAP"

    def show_map():
        app.hmi_hide_screens_temporarily()

        def ok():
            lon, lat = app.hmi_view_center()
            ov.destroy()
            if first is None:
                avoided_area(app, (lon, lat))
                return
            app.hmi.avoided_areas.append([round(min(first[0], lon), 6), round(min(first[1], lat), 6),
                                          round(max(first[0], lon), 6), round(max(first[1], lat), 6)])
            app.hmi.save()
            app.hmi_route_changed()
            app.hmi_map_option_changed()
            refresh_overlays(app)
            popup(app, "Overlay_PO_NAV_ROUTE_CHANGED_HINT")
        ov = FwOverlay(app, screen, [(0, 0, 800, 75), (10, 75, 100, 160), (10, 315, 100, 160),
                                     (700, 315, 100, 160)],
                       handlers={"OK_Button_1": ok,
                                 "ZoomPlus_Button_1": lambda: app.on_knob_zoom(1),
                                 "ZoomMinus_Button_1": lambda: app.on_knob_zoom(-1),
                                 "RocketZoom_Button_1": app.hmi_overview,
                                 "CenterPosition_Button_1": app.hmi_car_centre},
                       extra=lambda cw, ch: _crosshair(app, False))
        ov._on_destroy = [app.hmi_restore_screens]
        ov.first = first
    return popup(app, hint, {"Button1_1": show_map})


def offroad_image(app, cw0=768, ch0=395, note=True):
    """The off-road canvas (VWGUICanvasOffroad, OFR_OffRoad) the viewer draws
    itself: the firmware's compass for the car's heading, the heading,
    position and speed; `note` adds the red line saying so."""
    from PIL import ImageDraw
    fwh = app.hmi_fw
    k = ch0 / 395.0
    img = Image.new("RGBA", (cw0, ch0), (0, 0, 0, 0))
    heading = getattr(app, "car_heading", 0.0) or 0.0
    comp = pictogram_image(app, "Compass-%03d" % (int(round(heading / 22.5)) % 16 * 225 // 10),
                           variant="VWHU_25D")
    if comp is not None:
        comp = comp.copy()
        comp.thumbnail((int(cw0 * 0.47), int(300 * k)))
        img.alpha_composite(comp, (int(20 * k), max(0, (ch0 - comp.height) // 2 - int(20 * k))))
    d = ImageDraw.Draw(img)
    font = fwh.skin.font(1, 0) if hasattr(fwh.skin, "font") else None
    lon, lat = app.car_position() if app.center_lon is not None else (None, None)
    lines = ["%d°" % round(heading % 360)]
    if lon is not None:
        lines += [hmi.format_dms(lat, "N", "S"), hmi.format_dms(lon, "E", "W")]
    lines.append("%d km/h" % round(abs(getattr(app, "car_speed", 0.0) or 0.0)))
    y = int(60 * k)
    for ln in lines:
        d.text((int(cw0 * 0.55), y), ln, fill=(235, 235, 235, 255), font=font)
        y += int(56 * k)
    if note:
        d.text((int(20 * k), ch0 - int(44 * k)), "Content: the viewer's own (the unit draws it from the car)",
               fill=UNREAL_COLOR, font=font)
    return img


def offroad_info(app):
    """Menu_MAP_OFFROADCARINFO "Off-road vehicle information": the unit draws
    its canvas (VWGUICanvasOffroad, OFR_OffRoad) natively from the car; the
    viewer fills it with its own content, marked in red (offroad_image()).
    Updated every half second while open."""
    x0, y0, cw0, ch0 = 17, 75, 768, 395

    def canvas(cw, ch):
        sx, sy = cw / 800.0, ch / 480.0
        img = offroad_image(app, cw0, ch0)
        img = img.resize((max(1, int(cw0 * sx)), max(1, int(ch0 * sy))), Image.LANCZOS)
        return [(img, int(x0 * sx), int(y0 * sy), img.width, img.height)]
    p = FwOverlay(app, "Menu_MAP_OFFROADCARINFO", [(0, 0, 800, 480)], opaque=True, extra=canvas)

    def tick():
        if p.winfo_exists():
            p.refresh_extra()
            app.root.after(500, tick)
    app.root.after(500, tick)
    return p


# Own map: pictures for import (the viewer's choice of formats).
USER_MAP_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".gif")


def _user_map(app):
    return app.hmi.settings.setdefault("user_map", {})


def _user_map_dir(app):
    viewer = sys.modules[type(app).__module__]
    d = os.path.join(os.path.dirname(os.path.abspath(viewer.VIEWER_CONFIG_PATH)), "user_map")
    os.makedirs(d, exist_ok=True)
    return d


def own_map(app):
    """Menu_MAP_SETUP_USERMAP_MAIN "Own map": the active user map and its
    status (170), Activate, Import map, Calibrate, Export map."""
    fwh = app.hmi_fw
    um = _user_map(app)

    def status():
        if not um.get("path"):
            return fwh.text(207)
        return fwh.text(206) if um.get("p1") and um.get("p2") else fwh.text(207)

    def texts():
        name = um.get("name") or "—"
        size = um.get("size") or ""
        return {"Text_2": fwh.text(170, name, size, status())}

    def states():
        has = bool(um.get("path"))
        return {"ButtonActive_1": ("checked" if um.get("active") else "normal") if has else "disabled",
                "ButtonCalibrate_1": "normal" if has else "disabled",
                "ButtonExportMap_1": "normal" if has else "disabled"}

    def refresh():
        if p.winfo_exists():
            p.set_content(texts(), states())

    def activate():
        um["active"] = not um.get("active")
        app.hmi.save()
        refresh()
        app.hmi_map_option_changed()

    def import_():
        if um.get("path"):
            popup(app, "Overlay_PO_MAP_SETUP_USERMAP_SD_IMPORT_HINT",
                  {"Button1_1": lambda: user_map_import(app, refresh)})
        else:
            user_map_import(app, refresh)

    def export():
        import shutil
        name = um.get("name") or "user map"
        try:
            dst = os.path.join(app.sd_folder(), os.path.basename(um["path"]))
            if os.path.abspath(dst) != os.path.abspath(um["path"]):
                shutil.copyfile(um["path"], dst)
            with open(os.path.splitext(dst)[0] + ".calib.json", "w", encoding="utf-8") as f:
                import json
                json.dump({k: um.get(k) for k in ("name", "p1", "p2")}, f, indent=1)
            pu = popup(app, "Overlay_PO_MAP_SETUP_USERMAP_SD_EXPORT_COMPLETE")
            pu.set_content({"Text_1": fwh.text(994, name)})
        except OSError as e:
            pu = popup(app, "Overlay_PO_MAP_SETUP_USERMAP_SD_EXPORT_FAILED")
            pu.set_content({"Text_1": fwh.text(996, name, e.strerror or str(e))})
    p = FwPanel(app, "Menu_MAP_SETUP_USERMAP_MAIN", handlers={
        "ButtonActive_1": activate, "ButtonImportMap_1": import_,
        "ButtonCalibrate_1": lambda: user_map_calibrate(app, refresh), "ButtonExportMap_1": export},
        texts=texts(), states=states())
    p.refresh_state = refresh
    return p


def user_map_import(app, on_done):
    """Menu_MAP_SETUP_USERMAP_SD_IMPORT_SEL "Select own map for import": the
    SD folder's pictures; the chosen one is copied in, uncalibrated."""
    import shutil
    folder = app.sd_folder()
    try:
        files = sorted(f for f in os.listdir(folder) if f.lower().endswith(USER_MAP_EXTS))
    except OSError:
        files = []

    def pick(r):
        name = files[r]
        lst.destroy()
        um = _user_map(app)
        try:
            dst = os.path.join(_user_map_dir(app), name)
            shutil.copyfile(os.path.join(folder, name), dst)
            with Image.open(dst) as im:
                size = "%d x %d" % im.size
        except (OSError, ValueError) as e:
            pu = popup(app, "Overlay_PO_MAP_SETUP_USERMAP_SD_IMPORT_FAILED")
            pu.set_content({"Text_1": app.hmi_fw.text(1002, name, getattr(e, "strerror", None) or str(e))})
            return
        um.clear()
        um.update(name=os.path.splitext(name)[0], path=dst, size=size, active=False, p1=None, p2=None)
        app.hmi.save()
        app.hmi_map_option_changed()
        pu = popup(app, "Overlay_PO_MAP_SETUP_USERMAP_SD_IMPORT_COMPLETE", {"Button1_1": on_done})
        pu.set_content({"Text_1": app.hmi_fw.text(1000, um["name"])})
        on_done()
    lst = single_list(app, "Menu_MAP_SETUP_USERMAP_SD_IMPORT_SEL", None, files, pick)
    return lst


def user_map_calibrate(app, on_done):
    """Menu_MAP_SETUP_USERMAP_CALIBRATE_MAIN: Calibration point 1 / 2, each
    "Calibrated" or "Not calibrated"; a point opens the hint, then its
    position on the picture, then its coordinates. Confirm closes."""
    fwh = app.hmi_fw
    um = _user_map(app)

    def texts():
        return {"Text_2": fwh.text(206 if um.get("p1") else 207),
                "Text_3": fwh.text(206 if um.get("p2") else 207)}

    def refresh():
        if p.winfo_exists():
            p.set_content(texts())
        on_done()
        app.hmi_map_option_changed()

    def point(key, label_idx):
        popup(app, "Overlay_PO_MAP_SETUP_USERMAP_CALIBRATE_HINT",
              {"Button1_1": lambda: user_map_select_point(app, key, fwh.text(label_idx), refresh)})

    def accept():
        p.destroy()
        on_done()
    p = FwPanel(app, "Menu_MAP_SETUP_USERMAP_CALIBRATE_MAIN", handlers={
        "ButtonCalibrate1_1": lambda: point("p1", 181), "ButtonCalibrate2_1": lambda: point("p2", 182),
        "ButtonAccept_1": accept}, texts=texts())
    return p


def user_map_select_point(app, key, label, on_done):
    """Menu_MAP_SETUP_USERMAP_CALIBRATE_SELECT_POINT "Move the cursor to <%1>.":
    the picture fills the screen (zoom +/- around the cursor); a tap puts the
    cursor there; OK goes on to the point's coordinates."""
    um = _user_map(app)
    try:
        pic = Image.open(um["path"]).convert("RGBA")
    except (OSError, KeyError):
        return None
    old = um.get(key) or {}
    state = {"zoom": 1.0, "px": old.get("px", pic.width / 2.0), "py": old.get("py", pic.height / 2.0)}
    cache = {}

    def fit():
        """Picture pixel -> 800x480 screen: scale and top-left, the cursor
        point kept at the same place when zooming."""
        base = min(800.0 / pic.width, 405.0 / pic.height)
        k = base * state["zoom"]
        cx, cy = 400.0, 75 + 202.0
        if state["zoom"] == 1.0:
            ox, oy = (800 - pic.width * k) / 2.0, 75 + (405 - pic.height * k) / 2.0
        else:
            ox, oy = cx - state["px"] * k, cy - state["py"] * k
        return k, ox, oy

    def layer(cw, ch):
        sx, sy = cw / 800.0, ch / 480.0
        k, ox, oy = fit()
        w, h = max(1, int(pic.width * k * sx)), max(1, int(pic.height * k * sy))
        if cache.get("size") != (w, h):
            cache["size"], cache["img"] = (w, h), pic.resize((w, h), Image.LANCZOS)
        out = [(cache["img"], int(ox * sx), int(oy * sy), w, h)]
        cross = _crosshair_image(app, cw, ch)
        if cross is not None:
            cx, cy = (ox + state["px"] * k) * sx, (oy + state["py"] * k) * sy
            out.append((cross, int(cx - cross.width / 2), int(cy - cross.height / 2), cross.width, cross.height))
        return out

    def tap(x, y):
        k, ox, oy = fit()
        state["px"] = max(0.0, min(pic.width, (x - ox) / k))
        state["py"] = max(0.0, min(pic.height, (y - oy) / k))
        p.refresh_extra()

    def zoom(f):
        state["zoom"] = max(1.0, min(8.0, state["zoom"] * f))
        p.refresh_extra()

    def ok():
        p.destroy()
        user_map_gps_data(app, key, label, state["px"], state["py"], on_done)
    p = FwOverlay(app, "Menu_MAP_SETUP_USERMAP_CALIBRATE_SELECT_POINT", [(0, 0, 800, 480)], handlers={
        "OK_Button_1": ok, "ZoomPlus_Button_1": lambda: zoom(2.0), "ZoomMinus_Button_1": lambda: zoom(0.5)},
        texts={"LabelText_1": app.hmi_fw.text(185, label)}, opaque=True, extra=layer)
    p.on_background_tap = tap
    p.cursor = state
    return p


def _crosshair_image(app, cw, ch):
    node = hfw.find_node(app.hmi_fw.screens[MAP_GPS_SCREEN], "Map_1") or {}
    img = app.hmi_fw.skin.image(node.get("GraticuleAppearanceUp", 11007))
    if img is None:
        return None
    sx, sy = cw / 800.0, ch / 480.0
    return img.convert("RGBA").resize((max(1, int(img.width * sx)), max(1, int(img.height * sy))), Image.LANCZOS)


def user_map_gps_data(app, key, label, px, py, on_done):
    """Menu_MAP_SETUP_USERMAP_CALIBRATE_GPS_DATA "Enter coordinates of <%1>":
    Latitude / Longitude (the _CALIBRATE_LAT / _LON spellers), Use current
    position, OK stores the point (picture pixel -> lon / lat)."""
    um = _user_map(app)
    old = um.get(key) or {}
    lon0, lat0 = app.hmi_view_center() if app.center_lon is not None else (0.0, 0.0)
    val = {"lat": old.get("lat", lat0), "lon": old.get("lon", lon0)}

    def texts():
        return {"LabelText_1": app.hmi_fw.text(183, label),
                "Text_2": hmi.format_dms(val["lat"], "N", "S"), "Text_1": hmi.format_dms(val["lon"], "E", "W")}

    def spell(which):
        def set_(v):
            val[which] = v
            p.set_content(texts())
        gps_speller(app, which, val[which], set_,
                    screen="Menu_MAP_SETUP_USERMAP_CALIBRATE_LAT" if which == "lat" else
                    "Menu_MAP_SETUP_USERMAP_CALIBRATE_LON")

    def here():
        if app.center_lon is not None:
            val["lon"], val["lat"] = app.car_position()
            p.set_content(texts())

    def ok():
        um[key] = {"px": round(px, 2), "py": round(py, 2), "lon": round(val["lon"], 6), "lat": round(val["lat"], 6)}
        app.hmi.save()
        p.destroy()
        on_done()
    p = FwPanel(app, "Menu_MAP_SETUP_USERMAP_CALIBRATE_GPS_DATA", handlers={
        "ButtonLatitude_1": lambda: spell("lat"), "ButtonLongitude_1": lambda: spell("lon"),
        "ButtonPosition_1": here, "ButtonOK_1": ok}, texts=texts())
    p.values = val
    return p


# ------------------------------------------------- map bar Extras, lane guidance

def lane_guidance_on(app):
    """Nav_Guidance_LaneGuidanceState: on by default (VisualLaneGuidanceHandler
    LANE_GUIDANCE_STATE_DEFAULT_VALUE = 1), kept across restarts."""
    return bool(app.hmi.settings.get("lane_guidance", True))


def lane_guidance_shown(app):
    """When the lane plate may show (VisualLaneGuidanceHandler.
    updateLanePlateInfo): lane guidance on, guidance running and on the route
    (GUIDANCE_STATUS_ON_ROUTE). The firmware also waits for the manoeuvre's
    announcement window; the viewer uses guidance_info()'s distance instead."""
    if not lane_guidance_on(app) or not app.hmi.guidance or getattr(app, "route", None) is None:
        return False
    return getattr(app, "_route_off_since", None) is None


def set_lane_guidance(app, on):
    app.hmi.settings["lane_guidance"] = bool(on)
    app.hmi.save()
    for w in app.hmi_widgets:
        bar = getattr(w, "map_bar", None)
        if bar is not None:
            bar._lanes_shown = None
            bar._update_lanes()


def lane_guidance_off_popup(app):
    """Overlay_PO_MAP_PU_LANEGUIDANCE "Switch off lane guidance?": Switch off /
    Cancel."""
    return popup(app, "Overlay_PO_MAP_PU_LANEGUIDANCE", {"Button1_1": lambda: set_lane_guidance(app, False)})


def map_extras(app):
    """The map bar's Extras button (ControlBar_FktButton): GUI_PushUp_Dynamic_Map,
    rows of the firmware's list items: Day/night | Switch off display, Change
    position (greyed: its function isn't known), Split-screen | Lane guidance
    (check boxes), Destination view | POI selection. A tap outside closes it."""
    for w in list(app.hmi_widgets):
        if getattr(w, "is_pushup", False):
            w.destroy()
            return None
    fwh = app.hmi_fw
    screen = "GUI_PushUp_Dynamic_Map"
    tpls = fwh.templates(screen, "PushUpList_9")
    tx = fwh.text
    rows = [(tx(174), tx(140)), (tx(177),), (tx(172), tx(173)), (tx(176), tx(175))]
    st = app.hmi.settings

    def button_states():
        has_dest = app.hmi.destination is not None
        return {1: {"Element1_32": "disabled"},
                2: {"Element1_31": "checked" if st.get("split_screen") else "normal",
                    "Element2_2": "checked" if lane_guidance_on(app) else "normal"},
                3: {"Element1_30": "normal" if has_dest else "disabled"}}

    def refresh():
        if p.winfo_exists():
            p.set_content(lists={"PushUpList_9": dict(p.lists["PushUpList_9"], button_states=button_states())})

    def day_night():
        p.destroy()
        cur = app.palette_var.get()
        st["day_night"] = "Night" if cur == "Day" else "Day"
        app.hmi.save()
        app.hmi_apply_day_night()

    def pick(r):
        ev = getattr(p, "last_event", None)
        if ev == "MAP_ControlBar_XTRA_DN":
            day_night()
        elif ev == "Dark_Button":
            p.destroy()
            app.hmi_display_off()
        elif ev == "MAP_ControlBar_XTRA_Splitscreen":
            st["split_screen"] = not st.get("split_screen")
            app.hmi.save()
            app.hmi_split_screen_changed()
            refresh()
        elif ev == "MAP_ControlBar_XTRA_Lane_Guidance":
            set_lane_guidance(app, not lane_guidance_on(app))
            refresh()
        elif ev == "MAP_ControlBar_XTRA_Destination_View":
            p.destroy()
            d = app.hmi.destination
            if d:
                app.hmi_show_on_map(d["lon"], d["lat"])
        elif ev == "MAP_ControlBar_XTRA_POI":
            p.destroy()
            poi_select(app)
    p = FwOverlay(app, screen, [(0, 0, 800, 480)], handlers={"PushUpList_9": pick},
                  lists={"PushUpList_9": {"templates": tpls, "rows": rows, "button_states": button_states()}})
    p.is_pushup = True
    p.on_background_tap = lambda x, y: p.destroy()
    return p
