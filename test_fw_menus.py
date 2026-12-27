"""
test_fw_menus.py -- tests for the firmware-drawn menus (rns510_fwmenus.py)
on the real map.

Run with:
    py test_fw_menus.py

Needs a firmware image (rns510_fwmenus.DEFAULT_FIRMWARE) and the reference
disc at BASE/Archives/CD_8555.ISO; skipped (exit 0) when either is
missing. test_map_viewer.py covers the map drawing and the map data.

The window is on screen so every step can be watched, and may be
minimised: the checks read the viewer's state and the images it hands to
OpenGL, never the screen. The window title names the check running.
"""
import math
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "research"))

import rns510_map_viewer as viewer  # noqa: E402

fwm = viewer.fwm
hmi = viewer.hmi
ISO_PATH = os.path.join(HERE, "BASE", "Archives", "CD_8555.ISO")
SOFIA = (23.3219, 42.6977)
T0 = time.time()


def log(msg):
    print("[%5.1fs] %s" % (time.time() - T0, msg), flush=True)


class Ev:
    def __init__(self, x, y):
        self.x, self.y = x, y


def clear_window(root):
    """Empty a window another viewer was built in: cancel its timers, drop
    its key bindings and menu bar, destroy its widgets."""
    for job in root.tk.splitlist(root.tk.call("after", "info")):
        try:
            root.after_cancel(job)
        except Exception:
            pass
    for seq in root.bind_all():
        root.unbind_all(seq)
    root.config(menu="")
    for child in list(root.children.values()):
        child.destroy()
    root.update()


class Harness:
    def __init__(self, root=None):
        import tkinter as tk
        viewer.VIEWER_CONFIG_PATH = os.path.join(tempfile.mkdtemp(), "cfg.json")
        if root is None:
            root = tk.Tk()
        else:
            clear_window(root)
        self.root = root
        self.root.attributes("-alpha", 1.0)    # on screen to be watched;
        # minimising it is fine, nothing here reads the screen
        self.app = viewer.App(self.root)
        # the cluster above the checkboxes stays on, as in normal use
        self.app.cluster_var.set(True)
        self.app.speak_enabled = False         # announcements as text only
        self.root.geometry("1500x950+10+10")
        end = time.time() + 90
        while self.app.hmi_fw is None and self.app.hmi_fw_error is None and time.time() < end:
            self.root.update()
            time.sleep(0.05)
        assert self.app.hmi_fw is not None, "firmware menus did not load: %r" % self.app.hmi_fw_error
        self.settle(40)

    def settle(self, n=15):
        app = self.app
        end = time.time() + 60
        while app._redraw_state is not None and time.time() < end:
            self.root.update()
        for _ in range(n):
            self.root.update()
            time.sleep(0.02)

    def load_map(self, span_m=1000, data=None):
        """Load the disc, or finish loading `data` another suite opened."""
        app = self.app
        if data is None:
            data = viewer.MapData(ISO_PATH)
            data.load()
        data.set_trim_oscillation(False)       # the viewer's own default
        if not data.mp0_ready:
            data.load_heavy_layer()
        if not data.poi_ready:
            data.load_poi_data()
        app.data = data
        lon, lat = SOFIA
        w, h = app.canvas.winfo_width(), app.canvas.winfo_height()
        app.center_lon, app.center_lat = lon, lat
        app.scale = viewer.scale_for_zoom_span_m(span_m * viewer.SCREEN_HEIGHT_M, w, h)
        app.pan_x, app.pan_y = app.home_pan()
        half = span_m * viewer.SCREEN_HEIGHT_M / 111320.0 * 1.5
        a = data.ensure_area_loaded(lon - half * 1.6, lon + half * 1.6, lat - half, lat + half, app.scale,
                                    allowed_layers=app._get_allowed_layers(), want_adjacency=False)
        app.features = a["features"]
        app._redraw()
        self.settle()
        self.settle()

    # 800x480 unit-screen coordinates of a canvas point / of (lon, lat)
    def unit_xy(self, lon, lat):
        app = self.app
        x, y = app._to_canvas_nopan(lon, lat)
        w, h = app.canvas.winfo_width(), app.canvas.winfo_height()
        return (x + app.pan_x) * 800.0 / w, (y + app.pan_y) * 480.0 / h

    def canvas_xy(self, ux, uy):
        w, h = self.app.canvas.winfo_width(), self.app.canvas.winfo_height()
        return ux * w / 800.0, uy * h / 480.0

    def tap(self, cx, cy, wait=True):
        self.app._on_drag_start(Ev(cx, cy))
        self.app._on_drag_end(Ev(cx, cy))
        self.settle(5)
        if wait:
            self.wait_search()

    def wait_search(self):
        """Let the map-touch "Collecting information" pop-up finish."""
        end = time.time() + 5
        while "Overlay_PO_MAP_CLICKED_WAIT" in self.screens() and time.time() < end:
            self.settle(3)

    def top(self):
        w = self.app.hmi_widgets[-1]
        return getattr(w, "fw_panel", None) or w

    def press(self, panel, name):
        """Click the middle of a firmware widget by name."""
        spots = [(x + w / 2.0, y + h / 2.0) for (n, _ev, x, y, w, h, st) in panel.hotspots if n == name]
        assert spots, "no hotspot %r on %s" % (name, panel.screen)
        panel.dispatch(*spots[0])
        self.settle(5)

    def screens(self):
        return [str(getattr(w, "screen", "")) for w in self.app.hmi_widgets if w.winfo_ismapped()]


def near(a, b, tol=0.6):
    return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol


def check_layout(t):
    app = t.app
    sw, sh = app.screen_frame.winfo_width(), app.screen_frame.winfo_height()
    cw, ch = app.canvas.winfo_width(), app.canvas.winfo_height()
    assert cw >= sw - 10 and ch >= sh - 10, "canvas %dx%d must fill the screen %dx%d" % (cw, ch, sw, sh)
    assert not app.status_bar.winfo_manager(), "the status strip is hidden when the firmware is there"
    log("layout: canvas %dx%d fills the screen opening, status strip hidden -- OK" % (cw, ch))


def check_centre_point(t):
    app = t.app
    # Menu_MAP_MAINRules: y 240 north up, 330 heading up
    assert fwm.centre_point(app, fwm.MAP_SCREEN) == (400, 240)
    assert fwm.centre_point(app, fwm.MAP_GPS_SCREEN) == (400, 265)
    app.hmi_car_centre()
    t.settle()
    pos = t.unit_xy(app.center_lon, app.center_lat)
    assert near(pos, (400, 240)), "current position at %r, expected the CenterPoint (400, 240)" % (pos,)
    app.on_knob_zoom(1)
    t.settle()
    assert near(t.unit_xy(app.center_lon, app.center_lat), (400, 240)), "knob zoom must keep the position"
    app.on_knob_zoom(-1)
    t.settle()
    vc = app.hmi_view_center()
    assert abs(vc[0] - app.center_lon) < 1e-9 and abs(vc[1] - app.center_lat) < 1e-9
    log("centre point: position at (400, 240) after car centre and zoom; view centre = position -- OK")


def check_map_bar(t):
    app = t.app
    end = time.time() + 5
    while not fwm.map_bar_open(app) and time.time() < end:
        t.settle(5)
    assert fwm.map_bar_open(app), "the firmware map bar opens with the map"
    def car_centre_shown():
        t.settle(30)   # the bar checks every 300 ms
        return any(getattr(w, "regions", None) == [(700, 85, 100, 80)] for w in app.hmi_widgets)
    app._on_drag_start(Ev(300, 200))
    app._on_drag_move(Ev(340, 230))
    app._on_drag_end(Ev(340, 230))
    assert car_centre_shown(), "car-centre button shows once the map is moved"
    app.hmi_car_centre()
    assert not car_centre_shown(), "car-centre button hides on the centre point"
    assert near(t.unit_xy(app.center_lon, app.center_lat), (400, 240))
    log("map bar: open with the map; car-centre button only while moved -- OK")


def check_map_tap(t):
    app = t.app
    app.hmi.memory = []
    dest = hmi.HmiState.entry("TEST DEST", SOFIA[0] + 0.002, SOFIA[1] - 0.001)
    app.hmi.set_destination(dest)
    app._redraw()
    t.settle()
    W, H = app.canvas.winfo_width(), app.canvas.winfo_height()

    # empty spot -> the "no objects" pop-up; its OK closes it
    empty = next((x, y) for y in range(int(H * 0.25), int(H * 0.7), 9) for x in range(int(W * 0.1), int(W * 0.6), 9)
                 if not app.hmi_map_objects(x, y))
    t.tap(*empty)
    assert t.screens()[-1] == "Overlay_PO_MAP_CLICKED_NO_OBJECTS", t.screens()
    t.press(app.hmi_widgets[-1], "Button1_1")
    assert "Overlay_PO_MAP_CLICKED_NO_OBJECTS" not in t.screens()

    # the destination flag -> Destination screen
    k = app._icon_scale
    dx, dy = app._to_canvas_nopan(dest["lon"], dest["lat"])
    t.tap(dx + app.pan_x, dy + app.pan_y - 15 * k)
    assert t.screens()[-1] == "Menu_MAP_OBJECT_OPTIONS_DESTINATION", t.screens()
    assert "TEST DEST" in t.top().texts["Text_2"]
    app.hmi_close_all()
    t.settle()

    # a POI on its own -> POI options; Save stores it
    single = None
    for p in app._rendered_pois:
        e = app.data.poi_icons.get(p["partition_id"]) or {}
        up = (e["hotspot_y"] - e["h"] / 2.0) * k if e else 0.0
        px, py = app._to_canvas_nopan(p["lon"], p["lat"])
        px, py = px + app.pan_x, py + app.pan_y - up
        if 60 < px < W - 60 and 60 < py < H - 90 and len(app.hmi_map_objects(px, py)) == 1:
            single = (px, py, p)
            break
    assert single, "no lone POI icon on screen to tap"
    t.tap(single[0], single[1])
    # guidance to one destination: the _SINGLE screen (Stopover / As dest.)
    assert t.screens()[-1] == "Menu_MAP_OBJECT_OPTIONS_POI_SINGLE", t.screens()
    assert t.top().texts["LabelText_1"] not in ("POI", None, ""), t.top().texts
    t.press(t.top(), "ButtonSave_1")
    # entries keep 6 decimals (HmiState.entry)
    assert len(app.hmi.memory) == 1 and abs(app.hmi.memory[0]["lon"] - single[2]["lon"]) < 1e-6, app.hmi.memory
    app.hmi_close_all()
    t.settle()

    # the same spot now holds the saved destination and the POI -> list
    app._redraw()
    t.settle()
    t.tap(single[0], single[1])
    assert t.screens()[-1] == "Menu_MAP_SEL_OBJECT", t.screens()
    rows = t.top().lists["List_1"]["rows"]
    assert len(rows) == 2, rows
    t.top().handlers["List_1"](0)
    t.settle(5)
    assert t.screens()[-1] == "Menu_MAP_OBJECT_OPTIONS_FAV_SINGLE", t.screens()
    app.hmi_close_all()
    t.settle()

    # a drag opens nothing
    app._on_drag_start(Ev(300, 300))
    app._on_drag_move(Ev(360, 330))
    app._on_drag_end(Ev(360, 330))
    t.settle(5)
    assert not any(s.startswith(("Menu_MAP_OBJECT", "Menu_MAP_SEL", "Overlay_PO_MAP")) for s in t.screens())
    app.hmi.memory = []
    app.hmi.destination = None
    app.hmi_car_centre()
    t.settle()
    log("map tap: none -> pop-up, flag -> Destination, POI -> options + Save, two -> Select object, "
        "drag -> nothing -- OK")


def check_poi_points(t):
    """Link / entry points (partitions without a category) are named after
    the POI they belong to (Poi_Relation)."""
    import numpy as np
    app = t.app
    c = app.data.poi_cache
    labels = {pid: m.get("point_label") for pid, m in c["partitions"].items() if m.get("category_name") is None}
    assert "Entry Point" in labels.values() and "Link Point" in labels.values(), labels
    entry_pid = next(pid for pid, l in labels.items() if l == "Entry Point")
    k = int(np.flatnonzero(c["partition_id"] == entry_pid)[0])
    poi = {"poi_id": int(c["poi_id"][k]), "partition_id": entry_pid, "name": c["name"][k],
           "lon": float(c["lon"][k]), "lat": float(c["lat"][k]), "category_name": None}
    shown = app._poi_display(poi)
    j = viewer.poidb.poi_parent_index(c, poi["poi_id"])
    assert j is not None and shown["name"] == (c["name"][j] or shown["name"]), (shown, j)
    assert shown["category_name"].startswith("Entry Point"), shown
    log("POI points: Link Point / Entry Point labels read; an entry point shows %r (%s) -- OK"
        % (shown["name"], shown["category_name"]))


def check_poi_steady(t):
    """While the map follows the car it is rebuilt around each new position;
    the POI icons away from the screen edge must stay the same (the
    declutter grid is fixed to the map, not to the screen)."""
    app = t.app
    app.hmi_close_all()
    app.hmi_car_centre()
    # the default 1:50,000 step, whatever zoom the checks before left
    levels = viewer.ZOOM_LEVELS_M
    app.set_zoom_step(min(range(len(levels)), key=lambda k: abs(levels[k] - viewer.DEFAULT_ZOOM_SPAN_M)))
    t.settle()
    app.show_pois_var.set(True)
    app.hmi.settings.pop("poi_categories", None)
    app._redraw()
    t.settle()
    w, h = app.canvas.winfo_width(), app.canvas.winfo_height()

    def shown():
        return {p["poi_id"]: (p["lon"], p["lat"]) for p in app._rendered_pois}

    def inside(lon, lat, margin):
        x, y = app._to_canvas_nopan(lon, lat)
        return margin <= x <= w - margin and margin <= y <= h - margin
    before = {i: ll for i, ll in shown().items() if inside(*ll, 120)}
    assert len(before) >= 10, "expected POI icons near Sofia's centre, got %d" % len(before)
    lon0, lat0 = app.center_lon, app.center_lat
    k = math.cos(math.radians(lat0)) * app.scale
    lost = []
    for dx, dy in ((17, 0), (0, 23), (-31, 11)):          # the car moved some pixels
        app.center_lon, app.center_lat = lon0 + dx / k, lat0 - dy / app.scale
        app._redraw()
        t.settle()
        now = shown()
        # every icon still well inside the screen must still be there
        lost.append(sum(1 for i, ll in before.items() if inside(*ll, 160) and i not in now))
    app.center_lon, app.center_lat = lon0, lat0
    app._redraw()
    t.settle()
    assert max(lost) == 0, (lost, len(before))
    log("POI icons steady while the map moves: %d icons inside the screen, none lost after moves of "
        "17 / 23 / 33 px -- OK" % len(before))


def check_threshold_and_tmc(t):
    app = t.app
    app.hmi_close_all()
    app.hmi_car_centre()
    t.settle()
    W, H = app.canvas.winfo_width(), app.canvas.winfo_height()
    assert fwm.drag_threshold(app, fwm.MAP_SCREEN) == 10
    thr_px = 10 * W / 800.0
    empty = next((x, y) for y in range(int(H * 0.25), int(H * 0.7), 9) for x in range(int(W * 0.1), int(W * 0.6), 9)
                 if not app.hmi_map_objects(x, y) and not app.hmi_map_objects(x + thr_px - 2, y))
    pan0 = (app.pan_x, app.pan_y)
    # moving less than the threshold: the map stays and it is a tap
    app._on_drag_start(Ev(*empty))
    app._on_drag_move(Ev(empty[0] + thr_px - 2, empty[1]))
    assert (app.pan_x, app.pan_y) == pan0, "the map must not move inside DragDetectionThreshold"
    app._on_drag_end(Ev(empty[0] + thr_px - 2, empty[1]))
    t.settle(5)
    t.wait_search()
    assert t.screens()[-1] == "Overlay_PO_MAP_CLICKED_NO_OBJECTS", t.screens()
    app.hmi_widgets[-1].destroy()
    # past it: a drag, no tap
    app._on_drag_start(Ev(*empty))
    app._on_drag_move(Ev(empty[0] + thr_px + 5, empty[1]))
    assert app.pan_x != pan0[0], "the map moves once past the threshold"
    app._on_drag_end(Ev(empty[0] + thr_px + 5, empty[1]))
    t.settle(5)
    assert not any(s.startswith("Overlay_PO_MAP") for s in t.screens())
    app.hmi_car_centre()
    t.settle()

    # a traffic message's TMC location -> the traffic-event screen
    lon, lat = SOFIA
    line = [(lon + 0.0012, lat + 0.0012), (lon + 0.0018, lat + 0.0012)]
    saved_events = app.traffic_events
    app.traffic_events = [{"cat": viewer.TRAFFIC_EVENTS[0][0], "text": "TEST EVENT", "code": 801, "number": 9999,
                           "lines": [line], "lon": line[0][0], "lat": line[0][1], "keys": set(),
                           "points": list(line), "on_route": False, "length": 50.0}]
    app.show_traffic_var.set(True)
    app._redraw()
    t.settle()
    x, y = app._to_canvas_nopan(lon + 0.0012, lat + 0.0012)
    t.tap(x + app.pan_x, y + app.pan_y - 15 * app._icon_scale)
    assert t.screens()[-1] == "Menu_MAP_OBJECT_OPTIONS_TRAFFICEVENT_TMC", t.screens()
    assert "801 9999" in t.top().texts["Text_Area_1"]
    app.hmi_close_all()
    app.traffic_events = saved_events
    app._redraw()
    t.settle()
    log("drag threshold: under 10 px is a tap and the map stays, past it a drag; TMC location -> "
        "traffic-event screen -- OK")


def check_map_gps(t):
    app = t.app
    app._map_bar_hidden = True
    app.hmi_close_all()
    t.settle()
    before = app.hmi_view_center()
    got = []
    ov = fwm.map_gps(app, got.append)
    t.settle()
    assert near(app.map_focus_px(), t.canvas_xy(400, 265), 0.01)
    after = app.hmi_view_center()
    assert abs(after[0] - before[0]) < 1e-9 and abs(after[1] - before[1]) < 1e-9, \
        "Map/GPS keeps the place under its own centre point"
    items = app.canvas._screen_overlays[id(ov)]
    img, x, y, w, h = items[-1]
    cx, cy = t.canvas_xy(400, 265)
    assert abs(x + w / 2.0 - cx) <= 1 and abs(y + h / 2.0 - cy) <= 1, "graticule centred on (400, 265)"
    gw, gh = t.canvas_xy(245, 270)
    assert abs(w - gw) <= 1 and abs(h - gh) <= 1, "graticule is the firmware's 245x270 image, scaled"
    t.press(ov, "OK_Button_1")
    assert got and abs(got[0]["lon"] - before[0]) < 1e-6, got
    assert app.map_focus_screen == fwm.MAP_SCREEN
    app.hmi_close_all()
    app.hmi.destination = None
    app.hmi_car_centre()
    t.settle()
    log("Map/GPS: centre point (400, 265), place kept, firmware graticule there, OK returns it -- OK")


def check_preview_maps(t):
    app = t.app
    app.hmi_close_all()
    lon, lat = SOFIA
    idx, dist, _radius, rows = fwm.poi_search(app, lon, lat)
    res = fwm.hmi_results(app, idx, dist, rows[1][1])
    fwm.poi_results(app, "test", res)
    det = fwm.poi_detail(app, res, 0)
    t.settle()
    t.press(det, "MapBtn_1")
    assert t.screens()[-1] == "Menu_NAV_SELECT_POIDEST_MAP", t.screens()
    assert near(t.unit_xy(res[0]["lon"], res[0]["lat"]), (387, 225)), "POI at the screen's centre point"
    assert len(t.screens()) == 1, "list and details are hidden under the map screen"
    t.press(t.top(), "BT_Show_Details_1")
    assert t.screens() == ["Menu_NAV_SELECT_POIDEST_LIST", "Menu_NAV_SELECT_POIDEST_DETAIL"], t.screens()
    assert app.map_focus_screen == fwm.MAP_SCREEN and app.hmi_poi_selected is None
    app.hmi_close_all()

    # destination memory: list -> details -> Show on map -> back -> Select
    a = hmi.HmiState.entry("MEM A", lon + 0.003, lat + 0.001)
    b = hmi.HmiState.entry("MEM B", lon - 0.003, lat - 0.001)
    app.hmi.memory = [a, b]
    lst = fwm.dest_list(app, "memory")
    t.settle()
    lst.handlers["List_1"](0)
    t.settle(5)
    det = t.top()
    assert det.screen == "Menu_NAV_SELECT_DESTMEM_DETAILS", det.screen
    t.press(det, "NextBtn_1")
    assert "MEM B" in det.texts["Text_2"]
    t.press(det, "MAPBtn_1")
    assert t.screens()[-1] == "Menu_NAV_SELECT_DESTMEM_MAP", t.screens()
    assert near(t.unit_xy(b["lon"], b["lat"]), (387, 225))
    t.press(t.top(), "BT_Show_Details_1")
    assert t.screens()[-1] == "Menu_NAV_SELECT_DESTMEM_DETAILS"
    t.press(det, "SelectBtn_1")
    t.settle()
    assert app.hmi.destination and app.hmi.destination["name"] == "MEM B"
    app.hmi.memory = []
    app.hmi.destination = None
    app.hmi_close_all()
    log("list maps: POI and memory entries at (387, 225), Details back, Select sets the destination -- OK")


def check_spellers(t):
    app = t.app
    got = []
    fwm.number_speller(app, "12", got.append)
    t.settle()
    t.top().dispatch(480, 115)        # key "2"
    t.top().dispatch(750, 395)        # OK
    t.settle()
    assert got == ["122"], got
    got = []
    fwm.gps_speller(app, "lat", 42.6977, got.append)
    t.settle()
    t.top().dispatch(750, 395)        # OK unchanged
    t.settle()
    assert got and abs(got[0] - 42.6977) < 0.0005, got
    app.hmi_close_all()
    log("spellers: house number 12 + 2 -> 122; GPS latitude round-trips -- OK")


def check_palettes(t):
    """Day / Night map colours come from the firmware's mapconfig XMLs."""
    app = t.app
    day = app.hmi_fw.fw.map_config("day")
    night = app.hmi_fw.fw.map_config("night")
    assert viewer.PALETTE_REV >= 1, "the firmware palettes were loaded"
    assert viewer.PALETTES["Day"]["BG_COLOR"] == day["Feature/Background/Areacolor"]
    assert viewer.PALETTES["Night"]["BG_COLOR"] == night["Feature/Background/Areacolor"]
    assert viewer.PALETTES["Day"]["HIGHWAY_BORDER_COLOR"] == day["RoadNetwork/Design/Class0/Outlinecolor"]
    assert viewer.PALETTES["Night"]["ROAD_LABEL_COLOR"] == night["Labeling/Colors/Label_custom_12"]
    log("palettes: Day / Night read from mapconfig_day/night.xml (%d / %d settings) -- OK" % (len(day), len(night)))


def check_wait_popup(t):
    app = t.app
    app.hmi_close_all()
    app.hmi_car_centre()
    t.settle()
    W, H = app.canvas.winfo_width(), app.canvas.winfo_height()
    empty = next((x, y) for y in range(int(H * 0.25), int(H * 0.7), 9) for x in range(int(W * 0.1), int(W * 0.6), 9)
                 if not app.hmi_map_objects(x, y))
    t.tap(*empty, wait=False)
    assert t.screens()[-1] == "Overlay_PO_MAP_CLICKED_WAIT", t.screens()
    t.wait_search()
    assert t.screens()[-1] == "Overlay_PO_MAP_CLICKED_NO_OBJECTS", t.screens()
    app.hmi_close_all()
    # Cancel while it waits: "cancelled", and no result afterwards
    t.tap(*empty, wait=False)
    t.press(app.hmi_widgets[-1], "Button1_1")
    assert t.screens()[-1] == "Overlay_PO_MAP_CLICKED_CANCELLED", t.screens()
    t.settle(30)
    assert "Overlay_PO_MAP_CLICKED_NO_OBJECTS" not in t.screens(), t.screens()
    app.hmi_close_all()
    log("map touch: 'Collecting information' pop-up first, then the result; Cancel -> cancelled -- OK")


def check_nav_screens(t):
    """NAV main variants (guidance / tour), the tour plan, its details."""
    app = t.app
    app.hmi_close_all()
    lon, lat = SOFIA
    app.hmi.destination, app.hmi.stopovers, app.hmi.guidance = None, [], False
    p = fwm.nav_main(app)
    t.settle()
    assert p.screen == "Menu_NAV_MAIN_NOGUIDANCE_SINGLEDESTMODE", p.screen
    dest = hmi.HmiState.entry("TOUR DEST", lon + 0.01, lat)
    app.hmi_go_to_destination(dest, ask=False)
    t.settle()
    assert app.hmi.guidance
    p = fwm.nav_main(app)
    t.settle()
    assert p.screen == "Menu_NAV_MAIN_GUIDANCE_SINGLEDESTMODE", p.screen
    t.press(p, "Button_6")                       # Stop
    assert not app.hmi.guidance and p.screen == "Menu_NAV_MAIN_NOGUIDANCE_SINGLEDESTMODE", p.screen
    t.press(p, "Button_6")                       # Start: guidance, back to the map
    assert app.hmi.guidance and not app.hmi_widgets or all(getattr(w, "is_map_bar", False)
                                                              for w in app.hmi_widgets), t.screens()
    # a stopover -> tour mode, with the tour text
    app.hmi_add_stopover(hmi.HmiState.entry("STOP ONE", lon + 0.005, lat))
    app.hmi_add_stopover(hmi.HmiState.entry("STOP TWO", lon + 0.007, lat))
    t.settle()
    p = fwm.nav_main(app)
    t.settle()
    assert p.screen == "Menu_NAV_MAIN_GUIDANCE_TOURMODE", p.screen
    assert "TOUR DEST" in p.texts["Text_2"] and "STOP ONE" in p.texts["Text_2"], p.texts["Text_2"]
    t.press(p, "Text_Area_BTNField_1")
    tp = t.top()
    assert tp.screen == "Menu_NAV_TP_MAIN", tp.screen
    rows = tp.lists["List_1"]["rows"]
    assert rows[1:] == ["STOP ONE", "STOP TWO", "TOUR DEST"], rows
    # details of STOP TWO: move it first, then delete it
    tp.handlers["List_1"](2)
    t.settle(5)
    det = t.top()
    assert det.screen == "Menu_NAV_TP_MAIN_DETAIL" and "STOP TWO" in det.texts["Text_2"], det.texts
    t.press(det, "Move_1")
    t.top().handlers["List_1"](0)
    t.settle(5)
    assert [e["name"] for e in app.hmi.tour()] == ["STOP TWO", "STOP ONE", "TOUR DEST"], app.hmi.tour()
    assert "STOP TWO" in det.texts["Text_2"], det.texts
    t.press(det, "Delete_1")
    assert t.screens()[-1] == "Overlay_PO_NAV_TP_INTDEST_DELETE_CONFIRM", t.screens()
    assert "STOP TWO" in t.top().texts["Text_1"]
    t.press(t.top(), "Button1_1")
    assert [e["name"] for e in app.hmi.tour()] == ["STOP ONE", "TOUR DEST"], app.hmi.tour()
    assert tp.lists["List_1"]["rows"][1:] == ["STOP ONE", "TOUR DEST"], tp.lists["List_1"]["rows"]
    # the map tap options now offer Stopover / As dest.
    o = {"type": "poi", "name": "X", "lon": lon, "lat": lat, "category": ""}
    opt = fwm.object_options(app, o)
    t.settle()
    assert opt.screen == "Menu_MAP_OBJECT_OPTIONS_POI_TOUR" and opt.texts["LabelText_1"].endswith("X")
    t.press(opt, "ButtonInermDest_1")
    assert [e["name"] for e in app.hmi.stopovers] == ["STOP ONE", "X"], app.hmi.stopovers
    app.hmi.destination, app.hmi.stopovers, app.hmi.guidance = None, [], False
    app.hmi_close_all()
    app.hmi_car_centre()
    t.settle()
    log("NAV: no guidance -> guidance (Start/Stop) -> tour mode text; tour plan rows, move, delete with "
        "confirmation; Stopover from the map -- OK")


def check_joystick(t):
    app = t.app
    app._map_bar_hidden = True
    app.hmi_close_all()
    app.hmi_car_centre()
    t.settle()
    spec = fwm.joystick_spec(app, fwm.MAP_GPS_SCREEN)
    assert spec["max"] == (178, 65) and spec["neutral"] == (172, 59) and spec["speed"] == (300, 400), spec
    assert spec["size"] == (245, 270) and fwm.joystick_spec(app, fwm.MAP_SCREEN) is None
    app.joystick_var.set(True)
    ov = fwm.map_gps(app, lambda e: None)
    t.settle()
    fx, fy = app.map_focus_px()
    pan0 = (app.pan_x, app.pan_y)
    app._on_drag_start(Ev(fx, fy))
    assert app._joy is not None, "a press on the graticule grabs it"
    W = app.canvas.winfo_width()
    app._on_drag_move(Ev(fx + 300 * W / 800.0, fy))
    assert app._joy["off"] == [178, 0.0], app._joy["off"]
    img, x, y, w, h = app.canvas._screen_overlays[id(ov)][-1]
    assert abs(x + w / 2.0 - (fx + 178 * W / 800.0)) <= 1, "graticule follows the finger up to MaxRange"
    t0 = time.time()
    while time.time() - t0 < 0.6:
        t.root.update()
        time.sleep(0.02)
    assert app.pan_x < pan0[0] - 20 and abs(app.pan_y - pan0[1]) < 1e-6, (app.pan_x, pan0)
    app._on_drag_end(Ev(fx + 300 * W / 800.0, fy))
    t.settle(10)
    assert app._joy is None
    img, x, y, w, h = app.canvas._screen_overlays[id(ov)][-1]
    assert abs(x + w / 2.0 - fx) <= 1, "graticule back on the centre point after release"
    # inside the neutral box the map stays (compared by the place under the
    # centre point: a viewport reload may re-base the pan)
    t.settle(30)
    view1 = app.hmi_view_center()

    def same_view():
        v = app.hmi_view_center()
        return abs(v[0] - view1[0]) < 1e-7 and abs(v[1] - view1[1]) < 1e-7
    app._on_drag_start(Ev(fx, fy))
    app._on_drag_move(Ev(fx + 100 * W / 800.0, fy))
    t.settle(15)
    app._on_drag_end(Ev(fx + 100 * W / 800.0, fy))
    t.settle(5)
    assert same_view(), (app.hmi_view_center(), view1)
    # a press off the graticule is a touch: the map does not move
    ox, oy = t.canvas_xy(200, 150)      # off the graticule, no button there
    app._on_drag_start(Ev(ox, oy))
    app._on_drag_move(Ev(ox + 60, oy + 40))
    assert same_view()
    app._on_drag_end(Ev(ox + 60, oy + 40))
    t.settle(5)
    assert "Overlay_PO_MAP_CLICKED_WAIT" in t.screens(), t.screens()
    t.wait_search()
    app.joystick_var.set(False)
    app.hmi_close_all()
    app.hmi_car_centre()
    t.settle()
    log("joystick: firmware MaxRange 178x65 / Neutral 172x59 / speed 300x400; graticule follows, map "
        "scrolls outside neutral, springs back; off the graticule = touch -- OK")


def check_driving(t):
    app = t.app
    app._map_bar_hidden = False
    app.hmi_close_all()
    app.hmi_car_centre()
    t.settle()

    class K:
        def __init__(self, keysym):
            self.keysym, self.widget = keysym, app.canvas

    def hold(keys, secs):
        for k in keys:
            app._sim_key_press(K(k))
        end = time.time() + secs
        while time.time() < end:
            t.root.update()
            time.sleep(0.01)
        for k in keys:
            app._sim_key_release(K(k))

    def stop():
        end = time.time() + 30
        while (app.car_speed or app._sim_pos is not None) and time.time() < end:
            hold(["Down"], 0.1) if app.car_speed > 0 else t.settle(3)
        t.settle()

    lat0, lon0 = app.center_lat, app.center_lon
    app.car_heading = 0.0
    hold(["Up"], 1.5)
    assert app.car_speed > 15, app.car_speed
    stop()
    assert app.center_lat > lat0 + 1e-5 and abs(app.center_lon - lon0) < 1e-6, (app.center_lat, lat0)
    assert near(t.unit_xy(app.center_lon, app.center_lat), (400, 240)), "the map follows the car"
    car = app.canvas._car
    assert car is not None and abs(car[2]) < 1e-6, car
    # steer right: heading changes, the arrow turns with it (north up)
    hold(["Up", "Right"], 1.0)
    stop()
    assert 20 < app.car_heading < 120, app.car_heading
    assert abs(app.canvas._car[2] - app.car_heading) < 1e-6
    assert fwm.compass_image(app) == fwm.COMPASS_NORTH_UP
    # heading up: the map turns so that the heading points up
    app.hmi_toggle_orientation()
    t.settle()
    assert abs(app.map_rotation - (-app.car_heading) % 360) < 1e-6
    assert abs(app.canvas._car[2] % 360) < 1e-6, "arrow points up heading up"
    north = (360 - app.car_heading) % 360
    k = next(i for i, lim in enumerate(fwm.COMPASS_LIMITS) if north < lim)
    assert fwm.compass_image(app) == fwm.COMPASS_FIRST + k
    # projection round trip with the map turned
    lon, lat = app.center_lon + 0.003, app.center_lat - 0.002
    cx, cy = app._to_canvas(lon, lat)
    back = app._canvas_to_lonlat(cx, cy)
    assert abs(back[0] - lon) < 1e-9 and abs(back[1] - lat) < 1e-9, back
    assert near(t.unit_xy(app.center_lon, app.center_lat), (400, 330))
    app.hmi_toggle_orientation()
    t.settle()
    assert app.map_rotation == 0.0
    # arriving at the destination ends guidance
    app.car_heading = 0.0
    dest = hmi.HmiState.entry("NEAR", app.center_lon, app.center_lat + 0.0006)    # ~67 m north
    app.hmi.destination, app.hmi.stopovers, app.hmi.guidance = dest, [], True
    hold(["Up"], 4.0)
    stop()
    assert not app.hmi.guidance, "guidance ends on arrival"
    app.hmi.destination = None
    app.car_heading = 0.0
    app.hmi_car_centre()
    t.settle()
    # the cluster: the round compass for the heading; dark with the unit off
    app.hmi.guidance = False
    app.car_heading = 95.0
    assert app.guidance_info()["pictogram"] == "Compass-090", app.guidance_info()
    app.car_heading = 0.0
    app.car_speed = 96.56
    gz = app.cluster_gauges()
    assert abs(gz["speed"] - 60.0) < 0.1 and 1200 <= gz["rpm"] <= 3800, gz
    a60 = fwm.gauge_angle(fwm.CLUSTER_GAUGES["speed"], 60)
    assert -50 < a60 < -40, a60                    # the 60 mph label's direction
    app.car_speed = 0.0
    off = fwm.cluster_image(app, None, width=400)
    on = fwm.cluster_image(app, app.guidance_info(), width=400)
    assert off.size == on.size and off.tobytes() != on.tobytes()
    log("driving: arrow keys move / steer the car, the map follows; heading up turns the map and the "
        "compass; arrival ends guidance -- OK")


def check_route(t):
    """Route calculation, guidance displays, route lists, split screen."""
    import rns510_route as rr
    app = t.app
    app.hmi_close_all()
    app.hmi_car_centre()
    t.settle()
    dest = hmi.HmiState.entry("NDK", 23.3190, 42.6855)
    app.hmi_go_to_destination(dest, ask=False)
    app.wait_route()
    t.settle()
    r = app.route
    assert r is not None and 1000 < r.length < 6000, r and r.length
    assert r.maneuvers and r.maneuvers[-1]["pictogram"] == "Arrived", r.maneuvers[-3:]
    names = fwm._guidance(app)["names"]
    for m in r.maneuvers:
        assert m["pictogram"] in names, m
    info = app.guidance_info()
    assert info["pictogram"] in names and info["dest"] == "NDK", info
    # the route runs on the detailed roads (refined), the map bar shows the
    # guidance variant with distance / arrival, its push-up the firmware items
    assert all(st.tg.layer == "mp0" for leg in r.legs for st in leg.steps)
    assert fwm.nav_variant(app) == "GuidanceSingle_1"
    assert "\n" in fwm.guidance_summary(app) and fwm.guidance_summary(app).split("\n")[0].endswith("km")
    pu = fwm.nav_pushup(app)
    t.settle()
    labels = [c["children"][0].get("Text") for c in pu.tree["children"] if c.get("children")]
    assert any("route guidance" in (x or "").lower() for x in labels), labels
    pu.destroy()
    plate = fwm.lane_plate(app, [16, 16 | 1024, 4])
    assert plate is not None and plate.height == 52, plate
    # the route line is drawn
    key = viewer._hex_to_rgb01(viewer.ROUTE_COLOR)
    assert any(k[:3] == key for k in app.canvas._render_data["lines"]), "route line drawn"
    # guidance canvas and the cluster with its screen mask
    img = fwm.guidance_canvas(app, info)
    assert img.size == (400, 309) and img.getbbox()
    app.cluster_var.set(True)
    app._cluster_update(force=True)
    t.settle()
    assert app.cluster_label.winfo_manager() and app._cluster_img.size[0] == viewer.CLUSTER_WIDTH_PX
    # Route push-up lists
    lst = fwm.maneuver_list(app)
    t.settle()
    assert lst.screen == "Menu_NAV_ROUTE_MANEUVERLIST_LIST" and len(lst.lists["List_1"]["rows"]) == len(
        [m for m in r.maneuvers if m["at"] >= app.route_along()])
    lst.handlers["List_1"](0)
    t.settle(5)
    assert t.top().screen == "Menu_NAV_ROUTE_MANEUVERLIST_DETAIL", t.top().screen
    app.hmi_close_all()
    rl = fwm.route_list(app)
    t.settle()
    assert rl.lists["List_1"]["rows"][-1]["LabelText_3_1"].endswith("NDK"), rl.lists["List_1"]["rows"][-3:]
    app.hmi_close_all()
    # a stopover: two legs; the tour plan shows time and distance
    app.hmi_add_stopover(hmi.HmiState.entry("STOP", 23.3300, 42.6900))
    app.wait_route()
    assert len(app.route.legs) == 2 and len(app.route.leg_end) == 2
    det = fwm.tour_detail(app, 1)
    t.settle()
    assert "STOP" in det.texts["Text_2"] and "Distance" in det.texts["Text_2"], det.texts["Text_2"]
    app.hmi_close_all()
    # off the route: the arrow towards the next stop, then a new route
    app._route_off_since = time.time() - 10
    assert app.guidance_info()["pictogram"].startswith("Destination-")
    # split screen: the panel on the left, the car at x 600
    app.hmi.settings["split_screen"] = True
    app._map_bar_hidden = False
    end = time.time() + 5
    while app._split_screen is None and time.time() < end:
        t.settle(10)
    assert app._split_screen is not None and fwm.centre_point(app, fwm.MAP_SCREEN) == (600, 240)
    t.press(app._split_screen.ov, "Close_Button_1")
    assert not app.hmi.settings["split_screen"] and app._split_screen is None
    assert fwm.centre_point(app, fwm.MAP_SCREEN) == (400, 240)
    app.hmi_stop_guidance()
    assert app.route is None
    app.cluster_var.set(False)
    app._cluster_update()
    assert not app.cluster_label.winfo_manager(), "the cluster hides when switched off"
    app.cluster_var.set(True)
    app._cluster_update(force=True)
    app.hmi.destination, app.hmi.stopovers = None, []
    app.hmi_car_centre()
    t.settle()
    log("route: %s / %d manoeuvres, firmware pictograms, route line, cluster, manoeuvre and route lists, "
        "tour times, off-route arrow, split screen at x 600 -- OK" % (rr.format_distance(r.length), len(r.maneuvers)))


def check_tours(t):
    """Save tour (speller), Load tour list / details / Select, tour memory."""
    app = t.app
    app.hmi_close_all()
    lon, lat = SOFIA
    app.hmi.tours = []
    app.hmi_go_to_destination(hmi.HmiState.entry("T DEST", lon + 0.01, lat), ask=False)
    app.hmi_add_stopover(hmi.HmiState.entry("T STOP", lon + 0.005, lat))
    app.wait_route()
    sp = fwm.save_tour(app)
    t.settle()
    assert sp.screen if isinstance(sp.screen, str) else True
    sp.typed[0] = "MY TOUR"
    ok = next(n for n in sp.handlers if n.startswith("Key_") and
              fwm._keyboard(app, "Free_Upper_Latin")[int(n[4:])]["template"] == "ButtonOK")
    sp.handlers[ok]()
    t.settle(5)
    assert t.screens()[-1] == "Overlay_PO_NAV_TOUR_SAVED_SUCCESS", t.screens()
    assert [x["name"] for x in app.hmi.tours] == ["MY TOUR"] and app.hmi.tour_name == "MY TOUR"
    assert [e["name"] for e in app.hmi.tours[0]["entries"]] == ["T STOP", "T DEST"]
    app.hmi_close_all()
    p = fwm.nav_main(app)
    t.settle()
    assert "MY TOUR" in p.texts["Text_2"], p.texts["Text_2"]
    # a new destination ends the tour; loading it brings it back
    app.hmi_go_to_destination(hmi.HmiState.entry("OTHER", lon - 0.01, lat), ask=False)
    app.wait_route()
    assert app.hmi.stopovers == [] and app.hmi.tour_name is None
    # guidance running: "Route guidance is active. Stop?" before the list
    fwm.load_tour_list(app)
    t.settle()
    assert t.screens()[-1] == "Overlay_PO_NAV_TOUR_STOP_LIST", t.screens()
    t.press(t.top(), "Button1_1")
    lst = t.top()
    assert not app.hmi.guidance and lst.lists["List_1"]["rows"] == ["MY TOUR"]
    lst.handlers["List_1"](0)
    t.settle(5)
    det = t.top()
    assert det.screen == "Menu_NAV_LOAD_TOUR_DETAIL" and "T STOP" in det.texts["Text_2"], det.texts
    t.press(det, "Button_Select_1")
    app.wait_route()
    assert [e["name"] for e in app.hmi.tour()] == ["T STOP", "T DEST"] and app.hmi.guidance
    assert app.route is not None and len(app.route.legs) == 2
    # tour memory: count, delete all (confirmed)
    mem = fwm.tour_memory(app)
    t.settle()
    assert "1" in mem.texts["Text_1"], mem.texts
    t.press(mem, "Button_2_1")
    # the guided tour is among them: stop guidance first
    assert t.screens()[-1] == "Overlay_PO_NAV_TOUR_STOP_DELALL", t.screens()
    t.press(t.top(), "Button1_1")
    assert t.screens()[-1] == "Overlay_PO_NAV_DEL_TOUR_MEM_CONFIRM"
    t.press(t.top(), "Button1_1")
    assert app.hmi.tours == []
    app.hmi_stop_guidance()
    app.hmi.destination, app.hmi.stopovers = None, []
    app.hmi_close_all()
    log("tours: Save tour (name speller, 'Tour saved.'), tour name in NAV, Load tour list / details / Select, "
        "tour memory delete all -- OK")


def check_demo_and_extras(t):
    """Demo mode, announcements, speed-limit sign, trip page, 3D view."""
    app = t.app
    app.hmi_close_all()
    app._map_bar_hidden = False
    app.hmi_car_centre()
    t.settle()
    lon, lat = SOFIA
    # announcements: the sentences
    m = {"pictogram": "Turn-090_r", "name": "VITOSHA", "angle": 90.0, "at": 0}
    assert app.announcement_text(m, 300) == "In 300 metres, turn right onto Vitosha."
    assert app.announcement_text(m, 40, now=True) == "Now turn right onto Vitosha."
    assert "roundabout" in app.announcement_text({"pictogram": "Roundabout-RHD-090_l", "name": "", "angle": -90}, 300)
    # demo mode drives the route to the destination
    dest = hmi.HmiState.entry("DEMO END", lon + 0.004, lat + 0.001)
    app.hmi.settings["demo_mode"] = True
    app.hmi_go_to_destination(dest, ask=False)
    assert t.screens()[-1] == "Menu_NAV_CALC_ROUTE_DEMO", t.screens()
    t.press(t.top(), "Button_Demo_Mode_1")       # Nav_Journey_StartDemo
    app.wait_route()
    assert app.route is not None
    start = app.car_position()
    t0 = time.time()
    announced = set()
    while app.hmi.guidance and time.time() - t0 < 120:
        t.root.update()
        time.sleep(0.01)
        if getattr(app, "last_announcement", None):
            announced.add(app.last_announcement)
    app.hmi.settings["demo_mode"] = False
    assert not app.hmi.guidance, "demo mode reached the destination"
    end = app.car_position()
    assert rroute_dist(start, end) > 200, (start, end)
    assert any(a.startswith(("In ", "Now ", "You have")) for a in announced), announced
    end_t = time.time() + 15
    while (app.car_speed or app._sim_pos is not None) and time.time() < end_t:
        t.settle(5)
    # the road's speed limit sign with Setup's "Show speed limitation"
    real_lookup = app._update_road_info
    app._update_road_info = lambda: None          # keep the test road
    app.road_info = {"name": "TEST", "limit": 50}
    app.show_speed_limits_var.set(True)
    end_t = time.time() + 5
    bar = None
    while time.time() < end_t:
        t.settle(10)
        bar = next((w for w in app.hmi_widgets if getattr(w, "regions", None) == [(700, 165, 100, 90)]), None)
        if bar:
            break
    assert bar is not None and bar.texts.get("Text_1") == "50", "speed-limit sign"
    app.show_speed_limits_var.set(False)
    app._update_road_info = real_lookup
    # trip computer page on the cluster
    app.cluster_var.set(True)
    app.trip = {"time_s": 1800.0, "dist_m": 25000.0}
    app.cluster_next_page()
    assert app.cluster_page == "trip"
    trip_img = fwm.trip_canvas(app, app.trip)
    assert trip_img.size == (400, 309) and trip_img.getbbox()
    app.cluster_next_page()
    app.trip_reset()
    assert app.trip["dist_m"] == 0
    # 3D: tilt about the car, centre point y 330, projection round trip
    app.hmi_set_3d(True)
    t.settle()
    assert fwm.centre_point(app, fwm.MAP_SCREEN)[1] == 330 and app.canvas._tilt
    sx, sy = 120.0, 60.0
    px, py = app.canvas.tilt_unproject(sx, sy)
    bx, by = app.canvas.tilt_project(px, py)
    assert abs(bx - sx) < 1e-6 and abs(by - sy) < 1e-6
    fx, fy = app.map_focus_px()
    assert near(app.canvas.tilt_project(fx, fy), (fx, fy), 1e-6), "the car stays put"
    app.hmi_set_3d(False)
    assert app.canvas._tilt is None and fwm.centre_point(app, fwm.MAP_SCREEN)[1] == 240
    app.hmi.destination = None
    app.car_heading = 0.0
    app.hmi_car_centre()
    t.settle()
    log("demo mode drives the route to the end (%d announcements); speed-limit sign; trip page; 3D tilt "
        "about the car (y 330), projection round trip -- OK" % len(announced))


def check_route_extras(t):
    """Congestion ahead, alternative routes, POIs along the route, waypoint
    tours, upright 3D labels."""
    import numpy as np
    import rns510_route as rr
    app = t.app
    app.hmi_close_all()
    app._map_bar_hidden = False
    app.hmi_car_centre()
    t.settle()
    lon, lat = SOFIA
    # alternative routes: three, pick one
    app.hmi.settings["alt_routes"] = True
    app.hmi_go_to_destination(hmi.HmiState.entry("ALT", 23.3800, 42.7100), ask=False)
    app.wait_route()
    t.settle()
    assert len(app.route_alternatives) == 3, app.route_alternatives
    show = next(w for w in app.hmi_widgets if getattr(w, "screen", "") == "Menu_NAV_CALC_ROUTE_SHOW")
    assert "\n" in show.texts.get("LabelText_3", ""), show.texts     # distance / time
    second = app.route_alternatives[1][1]
    t.press(show, "Route2_Button_1")              # the second route
    app.wait_route()
    assert app.route_alternatives == [] and app.route is not None
    app.hmi_close_all()
    app.hmi.settings["alt_routes"] = False
    # congestion ahead: block 1 km, the new route avoids it; remove it
    ov = fwm.congestion_ahead(app)
    t.settle()
    assert app.congestion_preview
    t.press(ov, "FieldClickResolver_1")                    # 2 km
    t.press(ov, "OK_Button_1")
    app.wait_route()
    t.settle()
    assert len(app.blocks) == 1 and app.blocks[0]["length"] == 2000, app.blocks
    assert app.route is not None, (app.status_var.get(), app.car_position(), app.route_options(),
                                   app.blocks[0]["name"], len(app.blocks[0]["keys"]))
    keys = app.blocks[0]["keys"]
    used = sum(st.length for l in app.route.legs for st in l.steps
               if rr.key_of(*st.points[0]) in keys and rr.key_of(*st.points[-1]) in keys)
    assert used < 600, used                       # only what cannot be avoided (one-way exits)
    assert "Overlay_PO_MAP_ROUTE_CHANGED_HINT" in t.screens(), t.screens()
    app.hmi_close_all()
    lst = fwm.block_list(app)
    t.settle()
    lst.handlers["List_1"](0)
    t.settle(5)
    t.press(t.top(), "Button1_1")
    app.wait_route()
    assert app.blocks == []
    app.hmi_close_all()
    # POIs along the route
    idx, dist, corridor, rows = fwm.poi_search_route(app)
    assert rows and len(idx) == len(dist) and (np.asarray(dist) >= 0).all(), rows[:2]
    res = fwm.hmi_results(app, idx, dist, rows[1][1])
    assert res == sorted(res, key=lambda r_: r_["dist_km"])
    # upright labels in 3D
    app.hmi_set_3d(True)
    t.settle()
    assert app.canvas._render_data.get("screen_space")
    app.hmi_set_3d(False)
    t.settle()
    assert not app.canvas._render_data.get("screen_space")
    app.hmi_stop_guidance()
    app.hmi.destination = None
    # waypoint tours: record, save, guide
    app.hmi.wp_mode = True
    assert fwm.nav_screen(app) == "Menu_NAV_MAIN_NOGUIDANCE_WPMODE"
    app.wp_start_recording()
    assert fwm.nav_screen(app) == "Menu_NAV_MAIN_RECORDING_WPMODE" and fwm.nav_variant(app) == "RecordWP_1"
    for k in range(1, 5):
        app._sim_pos = [lon + 0.004 * k, lat]                 # ~330 m apart
        app._wp_record_step()
    app.wp_add_point()
    app._sim_pos = None
    n = len(app.wp_recording["points"])
    assert n >= 5, n
    app.wp_stop_recording("TEST WP")
    assert app.hmi.wp_tours[-1]["name"] == "TEST WP" and len(app.wp_tour["points"]) == n
    app.wp_start_guidance(app.wp_tour, 0, 1)
    assert fwm.nav_screen(app) == "Menu_NAV_MAIN_GUIDANCE_WPMODE" and fwm.nav_variant(app) == "GuidanceWP_1"
    assert app.guidance_info()["pictogram"].startswith("Destination-")
    p0 = app.wp_tour["points"][0]
    app._sim_pos = [p0["lon"], p0["lat"]]
    app._wp_guidance_step()
    assert app.wp_target == 1, app.wp_target
    app._sim_pos = None
    app.wp_stop_guidance()
    app.hmi.wp_tours = []
    app.wp_tour = None
    app.hmi.wp_mode = False
    app.hmi_car_centre()
    t.settle()
    log("alternatives (3, pick one), congestion ahead 2 km blocked and removed, POIs along the route, "
        "3D labels upright, waypoint tour recorded / saved / guided -- OK")


def check_traffic_and_more(t):
    """Test traffic, day/night by the sun, permanent blocks, SD vCards."""
    import rns510_route as rr
    app = t.app
    app.hmi_close_all()
    app.hmi_car_centre()
    t.settle()
    lon, lat = SOFIA
    # test traffic along a route
    app.hmi_go_to_destination(hmi.HmiState.entry("TRAFFIC DEST", 23.3800, 42.7100), ask=False)
    app.wait_route()
    app.traffic_var.set(True)
    app.hmi_traffic_toggled()
    end = time.time() + 120
    while getattr(app, "_traffic_busy", False) and time.time() < end:
        t.settle(5)
    evs = app.traffic_events
    assert evs, "test traffic found TMC locations"
    assert all(e["lines"] and e["code"] for e in evs)
    icon = app.traffic_icon_name(evs[0])
    assert icon and icon.endswith(("_R", "_G")), icon
    p = fwm.traffic(app)
    t.settle()
    assert p.screen == "Menu_TRAFFIC_TMC_OVERVIEW" and len(p.lists["List_1"]["rows"]) == len(evs)
    p.handlers["List_1"](0)
    t.settle(5)
    msg = t.top()
    assert msg.screen == "Menu_TRAFFIC_TMC_MSG" and evs[0]["text"] in msg.texts["Text_Area_1"], msg.texts
    app.hmi_close_all()
    app.traffic_var.set(False)
    app.hmi_traffic_toggled()
    assert fwm.traffic(app).screen == "Menu_TRAFFIC_TMC_NO_MSG"
    app.hmi_close_all()
    # day / night by sunrise and sunset at the car
    summer_noon = time.localtime(time.mktime(time.strptime("2026-06-21 12:00", "%Y-%m-%d %H:%M")))
    winter_eve = time.localtime(time.mktime(time.strptime("2026-12-26 18:00", "%Y-%m-%d %H:%M")))
    assert hmi.day_night_palette("Automatic", summer_noon, lon, lat) == "Day"
    assert hmi.day_night_palette("Automatic", winter_eve, lon, lat) == "Night"
    rise, sset = hmi.sun_times(lon, lat, summer_noon)
    assert 4.5 < rise < 7 and 20 < sset < 22, (rise, sset)
    # a permanent excluded street section
    n0 = len(app.hmi.permanent_blocks)
    assert app.hmi_add_permanent_block((lon, lat), (lon + 0.006, lat), "TEST SECTION")
    app.wait_route()
    assert len(app.hmi.permanent_blocks) == n0 + 1 and app.hmi.permanent_blocks[-1]["name"] == "TEST SECTION"
    lst = fwm.permanent_block_list(app)
    t.settle()
    lst.handlers["List_1"](len(app.hmi.permanent_blocks) - 1)
    t.settle(5)
    t.press(t.top(), "Button1_1")
    app.wait_route()
    assert len(app.hmi.permanent_blocks) == n0
    app.hmi_close_all()
    br = fwm.blocked_routes(app)
    t.settle()
    assert br.tree["name"] == "Menu_NAV_ROUTE_PERMANENT_MAIN"
    app.hmi_close_all()
    # SD destinations from a folder of vCards
    folder = tempfile.mkdtemp()
    with open(os.path.join(folder, "places.vcf"), "w", encoding="utf-8") as f:
        f.write("BEGIN:VCARD\nVERSION:3.0\nFN:NDK Sofia\nADR:;;Bulgaria Sq. 1;Sofia;;1463;BG\n"
                "GEO:42.6849;23.3189\nEND:VCARD\nBEGIN:VCARD\nVERSION:4.0\nFN:Airport\n"
                "GEO:geo:42.6952,23.4062\nEND:VCARD\nBEGIN:VCARD\nFN:No position\nEND:VCARD\n")
    app.hmi.settings["sd_folder"] = folder
    cards, more = hmi.read_vcards(folder)
    assert [c["name"] for c in cards] == ["Airport", "NDK Sofia"] and not more, cards
    lst = fwm.sd_destinations(app)
    t.settle()
    assert lst.screen == "Menu_NAV_SD_DEST_VCARDS_CHOOSER" and len(lst.lists["List_1"]["rows"]) == 2
    app.hmi.destination = None
    lst.handlers["List_1"](1)                  # its details (vCard data, 2/2), then Start
    t.settle()
    det = t.top()
    assert det.tree.get("name") == "Menu_NAV_SD_DEST_VCARDS_DETAILS" and det.texts["LabelText_2"] == "2/2", det.texts
    t.press(det, "Start_1")
    assert app.hmi.destination and app.hmi.destination["name"] == "NDK Sofia"
    app.hmi.settings.pop("sd_folder", None)
    app.hmi_stop_guidance()
    app.hmi.destination = None
    app.hmi_close_all()
    log("test traffic (%d TMC messages, list / message), day/night by sunset, permanent excluded section "
        "added / avoided / deleted, SD vCard destinations -- OK" % len(evs))


def _type_ok(t, sp, text, keyboard="Free_Upper_Latin"):
    """Type `text` into a firmware text speller and press its OK key."""
    sp.typed[0] = text
    ok = next(n for n in sp.handlers if n.startswith("Key_") and
              fwm._keyboard(t.app, keyboard)[int(n[4:])]["template"] == "ButtonOK")
    sp.handlers[ok]()
    t.settle(5)


def check_memory_poi_sd(t):
    """Route options "Excluded rds.", blocking from the route list, Edit
    memory (edit form, VIP, delete), POI search by name / phone / city
    centre, SD pictures and the vCard import."""
    import numpy as np
    from PIL import Image
    from PIL.TiffImagePlugin import IFDRational as R
    app = t.app
    app.hmi_close_all()
    app.hmi_car_centre()
    t.settle()
    lon, lat = SOFIA
    # --- "Excluded rds." switches avoiding the excluded sections
    app.hmi_go_to_destination(hmi.HmiState.entry("BLOCK DEST", lon + 0.02, lat + 0.005), ask=False)
    app.wait_route()
    assert app.route is not None
    opts = fwm.route_options(app)
    t.settle()
    assert opts.states["BlockedRouts_1"] == "disabled", "greyed out without excluded sections"
    app.hmi_close_all()
    # --- add a section from the route's street list
    n0 = len(app.hmi.permanent_blocks)
    br = fwm.blocked_routes(app)
    t.settle()
    t.press(br, "Button_1_1")
    assert t.screens()[-1] == "Overlay_PO_NAV_ROUTE_BLOCK_BEGIN_HINT", t.screens()
    t.press(t.top(), "Button1_1")
    assert t.screens()[-1] == "Menu_NAV_ROUTE_BLOCK_BEGIN_MAP", t.screens()
    t.press(t.top(), "Select_Button_1")
    lst = t.top()
    assert lst.screen == "Menu_NAV_ROUTE_BLOCK_BEGIN_LIST" and lst.lists["List_1"]["rows"], lst.screen
    roads = fwm.route_roads(app.route)
    assert len(lst.lists["List_1"]["rows"]) == len(roads)
    lst.handlers["List_1"](0)
    t.settle(5)
    assert t.screens()[-1] == "Overlay_PO_NAV_ROUTE_BLOCK_END_HINT", t.screens()
    t.press(t.top(), "Button1_1")
    t.press(t.top(), "Select_Button_1")
    end_list = t.top()
    assert end_list.screen == "Menu_NAV_ROUTE_BLOCK_END_LIST"
    end_list.handlers["List_1"](min(1, len(end_list.lists["List_1"]["rows"]) - 1))
    t.settle(5)
    _type_ok(t, t.top(), "LIST SECTION")
    app.wait_route()
    assert len(app.hmi.permanent_blocks) == n0 + 1 and app.hmi.permanent_blocks[-1]["name"] == "LIST SECTION"
    app.hmi_close_all()
    opts = fwm.route_options(app)
    t.settle()
    assert opts.states["BlockedRouts_1"] == "checked"
    opts.handlers["BlockedRouts_1"]()
    app.wait_route()
    assert app.hmi.settings["avoid_excluded"] is False and opts.states["BlockedRouts_1"] == "normal"
    opts.handlers["BlockedRouts_1"]()
    app.wait_route()
    assert app.hmi.settings["avoid_excluded"] is True
    del app.hmi.permanent_blocks[n0:]
    app.hmi_stop_guidance()
    app.hmi.destination = None
    app.hmi_close_all()
    # --- Edit memory: edit form, VIP category, delete one, delete all
    app.hmi.memory[:] = []
    app.hmi.add_to_memory(hmi.HmiState.entry("MEM A", lon, lat))
    app.hmi.add_to_memory(hmi.HmiState.entry("MEM B", lon + 0.01, lat))
    mm = fwm.mem_manage(app)
    t.settle()
    assert mm.screen == "Menu_NAV_MEM_MANAGE_MAIN" and mm.states["Button_1_1"] == "normal"
    t.press(mm, "Button_1_1")
    ml = t.top()
    assert ml.screen == "Menu_NAV_MODIFY_DEST_MEM_LIST" and ml.lists["List_1"]["rows"] == ["MEM A", "MEM B"]
    ml.handlers["List_1"](0)
    t.settle(5)
    pu = t.top()
    assert getattr(pu, "is_pushup", False) and pu.handlers.get("PushUp_3"), "row options"
    pu.handlers["PushUp_0"]()                       # Edit/save entry
    t.settle(5)
    form = t.top()
    assert form.screen if not isinstance(form.screen, str) else True
    assert form.texts["Text_3"] == "MEM A" and form.states.get("Button_1") == "disabled"
    t.press(form, "Button_VIP_1")
    vl = t.top()
    assert vl.screen == "Menu_NAV_EDIT_DEST_SEL_VIP" and len(vl.lists["List_1"]["rows"]) == 10
    vl.handlers["List_1"](6)                        # Restaurant
    t.settle(5)
    form = t.top()
    assert form.work["vip"] == "Restaurant"
    icon = next(n for n in fwm._walk(form.tree) if n.get("name") == "Icon_6")
    assert icon["Image"] == 14416, icon
    t.press(form, "Button_Name_1")
    _type_ok(t, t.top(), "MEM RENAMED")
    form = t.top()
    t.press(form, "Button_OK_1")
    names = [e["name"] for e in app.hmi.memory]
    assert "MEM RENAMED" in names and "MEM A" not in names, names
    e = next(e for e in app.hmi.memory if e["name"] == "MEM RENAMED")
    assert e["vip"] == "Restaurant"
    assert app._fw_icon_image("VIP_Restaurant")[0] is not None, "the firmware's VIP icon for the category"
    ml = t.top()
    assert ml.screen == "Menu_NAV_MODIFY_DEST_MEM_LIST"
    k = ml.lists["List_1"]["rows"].index("MEM B")
    ml.handlers["List_1"](k)
    t.settle(5)
    t.top().handlers["PushUp_3"]()                  # Delete
    t.settle(5)
    conf = t.top()
    assert conf.screen == "Overlay_PO_NAV_DEL_DEST_CONFIRM" and "MEM B" in conf.texts["Text_1"]
    t.press(conf, "Button1_1")
    assert [x["name"] for x in app.hmi.memory] == ["MEM RENAMED"]
    app.hmi_close_all()
    mm = fwm.mem_manage(app)
    t.settle()
    t.press(mm, "Button_3_1")
    assert t.screens()[-1] == "Overlay_PO_NAV_DEL_DEST_MEM_CONFIRM"
    t.press(t.top(), "Button1_1")
    assert app.hmi.memory == [] and mm.states["Button_1_1"] == "disabled"
    app.hmi_close_all()
    # --- POI search by name, phone and city centre
    c = app.data.poi_cache
    pl = fwm.poi_location(app, lon, lat, "TEST AREA")
    t.settle()
    assert pl.states["Button_Name_1"] == "normal" and pl.states["Button_Phone_1"] == "normal"
    t.press(pl, "Button_Name_1")
    sp = t.top()
    assert sp.screen == "Menu_NAV_DEST_INPUT_POI_SEARCHSTRING" or "SEARCHSTRING" in str(sp.screen)
    _type_ok(t, sp, "HOTEL")
    res = t.top()
    rows = res.lists["List_1"]["rows"]
    assert rows and all("HOTEL" in r.upper() for r in rows[:20]), rows[:5]
    app.hmi_close_all()
    near = np.nonzero((np.abs(c["lat"] - lat) < 0.05) & (np.abs(c["lon"] - lon) < 0.07) & (c["phone"] > 0))[0]
    assert len(near), "POIs with phone numbers around Sofia"
    want = int(near[0])
    tail = str(int(c["phone"][want]))[-6:]
    found = fwm.poi_find(app, lon, lat, phone=tail)
    assert any(abs(f["lon"] - c["lon"][want]) < 1e-6 and abs(f["lat"] - c["lat"][want]) < 1e-6 for f in found)
    assert all(str(int(c["phone"][i])).endswith(tail) for i in [want])
    pl = fwm.poi_location(app, lon, lat, "TEST AREA")
    t.settle()
    t.press(pl, "Button_Phone_1")
    sp = t.top()
    assert "SEARCHNUMBER" in str(sp.screen), sp.screen
    _type_ok(t, sp, tail, keyboard="Numbers")
    assert t.top().lists["List_1"]["rows"], "phone search results"
    app.hmi_close_all()
    chosen = []
    if not app.data.address_data_ready:
        app.data.load_address_entry_data()

    def speller():
        return [w for w in app.hmi_widgets if isinstance(w, viewer.SpellerDialog)][-1]
    cc = fwm.poi_city_centre(app, lambda lo, la, lab: chosen.append((lo, la, lab)))
    t.settle()
    assert cc.screen == "Menu_NAV_DEST_INPUT_POI_AREA_CITYCENTER"
    cc.handlers["CountryButton_1"]()
    t.settle(5)
    sp = speller()
    assert sp.field_key == "country" and sp.fw_panel is not None
    sp.on_confirm("BALGARIA")
    sp.destroy()
    t.settle(5)
    cc.handlers["CityButton_1"]()
    t.settle(5)
    sp = speller()
    assert sp.field_key == "city" and sp.country_name == "BALGARIA"
    sp.on_confirm("PLOVDIV")
    sp.destroy()
    t.settle(5)
    assert cc.texts["Text_1"] == "BALGARIA" and cc.texts["Text_2"] == "PLOVDIV"
    cc.handlers["OKButton_1"]()
    t.settle(5)
    assert chosen and abs(chosen[0][0] - 24.75) < 0.2 and abs(chosen[0][1] - 42.14) < 0.2, chosen
    app.hmi_close_all()
    # --- SD pictures: chooser, view, info, Start; switch to the vCards
    folder = tempfile.mkdtemp()
    img = Image.new("RGB", (640, 400), (40, 120, 200))
    exif = img.getexif()
    exif.get_ifd(0x8825).update({1: "N", 2: (R(42), R(41), R(5.4)), 3: "E", 4: (R(23), R(19), R(18.8))})
    img.save(os.path.join(folder, "ndk.jpg"), exif=exif)
    img.save(os.path.join(folder, "second.jpg"), exif=exif)
    Image.new("RGB", (10, 10)).save(os.path.join(folder, "nogps.jpg"))
    with open(os.path.join(folder, "cards.vcf"), "w", encoding="utf-8") as f:
        f.write("BEGIN:VCARD\nVERSION:3.0\nFN:Card One\nGEO:42.69;23.32\nEND:VCARD\n"
                "BEGIN:VCARD\nVERSION:3.0\nFN:Card Two\nGEO:42.70;23.33\nEND:VCARD\n")
    app.hmi.settings["sd_folder"] = folder
    vc = fwm.sd_destinations(app)
    t.settle()
    t.press(vc, "Button_Switch_1")
    pc = t.top()
    assert pc.screen == "Menu_NAV_DEST_INPUT_PICTURE_CHOOSER" and pc.lists["List_1"]["rows"] == ["ndk", "second"]
    pc.handlers["List_1"](0)
    t.settle(5)
    pv = t.top()
    assert pv.texts["LabelText_1"] == "ndk" and pv.texts["LabelText_2"] == "1/2", pv.texts
    assert pv.extra(800, 480), "the picture is drawn"
    assert pv.states["PrevBtn_1"] == "disabled"
    t.press(pv, "NextBtn_1")
    assert pv.texts["LabelText_1"] == "second" and pv.texts["LabelText_2"] == "2/2"
    t.press(pv, "Info_1")
    pi = t.top()
    assert "Text_2" in pi.texts and "second" in pi.texts["Text_2"], pi.texts
    t.press(pi, "Start_1")
    assert app.hmi.destination and app.hmi.destination["name"] == "second"
    assert abs(app.hmi.destination["lat"] - 42.684833) < 1e-4
    app.hmi_stop_guidance()
    app.hmi.destination = None
    app.hmi_close_all()
    # --- import vCards into the destination memory
    hint = fwm.sd_import(app)
    t.settle()
    assert "Free memory" in hint.texts["Text_1"].replace("\n", " ")
    t.press(hint, "Button1_1")
    il = t.top()
    assert il.screen == "Menu_NAV_MEM_MANAGE_SD_IMPORT_CHOOSER" and len(il.lists["List_1"]["rows"]) == 2
    t.press(il, "SelectAll_1")
    assert il.lists["List_1"]["rows"][0].startswith(fwm.IMPORT_MARK)
    il.handlers["List_1"](1)                        # untick Card Two
    t.settle(3)
    t.press(il, "OK_1")
    resp = t.top()
    assert resp.screen == "Menu_NAV_MEM_SD_IMPORT_MORE_SUCCESS" and resp.texts["Text_2"].startswith("1 / 1")
    assert [e["name"] for e in app.hmi.memory] == ["Card One"]
    app.hmi.memory[:] = []
    app.hmi.save()
    app.hmi.settings.pop("sd_folder", None)
    app.hmi_close_all()
    log("route options 'Excluded rds.'; excluded section from the route's street list; Edit memory (edit form, "
        "VIP Restaurant on the map, delete, delete all); POI search by name / phone / city centre (Plovdiv); "
        "SD pictures (chooser, view 1/2, info, Start) and vCard import -- OK")


def _red_pixels(img, box):
    """Pixels close to the viewer's "not in firmware" red inside box."""
    import numpy as np
    a = np.asarray(img.convert("RGB").crop(box), dtype=np.int16)
    r, g, b = fwm.UNREAL_COLOR[:3]
    return int((np.abs(a - np.array([r, g, b])).max(axis=-1) < 60).sum())


def check_not_in_firmware(t):
    """Screens no menu on the unit opens, reached with red "button not in
    firmware" buttons: avoided areas, off-road vehicle information, own map."""
    import numpy as np
    from PIL import Image
    app = t.app
    app.hmi_close_all()
    app.hmi_car_centre()
    t.settle()
    lon, lat = SOFIA
    # --- avoided areas: red buttons on Manage blocked routes
    app.hmi.avoided_areas[:] = []
    app.hmi_go_to_destination(hmi.HmiState.entry("AREA DEST", lon + 0.03, lat), ask=False)
    app.wait_route()
    r0 = app.route
    br = fwm.blocked_routes(app)
    t.settle()
    lab = next(n for n in fwm._walk(br.tree) if n.get("name", "").startswith("Button_AA_1_") and n.get("cls") == "WLabel")
    assert fwm.UNREAL_NOTE in lab["Text"] and lab["ForceColor"] == fwm.UNREAL_COLOR
    assert _red_pixels(br.render_image(), (10, 315, 790, 395)) > 50, "the button text is drawn red"
    assert _red_pixels(br.render_image(), (10, 75, 790, 155)) == 0, "the firmware's own buttons are not"
    assert br.states["Button_AADel_1"] == "disabled"
    mid = r0.point_at(r0.length / 2)[:2]
    t.press(br, "Button_AA_1")
    assert t.screens()[-1] == "Overlay_PO_NAV_ROUTE_AVOIDED_AREA_TOPLEFT_HINT", t.screens()
    t.press(t.top(), "Button1_1")
    assert t.screens()[-1] == "Menu_NAV_ROUTE_AVOIDED_AREA_TOPLEFT_MAP", t.screens()
    app.hmi_show_on_map(mid[0] - 0.002, mid[1] + 0.0015)
    t.settle()
    t.press(t.top(), "OK_Button_1")
    assert t.screens()[-1] == "Overlay_PO_NAV_ROUTE_AVOIDED_AREA_BOTTOMRIGHT_HINT", t.screens()
    t.press(t.top(), "Button1_1")
    app.hmi_show_on_map(mid[0] + 0.002, mid[1] - 0.0015)
    t.settle()
    t.press(t.top(), "OK_Button_1")
    app.wait_route()
    assert len(app.hmi.avoided_areas) == 1
    a = app.hmi.avoided_areas[0]
    assert a[0] < a[2] and a[1] < a[3] and abs((a[0] + a[2]) / 2 - mid[0]) < 0.001

    def inside(route):
        pts = np.asarray(route.points)
        return int(((pts[:, 0] > a[0]) & (pts[:, 0] < a[2]) & (pts[:, 1] > a[1]) & (pts[:, 1] < a[3])).sum())
    assert inside(r0) > 0 and inside(app.route) < inside(r0), (inside(r0), inside(app.route))
    app.hmi_close_all()
    br = fwm.blocked_routes(app)
    t.settle()
    assert br.states["Button_AADel_1"] == "normal"
    t.press(br, "Button_AADel_1")
    app.wait_route()
    assert app.hmi.avoided_areas == []
    app.hmi_stop_guidance()
    app.hmi.destination = None
    app.hmi_close_all()
    # --- off-road vehicle information from Map options
    app.hmi_car_centre()
    t.settle()
    mo = fwm.position_map_options(app)
    t.settle()
    lab = next(n for n in fwm._walk(mo.tree) if n.get("name", "").startswith("Button_Offroad_1_")
               and n.get("cls") == "WLabel")
    assert lab["ForceColor"] == fwm.UNREAL_COLOR and app.hmi_fw.text(232) in lab["Text"]
    assert fwm.UNREAL_NOTE in lab["Text"]
    assert _red_pixels(mo.render_image(), (400, 395, 790, 475)) > 50
    t.press(mo, "Button_Offroad_1")
    off = t.top()
    assert off.screen == "Menu_MAP_OFFROADCARINFO"
    quads = off.extra(800, 480)
    assert quads and quads[0][0].getbbox(), "the canvas content is drawn"
    assert _red_pixels(quads[0][0], (0, 0) + quads[0][0].size) > 20, "its 'the viewer's own' note is red"
    app.hmi_close_all()
    # --- own map: red Setup Map row, import, calibrate, activate, export
    folder = tempfile.mkdtemp()
    pic = Image.new("RGB", (400, 300), (250, 230, 120))
    pic.save(os.path.join(folder, "campus.png"))
    app.hmi.settings["sd_folder"] = folder
    app.hmi.settings.pop("user_map", None)
    sm = fwm.setup_map(app)
    t.settle()
    rows = sm.lists["List_1"]["rows"]
    k = next(r for r, row in enumerate(rows) if row[0].startswith(app.hmi_fw.text(171)))     # "Own map"
    assert sm.lists["List_1"]["colors"].get(k) == fwm.UNREAL_COLOR and fwm.UNREAL_NOTE in rows[k][0]
    sm.handlers["List_1"](k)
    t.settle(5)
    om = t.top()
    assert om.screen == "Menu_MAP_SETUP_USERMAP_MAIN" and om.states["ButtonCalibrate_1"] == "disabled"
    t.press(om, "ButtonImportMap_1")
    il = t.top()
    assert il.screen == "Menu_MAP_SETUP_USERMAP_SD_IMPORT_SEL" and il.lists["List_1"]["rows"] == ["campus.png"]
    il.handlers["List_1"](0)
    t.settle(1)
    assert t.screens()[-1] == "Overlay_PO_MAP_SETUP_USERMAP_SD_IMPORT_WAIT", t.screens()
    wait_gone(t, "Overlay_PO_MAP_SETUP_USERMAP_SD_IMPORT_WAIT")
    assert t.screens()[-1] == "Overlay_PO_MAP_SETUP_USERMAP_SD_IMPORT_COMPLETE"
    t.press(t.top(), "Button1_1")
    um = app.hmi.settings["user_map"]
    assert um["name"] == "campus" and os.path.exists(um["path"]) and um["size"] == "400 x 300"
    assert "campus" in om.texts["Text_2"] and om.states["ButtonCalibrate_1"] == "normal"
    t.press(om, "ButtonCalibrate_1")
    cal = t.top()
    assert cal.screen == "Menu_MAP_SETUP_USERMAP_CALIBRATE_MAIN"
    for key, button, (tx, ty), (plon, plat) in (("p1", "ButtonCalibrate1_1", (100, 80), (lon, lat + 0.003)),
                                                  ("p2", "ButtonCalibrate2_1", (300, 220), (lon + 0.004, lat))):
        t.press(cal, button)
        assert t.screens()[-1] == "Overlay_PO_MAP_SETUP_USERMAP_CALIBRATE_HINT"
        t.press(t.top(), "Button1_1")
        sel = t.top()
        assert sel.screen == "Menu_MAP_SETUP_USERMAP_CALIBRATE_SELECT_POINT"
        base = min(800.0 / 400, 405.0 / 300)
        ox, oy = (800 - 400 * base) / 2.0, 75 + (405 - 300 * base) / 2.0
        sel.dispatch(ox + tx * base, oy + ty * base)
        assert abs(sel.cursor["px"] - tx) < 1 and abs(sel.cursor["py"] - ty) < 1, sel.cursor
        t.press(sel, "OK_Button_1")
        gd = t.top()
        assert gd.screen == "Menu_MAP_SETUP_USERMAP_CALIBRATE_GPS_DATA"
        gd.values.update(lon=plon, lat=plat)
        t.press(gd, "ButtonOK_1")
        assert app.hmi.settings["user_map"][key]["lon"] == round(plon, 6)
    cal = t.top()
    assert cal.texts["Text_2"] == app.hmi_fw.text(206) and cal.texts["Text_3"] == app.hmi_fw.text(206)
    t.press(cal, "ButtonAccept_1")
    om = t.top()
    t.press(om, "ButtonActive_1")
    assert um["active"] is True
    img, to_lonlat = app.user_map_transform()
    assert abs(to_lonlat(100, 80)[0] - lon) < 1e-6 and abs(to_lonlat(300, 220)[1] - lat) < 1e-6
    app.hmi_close_all()
    app.hmi_show_on_map(lon + 0.002, lat + 0.0015)
    t.settle()
    assert app.canvas._render_data.get("user_map") is not None, "the own map is drawn on the map"
    om = fwm.own_map(app)
    t.settle()
    t.press(om, "ButtonExportMap_1")
    wait_gone(t, "Overlay_PO_MAP_SETUP_USERMAP_SD_EXPORT_WAIT")
    assert t.screens()[-1] == "Overlay_PO_MAP_SETUP_USERMAP_SD_EXPORT_COMPLETE"
    assert os.path.exists(os.path.join(folder, "campus.calib.json"))
    app.hmi.settings.pop("user_map", None)
    app.hmi.settings.pop("sd_folder", None)
    app.hmi_close_all()
    app.hmi_car_centre()
    t.settle()
    log("button not in firmware, red: avoided areas (2 corners, route around, delete), off-road vehicle information, "
        "own map (import, 2-point calibration, active on the map, export) -- OK")


def check_keyboard_layouts(t):
    """Speller keys that switch layouts, as the .alf names them: Shift (upper
    / lower), "$..% 0..9" (special characters), "A-Z" back, Latin / Cyrillic."""
    app = t.app
    app.hmi_close_all()
    got = []
    sp = fwm.text_speller(app, "Menu_NAV_EDIT_TOUR_NAME", "", got.append)
    t.settle()

    def key(pred):
        keys = fwm._keyboard(app, sp.keyboard)
        return "Key_%d" % next(i for i, k in enumerate(keys) if not k["sub"] and pred(k))

    def tap(pred):
        sp.handlers[key(pred)]()
        t.settle(2)
    assert sp.keyboard == "Free_Upper_Latin"
    tap(lambda k: k.get("target") == "Free_Lower_Latin")            # Shift
    assert sp.keyboard == "Free_Lower_Latin"
    tap(lambda k: k["value"] == "a")
    tap(lambda k: k.get("target") == "SpecialChar_Free")            # "$..% 0..9"
    assert sp.keyboard == "SpecialChar_Free"
    tap(lambda k: k["value"] == "1")
    tap(lambda k: k["value"] == fwm.LETTERS_KEY)                    # "A-Z" back
    assert sp.keyboard == "Free_Lower_Latin", sp.keyboard
    tap(lambda k: k.get("target") == "Free_Lower_Cyrillic")         # Latin -> Cyrillic
    assert sp.keyboard == "Free_Lower_Cyrillic"
    tap(lambda k: k["value"] == "ж")
    assert sp.typed[0] == "a1ж", sp.typed
    tap(lambda k: k["template"].startswith("ButtonOK"))
    assert got == ["a1ж"], got
    app.hmi_close_all()
    log("keyboard layouts: Shift -> lower, $..% -> special characters, A-Z back, Latin -> Cyrillic, typed 'a1ж' -- OK")


def check_extras_and_lanes(t):
    """The map bar's Extras push-up (GUI_PushUp_Dynamic_Map) and the lane
    guidance switch (Nav_Guidance_LaneGuidanceState)."""
    app = t.app
    app.hmi_close_all()
    app.hmi_car_centre()
    t.settle()
    lon, lat = SOFIA
    st = app.hmi.settings
    st.pop("lane_guidance", None)
    assert fwm.lane_guidance_on(app), "on by default"
    pu = fwm.map_extras(app)
    t.settle()
    assert pu.screen == "GUI_PushUp_Dynamic_Map"
    rows = pu.lists["PushUpList_9"]["rows"]
    tx = app.hmi_fw.text
    assert rows == [(tx(174), tx(140)), (tx(177),), (tx(172), tx(173)), (tx(176), tx(175))], rows
    bs = pu.lists["PushUpList_9"]["button_states"]
    assert bs[2]["Element2_2"] == "checked" and bs[1]["Element1_32"] == "disabled"
    # the rows' buttons are where the firmware puts them, each with its event
    evs = {h[1] for h in pu.hotspots if isinstance(h[0], tuple)}
    assert {"MAP_ControlBar_XTRA_DN", "Dark_Button", "MAP_ControlBar_XTRA_Splitscreen",
            "MAP_ControlBar_XTRA_Lane_Guidance", "MAP_ControlBar_XTRA_Destination_View",
            "MAP_ControlBar_XTRA_POI"} <= evs, evs
    spot = next(h for h in pu.hotspots if h[1] == "MAP_ControlBar_XTRA_Lane_Guidance")
    pu.dispatch(spot[2] + spot[4] / 2.0, spot[3] + spot[5] / 2.0)
    t.settle(3)
    assert st["lane_guidance"] is False and not fwm.lane_guidance_on(app)
    assert pu.lists["PushUpList_9"]["button_states"][2]["Element2_2"] == "normal"
    pu.dispatch(spot[2] + spot[4] / 2.0, spot[3] + spot[5] / 2.0)
    t.settle(3)
    assert fwm.lane_guidance_on(app)
    split0 = bool(st.get("split_screen"))
    spot = next(h for h in pu.hotspots if h[1] == "MAP_ControlBar_XTRA_Splitscreen")
    pu.dispatch(spot[2] + spot[4] / 2.0, spot[3] + spot[5] / 2.0)
    t.settle(3)
    assert bool(st.get("split_screen")) != split0
    pu.dispatch(spot[2] + spot[4] / 2.0, spot[3] + spot[5] / 2.0)
    t.settle(3)
    pu.on_background_tap(400, 450)
    t.settle(3)
    assert not pu.winfo_exists(), "a tap outside closes it"
    # the plate: only with guidance on the route; a tap asks to switch off
    end = time.time() + 10
    while not fwm.map_bar_open(app) and time.time() < end:
        t.settle(5)
    bar = next(w.map_bar for w in app.hmi_widgets if getattr(w, "map_bar", None) is not None)
    assert not fwm.lane_guidance_shown(app), "no guidance, no plate"
    app.hmi_go_to_destination(hmi.HmiState.entry("LANE DEST", lon + 0.03, lat), ask=False)
    app.wait_route()
    assert app.route is not None, dict(busy=app._route_busy, again=app._route_again,
                                       refining=getattr(app, "_route_refining", None),
                                       guidance=app.hmi.guidance, dest=app.hmi.destination,
                                       status=app.status_var.get())
    # the car on the route (its start), so guidance is on the route
    app.center_lon, app.center_lat = app.route.point_at(0.0)[:2]
    app._route_off_since = None
    t.settle(5)
    assert fwm.lane_guidance_shown(app), (app.hmi.guidance, app.route is not None, app._route_off_since)
    real_info = app.guidance_info
    app.guidance_info = lambda: dict(real_info(), lanes=[16, 16 | 1024, 4])
    bar._lanes_shown = None
    bar._update_lanes()
    r = app._lane_plate_rect
    assert r, "the plate is shown"
    fwm.map_clicked(app, (r[0] + r[2]) / 2, (r[1] + r[3]) / 2)
    t.settle(3)
    assert t.screens()[-1] == "Overlay_PO_MAP_PU_LANEGUIDANCE", t.screens()
    t.press(t.top(), "Button1_1")
    assert not fwm.lane_guidance_on(app) and app._lane_plate_rect is None, "switched off, plate gone"
    fwm.set_lane_guidance(app, True)
    end = time.time() + 5        # a map bar closed by a screen change just now redraws it when it is back
    while not app._lane_plate_rect and time.time() < end:
        t.settle(3)
    assert app._lane_plate_rect, "back on"
    app.guidance_info = real_info
    app.hmi_stop_guidance()
    app.hmi.destination = None
    bar._lanes_shown = None
    bar._update_lanes()
    app.hmi_close_all()
    log("Extras: firmware push-up (Day/night | Display off, Change position greyed, Split-screen | Lane guidance, "
        "Destination view | POI selection); lane guidance switch on by default, plate only on the route, "
        "tap -> 'Switch off lane guidance?' -- OK")


def check_poi_select(t):
    """Menu_MAP_SETUP_POI_SELECT: POI.DB3's VW category tree as a browser
    (groups open, categories tick), at most 10, the map draws only them."""
    app = t.app
    app.hmi_close_all()
    t.settle()
    st = app.hmi.settings
    st.pop("poi_categories", None)
    cats, root = fwm.poi_category_tree(app)
    # names as the unit shows them: POI.DB3's English translations of its base names
    assert cats[root]["base_name"] == "main vw" and cats[root]["name"] == "Main VW", cats[root]
    assert fwm.poi_partition_filter(app) is None, "never changed: every category drawn"
    # Setup Map "Select map details" is a push row (VWPushButton template) opening it
    sp = fwm.setup_map(app)
    t.settle()
    t.press(sp, ("List_1", 2))
    p = t.top()
    assert p.screen == "Menu_MAP_SETUP_POI_SELECT", t.screens()
    names = [r.get("LabelText_2") or r.get("LabelText_3") for r in p.lists["Browser_1"]["rows"]]
    assert names[:3] == ["Categories (alphabetical)", "Car and travel", "Dining and shopping"], names
    assert "All categories" not in names, "a search entry, not a map category"
    assert p.states["Up_Button_1"] == "disabled", "the root has no Up"
    empty_icons = p.render_image().crop((30, 412, 64, 451))
    t.press(p, "Button_DeselectAll_1")
    assert st["poi_categories"] == [] and fwm.poi_partition_filter(app) == set()
    app._redraw()
    t.settle()
    assert not app._rendered_pois, "nothing selected: no POIs on the map"
    # into "Car and travel", tick petrol stations ("gas station")
    t.press(p, ("Browser_1", names.index("Car and travel")))
    assert p.states["Up_Button_1"] == "normal"
    rows = p.lists["Browser_1"]["rows"]
    k = next(r for r, row in enumerate(rows) if row.get("LabelText_3") == "Petrol stations")
    assert rows[k]["LabelCanvas_2"] is not None, "the category's POI icon"
    p.set_content(lists={"Browser_1": dict(p.lists["Browser_1"], offset=(k // 4) * 4)})
    t.press(p, ("Browser_1", k))
    gas = next(c for c, v in cats.items() if v["base_name"] == "gas station")
    assert st["poi_categories"] == [gas] and p.lists["Browser_1"]["states"].get(k) == "checked"
    assert fwm.poi_partition_filter(app) == set(cats[gas]["partitions"])
    assert len(p.lists["ListIcon_1"]["rows"]) == 1
    assert p.render_image().crop((30, 412, 64, 451)).tobytes() != empty_icons.tobytes(), "its icon in the row"
    app._redraw()
    t.settle()
    assert all(q["partition_id"] in cats[gas]["partitions"] for q in app._rendered_pois)
    # nine more from "all vw", then the 11th: the firmware's "maximum reached"
    t.press(p, "Up_Button_1")
    t.press(p, ("Browser_1", 0))
    rows = p.lists["Browser_1"]["rows"]
    free = [r for r, row in enumerate(rows) if row.get("LabelText_3") != "Petrol stations"]
    for r in free[:9]:
        p.set_content(lists={"Browser_1": dict(p.lists["Browser_1"], offset=(r // 4) * 4)})
        t.press(p, ("Browser_1", r))
    assert len(st["poi_categories"]) == fwm.POI_SELECT_MAX
    r = free[9]
    p.set_content(lists={"Browser_1": dict(p.lists["Browser_1"], offset=(r // 4) * 4)})
    t.press(p, ("Browser_1", r))
    assert t.screens()[-1] == "Overlay_PO_MAP_SETUP_POI_SELECT_FULL", t.screens()
    assert len(st["poi_categories"]) == fwm.POI_SELECT_MAX
    t.press(t.top(), "Button1_1")
    p.set_content(lists={"Browser_1": dict(p.lists["Browser_1"], offset=(free[0] // 4) * 4)})
    t.press(p, ("Browser_1", free[0]))      # untick one: room again
    assert len(st["poi_categories"]) == fwm.POI_SELECT_MAX - 1
    t.press(p, "Close_Button_1")
    assert not p.winfo_exists()
    app.hmi_close_all()
    # Extras "POI" opens the same browser
    end = time.time() + 10
    while not fwm.map_bar_open(app) and time.time() < end:
        t.settle(5)
    pu = fwm.map_extras(app)
    t.settle()
    spot = next(h for h in pu.hotspots if h[1] == "MAP_ControlBar_XTRA_POI")
    pu.dispatch(spot[2] + spot[4] / 2.0, spot[3] + spot[5] / 2.0)
    t.settle(3)
    assert t.top().screen == "Menu_MAP_SETUP_POI_SELECT", t.screens()
    app.hmi_close_all()
    st.pop("poi_categories", None)
    app.hmi.save()
    app._redraw()
    t.settle()
    log("POI selection: VW category tree browser (groups / ticked categories with icons, Up, Deselect all), "
        "10 at most -> 'maximum number of categories' pop-up, the map draws only the chosen ones; "
        "from Setup Map and Extras -- OK")


# ----------------------------------------------------- personal POIs (SD card)

def _morton(lon, lat):
    """Poi_BaseAttributes.Coordinate of (lon, lat) (poi_db_reader.
    decode_coordinate()'s inverse: x even bits, y odd bits)."""
    x = int(round((lon + 180.0) / 360.0 * 2 ** 32)) & 0xFFFFFFFF
    y = int(round((lat + 180.0) / 360.0 * 2 ** 32)) & 0xFFFFFFFF
    u = 0
    for i in range(32):
        u |= ((x >> i) & 1) << (2 * i) | ((y >> i) & 1) << (2 * i + 1)
    return u - (1 << 64) if u >= 1 << 63 else u


def make_personal_poi_db(path, name, created, categories, icon):
    """A personal POI database in POI.DB3's schema: `categories` [(base
    name, English name, [(poi name, lon, lat), ...])], every category with
    the same icon (`icon`: a poi_icons entry), no category tree, no
    Poi_Relation."""
    import sqlite3
    c = sqlite3.connect(path)
    c.executescript("""
        CREATE TABLE DatabaseAttribute (DatabaseAttribute_ID integer primary key, Category text, Name text,
                                        Value text, Comment text);
        CREATE TABLE String_BaseAttributes (String_ID integer primary key, Value text);
        CREATE TABLE Language_BaseAttributes (Language_ID integer primary key, IsoLanguageCode text,
                                              Language_String_ID integer);
        CREATE TABLE String_TranslationString_Relation (String_ID integer, Language_ID integer,
                                                        Translation_String_ID integer);
        CREATE TABLE Category_BaseAttributes (Category_ID integer primary key, Name_String_ID integer,
                                              Icon_ID integer, sortorder integer, brand integer);
        CREATE TABLE Category_ParentCategory_Relation (Category_ID integer, Parent_Category_ID integer);
        CREATE TABLE PoiPartition_BaseAttributes (PoiPartition_ID integer primary key, Icon_ID integer,
                                                  LpgAvailable integer, MapZoomLevel integer,
                                                  MapPriority integer, AlertDistance integer);
        CREATE TABLE PoiPartition_Category_Relation (PoiPartition_ID integer, Category_ID integer);
        CREATE TABLE Poi_BaseAttributes (Poi_ID integer primary key, PoiPartition_ID integer, Coordinate integer,
                                         Name_String_ID integer, Name text, PhoneNumber text);
        CREATE TABLE Image_ImageBlob_Relation (Image_ID integer, ImageBlob_ID integer, ImageSet_ID integer);
        CREATE TABLE ImageBlob_BaseAttributes (ImageBlob_ID integer primary key, X integer, Y integer,
                                               W integer, H integer, HotSpotX integer, HotSpotY integer,
                                               ImageData blob);
    """)
    n_poi = sum(len(p) for _b, _e, p in categories)
    for k, (key, value) in enumerate([("id", "PPOI_TEST"), ("DatabaseName", name), ("DateCreatedIso", created),
                                      ("CountCategories", str(len(categories))), ("CountPoi", str(n_poi))]):
        c.execute("INSERT INTO DatabaseAttribute VALUES (?, 'database', ?, ?, NULL)", (k + 1, key, value))
    c.execute("INSERT INTO Language_BaseAttributes VALUES (2, 'en', NULL)")
    c.execute("INSERT INTO ImageBlob_BaseAttributes VALUES (1, 0, 0, ?, ?, ?, ?, ?)",
              (icon["w"], icon["h"], icon["hotspot_x"], icon["hotspot_y"], icon["png_bytes"]))
    c.execute("INSERT INTO Image_ImageBlob_Relation VALUES (1, 1, 1)")
    sid, pid = 1, 1
    for cid, (base, en, pois) in enumerate(categories, start=1):
        c.execute("INSERT INTO String_BaseAttributes VALUES (?, ?)", (sid, base))
        c.execute("INSERT INTO String_BaseAttributes VALUES (?, ?)", (sid + 1, en))
        c.execute("INSERT INTO String_TranslationString_Relation VALUES (?, 2, ?)", (sid, sid + 1))
        c.execute("INSERT INTO Category_BaseAttributes VALUES (?, ?, 1, ?, 255)", (cid, sid, cid))
        c.execute("INSERT INTO PoiPartition_BaseAttributes VALUES (?, 1, 0, 200000, 255, 0)", (cid,))
        c.execute("INSERT INTO PoiPartition_Category_Relation VALUES (?, ?)", (cid, cid))
        sid += 2
        for poi_name, lon, lat in pois:
            c.execute("INSERT INTO Poi_BaseAttributes VALUES (?, ?, ?, NULL, ?, NULL)",
                      (pid, cid, _morton(lon, lat), poi_name))
            pid += 1
    c.commit()
    c.close()


def _press_row(t, p, name, r):
    """Scroll list / browser `name` to the page holding row `r`, press it."""
    node = viewer.fwm.hfw.find_node(p.tree, name)
    pm = next((c for c in node.get("children", []) if c.get("cls") == "VWListLayoutFixPositions"), {})
    page = len(pm.get("AnchorsY") or [1]) or 1
    p.set_content(lists={name: dict(p.lists[name], offset=(r // page) * page)})
    t.press(p, (name, r))


def _wait_copy(t):
    end = time.time() + 30
    while getattr(t.app, "ppoi_copy", None) is not None and time.time() < end:
        t.settle(3)
    assert getattr(t.app, "ppoi_copy", None) is None, "the copy finished"


def check_personal_poi(t):
    """Setup Navigation "My points of interest (Personal POI)": the SD
    card's PersonalPOI databases (list, details, import with progress and
    the "replace" hint), the imported POIs on the map (Select POI source,
    its "level contains POI from" pop-up), in the POI search, Delete."""
    app = t.app
    app.hmi_close_all()
    t.settle()
    st = app.hmi.settings
    lon, lat = SOFIA
    sd = tempfile.mkdtemp()
    os.makedirs(os.path.join(sd, "PersonalPOI"))
    icon = next(iter(app.data.poi_icons.values()))
    make_personal_poi_db(os.path.join(sd, "PersonalPOI", "MYPOIS.db3"), "MY POIS", "2026-12-01",
                         [("my cafes", "My cafés", [("CAFE ONE", lon + 0.0004, lat + 0.0002),
                                                    ("CAFE TWO", lon - 0.0005, lat - 0.0003)]),
                          ("friends", "Friends", [("ANNA", lon + 0.0008, lat - 0.0006)])], icon)
    make_personal_poi_db(os.path.join(sd, "PersonalPOI", "OTHER.db3"), "OTHER POIS", "2026-11-02",
                         [("shops", "Shops", [("SHOP", lon, lat)])], icon)
    open(os.path.join(sd, "PersonalPOI", "notes.txt"), "w").close()     # not a database
    st["sd_folder"] = sd
    dbs = viewer.poidb.personal_poi_databases(sd)
    assert [d["name"] for d in dbs] == ["MY POIS", "OTHER POIS"] and dbs[0]["pois"] == "3", dbs
    assert app.personal_poi_installed() is None
    # Setup Navigation's NAV_PERSONAL_POI row, named like the screen's title
    sn = fwm.setup_nav(app)
    t.settle()
    title = fwm._title_text(app, "Menu_NAV_SETUP_POI_MAIN")
    assert title == "My points of interest (Personal POI)", title
    r = sn.lists["List_1"]["rows"].index((title,))
    _press_row(t, sn, "List_1", r)
    main = t.top()
    assert main.screen == "Menu_NAV_SETUP_POI_MAIN", t.screens()
    assert main.lists["List_1"]["rows"] == ["Import database"] and not main.lists["List_1"]["states"]
    # Import database: two on the card -> "Select database:", then the chosen one
    t.press(main, ("List_1", 0))
    lst = t.top()
    assert lst.screen == "Menu_NAV_SETUP_POI_COPY_LIST" and lst.lists["List_1"]["rows"] == ["MY POIS", "OTHER POIS"]
    t.press(lst, ("List_1", 0))
    cm = t.top()
    assert cm.screen == "Menu_NAV_SETUP_POI_COPY_MAIN", t.screens()
    assert cm.texts["Text_1"] == "Name: MY POIS\nCreation date: 2026-12-01", cm.texts
    t.press(cm, "Button_Ok_1")
    assert "Overlay_PO_NAV_SETUP_POI_COPY_PROGRESS" in t.screens() or app.ppoi_copy is None, t.screens()
    _wait_copy(t)
    assert t.screens()[-1] == "Overlay_PO_NAV_SETUP_POI_COPY_FINISHED", t.screens()
    assert t.top().texts["Text_1"].startswith("Database MY POIS\nsuccessfully imported."), t.top().texts
    t.press(t.top(), "Button1_1")
    inst = app.personal_poi_installed()
    assert inst and os.path.basename(inst) == "MYPOIS.db3" and inst.startswith(app.personal_poi_folder())
    assert app.data.ppoi_ready and len(app.data.ppoi_cache["poi_id"]) == 3
    assert app.data.ppoi_cache["categories"][1]["name"] == "My cafés", "translated, like POI.DB3's"
    assert main.lists["List_1"]["rows"] == ["Import database", "MY POIS"], main.lists["List_1"]["rows"]
    # the progress bar: firmware background, filled from the left with the value
    prog = fwm.FwOverlay(app, "Overlay_PO_NAV_SETUP_POI_COPY_PROGRESS", [(0, 0, 800, 480)],
                         texts={"ProgressBar_1": 0.0})
    empty = prog.render_image().crop((38, 345, 762, 385)).tobytes()
    prog.set_content({"ProgressBar_1": 1.0})
    full = prog.render_image().crop((38, 345, 762, 385)).tobytes()
    prog.destroy()
    assert empty != full, "the bar fills"
    # the installed database's row: details / Delete
    t.press(main, ("List_1", 1))
    pu = t.top()
    assert getattr(pu, "is_pushup", False)
    t.press(pu, "PushUp_0")
    det = t.top()
    assert det.screen == "Menu_NAV_SETUP_POI_LIST_DETAILS", t.screens()
    assert det.texts["Text_1"] == ("Database: MY POIS\nCreation date: 2026-12-01\nNumber of categories: 2\n"
                                   "Number of points of interest: 3"), det.texts
    assert "MY POIS details" in det.texts.values(), det.texts
    t.press(det, "Button_Ok_1")
    # importing again: the "already exists" hint, then the one it overwrites
    t.press(main, ("List_1", 0))
    assert t.screens()[-1] == "Overlay_PO_NAV_SETUP_POI_COPY_HINT", t.screens()
    t.press(t.top(), "Button1_1")
    lst = t.top()
    t.press(lst, ("List_1", 1))
    cm = t.top()
    assert cm.texts["Text_1"] == ("Name: OTHER POIS\nCreation date: 2026-11-02\n\nOverwrite existing database:\n"
                                  "Name: MY POIS\nCreation date: 2026-12-01"), cm.texts
    cm.destroy()
    lst.destroy()
    # the map's POI level: Setup Map's red "Select POI source" row
    app.hmi_close_all()
    st.pop("poi_categories", None)
    st.pop("poi_source", None)
    sm = fwm.setup_map(app)
    t.settle()
    rows = sm.lists["List_1"]["rows"]
    r = next(k for k, row in enumerate(rows) if row[0].startswith("Select POI source"))
    assert sm.lists["List_1"]["colors"].get(r) == fwm.UNREAL_COLOR, "a row the unit doesn't have"
    _press_row(t, sm, "List_1", r)
    src = t.top()
    assert src.screen == "Menu_MAP_SETUP_POI_SOURCE" and src.lists["List_1"]["rows"] == ["EDB", "MY POIS"]
    t.press(src, ("List_1", 1))
    assert t.screens()[-1] == "Overlay_PO_MAP_SETUP_POI_SOURCE_CHANGED", t.screens()
    txt = t.top().texts["Text_1"]
    assert "from: EDB" in txt and "MY POIS as selected" in txt, txt
    t.press(t.top(), "Button1_1")
    assert fwm.poi_source(app) == "personal" and st["poi_categories"] == []
    assert fwm.poi_partition_filter(app) == set() and fwm.poi_partition_filter(app, "personal") is None
    app.hmi_close_all()
    app.hmi_show_on_map(lon, lat)
    t.settle()
    app._redraw()
    t.settle()
    shown = app._rendered_pois
    assert shown and all(q.get("source") == "personal" for q in shown), shown[:3]
    assert {q["name"] for q in shown} <= {"CAFE ONE", "CAFE TWO", "ANNA"}, shown
    # the browser now lists the personal database's categories
    ps = fwm.poi_select(app)
    t.settle()
    names = [row.get("LabelText_3") for row in ps.lists["Browser_1"]["rows"]]
    assert names == ["Friends", "My cafés"], names
    app.hmi_close_all()
    # POI search: its category browser ends with the personal database
    got = []
    br = fwm.poi_category_browser(app, got.append)
    t.settle()
    top_rows = br.lists["Browser_1"]["rows"]
    assert top_rows[0].get("LabelText_2") == "All categories" and top_rows[-1].get("LabelText_2") == "MY POIS"
    _press_row(t, br, "Browser_1", len(top_rows) - 1)
    _press_row(t, br, "Browser_1", 1)
    assert got and got[0]["source"] == "personal" and got[0]["name"] == "My cafés", got
    pl = fwm.poi_location(app, lon, lat, "TEST AREA")
    pl.poi_state["category"] = got[0]
    t.press(pl, "Button_OK_1")
    wait = t.top()
    assert wait.screen == "Overlay_PO_NAV_DEST_INPUT_POI_SEARCH_WAIT", t.screens()
    assert '"My cafés"' in wait.texts["Text_1"] and "results: 2" in wait.texts["Text_1"], wait.texts
    t.press(wait, "Button1_1")
    res = t.top()
    assert res.screen == "Menu_NAV_SELECT_POIDEST_LIST", t.screens()
    assert [x.split("   ")[0] for x in res.lists["List_1"]["rows"]] == ["CAFE ONE", "CAFE TWO"]
    app.hmi_close_all()
    # Delete: the hard disk's database goes, the level holds POI.DB3 again
    main = fwm.personal_poi_main(app)
    t.settle()
    t.press(main, ("List_1", 1))
    t.press(t.top(), "PushUp_1")
    assert t.screens()[-1] == "Overlay_PO_NAV_SETUP_POI_DELETE_ALL", t.screens()
    t.press(t.top(), "Button1_1")
    assert app.personal_poi_installed() is None and not app.data.ppoi_ready
    assert fwm.poi_source(app) == "standard" and fwm.poi_partition_filter(app) is None
    assert main.lists["List_1"]["rows"] == ["Import database"]
    # no PersonalPOI databases on the card: Import is greyed
    st["sd_folder"] = tempfile.mkdtemp()
    main.refresh_state()
    assert main.lists["List_1"]["states"] == {0: "disabled"}
    app.hmi_close_all()
    st.pop("sd_folder", None)
    app.hmi.save()
    app._redraw()
    t.settle()
    log("personal POIs: SD PersonalPOI databases (list, details, import with progress, replace hint), "
        "the map's POI source and its 'level contains POI from' pop-up, POI search, delete -- OK")


def check_poi_search_screens(t):
    """POI search: Category -> the category browser (Menu_NAV_DEST_INPUT_
    POI_CATEGORY_MAIN), Search -> Overlay_PO_NAV_DEST_INPUT_POI_SEARCH_WAIT
    (category, count, radius; Results), nothing found -> _POI_NOTFOUND."""
    app = t.app
    app.hmi_close_all()
    t.settle()
    lon, lat = SOFIA
    pl = fwm.poi_location(app, lon, lat, "TEST AREA")
    t.settle()
    t.press(pl, "Button_Category_1")
    br = t.top()
    assert br.screen == "Menu_NAV_DEST_INPUT_POI_CATEGORY_MAIN", t.screens()
    rows = br.lists["Browser_1"]["rows"]
    assert rows[0].get("LabelText_2") == "All categories" and br.states["Up_Button_1"] == "disabled"
    names = [row.get("LabelText_2") or row.get("LabelText_3") for row in rows]
    _press_row(t, br, "Browser_1", names.index("Car and travel"))
    assert br.states["Up_Button_1"] == "normal"
    rows = br.lists["Browser_1"]["rows"]
    k = next(r for r, row in enumerate(rows) if row.get("LabelText_3") == "Petrol stations")
    assert rows[k]["LabelCanvas_2"] is not None
    _press_row(t, br, "Browser_1", k)
    assert not br.winfo_exists() and pl.texts["Text_1"] == "Petrol stations", pl.texts
    t.press(pl, "Button_OK_1")
    wait = t.top()
    assert wait.screen == "Overlay_PO_NAV_DEST_INPUT_POI_SEARCH_WAIT", t.screens()
    assert wait.texts["Text_1"].startswith('Search for POIs in\n"Petrol stations"\nresults: '), wait.texts
    t.press(wait, "Button1_1")
    res = t.top()
    assert res.screen == "Menu_NAV_SELECT_POIDEST_LIST" and res.lists["List_1"]["rows"], t.screens()
    cats, _root = fwm.poi_category_tree(app, "standard")
    gas = next(c for c, v in cats.items() if v["base_name"] == "gas station")
    assert all(r["partition_id"] in cats[gas]["partitions"] for r in wait.results)
    app.hmi_close_all()
    # far out at sea: nothing within the largest radius
    pl = fwm.poi_location(app, -30.0, 0.0, "TEST AREA")
    t.settle()
    t.press(pl, "Button_OK_1")
    assert t.screens()[-1] == "Overlay_PO_NAV_DEST_INPUT_POI_NOTFOUND", t.screens()
    app.hmi_close_all()
    t.settle()
    log("POI search: category browser (All categories, groups, Up), Search -> 'Search for POIs in ...' pop-up "
        "with Results, nothing found -> NOTFOUND pop-up -- OK")


def check_poi_wait_and_no_disc(t):
    """While the POI data loads: Overlay_PO_WAITING_POI / _POI_SETUP /
    _POI_MAP, then the screen; without the map disc the firmware's
    "insert the navigation DVD" notices."""
    app = t.app
    app.hmi_close_all()
    t.settle()
    data = app.data
    lon, lat = SOFIA
    for opener, wait, then in ((lambda: fwm.poi_location(app, lon, lat, "X"), "Overlay_PO_WAITING_POI",
                                "Menu_NAV_DEST_INPUT_POI_LOCATION_MAIN"),
                               (lambda: fwm.poi_select(app), "Overlay_PO_WAITING_POI_SETUP",
                                "Menu_MAP_SETUP_POI_SELECT"),
                               (lambda: fwm.poi_select(app, from_map=True), "Overlay_PO_WAITING_POI_MAP",
                                "Menu_MAP_SETUP_POI_SELECT")):
        data.poi_ready = False
        try:
            opener()
            t.settle(3)
            assert t.screens()[-1] == wait, t.screens()
        finally:
            data.poi_ready = True
        end = time.time() + 5
        while t.screens()[-1] != then and time.time() < end:
            t.settle(3)
        assert t.screens()[-1] == then and wait not in t.screens(), t.screens()
        app.hmi_close_all()
    # the "corridor" notices (no such mode in the viewer) are in the red status list
    for notice in ("Overlay_PO_NAV_CORRIDOR_POI_RESTRICTED", "Overlay_PO_MAP_SETUP_POI_CORRIDOR",
                   "Overlay_PO_NAV_TEMP_CORRIDOR_DEST_INPUT", "Overlay_PO_NAV_ONLY_CORRIDOR",
                   "Overlay_PO_MAP_ONLY_CORRIDOR"):
        assert notice in fwm.SYSTEM_MESSAGES, notice
    t.settle()
    log("POI waiting pop-ups (POI / setup / map) close when the data is ready; the corridor notices are in the "
        "red status list -- OK")


def check_house_numbers(t):
    """City / street follow-up screens after the speller's OK, house numbers
    from eeuz.prd (list for 5 or fewer, else a speller with only possible
    digits), the number placing the destination on its segment."""
    app = t.app
    data = app.data
    app.hmi_close_all()
    t.settle()

    def wait(cond, what, timeout=180):
        end = time.time() + timeout
        while not cond():
            assert time.time() < end, "timed out: " + what
            t.settle(5)
    if not data.address_data_ready:
        app._hmi_load_address_data()
        wait(lambda: data.address_data_ready, "address data")
    dlg = viewer.AddressEntryDialog(app)
    t.settle()
    dlg.values["country"] = "BALGARIA"
    dlg.value_vars["country"].set("BALGARIA")
    sp = dlg._open_speller("city")
    t.settle()
    for ch in "SOFIA":
        sp._on_key(ch)
    sp._on_ok()
    t.settle(10)
    top = t.top()
    assert top.screen == "Menu_NAV_DEST_INPUT_CITY_FOLLOWUP_EU", t.screens()
    assert top.texts["LabelText_1"] == "SOFIA"
    t.press(top, "Button_4_1")                # Finish destination entry
    assert not top.winfo_exists() and t.top().screen == fwm.ADDRESS_SCREEN, t.screens()
    sp = dlg._open_speller("street")
    t.settle()
    for ch in "VITOSHA":
        sp._on_key(ch)
    sp._on_ok()
    t.settle(10)
    fu = t.top()
    assert fu.screen == "Menu_NAV_DEST_INPUT_STREET_FOLLOWUP_EU", t.screens()
    assert fu.texts["LabelText_1"] == "VITOSHA"
    wait(lambda: data.house_numbers_ready, "eeuz.prd house numbers", timeout=300)
    ranges = data.house_number_ranges("BALGARIA", "SOFIA", "VITOSHA")
    nums = fwm.house_numbers(app, dlg.values)
    assert ranges and len(nums) > fwm.HOUSE_NUMBER_LIST_MAX, (ranges[:5], len(nums))
    t.press(fu, "Button_1_1")                 # Enter house number
    t.settle(10)
    sp = t.top()
    assert sp.tree.get("name") == "Menu_NAV_DEST_INPUT_HOUSENUMBER_SPELLER", sp.tree.get("name")
    keys = fwm._keyboard(app, "Numbers")
    key_of = {k["value"]: "Key_%d" % i for i, k in enumerate(keys) if k["value"]}
    ok_key = next("Key_%d" % i for i, k in enumerate(keys) if k["template"].startswith("ButtonOK"))
    assert sp.states[key_of["0"]] == "disabled", "no house number starts with 0"
    assert sp.states[ok_key] == "disabled", "OK only on a house number"
    lo, hi, lon, lat = max(ranges, key=lambda r: r[1] - r[0])
    target = str((lo + hi) // 2)
    for ch in target:
        assert sp.states[key_of[ch]] == "normal", (target, ch)
        t.press(sp, key_of[ch])
    assert sp.states[ok_key] == "normal"
    t.press(sp, ok_key)
    assert dlg.values["number"] == target and t.top().screen == fwm.ADDRESS_SCREEN, t.screens()
    r = data.resolve_address("BALGARIA", "SOFIA", "VITOSHA", target)
    assert r["label"].startswith("VITOSHA %s" % target), r
    hold = [x for x in ranges if x[0] <= int(target) <= x[1]]
    assert (r["lon"], r["lat"]) in [(x[2], x[3]) for x in hold], (r, hold[:3])
    # a street with 5 or fewer numbers: the list
    picked = []
    lp = fwm.house_number_list(app, ["1", "3", "5"], picked.append)
    t.settle()
    assert lp.screen == "Menu_NAV_DEST_INPUT_HOUSENUMBER_LIST"
    t.press(lp, ("List_1", 1))
    assert picked == ["3"] and not lp.winfo_exists()
    dlg.destroy()
    app.hmi_close_all()
    log("house numbers: city / street follow-up after OK (Finish back to Address entry), eeuz.prd ranges for "
        "VITOSHA (%d numbers) in the speller with only possible digits, %s placed on its segment; "
        "list for 5 or fewer -- OK" % (len(nums), target))


def check_list_search(t):
    """Dest. memory (more than 5 entries) and SD vCards: Search -> the list's
    speller, the matching rows, "Show all" / "All"; no match: NOTFOUND."""
    app = t.app
    app.hmi_close_all()
    t.settle()
    saved = list(app.hmi.memory)
    names = ["ALPHA", "BRAVO", "CHARLIE", "DELTA", "ECHO", "FOXTROT", "GOLF ALPHA"]
    app.hmi.memory = [hmi.HmiState.entry(n, SOFIA[0] + 0.001 * k, SOFIA[1]) for k, n in enumerate(names)]
    tx = app.hmi_fw.text

    def type_ok(text):
        sp = t.top()
        keys = fwm._keyboard(app, sp.keyboard if hasattr(sp, "keyboard") else "Free_Upper_Latin")
        for ch in text:
            t.press(sp, "Key_%d" % next(i for i, k in enumerate(keys) if k["value"] == ch))
        t.press(sp, "Key_%d" % next(i for i, k in enumerate(keys) if k["template"].startswith("ButtonOK")))
    lst = fwm.dest_list(app, "memory")
    t.settle()
    lab = fwm._label_of(lst.tree, "Search_Button_1")
    assert "Search_Button_1" not in lst.hidden and lst.texts[lab] == tx(775)
    rows = lst.lists["List_1"]["rows"]
    t.press(lst, "Search_Button_1")
    assert t.top().tree.get("name") == "Menu_NAV_SELECT_DESTMEM_SPELLER", t.top().tree.get("name")
    type_ok("ALPHA")
    shown = lst.lists["List_1"]["rows"]
    assert sorted(shown) == ["ALPHA", "GOLF ALPHA"], shown
    assert lst.texts[lab] == tx(776), "the button now shows all again"
    k = shown.index("GOLF ALPHA")
    t.press(lst, ("List_1", k))
    det = t.top()
    assert det.screen == "Menu_NAV_SELECT_DESTMEM_DETAILS", t.screens()
    assert any("GOLF ALPHA" in str(v) for v in det.texts.values()), det.texts
    det.destroy()
    t.settle()
    t.press(lst, "Search_Button_1")           # Show all
    assert lst.lists["List_1"]["rows"] == rows and lst.texts[lab] == tx(775)
    t.press(lst, "Search_Button_1")
    type_ok("ZULU")
    assert t.screens()[-1] == "Overlay_PO_NAV_SELECT_DESTMEM_NOTFOUND", t.screens()
    app.hmi_close_all()
    app.hmi.memory = app.hmi.memory[:4]
    lst = fwm.dest_list(app, "memory")
    t.settle()
    assert "Search_Button_1" in lst.hidden, "5 or fewer: no Search"
    app.hmi_close_all()
    app.hmi.memory = saved
    log("list search: Dest. memory Search -> its speller, matching rows ('ALPHA' -> 2), 'Show all', "
        "NOTFOUND pop-up, hidden for 5 or fewer -- OK")


def check_split_screen(t):
    """Split-screen contents from its drop-down: compass without a route,
    position map / overview drawn from the tiles, GPS viewer, the
    manoeuvre list with guidance; a tap on the map: its 2D / 3D options."""
    import numpy as np
    app = t.app
    app.hmi_close_all()
    app.hmi_stop_guidance()
    app.hmi.destination = None
    app.hmi_car_centre()
    t.settle()
    st = app.hmi.settings
    st.pop("split_content", None)
    st["split_screen"] = True
    app.hmi_split_screen_changed()
    end = time.time() + 10
    while app._split_screen is None and time.time() < end:
        t.settle(5)
    split = app._split_screen
    assert split is not None, "split screen shown"
    tx = app.hmi_fw.text
    assert split.content() == "COMPASS", "no route: the NAV symbol is not offered, the compass shows"
    assert "Compass_1" in split.ov.shown and "NavSymbol_1" in split.ov.hidden
    dd = split.dropdown()
    t.settle()
    rows = [r["LabelText_2"] for r in dd.lists["DropDownList_1"]["rows"]]
    assert rows == [tx(222), tx(224), tx(226), tx(229), tx(232)], rows
    t.press(dd, ("DropDownList_1", 1))        # Pos. map
    assert st["split_content"] == "POSITION_MAP" and not dd.winfo_exists()
    assert split.ov.texts["LabelTextDropDown_1"] == tx(223)
    img = split._map_image("position")
    a = np.asarray(img.convert("RGB")).reshape(-1, 3)
    assert len(np.unique(a, axis=0)) > 3, "roads and the car on the position map"
    split._tap(200, 220)
    t.settle()
    opt = t.top()
    assert opt.screen == "Menu_MAP_OVERALLMAP_OPT", t.screens()
    t.press(opt, "Button_3")
    assert st["split_map_view"] == "3D" and opt.states["Button_3"] == "selected"
    t.press(opt, "Button_4")
    assert st["split_map_view"] == "2D"
    opt.destroy()
    t.settle()
    st["split_content"] = "GPS_VIEWER"
    split.show()
    assert split.ov.texts["Latetude_1"].strip() and "GPSViewer_1" in split.ov.shown
    # guidance: NAV symbol and the manoeuvre list are offered
    lon, lat = SOFIA
    app.hmi_go_to_destination(hmi.HmiState.entry("SPLIT DEST", lon + 0.03, lat), ask=False)
    app.wait_route()
    assert app.route is not None
    ids = [i[0] for i in fwm.split_items(app)]
    assert ids[:2] == ["NAV_SYMBOL", "MANEUVER_LIST"], ids
    st["split_content"] = "MANEUVER_LIST"
    split = app._split_screen or split
    split.show()
    rows = split.ov.lists["List_2"]["rows"]
    assert rows and rows[0]["LabelText_1_2"] and rows[0]["LabelBitmap_10"] is not None, rows[:1]
    st["split_content"] = "OVERALL_MAP"
    split.show()
    assert split._map_image("overview") is not None
    app.hmi_stop_guidance()
    app.hmi.destination = None
    st.pop("split_content", None)
    st.pop("split_map_view", None)
    st["split_screen"] = False
    app.hmi.save()
    app.hmi_split_screen_changed()
    app.hmi_close_all()
    t.settle()
    log("split screen: drop-down contents (compass / pos. map / overview / GPS viewer / off-road; NAV symbol and "
        "manoeuvre list with guidance), split maps drawn from the tiles, tap -> 2D / 3D options -- OK")


def check_wp_editing(t):
    """Waypoint tours: Route push-up (Record / Edit), the tour plan with
    its row Options (Show on map, Delete, Move, Add, Rename), the tour
    memory (Edit: details / delete / rename) and manual recording."""
    app = t.app
    app.hmi_close_all()
    t.settle()
    tx = app.hmi_fw.text
    lon, lat = SOFIA
    saved = (app.hmi.wp_mode, list(app.hmi.wp_tours), app.wp_tour)
    app.hmi.wp_mode = True
    tour = {"name": "EDIT ME", "points": [{"lon": lon + 0.01 * k, "lat": lat} for k in range(3)]}
    app.hmi.wp_tours = [tour]
    app.wp_tour = tour

    def options(panel, r):
        spot = next(h for h in panel.hotspots if h[0] == ("List_1", r) and h[1] == "GenericButton")
        panel.dispatch(spot[2] + spot[4] / 2.0, spot[3] + spot[5] / 2.0)
        t.settle(5)
        return t.top()

    def type_ok(text):
        sp = t.top()
        keys = fwm._keyboard(app, sp.keyboard)
        dele = "Key_%d" % next(i for i, k in enumerate(keys) if k["template"].startswith("ButtonDel"))
        for _ in range(len(sp.typed[0])):     # the old name first
            t.press(sp, dele)
        for ch in text:
            t.press(sp, "Key_%d" % next(i for i, k in enumerate(keys) if k["value"] == ch))
        t.press(sp, "Key_%d" % next(i for i, k in enumerate(keys) if k["template"].startswith("ButtonOK")))
    pu = fwm.wp_tour_menu(app)
    t.settle()
    assert pu.states.get("PushUp_1") != "disabled", "Edit waypoint tour with a tour loaded"
    pu.destroy()
    tp = fwm.wp_tour_plan(app)
    t.settle()
    assert tp.screen == "Menu_NAV_WP_TP_MAIN" and tp.texts["LabelText_1"] == tx(855, "EDIT ME")
    assert len(tp.lists["List_1"]["rows"]) == 3
    dd = options(tp, 0)
    assert dd.screen == "GUI_DropDown_Text23"
    assert [list(r.values())[0] for r in dd.lists["DropDownList_1"]["rows"]] == \
        [tx(903), tx(900), tx(901), tx(899), tx(902)]
    t.press(dd, ("DropDownList_1", 4))        # Rename
    assert t.top().tree.get("name") == "Menu_NAV_WP_WAYPOINT_NAME"
    type_ok("HOME")
    assert tour["points"][0]["name"] == "HOME" and "HOME" in tp.lists["List_1"]["rows"][0]["LabelText_2"]
    dd = options(tp, 0)
    t.press(dd, ("DropDownList_1", 3))        # Add
    new = t.top()
    assert new.screen == "Menu_NAV_WP_WAYPOINT_NEW_MAIN"
    car = app.car_position()
    t.press(new, "Button_Normal_Mode_1")      # Current position
    assert len(tour["points"]) == 4 and abs(tour["points"][1]["lon"] - car[0]) < 1e-5
    last = tour["points"][3]
    dd = options(tp, 3)
    t.press(dd, ("DropDownList_1", 2))        # Move
    assert t.screens()[-1] == "Overlay_PO_NAV_WP_WAYPOINT_MOVE_HINT", t.screens()
    t.press(t.top(), "Button1_1")
    sel = t.top()
    assert sel.screen == "Menu_NAV_WP_WAYPOINT_MOVE_SEL" and len(sel.lists["List_1"]["rows"]) == 3
    t.press(sel, ("List_1", 0))               # after HOME
    assert tour["points"][1] is last, [q.get("name") for q in tour["points"]]
    dd = options(tp, 1)
    t.press(dd, ("DropDownList_1", 1))        # Delete
    assert t.screens()[-1] == "Overlay_PO_NAV_WP_WAYPOINT_DELETE_CONFIRM"
    t.press(t.top(), "Button1_1")
    assert len(tour["points"]) == 3 and last not in tour["points"]
    t.press(tp, ("List_1", 0))                # a row: on the map
    assert t.screens()[-1] == "Menu_NAV_WP_TP_MAP", t.screens()
    app.hmi_close_all()
    # tour memory
    mm = fwm.wp_memory(app)
    t.settle()
    assert mm.texts["Text_1"] == tx(891, "1", "3")
    t.press(mm, "Button_1_1")
    ml = t.top()
    assert ml.screen == "Menu_NAV_WP_TOUR_MODIFY_LIST"
    dd = options(ml, 0)
    assert [list(r.values())[0] for r in dd.lists["DropDownList_1"]["rows"]] == [tx(894), tx(892), tx(893)]
    t.press(dd, ("DropDownList_1", 2))        # Rename
    type_ok("RENAMED")
    assert tour["name"] == "RENAMED" and ml.lists["List_1"]["rows"] == ["RENAMED"]
    t.press(ml, ("List_1", 0))                # details
    det = t.top()
    assert det.screen == "Menu_NAV_WP_TOUR_DETAIL" and det.texts["Text_1"].startswith("RENAMED")
    t.press(det, "Button_Select_1")
    dd = options(ml, 0)
    t.press(dd, ("DropDownList_1", 1))        # Delete: the current tour
    pop = t.top()
    assert pop.texts["Text_1"].startswith(tx(881).split("\n")[0]), pop.texts
    t.press(pop, "Button1_1")
    assert app.hmi.wp_tours == [] and app.wp_tour is None
    assert mm.texts["Text_1"] == tx(891, "0", "0")
    app.hmi_close_all()
    # manual recording: Add waypoint asks Save / Do not save / Rename and save
    fwm.wp_start_record(app)
    t.settle()
    t.press(t.top(), "Button_21_1")           # New tour
    assert t.top().screen == "Menu_NAV_WP_START_REC_SEL_MODE"
    t.press(t.top(), "Button_22_1")           # Manual
    assert app.wp_recording and app.wp_recording["manual"]
    n0 = len(app.wp_recording["points"])
    app._wp_record_step()
    assert len(app.wp_recording["points"]) == n0, "manual: nothing recorded by itself"
    nav = t.top()
    t.press(nav, "Button_Save_1")
    conf = t.top()
    assert conf.screen == "Menu_NAV_WP_REC_NEWWP_MANUAL_CONFIRM", t.screens()
    t.press(conf, "Button_12_1")              # Save
    assert len(app.wp_recording["points"]) == n0 + 1
    app.wp_recording = None
    app.hmi_close_all()
    app.hmi.wp_mode, app.hmi.wp_tours, app.wp_tour = saved
    app.hmi.save()
    log("waypoint tours: tour plan Options (rename / add current position / move / delete / map), tour memory "
        "(count, rename, details, delete current tour), manual recording asks before saving -- OK")


def check_accent_popups(t):
    """"ÃÄÆ" then a letter with accents: its pop-up (the .alf sub-keys) types
    the accented letter; in a narrowing speller the impossible ones are
    greyed."""
    app = t.app
    app.hmi_close_all()
    t.settle()
    got = []
    sp = fwm.text_speller(app, "Menu_NAV_WP_TOUR_NAME", "", got.append)
    t.settle()
    keys = fwm._keyboard(app, sp.keyboard)
    um = next(i for i, k in enumerate(keys) if k["template"].startswith("UmlautButton"))
    o = next(i for i, k in enumerate(keys) if k["value"] == "O" and not k["sub"])
    t.press(sp, "Key_%d" % um)
    assert sp.states["Key_%d" % um] == "selected"
    t.press(sp, "Key_%d" % o)
    pop = t.top()
    assert pop.accent_values == [keys[j]["value"] for j in fwm.sub_keys(keys, o)] and "Ö" in pop.accent_values
    # the pop-up sits on the screen, keys in their rows
    assert all(0 <= h[2] and h[2] + h[4] <= 800 and 0 <= h[3] and h[3] + h[5] <= 480 for h in pop.hotspots)
    t.press(pop, "Key_%d" % pop.accent_values.index("Ö"))
    assert not pop.winfo_exists() and sp.typed[0] == "Ö"
    t.press(sp, "Key_%d" % o)                  # accent mode is over: plain O
    assert sp.typed[0] == "ÖO"
    sp.destroy()
    # narrowing speller (Country): the pop-up greys what no name continues with
    data = app.data
    if not data.address_data_ready:
        app._hmi_load_address_data()
        end = time.time() + 180
        while not data.address_data_ready and time.time() < end:
            t.settle(5)
    dlg = viewer.AddressEntryDialog(app)
    t.settle()
    sd = dlg._open_speller("country")
    t.settle()
    panel = sd.fw_panel
    keys = fwm._keyboard(app, "Upper_Match")
    um = next(i for i, k in enumerate(keys) if k["template"].startswith("UmlautButton"))
    e = next(i for i, k in enumerate(keys) if k["value"] == "E" and not k["sub"])
    t.press(panel, "Key_%d" % um)
    t.press(panel, "Key_%d" % e)
    pop = t.top()
    assert getattr(pop, "accent_values", None), t.screens()
    assert any(v == "disabled" for v in pop.states.values()), "no country starts with every accented E"
    pop.destroy()
    sd.destroy()
    dlg.destroy()
    app.hmi_close_all()
    log("accent pop-ups: 'ÃÄÆ' then O -> its .alf sub-keys, Ö typed, then plain keys again; the Country speller's "
        "pop-up greys impossible letters -- OK")


def check_router_bans_tolls(t):
    """Turn bans: a destination entered only over a junction whose turns
    depend on the road arrived by (the Piata Unirii underpass in Bucharest);
    toll roads: only roads with a toll to pay (eeu.si toll_road), not
    vignette roads."""
    import rns510_route as rr
    r = rr.Router(t.app.data)
    unirii = (26.1025, 44.4268)
    ro = r.route([(26.0850, 44.4800), unirii], {})
    assert ro is not None and 6000 < ro.length < 12000, ro and ro.length
    # every turn on it is allowed: no step pair is a ban of its tile
    for leg in ro.legs:
        for a, b in zip(leg.steps, leg.steps[1:]):
            if a.tg is b.tg:
                g = r.tiles.graph(rr.LAYER_INDEX[a.tg.layer], r._parcel(a.tg.layer, a.tg.tile_id))
                assert (a.i, b.i) not in set(zip(g["ban_from"].tolist(), g["ban_to"].tolist())), (a.i, b.i)
    sofia, burgas = (23.3219, 42.6977), (27.4626, 42.5048)
    plain, no_tolls = r.route([sofia, burgas], {}), r.route([sofia, burgas], {"avoid_tolls": True})
    assert plain is not None and no_tolls is not None
    assert abs(no_tolls.length - plain.length) < 5000, (plain.length, no_tolls.length)   # vignette roads stay usable
    zagreb, split = (15.9819, 45.8150), (16.4402, 43.5081)
    paid = r.route([zagreb, split], {})
    free = r.route([zagreb, split], {"avoid_tolls": True})
    on_toll = lambda ro: sum(s.length for leg in ro.legs for s in leg.steps if s.tg.toll[s.i])
    assert on_toll(paid) > 100000 and on_toll(free) == 0, (on_toll(paid), on_toll(free))
    log("router: turn bans by the road arrived on (Unirii underpass reached, %s, every turn allowed); "
        "'Toll roads' avoids paid roads only (Sofia-Burgas %s either way, Zagreb-Split %s of toll motorway -> 0) -- OK"
        % (rr.format_distance(ro.length), rr.format_distance(plain.length), rr.format_distance(on_toll(paid))))


def check_dest_memory_tours(t):
    """Home hint / stored, memory full (overwrite), flagged destination,
    name hints, tour memory full (overwrite), tour details, stopover type
    and place, tour full, leaving a tour, new tour, guidance-stop pop-ups."""
    app = t.app
    app.hmi_close_all()
    t.settle()
    lon, lat = SOFIA
    saved = (app.hmi.home, list(app.hmi.memory), list(app.hmi.tours))
    app.hmi.destination, app.hmi.stopovers, app.hmi.guidance, app.hmi.tour_name = None, [], False, None

    def top_screen():
        return t.screens()[-1]
    # --- Home without a home address: the hint, then "Home address saved"
    app.hmi.home = None
    di = fwm.dest_input(app)
    t.settle()
    t.press(di, "Home_1")
    hint = t.top()
    assert hint.screen == "Menu_NAV_SETUP_HOME_HINT", t.screens()
    t.press(hint, "Button_2_1")                       # Current position
    assert app.hmi.home and top_screen() == "Overlay_PO_NAV_SETUP_HOME_STORED", t.screens()
    assert app.hmi.home["name"].split(" (")[0] in t.top().texts["Text_1"], t.top().texts
    app.hmi_close_all()
    # --- destination memory full: overwrite an entry
    full = [hmi.HmiState.entry("M%03d" % k, lon + k * 1e-4, lat) for k in range(fwm.DEST_MEMORY_LIMIT)]
    app.hmi.memory[:] = full
    new = hmi.HmiState.entry("NEW ONE", lon + 0.2, lat)
    assert not fwm.store_in_memory(app, new)
    assert top_screen() == "Overlay_PO_NAV_SAVE_DEST_MEM_FULL", t.screens()
    t.press(t.top(), "Button1_1")                      # Delete
    ow = t.top()
    assert ow.screen == "Menu_NAV_SAVE_DEST_DELETE" and len(ow.lists["List_1"]["rows"]) == fwm.DEST_MEMORY_LIMIT
    ow.handlers["List_1"](1)
    t.settle(5)
    det = t.top()
    assert det.screen == "Menu_NAV_SAVE_DEST_DELETE_DETAIL" and "M001" in det.texts["Text_2"], det.texts
    t.press(det, "NextBtn_1")
    assert "M002" in det.texts["Text_2"]
    t.press(det, "MAPBtn_1")
    assert top_screen() == "Menu_NAV_SAVE_DEST_DELETE_MAP", t.screens()
    t.press(t.top(), "BT_Show_Details_1")
    t.press(det, "SelectBtn_1")
    names = [m["name"] for m in app.hmi.memory]
    assert "NEW ONE" in names and "M002" not in names and len(names) == fwm.DEST_MEMORY_LIMIT
    assert not det.winfo_exists() and not ow.winfo_exists()
    # the current position with the memory full / with room
    cp = fwm.curr_pos(app)
    t.settle()
    t.press(cp, "ButtonSave_1")
    assert top_screen() == "Overlay_PO_NAV_EDIT_DEST_MEM_FULL", t.screens()
    t.top().destroy()
    app.hmi.memory[:] = []
    t.press(cp, "ButtonSave_1")
    assert top_screen() == "Overlay_PO_NAV_SAVE_FLAGDEST" and len(app.hmi.memory) == 1, t.screens()
    assert app.hmi.memory[0]["name"] in t.top().texts["Text_1"].replace("\n", " ") or \
        app.hmi.memory[0]["name"].split(" ")[0] in t.top().texts["Text_1"], t.top().texts
    app.hmi_close_all()
    # an entry renamed to another entry's name
    app.hmi.memory[:] = [hmi.HmiState.entry("ALPHA", lon, lat), hmi.HmiState.entry("BETA", lon + 0.01, lat)]
    form = fwm.dest_edit_form(app, app.hmi.memory[0])
    t.settle()
    t.press(form, "Button_Name_1")
    _type_ok(t, t.top(), "BETA")
    assert top_screen() == "Overlay_PO_NAV_EDIT_DEST_NAME_HINT" and form.work["name"] == "ALPHA", t.screens()
    app.hmi_close_all()
    # --- tours: memory full (overwrite), a taken name, tour details
    app.hmi_go_to_destination(hmi.HmiState.entry("T DEST", lon + 0.01, lat), ask=False)
    app.hmi_add_stopover(hmi.HmiState.entry("T STOP", lon + 0.005, lat))
    t.settle()
    app.hmi.tours = [{"name": "TOUR %02d" % k, "entries": [hmi.HmiState.entry("D%d" % k, lon, lat)]}
                     for k in range(hmi.TOUR_LIMIT)]
    _type_ok(t, fwm.save_tour(app), "NEW TOUR")
    assert top_screen() == "Overlay_PO_NAV_SAVE_TOUR_MEM_FULL", t.screens()
    t.press(t.top(), "Button1_1")
    tl = t.top()
    assert tl.screen == "Menu_NAV_SAVE_TOUR_DELETE" and len(tl.lists["List_1"]["rows"]) == hmi.TOUR_LIMIT
    tl.handlers["List_1"](0)
    t.settle(5)
    td = t.top()
    assert td.screen == "Menu_NAV_SAVE_TOUR_DETAIL" and "TOUR 00" in td.texts["Text_2"], td.texts
    t.press(td, "Button_Select_1")
    assert top_screen() == "Overlay_PO_NAV_TOUR_SAVED_SUCCESS", t.screens()
    names = [x["name"] for x in app.hmi.tours]
    assert "NEW TOUR" in names and "TOUR 00" not in names and len(names) == hmi.TOUR_LIMIT
    app.hmi.tours = [x for x in app.hmi.tours if x["name"] in ("NEW TOUR", "TOUR 01")]
    app.hmi.tour_name = "NEW TOUR"
    _type_ok(t, fwm.save_tour(app), "TOUR 01")
    assert top_screen() == "Overlay_PO_NAV_EDIT_TOUR_NAME_HINT", t.screens()
    app.hmi_close_all()
    mem = fwm.tour_memory(app)
    t.settle()
    t.press(mem, "Button_1_1")
    ml = t.top()
    ml.handlers["List_1"]([x["name"] for x in app.hmi.tours].index("NEW TOUR"))
    t.settle(5)
    t.press(t.top(), "PushUp_0")                       # Tour details
    d = t.top()
    assert d.screen == "Menu_NAV_TOUR_DETAIL" and "T STOP" in d.texts["Text_2"], d.texts
    d.destroy()
    ml.handlers["List_1"]([x["name"] for x in app.hmi.tours].index("NEW TOUR"))
    t.settle(5)
    t.press(t.top(), "PushUp_2")                       # Delete the guided tour
    assert top_screen() == "Overlay_PO_NAV_TOUR_STOP_DEL", t.screens()
    t.press(t.top(), "Button1_1")
    assert not app.hmi.guidance and top_screen() == "Overlay_PO_NAV_DEL_TOUR_CONFIRM", t.screens()
    t.press(t.top(), "Button1_1")
    assert "NEW TOUR" not in [x["name"] for x in app.hmi.tours]
    app.hmi_close_all()
    # --- stopovers: type (Exactly / Close to), their place in the tour
    app.hmi.stopovers, app.hmi.guidance = [], True
    app.hmi_go_to_destination(hmi.HmiState.entry("X", lon + 0.002, lat))
    t.settle()
    t.press(t.top(), "PushUp_1")                       # Stopover
    ty = t.top()
    assert ty.screen == "Menu_NAV_DEST_REQUEST_INTDESTTYPE", t.screens()
    t.press(ty, "Button2_1")                           # Close to
    assert [e["name"] for e in app.hmi.stopovers] == ["X"] and app.hmi.stopovers[0].get("near")
    app.hmi_go_to_destination(hmi.HmiState.entry("Y", lon + 0.003, lat), memory=True)
    t.settle()
    t.press(t.top(), "PushUp_1")
    assert t.top().screen == "Menu_NAV_MEMORY_LOAD_REQUEST_INTDESTTYPE", t.screens()
    t.press(t.top(), "Button1_1")                      # Exactly
    assert top_screen() == "Overlay_PO_NAV_TP_INTDEST_MOVE_HINT", t.screens()
    t.press(t.top(), "Button1_1")
    sel = t.top()
    assert sel.screen == "Menu_NAV_TP_INTDEST_MOVE_SEL" and sel.lists["List_1"]["rows"][1:] == ["X"]
    sel.handlers["List_1"](0)                          # after the starting point
    t.settle(5)
    assert [e["name"] for e in app.hmi.stopovers] == ["Y", "X"], app.hmi.stopovers
    # the tour plan shows the type; Start from a stopover asks first
    det = fwm.tour_detail(app, 2)
    t.settle()
    assert "(nearby)" in det.texts["Text_2"] and det.states["Type_1"] == "normal", det.texts
    t.press(det, "Type_1")
    t.press(t.top(), "Button1_1")                      # now Exactly
    assert not app.hmi.stopovers[1].get("near") and "(direct)" in det.texts["Text_2"], det.texts
    t.press(det, "Start_1")
    assert top_screen() == "Overlay_PO_NAV_TP_INTDEST_START" and "X" in t.top().texts["Text_1"], t.screens()
    t.press(t.top(), "Button1_1")
    assert [e["name"] for e in app.hmi.tour()] == ["X", "T DEST"], app.hmi.tour()
    # a full tour
    app.hmi.stopovers = [hmi.HmiState.entry("S%d" % k, lon + k * 1e-3, lat) for k in range(hmi.STOPOVER_LIMIT)]
    fwm.request_stopover(app, hmi.HmiState.entry("Z", lon, lat))
    t.settle()
    assert top_screen() == "Overlay_PO_NAV_DEST_INPUT_INTDEST_HINT", t.screens()
    app.hmi_close_all()
    # a new destination leaves the tour; guidance to the old one stops
    app.hmi.stopovers, app.hmi.guidance = [hmi.HmiState.entry("S", lon + 0.004, lat)], True
    app.hmi_go_to_destination(hmi.HmiState.entry("NEW DEST", lon + 0.006, lat))
    t.settle()
    t.press(t.top(), "PushUp_0")                       # New destination
    assert top_screen() == "Overlay_PO_NAV_TOUR_LEAVE_DEST", t.screens()
    t.press(t.top(), "Button1_1")
    assert app.hmi.destination["name"] == "NEW DEST" and app.hmi.stopovers == []
    assert top_screen() == "Overlay_PO_NAV_DEST_REQUEST_NEW_OR_INTDEST_CONFIRM", t.screens()
    app.hmi_close_all()
    # New tour: stop guidance, confirm, then the destination input
    app.hmi.stopovers, app.hmi.guidance = [hmi.HmiState.entry("S", lon + 0.004, lat)], True
    fwm.new_tour(app)
    t.settle()
    assert top_screen() == "Overlay_PO_NAV_TOUR_STOP_NEW", t.screens()
    t.press(t.top(), "Button1_1")
    assert top_screen() == "Overlay_PO_NAV_NEW_TOUR", t.screens()
    t.press(t.top(), "Button1_1")
    assert app.hmi.destination is None and app.hmi.stopovers == [] and top_screen() == "Menu_NAV_DEST_INPUT_MAIN_EU"
    app.hmi_close_all()
    # Load destination (tour mode): a list entry becomes a stopover
    app.hmi.memory[:] = [hmi.HmiState.entry("FROM MEM", lon + 0.003, lat)]
    app.hmi_go_to_destination(hmi.HmiState.entry("T DEST", lon + 0.01, lat), ask=False)
    ld = fwm.load_destination(app)
    t.settle()
    assert ld.screen == "Menu_NAV_LOAD_DEST_SEL_MEM" and ld.states["Button_3_1"] == "normal"
    t.press(ld, "Button_3_1")
    t.top().handlers["List_1"](0)
    t.settle(5)
    t.press(t.top(), "SelectBtn_1")
    assert t.top().screen == "Menu_NAV_MEMORY_LOAD_REQUEST_INTDESTTYPE", t.screens()
    t.press(t.top(), "Button1_1")
    assert [e["name"] for e in app.hmi.stopovers] == ["FROM MEM"], app.hmi.stopovers
    app.hmi_stop_guidance()
    app.hmi.destination, app.hmi.stopovers, app.hmi.tour_name = None, [], None
    app.hmi.home, app.hmi.memory[:], app.hmi.tours = saved[0], saved[1], saved[2]
    app.hmi.save()
    app.hmi_close_all()
    log("destinations / memory / tours: home hint and stored, memory full -> overwrite (detail, map, select), "
        "flagged destination saved / memory full, name hints, tour memory full -> overwrite, tour details, "
        "stopover type and place, start from a stopover, tour full, leave tour, new tour, stop-guidance pop-ups -- OK")


def check_wp_more(t):
    """Waypoint tours: on-road / off-road and demo start, Select waypoint,
    stop-guidance and stop-recording pop-ups, waypoint memory pop-ups, an
    on-road destination leaving waypoint mode, entering it from a tour."""
    app = t.app
    app.hmi_close_all()
    t.settle()
    lon, lat = SOFIA
    saved = (app.hmi.wp_mode, list(app.hmi.wp_tours), app.wp_tour, dict(app.hmi.settings))
    tour = {"name": "WP T", "points": [{"lon": lon + 0.002 * k, "lat": lat} for k in range(3)]}
    app.hmi.wp_mode, app.hmi.wp_tours, app.wp_tour = True, [tour], tour

    def top_screen():
        return t.screens()[-1]
    st = fwm.wp_start_tour(app)
    t.settle()
    t.press(st, "Button_21_1")                         # Select waypoint
    ss = t.top()
    assert ss.screen == "Menu_NAV_WP_START_TOUR_SEL_START" and len(ss.lists["List_1"]["rows"]) == 3
    ss.handlers["List_1"](1)
    t.settle(5)
    sel = t.top()
    assert sel.screen == "Menu_NAV_WP_START_TOUR_SEL", t.screens()
    t.press(sel, "Button_22_1")                        # Off-road
    assert app.wp_guiding and app.wp_target == 1 and not getattr(app, "wp_demo", False)
    # demo mode: asked, and the car drives to the waypoint
    app.hmi.settings["demo_mode"] = True
    fwm.wp_begin(app, tour, 2, 1)
    t.settle()
    t.press(t.top(), "Button_22_1")
    assert t.top().screen == "Menu_NAV_WP_START_TOUR_DEMO", t.screens()
    start = list(app.car_position())
    t.press(t.top(), "Button_Demo_Mode_1")
    end = time.time() + 3
    while time.time() < end:
        t.settle(3)
    moved = app.car_position()
    assert app.wp_demo_active() and rroute_dist(start, moved) > 1.0, (start, moved)
    app.hmi.settings["demo_mode"] = False
    # guiding: stop first before recording / loading / deleting all
    pu = fwm.wp_tour_menu(app)
    t.settle()
    t.press(pu, "PushUp_0")
    assert top_screen() == "Overlay_PO_NAV_WP_TOUR_STOP", t.screens()
    t.press(t.top(), "Button1_1")
    assert not app.wp_guiding and t.top().screen == "Menu_NAV_WP_START_REC_MAIN", t.screens()
    app.hmi_close_all()
    app.wp_start_guidance(tour, 0, 1)
    pu = fwm.wp_memory_menu(app)
    t.settle()
    t.press(pu, "PushUp_0")
    assert top_screen() == "Overlay_PO_NAV_WP_TOUR_STOP_LOAD", t.screens()
    app.hmi_close_all()
    app.wp_start_guidance(tour, 0, 1)
    mm = fwm.wp_memory(app)
    t.settle()
    t.press(mm, "Button_2_1")
    assert top_screen() == "Overlay_PO_NAV_WP_TOUR_STOP_DELALL", t.screens()
    t.press(t.top(), "Button1_1")
    assert top_screen() == "Overlay_PO_NAV_WP_TOUR_DEL_ALL_TOURS_CONFIRM", t.screens()
    t.top().destroy()
    # recording: deleting asks to stop recording first
    app.wp_start_recording()
    t.press(mm, "Button_2_1")
    assert top_screen() == "Overlay_PO_NAV_WP_TOUR_REC_STOP", t.screens()
    t.press(t.top(), "Button1_1")
    assert app.wp_recording is None and top_screen() == "Overlay_PO_NAV_WP_TOUR_DEL_ALL_TOURS_CONFIRM"
    app.hmi_close_all()
    # waypoint memory: running short, full while recording, full by hand
    keep = fwm.WP_MEMORY_LIMIT
    try:
        app.wp_start_recording()
        used = keep - fwm.wp_memory_free(app)
        fwm.WP_MEMORY_LIMIT = used + fwm.WP_MEMORY_LOW             # just enough left to warn
        assert fwm.wp_memory_check(app)
        assert top_screen() == "Overlay_PO_NAV_TEMP_WP_WP_MEMORY_RUNS_SHORT", t.screens()
        assert str(fwm.WP_MEMORY_LOW) in t.top().texts["Text_1"], t.top().texts
        t.top().destroy()
        fwm.WP_MEMORY_LIMIT = used                                  # no room left
        assert not fwm.wp_memory_check(app)
        assert top_screen() == "Overlay_PO_NAV_TEMP_WP_WP_MEMORY_FULL", t.screens()
        t.press(t.top(), "Button1_1")                  # recording stops: its name
        assert t.top().tree.get("name") == "Menu_NAV_WP_TOUR_NAME", t.screens()
        app.hmi_close_all()
        app.wp_recording = None
        fwm.WP_MEMORY_LIMIT = keep
        fwm.WP_MEMORY_LIMIT = keep - fwm.wp_memory_free(app)      # the saved tours fill it
        assert not fwm.wp_memory_check(app, manual=True)
        assert top_screen() == "Overlay_PO_NAV_WP_WAYPOINT_MEM_FULL", t.screens()
    finally:
        fwm.WP_MEMORY_LIMIT = keep
        app.wp_recording = None
    app.hmi_close_all()
    # an on-road destination ends waypoint mode
    app.wp_guiding = False
    nav = fwm.nav_main(app)
    t.settle()
    t.press(nav, "Button_1")
    assert top_screen() == "Overlay_PO_NAV_WP_LEAVE", t.screens()
    t.press(t.top(), "Button1_1")
    assert not app.hmi.wp_mode and t.top().screen == "Menu_NAV_DEST_INPUT_MAIN_EU", t.screens()
    app.hmi_close_all()
    # entering waypoint mode from a tour leaves the tour
    app.hmi_go_to_destination(hmi.HmiState.entry("D", lon + 0.01, lat), ask=False)
    app.hmi_add_stopover(hmi.HmiState.entry("S", lon + 0.005, lat))
    nav = fwm.nav_main(app)
    t.settle()
    t.press(nav, "Button_5")
    pu = t.top()
    t.press(pu, "PushUp_3")
    assert top_screen() == "Overlay_PO_NAV_TOUR_LEAVE", t.screens()
    t.press(t.top(), "Button1_1")
    assert app.hmi.wp_mode and app.hmi.stopovers == []
    app.wp_stop_guidance()
    app.hmi_stop_guidance()
    app.hmi.destination = None
    app.hmi.wp_mode, app.hmi.wp_tours, app.wp_tour = saved[0], saved[1], saved[2]
    app.hmi.settings.clear()
    app.hmi.settings.update(saved[3])
    app.hmi.save()
    app.hmi_close_all()
    app.hmi_car_centre()
    t.settle()
    log("waypoint tours: select start, on-road / off-road, demo start drives the car, stop-guidance pop-ups "
        "(record / load / delete all), stop recording before deleting, waypoint memory short / full, "
        "WP_LEAVE for an on-road destination, TOUR_LEAVE into waypoint mode -- OK")


def check_address_sd_more(t):
    """GPS coordinates entry (invalid ones), the country follow-up, the
    intersection speller; SD subfolders, vCard details, SD errors and
    import pop-ups."""
    app = t.app
    app.hmi_close_all()
    t.settle()
    lon, lat = SOFIA

    def top_screen():
        return t.screens()[-1]
    # --- GPS coordinates entry from Map/GPS
    ov = fwm.map_gps(app, lambda e: None)
    t.settle()
    t.press(ov, "GPS_Button_1")
    gd = t.top()
    assert gd.screen == "Menu_NAV_DEST_INPUT_MAP_GPS_DATA" and gd.texts["Text_2"].startswith("N"), gd.texts
    gd.values.update(lon=-40.0, lat=-40.0)               # the South Atlantic: not on the disc
    t.press(gd, "OKButton_1")
    assert top_screen() == "Overlay_PO_NAV_DEST_INPUT_MAP_GPS_DATA_INVALID", t.screens()
    t.top().destroy()
    gd.values.update(lon=lon + 0.01, lat=lat)
    t.press(gd, "OKButton_1")
    assert not gd.winfo_exists() and abs(app.hmi_view_center()[0] - (lon + 0.01)) < 1e-3
    app.hmi_close_all()
    # --- address entry: country follow-up, intersection speller
    data = app.data
    if not data.address_data_ready:
        app._hmi_load_address_data()
        end = time.time() + 180
        while not data.address_data_ready and time.time() < end:
            t.settle(5)
    dlg = viewer.AddressEntryDialog(app)
    t.settle()
    sp = dlg._open_speller("country")
    t.settle()
    sp.on_confirm("BALGARIA")
    sp.destroy()
    t.settle(10)
    fu = t.top()
    assert fu.screen == "Menu_NAV_DEST_INPUT_COUNTRY_FOLLOWUP_EU" and "BALGARIA" in fu.texts["LabelText_1"], t.screens()
    t.press(fu, "Button_1_1")                          # Enter city
    cs = [w for w in app.hmi_widgets if isinstance(w, viewer.SpellerDialog)][-1]
    assert cs.field_key == "city"
    cs.destroy()
    dlg.values.update(city="SOFIA", street="VITOSHA")
    dlg._on_intersect()
    end = time.time() + 120
    while not any(isinstance(w, viewer.SpellerDialog) and w.field_key == "cross" for w in app.hmi_widgets):
        assert time.time() < end, "the intersection speller did not open: " + dlg.status_var.get()
        t.settle(5)
    xs = [w for w in app.hmi_widgets if isinstance(w, viewer.SpellerDialog)][-1]
    assert xs.fw_panel.tree.get("name") == "Menu_NAV_DEST_INPUT_CROSS_SPELLER" or \
        xs.fw_panel.screen == "Menu_NAV_DEST_INPUT_CROSS_SPELLER", xs.fw_panel.screen
    names = xs._backing_index().matches("", limit=5)
    assert names, "crossing streets in the speller's index"
    xs.on_confirm(names[0])
    xs.destroy()
    t.settle()
    assert dlg.intersection is not None and dlg.intersection["name"].strip().upper() == names[0]
    dlg.destroy()
    app.hmi_close_all()
    # --- SD card: subfolders, vCard details, errors
    folder = tempfile.mkdtemp()
    sub = os.path.join(folder, "TRIP")
    os.makedirs(sub)
    with open(os.path.join(folder, "top.vcf"), "w", encoding="utf-8") as f:
        f.write("BEGIN:VCARD\nVERSION:3.0\nFN:Top Card\nGEO:42.69;23.32\nEND:VCARD\n"
                "BEGIN:VCARD\nVERSION:3.0\nFN:Far Away\nGEO:-40.0;-40.0\nEND:VCARD\n")
    with open(os.path.join(sub, "sub.vcf"), "w", encoding="utf-8") as f:
        f.write("BEGIN:VCARD\nVERSION:3.0\nFN:Sub Card\nGEO:42.70;23.33\nEND:VCARD\n")
    app.hmi.settings["sd_folder"] = folder
    lst = fwm.sd_destinations(app)
    t.settle()
    rows = lst.lists["List_1"]["rows"]
    assert len(rows) == 3 and "row_templates" in lst.lists["List_1"], rows
    lst.handlers["List_1"](0)                          # the subfolder
    t.settle(5)
    sl = t.top()
    assert sl.screen == "Menu_NAV_SD_DEST_VCARDS_LIST" and sl.lists["List_1"]["rows"] == ["Sub Card"], t.screens()
    assert "TRIP" in sl.texts.values()
    t.press(sl, "Button_Up_1")
    assert not sl.winfo_exists()
    names = [r if isinstance(r, str) else "" for r in rows]
    lst.handlers["List_1"](names.index("Far Away"))
    t.settle(5)
    det = t.top()
    assert det.tree.get("name") == "Menu_NAV_SD_DEST_VCARDS_DETAILS" and det.texts["LabelText_1"] == "Far Away", \
        det.texts
    t.press(det, "Start_1")
    assert top_screen() == "Overlay_PO_NAV_SD_DEST_ERROR", t.screens()
    app.hmi_close_all()
    # more than 20 subfolders
    for k in range(fwm.SD_FOLDER_LIMIT + 1):
        os.makedirs(os.path.join(folder, "D%02d" % k))
    fwm.sd_destinations(app)
    t.settle()
    assert top_screen() == "Overlay_PO_NAV_DEST_INPUT_VCARDS_HINT_FOLDER", t.screens()
    app.hmi_close_all()
    fwm.picture_chooser(app)
    t.settle()
    assert top_screen() == "Overlay_PO_NAV_DEST_INPUT_PICTURE_HINT_FOLDER", t.screens()
    app.hmi_close_all()
    # --- import: beyond the free memory, the wait pop-up, a vCard already there
    saved_mem = list(app.hmi.memory)
    app.hmi.memory[:] = [hmi.HmiState.entry("M%03d" % k, lon + k * 1e-4, lat + 0.5)
                         for k in range(fwm.DEST_MEMORY_LIMIT - 1)]
    hint = fwm.sd_import(app)
    t.settle()
    t.press(hint, "Button1_1")
    il = t.top()
    cards_at = [i for i, r in enumerate(il.lists["List_1"]["rows"]) if isinstance(r, str)]
    il.handlers["List_1"](cards_at[0])
    t.settle(3)
    il.handlers["List_1"](cards_at[1])                  # one more than the free memory
    t.settle(3)
    assert top_screen() == "Overlay_PO_NAV_MEM_MANAGE_SD_IMPORT_FAILED" and "1" in t.top().texts["Text_1"], \
        t.screens()
    t.top().destroy()
    app.hmi.memory[:] = [hmi.HmiState.entry("Top Card", 23.32, 42.69)]     # already in the memory
    hint = fwm.sd_import(app)
    t.settle()
    t.press(hint, "Button1_1")
    il = t.top()
    il.handlers["List_1"]([i for i, r in enumerate(il.lists["List_1"]["rows"]) if r == "Top Card"][0])
    t.settle(3)
    il.handlers["OK_1"]()
    assert any(getattr(w, "screen", "") == "Overlay_PO_NAV_MEM_SD_IMPORT_MORE_WAIT" and w.winfo_exists()
               for w in app.hmi_widgets), [getattr(w, "screen", "") for w in app.hmi_widgets]
    t.settle(10)
    assert top_screen() == "Overlay_PO_NAV_MEM_SD_IMPORT_SINGLE_ERROR" and "Top Card" in t.top().texts["Text_1"]
    app.hmi_close_all()
    hint = fwm.sd_import(app)
    t.settle()
    t.press(hint, "Button1_1")
    il = t.top()
    t.press(il, "SelectAll_1")
    t.press(il, "OK_1")
    t.settle(10)
    assert top_screen() == "Menu_NAV_MEM_SD_IMPORT_MORE_ERROR" and "Top Card" in t.top().texts["Text_2"], t.screens()
    assert "Menu_NAV_MEM_SD_IMPORT_MORE_SUCCESS" in t.screens()
    app.hmi.memory[:] = saved_mem
    app.hmi.settings.pop("sd_folder", None)
    app.hmi.save()
    app.hmi_close_all()
    log("address / SD: GPS coordinates entry (invalid ones refused), country follow-up, intersection speller; "
        "SD subfolders (folder rows, list, Up), vCard details, route-not-possible error, too-many-subfolders "
        "hints, import: beyond free memory, wait pop-up, single / several not imported -- OK")


def rroute_dist(a, b):
    import rns510_route as rr
    return rr.dist_m(a[0], a[1], b[0], b[1])


# ------------------------------------------- Setup System, the disc, status

def wait_gone(t, screen, timeout=10.0):
    """Pump Tk until `screen` is no longer open."""
    end = time.time() + timeout
    while screen in t.screens() and time.time() < end:
        t.settle(2)
    assert screen not in t.screens(), "%s still open: %s" % (screen, t.screens())


def check_setup_system(t):
    """Setup System (Menu_SETUP_MAIN_SYSTEM) as its Rules build it, Time /
    Date setting the unit clock, Factory settings resetting the viewer's
    own data, Display off as Overlay_PO_HMI_DARK with the clock, the red
    status-message list, the own map's GPS-data check and SD write error."""
    import copy
    import shutil
    from PIL import Image
    app = t.app
    fw = app.hmi_fw
    st = app.hmi
    saved = {k: copy.deepcopy(v) for k, v in vars(st).items() if k != "config_path"}
    s = st.settings
    s.pop("clock_offset", None)
    app.hmi_close_all()
    sm = app.on_bezel_setup()
    t.settle()
    sm.handlers["List_1"](6)                                  # "System"
    t.settle(5)
    ss = t.top()
    assert ss.screen == "Menu_SETUP_MAIN_SYSTEM", ss.screen
    lst = ss.lists["List_1"]
    labels = [r[0] for r in lst["rows"]]
    assert labels[:8] == [fw.text(i) for i in (2232, 2215, 2294, 2205, 2199, 2292, 2204, 2230)], labels
    assert fw.text(2190) not in labels, "no climate unit: no Climate displays row"
    assert lst["states"] == {0: "disabled", 1: "disabled"}
    assert lst["rows"][0][1] == fw.text(2240) and lst["rows"][1][1] == fw.text(2216)
    assert set(lst["colors"]) == {8, 9} and all(fwm.UNREAL_NOTE in labels[k] for k in (8, 9))
    assert [tp["cls"] for tp in lst["row_templates"][:3]] == [
        "VWList_Item701_1_282Component", "VWList_Item702_1_281Component", "VWList_Item704_1_280Component"]
    plain = ss.render_image()
    ss.lists["List_1"]["colors"] = {}
    assert plain.tobytes() == ss.render_image().tobytes(), "rows 1-5 are the firmware's, the red rows below"
    ss.lists["List_1"]["colors"] = lst["colors"]
    ss.scroll(1)                                              # the red rows on the next page
    assert _red_pixels(ss.render_image(), (10, 75, 790, 475)) > 50, "the viewer's rows are red"
    ss.scroll(-1)
    # Time format: 24h <-> 12h, the clock follows
    s["time_format"] = "24h"
    ss.handlers["List_1"](2)
    assert s["time_format"] == "12h" and ss.lists["List_1"]["rows"][2][1] == fw.text(2295)
    assert fwm.clock_text(app).split()[-1] in (fw.text(2293), fw.text(2299)), fwm.clock_text(app)
    ss.handlers["List_1"](2)
    assert s["time_format"] == "24h" and ":" in fwm.clock_text(app) and len(fwm.clock_text(app)) == 5
    # Time: Up / Down move the unit clock an hour / a minute
    ss.handlers["List_1"](5)
    t.settle(5)
    tm = t.top()
    assert tm.screen == "Menu_SETUP_TIME" and not ({"AM_Button_1", "PM_Button_1"} & tm.shown)

    def delta(fn):
        o0 = float(s.get("clock_offset", 0))
        fn()
        return round((float(s.get("clock_offset", 0)) - o0) / 60.0)
    assert delta(lambda: t.press(tm, "Up_Button1_1")) in (60, -23 * 60)
    assert tm.texts["Text_1_1"] == "%02d" % hmi.unit_localtime(s).tm_hour
    assert delta(lambda: t.press(tm, "Down_Button1_1")) in (-60, 23 * 60)
    assert delta(lambda: t.press(tm, "Up_Button2_1")) in (1, -59)
    assert delta(lambda: t.press(tm, "Down_Button2_1")) in (-1, 59)
    tm.destroy()
    s["time_format"] = "12h"
    tm = fwm.setup_time(app)
    t.settle()
    assert {"AM_Button_1", "PM_Button_1"} <= tm.shown
    pm = hmi.unit_localtime(s).tm_hour >= 12
    t.press(tm, "AM_Button_1" if pm else "PM_Button_1")
    assert (hmi.unit_localtime(s).tm_hour >= 12) != pm
    assert tm.states["PM_Button_1" if not pm else "AM_Button_1"] == "selected"
    tm.destroy()
    s["time_format"] = "24h"
    # Date: the Date format's order and texts; a day wraps within its month
    s["date_format"] = "DMY"
    dt = fwm.setup_date(app)
    t.settle()
    now = hmi.unit_localtime(s)
    assert dt.texts["Text_1_1"].rstrip(".").lstrip("0") == str(now.tm_mday) and dt.texts["Text_1_1"].endswith(".")
    assert dt.texts["Text_3_1"] == str(now.tm_year)
    t.press(dt, "Up_Button1_1")
    after = hmi.unit_localtime(s)
    assert after.tm_mon == now.tm_mon and after.tm_mday == now.tm_mday % fwm._days_in_month(now.tm_year,
                                                                                            now.tm_mon) + 1
    dt.destroy()
    s["date_format"] = "MDY"
    dt = fwm.setup_date(app)
    t.settle()
    assert dt.texts["Text_1_1"] == "%02d" % hmi.unit_localtime(s).tm_mon
    dt.destroy()
    s.pop("clock_offset", None)
    s["date_format"] = "DMY"
    # Factory settings: the viewer's parts; Navigation memory alone, then All
    st.memory = [hmi.HmiState.entry("MEM", 23.3, 42.7)]
    st.home = hmi.HmiState.entry("HOME", 23.3, 42.7)
    s.update(vip_symbols=False, time_format="12h", sd_folder="KEEP")
    fs = fwm.setup_factory(app)
    t.settle()
    assert fs.screen == "Menu_SETUP_SYSTEM_FACTORY" and fs.states["Button_1"] == "disabled"
    assert {k for k, v in fs.lists["List_1"]["states"].items() if v == "disabled"} == {1, 2, 3, 4, 8}
    assert [r[0] for r in fs.lists["List_1"]["rows"]][5] == fw.text(2225)
    fs.handlers["List_1"](5)
    assert fs.states["Button_1"] == "normal" and fs.lists["List_1"]["states"][5] == "checked"
    t.press(fs, "Button_1")
    assert t.screens()[-1] == "Overlay_PO_SETUP_SYSTEM_FACTORY_CONFIRM"
    t.press(t.top(), "Button1_1")                             # Reset
    assert st.memory == [] and st.home is None, "navigation memory reset"
    assert s["vip_symbols"] is False and s["time_format"] == "12h", "settings not ticked stay"
    assert not app.hmi_widgets or "Menu_SETUP" not in " ".join(t.screens()), "the Setup menus close"
    fs = fwm.setup_factory(app)
    t.settle()
    fs.handlers["List_1"](0)                                  # All
    assert all(fs.lists["List_1"]["states"][k] == "checked" for k in (0, 5, 6, 7))
    t.press(fs, "Button_1")
    t.press(t.top(), "Button1_1")
    assert s["vip_symbols"] is True and "time_format" not in s and s["sd_folder"] == "KEEP"
    # Display off: the firmware's dark screen, the clock at the bottom
    app.hmi_close_all()
    app.hmi_display_off()
    dk = t.top()
    assert dk.screen == "Overlay_PO_HMI_DARK" and dk.texts["Text_1"] == fwm.clock_text(app)
    img = dk.render_image()
    assert img.crop((0, 0, 800, 420)).convert("L").getextrema()[1] < 60, "the screen is dark"
    assert img.crop((10, 435, 790, 476)).convert("L").getextrema()[1] > 120, "the clock is drawn"
    t.press(dk, "Button1_1")
    assert "Overlay_PO_HMI_DARK" not in t.screens()
    s["clock_display"] = "Off"
    app.hmi_display_off()
    assert t.top().texts["Text_1"] == ""
    app.hmi_close_all()
    s.pop("clock_display")
    # the red status-message list
    ss = fwm.setup_system(app)
    t.settle()
    ss.handlers["List_1"](9)
    t.settle(5)
    ml = t.top()
    rows = ml.lists["List_1"]["rows"]
    assert len(rows) == len(fwm.SYSTEM_MESSAGES) and all(fwm.UNREAL_NOTE in r for r in rows)
    assert "Please start the engine" in rows[0]
    ml.handlers["List_1"](0)
    t.settle(3)
    assert t.screens()[-1] == "Overlay_PO_TEMP_SYSTEM_BAT_LOW_WARNING"
    t.press(t.top(), "Button1_1")
    ml.handlers["List_1"](1)                                  # no button: a touch closes it
    t.settle(3)
    assert t.screens()[-1] == "Overlay_PO_TEMP_SYSTEM_BAT_LOW_SHUTDOWN"
    t.top().dispatch(400, 100)
    assert "Overlay_PO_TEMP_SYSTEM_BAT_LOW_SHUTDOWN" not in t.screens()
    app.hmi_close_all()
    # own map: coordinates that cannot calibrate, and the SD card gone while writing
    folder = tempfile.mkdtemp()
    pic = os.path.join(folder, "yard.png")
    Image.new("RGB", (200, 100), (200, 220, 140)).save(pic)
    um = fwm._user_map(app)
    um.clear()
    um.update(name="yard", path=pic, size="200 x 100", active=False,
              p1={"px": 0, "py": 0, "lon": 23.30, "lat": 42.70}, p2=None)
    gd = fwm.user_map_gps_data(app, "p2", "P2", 100, 50, lambda: None)
    t.settle()
    gd.values.update(lon=23.31, lat=42.70)                    # the other point's latitude
    t.press(gd, "ButtonOK_1")
    assert t.screens()[-1] == "Overlay_PO_MAP_SETUP_USERMAP_CALIBRATE_GPS_DATA_INVALID" and um["p2"] is None
    t.press(t.top(), "Button1_1")
    gd.values.update(lat=42.69)
    t.press(gd, "ButtonOK_1")
    assert um["p2"]["lat"] == 42.69
    sd = tempfile.mkdtemp()
    s["sd_folder"] = sd
    om = fwm.own_map(app)
    t.settle()
    t.press(om, "ButtonExportMap_1")                          # Cancel while it waits: nothing written
    assert t.screens()[-1] == "Overlay_PO_MAP_SETUP_USERMAP_SD_EXPORT_WAIT"
    assert app.hmi_fw.text(998, "yard") == t.top().texts["Text_1"]
    t.press(t.top(), "Button1_1")
    t.settle(20)
    assert not os.listdir(sd) and "Overlay_PO_MAP_SETUP_USERMAP_SD_EXPORT_COMPLETE" not in t.screens()
    shutil.rmtree(sd)                                         # the card is out when it writes
    t.press(om, "ButtonExportMap_1")
    wait_gone(t, "Overlay_PO_MAP_SETUP_USERMAP_SD_EXPORT_WAIT")
    assert t.screens()[-1] == "Overlay_PO_TEMP_FILEBROWSER_SD_WRITE_ERROR", t.screens()
    app.hmi_close_all()
    for k, v in saved.items():
        setattr(st, k, v)
    st.save()
    app.hmi_apply_day_night()
    log("Setup System: rows as its Rules build them (no climate row, language / unit greyed), time format, "
        "Time / Date set the unit clock, Factory settings (navigation memory, all); Display off = HMI_DARK "
        "with the clock; red status-message list; own map GPS data invalid, SD export wait / cancel / "
        "card removed -- OK")


def check_map_disc(t):
    """The map ISO as the unit's navigation DVD (runs last: it takes the
    disc out): another disc while guiding, the eject key's chain, no disc,
    a disc that is not readable or not a navigation disc, the power key
    without one, the waits while one loads."""
    import io
    import pycdlib
    app = t.app
    folder = tempfile.mkdtemp()
    wrong = os.path.join(folder, "music.iso")          # readable, no map database
    iso = pycdlib.PyCdlib()
    iso.new()
    iso.add_fp(io.BytesIO(b"no maps here"), 12, "/README.TXT;1")
    iso.write(wrong)
    iso.close()
    junk = os.path.join(folder, "scratched.iso")       # not a disc at all
    with open(junk, "wb") as f:
        f.write(b"\x5a" * 70000)
    missing = os.path.join(folder, "gone.iso")
    lon, lat = SOFIA

    def power(path):
        app.iso_path_var.set(path)
        app.on_power_button()
        t.settle(2)

    def loaded():
        end = time.time() + 120
        while (app._disc_loading or app.busy) and time.time() < end:
            t.settle(3)
        assert not app._disc_loading
    app.hmi_close_all()
    app.hmi_car_centre()
    t.settle()
    data0 = app.data
    # another disc while guiding: Overlay_PO_NAV_TEMP_DATABASE_DIFF; Cancel keeps this one
    app.hmi_go_to_destination(hmi.HmiState.entry("DISC DEST", lon + 0.02, lat), ask=False)
    app.wait_route()
    power(wrong)
    assert t.screens()[-1] == "Overlay_PO_NAV_TEMP_DATABASE_DIFF", t.screens()
    t.press(t.top(), "Button2_1")                      # Cancel
    assert app.data is data0 and app.hmi.guidance and not app._disc_loading
    # the eject key: guidance on -> "will stop the route guidance"; Cancel
    app.on_bezel_eject()
    assert t.screens()[-1] == "Overlay_PO_NAV_TEMP_NOGUIDANCE_WARNING", t.screens()
    t.press(t.top(), "Button2_1")
    assert app.data is data0
    # a route being calculated -> _DVD_EJECT2
    app.hmi_go_to_destination(hmi.HmiState.entry("DISC DEST 2", lon - 0.02, lat), ask=False)
    app.on_bezel_eject()
    assert t.screens()[-1] == "Overlay_PO_NAV_TEMP_DVD_EJECT2", t.screens()
    t.press(t.top(), "Button2_1")
    app.wait_route()
    app.hmi_stop_guidance()
    # destination entry open -> _DVD_EJECT1, then without guidance _NODVD_WARNING
    app.hmi_close_all()
    fwm.dest_input(app)
    t.settle()
    app.on_bezel_eject()
    assert t.screens()[-1] == "Overlay_PO_NAV_TEMP_DVD_EJECT1", t.screens()
    t.press(t.top(), "Button1_1")                      # Eject
    assert t.screens()[-1] == "Overlay_PO_NAV_TEMP_NODVD_WARNING", t.screens()
    nd = t.top()                                       # Eject (no settling: the wait is short)
    nd.dispatch(*next((x + w / 2.0, y + h / 2.0) for (n, _e, x, y, w, h, _s) in nd.hotspots if n == "Button1_1"))
    assert t.screens()[-1] == "Overlay_PO_NAV_TEMP_DVD_EJECT_WAIT", t.screens()
    wait_gone(t, "Overlay_PO_NAV_TEMP_DVD_EJECT_WAIT")
    assert app.data is None and app.center_lon is None and not app.hmi.guidance
    assert app.canvas._render_data is None, "the map is black"
    # no disc: NAV / MAP say so
    app.on_bezel_nav()
    assert t.screens() == ["Overlay_PO_NAV_ERROR_NO_DATABASE"], t.screens()
    app.on_bezel_map()
    assert t.screens() == ["Overlay_PO_MAP_ERROR_NO_DATABASE"], t.screens()
    # a readable disc without maps over the map's "no database": _MAP_ERROR_WRONG_DVD
    power(wrong)
    loaded()
    t.settle(3)
    assert t.screens()[-1] == "Overlay_PO_MAP_ERROR_WRONG_DVD" and app.data is None, t.screens()
    app.hmi_close_all()
    # NAV while one loads: _WAITING_MAPNAV, then _NAV_ERROR_WRONG_DVD
    app.iso_path_var.set(wrong)
    app.on_power_button()
    assert app._disc_loading
    app.on_bezel_nav()
    assert t.screens() == ["Overlay_PO_WAITING_MAPNAV"], t.screens()
    loaded()
    t.settle(3)
    assert t.screens()[-1] == "Overlay_PO_NAV_ERROR_WRONG_DVD" and "Overlay_PO_WAITING_MAPNAV" not in t.screens()
    app.hmi_close_all()
    # not a disc at all: _ERROR_FAULTY_NAV_DVD
    power(junk)
    loaded()
    t.settle(3)
    assert t.screens()[-1] == "Overlay_PO_NAV_ERROR_FAULTY_NAV_DVD", t.screens()
    app.hmi_close_all()
    # the power key without the disc: insert it (the remembered one: _INSERT3)
    last = app.last_iso_path
    power(missing)
    assert t.screens()[-1] == "Overlay_PO_NAV_TEMP_DVD_INSERT4", t.screens()
    power(wrong)                                       # then not a navigation disc
    loaded()
    t.settle(3)
    assert t.screens()[-1] == "Overlay_PO_NAV_TEMP_ERROR_NO_NAV_DVD", t.screens()
    app.hmi_close_all()
    app.last_iso_path = missing
    power(missing)
    assert t.screens()[-1] == "Overlay_PO_NAV_TEMP_DVD_INSERT3", t.screens()
    app.last_iso_path = last
    app.hmi_close_all()
    # the real disc again; eject while it is still read in: _DVD_EJECT_VALIDATION first
    power(ISO_PATH)
    loaded()
    end = time.time() + 30
    while app.center_lon is None and time.time() < end:
        t.settle(3)
    assert app.data is not None and app.center_lon is not None
    if app.hmi_disc_validating():
        app.on_bezel_eject()
        assert t.screens()[-1] == "Overlay_PO_NAV_TEMP_DVD_EJECT_VALIDATION", t.screens()
        wait_gone(t, "Overlay_PO_NAV_TEMP_DVD_EJECT_VALIDATION", timeout=180)
        assert t.screens()[-1] == "Overlay_PO_NAV_TEMP_NODVD_WARNING", t.screens()
        t.press(t.top(), "Button2_1")                  # Cancel: the disc stays
    end = time.time() + 180
    while app.hmi_disc_validating() and time.time() < end:
        t.settle(3)
    assert app.data is not None
    # Continue on another disc: guidance stops, its wait, then (no maps) _NAV_ERROR_WRONG_DVD
    app.hmi_go_to_destination(hmi.HmiState.entry("DISC DEST 3", lon + 0.02, lat), ask=False)
    app.wait_route()
    power(wrong)
    assert t.screens()[-1] == "Overlay_PO_NAV_TEMP_DATABASE_DIFF", t.screens()
    t.press(t.top(), "Button1_1")                      # Continue
    assert not app.hmi.guidance
    if app._disc_loading:
        assert "Overlay_PO_WAITING_NAV_DATABASE_DIFF" in t.screens(), t.screens()
    loaded()
    t.settle(3)
    assert t.screens()[-1] == "Overlay_PO_NAV_ERROR_WRONG_DVD" and app.data is None, t.screens()
    app.hmi_close_all()
    app.hmi.destination = None
    app.hmi.save()
    log("map disc: new disc while guiding (Cancel / Continue + wait), eject chain (guidance, route "
        "calculation, destination entry, no guidance, wait, validation), no disc (NAV / MAP), wrong / "
        "unreadable disc, power without a disc (insert / last-used), wait while loading -- OK")


# ------------------------------------------------- route, map and guidance

def _pushup_press(t, pu, text):
    """Press the push-up item whose label holds `text`."""
    for c in pu.tree["children"]:
        lab = next((k.get("Text") for k in c.get("children", []) if k.get("cls") == "WLabel"), "") or ""
        if text.lower() in lab.lower():
            t.press(pu, c["name"])
            return
    raise AssertionError("no push-up item %r" % text)


def check_route_map_screens(t):
    """The firmware's route / map flows: object options by journey (replace
    pop-ups, tour full hint, user congestion), the map push-up (map route
    options, flag destination, temporary memory full), NAV main's Route
    push-up and destination details, the route-select and demo screens, the
    calculation error, the map manoeuvre list, the route list detail, the
    delete lists' map buttons, the split-screen tour plan, TMC screens."""
    import rns510_route as rr
    app = t.app
    app.hmi_close_all()
    app._map_bar_hidden = False
    app.hmi_car_centre()
    t.settle()
    lon, lat = SOFIA
    app.hmi.memory = []
    dest = hmi.HmiState.entry("RMG DEST", 23.3190, 42.6855)
    app.hmi_go_to_destination(dest, ask=False)
    app.wait_route()
    t.settle()
    assert app.route is not None
    o = {"type": "poi", "name": "RMG POI", "lon": lon + 0.003, "lat": lat, "category": ""}
    # one destination with guidance: _SINGLE; As dest. asks, Replace takes it
    assert fwm.object_journey(app) == "SINGLE"
    opt = fwm.object_options(app, o)
    t.settle()
    assert opt.screen == "Menu_MAP_OBJECT_OPTIONS_POI_SINGLE" and opt.texts["LabelText_1"].endswith("RMG POI")
    t.press(opt, "ButtonDestination_1")
    assert t.screens()[-1] == "Overlay_PO_MAP_OBJECT_OPTIONS_REPLACE_DEST_CONFIRM", t.screens()
    t.press(t.top(), "Button1_1")
    assert app.hmi.destination["name"] == "RMG POI" and app.hmi.guidance
    app.wait_route()
    # a full tour: Stopover gives the "max. 10 stopover dest." hint
    app.hmi.stopovers = [hmi.HmiState.entry("S%d" % k, lon + 0.001 * k, lat) for k in range(hmi.STOPOVER_LIMIT)]
    assert fwm.object_journey(app) == "TOUR"
    opt = fwm.object_options(app, dict(o, name="RMG TWO"))
    t.settle()
    assert opt.screen == "Menu_MAP_OBJECT_OPTIONS_POI_TOUR"
    t.press(opt, "ButtonInermDest_1")
    assert t.screens()[-1] == "Overlay_PO_MAP_OBJECT_OPTIONS_DEST_HINT", t.screens()
    t.press(t.top(), "Button1_1")
    t.press(opt, "ButtonDestination_1")
    assert t.screens()[-1] == "Overlay_PO_MAP_OBJECT_OPTIONS_REPLACE_TOUR", t.screens()
    t.press(t.top(), "Button2_1")                 # Cancel: the tour stays
    assert len(app.hmi.stopovers) == hmi.STOPOVER_LIMIT
    app.hmi.stopovers = []
    app.hmi_close_all()
    app.hmi_go_to_destination(dest, ask=False)
    app.wait_route()
    t.settle()
    # the map push-up: Route options -> the map's own screen; the tour's Save
    pu = fwm.nav_pushup(app)
    t.settle()
    _pushup_press(t, pu, "Route options")
    assert t.screens()[-1] == "Menu_MAP_ROUTE_OPTIONS", t.screens()
    app.hmi_close_all()
    pop = fwm.save_flag_dest(app)
    t.settle()
    assert pop.screen == "Overlay_PO_NAV_SAVE_FLAGDEST" and app.hmi.memory, app.hmi.memory
    name = app.hmi.memory[0]["name"]
    assert name.startswith(app.hmi_fw.text(fwm.FLAG_DEST_TEXT)) and name in pop.texts["Text_1"], pop.texts
    t.press(pop, "Button1_1")
    app.hmi.memory = []
    # NAV main: Save is the flag destination too; the Route push-up items
    nav = fwm.nav_main(app)
    t.settle()
    t.press(nav, "Button_Save_1")
    assert t.screens()[-1] == "Overlay_PO_NAV_SAVE_FLAGDEST", t.screens()
    t.press(t.top(), "Button1_1")
    app.hmi.memory = []
    t.press(nav, "Button_4")
    pu = t.top()
    labels = [next((k.get("Text") for k in c.get("children", []) if k.get("cls") == "WLabel"), "")
              for c in pu.tree["children"]]
    assert labels[:4] == [app.hmi_fw.text(i) for i in (565, 566, 571, 570)], labels
    _pushup_press(t, pu, app.hmi_fw.text(565))   # Congestion ahead: the NAV screen
    assert t.screens()[-1] == "Menu_NAV_ROUTE_CONGESTION_AHEAD", t.screens()
    t.press(t.top(), "Close_Button_1")
    # destination details from the text area
    t.press(nav, "Text_Area_BTNField_1")
    assert t.screens()[-1] == "Menu_NAV_MAIN_GUIDANCE_SINGLEDESTMODE_DETAIL", t.screens()
    assert "RMG DEST" in t.top().texts["Text_2"]
    app.hmi_close_all()
    # temporary memory full: the pop-up, its Delete opens the list
    saved_blocks = list(app.blocks)
    app.blocks[:] = [{"name": "B%d" % k, "length": 500, "keys": set(), "points": [(lon, lat)]}
                     for k in range(fwm.TEMP_BLOCK_LIMIT)]
    pop = fwm.congestion_from_menu(app)
    t.settle()
    assert pop.screen == "Overlay_PO_NAV_ROUTE_BLOCK_TEMP_MEM_FULL"
    t.press(pop, "Button1_1")
    lst = t.top()
    assert lst.screen == "Menu_NAV_ROUTE_DEL_TEMP_CONGESTION_LIST" and len(lst.lists["List_1"]["rows"]) == 5
    assert lst.lists["List_1"]["rows"][0]["LabelText_1_1"] == "B0", lst.lists["List_1"]["rows"][0]
    # its map button: the congestion on the map, named in the title
    lst.last_event = "MapButton"
    lst.handlers["List_1"](1)
    t.settle(5)
    top = t.top()
    assert top.screen == "Menu_NAV_ROUTE_DEL_TEMP_CONGESTION_MAP" and any("B1" in str(v) for v in top.texts.values())
    top.destroy()
    app.blocks[:] = saved_blocks
    app.hmi_close_all()
    # a user congestion touched on the map: Remove takes it away
    app.blocks.append({"name": "RMG BLOCK", "length": 1000, "keys": set(), "points": [(lon, lat)]})
    bx, by = app._to_canvas_nopan(lon, lat)
    bx, by = app.canvas.tilt_project(bx + app.pan_x, by + app.pan_y)
    blk = next((x for x in app.hmi_map_objects(bx, by) if x["type"] == "block"), None)
    assert blk is not None and blk["name"] == "RMG BLOCK" and blk["ref"] is app.blocks[-1], blk
    man = fwm.object_options(app, blk)
    t.settle()
    assert man.screen == "Menu_MAP_OBJECT_OPTIONS_TRAFFICEVENT_MANUEL" and "RMG BLOCK" in man.texts["Text_2"]
    t.press(man, "ButtonRemove_1")
    assert not any(b["name"] == "RMG BLOCK" for b in app.blocks)
    app.wait_route()
    app.hmi_close_all()
    # the map manoeuvre list (split screen) and the route list with its detail
    ml = fwm.map_maneuver_list(app)
    t.settle()
    rows = ml.lists["List_1"]["rows"]
    assert ml.screen == "Menu_MAP_ROUTE_MANEUVERLIST_LIST" and rows and rows[0]["LabelText_2_1"] in ("m", "km")
    ml.handlers["List_1"](0)
    t.settle(5)
    assert t.top().screen == "Menu_MAP_ROUTE_MANEUVERLIST_DETAIL" and t.top().texts["Text_2"].startswith("In ")
    app.hmi_close_all()
    rl = fwm.route_list(app)
    t.settle()
    first = rl.lists["List_1"]["rows"][0]
    rl.handlers["List_1"](0)
    t.settle(5)
    det = t.top()
    assert det.screen == "Menu_NAV_ROUTE_ROUTELIST_DETAIL" and first["LabelText_3_1"] in det.texts["Text_2"], \
        (first, det.texts)
    app.hmi_close_all()
    # the calculation error pop-up (SystemEvent_NAV_CALC_ERROR)
    pop = fwm.route_calc_error(app)
    t.settle()
    assert pop.screen == "Overlay_PO_NAV_TEMP_ROUTE_CALC_ERROR"
    assert fwm.route_calc_error(app) is None, "only once"
    t.press(pop, "Button1_1")
    # demo mode asks: Normal mode guides without driving
    app.hmi.settings["demo_mode"] = True
    app.hmi_start_guidance()
    assert t.screens()[-1] == "Menu_NAV_CALC_ROUTE_DEMO", t.screens()
    t.press(t.top(), "Button_Normal_Mode_1")
    app.wait_route()
    assert app.demo_normal and not app.demo_active()
    app.hmi.settings["demo_mode"] = False
    app.demo_normal = False
    # the split screen's tour plan: rows per stop, a tap opens the tour plan
    app.hmi_add_stopover(hmi.HmiState.entry("RMG STOP", 23.3300, 42.6900))
    app.wait_route()
    app.hmi.settings.update(split_screen=True, split_content="TOURPLAN")
    app._map_bar_hidden = False
    end = time.time() + 5
    while app._split_screen is None and time.time() < end:
        t.settle(10)
    sp = app._split_screen
    assert sp is not None and sp.content() == "TOURPLAN", sp and sp.content()
    trows = sp.ov.lists["List_3"]["rows"]
    assert [r_["LabelText_2_3"] for r_ in trows] == ["RMG STOP", "RMG DEST"], trows
    assert trows[0]["LabelText_3_2"].endswith(("m", "km")), trows[0]
    sp.ov.handlers["List_3"](0)
    t.settle(5)
    assert t.top().screen == "Menu_NAV_TP_MAIN", t.top().screen
    app.hmi_close_all()
    app.hmi.settings.update(split_screen=False, split_content="NAV_SYMBOL")
    app.hmi_split_screen_changed()
    # dynamic route "Manual": the route around the traffic is offered; Bypass takes it
    alt = app.route
    pop = fwm.new_route_suggested(app, alt)
    t.settle()
    assert pop.screen == "Overlay_PO_NAV_TEMP_NEW_ROUTE_SUGGESTED" and rr.format_distance(alt.length) in \
        pop.texts["Text_1"], pop.texts
    t.press(pop, "Button1_1")
    assert app._traffic_bypass and app.route is alt
    app._traffic_bypass = False
    # the split map's Topographic option: the land and water under the roads
    app.hmi.settings["split_map_topo"] = False
    plain = app.split_map_image("position", 370, 296)
    app.hmi.settings["split_map_topo"] = True
    topo = app.split_map_image("position", 370, 296)
    app.hmi.settings["split_map_topo"] = False
    assert plain is not None and topo is not None and plain.tobytes() != topo.tobytes(), "topographic"
    # TMC: the update screen while gathering, "No TMC station found."
    app._traffic_busy = True
    p = fwm.traffic(app)
    t.settle()
    assert p.screen == "Menu_TRAFFIC_TMC_LIST_UPDATE"
    app._traffic_busy = False
    t.settle(30)
    assert t.top().screen in ("Menu_TRAFFIC_TMC_NO_MSG", "Menu_TRAFFIC_TMC_OVERVIEW"), t.top().screen
    app.hmi_close_all()
    pop = fwm.tmc_station_notfound(app)
    assert pop.screen == "Overlay_PO_TRAFFIC_TEMP_TMC_STATION_NOTFOUND"
    app.hmi_close_all()
    app.hmi_stop_guidance()
    app.hmi.destination, app.hmi.stopovers = None, []
    app.hmi_car_centre()
    t.settle()
    log("route / map flows: object options SINGLE / TOUR (replace, tour-full hint), map route options, flag "
        "destination, NAV Route push-up (565/566/571/570), NAV congestion, destination details, temporary "
        "memory full -> list -> congestion map, user congestion removed, map manoeuvre list, route list detail, "
        "calculation error, demo question, split-screen tour plan and topographic, traffic bypass offer, "
        "TMC update / no station -- OK")


def check_long_press(t):
    """Long press (the buttons' LongPressTime): let go before it is a normal
    press, held it is the long action; the address speller's long OK takes
    the street and goes straight to the destination (OKButtonLongpressed)."""
    app = t.app
    app.hmi_close_all()
    t.settle()
    got = []
    pn = fwm.FwPanel(app, "Overlay_PO_NAV_TEMP_ROUTE_CALC_ERROR",
                     handlers={"Button1_1": lambda: got.append("short"), "Button1_1@long": lambda: got.append("long")})
    t.settle()
    ux, uy = next((x + w / 2.0, y + h / 2.0) for (n, _e, x, y, w, h, _s) in pn.hotspots if n == "Button1_1")
    cx, cy = t.canvas_xy(ux, uy)
    app._on_drag_start(Ev(cx, cy))
    t.settle(5)
    app._on_drag_end(Ev(cx, cy))
    t.settle(5)
    assert got == ["short"], got
    app._on_drag_start(Ev(cx, cy))
    end = time.time() + fwm.LONG_PRESS_MS / 1000.0 + 1.5
    while not got[1:] and time.time() < end:
        t.settle(5)
    app._on_drag_end(Ev(cx, cy))
    t.settle(5)
    assert got == ["short", "long"], got
    pn.destroy()
    # the street speller held on OK: the address becomes the destination
    data = app.data
    if not data.address_data_ready:
        app._hmi_load_address_data()
        end = time.time() + 180
        while not data.address_data_ready:
            assert time.time() < end, "address data"
            t.settle(5)
    app.hmi.destination, app.hmi.stopovers, app.hmi.guidance = None, [], False
    dlg = viewer.AddressEntryDialog(app)
    t.settle()
    for k, v in (("country", "BALGARIA"), ("city", "SOFIA")):
        dlg.values[k] = v
        dlg.value_vars[k].set(v)
    sp = dlg._open_speller("street")
    t.settle()
    for ch in "VITOSHA":
        sp._on_key(ch)
    t.settle(5)
    p = t.top()
    ok = next(n for n in p.handlers if n.endswith("@long") and n.startswith("Key_"))
    p.handlers[ok]()
    t.settle(10)
    end = time.time() + 30
    while not app.hmi.destination and time.time() < end:
        t.settle(5)
    assert app.hmi.destination and "VITOSHA" in app.hmi.destination["name"].upper(), app.hmi.destination
    assert not any(str(getattr(w, "screen", "")).endswith("_FOLLOWUP_EU") for w in app.hmi_widgets), t.screens()
    app.wait_route()
    app.hmi_close_all()
    app.hmi_stop_guidance()
    app.hmi.destination = None
    app.hmi_car_centre()
    t.settle()
    log("long press: let go -> press, held %d ms -> long action; street speller long OK -> destination "
        "without the follow-up -- OK" % fwm.LONG_PRESS_MS)


def main(shared=None):
    """`shared` (from run_all_tests.py) may hold the "root" window and the
    loaded "data" of a suite run before; this suite then reuses both."""
    if not os.path.exists(fwm.DEFAULT_FIRMWARE) or not os.path.exists(ISO_PATH):
        print("SKIPPED: needs %s and %s" % (fwm.DEFAULT_FIRMWARE, ISO_PATH))
        return
    shared = shared if shared is not None else {}
    t = Harness(shared.get("root"))
    t.load_map(data=shared.get("data"))
    for check in (check_layout,
                  check_centre_point,
                  check_map_bar,
                  check_map_tap,
                  check_poi_points,
                  check_poi_steady,
                  check_threshold_and_tmc,
                  check_map_gps,
                  check_preview_maps,
                  check_spellers,
                  check_palettes,
                  check_wait_popup,
                  check_nav_screens,
                  check_joystick,
                  check_driving,
                  check_route,
                  check_tours,
                  check_demo_and_extras,
                  check_route_extras,
                  check_router_bans_tolls,
                  check_traffic_and_more,
                  check_memory_poi_sd,
                  check_not_in_firmware,
                  check_keyboard_layouts,
                  check_extras_and_lanes,
                  check_poi_select,
                  check_personal_poi,
                  check_poi_search_screens,
                  check_poi_wait_and_no_disc,
                  check_house_numbers,
                  check_list_search,
                  check_split_screen,
                  check_wp_editing,
                  check_accent_popups,
                  check_dest_memory_tours,
                  check_wp_more,
                  check_address_sd_more,
                  check_setup_system,
                  check_route_map_screens,
                  check_long_press,
                  check_map_disc):                # last: it takes the disc out
        only = os.environ.get("FW_CHECKS")          # e.g. FW_CHECKS=check_extras_and_lanes
        if only and check.__name__ not in only.split(","):
            continue
        t.root.title("Testing: %s" % check.__name__[6:].replace("_", " "))
        check(t)
    if "root" not in shared:
        t.root.destroy()
    log("ALL FIRMWARE MENU TESTS PASSED")


if __name__ == "__main__":
    main()
