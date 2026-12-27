"""Navigation state behind the RNS510 map viewer's firmware menus
(rns510_fwmenus): destinations, home, memory, tours, waypoint tours and
the Setup values, saved to the viewer's config file; plus English texts
from Language_EnglishUK.bgl (HMI_TEXT, keyed by string index), SD-card
vCards and sunrise/sunset for automatic day/night.

Details: wiki Map Viewer Tool."""

import glob
import json
import math
import os
import time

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
        self.permanent_blocks = []  # excluded street sections: {"name", "points", "keys"}
        self.avoided_areas = []     # avoided areas (not in the firmware's menus): [lon0, lat0, lon1, lat1]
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
        self.permanent_blocks = list(h.get("permanent_blocks") or [])
        self.avoided_areas = [list(a) for a in (h.get("avoided_areas") or [])]
        self.settings.update(h.get("settings") or {})

    def save(self):
        data = self._read_config()
        data["hmi"] = {"home": self.home, "destination": self.destination, "memory": self.memory,
                       "last": self.last, "favourites": self.favourites, "stopovers": self.stopovers,
                       "guidance": self.guidance, "tours": self.tours, "tour_name": self.tour_name,
                       "wp_mode": self.wp_mode, "wp_tours": self.wp_tours,
                       "permanent_blocks": self.permanent_blocks,
                       "avoided_areas": self.avoided_areas,
                       "settings": self.settings}
        try:
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
        except OSError:
            pass

    # Setup System's "Factory settings" (Menu_SETUP_SYSTEM_FACTORY) parts the
    # viewer has. System: its own Setup System / Display values; the
    # viewer's own choices (skins, the SD folder, the own map) are never
    # reset; Navigation: every other setting.
    SYSTEM_SETTINGS = ("clock_offset", "time_format", "date_format", "clock_display", "brightness",
                       "touch_feedback")
    VIEWER_SETTINGS = ("skin_day", "skin_night", "sd_folder", "user_map")

    def factory_reset(self, parts):
        """Back to the delivery state for `parts` ("nav_memory": home, the
        destination memories, tours, excluded sections, avoided areas;
        "nav": the navigation / map / traffic settings; "system": the
        system and display settings); "all" stops guidance too."""
        parts = set(parts)
        if "all" in parts:
            parts |= {"nav_memory", "nav", "system"}
            self.destination, self.stopovers, self.guidance, self.tour_name = None, [], False, None
            self.wp_mode = False
        if "nav_memory" in parts:
            self.home = None
            self.memory, self.last, self.favourites = [], [], []
            self.tours, self.wp_tours = [], []
            self.permanent_blocks, self.avoided_areas = [], []
        keep = set(self.VIEWER_SETTINGS)
        if "nav" not in parts:
            keep |= {k for k in self.settings if k not in self.SYSTEM_SETTINGS}
        if "system" not in parts:
            keep |= set(self.SYSTEM_SETTINGS)
        new = dict(self.DEFAULT_SETTINGS)
        new.update({k: v for k, v in self.settings.items() if k in keep})
        self.settings.clear()                 # the same dict: open screens keep reading it
        self.settings.update(new)
        self.save()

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


def read_vcards(folder, limit=98):
    """SD-card destinations: the vCards (.vcf, several per file allowed) in
    `folder` with a position (GEO: "lat;lon" in vCard 3, "geo:lat,lon" in
    vCard 4): [{"name", "address", "lon", "lat"}], sorted by name, at most
    `limit` (the unit's 98); and whether there were more."""
    import glob
    import os
    out = []
    for path in sorted(glob.glob(os.path.join(folder, "*.vcf"))):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        # unfold continuation lines
        text = text.replace("\r\n ", "").replace("\n ", "").replace("\r\n\t", "").replace("\n\t", "")
        for card in text.split("BEGIN:VCARD")[1:]:
            fields = {}
            for line in card.splitlines():
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                fields.setdefault(key.split(";")[0].upper(), value.strip())
            geo = fields.get("GEO", "")
            if geo.lower().startswith("geo:"):
                geo = geo[4:].replace(",", ";")
            try:
                lat, lon = (float(x) for x in geo.split(";")[:2])
            except ValueError:
                continue
            name = fields.get("FN") or fields.get("N", "").replace(";", " ").strip() or os.path.basename(path)
            adr = " ".join(x for x in fields.get("ADR", "").split(";") if x).strip()
            out.append({"name": name, "address": adr, "lon": lon, "lat": lat})
    out.sort(key=lambda e: e["name"].upper())
    return out[:limit], len(out) > limit


def read_gps_pictures(folder, limit=500):
    """SD-card picture destinations: the JPEG photos in `folder` whose EXIF
    holds a GPS position, sorted by file name: [{"name", "path", "lon",
    "lat", "taken"}]."""
    from PIL import Image
    out = []
    try:
        files = sorted(os.listdir(folder))
    except OSError:
        files = []
    for path in (os.path.join(folder, f) for f in files if f.lower().endswith((".jpg", ".jpeg"))):
        try:
            with Image.open(path) as img:
                exif = img.getexif()
                gps = exif.get_ifd(0x8825)
                taken = exif.get_ifd(0x8769).get(0x9003) or exif.get(0x0132) or ""
        except Exception:
            continue
        if not gps or 2 not in gps or 4 not in gps:
            continue

        def deg(v, ref, neg):
            d = float(v[0]) + float(v[1]) / 60.0 + float(v[2]) / 3600.0
            return -d if ref == neg else d
        try:
            lat = deg(gps[2], gps.get(1, "N"), "S")
            lon = deg(gps[4], gps.get(3, "E"), "W")
        except (TypeError, ValueError, ZeroDivisionError, IndexError):
            continue
        out.append({"name": os.path.splitext(os.path.basename(path))[0], "path": path,
                    "lon": round(lon, 6), "lat": round(lat, 6), "taken": str(taken)})
        if len(out) >= limit:
            break
    return out


# ------------------------------------------------------------- unit clock
# Setup System "Time" / "Date" (Menu_SETUP_TIME / _DATE) set the unit's own
# clock: kept as an offset from the computer's clock (setting
# "clock_offset", seconds); "Time format" (Datetime_TimeFormat) is 24h or
# 12h, "Date format" (Datetime_DateFormat) DMY or MDY.

def unit_time(settings):
    """The unit clock now (seconds since the epoch)."""
    return time.time() + float(settings.get("clock_offset", 0) or 0)


def unit_localtime(settings, ahead=0.0):
    """time.struct_time of the unit clock, `ahead` seconds from now."""
    return time.localtime(unit_time(settings) + ahead)


def format_clock(settings, t=None, am="am", pm="pm"):
    """The unit clock as the map bar shows it: "14:05" (24h) or "2:05 pm"
    (12h, the firmware's am / pm texts)."""
    t = t or unit_localtime(settings)
    if settings.get("time_format") == "12h":
        h = t.tm_hour % 12 or 12
        return "%d:%02d %s" % (h, t.tm_min, pm if t.tm_hour >= 12 else am)
    return "%02d:%02d" % (t.tm_hour, t.tm_min)


def set_unit_clock(settings, t):
    """Set the unit clock to struct / tuple `t` (local time fields; daylight
    saving as the computer's zone has it on that day)."""
    tt = list(tuple(t)[:9])
    tt[8] = -1
    settings["clock_offset"] = round(time.mktime(tuple(tt)) - time.time())


def sun_times(lon, lat, now=None):
    """(sunrise, sunset) in local clock hours (floats) at (lon, lat) on the
    day of `now` (NOAA solar position formulas); (None, None) for polar day
    or night."""
    t = now or time.localtime()
    doy = t.tm_yday
    g = 2.0 * math.pi / 365.0 * (doy - 1 + 0.5)
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                       - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    la = math.radians(lat)
    cos_ha = (math.cos(math.radians(90.833)) / (math.cos(la) * math.cos(decl))) - math.tan(la) * math.tan(decl)
    if not -1.0 <= cos_ha <= 1.0:
        return None, None
    ha = math.degrees(math.acos(cos_ha))
    utc_offset_h = (t.tm_gmtoff if hasattr(t, "tm_gmtoff") else -time.timezone) / 3600.0
    noon = 720.0 - 4.0 * lon - eqtime            # solar noon, minutes UTC
    rise = (noon - 4.0 * ha) / 60.0 + utc_offset_h
    sset = (noon + 4.0 * ha) / 60.0 + utc_offset_h
    return rise % 24.0, sset % 24.0


def day_night_palette(setting, now=None, lon=None, lat=None):
    """Palette name for the Day / Night setting. Automatic: day between
    sunrise and sunset at (lon, lat) (sun_times()), else 07-19 h."""
    if setting == "Automatic":
        t = now or time.localtime()
        hour = t.tm_hour + t.tm_min / 60.0
        if lon is not None and lat is not None:
            rise, sset = sun_times(lon, lat, t)
            if rise is None:
                # polar day / night: by the sun's height at noon
                return "Day" if abs(lat) < 66.5 or (t.tm_mon in (4, 5, 6, 7, 8, 9)) == (lat > 0) else "Night"
            return "Day" if rise <= hour < sset else "Night"
        return "Day" if 7 <= hour < 19 else "Night"
    return setting
