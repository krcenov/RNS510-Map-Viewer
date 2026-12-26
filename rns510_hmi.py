"""On-screen menus for the RNS510 map viewer, built from the head unit's own
HMI definitions in firmware 1500 (A_HDD.frg): the screen list and each
screen's buttons and transitions come from the vdo/rns/ui Menu_*Rules
classes, and every label is the English text from Language_EnglishUK.bgl
(HMI_TEXT, keyed by string index; research/bgl_reader.py reads the table).

Details: wiki Map Viewer Tool."""

import json
import math
import time
import tkinter as tk

import numpy as np

# Language_EnglishUK.bgl strings used by these screens: {index: text}.
HMI_TEXT = {
    252: "Latitude:", 253: "Longitude:", 255: "Use current position",
    256: "Topographic", 257: "Traffic", 305: "Day/night", 306: "POIs in map",
    327: "Navigation", 337: "Route options", 338: "Save", 366: "Pos. map", 368: "Overview",
    542: "Current position:",
    575: "City/P.cd.", 576: "Country", 577: "Intersect.", 578: "Address entry", 579: "Number",
    349: "Cancel", 733: "Stopover destination", 734: "New destination", 529: "Av. speed for time calc.", 530: "Fast", 532: "Medium", 534: "Slow",
    2600: "Brightness", 2601: "Medium", 2603: "Brighter", 2605: "Darker", 2607: "Brightest", 2609: "Darkest",
    2618: "Touch screen feedback", 2619: "Off", 2621: "On", 2955: "Favourite TMC station",
    1051: "Dest. memory", 1056: "Last dests.", 1060: "Fav. dest.", 3280: "Version info",
    580: "Map", 581: "OK", 582: "POI", 583: "Save", 584: "Start", 585: "Street",
    626: "Address", 628: "SD destinations", 629: "Home", 631: "Last destinations", 632: "Map/GPS",
    633: "Dest. memory", 634: "POI", 635: "New destination", 636: "Fav. destinations",
    637: "Latitude", 638: "Longitude", 639: "GPS coordinates entry", 640: "OK",
    658: "Loading...", 661: "Select POI category", 662: "POI search", 671: "OK", 672: "Start",
    706: "Near city", 707: "Near dest.", 708: "Position", 709: "Near a dest. mem. entry",
    710: "Near a last destination", 711: "Select point on map", 712: "Along the route",
    713: "Please select search area", 714: "All categories", 721: "Near %1",
    724: "Search radius:", 726: "Search area",
    799: "Load destination", 804: "Edit memory", 811: "Save destination", 815: "Memory",
    816: "New\ndest.", 817: "Curr. pos.", 832: "Route", 846: "Home", 847: "Destination",
    848: "Start", 849: "Stop",
    955: "Options", 957: "Fastest", 959: "Shortest", 956: "Most economic", 962: "Dynamic route",
    961: "Automatic", 963: "Manual", 965: "Off", 967: "Ferries", 968: "Motorways", 969: "Route",
    973: "Route options", 974: "Toll roads", 975: "Tunnels",
    1039: "Show on map", 1048: "Destination:\n%1", 1049: "Destination memory",
    1053: "Last destinations", 1058: "Favourite destinations", 1068: "Map", 1069: "Save",
    1073: "Current position", 1075: "Enter home address",
    1076: "No home address defined.\nPlease define your home address by\nsetting your current position as home\n"
          "or via destination input.",
    1077: "Set current position", 1078: "Delete", 1079: "Edit", 1081: "Current home address:\n%1",
    1531: "Your current position\nhas been saved in\ndestination memory\nas %1.",
    1546: "Home address saved:\n%1",
    2611: "Day / Night", 2612: "Automatic", 2614: "Day", 2616: "Night", 2664: "Switch off display",
    2667: "Setup Map", 2669: "Setup Navigation", 2673: "Setup Traffic information", 2666: "Setup Display",
    2672: "Setup System",
    2678: "Display", 2679: "Map", 2680: "Media", 2681: "Navigation", 2682: "Telephone", 2683: "Radio",
    2684: "System", 2685: "Traffic information", 2686: "Video", 2687: "Voice control", 2688: "Setup",
    2708: "Nav. announcements", 2711: "On", 2713: "Dynamic", 2715: "Define home address",
    2716: "Advanced navigation settings", 2718: "Dest. guidance symbol", 2719: "2D", 2721: "3D",
    2723: "Select map details", 2724: "Show speed limitation", 2725: "Split-screen",
    2730: "Suggest 3 alternative routes", 2732: "Time display", 2733: "Time of arrival",
    2735: "Remaining time", 2738: "Show VIP destination symbols",
    1411: "Demo mode", 2957: "TMC filter", 2959: "All", 2961: "On route",
    2963: "Traffic programme (TP)", 2972: "Traffic information", 3283: "Traffic messages",
    3287: "No message available.",
}


def T(index, *args):
    """Firmware text `index`, with %1, %2 ... replaced by `args`."""
    text = HMI_TEXT[index]
    for i, a in enumerate(args, 1):
        text = text.replace("%%%d" % i, str(a))
    return text


# Look: black screen, grey-framed buttons with white text (the RNS510 skin).
HMI_BG = "#000000"
HMI_FG = "#f2f2f2"
HMI_FG_DIM = "#8c939c"
HMI_BTN_BG = "#1b1f25"
HMI_BTN_ACTIVE = "#33404e"
HMI_BTN_BORDER = "#6d7682"
HMI_BTN_DISABLED_FG = "#4d535b"
HMI_SELECTED = "#3d8fd6"
HMI_TITLE_FONT = ("Segoe UI", 13)
HMI_FONT = ("Segoe UI", 10)
HMI_SMALL_FONT = ("Segoe UI", 9)

LAST_DEST_LIMIT = 50
STOPOVER_LIMIT = 10
TOUR_LIMIT = 50            # saved tours kept (the viewer's limit)
POI_RESULT_LIMIT = 200
POI_RADII_KM = (5, 20, 60, 200)


def lonlat_dist_km(lon1, lat1, lon2, lat2):
    """Equirectangular distance in km (numpy-friendly)."""
    k = math.pi / 180.0
    x = (np.asarray(lon2) - lon1) * k * np.cos((np.asarray(lat2) + lat1) * 0.5 * k)
    y = (np.asarray(lat2) - lat1) * k
    return np.sqrt(x * x + y * y) * 6371.0


def format_dms(value, pos, neg):
    hemi = pos if value >= 0 else neg
    v = abs(value)
    d = int(v)
    m = (v - d) * 60
    s = (m - int(m)) * 60
    return "%s %d° %02d' %04.1f\"" % (hemi, d, int(m), s)


# ----------------------------------------------------------------- state

class HmiState:
    """Destination, home, destination lists and Setup values, kept in the
    viewer's JSON config under "hmi"."""

    DEFAULT_SETTINGS = {
        "route": "Fastest", "dynamic_route": "Off",
        "avoid_motorways": False, "avoid_ferries": False, "avoid_tolls": False, "avoid_tunnels": False,
        "day_night": "Day", "guidance_symbol": "2D", "split_screen": False, "vip_symbols": True,
        "time_display": "Time of arrival", "announcements": "On", "alt_routes": False, "demo_mode": False,
        "tmc_filter": "All", "tp": True, "auto_zoom": False,
    }

    def __init__(self, config_path):
        self.config_path = config_path
        self.destination = None
        self.home = None
        self.memory = []
        self.last = []
        self.favourites = []
        self.stopovers = []
        self.guidance = False      # route guidance running (NAV "Start" / "Stop")
        self.tours = []            # saved tours: {"name", "entries": [stopovers..., destination]}
        self.tour_name = None      # name of the loaded / saved tour, if any
        self.wp_mode = False       # waypoint navigation (NAV ..._WPMODE screens)
        self.wp_tours = []         # saved waypoint tours: {"name", "points": [{"lon", "lat"}]}
        self.settings = dict(self.DEFAULT_SETTINGS)
        self._load()

    def _read_config(self):
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _load(self):
        h = self._read_config().get("hmi") or {}
        self.home = h.get("home")
        self.destination = h.get("destination")
        self.memory = list(h.get("memory") or [])
        self.last = list(h.get("last") or [])
        self.favourites = list(h.get("favourites") or [])
        self.stopovers = list(h.get("stopovers") or [])
        self.guidance = bool(h.get("guidance", self.destination is not None))
        self.tours = list(h.get("tours") or [])
        self.tour_name = h.get("tour_name")
        self.wp_mode = bool(h.get("wp_mode", False))
        self.wp_tours = list(h.get("wp_tours") or [])
        self.settings.update(h.get("settings") or {})

    def save(self):
        data = self._read_config()
        data["hmi"] = {"home": self.home, "destination": self.destination, "memory": self.memory,
                       "last": self.last, "favourites": self.favourites, "stopovers": self.stopovers,
                       "guidance": self.guidance, "tours": self.tours, "tour_name": self.tour_name,
                       "wp_mode": self.wp_mode, "wp_tours": self.wp_tours,
                       "settings": self.settings}
        try:
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
        except OSError:
            pass

    @staticmethod
    def entry(name, lon, lat):
        return {"name": name, "lon": round(float(lon), 6), "lat": round(float(lat), 6)}

    def set_destination(self, entry):
        self.destination = entry
        self.guidance = True
        self.tour_name = None
        self.last = [e for e in self.last if (e["lon"], e["lat"]) != (entry["lon"], entry["lat"])]
        self.last.insert(0, entry)
        del self.last[LAST_DEST_LIMIT:]
        self.save()

    def add_stopover(self, entry):
        if len(self.stopovers) < STOPOVER_LIMIT:
            self.stopovers.append(entry)
            self.save()

    def add_to_memory(self, entry):
        if not any((e["lon"], e["lat"]) == (entry["lon"], entry["lat"]) for e in self.memory):
            self.memory.append(entry)
            self.memory.sort(key=lambda e: e["name"].upper())
            self.save()

    def tour(self):
        """Stopovers in order, then the destination."""
        return list(self.stopovers) + ([self.destination] if self.destination else [])

    def set_tour(self, entries):
        """Store a reordered / shortened tour: the last entry becomes the
        destination, the others the stopovers."""
        self.stopovers = list(entries[:-1])
        self.destination = entries[-1] if entries else None
        if not entries:
            self.guidance = False
        self.save()

    def save_tour(self, name):
        """Store the current tour under `name` (replacing one of that name)."""
        entries = self.tour()
        self.tours = [t for t in self.tours if t["name"] != name]
        self.tours.append({"name": name, "entries": entries})
        self.tours.sort(key=lambda t: t["name"].upper())
        del self.tours[TOUR_LIMIT:]
        self.tour_name = name
        self.save()

    def load_tour(self, tour):
        self.set_tour([dict(e) for e in tour["entries"]])
        self.guidance = True
        self.tour_name = tour["name"]
        self.save()

    def list_named(self, which):
        return {"memory": self.memory, "last": self.last, "fav": self.favourites}[which]


# --------------------------------------------------------------- widgets

def hmi_button(parent, text, command, state="normal", width=None, selected=False, font=HMI_FONT):
    b = tk.Button(parent, text=text, command=command, state=state, bg=HMI_BTN_BG,
                  fg=HMI_SELECTED if selected else HMI_FG, activebackground=HMI_BTN_ACTIVE,
                  activeforeground=HMI_FG, disabledforeground=HMI_BTN_DISABLED_FG, relief="flat", bd=0,
                  highlightthickness=1, highlightbackground=HMI_SELECTED if selected else HMI_BTN_BORDER,
                  highlightcolor=HMI_BTN_BORDER, font=font, padx=10, pady=6, cursor="hand2",
                  justify="center", wraplength=0)
    if width:
        b.configure(width=width)
    return b


class HmiScreen(tk.Frame):
    """Full-screen menu inside the unit's screen: a title row (clicking it,
    like the firmware's TopRow_Button, goes back), a body and a bottom row."""

    def __init__(self, app, title, full=True):
        super().__init__(app.screen_frame, bg=HMI_BG)
        self.app = app
        app.hmi_register(self)
        self.title_var = tk.StringVar(value=title)
        if title is not None:
            top = tk.Frame(self, bg=HMI_BG, cursor="hand2")
            top.pack(fill="x", padx=12, pady=(8, 2))
            lbl = tk.Label(top, textvariable=self.title_var, bg=HMI_BG, fg=HMI_FG, font=HMI_TITLE_FONT,
                           anchor="w", cursor="hand2")
            lbl.pack(side="left", fill="x", expand=True)
            back = tk.Label(top, text="⮌", bg=HMI_BG, fg=HMI_FG, font=("Segoe UI", 14), cursor="hand2")
            back.pack(side="right")
            for w in (top, lbl, back):
                w.bind("<Button-1>", lambda e: self.back())
            tk.Frame(self, bg=HMI_BTN_BORDER, height=1).pack(fill="x", padx=12)
        # Bottom row and status line are packed before the body so a tall
        # body (a long list) can never squeeze them out.
        self.bottom = tk.Frame(self, bg=HMI_BG)
        self.bottom.pack(fill="x", side="bottom", padx=12, pady=(0, 10))
        self.status_var = tk.StringVar(value="")
        tk.Label(self, textvariable=self.status_var, bg=HMI_BG, fg=HMI_FG_DIM, font=HMI_SMALL_FONT,
                 anchor="w", justify="left", wraplength=520).pack(fill="x", side="bottom", padx=12)
        self.body = tk.Frame(self, bg=HMI_BG)
        self.body.pack(fill="both", expand=True, padx=12, pady=6)
        if full:
            self.place(relx=0, rely=0, relwidth=1, relheight=1)
            self.lift()

    def back(self):
        self.destroy()

    def bottom_button(self, text, command, state="normal"):
        b = hmi_button(self.bottom, text, command, state=state)
        b.pack(side="left", expand=True, fill="both", padx=3)
        return b


class PushUpMenu(tk.Frame):
    """Push-up list (GUI_PushUp_*): a short list of actions rising from the
    bottom of the screen; a choice, or its opener pressed again, closes it."""

    def __init__(self, app, items):
        for w in list(app.hmi_widgets):
            if isinstance(w, PushUpMenu):
                w.destroy()
                return
        super().__init__(app.screen_frame, bg=HMI_BTN_BORDER)
        self.app = app
        app.hmi_register(self)
        inner = tk.Frame(self, bg=HMI_BG)
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        for text, cmd, state in items:
            b = hmi_button(inner, text, lambda c=cmd: self._pick(c), state=state)
            b.configure(anchor="w")
            b.pack(fill="x", padx=6, pady=3)
        hmi_button(inner, "⮌", self.destroy).pack(fill="x", padx=6, pady=(3, 6))
        self.update_idletasks()
        self.place(relx=0.25, rely=0.84, y=-self.winfo_reqheight(), relwidth=0.5, anchor="nw")
        self.lift()

    def _pick(self, cmd):
        self.destroy()
        cmd()


class ListScreen(HmiScreen):
    """Scrolling selection list (the firmware's VWList screens)."""

    def __init__(self, app, title, rows, on_pick, empty_text=""):
        super().__init__(app, title)
        self.on_pick = on_pick
        frame = tk.Frame(self.body, bg=HMI_BG)
        frame.pack(fill="both", expand=True)
        self.listbox = tk.Listbox(frame, bg=HMI_BG, fg=HMI_FG, font=HMI_FONT, selectbackground=HMI_BTN_ACTIVE,
                                  selectforeground=HMI_FG, activestyle="none", relief="flat", bd=0,
                                  highlightthickness=1, highlightbackground=HMI_BTN_BORDER)
        scroll = tk.Scrollbar(frame, command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.listbox.pack(side="left", fill="both", expand=True)
        self.listbox.bind("<Double-Button-1>", lambda e: self._ok())
        self.set_rows(rows, empty_text)

    def set_rows(self, rows, empty_text=""):
        self.rows = list(rows)
        self.listbox.delete(0, "end")
        for r in self.rows:
            self.listbox.insert("end", r[0])
        if self.rows:
            self.listbox.selection_set(0)
            self.status_var.set("")
        else:
            self.status_var.set(empty_text)

    def selected(self):
        sel = self.listbox.curselection()
        return self.rows[sel[0]] if sel else None

    def _ok(self):
        row = self.selected()
        if row is not None:
            self.on_pick(row)


# ------------------------------------------------------------------- NAV

class NavMainScreen(HmiScreen):
    """Menu_NAV_MAIN_NOGUIDANCE_SINGLEDESTMODE: destination summary plus
    New dest. / Memory / Route / Curr. pos. / Start."""

    def __init__(self, app):
        super().__init__(app, T(327))
        self.dest_var = tk.StringVar()
        tk.Label(self.body, textvariable=self.dest_var, bg=HMI_BG, fg=HMI_FG, font=("Segoe UI", 12),
                 justify="left", anchor="nw").pack(fill="both", expand=True, pady=10)
        self.bottom_button(T(816), lambda: DestInputMainScreen(app))
        self.bottom_button(T(815), self._memory_menu)
        self.bottom_button(T(832), lambda: RouteOptionsScreen(app))
        self.bottom_button(T(817), lambda: CurrentPositionScreen(app))
        self.start_btn = self.bottom_button(T(848), self._start)
        self.refresh()

    def refresh(self):
        d = self.app.hmi.destination
        self.dest_var.set(T(1048, d["name"]) if d else T(1048, "—"))
        self.start_btn.configure(state="normal" if d else "disabled")

    def _memory_menu(self):
        has_dest = self.app.hmi.destination is not None
        PushUpMenu(self.app, [
            (T(799), lambda: DestListScreen(self.app, "memory"), "normal"),
            (T(811), self._save_destination, "normal" if has_dest else "disabled"),
            (T(804), lambda: DestListScreen(self.app, "memory", edit=True), "normal"),
        ])

    def _save_destination(self):
        self.app.hmi.add_to_memory(self.app.hmi.destination)
        self.status_var.set("%s: %s" % (T(811), self.app.hmi.destination["name"]))

    def _start(self):
        d = self.app.hmi.destination
        if d:
            self.app.hmi_go_to_destination(d)


class DestInputMainScreen(HmiScreen):
    """Menu_NAV_DEST_INPUT_MAIN_EU ("New destination")."""

    def __init__(self, app):
        super().__init__(app, T(635))
        grid = tk.Frame(self.body, bg=HMI_BG)
        grid.pack(fill="both", expand=True, pady=6)
        items = [
            (T(626), self._address, "normal"), (T(634), self._poi, "normal"),
            (T(632), self._map_gps, "normal"), (T(629), self._home, "normal"),
            (T(631), lambda: DestListScreen(app, "last"), "normal"),
            (T(633), lambda: DestListScreen(app, "memory"), "normal"),
            (T(636), lambda: DestListScreen(app, "fav"), "normal"),
            (T(628), None, "disabled"),
        ]
        for i, (text, cmd, state) in enumerate(items):
            b = hmi_button(grid, text, cmd or (lambda: None), state=state)
            b.grid(row=i // 2, column=i % 2, sticky="nsew", padx=4, pady=4)
        for c in range(2):
            grid.grid_columnconfigure(c, weight=1)
        for r in range(4):
            grid.grid_rowconfigure(r, weight=1)

    def _address(self):
        self.app.hmi_open_address_entry()

    def _poi(self):
        lon, lat = self.app.hmi_view_center()
        PoiLocationScreen(self.app, lon, lat, T(708))

    def _map_gps(self):
        MapGpsScreen(self.app, on_ok=lambda e: self.app.hmi_go_to_destination(e))

    def _home(self):
        home = self.app.hmi.home
        if home:
            self.app.hmi_go_to_destination(home)
        else:
            HomeSetupScreen(self.app)


class DestListScreen(ListScreen):
    """Menu_NAV_SELECT_LASTDEST_LIST / _DESTMEM_LIST / _TOPDEST_LIST."""

    TITLES = {"last": 1053, "memory": 1049, "fav": 1058}

    def __init__(self, app, which, edit=False):
        self.which = which
        entries = app.hmi.list_named(which)
        super().__init__(app, T(self.TITLES[which]), [(e["name"], e) for e in entries],
                         self._pick, empty_text="(empty)")
        self.bottom_button(T(1039), self._show)
        self.bottom_button(T(1078), self._delete)
        if which != "fav":
            self.bottom_button(T(672), self._ok)
        if edit:
            self.title_var.set("%s - %s" % (T(self.TITLES[which]), T(804)))

    def _pick(self, row):
        self.app.hmi_go_to_destination(row[1])

    def _show(self):
        row = self.selected()
        if row:
            self.app.hmi_close_all()
            self.app.hmi_show_on_map(row[1]["lon"], row[1]["lat"])

    def _delete(self):
        row = self.selected()
        if not row:
            return
        lst = self.app.hmi.list_named(self.which)
        if row[1] in lst:
            lst.remove(row[1])
            self.app.hmi.save()
        self.set_rows([(e["name"], e) for e in lst], "(empty)")


class HomeSetupScreen(HmiScreen):
    """Menu_NAV_SETUP_HOME_MAIN ("Enter home address")."""

    def __init__(self, app):
        super().__init__(app, T(1075))
        self.text_var = tk.StringVar()
        tk.Label(self.body, textvariable=self.text_var, bg=HMI_BG, fg=HMI_FG, font=HMI_FONT,
                 justify="left", anchor="nw").pack(fill="both", expand=True, pady=10)
        self.bottom_button(T(1077), self._set_current)
        self.bottom_button(T(1079), self._edit)
        self.delete_btn = self.bottom_button(T(1078), self._delete)
        self.refresh()

    def refresh(self):
        home = self.app.hmi.home
        self.text_var.set(T(1081, home["name"]) if home else T(1076))
        self.delete_btn.configure(state="normal" if home else "disabled")

    def _store(self, entry):
        self.app.hmi.home = HmiState.entry(entry["name"], entry["lon"], entry["lat"])
        self.app.hmi.save()
        if self.winfo_exists():
            self.refresh()
            self.status_var.set(T(1546, entry["name"]))

    def _set_current(self):
        lon, lat = self.app.hmi_view_center()
        self._store(HmiState.entry(self.app.hmi_place_name(lon, lat), lon, lat))

    def _edit(self):
        PushUpMenu(self.app, [
            (T(626), lambda: self.app.hmi_open_address_entry(on_done=self._store), "normal"),
            (T(632), lambda: MapGpsScreen(self.app, on_ok=self._store), "normal"),
        ])

    def _delete(self):
        self.app.hmi.home = None
        self.app.hmi.save()
        self.refresh()


class CurrentPositionScreen(HmiScreen):
    """Menu_NAV_CURR_POS_MAIN: where the map is centred (the viewer has no
    GPS, so the map centre stands in for the car position)."""

    def __init__(self, app):
        super().__init__(app, T(1073))
        lon, lat = app.hmi_view_center()
        self.entry = HmiState.entry(app.hmi_place_name(lon, lat), lon, lat)
        text = "%s\n%s\n\n%s  %s\n%s  %s" % (
            T(542), self.entry["name"], T(252), format_dms(lat, "N", "S"), T(253), format_dms(lon, "E", "W"))
        tk.Label(self.body, text=text, bg=HMI_BG, fg=HMI_FG, font=HMI_FONT, justify="left",
                 anchor="nw").pack(fill="both", expand=True, pady=10)
        self.bottom_button(T(338), self._save)

    def _save(self):
        self.app.hmi.add_to_memory(self.entry)
        self.status_var.set(T(1531, self.entry["name"]).replace("\n", " "))


class RouteOptionsScreen(HmiScreen):
    """Menu_NAV_ROUTE_OPTIONS. The viewer does not calculate routes; the
    choices are kept for when it does."""

    def __init__(self, app):
        super().__init__(app, T(973))
        self.rows = []
        self._choice_row(T(969), "route", [T(957), T(959), T(956)])
        self._choice_row(T(962), "dynamic_route", [T(965), T(963), T(961)])
        for key, idx in (("avoid_motorways", 968), ("avoid_ferries", 967),
                         ("avoid_tolls", 974), ("avoid_tunnels", 975)):
            self._toggle_row(T(idx), key)
        self.status_var.set("Ticked road types are avoided.")

    def _choice_row(self, label, key, choices):
        row = tk.Frame(self.body, bg=HMI_BG)
        row.pack(fill="x", pady=3)
        tk.Label(row, text=label, bg=HMI_BG, fg=HMI_FG, font=HMI_FONT, anchor="w", width=16).pack(side="left")
        btns = []

        def pick(c):
            self.app.hmi.settings[key] = c
            self.app.hmi.save()
            for b, cc in btns:
                sel = cc == c
                b.configure(fg=HMI_SELECTED if sel else HMI_FG,
                            highlightbackground=HMI_SELECTED if sel else HMI_BTN_BORDER)
        for c in choices:
            b = hmi_button(row, c, lambda c=c: pick(c), selected=self.app.hmi.settings.get(key) == c,
                           font=HMI_SMALL_FONT)
            b.pack(side="left", padx=3, expand=True, fill="x")
            btns.append((b, c))

    def _toggle_row(self, label, key):
        var = tk.BooleanVar(value=bool(self.app.hmi.settings.get(key)))

        def changed():
            self.app.hmi.settings[key] = var.get()
            self.app.hmi.save()
        cb = tk.Checkbutton(self.body, text=label, variable=var, command=changed, bg=HMI_BG, fg=HMI_FG,
                            selectcolor=HMI_BTN_BG, activebackground=HMI_BG, activeforeground=HMI_FG,
                            font=HMI_FONT, anchor="w", highlightthickness=0)
        cb.pack(fill="x", pady=1)
        self.rows.append((key, var))


# -------------------------------------------------------------- Map/GPS

class CoordEntryScreen(HmiScreen):
    """Menu_NAV_DEST_INPUT_MAP_GPS_LAT / _LON: decimal-degree keypad."""

    def __init__(self, app, which, value, on_ok):
        super().__init__(app, T(637) if which == "lat" else T(638))
        self.which, self.on_ok = which, on_ok
        self.hemi = ("N" if value >= 0 else "S") if which == "lat" else ("E" if value >= 0 else "W")
        self.text_var = tk.StringVar(value="%.5f" % abs(value))
        top = tk.Frame(self.body, bg=HMI_BG)
        top.pack(fill="x", pady=4)
        self.hemi_btn = hmi_button(top, self.hemi, self._flip, width=3)
        self.hemi_btn.pack(side="left")
        tk.Label(top, textvariable=self.text_var, bg=HMI_BTN_BG, fg=HMI_FG, font=("Segoe UI", 16),
                 anchor="w", padx=8).pack(side="left", fill="x", expand=True, padx=6)
        hmi_button(top, "⌫", self._backspace, width=3).pack(side="left")
        pad = tk.Frame(self.body, bg=HMI_BG)
        pad.pack(pady=6)
        for i, k in enumerate("123456789.0"):
            hmi_button(pad, k, lambda k=k: self._key(k), width=4, font=("Segoe UI", 12, "bold")).grid(
                row=i // 3, column=i % 3, padx=3, pady=3)
        self.bottom_button(T(640), self._ok)

    def _flip(self):
        pairs = {"N": "S", "S": "N", "E": "W", "W": "E"}
        self.hemi = pairs[self.hemi]
        self.hemi_btn.configure(text=self.hemi)

    def _key(self, k):
        cur = self.text_var.get()
        if k == "." and "." in cur:
            return
        self.text_var.set(cur + k)

    def _backspace(self):
        self.text_var.set(self.text_var.get()[:-1])

    def _ok(self):
        try:
            v = float(self.text_var.get())
        except ValueError:
            self.status_var.set("Invalid coordinate.")
            return
        limit = 90 if self.which == "lat" else 180
        if v > limit:
            self.status_var.set("Invalid coordinate.")
            return
        if self.hemi in ("S", "W"):
            v = -v
        self.destroy()
        self.on_ok(v)


class NumberEntryScreen(HmiScreen):
    """House-number keypad (Menu_NAV_DEST_INPUT_HOUSENUMBER_SPELLER's job)."""

    def __init__(self, app, title, value, on_ok):
        super().__init__(app, title)
        self.on_ok = on_ok
        self.text_var = tk.StringVar(value=value or "")
        top = tk.Frame(self.body, bg=HMI_BG)
        top.pack(fill="x", pady=4)
        tk.Label(top, textvariable=self.text_var, bg=HMI_BTN_BG, fg=HMI_FG, font=("Segoe UI", 16),
                 anchor="w", padx=8).pack(side="left", fill="x", expand=True, padx=(0, 6))
        hmi_button(top, "⌫", lambda: self.text_var.set(self.text_var.get()[:-1]), width=3).pack(side="left")
        pad = tk.Frame(self.body, bg=HMI_BG)
        pad.pack(pady=6)
        for i, k in enumerate("1234567890"):
            hmi_button(pad, k, lambda k=k: self.text_var.set(self.text_var.get() + k), width=4,
                       font=("Segoe UI", 12, "bold")).grid(row=i // 5, column=i % 5, padx=3, pady=3)
        self.bottom_button(T(640), self._ok)

    def _ok(self):
        v = self.text_var.get()
        self.destroy()
        self.on_ok(v)


class MapGpsScreen(tk.Frame):
    """Menu_NAV_DEST_INPUT_MAP_GPS_MAIN: the live map with a crosshair and a
    side bar (Latitude, Longitude, zoom +/-, Save, OK). Drag the map to put
    the crosshair on the point; OK passes it to `on_ok(entry)`."""

    def __init__(self, app, on_ok, title=None):
        super().__init__(app.screen_frame, bg=HMI_BG)
        self.app, self.on_ok = app, on_ok
        app.hmi_register(self)
        self.place(relx=0.76, rely=0, relwidth=0.24, relheight=1)
        self.lift()
        tk.Label(self, text=title or T(639), bg=HMI_BG, fg=HMI_FG, font=("Segoe UI", 8), wraplength=110,
                 justify="center", cursor="hand2").pack(fill="x", padx=6, pady=(8, 4))
        self.winfo_children()[-1].bind("<Button-1>", lambda e: self.destroy())
        self.lat_var, self.lon_var = tk.StringVar(), tk.StringVar()
        for var, which in ((self.lat_var, "lat"), (self.lon_var, "lon")):
            b = hmi_button(self, "", lambda w=which: self._enter(w), font=HMI_SMALL_FONT)
            b.configure(textvariable=var)
            b.pack(fill="x", padx=6, pady=3)
        zoom = tk.Frame(self, bg=HMI_BG)
        zoom.pack(fill="x", padx=6, pady=3)
        hmi_button(zoom, "+", lambda: app.on_knob_zoom(1), font=("Segoe UI", 12, "bold")).pack(
            side="left", expand=True, fill="x", padx=(0, 2))
        hmi_button(zoom, "−", lambda: app.on_knob_zoom(-1), font=("Segoe UI", 12, "bold")).pack(
            side="left", expand=True, fill="x", padx=(2, 0))
        self.status_var = tk.StringVar()
        tk.Label(self, textvariable=self.status_var, bg=HMI_BG, fg=HMI_FG_DIM, font=("Segoe UI", 8),
                 wraplength=150, justify="left").pack(fill="x", padx=6, side="bottom", pady=(0, 6))
        hmi_button(self, T(640), self._ok).pack(fill="x", padx=6, pady=3, side="bottom")
        hmi_button(self, T(338), self._save).pack(fill="x", padx=6, pady=3, side="bottom")
        self.cross = []
        for relw, relh, w, h, x, y in ((0, 0, 2, 14, -1, -22), (0, 0, 2, 14, -1, 8),
                                       (0, 0, 14, 2, -22, -1), (0, 0, 14, 2, 8, -1)):
            f = tk.Frame(app.canvas_frame, bg="#d8262c", width=w, height=h)
            f.place(relx=0.5, rely=0.5, x=x, y=y)
            self.cross.append(f)
        self._tick()

    def _tick(self):
        if not self.winfo_exists():
            return
        lon, lat = self.app.hmi_view_center()
        self.lat_var.set(format_dms(lat, "N", "S"))
        self.lon_var.set(format_dms(lon, "E", "W"))
        self.after(250, self._tick)

    def _enter(self, which):
        lon, lat = self.app.hmi_view_center()

        def done(v):
            if which == "lat":
                self.app.hmi_show_on_map(lon, v)
            else:
                self.app.hmi_show_on_map(v, lat)
        CoordEntryScreen(self.app, which, lat if which == "lat" else lon, done)

    def _point(self):
        lon, lat = self.app.hmi_view_center()
        return HmiState.entry(self.app.hmi_place_name(lon, lat), lon, lat)

    def _save(self):
        e = self._point()
        self.app.hmi.add_to_memory(e)
        self.status_var.set("%s: %s" % (T(338), e["name"]))

    def _ok(self):
        e = self._point()
        self.destroy()
        self.on_ok(e)

    def destroy(self):
        for f in self.cross:
            try:
                f.destroy()
            except tk.TclError:
                pass
        self.cross = []
        super().destroy()


# ------------------------------------------------------------------- POI

class PoiLocationScreen(HmiScreen):
    """Menu_NAV_DEST_INPUT_POI_LOCATION_MAIN ("POI search"): search area,
    then the category list."""

    def __init__(self, app, lon, lat, area_label):
        super().__init__(app, T(662))
        self.lon, self.lat, self.area_label = lon, lat, area_label
        self.area_var = tk.StringVar()
        tk.Label(self.body, textvariable=self.area_var, bg=HMI_BG, fg=HMI_FG, font=HMI_FONT, justify="left",
                 anchor="nw").pack(fill="x", pady=8)
        hmi_button(self.body, T(726), lambda: PoiAreaScreen(app, self)).pack(fill="x", pady=4)
        hmi_button(self.body, T(661), self._categories).pack(fill="x", pady=4)
        self.refresh()

    def set_area(self, lon, lat, label):
        self.lon, self.lat, self.area_label = lon, lat, label
        self.refresh()

    def refresh(self):
        self.area_var.set("%s %s" % (T(726) + ":", self.area_label))

    def _categories(self):
        data = self.app.data
        if data is None or not getattr(data, "poi_ready", False):
            self.status_var.set(T(658) + " (POI database)")
            return
        PoiCategoryScreen(self.app, self.lon, self.lat, self.area_label)


class PoiAreaScreen(HmiScreen):
    """Menu_NAV_DEST_INPUT_POI_AREA_MAIN."""

    def __init__(self, app, location_screen):
        super().__init__(app, T(713))
        self.loc = location_screen
        dest, home = app.hmi.destination, app.hmi.home
        items = [
            (T(708), self._position, "normal"),
            (T(707), lambda: self._entry(dest), "normal" if dest else "disabled"),
            (T(629), lambda: self._entry(home), "normal" if home else "disabled"),
            (T(711), self._point_on_map, "normal"),
            (T(710), lambda: self._from_list("last"), "normal" if app.hmi.last else "disabled"),
            (T(709), lambda: self._from_list("memory"), "normal" if app.hmi.memory else "disabled"),
            (T(712), None, "disabled"),
        ]
        for text, cmd, state in items:
            hmi_button(self.body, text, cmd or (lambda: None), state=state).pack(fill="x", pady=2)

    def _set(self, lon, lat, label):
        self.loc.set_area(lon, lat, label)
        self.destroy()

    def _position(self):
        lon, lat = self.app.hmi_view_center()
        self._set(lon, lat, T(708))

    def _entry(self, e):
        self._set(e["lon"], e["lat"], T(721, e["name"]))

    def _point_on_map(self):
        self.app.hmi_hide_screens_temporarily()
        MapGpsScreen(self.app, on_ok=lambda e: (self.app.hmi_restore_screens(),
                                                self._entry(e)), title=T(711))

    def _from_list(self, which):
        ListScreen(self.app, T(DestListScreen.TITLES[which]),
                   [(e["name"], e) for e in self.app.hmi.list_named(which)],
                   lambda row: (row_screen_close(self.app), self._entry(row[1])))


def row_screen_close(app):
    """Close the top-most screen (a ListScreen that just made its pick)."""
    for w in reversed(app.hmi_widgets):
        if isinstance(w, ListScreen) and w.winfo_exists():
            w.destroy()
            return


class PoiCategoryScreen(ListScreen):
    """Menu_NAV_DEST_INPUT_POI_CATEGORY_MAIN: categories with POIs near the
    search point, widening the radius until something is found."""

    def __init__(self, app, lon, lat, area_label):
        self.lon, self.lat = lon, lat
        c = app.data.poi_cache
        idx, dist, radius = None, None, None
        for r in POI_RADII_KM:
            d_deg = r / 111.0
            near = np.nonzero((np.abs(c["lat"] - lat) <= d_deg) &
                              (np.abs(c["lon"] - lon) <= d_deg / max(math.cos(math.radians(lat)), 0.1)))[0]
            if len(near):
                # Partitions without a category name hold unnamed points.
                named_pids = np.array([pid for pid, m in c["partitions"].items() if m.get("category_name")])
                near = near[np.isin(c["partition_id"][near], named_pids)]
                if not len(near):
                    continue
                dd = lonlat_dist_km(lon, lat, c["lon"][near], c["lat"][near])
                keep = dd <= r
                idx, dist, radius = near[keep], dd[keep], r
                if len(idx) >= 20:
                    break
        self.idx, self.dist = idx, dist
        rows = []
        if idx is not None and len(idx):
            parts = c["partitions"]
            pids, counts = np.unique(c["partition_id"][idx], return_counts=True)
            names = {}
            for pid, n in zip(pids.tolist(), counts.tolist()):
                meta = parts.get(pid)
                name = (meta or {}).get("category_name") or "Category %d" % pid
                names.setdefault(name, []).append((pid, n))
            rows = [(T(714) + " (%d)" % len(idx), None)]
            for name in sorted(names):
                total = sum(n for _, n in names[name])
                rows.append(("%s (%d)" % (name, total), [pid for pid, _ in names[name]]))
        super().__init__(app, T(661), rows, self._pick, empty_text="No POIs found.")
        if radius:
            self.status_var.set("%s %d km - %s" % (T(724), radius, area_label))
        self.bottom_button(T(671), self._ok)

    def _pick(self, row):
        c = self.app.data.poi_cache
        idx, dist = self.idx, self.dist
        if row[1] is not None:
            keep = np.isin(c["partition_id"][idx], np.array(row[1]))
            idx, dist = idx[keep], dist[keep]
        order = np.argsort(dist)[:POI_RESULT_LIMIT]
        parts = c["partitions"]
        results = []
        for k in order.tolist():
            i = int(idx[k])
            pid = int(c["partition_id"][i])
            category = (parts.get(pid) or {}).get("category_name") or ""
            results.append({"name": c["name"][i] or category or "POI", "lon": float(c["lon"][i]),
                            "lat": float(c["lat"][i]), "dist_km": float(dist[k]), "category": category})
        rows = [("%s   %.1f km" % (r["name"], r["dist_km"]), r) for r in results]
        PoiResultScreen(self.app, row[0].rsplit(" (", 1)[0], rows)


class PoiResultScreen(ListScreen):
    """Menu_NAV_SELECT_POIDEST_LIST."""

    def __init__(self, app, title, rows):
        super().__init__(app, title, rows, lambda row: PoiDetailScreen(app, row[1]), empty_text="No POIs found.")
        self.bottom_button(T(671), self._ok)


class PoiDetailScreen(HmiScreen):
    """Menu_NAV_SELECT_POIDEST_DETAIL: Map / Save / Start."""

    def __init__(self, app, poi):
        super().__init__(app, poi["name"])
        self.poi = poi
        text = "%s\n\n%s  %s\n%s  %s\n%.1f km" % (
            poi["category"], T(252), format_dms(poi["lat"], "N", "S"),
            T(253), format_dms(poi["lon"], "E", "W"), poi["dist_km"])
        tk.Label(self.body, text=text, bg=HMI_BG, fg=HMI_FG, font=HMI_FONT, justify="left",
                 anchor="nw").pack(fill="both", expand=True, pady=10)
        self.bottom_button(T(1068), self._map)
        self.bottom_button(T(1069), self._save)
        self.bottom_button(T(672), self._start)

    def _entry(self):
        return HmiState.entry(self.poi["name"], self.poi["lon"], self.poi["lat"])

    def _map(self):
        self.app.hmi_close_all()
        self.app.hmi_show_on_map(self.poi["lon"], self.poi["lat"])

    def _save(self):
        self.app.hmi.add_to_memory(self._entry())
        self.status_var.set("%s: %s" % (T(1069), self.poi["name"]))

    def _start(self):
        self.app.hmi_go_to_destination(self._entry())


# ------------------------------------------------------------------- MAP

class MapControlBar(tk.Frame):
    """ControlBar_Map / Menu_MAP_MAIN: buttons down the right edge of the
    map - zoom in/out, overview, car centre, map options."""

    def __init__(self, app):
        super().__init__(app.screen_frame, bg=HMI_BG)
        self.app = app
        app.hmi_register(self)
        self.place(relx=1.0, rely=0.0, relheight=0.86, anchor="ne")
        self.lift()
        for text, cmd, size in (("+", lambda: app.on_knob_zoom(1), 14), ("−", lambda: app.on_knob_zoom(-1), 14),
                                (T(368), app.hmi_overview, 10), ("◎", app.hmi_car_centre, 14),
                                (T(955), lambda: PositionMapOptionsScreen(app), 10)):
            hmi_button(self, text, cmd, font=("Segoe UI", size, "bold"), width=7).pack(
                fill="both", expand=True, padx=4, pady=3)


class PositionMapOptionsScreen(HmiScreen):
    """Menu_MAP_POSITIONMAP_OPT: 2D/3D, Topographic, Traffic, POIs, Day/night."""

    def __init__(self, app):
        super().__init__(app, T(366) + " - " + T(955))
        row = tk.Frame(self.body, bg=HMI_BG)
        row.pack(fill="x", pady=4)
        hmi_button(row, T(2719), lambda: None, selected=True).pack(side="left", expand=True, fill="x", padx=3)
        hmi_button(row, T(2721), lambda: None, state="disabled").pack(side="left", expand=True, fill="x", padx=3)
        for label, var in ((T(256), app.show_land_water_var), (T(257), app.show_traffic_var),
                           (T(306), app.show_pois_var)):
            tk.Checkbutton(self.body, text=label, variable=var, command=app.hmi_map_option_changed,
                           bg=HMI_BG, fg=HMI_FG, selectcolor=HMI_BTN_BG, activebackground=HMI_BG,
                           activeforeground=HMI_FG, font=HMI_FONT, anchor="w",
                           highlightthickness=0).pack(fill="x", pady=2)
        DayNightRow(self.body, app)
        self.status_var.set("3D view is not available in this viewer.")


class DayNightRow(tk.Frame):
    """Day / Night: Automatic / Day / Night (Setup Display / Map)."""

    def __init__(self, parent, app):
        super().__init__(parent, bg=HMI_BG)
        self.pack(fill="x", pady=4)
        tk.Label(self, text=T(2611), bg=HMI_BG, fg=HMI_FG, font=HMI_FONT, width=14, anchor="w").pack(side="left")
        self.btns = []
        for key, idx in (("Automatic", 2612), ("Day", 2614), ("Night", 2616)):
            b = hmi_button(self, T(idx), lambda k=key: self._pick(app, k), font=HMI_SMALL_FONT,
                           selected=app.hmi.settings.get("day_night") == key)
            b.pack(side="left", expand=True, fill="x", padx=3)
            self.btns.append((b, key))

    def _pick(self, app, key):
        app.hmi.settings["day_night"] = key
        app.hmi.save()
        app.hmi_apply_day_night()
        for b, k in self.btns:
            sel = k == key
            b.configure(fg=HMI_SELECTED if sel else HMI_FG, highlightbackground=HMI_SELECTED if sel else HMI_BTN_BORDER)


# --------------------------------------------------------------- TRAFFIC

class TrafficScreen(HmiScreen):
    """Menu_TRAFFIC_TMC_NO_MSG: the viewer has no live TMC broadcast."""

    def __init__(self, app):
        super().__init__(app, T(3283))
        tk.Label(self.body, text=T(3287), bg=HMI_BG, fg=HMI_FG, font=("Segoe UI", 12)).pack(expand=True)
        self.bottom_button(T(955), lambda: SetupTrafficScreen(app))


# ----------------------------------------------------------------- SETUP

class SetupMainScreen(ListScreen):
    """Menu_SETUP_MAIN."""

    def __init__(self, app):
        rows = [(T(2678), SetupDisplayScreen), (T(2679), SetupMapScreen), (T(2680), None),
                (T(2681), SetupNavScreen), (T(2682), None), (T(2683), None), (T(2684), SetupSystemScreen),
                (T(2685), SetupTrafficScreen), (T(2686), None), (T(2687), None)]
        super().__init__(app, T(2688), rows, self._pick)
        for i, (_, cls) in enumerate(rows):
            if cls is None:
                self.listbox.itemconfigure(i, fg=HMI_BTN_DISABLED_FG)
        self.bottom_button(T(671), self._ok)

    def _pick(self, row):
        if row[1] is None:
            self.status_var.set("%s is not part of this map viewer." % row[0])
            return
        row[1](self.app)


class SettingsScreen(HmiScreen):
    """A Setup page of toggles and choice rows bound to HmiState.settings."""

    def toggle(self, label, key=None, var=None, command=None):
        if var is None:
            var = tk.BooleanVar(value=bool(self.app.hmi.settings.get(key)))

        def changed():
            if key is not None:
                self.app.hmi.settings[key] = var.get()
                self.app.hmi.save()
            if command:
                command()
        tk.Checkbutton(self.body, text=label, variable=var, command=changed, bg=HMI_BG, fg=HMI_FG,
                       selectcolor=HMI_BTN_BG, activebackground=HMI_BG, activeforeground=HMI_FG,
                       font=HMI_FONT, anchor="w", highlightthickness=0).pack(fill="x", pady=2)
        return var

    def choice(self, label, key, options):
        row = tk.Frame(self.body, bg=HMI_BG)
        row.pack(fill="x", pady=3)
        tk.Label(row, text=label, bg=HMI_BG, fg=HMI_FG, font=HMI_FONT, width=20, anchor="w").pack(side="left")
        btns = []

        def pick(v):
            self.app.hmi.settings[key] = v
            self.app.hmi.save()
            for b, vv in btns:
                sel = vv == v
                b.configure(fg=HMI_SELECTED if sel else HMI_FG,
                            highlightbackground=HMI_SELECTED if sel else HMI_BTN_BORDER)
        for v, text in options:
            b = hmi_button(row, text, lambda v=v: pick(v), font=HMI_SMALL_FONT,
                           selected=self.app.hmi.settings.get(key) == v)
            b.pack(side="left", expand=True, fill="x", padx=3)
            btns.append((b, v))

    def link(self, label, command):
        b = hmi_button(self.body, label, command)
        b.configure(anchor="w")
        b.pack(fill="x", pady=2)


class SetupMapScreen(SettingsScreen):
    def __init__(self, app):
        super().__init__(app, T(2667))
        self.choice(T(2718), "guidance_symbol", [("2D", T(2719)), ("3D", T(2721))])
        self.toggle(T(2723), var=app.show_pois_var, command=app.hmi_map_option_changed)
        self.toggle(T(2724), var=app.show_speed_limits_var, command=app.hmi_map_option_changed)
        self.toggle(T(2725), "split_screen")
        self.toggle(T(2738), "vip_symbols")
        DayNightRow(self.body, app)


class SetupDisplayScreen(SettingsScreen):
    def __init__(self, app):
        super().__init__(app, T(2666))
        DayNightRow(self.body, app)
        self.link(T(2664), app.hmi_display_off)


class SetupNavScreen(SettingsScreen):
    def __init__(self, app):
        super().__init__(app, T(2669))
        self.link(T(2715), lambda: HomeSetupScreen(app))
        self.link(T(2716), lambda: RouteOptionsScreen(app))
        self.choice(T(2732), "time_display", [("Time of arrival", T(2733)), ("Remaining time", T(2735))])
        self.choice(T(2708), "announcements", [("Off", T(965)), ("On", T(2711)), ("Dynamic", T(2713))])
        self.toggle(T(2730), "alt_routes")
        self.toggle(T(1411), "demo_mode")


class SetupTrafficScreen(SettingsScreen):
    def __init__(self, app):
        super().__init__(app, T(2673))
        self.choice(T(2957), "tmc_filter", [("All", T(2959)), ("On route", T(2961))])
        self.toggle(T(2963), "tp")


class SetupSystemScreen(SettingsScreen):
    def __init__(self, app):
        super().__init__(app, T(2672))
        tk.Label(self.body, text=app.hmi_about_text(), bg=HMI_BG, fg=HMI_FG, font=HMI_SMALL_FONT,
                 justify="left", anchor="nw", wraplength=520).pack(fill="both", expand=True, pady=6)


class DisplayOffOverlay(tk.Frame):
    """"Switch off display": a black screen until it is clicked."""

    def __init__(self, app):
        super().__init__(app.screen_frame, bg="#000000", cursor="hand2")
        app.hmi_register(self)
        self.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.lift()
        self.bind("<Button-1>", lambda e: self.destroy())


def day_night_palette(setting, now=None):
    """Palette name for the Day / Night setting (Automatic: day 07-19 h)."""
    if setting == "Automatic":
        hour = (now or time.localtime()).tm_hour
        return "Day" if 7 <= hour < 19 else "Night"
    return setting
