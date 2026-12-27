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
    # a destination is set: the _TOUR screen (Stopover / As dest.)
    assert t.screens()[-1] == "Menu_MAP_OBJECT_OPTIONS_POI_TOUR", t.screens()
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
    assert t.screens()[-1] == "Menu_MAP_OBJECT_OPTIONS_FAV_TOUR", t.screens()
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
    assert rl.lists["List_1"]["rows"][-1].endswith("NDK"), rl.lists["List_1"]["rows"][-3:]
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
    lst = fwm.load_tour_list(app)
    t.settle()
    assert lst.lists["List_1"]["rows"] == ["MY TOUR"]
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
    assert any(getattr(w, "is_pushup", False) for w in app.hmi_widgets), "alternatives push-up"
    second = app.route_alternatives[1][1]
    app.hmi_pick_route(1)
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
    lst.handlers["List_1"](1)
    t.settle()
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
    k = len(rows) - 1
    assert sm.lists["List_1"]["colors"] == {k: fwm.UNREAL_COLOR} and fwm.UNREAL_NOTE in rows[k][0]
    sm.handlers["List_1"](k)
    t.settle(5)
    om = t.top()
    assert om.screen == "Menu_MAP_SETUP_USERMAP_MAIN" and om.states["ButtonCalibrate_1"] == "disabled"
    t.press(om, "ButtonImportMap_1")
    il = t.top()
    assert il.screen == "Menu_MAP_SETUP_USERMAP_SD_IMPORT_SEL" and il.lists["List_1"]["rows"] == ["campus.png"]
    il.handlers["List_1"](0)
    t.settle(5)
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
    assert cats[root]["name"] == "main vw", cats[root]
    assert fwm.poi_partition_filter(app) is None, "never changed: every category drawn"
    # Setup Map "Select map details" is a push row (VWPushButton template) opening it
    sp = fwm.setup_map(app)
    t.settle()
    t.press(sp, ("List_1", 2))
    p = t.top()
    assert p.screen == "Menu_MAP_SETUP_POI_SELECT", t.screens()
    names = [r.get("LabelText_2") or r.get("LabelText_3") for r in p.lists["Browser_1"]["rows"]]
    assert names[:3] == ["all vw", "car and travel vw", "dining and shopping"], names
    assert "search in all" not in names, "a search entry, not a map category"
    assert p.states["Up_Button_1"] == "disabled", "the root has no Up"
    empty_icons = p.render_image().crop((30, 412, 64, 451))
    t.press(p, "Button_DeselectAll_1")
    assert st["poi_categories"] == [] and fwm.poi_partition_filter(app) == set()
    app._redraw()
    t.settle()
    assert not app._rendered_pois, "nothing selected: no POIs on the map"
    # into "car and travel vw", tick gas station
    t.press(p, ("Browser_1", names.index("car and travel vw")))
    assert p.states["Up_Button_1"] == "normal"
    rows = p.lists["Browser_1"]["rows"]
    k = next(r for r, row in enumerate(rows) if row.get("LabelText_3") == "gas station")
    assert rows[k]["LabelCanvas_2"] is not None, "the category's POI icon"
    t.press(p, ("Browser_1", k))
    gas = next(c for c, v in cats.items() if v["name"] == "gas station")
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
    free = [r for r, row in enumerate(rows) if row.get("LabelText_3") != "gas station"]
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


def rroute_dist(a, b):
    import rns510_route as rr
    return rr.dist_m(a[0], a[1], b[0], b[1])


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
                  check_traffic_and_more,
                  check_memory_poi_sd,
                  check_not_in_firmware,
                  check_keyboard_layouts,
                  check_extras_and_lanes,
                  check_poi_select,
                  check_house_numbers,
                  check_list_search,
                  check_split_screen,
                  check_wp_editing,
                  check_accent_popups):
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
