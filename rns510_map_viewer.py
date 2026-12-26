"""rns510_map_viewer.py -- read-only tkinter/OpenGL map viewer for a VW RNS510
navigation map ISO: renders the decoded road layers (eeuz.mp0/mg1-mg4), the
eeuz.fea background map, road/city names, POIs, route badges and per-road data
(speed limits, turn bans, signposts, lanes, TMC locations, junctions) with the
head unit's own zoom steps and palettes. Never writes to the ISO.

Readers live in research/ (map_compressed_reader, parcel_reader, feature_reader,
tmc_reader, il_reader, ...). Formats and every finding behind this tool: the
GitHub wiki (Map Viewer Tool page and the per-file pages).
"""

import bisect
import collections.abc
import io
import json
import functools
import itertools
import math
import os
import shutil
import sys
import re
import tempfile
import threading
import time
import tkinter as tk
import zlib
from tkinter import ttk, filedialog, messagebox

import numpy as np
from PIL import Image, ImageDraw, ImageTk, ImageFont
from pyopengltk import OpenGLFrame
from OpenGL import GL

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "research"))

import rns510_iso as riso
import rns510_core as core
import map_compressed_reader as mcr
import parcel_reader as pr
import road_naming as rdn
import city_reader as cty
import road_index_reader as rir
import ctr_reader as ctrr
import si_reader as sir
import feature_reader as fear
import tmc_reader as tmcr
import il_reader as ilr
import maplabel_styles as mls
import flat_compressed_reader as fcr
import iof_reader as iofr
import poi_db_reader as poidb
import swl_5238_reader as swlfw
from rns510_gui import BackgroundTask
import rns510_hmi as hmi
import rns510_route as rroute
import rns510_fwmenus as fwm

# Draw the menus from the head unit's own firmware screens when firmware
# 1500's A_HDD.frg is present (rns510_fwmenus); False = simple menus only.
FW_HMI_ENABLED = True

APP_TITLE = "RNS510 Map Viewer (read-only)"

# Last-opened-ISO persistence (this session): a tiny JSON file next to the
# script itself, same "beside __file__" convention MapData already uses for
# geo_index_cache_dir above -- no user-wide config dir, no registry, just a
# plain file this app owns. Only ever holds {"last_iso_path": "..."}; never
# grows, so no need for anything heavier than json.load/json.dump.
VIEWER_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "viewer_config.json")

# Power-on boot screen (App.on_power_button()) -- the real stock VW
# "Welcome to Volkswagen" splash (800x480, user-supplied), replacing an
# earlier placeholder sourced from a genuine but not-quite-right firmware
# screen (a "Software update" wizard screen recovered from FHDD6.FLI --
# see the wiki/commit history for that investigation, which confirmed no
# disc available to this project ships a standalone LOGO.FLI file).
BOOT_SCREEN_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "boot_screen.jpg")

# The hardware bezel chrome: a REAL reference photo of the physical unit
# (assets/bezel_photo.png, user-supplied), used directly as the app's
# background instead of hand-drawn buttons/knobs -- user's explicit
# request ("can we just use that photo and set the canvas to the
# display"), superseding an earlier hand-drawn bezel restyle. The screen
# area and every physical button/knob are made clickable via invisible
# overlay widgets placed at their measured pixel rectangles within the
# photo (see _build_widgets()) -- each rectangle was found by overlaying
# candidate boxes on the real photo and checking the fit visually, not
# guessed. All coordinates are in the photo's OWN pixel space
# (BEZEL_PHOTO_SIZE); _build_widgets() converts each to a relx/rely/
# relwidth/relheight fraction so every overlay scales/moves correctly
# together with the photo on window resize (same aspect-locked letterbox
# pattern _apply_screen_aspect_ratio() already used for the screen alone).
BEZEL_PHOTO_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "bezel_photo.png")
BEZEL_PHOTO_SIZE = (1535, 819)
BEZEL_SCREEN_BOX = (285, 170, 1270, 715)
BEZEL_BUTTON_BOXES = {
    "RADIO": (65, 158, 210, 250),
    "MEDIA": (65, 250, 210, 345),
    "PHONE": (65, 345, 210, 440),
    "TONE": (65, 440, 210, 535),
    "MAP": (1335, 158, 1458, 250),
    "NAV": (1335, 250, 1458, 345),
    "TRAFFIC": (1335, 345, 1458, 440),
    "SETUP": (1335, 440, 1458, 535),
}
BEZEL_LEFT_KNOB_BOX = (38, 580, 210, 755)     # power button (see on_power_button())
BEZEL_RIGHT_KNOB_BOX = (1322, 590, 1495, 760)  # zoom: left half out, right half in
BEZEL_DECORATIVE_BOXES = [
    (90, 58, 193, 110), (200, 58, 302, 110),      # top-left "<"/">" transport buttons
    (1237, 57, 1340, 110), (1350, 57, 1452, 110),  # top-right eject/favorite-star buttons
]


def _load_last_iso_path():
    """Returns the last-opened ISO path from VIEWER_CONFIG_PATH, or None if
    there isn't one yet, the file is corrupt, or (this is the common case
    right after a fresh git checkout) it simply doesn't exist. Deliberately
    silent on any failure here -- a missing/bad config file should degrade
    to "no remembered ISO", never crash app startup."""
    try:
        with open(VIEWER_CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        path = data.get("last_iso_path")
        return path if isinstance(path, str) and path else None
    except (OSError, ValueError):
        return None


def _save_last_iso_path(path):
    """Persists `path` as the remembered ISO for next launch. Best-effort:
    a write failure here (read-only install dir, locked file, etc.) should
    never block or crash a successful Open Map ISO -- it only means the
    "Load last ISO" button won't have anything to offer next time."""
    try:
        with open(VIEWER_CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    data["last_iso_path"] = path
    try:
        with open(VIEWER_CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


LAYER_ISO_PATHS = {
    "mg1": "/DB/EEUZ.MG1",
    "mg2": "/DB/EEUZ.MG2",
    "mg3": "/DB/EEUZ.MG3",
    "mg4": "/DB/EEUZ.MG4",
    "mp0": "/DB/EEUZ.MP0",
}
CTY_ISO_PATH = "/DB/EEU.CTY"
# Real road-segment classification table (rank/class/divided/paved/
# route_num_type/urban/..., research/si_reader.py) -- small (195KB,
# 24,353 fixed 8-byte records), loaded whole into memory once like
# eeu.cty above, direct-from-ISO via IsoFileRef (no extraction). Joined
# at render time via each tile segment's own real "seginfo_index" (see
# map_compressed_reader.build_tile_features_from_parcel()'s own
# docstring) -- a later session's crack: the field was already being
# decoded off the raw segment record, just never looked up against this
# table, see App._redraw_process_chunk()'s own motorway-tier comment.
SI_ISO_PATH = "/DB/EEU.SI"
# Language table (research/abc_reader.py): sign texts tag each variant with
# an index into it, and its (4, 8) flag pair marks phonetic transcriptions.
ABC_ISO_PATH = "/DB/EEU.ABC"
# Background map (research/feature_reader.py): seas, lakes, rivers, forests,
# parks, built-up areas, islands, borders, railways and their names.
FEA_ISO_PATH = "/DB/EEUZ.FEA"
# TMC traffic locations (research/tmc_reader.py): each location's segment
# chains start at an eeuz.mp0 segment, so a picked mp0 road shows the
# ALERT-C locations that start on it.
TMC_ISO_PATH = "/DB/EEU.TMC"
TMC_HIGHLIGHT_COLOR = "#00b8d9"   # highlighted TMC location roads
TMC_HIGHLIGHT_WIDTH = 5
DEST_FLAG_COLOR = "#e0201b"       # destination flag pennant
POSITION_COLOR = "#e8461e"        # current-position ring
# Driving simulation (arrow keys): acceleration / braking / rolling
# deceleration in km/h per second, speed limits, steering rate, the tick, how
# often the map is rebuilt while driving, and the distance that counts as
# arriving at a stopover or the destination.
SIM_ACCEL, SIM_BRAKE, SIM_DRAG = 15.0, 30.0, 4.0
SIM_MAX_KMH, SIM_MAX_REVERSE_KMH = 200.0, -30.0
SIM_TURN_DEG_S = 60.0
SIM_TICK_MS = 40
SIM_REDRAW_MS = 400
SIM_ARRIVE_M = 40.0
# Route guidance: the route line's colour (the viewer's choice; the map
# configuration has none), how far the car may be from the route before it
# counts as off the route, how long before a new route is calculated, and
# from how far ahead the next manoeuvre's pictogram replaces "Follow".
ROUTE_COLOR = "#3a5fd8"
ALT_ROUTE_COLORS = ("#3a5fd8", "#2f9e57", "#c07a1c")   # fastest / shortest / economic (viewer's)
BLOCKED_ROAD_COLOR = "#f03232"   # mapconfig Highlight/BlockedRoad/color (read with the firmware)
ROUTE_OFF_M = 45.0
ROUTE_REROUTE_S = 3.0
GUIDANCE_FOLLOW_M = 1500.0
MAP_TILT_3D = 52.0           # the 3D view's tilt (the viewer's choice), degrees
LANE_SHOW_M = 500.0          # the lane plate shows this close to a manoeuvre
# Demo mode (Setup Navigation): the car drives the route at the speeds it was
# costed with, slowing to DEMO_TURN_KMH for turns within DEMO_SLOW_M.
DEMO_TURN_KMH, DEMO_SLOW_M = 25.0, 120.0
# Waypoint navigation: a waypoint every WP_AUTO_M while recording; a waypoint
# counts as reached within WP_REACHED_M (the viewer's figures).
WP_AUTO_M, WP_REACHED_M = 250.0, 30.0
# Spoken guidance: the viewer's own English sentences (the firmware's speech
# files hold only voice-control prompts; the unit's engine composes the
# guidance itself), spoken with Windows' speech synthesis.
ANNOUNCE_STAGES = ((800.0, 70.0), (300.0, 0.0), (60.0, 0.0))   # (distance m, from road speed km/h)
ANNOUNCE_WORDS = {
    "Turn-045_r": "bear right", "Turn-045_l": "bear left", "Turn-090_r": "turn right",
    "Turn-090_l": "turn left", "Turn-135_r": "turn sharp right", "Turn-135_l": "turn sharp left",
    "U-Turn-Right": "make a U-turn", "U-Turn-Left": "make a U-turn",
    "Exit_R": "take the exit on the right", "Exit_L": "take the exit on the left",
}
CLUSTER_WIDTH_PX = 500       # the instrument cluster above the checkboxes
# Engine speed for the rev counter: the viewer's own five-speed gearbox (the
# upper km/h of each gear) between 1200 and 3800 1/min, idle 800 1/min.
GEAR_TOP_KMH = (20.0, 40.0, 65.0, 95.0, 135.0, 250.0)
IDLE_RPM = 800.0
DEST_FLAG_POLE_COLOR = "#202020"
TMC_MIN_JUMP_SPAN_DEG = 0.003     # TMC-code search loads at least this much around the stretch
TMC_MIN_ZOOM_SPAN_M = 600         # ... and zooms to fit it, no closer than this
# Address search query naming a TMC location: table code + number, "801 3209".
TMC_QUERY_RE = re.compile(r"^\s*([0-9A-Fa-f][0-9]{2})\s+([0-9]{1,6})\s*$")

# Address-entry keyboard feature (README §10 "v11 -> v12"): eeuz.rt (street
# name character-trie, research/road_index_reader.py) and eeu.ctr (country
# list, research/ctr_reader.py). eeuz.ct (city tree) is NOT extracted here
# -- the City field's live keyboard narrowing uses city_reader.PrefixNameIndex
# over the already-loaded eeu.cty instead (see MapData.load_address_entry_data()
# docstring for why: ct_root()'s coverage was directly tested and found
# genuinely partial, e.g. "SOFIA" is not reachable from any found shard
# despite being a confirmed real eeuz.cl entry).
RT_ISO_PATH = "/DB/EEUZ.RT"
CTR_ISO_PATH = "/DB/EEU.CTR"

# Real POI database (README §10 "v19 -> v20"): a disc-root file, NOT under
# /DB/ like everything else extracted above -- research/poi_db_reader.py.
POI_ISO_PATH = "/EDB/POI/POI.DB3"

# ---------------------------------------------------------------------------
# Cumulative scale-stacked layer set (README §10, "v5 -> v6") -- replaces the
# old user-facing layer dropdown (gone since v3) AND both the v3 single-
# winner auto-selection (choose_layer_for_scale()/SCALE_LAYER_THRESHOLDS) AND
# the v5 "always pool every available layer regardless of zoom" model. The
# user still never sees a "layer" concept at all, but which layers get
# pooled together now DOES depend on the current view scale again: at
# maximum zoom-out only the coarsest layer (mg4) is included, and finer
# FAST_LAYERS are progressively ADDED (never swapped out) as the user zooms
# in, with mp0 added last once both the scale is high enough and its
# background geo-index has finished -- see layers_for_scale() below and
# MapData.ensure_area_loaded()/App._maybe_reload_viewport().
# ---------------------------------------------------------------------------

# "Fast" layers: cheap enough to extract + geo-index synchronously while the
# user waits for "Open Map ISO" to finish. Measured directly against the
# reference disc this session (build_geo_index() wall-clock time):
#   mg4:  6,110 tiles  -- ~0.3-0.6s
#   mg3: 16,503 tiles  -- ~1s
#   mg2: 34,209 tiles  -- ~2s
#   mg1: 63,996 tiles  -- ~4s
# ~7-8s combined -- comparable to the rd_cache/cty_cache build that already
# happens at open time, so building all four eagerly barely adds to
# perceived startup time. All four are ALWAYS included in the render pool
# (MapData.available_layers()) the instant the ISO finishes loading.
FAST_LAYERS = ["mg4", "mg3", "mg2", "mg1"]  # coarsest -> finest

# The densest/most detailed layer (2.14GB, 194,705 tiles). Its
# build_geo_index() alone measured 34-55s on the reference disc this
# session -- far too slow to block "Open Map ISO" on. App.on_open_iso()
# kicks off MapData.load_heavy_layer() in its OWN background BackgroundTask
# right after the fast layers are ready, so it finishes in parallel with
# the user's first search/pan/zoom. MapData.available_layers() folds "mp0"
# into the render pool the moment MapData.mp0_ready flips True -- until
# then, the pool is just the four fast layers (not an error, not a block --
# see App._start_heavy_layer_load).
HEAVY_LAYER = "mp0"

ALL_LAYERS = FAST_LAYERS + [HEAVY_LAYER]

# Cumulative scale thresholds -- (scale_upper_bound_exclusive, n_fast_layers).
# (Details: wiki Map Viewer Tool.)
SCALE_LAYER_THRESHOLDS = [
    (800.0, 1),      # regional overview: mg4 only
    (2500.0, 2),     # metro-area view: + mg3
    (6000.0, 3),     # city view: + mg2
    (15000.0, 4),    # neighborhood view: + mg1 (all FAST_LAYERS)
]
# scale >= this ("street level"): also stack in mp0, once its background
# geo-index has finished -- see layers_for_scale().
MP0_MIN_SCALE = SCALE_LAYER_THRESHOLDS[-1][0]


def layers_for_scale(scale, available):
    """The CUMULATIVE list of tile layers to pool for the given view scale
    (pixels/degree) -- README §10 "v5 -> v6". Unlike v3's single-winner
    choose_layer_for_scale() (two sessions superseded now), this never
    swaps a coarser layer OUT: it returns FAST_LAYERS[:n] for a
    scale-dependent n that only grows as `scale` increases (see
    SCALE_LAYER_THRESHOLDS above), so at maximum zoom-out this returns
    exactly `["mg4"]` and every zoom-in step ADDS one more, finer FAST_LAYERS
    entry on top of the ones already included. HEAVY_LAYER ("mp0") is
    appended last, and only once BOTH the scale has reached street level
    (`scale >= MP0_MIN_SCALE`) AND it's actually present in `available`
    (i.e. its background geo-index has finished -- see
    MapData.load_heavy_layer()/mp0_ready) -- this never blocks on mp0 or
    requests a layer that hasn't been geo-indexed yet. `available` is
    expected to be MapData.available_layers()'s own return value."""
    n = len(FAST_LAYERS)
    for max_scale, count in SCALE_LAYER_THRESHOLDS:
        if scale < max_scale:
            n = count
            break
    layers = FAST_LAYERS[:n]
    if scale >= MP0_MIN_SCALE and HEAVY_LAYER in available:
        layers = layers + [HEAVY_LAYER]
    return layers


# Initial half-span (degrees) loaded around a freshly-searched/entered
# point, before any pan/zoom-triggered reload happens.
DEFAULT_JUMP_SPAN_DEG = 0.3

# The head unit's own zoom steps: DBAL.OUT's `map_scale_table_eurometric`
# (map disc, dbal/V010_015), 13 records of (scale 1:n, zoom label, road
# layer drawn at that scale: 0 = mp0 .. 4 = mg4). See the wiki's
# "Zoom Levels and Detail" page.
MAP_SCALE_STEPS = (
    (5_000, "50m", 0), (10_000, "100m", 0), (20_000, "200m", 0),
    (50_000, "500m", 1), (100_000, "1km", 1), (200_000, "2km", 2),
    (500_000, "5km", 3), (1_000_000, "10km", 3), (2_000_000, "20km", 4),
    (5_000_000, "50km", 4), (10_000_000, "100km", 4), (20_000_000, "200km", 4),
    (50_000_000, "500km", 4),
)
# Height of the unit's 6.5" 5:3 screen: a 1:n step spans n x this many
# metres across the canvas's smaller dimension (1:5000 -> 423 m).
SCREEN_HEIGHT_M = 0.0849
# Discrete zoom levels the right knob steps through (span in metres of the
# smaller canvas dimension), widest first: the real steps above.
ZOOM_LEVELS_M = tuple(n * SCREEN_HEIGHT_M for n, _, _ in reversed(MAP_SCALE_STEPS))
# Road layer name for each table layer number.
ROAD_LAYER_BY_LEVEL = {0: "mp0", 1: "mg1", 2: "mg2", 3: "mg3", 4: "mg4"}


def map_scale_step(scale, width_px, height_px):
    """The MAP_SCALE_STEPS record nearest (log scale) to a view scale."""
    i = nearest_zoom_level_index(scale, width_px, height_px)
    return MAP_SCALE_STEPS[len(MAP_SCALE_STEPS) - 1 - i]


# The zoom level a freshly-jumped-to location (search result, address entry
# "Start", etc.) opens at -- user's explicit request ("make the start zoom
# at 5km"), replacing the previous behavior of auto-fitting the scale to
# whatever bounding box the jump's own decoded features happened to have
# (App._initial_scale(), kept below as a general-purpose framing utility --
# still used elsewhere, e.g. by tests that frame a specific ground-truth
# area -- just no longer what a live jump uses for its OWN display scale).
DEFAULT_ZOOM_SPAN_M = 50_000 * SCREEN_HEIGHT_M   # the 1:50,000 ("500m") step, ~4.2 km

# Power-on destination (App.on_power_button()/_open_iso_path()): "show the
# map in the centre of Sofia" once a fresh ISO finishes loading, the real
# unit's own equivalent of a default post-boot view. Same coordinate
# test_map_viewer.py's own SOFIA_LON/SOFIA_LAT already uses as its
# validated real-Sofia-area ground truth, reused here rather than a new,
# independently-chosen value.
SOFIA_LON = 23.40102
SOFIA_LAT = 42.65533

# Standard great-circle-adjacent approximation, meters per degree of
# LATITUDE (longitude's own meters/degree shrinks by cos(lat), already
# handled by project_point()'s own cos(center_lat) factor -- see its
# docstring -- so this single constant, applied to the SAME `scale` value
# project_point() uses for both axes, is enough for both).
METERS_PER_DEGREE_LAT = 111_320.0


def scale_for_zoom_span_m(span_m, width_px, height_px):
    """`scale` (pixels/degree, as project_point()/App.scale use it) such
    that the SMALLER of the canvas's two pixel dimensions spans exactly
    `span_m` real-world meters -- the conversion behind ZOOM_LEVELS_M's
    discrete steps and DEFAULT_ZOOM_SPAN_M. Using the smaller dimension
    keeps the whole named span visible on screen regardless of the
    canvas's own aspect ratio."""
    span_deg = max(span_m, 1e-6) / METERS_PER_DEGREE_LAT
    return max(min(width_px, height_px), 1) / span_deg


def span_m_for_scale(scale, width_px, height_px):
    """Inverse of scale_for_zoom_span_m() (README §10 "v19 -> v20"): the
    real-world span, in meters, the SMALLER of the canvas's two pixel
    dimensions currently covers at a given `scale`. Used to gate POI
    display by each POI's own partition MapZoomLevel (MapData.
    pois_for_bbox()) -- the same span-in-meters concept ZOOM_LEVELS_M
    already uses, just read off the CURRENT view instead of picking a
    discrete step."""
    scale = max(scale, 1e-9)
    span_deg = max(min(width_px, height_px), 1) / scale
    return span_deg * METERS_PER_DEGREE_LAT


def nearest_zoom_level_index(scale, width_px, height_px, levels=ZOOM_LEVELS_M):
    """Index into `levels` (ZOOM_LEVELS_M by default) whose own
    scale_for_zoom_span_m() is closest to the given `scale` -- lets
    App._on_zoom() step exactly one discrete real-world level per wheel
    tick from WHATEVER `self.scale` currently is (a previous discrete step,
    the DEFAULT_ZOOM_SPAN_M a jump opened at, or an arbitrary value a test
    set directly), without needing to separately track "which level am I
    on" as extra mutable state."""
    scale = max(scale, 1e-9)
    best_i, best_diff = 0, None
    for i, span_m in enumerate(levels):
        level_scale = scale_for_zoom_span_m(span_m, width_px, height_px)
        diff = abs(math.log(level_scale) - math.log(scale))
        if best_diff is None or diff < best_diff:
            best_i, best_diff = i, diff
    return best_i

# How far beyond the requested bbox MapData.ensure_area_loaded() loads, as a
# fraction of the requested bbox's own size -- gives the user some pan
# headroom before another background load is triggered. See
# App._maybe_reload_viewport()/MapData.ensure_area_loaded()'s docstrings for
# the full caching-granularity rationale requested by this session's task.
AREA_PAD_FRAC = 0.6

# Margin (degrees) added when rebuilding the road-name index for a new area
# -- kept separate from AREA_PAD_FRAC because the name index is cheap to
# rebuild (see road_naming.RdCache) and a small fixed margin is simpler to
# reason about than a fraction of a possibly-tiny bbox.
RD_INDEX_MARGIN_DEG = 0.05

# City -> Street scoping padding (README §10 "v13 -> v14"): how far beyond a
# selected city's own eeu.cty bounding box (README §3.8) MapData.
# street_names_for_city() looks for real eeu.rd street records when building
# the Address Entry Street field's scoped candidate list. eeu.cty's own
# bounding box is documented (§3.8) as tight/administrative -- it wraps the
# named place's own extent, not necessarily its whole built-up area or the
# streets a resident would consider "in town" -- so a small padding margin is
# added rather than using the bare bbox. 0.15 degrees (~15-17km at this
# dataset's latitudes) was chosen empirically against the real ISO: small
# enough to keep a dense city's own streets from being swamped by a
# neighboring town's, generous enough that a real street just outside the
# tight administrative box (e.g. a residential street in a city's outskirts)
# is still included. Not a hard science -- retune if a future session finds
# a concrete case that needs it.
CITY_STREET_PAD_DEG = 0.15

# Sanity filter, found necessary during this tool's own real-ISO testing
# (see test_map_viewer.py / README §10): map_compressed_reader.py's own
# docs note the "bruteforce"/"bruteforce_unverified" find_tile_anchor()
# methods are less reliable than "structural". MAX_FEATURE_DRIFT_DEG
# discards any decoded feature whose points stray further than this from
# its OWN tile's anchor coordinate before rendering.
MAX_FEATURE_DRIFT_DEG = 3.0

# Click-to-identify a point (README §10 "v6 -> v7"): a right-click within
# this many SCREEN PIXELS of a currently-rendered point picks it -- see
# find_nearest_point() below. 10px is comfortably bigger than the ~1-1.6px
# road dot radius _redraw() draws (so an imprecise click still lands it)
# while still being tight enough not to grab an unrelated nearby point in a
# dense mp0-level view.
POINT_PICK_RADIUS_PX = 10.0

# Click-to-identify a real POI icon (README §10 "v21 -> v22"): bigger than
# POINT_PICK_RADIUS_PX since a real icon is a 34x39px image, not a 1-2px dot
# -- half its own width/height comfortably covers a click anywhere on the
# visible icon, not just its exact hotspot pixel.
POI_PICK_RADIUS_PX = 18.0

# Click-to-identify a rendered connected-road EDGE (README §10 "v16 -> v17"):
# a right-click that misses every point (see POINT_PICK_RADIUS_PX above)
# falls back to checking whether it landed within this many SCREEN PIXELS of
# a rendered connected-roads canvas.create_line() segment (point-to-segment
# distance, not just distance to either endpoint) -- see
# find_nearest_line_segment() below. Same value as POINT_PICK_RADIUS_PX: a
# line is visually thin (1.0-1.6px), so the same generous pick radius used
# for a dot works just as well for a line, and having one number instead of
# two is simpler for anyone tuning it later.
LINE_PICK_RADIUS_PX = POINT_PICK_RADIUS_PX

# Header row for the picked-points text panel -- re-inserted by
# App.on_clear_points() after clearing, so the panel always shows the
# column layout even with zero picks. Plain "|"-separated key=value-ish
# columns, not a real table widget, so it's trivially copy/pasteable as
# plain text into a chat message.
POINTS_PANEL_HEADER = (
    "#  | layer | tile_id | tile_offset | feature_idx | feature_byte_off | point_idx | lon        | lat       | "
    "rank | class | divided | paved | name\n"
    + "-" * 148 + "\n"
)

# ---------------------------------------------------------------------------
# Visual theme -- restyled (this session) to evoke the REAL RNS510 unit's
# daytime 2D map screen (warm cream background, gold major roads) rather
# than a generic "Google Maps" light theme, per reference photos taken of a
# real unit (see the task brief this session started from). Still a plain
# top-down 2D rendering -- no attempt to fake the unit's dark night mode or
# its 3D perspective mode, both out of scope.
# ---------------------------------------------------------------------------
@functools.lru_cache(maxsize=None)
def _hex_to_rgb01(hex_color):
    """"#rrggbb" -> (r, g, b) floats in [0, 1] -- GL's glColor3f()/
    glClearColor() take floats, not the hex strings PIL's ImageDraw used.

    Cached (a later session, perf fix): this is called once per line/dot
    GL bucket KEY, i.e. potentially once per edge/point in the big per-
    feature redraw loop (profiled on a real dense viewport: 279,441
    calls, 1.59s) -- but only a HANDFUL of distinct hex strings (the
    color constants just above/below) are ever actually passed, so a
    plain cache turns nearly all of that into an O(1) dict lookup."""
    s = hex_color.lstrip("#")
    return tuple(int(s[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


BG_COLOR = "#f1e9d2"             # warm cream/tan -- real unit's daytime 2D map bg
ROAD_COLOR_MAJOR = "#cf9a1a"     # warm yellow/gold -- used for connected-roads LINES of longer/named runs
ROAD_COLOR_MINOR = "#b7b0a0"     # thin gray-white -- kept for any remaining line-color use (see below)
ROAD_COLOR_UNNAMED = "#d6cfba"   # unmatched/unlabeled connecting-roads LINES, barely visible
# Real eeu.si `rank` 1-2 ("arterial" tier -- primary/secondary, below
# HIGHWAY_COLOR's bordered rank>=3 motorway tier, above plain named
# roads): a richer, more saturated orange than ROAD_COLOR_MAJOR, no
# border (reference photos draw this tier as a single-tone road, the
# border reserved for motorways only). See App._redraw_process_chunk().
# Split further by `rank` itself (2 vs 1), not the separate `class`
# field (0-12) -- `rank`'s own direction/meaning is independently
# ground-truth confirmed at its 2 extremes (see SI_ISO_PATH's own
# comment); `class`'s is not, so leaning on it for a visual split would
# be a guess dressed up as data.
ARTERIAL_COLOR = "#e0a518"        # rank == 2 ("primary")
SECONDARY_COLOR = "#d9b45a"       # rank == 1 ("secondary") -- a notch
                                   # lighter/less saturated than ARTERIAL_COLOR
# "Speed limits" mode: road color by the segment's ADAS speed limit (km/h,
# the both-directions value, else the higher of the two per-direction
# values). (upper bound inclusive, color, legend label).
SPEED_LIMIT_BANDS = (
    (30, "#b05ad8", "≤30"),
    (50, "#e8473f", "40–50"),
    (70, "#f28c28", "60–70"),
    (90, "#e6d23a", "80–90"),
    (110, "#57c45a", "100–110"),
    (255, "#3c9ef0", "120+"),
)
# Line width per road tier in that mode: motorway, arterial, plain.
SPEED_LIMIT_WIDTHS = (3.0, 2.2, 1.6)
# Roads with no speed limit in the data, in that mode (muted, thinner).
SPEED_UNKNOWN_COLOR = "#56636e"
SPEED_UNKNOWN_WIDTHS = (2.0, 1.4, 1.0)
# "Turn restrictions" mode: a dot on every junction with at least one
# banned turn other than a U-turn (parcel restr bytes + turn_res section).
# Ferry routes (eeu.si class 9 FERRY / 11 RAIL_FERRY, si_reader.ROAD_CLASSES):
# dashed blue instead of a road line straight across the water.
FERRY_COLOR = "#1e6fd9"
FERRY_WIDTH = 1.6
FERRY_CLASSES = (9, 11)

# "Land & water" mode (eeuz.fea, feature_reader.FEATURE_TYPES): area fills
# and lines rasterized into one texture under the roads.
AREA_WATER = "#a8cbe8"
AREA_FILLS = {  # type -> fill colour
    125: AREA_WATER, 80: AREA_WATER, 75: AREA_WATER, 90: AREA_WATER, 95: AREA_WATER,
    110: BG_COLOR,
    35: "#e8dcbc",
    10: "#d2e5b2", 12: "#d2e5b2", 14: "#c4dca6",
    55: "#b5d995", 204: "#bfdea2",
    150: "#dcd6e4",
    201: "#ecd3d3",               # hospital
    202: "#e0dce4", 203: "#d6d0de",  # parking area / garage
    206: "#ead7c8",               # shopping centre
    207: "#e2d6d2",               # commercial / industrial area
    208: "#ebdfc0",               # university / school
    210: "#c8e2b4",               # sports complex
    211: "#c6d2bf",               # cemetery
    214: "#f2e2a4",               # beach
}
AREA_OTHER_FILL = "#e5dccb"   # any other area type
# Paint order inside one level: sea, islands, land cover, then inland water.
AREA_ORDER = {125: 0, 80: 0, 110: 1, 35: 2, 10: 3, 12: 3, 14: 3, 55: 4, 204: 4,
              150: 5, 90: 7, 95: 7, 75: 8}
AREA_OTHER_ORDER = 6
# A style byte >= this marks a feature lying on an island (forest on an
# island, lake on an island, island in a lake): painted after everything else.
AREA_ON_ISLAND_STYLE = 70
AREA_LINES = {  # line type -> (colour, width)
    90: (AREA_WATER, 2), 95: (AREA_WATER, 1),
    183: ("#a05fb4", 2),
    200: ("#8c8c8c", 1),
    155: ("#9a94a6", 1),
}
AREA_SKIP = (11,)             # the plain land layer: the background already is land
# Area names shown on the map (towns come from eeu.cty instead) and their colours.
AREA_LABEL_COLORS = {125: "#2f6fa8", 80: "#2f6fa8", 75: "#2f6fa8", 90: "#2f6fa8",
                     110: "#5b5140", 10: "#3f7a2e", 12: "#3f7a2e", 14: "#3f7a2e",
                     55: "#3f7a2e", 204: "#3f7a2e", 150: "#5d5470"}
AREA_LABEL_MIN_PX = 60        # label an area only once it is this wide on screen
MAX_AREA_LABELS = 40
AREA_TEX_MARGIN = 0.25        # texture extends this fraction past each screen edge
FEA_MAX_CELLS = 48            # parcels per view before a coarser fea layer is used
FEA_PARCEL_CACHE = 3000

TURN_BAN_COLOR = "#ff2d55"
TURN_BAN_DOT_SIZE = 7.0
# "Signposts" mode: a dot where a signed road meets the junction its sign
# points at (the segment end in the sign's travel direction).
SIGNPOST_COLOR = "#16c79a"
SIGNPOST_DOT_SIZE = 6.0
# "Traffic signs" mode: a dot at the middle of each segment carrying a
# traffic sign (the record does not store a position along the segment).
# Vivid magenta: amber vanished on the gold roads, and near-black looked
# like the dark place-name squares.
TRAFFIC_SIGN_COLOR = "#d500f9"
TRAFFIC_SIGN_DOT_SIZE = 6.0
# signType names, only where the data pins them down (see the wiki's
# Parcel Traffic Signs page): every overtaking-zone record points at a
# type 0 or 3 sign; 15/16 sit before roads bending left/right (74%/75%);
# 17/18 split the same way more weakly and carry lengths ("1KM").
TRAFFIC_SIGN_TYPES = {
    0: "no overtaking",
    3: "no overtaking (variant)",
    15: "curve to the left",
    16: "curve to the right",
    17: "winding road, starting left (likely)",
    18: "winding road, starting right (likely)",
}
TRAFFIC_SIGN_CATEGORIES = {1: "regulatory", 3: "warning"}
# Real eeu.si `divided` -- drawn as two offset parallel lines (a real
# dual-carriageway look) instead of one, but ONLY for the already-
# higher-confidence rank>=3 motorway tier (see is_motorway_tier) -- a
# real, open wrinkle in this project's own ground-truth check (`divided`
# itself read False on both precisely-confirmed divided A1 points, even
# though the BULK 19.23%-vs-2.68% highway/non-highway rate is clean --
# see the wiki's eeu.si page) means this is cosmetic/best-effort, not a
# confirmed-accurate feature. Same hex as HIGHWAY_BORDER_COLOR/
# HIGHWAY_COLOR (the two offset copies reuse that exact bordered-
# motorway look, just twice, side by side) -- no new colors needed.
DIVIDED_CARRIAGEWAY_OFFSET_PX = 3.2
# Real eeu.si `paved` -- an unpaved LOCAL road (rank 0/unresolved tier
# only; motorways/arterials are paved 97%+ of the time in this disc's
# own bulk data, see the wiki's eeu.si page, so it's not worth the
# extra complexity for those 2 tiers) draws dashed instead of solid,
# via a separate "dashed_lines" GL bucket (same shape as "lines",
# rendered with GL_LINE_STIPPLE -- see MapGLFrame.redraw()).
UNPAVED_DASH_FACTOR = 2
UNPAVED_DASH_PATTERN = 0x00FF  # 8 on, 8 off (at the given factor)
# Road-point DOT color (README §10 "v16 -> v17"): every decoded vertex is
# drawn as a small canvas.create_oval -- previously filled with one of the
# ROAD_COLOR_* shades above (grayish/gold, per the light "Google Maps"
# theme), which the user found hard to see against the cream background.
# User's explicit request (verbatim): "make the points red dots not gray
# ones". A single, unambiguous red (Material Design "red 700") is used for
# EVERY point dot regardless of layer/importance -- this only changes DOT
# fill color; connected-roads LINES (see "v9 -> v10") still use
# ROAD_COLOR_MAJOR/ROAD_COLOR_UNNAMED by named/unnamed status, unaffected.
DOT_COLOR = "#d32f2f"
# Confirmed-highway color: eeu.rd's own cracked `highway` bit (wiki
# eeu-rd-Road-Routing-Graph.md) gives a REAL per-road signal, not the
# n_vertices-based importance proxy every other dot/line below still
# falls back to. Originally a strong green ("reads as confirmed real
# data" -- a debug-distinctness choice, not a visual-accuracy one); a
# later session, user's explicit request to match the real unit's own
# screen (reference photos) instead -- every one of them draws a
# motorway/highway as a bordered amber/orange road, never green -- so
# this is now that amber fill plus a darker brown-orange border drawn
# underneath it (HIGHWAY_BORDER_COLOR, see _redraw_process_chunk()).
HIGHWAY_COLOR = "#f5a623"
HIGHWAY_BORDER_COLOR = "#8a4b00"
# Real-junction markers (this session): map_compressed_reader.py's
# decode_topology()/resolve_topology_adjacency() degree 5-8 continuation
# fix (db_copy_node, db/db_upack.cpp:6110 in the dbal_gen tree) made
# complex-junction connectivity reliably correct for the first time --
# worth SHOWING, not just computing. Degree here means a point's real
# connection count in the SAME resolved adjacency graph connected-roads
# mode already draws lines from (`adj["edges"]`), not the vertex-density
# importance proxy ROAD_COLOR_MAJOR/MINOR still use. Two tiers, both
# visually distinct from every color already on screen (red dots, gold/
# gray connected-roads lines, green confirmed-highway, orange/blue
# predicted-divided overlay): an ordinary 3-4-way junction vs. a genuine
# 5+-way one (exactly the shape today's fix corrected) gets its own,
# louder marker, so a real complex intersection reads as obviously
# different from a simple fork at a glance.
JUNCTION_COLOR = "#0277bd"        # medium blue -- degree 3-4
MAJOR_JUNCTION_COLOR = "#6a1b9a"  # deep purple -- degree 5+ (today's fix)
ROAD_LABEL_COLOR = "#3a2f18"
# Route-shield badge (real route codes like A1/E79/B32 -- MapData.
# nearest_route_code()/App._build_label_texture()'s own "shields"
# param): a plain white-ish badge with a dark border/text, deliberately
# ONE uniform style for every route type (motorway/national/etc.) --
# eeu.si's own `route_num_type` (0-6) could in principle drive a real-
# world-style color-coded badge (motorway vs. national route colors
# differ on real signage), but that field's own category->type mapping
# isn't independently confirmed (see the wiki's eeu.si page), so this
# doesn't lean on it for a visual distinction it can't back up.
SHIELD_BG_COLOR = (248, 247, 243, 235)
SHIELD_BORDER_COLOR = (40, 50, 65, 255)
SHIELD_TEXT_COLOR = (20, 24, 32, 255)
# Road-number badges otherwise use the head unit's own per-country styles
# (research/maplabel_styles.py, from maplabel.cfg) -- see App._draw_badge().
# Road-number labels from eeuz.fea, best first: by route class (E-road,
# motorway, ...), then importance group. Shown on top of eeu.rd's shields.
MAX_FEA_SHIELDS = 30
FEA_SHIELD_MIN_GAP_PX = 48
CITY_DOT_COLOR = "#20304a"       # dark navy square markers (photo #4 style, adapted to light bg)
CITY_LABEL_COLOR = "#141c28"

# Outline colours drawn under the arterial / secondary / named / unnamed road
# tiers (None = no outline, the Custom look). Set by apply_palette().
ARTERIAL_OUTLINE_COLOR = None
SECONDARY_OUTLINE_COLOR = None
ROAD_OUTLINE_MAJOR = None
ROAD_OUTLINE_UNNAMED = None
# (fill width, outline width) per tier when an outline is drawn.
ROAD_TIER_WIDTHS = {"arterial": (2.0, 3.6), "secondary": (1.6, 3.0),
                    "named": (1.6, 2.8), "unnamed": (1.0, 2.2)}

# Shadow under city names (maplabel.cfg ".CT" style "shadow", colour 9 =
# Labeling/Colors/Label_custom_09); None = no shadow (Custom).
LABEL_SHADOW_COLOR = None

# Map palettes ("Palette" dropdown). Day and Night are the head unit's own
# colours from firmware 1500's mapconfig_day.xml / mapconfig_night.xml
# (A_HDD.frg): RoadNetwork/Design/Class0-4 for the road tiers (highway,
# arterial, secondary, named, unnamed), Feature/* for areas and lines,
# Labeling/Colors/Label_custom_10/12/13/09 for city / road / area text and
# the city-name shadow (maplabel.cfg .CT/.RD/.AR).
# Custom is this viewer's own original look.
def _day_night(bg, roads, ferry, water, city, wood, park, airport, airportroad,
               hospital, parking, industry, beach, river, border, railway,
               labels, city_dot):
    (c0, o0), (c1, o1), (c2, o2), (c3, o3), (c4, o4) = roads
    return {
        "BG_COLOR": bg, "HIGHWAY_COLOR": c0, "HIGHWAY_BORDER_COLOR": o0,
        "ARTERIAL_COLOR": c1, "ARTERIAL_OUTLINE_COLOR": o1,
        "SECONDARY_COLOR": c2, "SECONDARY_OUTLINE_COLOR": o2,
        "ROAD_COLOR_MAJOR": c3, "ROAD_OUTLINE_MAJOR": o3,
        "ROAD_COLOR_UNNAMED": c4, "ROAD_OUTLINE_UNNAMED": o4,
        "FERRY_COLOR": ferry, "AREA_WATER": water,
        "AREA_FILLS": {125: water, 80: water, 75: water, 90: water, 95: water, 110: bg,
                       35: city, 10: wood, 12: wood, 14: wood, 55: park, 204: park,
                       150: airport, 201: hospital, 202: parking, 203: parking,
                       206: parking, 207: industry, 208: parking, 210: parking,
                       211: park, 214: beach},
        "AREA_OTHER_FILL": industry,
        "AREA_LINES": {90: (river, 2), 95: (river, 1), 183: (border, 2),
                       200: (railway, 1), 155: (airportroad, 1)},
        "AREA_LABEL_COLORS": {t: labels[2] for t in AREA_LABEL_COLORS},
        "ROAD_LABEL_COLOR": labels[1], "CITY_LABEL_COLOR": labels[0],
        "LABEL_SHADOW_COLOR": labels[3],
        "CITY_DOT_COLOR": city_dot,
    }


PALETTES = {
    "Day": _day_night(
        "#d8e0d0",
        (("#f0f0f0", "#204098"), ("#e0e010", "#707070"), ("#f8f8b0", "#686868"),
         ("#f8f8f8", "#787878"), ("#c8c8c8", "#787878")),
        "#30469e", "#80a8c8", "#c8b898", "#90c090", "#88a870", "#989898", "#b8b8b8",
        "#a8a8a8", "#a09070", "#b4b4b4", "#d0df93", "#80a8c8", "#484810", "#787878",
        ("#000000", "#000000", "#3828b8", "#ffffff"), "#503828"),
    "Night": _day_night(
        "#101818",
        (("#b0b0c0", "#2848b0"), ("#a09000", "#c8c8c8"), ("#706840", "#a0a0a0"),
         ("#484848", "#888888"), ("#282828", "#585858")),
        "#183080", "#282848", "#383010", "#002818", "#002010", "#282828", "#404040",
        "#303030", "#181800", "#282828", "#303050", "#282848", "#283010", "#586464",
        ("#f0f0f0", "#f0f0f0", "#a59cff", "#000000"), "#908080"),
}
# One-way arrows (firmware OneWaySymbols/Outlinecolor, Innercolor).
ONEWAY_OUTLINE_COLOR = "#2048a8"
ONEWAY_INNER_COLOR = "#ffffff"
PALETTES["Day"].update(ONEWAY_OUTLINE_COLOR="#2048a8", ONEWAY_INNER_COLOR="#ffffff")
PALETTES["Night"].update(ONEWAY_OUTLINE_COLOR="#1840a0", ONEWAY_INNER_COLOR="#ffffff")
# One-way arrows are drawn at map scales up to this (the mp0 steps; the
# firmware's own OneWaySymbols/MaxScale value is not on disc).
ONEWAY_MAX_SCALE = 20_000
ONEWAY_SPACING_PX = 70.0
ONEWAY_SIZE_PX = 6.0   # half the symbol's side
PALETTES["Custom"] = {k: (dict(v) if isinstance(v, dict) else v)
                      for k, v in ((k, globals()[k]) for k in PALETTES["Day"])}
PALETTE_NAMES = ("Day", "Night", "Custom")
DEFAULT_PALETTE = "Day"
CURRENT_PALETTE = "Custom"
# Bumped when Day / Night are re-read from a firmware image, so cached render
# plans built with the old colours are not reused.
PALETTE_REV = 0


def palette_from_mapconfig(cfg, night=False):
    """A Day / Night palette from a firmware map/mapconfig_<day|night>.xml
    ({setting path: "#rrggbb"}, HmiFirmware.map_config()), or None if a
    setting it needs is missing."""
    f = lambda name, kind="Areacolor": cfg["Feature/%s/%s" % (name, kind)]
    road = lambda k: (cfg["RoadNetwork/Design/Class%d/Linecolor" % k],
                      cfg["RoadNetwork/Design/Class%d/Outlinecolor" % k])
    lab = lambda k: cfg["Labeling/Colors/Label_custom_%02d" % k]
    try:
        pal = _day_night(
            f("Background"), tuple(road(k) for k in range(5)), f("Ferry", "Linecolor"), f("Ocean"),
            f("City"), f("Wood"), f("Citypark"), f("Airport"), f("Airportroad", "Linecolor"),
            f("Hospital"), f("Parkinglot"), f("Industry"), f("Beach"), f("River", "Linecolor"),
            f("Countryborder", "Linecolor"), f("Railway", "Outlinecolor"),
            (lab(10), lab(12), lab(13), lab(9)),
            # The city square is drawn in one colour: the symbol's dark part
            # on each background (outline by day, fill at night).
            f("Citysymbol", "Linecolor" if night else "Outlinecolor"))
        pal.update(ONEWAY_OUTLINE_COLOR=cfg["OneWaySymbols/Outlinecolor"],
                   ONEWAY_INNER_COLOR=cfg["OneWaySymbols/Innercolor"])
    except KeyError:
        return None
    return pal


def load_firmware_palettes(fw):
    """Replace the Day / Night palettes with the colours of firmware image
    `fw` (hmi_firmware.HmiFirmware). True if both were read."""
    global PALETTE_REV
    new = {}
    for name in ("Day", "Night"):
        try:
            pal = palette_from_mapconfig(fw.map_config(name.lower()), night=(name == "Night"))
        except Exception:
            pal = None
        if pal is None:
            return False
        new[name] = pal
    PALETTES.update(new)
    PALETTE_REV += 1
    return True


def apply_palette(name):
    """Switch the module-level map colours to palette `name`. Render plans
    are keyed by the palette name (App._current_plan_key()), so cached
    plans are rebuilt with the new colours."""
    global CURRENT_PALETTE
    for k, v in PALETTES[name].items():
        globals()[k] = dict(v) if isinstance(v, dict) else v
    CURRENT_PALETTE = name


def road_bucket_order():
    """Line-bucket keys of the road tiers in draw order for the current
    palette: every outline first (minor to major), then every fill (minor
    to major), so outlines never cover another road's fill."""
    w = ROAD_TIER_WIDTHS
    tiers = [(ROAD_COLOR_UNNAMED, ROAD_OUTLINE_UNNAMED, w["unnamed"]),
             (ROAD_COLOR_MAJOR, ROAD_OUTLINE_MAJOR, w["named"]),
             (SECONDARY_COLOR, SECONDARY_OUTLINE_COLOR, w["secondary"]),
             (ARTERIAL_COLOR, ARTERIAL_OUTLINE_COLOR, w["arterial"]),
             (HIGHWAY_COLOR, HIGHWAY_BORDER_COLOR, (2.2, 4.8))]
    outlines = [_rgb_key(o, ow) for _, o, (fw, ow) in tiers if o]
    fills = [_rgb_key(c, fw) for c, _, (fw, ow) in tiers]
    return outlines + fills
MARKER_FILL = "#e8821b"          # orange current-position marker (photos #3/#4)
MARKER_OUTLINE = "#8a4c0a"
PICK_MARK_COLOR = "#c2185b"      # magenta ring/number for click-to-identify picks (v6 -> v7) -- distinct
PICK_MARK_HALO = "#ffffff"       # from every other on-map color (gold roads, navy cities, orange marker)
# Real POI markers (README §10 "v19 -> v20", EDB/POI/POI.DB3) -- Material
# Design "purple 700", chosen to be visually distinct from every other
# on-map color already in use (red road dots, gold road lines, navy city
# dots, orange current-position marker, magenta pick rings).
POI_DOT_COLOR = "#7b1fa2"
POI_LABEL_COLOR = "#4a148c"

# Sirius TravelLink POI markers (a separate, optional data source, see
# MapData.load_sirius_data()) -- Material Design "teal 700", chosen to be
# visually distinct from the purple regular-POI markers above as well as
# every other on-map color already in use.
SIRIUS_POI_DOT_COLOR = "#00796b"
SIRIUS_POI_LABEL_COLOR = "#004d40"

# --- Hardware bezel / physical-unit chrome (photo #1) ----------------------
BEZEL_COLOR = "#26282c"          # dark gunmetal/black plastic
BEZEL_BUTTON_BG = "#3a3d42"
BEZEL_BUTTON_FG = "#e8e8e8"
BEZEL_BUTTON_ACTIVE_BG = "#4c5058"
SCREEN_BORDER_COLOR = "#050505"  # glossy black inset frame around the screen

# --- On-screen software chrome (photos #2/#3/#4) ----------------------------
STATUS_BAR_BG = "#12151b"        # dark segmented bottom bar
STATUS_BAR_FG = "#d8dde3"
STATUS_BADGE_BG = "#33445a"      # "2D" mode badge
STATUS_DIVIDER_COLOR = "#2a2f38"
SEARCH_PANEL_BG = "#1c3145"      # dark blue-gray gradient-ish destination-entry bg
SEARCH_PANEL_FG = "#dbe4ec"
SEARCH_PANEL_FG_DIM = "#8fa2b5"
TEAL_ACCENT = "#2f7f8f"          # teal/blue "Options"/"Curr. pos." style buttons
TEAL_ACCENT_ACTIVE = "#3d9cae"
TEAL_ACCENT_FG = "#f2fbfd"

# Don't label a named run shorter than this on screen -- a cheap filter
# for a genuinely degenerate (near-zero-length, e.g. duplicate-point) ...
# (Details: wiki Map Viewer Tool.)
MIN_LABEL_PIXEL_LEN = 0.5
LABEL_DEDUP_PX = 65          # don't draw a second same-name label within this many px
# A real dense city viewport can have thousands of distinctly-named
# streets simultaneously in view (a direct consequence of the fix
# above) -- LABEL_DEDUP_PX alone only prevents the SAME street from
# getting more than one label, it does nothing to stop that many
# DIFFERENT streets' labels from visually overlapping each other.
# Capped the same way MAX_CITY_LABELS/MAX_POI_LABELS already cap their
# own label count regardless of marker/road count -- road_label_
# candidates is already sorted longest-on-screen-run first, so the cap
# keeps the most visually prominent roads' labels, same priority rule
# this project already uses elsewhere.
MAX_ROAD_LABELS = 150
# Real-world max zoom-out span (meters, same ZOOM_LEVELS_M/
# span_m_for_scale() vocabulary used elsewhere) at which a NAMED road's
# label still shows, tiered by its real eeu.si `rank` (user's explicit
# request: on the real unit, small/local street names only appear once
# zoomed in close, while a major road's own name stays visible across a
# much wider zoom range -- "larger streets shown when zoomed in AND
# zoomed out to a specific zoom level"). Keyed by the SAME 3 render
# tiers _redraw_process_chunk() already uses for line color/width
# (motorway/arterial/plain) -- see `is_motorway_tier`/`seginfo.rank`
# there. Not independently ground-truth-confirmed (no exact real-unit
# zoom-threshold measurement to match against) -- a reasoned estimate,
# tunable without touching the rest of the labeling pipeline.
LABEL_MAX_SPAN_M_LOCAL = 1_000.0
LABEL_MAX_SPAN_M_ARTERIAL = 20_000.0
LABEL_MAX_SPAN_M_MOTORWAY = 75_000.0
# Route-shield labels (real route codes like A1/E79/B32 -- MapData.
# nearest_route_code(), see its own docstring) -- a bigger dedup radius
# than LABEL_DEDUP_PX since a route code should repeat far more
# sparsely along a real highway than a street name would, and a small,
# fixed cap (shields have no on-screen-length priority signal to sort
# by the way road names do, so this is just "don't draw more than a
# handful at once", not a longest-first ranking).
ROUTE_SHIELD_DEDUP_PX = 220
MAX_ROUTE_SHIELDS = 24
# Safety cap on how many motorway_midpoints candidates get examined per
# redraw (not just how many shields end up accepted) -- the REAL fix
# for the "goes Not Responding while panning" bug this feature
# originally shipped with is MapData.route_codes_in_bbox() (a one-time
# viewport-local pre-filter, see App._redraw_finish()'s own "Route-
# shield labels" comment for the full story), which makes each
# candidate's own lookup cheap again -- this cap is just an extra
# safety margin against a pathological case (e.g. an extremely wide
# zoomed-out view with both a huge motorway_midpoints list AND a large
# in-bbox route-code subset).
MAX_ROUTE_SHIELD_CANDIDATES = 400
MAX_CITY_LABELS = 40
MAX_POI_LABELS = 40  # README §10 "v19 -> v20" -- caps POI text labels regardless of marker count
POI_ICON_CELL_PX = 52  # README §10 "v20 -> v21" -- declutter grid cell size (icons are 34x39px; padded for breathing room)
BIG_CITY_AREA_DEG2 = 0.02    # bbox area above which a city gets the bolder/larger label

# Sanity upper bound on a city's bbox area for DISPLAY ranking purposes --
# see city_reader.CtyCache.query()'s `max_area` docstring: a handful of real
# eeu.cty records (so far only seen among postal-code sub-entries) have an
# implausibly huge bounding box (tens of degrees) that would otherwise win
# every "rank by area" low-zoom label slot ahead of the real large cities
# actually in view. No genuine city/admin area in this dataset was observed
# anywhere near this large (Timisoara, one of the biggest seen, is ~0.1).
CITY_MAX_AREA_DEG2 = 2.0

# Zoom-dependent city importance threshold: (scale_upper_bound, min_bbox_area_deg2).
# scale is pixels/degree -- larger scale means more zoomed in, so the
# threshold shrinks as you zoom in, surfacing progressively smaller places,
# mirroring how a real map's label density works. Calibrated against this
# project's own already-validated eeu.cty bbox areas (README §3.8): Tirana's
# real bbox area is ~0.038 deg^2, Timisoara's ~0.10, a small named locality's
# ("GUITGIA, LAMPEDUSA E LINOSA") is ~0.00014 -- an EARLIER version of this
# table used a first threshold of 0.5 deg^2, which is bigger than any real
# city in this dataset and silently hid every city label (found via this
# session's own real-ISO test, see test_map_viewer.py / README §10); these
# numbers keep capital-city-sized entries visible even fairly zoomed out.
_CITY_ZOOM_THRESHOLDS = [
    (1500.0, 0.02),
    (4000.0, 0.005),
    (10000.0, 0.0008),
    (30000.0, 0.0001),
    (80000.0, 0.00002),
    (float("inf"), 0.000003),
]


def city_min_area_for_scale(scale):
    """Minimum eeu.cty bounding-box area (deg^2) a city must have to be
    labeled at the given canvas scale (pixels/degree). See
    _CITY_ZOOM_THRESHOLDS above."""
    for max_scale, min_area in _CITY_ZOOM_THRESHOLDS:
        if scale < max_scale:
            return min_area
    return _CITY_ZOOM_THRESHOLDS[-1][1]


# ---------------------------------------------------------------------------
# Core, GUI-free logic -- exercised directly by test_map_viewer.py
# ---------------------------------------------------------------------------

def project_point(lon, lat, center_lon, center_lat, scale):
    """Simple local equirectangular projection: (lon,lat) degrees -> canvas
    pixel offset from the center point, given `scale` pixels/degree.
    x grows east, y grows... DOWN on screen for increasing y pixel value, so
    latitude (which increases northward) is negated to point up-screen."""
    x = (lon - center_lon) * math.cos(math.radians(center_lat)) * scale
    y = -(lat - center_lat) * scale
    return x, y


def compute_visible_bbox(center_lon, center_lat, scale, pan_x, pan_y, width, height):
    """Inverse of project_point()+the canvas-centering offset used by
    App._to_canvas(): given the current view state and canvas size, return
    the (lon_min, lon_max, lat_min, lat_max) currently visible on screen.
    This is what drives dynamic tile/name/city loading on pan/zoom."""
    cos_lat = math.cos(math.radians(center_lat))
    if abs(cos_lat) < 1e-9:
        cos_lat = 1e-9 if cos_lat >= 0 else -1e-9
    lon_left = center_lon + (-width / 2 - pan_x) / (cos_lat * scale)
    lon_right = center_lon + (width / 2 - pan_x) / (cos_lat * scale)
    lat_top = center_lat + (height / 2 + pan_y) / scale
    lat_bottom = center_lat - (height / 2 - pan_y) / scale
    lon_min, lon_max = (lon_left, lon_right) if lon_left <= lon_right else (lon_right, lon_left)
    lat_min, lat_max = (lat_bottom, lat_top) if lat_bottom <= lat_top else (lat_top, lat_bottom)
    return (lon_min, lon_max, lat_min, lat_max)


def canvas_to_lonlat(cx, cy, center_lon, center_lat, scale, pan_x, pan_y, width, height):
    """Inverse of App._to_canvas() (which is project_point() plus the
    canvas-centering/pan offset): canvas pixel (cx, cy) -> (lon, lat).
    Used by the click-to-identify feature (README §10 "v6 -> v7") to turn a
    right-click's screen position into a real-world coordinate before
    looking for the nearest rendered point. Pure function, no GUI/Tk
    dependency, so it's directly testable against a known (lon, lat) run
    through project_point() first."""
    x = cx - width / 2 - pan_x
    y = cy - height / 2 - pan_y
    cos_lat = math.cos(math.radians(center_lat))
    if abs(cos_lat) < 1e-9:
        cos_lat = 1e-9 if cos_lat >= 0 else -1e-9
    lon = center_lon + x / (cos_lat * scale)
    lat = center_lat - y / scale
    return lon, lat


def _name_at_point(named_ranges, point_index):
    """Look up the road name (or None) covering `point_index` in a
    feature's own `named_ranges` list (`[(start, end, name), ...]`, as
    road_naming.name_features() attaches it). Shared between
    find_nearest_point() and App._redraw()'s connected-roads line-color
    logic (README §10 "v9 -> v10") so both use exactly the same "which
    named run is this point part of" rule instead of two independently-
    maintained copies of the same loop."""
    for start, end, name in named_ranges or ():
        if start <= point_index <= end:
            return name
    return None


def _ranges_to_index(bounds):
    """`bounds` = [a0, b0, a1, b1, ...] (half-open ranges) -> one int64
    array holding a0..b0-1, a1..b1-1, ... in order."""
    ab = np.asarray(bounds, dtype=np.int64).reshape(-1, 2)
    starts, lengths = ab[:, 0], ab[:, 1] - ab[:, 0]
    total = int(lengths.sum())
    if total == 0:
        return np.zeros(0, dtype=np.int64)
    first = np.cumsum(lengths) - lengths  # output position of each range
    return np.arange(total, dtype=np.int64) + np.repeat(starts - first, lengths)


def _bucket_arrays(buckets, parts):
    """Final float32 vertex array per bucket key: the numpy chunks the
    chunked road loop produced for that key (in order), followed by any
    plain-list vertices other draw passes appended. Key order = `buckets`'
    own insertion order (GL draw order)."""
    out = {}
    for key, verts in buckets.items():
        chunks = parts.get(key)
        if not chunks:
            out[key] = np.asarray(verts, dtype=np.float32)
            continue
        arrs = [c.astype(np.float32) for c in chunks]
        if verts:
            arrs.append(np.asarray(verts, dtype=np.float32))
        out[key] = np.concatenate(arrs)
    return out


# Range kinds in App._feature_render_plan() entries: consecutive-point
# edges, the same edges doubled/offset for a divided road, single points.
_RK_EDGES, _RK_DIVIDED, _RK_DOTS = 0, 1, 2

_RGB_KEY_CACHE = {}


def _rgb_key(hex_color, size):
    """GL bucket key (r, g, b, width_or_size), one shared tuple per
    distinct key so cached render plans don't each hold their own copy."""
    k = (hex_color, size)
    key = _RGB_KEY_CACHE.get(k)
    if key is None:
        key = _RGB_KEY_CACHE[k] = _hex_to_rgb01(hex_color) + (size,)
    return key


def _render_cache(feat):
    """Per-feature cache dict for view-independent render data (its numpy
    point array, its render plan), for features that aren't tile-backed
    (TileSegments keep their own per-tile cache)."""
    rc = feat.get("_render_cache")
    if rc is None:
        rc = feat["_render_cache"] = {}
    return rc


class TileSegments(collections.abc.Sequence):
    """One decoded tile's road segments, stored as arrays (MapData.
    decode_tile()): every segment's points in one (N, 2) float64 lon/lat
    array `xy`, segment i being xy[starts[i]:starts[i + 1]], plus per-
    segment int64 `left`/`right` (real node ids), `seginfo` (eeu.si
    index) and `road_id` (-1 = none), object array `names` (eeu.rd name
    via road_id, or None) and bool array `highway`.

    Acts as a read-only sequence of Segment views (dict-like, with the
    same keys the old per-segment feature dicts had), so code that wants
    one segment at a time still can; the redraw and click-identify paths
    read the arrays directly instead.

    `naming` is (named_ranges_per_segment, is_highway_array) once
    MapData.ensure_area_loaded() has run nearest-coordinate name matching
    on this tile (layers without address data), else None (every segment
    is one run named by its own road_id). `block` caches App's render
    plan for this tile."""

    __slots__ = ("layer", "tile_id", "tile_offset", "tile_declen", "unresolved",
                 "xy", "starts", "left", "right", "seginfo", "road_id", "names",
                 "highway", "speed", "speed_lr", "speed_rl", "speed_conditions",
                 "ban_from", "ban_to", "ban_side", "ban_multi", "ban_paths", "signposts",
                 "traffic_signs", "lanes", "z_levels", "marker", "time_restrictions",
                 "naming", "block", "_segs", "_base_ranges", "__weakref__")

    def __init__(self, layer, tile_id, tile_offset, tile_declen, unresolved, arrays=None,
                 names=None, highway=None):
        self.layer = layer
        self.tile_id = tile_id
        self.tile_offset = tile_offset
        self.tile_declen = tile_declen
        self.unresolved = unresolved
        if arrays is None:
            arrays = {"xy": np.zeros((0, 2), dtype=np.float64),
                      "starts": np.zeros(1, dtype=np.int64)}
            for k in ("left", "right", "seginfo", "road_id"):
                arrays[k] = np.zeros(0, dtype=np.int64)
        self.xy = arrays["xy"]
        self.starts = arrays["starts"]
        self.left = arrays["left"]
        self.right = arrays["right"]
        self.seginfo = arrays["seginfo"]
        self.road_id = arrays["road_id"]
        m = len(self.left)
        self.names = names if names is not None else np.full(m, None, dtype=object)
        self.highway = highway if highway is not None else np.zeros(m, dtype=bool)
        # ADAS speed limits, km/h, 0 = none (mcr._adas_speed_limits()).
        none = np.zeros(m, dtype=np.uint8)
        self.speed = arrays.get("speed", none)
        self.speed_lr = arrays.get("speed_lr", none)
        self.speed_rl = arrays.get("speed_rl", none)
        # Conditional limits: {segment index: [record, ...]} (sparse).
        self.speed_conditions = arrays.get("speed_conditions", {})
        # Banned turns (mcr._kept_turn_bans()): from/to segment, junction end
        # (of 'to' for simple bans, of 'from' for multi), multi flag, and
        # the segment paths of the multi ones.
        empty = np.zeros(0, dtype=np.int64)
        self.ban_from = arrays.get("ban_from", empty)
        self.ban_to = arrays.get("ban_to", empty)
        self.ban_side = arrays.get("ban_side", empty)
        self.ban_multi = arrays.get("ban_multi", empty)
        self.ban_paths = arrays.get("ban_paths", [])
        # Signposts: {segment index: [record, ...]} (lazy, mcr._signposts()).
        self.signposts = arrays.get("signposts", {})
        # Traffic signs: {segment index: [record, ...]} (lazy, mcr._traffic_signs()).
        self.traffic_signs = arrays.get("traffic_signs", {})
        # Lanes: {segment index: {"lanes", "connections"}} (lazy, mcr._lanes()).
        self.lanes = arrays.get("lanes", {})
        # Node z-levels ({position: z}, {exc position: z}) and per-segment
        # end markers (bit0/bit1: left/right end uses exc positions).
        self.z_levels = arrays.get("z_levels", ({}, {}))
        self.marker = arrays.get("marker", np.zeros(m, dtype=np.int64))
        # Time-dependent access restrictions: {segment index: [record, ...]}
        # (lazy, mcr._time_restrictions()).
        self.time_restrictions = arrays.get("time_restrictions", {})
        self.naming = None
        self.block = None
        self._segs = None
        self._base_ranges = None

    def end_levels(self, i):
        """(left end z, right end z) of segment i: grade-separation level of
        its two end nodes (0 = ground, +1 over, -1 under)."""
        pos, exc = self.z_levels
        mk = int(self.marker[i]) if i < len(self.marker) else 0
        return ((exc if mk & 1 else pos).get(int(self.left[i]), 0),
                (exc if mk & 2 else pos).get(int(self.right[i]), 0))

    @property
    def tiles(self):
        return (self,)

    def ban_points(self):
        """Point index (into xy) of each banned turn's junction."""
        seg = np.where(self.ban_multi == 1, self.ban_from, self.ban_to)
        st = self.starts
        return np.where(self.ban_side == 1, st[seg + 1] - 1, st[seg])

    def seg_name(self, i):
        """Segment i's road name (first named run), or None."""
        return _name_at_point(self.ranges(i), 0)

    def turn_bans_for(self, i):
        """Banned turns involving segment i, as short text lines."""
        out = []
        label = lambda j: self.seg_name(j) or "segment %d" % j
        end = lambda side: "left" if side == 0 else "right"
        paths = iter(self.ban_paths)
        for f, t, side, multi in zip(self.ban_from.tolist(), self.ban_to.tolist(),
                                     self.ban_side.tolist(), self.ban_multi.tolist()):
            if multi:
                path = next(paths)
                if i in path:
                    out.append("no manoeuvre %s" % " -> ".join(label(j) for j in path))
                continue
            if f == t == i:
                out.append("no U-turn at the %s end" % end(side))
            elif t == i:
                out.append("no turn onto this road (%s end) from %s" % (end(side), label(f)))
            elif f == i:
                out.append("no turn from this road onto %s" % label(t))
        return out

    def __len__(self):
        return len(self.starts) - 1

    def segments(self):
        segs = self._segs
        if segs is None:
            segs = self._segs = tuple(Segment(self, i) for i in range(len(self)))
        return segs

    def __getitem__(self, i):
        return self.segments()[i]

    def __iter__(self):
        return iter(self.segments())

    def __eq__(self, other):
        return _seq_eq(self, other)

    __hash__ = object.__hash__

    def is_highway_array(self):
        naming = self.naming
        return naming[1] if naming is not None else self.highway

    def ranges(self, i):
        """Segment i's named_ranges list: [(start, end, name), ...]."""
        naming = self.naming
        if naming is not None:
            return naming[0][i]
        base = self._base_ranges
        if base is None:
            ends = (np.diff(self.starts) - 1).tolist()
            base = self._base_ranges = [[(0, e, nm)] for e, nm in zip(ends, self.names.tolist())]
        return base[i]


def _seq_eq(a, b):
    if a is b:
        return True
    if not isinstance(b, (list, tuple, collections.abc.Sequence)) or isinstance(b, str):
        return NotImplemented
    if len(a) != len(b):
        return False
    return all(x == y for x, y in zip(a, b))


def _seg_points(t, i):
    s, e = int(t.starts[i]), int(t.starts[i + 1])
    return list(map(tuple, t.xy[s:e].tolist()))


def _seg_road_id(t, i):
    r = int(t.road_id[i])
    return None if r < 0 else r


# Segment's built-in keys (the old per-segment feature dict's keys).
_SEG_GETTERS = {
    "points": _seg_points,
    "named_ranges": lambda t, i: t.ranges(i),
    "left_node": lambda t, i: int(t.left[i]),
    "right_node": lambda t, i: int(t.right[i]),
    "road_id": _seg_road_id,
    "is_highway": lambda t, i: bool(t.is_highway_array()[i]),
    "seginfo_index": lambda t, i: int(t.seginfo[i]),
    "feature_index": lambda t, i: i,
    "layer": lambda t, i: t.layer,
    "tile_id": lambda t, i: t.tile_id,
    "tile_offset": lambda t, i: t.tile_offset,
    "tile_declen": lambda t, i: t.tile_declen,
    "topology_unresolved": lambda t, i: t.unresolved,
}


def _lane_arrows(mask):
    """A lane's arrow bitmask as text: "straight+right", "-" if none."""
    if mask == pr.LANE_NO_ARROW:
        return "-"
    names = [pr.LANE_ARROWS[b] for b in range(8) if mask >> b & 1]
    names += ["bit%d" % b for b in (8, 9) if mask >> b & 1]
    return "+".join(names) or "?"


def _lane_lines(tile, i):
    """Text lines describing segment i's lanes and lane connections, from
    the parcel lane sections (empty list if it has none)."""
    rec = tile.lanes.get(i) if tile.lanes else None
    if not rec:
        return []
    lines = []
    by_flow = {}
    for lane in rec["lanes"]:
        by_flow.setdefault(lane["flow"], []).append(lane)
    for flow, lanes in sorted(by_flow.items()):
        direction = {2: "left->right", 3: "right->left"}.get(flow, "flow %d" % flow)
        lines.append("lanes %s: %s" % (direction, " ".join("[%s]" % _lane_arrows(l["arrows"]) for l in lanes)))
    for c in rec["connections"]:
        targets = []
        for a in c["arms"]:
            j = a["exit_seg"]
            if j is not None and 0 <= j < len(tile):
                targets.append(tile.seg_name(j) or "segment %d" % j)
            elif a["arm"] != 15:
                targets.append("arm %d" % a["arm"])
        lanes_used = sorted({f for f, _ in c["pairs"]})
        lines.append("at the %s end: lane%s %s -> %s" % (
            c["end"], "s" if len(lanes_used) != 1 else "", ",".join(map(str, lanes_used)) or "-",
            " -> ".join(targets) or "?"))
    return lines


def _speed_limits(feat):
    """(both, left->right, right->left, conditional) ADAS speed limits for
    a Segment view: km/h ints (None where not given) and the list of
    conditional-limit records (None if none); all None for anything else."""
    if isinstance(feat, Segment):
        t, i = feat.tile, feat.i
        return (int(t.speed[i]) or None, int(t.speed_lr[i]) or None, int(t.speed_rl[i]) or None,
                t.speed_conditions.get(i))
    return (None, None, None, None)


# Conditional speed limit `type` (adas_speed content bits 0-2), named after
# the head unit's own VAdasSpeedLimitType enum (parcel_reader.
# ADAS_SPEED_LIMIT_TYPES; see the wiki's Parcel ADAS page). For a variable
# speed sign (7) the value byte is not a speed; it matches the 0-5 range of
# the firmware's VAdasSpeedSignPosition, shown as the sign's position.
COND_SPEED_TYPES = {
    0: "advisory",
    1: "school",
    2: "rain",
    3: "snow",
    4: "time-dependent",
    5: "seasonal",
    6: "lane-dependent",
    7: "variable speed sign",
}
_SIGN_POSITIONS = {
    0: "left end, left side", 1: "left end, right side", 2: "left end, overhead",
    3: "right end, left side", 4: "right end, right side", 5: "right end, overhead",
}
_WEEKDAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _format_time_term(t):
    """One adas_oot operand as text (see parcel_reader.decode_adas_oot())."""
    parts = []
    if "start_day" in t and t["type"] == 4:
        d0, n = t["start_day"], t["duration_days"]
        if 1 <= d0 <= 7:
            if n <= 1:
                parts.append(_WEEKDAYS[d0 - 1])
            else:
                parts.append("%s-%s" % (_WEEKDAYS[d0 - 1], _WEEKDAYS[(d0 - 1 + n - 1) % 7]))
    if "start_hour" in t:
        sm = t.get("start_minute", 0)
        sm = 0 if sm == 63 else sm
        start = t["start_hour"] * 60 + sm
        end = start + t["duration_hours"] * 60 + t["duration_minutes"]
        parts.append("%02d:%02d-%02d:%02d" % (start // 60 % 24, start % 60, end // 60 % 24 if end % 1440 else 24,
                                               end % 60))
    if t["type"] == 3:
        m0 = t.get("start_month_or_week", 63)
        if "duration_weeks" not in t and 1 <= m0 <= 12 and t.get("duration_months"):
            m1 = (m0 - 1 + t["duration_months"] - 1) % 12
            parts.append("%s-%s" % (_MONTHS[m0 - 1], _MONTHS[m1]) if t["duration_months"] > 1 else _MONTHS[m0 - 1])
        elif 1 <= m0 <= 12:
            parts.append("week-based rule in %s" % _MONTHS[m0 - 1])
        else:
            parts.append("date rule")
    # Terms 5-7 are the firmware's ADAS_TIME_YMF / _YML / _YMT, whose fields
    # are not decoded: show the firmware name.
    return " ".join(parts) or "time rule %s" % pr.ADAS_OP_OR_TIME_TYPES.get(
        t["type"], "type %d" % t["type"]).replace("ADAS_TIME_", "")


def _format_times(times):
    """A postfix time expression (time-window type 0 = AND, 1 = EXCEPT,
    2 = OR: the firmware's ADAS_OP_AND / _MINUS / _OR) as infix text,
    e.g. "Mon-Fri 07:00-21:00 except Jul-Aug". An
    operator short of operands takes "always" for the missing left side
    (e.g. [Jul-Aug] EXCEPT -> "not Jul-Aug"), as ~0.3% of drivable_oot
    expressions on the disc need."""
    wrap = lambda x: "(%s)" % x[1] if x[0] != "term" and " " in x[1] else x[1]
    stack = []
    for t in times:
        if t["type"] in (0, 1, 2):
            if len(stack) >= 2:
                b, a = stack.pop(), stack.pop()
                if t["type"] == 0:
                    stack.append(("and", "%s %s" % (a[1], b[1])))
                elif t["type"] == 1:
                    stack.append(("except", "%s except %s" % (wrap(a), wrap(b))))
                else:
                    stack.append(("or", "%s or %s" % (wrap(a) if a[0] == "and" else a[1],
                                                      wrap(b) if b[0] == "and" else b[1])))
            elif stack and t["type"] == 1:
                stack.append(("except", "not %s" % wrap(stack.pop())))
            continue
        stack.append(("term", _format_time_term(t)))
    return "; ".join(s[1] for s in stack)


def _format_speed_condition(c):
    """One conditional limit as text, e.g. "60 km/h 23:00-24:00 or
    00:00-05:00 (time-dependent)"."""
    if c["type"] == 7:
        value = "sign at %s" % _SIGN_POSITIONS.get(c["speed"], "position %d" % c["speed"])
    else:
        value = "%d km/h" % c["speed"]
    when = _format_times(c["times"]) if c["times"] else ""
    direction = {1: " left->right", 2: " right->left"}.get(c["direction"], "")
    label = COND_SPEED_TYPES.get(c["type"], "type %d" % c["type"])
    return "%s%s%s (%s)" % (value, direction, " " + when if when else "", label)


class Segment(collections.abc.MutableMapping):
    """Dict-like view of segment `i` of a TileSegments. Reads come from the
    tile's arrays; keys set on the view (e.g. a cache) are kept on the
    view itself and take precedence."""

    __slots__ = ("tile", "i", "_extra")

    def __init__(self, tile, i):
        self.tile = tile
        self.i = i
        self._extra = None

    @property
    def n(self):
        return int(self.tile.starts[self.i + 1] - self.tile.starts[self.i])

    @property
    def xy(self):
        st = self.tile.starts
        return self.tile.xy[st[self.i]:st[self.i + 1]]

    def __getitem__(self, key):
        extra = self._extra
        if extra is not None and key in extra:
            return extra[key]
        g = _SEG_GETTERS.get(key)
        if g is None:
            raise KeyError(key)
        return g(self.tile, self.i)

    def __setitem__(self, key, value):
        if self._extra is None:
            self._extra = {}
        self._extra[key] = value

    def __delitem__(self, key):
        if self._extra is None or key not in self._extra:
            raise KeyError(key)
        del self._extra[key]

    def __iter__(self):
        yield from _SEG_GETTERS
        if self._extra:
            yield from (k for k in self._extra if k not in _SEG_GETTERS)

    def __len__(self):
        extra = self._extra or ()
        return len(_SEG_GETTERS) + sum(1 for k in extra if k not in _SEG_GETTERS)

    def __repr__(self):
        return "Segment(%s tile %s #%d)" % (self.tile.layer, self.tile.tile_id, self.i)


class FeatureList(collections.abc.Sequence):
    """The pooled road segments of an area load (MapData.
    ensure_area_loaded()): the non-empty TileSegments in `tiles`, in
    order, read as one flat sequence of Segment views."""

    __slots__ = ("tiles", "_ends", "__weakref__")

    def __init__(self, tiles=()):
        self.tiles = [t for t in tiles if len(t)]
        self._ends = list(itertools.accumulate(len(t) for t in self.tiles))

    def __len__(self):
        return self._ends[-1] if self._ends else 0

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self[k] for k in range(*i.indices(len(self)))]
        n = len(self)
        if i < 0:
            i += n
        if not 0 <= i < n:
            raise IndexError("FeatureList index out of range")
        k = bisect.bisect_right(self._ends, i)
        base = self._ends[k - 1] if k else 0
        return self.tiles[k].segments()[i - base]

    def __iter__(self):
        for t in self.tiles:
            yield from t.segments()

    def __eq__(self, other):
        return _seq_eq(self, other)

    __hash__ = object.__hash__


def _count_points_and_named_runs(features):
    """(total points, number of named runs) over `features`."""
    tiles = _tiles_of(features)
    if tiles is None:
        n_points = sum(len(f["points"]) for f in features)
        n_named = sum(1 for f in features for (_, _, name) in f.get("named_ranges", ()) if name)
        return n_points, n_named
    n_points = sum(len(t.xy) for t in tiles)
    n_named = 0
    for t in tiles:
        if t.naming is not None:
            n_named += sum(1 for rr in t.naming[0] for (_, _, name) in rr if name)
        else:
            n_named += sum(1 for name in t.names.tolist() if name)
    return n_points, n_named


def _tiles_of(features):
    """The TileSegments behind `features` (a FeatureList or a single
    TileSegments), or None for any other sequence of feature dicts."""
    if isinstance(features, (FeatureList, TileSegments)):
        return features.tiles
    return None


def _feat_len(feat):
    """Number of points of one feature (dict or Segment)."""
    if type(feat) is Segment:
        return feat.n
    return len(feat["points"])


def _feat_xy(feat):
    """A feature's points as an (n, 2) float64 array, built once."""
    if type(feat) is Segment:
        return feat.xy
    rc = _render_cache(feat)
    xy = rc.get("xy")
    if xy is None:
        xy = rc["xy"] = np.asarray(feat["points"], dtype=np.float64)
    return xy


def find_nearest_point(features, click_lon, click_lat, center_lat, scale, max_px=POINT_PICK_RADIUS_PX):
    """Click-to-identify core lookup (README §10 "v6 -> v7"): scan every
    point of every feature in `features` (the same flat, already-decoded/
    already-named list App.features holds -- one element per
    map_compressed_reader.decode_features() feature dict, each tagged by
    MapData.decode_tile() with "layer"/"tile_id"/"tile_offset"/
    "tile_declen"/"feature_index" and, after road_naming.name_features(),
    "named_ranges") and return identifying info for whichever point is
    closest to (click_lon, click_lat), IF it's within `max_px` screen
    pixels at the given view `scale` -- otherwise None (deliberately not an
    error: clicking empty map space is an expected, ordinary case).

    Distance is measured in the SAME pixel-space metric project_point()
    uses (longitude distance scaled by cos(center_lat) before multiplying
    by `scale`, exactly like project_point()'s own x term), not raw
    degrees -- this is what makes a flat pixel-radius cutoff meaningful
    regardless of latitude or zoom level, and it's a one-line reuse of the
    existing projection math rather than a new distance model. This is a
    brute-force numpy scan over every in-memory point (no spatial index) --
    a pick happens once per click, not once per redraw.

    Returns a dict (WITHOUT a "number" key -- the caller, App._on_point_pick,
    assigns that on a successful pick) with every field a future session
    would need to locate this exact point's raw bytes again -- see
    _point_info()'s own docstring for the exact key set -- or None if
    nothing is within `max_px` pixels."""
    cos_lat = math.cos(math.radians(center_lat))
    if abs(cos_lat) < 1e-9:
        cos_lat = 1e-9 if cos_lat >= 0 else -1e-9
    # Vectorized over every point at once. Same arithmetic, same order as
    # the old per-point loop (so the same float results), and the same tie
    # rule: the old loop's `<=` kept the LAST point at the minimum
    # distance, hence `[-1]` below.
    packed = _packed_points(features)
    if packed is None:
        return None
    xy_all, starts, owners = packed
    dx = (xy_all[:, 0] - click_lon) * cos_lat * scale
    dy = (xy_all[:, 1] - click_lat) * scale
    d2 = dx * dx + dy * dy
    d2_min = d2.min()
    if not d2_min <= max_px * max_px:
        return None
    flat = int(np.flatnonzero(d2 == d2_min)[-1])
    # Map the flat index back to (feature, point-within-feature).
    part = int(np.searchsorted(starts, flat, side="right")) - 1
    return _point_info(features[owners[part]], flat - int(starts[part]))


# One-entry cache for _packed_points(): the App replaces self.features with
# a NEW list whenever the loaded area changes, so "same list object, same
# length" means "same points". Holding the list itself (not its id())
# rules out a recycled id matching a different list.
_PACKED_POINTS_CACHE = {"features": None, "n": -1, "packed": None}


def _packed_points(features):
    """All points of `features` as one (N, 2) float64 array, plus `starts`
    (offset of each contributing feature's first point, with a final
    total) and `owners` (index into `features` of each contributing
    feature; features with no points are skipped). None if there are no
    points. Reuses the per-feature "_xy" arrays App._redraw_process_chunk()
    caches, and caches the packed result for repeated clicks on the same
    feature list."""
    c = _PACKED_POINTS_CACHE
    if c["features"] is features and c["n"] == len(features):
        return c["packed"]
    tiles = _tiles_of(features)
    if tiles is not None:
        # Tile arrays: every segment has >= 2 points, so every feature
        # contributes and owners is the identity.
        if tiles:
            xy = np.concatenate([t.xy for t in tiles])
            offs = np.cumsum([0] + [len(t.xy) for t in tiles[:-1]])
            starts = np.concatenate([t.starts[:-1] + o for t, o in zip(tiles, offs.tolist())]
                                    + [np.array([len(xy)], dtype=np.int64)])
            packed = (xy, starts, range(len(features)))
        else:
            packed = None
        c["features"], c["n"], c["packed"] = features, len(features), packed
        return packed
    parts = []
    owners = []
    for feat_idx, feat in enumerate(features):
        if not _feat_len(feat) if type(feat) is Segment else not feat.get("points"):
            continue
        parts.append(_feat_xy(feat))
        owners.append(feat_idx)
    if parts:
        starts = np.cumsum([0] + [len(p) for p in parts])
        packed = (np.concatenate(parts), starts, owners)
    else:
        packed = None
    c["features"], c["n"], c["packed"] = features, len(features), packed
    return packed


def find_nearest_poi(pois, click_lon, click_lat, center_lat, scale, max_px=POI_PICK_RADIUS_PX):
    """Click-to-identify for real POIs (README §10 "v21 -> v22") -- same
    pixel-distance metric and "nearest within max_px, else None" contract
    as find_nearest_point() above, just over `pois` (a list of dicts with
    "lon"/"lat"/"name"/"category_name"/"partition_id" -- see
    App._rendered_pois, the exact set the last _redraw() actually drew
    after decluttering, NOT the full pois_for_bbox() result, so a click
    can only ever hit an icon the user could actually see). Returns the
    matching POI dict, or None."""
    cos_lat = math.cos(math.radians(center_lat))
    if abs(cos_lat) < 1e-9:
        cos_lat = 1e-9 if cos_lat >= 0 else -1e-9
    best = None
    best_d2 = max_px * max_px
    for poi in pois:
        dx = (poi["lon"] - click_lon) * cos_lat * scale
        dy = (poi["lat"] - click_lat) * scale
        d2 = dx * dx + dy * dy
        if d2 <= best_d2:
            best_d2 = d2
            best = poi
    return best


def _iter_high_confidence_edges(features, topo_caches):
    """Yield (feat, a_idx, b_idx) for every edge App._redraw() would
    actually draw as a real connected-roads canvas.create_line(): each
    `feat` is now one real road SEGMENT (decode_tile()'s own parcel
    model, see its docstring) whose own point chain is ALWAYS a genuine,
    directly-connected real road run -- so every CONSECUTIVE pair of its
    own points is a real edge, except for a rare "topology_unresolved"
    fallback feature (the old model, used only when a tile's real
    parcel fails to parse), which gets no lines at all, same as
    _redraw()'s own connected-roads block. `topo_caches` is accepted
    (not used) purely for call-site signature stability -- real
    connectivity no longer needs a separate cache lookup to iterate,
    only the feature's own "topology_unresolved" tag. This is the
    shared "what edges are actually visible on screen right now"
    iterator used both by _redraw() (implicitly, via the same
    per-feature walk inlined there) and by find_nearest_line_segment()
    below, so an edge pick can never identify an edge that isn't
    actually drawn."""
    del topo_caches  # unused -- see docstring
    for feat in features:
        if feat.get("topology_unresolved"):
            continue
        pts = feat.get("points") or ()
        for a in range(len(pts) - 1):
            yield feat, a, a + 1


def _point_segment_dist2(px, py, ax, ay, bx, by):
    """Squared distance from point (px,py) to the line SEGMENT (not
    infinite line) from (ax,ay) to (bx,by), in whatever 2D unit the
    caller's coordinates are already in (this module always calls it in the
    same "pixel-space" metric project_point()/find_nearest_point() use, not
    raw canvas pixels -- see find_nearest_line_segment())."""
    dx, dy = bx - ax, by - ay
    seg_len2 = dx * dx + dy * dy
    if seg_len2 <= 1e-12:
        ex, ey = px - ax, py - ay
        return ex * ex + ey * ey
    t = ((px - ax) * dx + (py - ay) * dy) / seg_len2
    t = max(0.0, min(1.0, t))
    cx, cy = ax + t * dx, ay + t * dy
    ex, ey = px - cx, py - cy
    return ex * ex + ey * ey


def _point_info(feat, pt_idx):
    """Build the SAME identifying-info dict shape find_nearest_point()
    returns (layer/tile_id/tile_offset/tile_declen/feature_index/
    feature_byte_offset/point_index/lon/lat/name/seginfo_index), for one
    specific known point of `feat` -- shared by find_nearest_line_
    segment() below so an edge pick's two endpoints carry exactly the
    same identifying information a direct point pick would.
    "seginfo_index" is the raw, unresolved index (App._seginfo_for_pick()
    is what actually looks it up against eeu.si -- this module-level
    function has no MapData/self.data to resolve it against)."""
    lon, lat = feat["points"][pt_idx]
    speed, speed_lr, speed_rl, conditions = _speed_limits(feat)
    return {
        "speed_limit": speed,
        "speed_limit_lr": speed_lr,
        "speed_limit_rl": speed_rl,
        "speed_conditions": conditions,
        "turn_bans": feat.tile.turn_bans_for(feat.i) if isinstance(feat, Segment) else None,
        "signposts": feat.tile.signposts.get(feat.i) if isinstance(feat, Segment) else None,
        "traffic_signs": feat.tile.traffic_signs.get(feat.i) if isinstance(feat, Segment) else None,
        "lanes": _lane_lines(feat.tile, feat.i) if isinstance(feat, Segment) else None,
        "end_levels": feat.tile.end_levels(feat.i) if isinstance(feat, Segment) else None,
        "time_restrictions": feat.tile.time_restrictions.get(feat.i) if isinstance(feat, Segment) else None,
        "seg_index": feat.i if isinstance(feat, Segment) else None,
        "seg_ends": (tuple(feat["points"][0]), tuple(feat["points"][-1])) if isinstance(feat, Segment) else None,
        "layer": feat.get("layer"),
        "tile_id": feat.get("tile_id"),
        "tile_offset": feat.get("tile_offset"),
        "tile_declen": feat.get("tile_declen"),
        "feature_index": feat.get("feature_index"),
        "feature_byte_offset": feat.get("offset"),
        "point_index": pt_idx,
        "lon": lon,
        "lat": lat,
        "name": _name_at_point(feat.get("named_ranges"), pt_idx),
        "seginfo_index": feat.get("seginfo_index"),
    }


def find_nearest_line_segment(features, topo_caches, click_lon, click_lat, center_lat, scale,
                               max_px=LINE_PICK_RADIUS_PX):
    """Click-to-identify-an-EDGE core lookup (README §10 "v16 -> v17"): the
    line-segment counterpart to find_nearest_point() above, for debugging
    the still-unsolved topology/connectivity resolution (§3.6) -- lets the
    user right-click a specific DRAWN connected-roads line and get back
    exactly which two real points it connects, to report back whether that
    connection is correct.

    Scans every edge _iter_high_confidence_edges() yields (i.e. exactly the
    edges App._redraw() actually draws as real canvas.create_line() segments
    when "Draw connected roads" is on -- never a guessed/low-confidence
    edge, since those never reach this iterator either) and returns the
    IDENTIFYING-INFO PAIR (find_nearest_point()'s own dict shape, for each
    endpoint) of whichever edge's SEGMENT (point-to-segment distance, not
    just distance to an endpoint -- clicking the middle of a long edge must
    still hit it) is closest to (click_lon, click_lat), if within `max_px`
    screen pixels at the given view `scale` -- otherwise None.

    Distance is measured in the exact same pixel-space metric
    find_nearest_point() uses (longitude scaled by cos(center_lat) before
    multiplying by `scale`), for the same reason: a flat pixel-radius cutoff
    stays meaningful regardless of latitude/zoom. Plain, dependency-free
    scan (no spatial index) -- same "once per click, not once per redraw"
    reasoning find_nearest_point() already documents.

    Returns `(info_a, info_b)` or `None`."""
    cos_lat = math.cos(math.radians(center_lat))
    if abs(cos_lat) < 1e-9:
        cos_lat = 1e-9 if cos_lat >= 0 else -1e-9

    del topo_caches  # unused -- see _iter_high_confidence_edges()
    # Vectorized over every drawn edge at once: the same edges
    # _iter_high_confidence_edges() yields, the same arithmetic in the same
    # order as _point_segment_dist2() (so the same float results), and the
    # same tie rule (its `<=` kept the LAST edge at the minimum distance).
    packed = _packed_points(features)
    if packed is None:
        return None
    xy_all, starts, owners = packed
    tiles = _tiles_of(features)
    if tiles is not None:
        unresolved = np.concatenate([np.full(len(t), bool(t.unresolved)) for t in tiles])
    else:
        unresolved = np.array([bool(features[o].get("topology_unresolved")) for o in owners], dtype=bool)
    lens = np.diff(starts)
    n_edges = np.where(unresolved, 0, np.maximum(lens - 1, 0))
    a = _ranges_to_index(np.stack((starts[:-1], starts[:-1] + n_edges), axis=1).ravel())
    if not len(a):
        return None
    ax = (xy_all[a, 0] - click_lon) * cos_lat * scale
    ay = (xy_all[a, 1] - click_lat) * scale
    bx = (xy_all[a + 1, 0] - click_lon) * cos_lat * scale
    by = (xy_all[a + 1, 1] - click_lat) * scale
    dx, dy = bx - ax, by - ay
    seg_len2 = dx * dx + dy * dy
    degenerate = seg_len2 <= 1e-12
    with np.errstate(divide="ignore", invalid="ignore"):
        t = ((0.0 - ax) * dx + (0.0 - ay) * dy) / np.where(degenerate, 1.0, seg_len2)
    t = np.maximum(0.0, np.minimum(1.0, t))
    cx, cy = ax + t * dx, ay + t * dy
    ex = np.where(degenerate, 0.0 - ax, 0.0 - cx)
    ey = np.where(degenerate, 0.0 - ay, 0.0 - cy)
    d2 = ex * ex + ey * ey
    hits = np.flatnonzero(d2 <= max_px * max_px)
    if not len(hits):
        return None
    d2_min = d2[hits].min()
    flat = int(a[hits[d2[hits] == d2_min][-1]])
    part = int(np.searchsorted(starts, flat, side="right")) - 1
    feat = features[owners[part]]
    a_idx = flat - int(starts[part])
    return _point_info(feat, a_idx), _point_info(feat, a_idx + 1)


def bbox_contains(outer, inner, tol=1e-9):
    """True if `outer` (lon_min,lon_max,lat_min,lat_max) fully contains
    `inner`, within a small tolerance. Used to decide whether the tiles/
    road-name index already loaded for `outer` still cover a new viewport
    `inner` without needing a reload."""
    olon_min, olon_max, olat_min, olat_max = outer
    ilon_min, ilon_max, ilat_min, ilat_max = inner
    return (
        olon_min - tol <= ilon_min and ilon_max <= olon_max + tol and
        olat_min - tol <= ilat_min and ilat_max <= olat_max + tol
    )


def pad_bbox(lon_min, lon_max, lat_min, lat_max, pad_frac):
    """Expand a bbox by `pad_frac` of its own width/height on every side
    (used to give pan/zoom headroom before the next reload is needed)."""
    dlon = max(lon_max - lon_min, 1e-5)
    dlat = max(lat_max - lat_min, 1e-5)
    pad_lon = dlon * pad_frac
    pad_lat = dlat * pad_frac
    return (lon_min - pad_lon, lon_max + pad_lon, lat_min - pad_lat, lat_max + pad_lat)


def nice_scale_step(value_m):
    """Round `value_m` (meters) down to a 'nice' 1/2/5 x 10^n step, the same
    convention real map scale bars use (photos #3/#4's "1.5 km"/"500 km"
    bottom-right indicator). Used by App._update_scale_bar() -- kept as a
    plain function (no GUI dependency) so it's directly testable."""
    if value_m <= 0:
        return 1.0
    exp = math.floor(math.log10(value_m))
    base = value_m / (10 ** exp)
    if base < 1.5:
        nice = 1.0
    elif base < 3.5:
        nice = 2.0
    elif base < 7.5:
        nice = 5.0
    else:
        nice = 10.0
    return nice * (10 ** exp)


class SearchHit:
    """One row of a unified road+city+POI search result."""

    __slots__ = ("kind", "name", "lon", "lat", "extra")

    def __init__(self, kind, name, lon, lat, extra=None):
        self.kind = kind  # "road", "city", "poi", or "sirius" (README §10 "v22 -> v23"/"v41 -> v42")
        self.name = name
        self.lon = lon
        self.lat = lat
        self.extra = extra  # core.RoadRecord, city_reader.CityRecord, or a poi_db_reader.search_pois() dict

    def label(self):
        tag = {"city": "[City]", "poi": "[POI]", "sirius": "[Sirius]"}.get(self.kind, "[Road]")
        suffix = ""
        if self.kind in ("poi", "sirius") and self.extra and self.extra.get("category_name"):
            suffix = "  (%s)" % self.extra["category_name"]
        return "%s  %s%s  (%.5f, %.5f)" % (tag, self.name, suffix, self.lon, self.lat)

    def jump_span_deg(self, default_span):
        """Suggested half-span (degrees) to load/zoom to when jumping to
        this hit -- for a city, scaled to roughly fit its own bounding box;
        for a road, scaled to roughly fit the matched segment's own real
        geographic extent (`delta_lon`/`delta_lat` on the RoadRecord --
        cracked via eeu.mod's schema, see wiki "eeu.rd" page: a bounding-box
        width/height, median ~350m/mean ~1.1km real-world segment diagonal);
        for anything else (POI/Sirius), the caller's layer-default span."""
        if self.kind == "city" and self.extra is not None:
            lon_min, lat_min, lon_max, lat_max = self.extra.bbox
            span = max(lon_max - lon_min, lat_max - lat_min) * 0.75
            return max(0.01, min(span, 2.0))
        if self.kind == "road" and self.extra is not None:
            delta_lon = getattr(self.extra, "delta_lon", 0.0)
            delta_lat = getattr(self.extra, "delta_lat", 0.0)
            span = max(delta_lon, delta_lat) * 2.0
            return max(0.01, min(span, default_span))
        return default_span


def _feature_keep_indices(features, anchor):
    """Given a decode_features() list and an optional tile anchor (as
    stored in MapData.geo_indexes[layer][tile_id] -- a
    map_compressed_reader.build_geo_index() entry, `(lon, lat, method)`),
    return the indices (in order) of features that pass
    MapData.decode_tile()'s own drift-plausibility filter
    (MAX_FEATURE_DRIFT_DEG) -- factored out (README §10 "v9 -> v10") so
    MapData.get_tile_adjacency() can reproduce EXACTLY the same "kept"
    feature ordering that decode_tile()'s own "feature_index" tags use,
    without duplicating the filter condition in two places that could
    silently drift apart. `anchor=None` (no geo-index entry for this
    tile) keeps every feature, matching decode_tile()'s own fallback.

    BUG FIX (README §10 "v9 -> v10"): this used to unpack `anchor` as a
    bare `(a_lon, a_lat)` 2-tuple, but build_geo_index() actually returns
    3-tuples `(lon, lat, method)` -- every real call site passes a real
    geo-index entry, so this raised `ValueError: too many values to
    unpack` on EVERY tile that had a geo-index anchor (i.e. essentially
    every tile), which decode_tile()'s caller (MapData.ensure_area_loaded())
    silently swallowed as `cache[tid] = []`, making tile decoding produce
    ZERO features project-wide -- caught by test_map_viewer.py's
    pre-existing (unrelated) "expected some decoded road features near a
    real city" assertion failing outright, not a connected-roads-specific
    symptom."""
    if anchor is None:
        return list(range(len(features)))
    a_lon, a_lat = anchor[0], anchor[1]
    return [
        i for i, feat in enumerate(features)
        if all(
            abs(lon - a_lon) <= MAX_FEATURE_DRIFT_DEG and abs(lat - a_lat) <= MAX_FEATURE_DRIFT_DEG
            for lon, lat in feat["points"]
        )
    ]


# seg_list divided/non-divided PREDICTION (this session, EXPERIMENTAL --
# see MapData.seg_predict_caches's own comment in __init__ for the full
# ground-truth/confidence writeup; this is a real signal from real human-
# verified ground truth, NOT a confirmed byte-level crack). Only meaningful
# for layer == "mg4" -- mp0 is a confirmed different byte structure.
_SEG_PREDICT_MAX_STEPS = 200_000  # capped well below the module's own
# 8,000,000-step default so a pathological tile can never stall a redraw
# for long -- a tile that doesn't parse within this budget is reported as
# "unknown" (see below), same as a tile with too few 8-byte records to
# form an opinion; both render as the neutral/unknown color, never a guess.
_SEG_PREDICT_MIN_RECORDS = 15  # below this many 8-byte records, the
# zero_rate percentage is too noisy to trust (single-digit sample sizes
# swing wildly) -- report "unknown" rather than a low-confidence guess.


def _predict_seg_divided(raw, declen, feature, features):
    """Real, EXPERIMENTAL prediction for one feature: parse its seg_list
    tail (research/map_compressed_reader.py's seg_tail_region()) and check
    what fraction of its 8-byte records have byte1==0, byte2==0, or
    byte3==0 -- REFINED (a later session) from the original byte2/3-only
    check to also include byte1, and to DROP byte4 (its own small "leak"
    on the A1 ground-truth tile turned out to be numeric coincidence --
    byte4 is the low byte of the trailing numeric `value` field, not an
    independent flag -- see decode_topology()'s own docstring, "byte4's
    own small leak" section, for the full analysis). Bytes 1/2/3 each
    individually showed an EXACT 0/163 and 0/110 rate on the 2 precisely-
    matched CONFIRMED-divided ground-truth tiles. Returns a dict
    {"n8", "zero_rate", "prediction"} where prediction is "divided"
    (zero_rate < 3%), "non-divided" (>= 3%), or "unknown" (parse failed,
    or too few 8-byte records to trust the rate) -- NEVER raises; any
    exception is treated the same as a parse failure (real tile data is
    messy; a bad prediction must never crash a redraw)."""
    try:
        tail = mcr.seg_tail_region(raw, declen, feature, features)
        ok, records, id_len, steps = mcr.parse_seg_tail_records(
            tail, max_steps=_SEG_PREDICT_MAX_STEPS)
    except Exception:
        return {"n8": 0, "zero_rate": None, "prediction": "unknown"}
    if not ok:
        return {"n8": 0, "zero_rate": None, "prediction": "unknown"}
    n8 = 0
    zero_either = 0
    for pos, idv, length in records:
        if length == 8:
            n8 += 1
            if tail[pos + 1] == 0 or tail[pos + 2] == 0 or tail[pos + 3] == 0:
                zero_either += 1
    if n8 < _SEG_PREDICT_MIN_RECORDS:
        return {"n8": n8, "zero_rate": None, "prediction": "unknown"}
    zero_rate = zero_either / n8 * 100.0
    prediction = "divided" if zero_rate < 3.0 else "non-divided"
    return {"n8": n8, "zero_rate": zero_rate, "prediction": prediction}


def _route_like_mask(name_cols):
    """Vectorized `iof_reader.is_route_like_name()` over a (rows x
    RD_NAME_SIZE) uint8 array of raw eeu.rd name fields, each cut at its
    first NUL byte. Same pattern as that function's regex,
    `^[A-Za-z]{0,4}-?\\d{1,5}[A-Za-z]?$` (including `$` also matching
    just before one trailing newline), checked as: a leading letter run
    of at most 4, an optional hyphen, a digit run of 1-5, an optional
    single letter, then the end of the name. Returns a bool array."""
    rows = np.ascontiguousarray(name_cols)
    n, width = rows.shape
    if n == 0:
        return np.zeros(0, dtype=bool)
    cols = np.arange(width)[None, :]
    r = np.arange(n)
    is_letter = ((rows >= 65) & (rows <= 90)) | ((rows >= 97) & (rows <= 122))
    is_digit = (rows >= 48) & (rows <= 57)

    def first_true(mask):
        return np.where(mask.any(axis=1), mask.argmax(axis=1), width)

    def byte_at(pos):
        return np.where(pos < width, rows[r, np.minimum(pos, width - 1)], 0)

    name_len = first_true(rows == 0)
    p = first_true(~is_letter)
    q = p + (byte_at(p) == 45)
    e = first_true(~is_digit & (cols >= q[:, None]))
    after = e + np.isin(byte_at(e), np.r_[65:91, 97:123])
    ends = (after == name_len) | ((byte_at(after) == 10) & (after + 1 == name_len))
    return (p <= 4) & (e - q >= 1) & (e - q <= 5) & ends


class _LazyRdNames:
    """Sequence of eeu.rd record names for the given record indices,
    decoded on access instead of up front -- the route-shield index holds
    ~520K of them but only ever reads a handful per redraw."""

    __slots__ = ("_body", "_rd_idx")

    def __init__(self, body, rd_idx):
        self._body = body
        self._rd_idx = rd_idx

    def __len__(self):
        return len(self._rd_idx)

    def __getitem__(self, i):
        off = int(self._rd_idx[i]) * rdn.RD_RECORD_SIZE + rdn.RD_NAME_OFFSET
        return self._body[off:off + rdn.RD_NAME_SIZE].split(b"\x00", 1)[0].decode("latin-1")


class MapData:
    """GUI-free core: resolves the MAP_COMPRESSED tile layers' byte
    extents directly inside the source ISO (NO extraction -- see load()'s
    own docstring), extracts eeu.rd/eeu.il (via rns510_core.MapProject) +
    eeu.cty to local temp files (unchanged, read by other modules), builds
    each fast layer's geo-index (README §10) plus in-memory road-name and
    city caches, and answers "what should be
    visible for this viewport" queries -- pooling points from every
    AVAILABLE layer (see available_layers() below) that isn't excluded by
    the caller's `allowed_layers` (the "Show layers" checkboxes, README §10
    "v8 -> v9"). **As of "v16 -> v17"** this is CHECKBOX-ONLY control: the
    current view scale no longer restricts which layers are considered at
    all (the "v5 -> v6" cumulative, scale-stacked `layers_for_scale()`
    model this docstring used to describe is superseded for this purpose --
    see ensure_area_loaded()'s own docstring for the full history and the
    known performance tradeoff). Tile decoding is lazy and cached forever,
    per layer. Read-only -- never writes to the ISO.

    Details: wiki Map Viewer Tool."""

    def __init__(self, iso_path, workdir=None):
        self.iso_path = iso_path
        self._owns_workdir = workdir is None
        self.workdir = workdir or tempfile.mkdtemp(prefix="rns510_viewer_")
        os.makedirs(self.workdir, exist_ok=True)
        # PERSISTENT (not self.workdir -- that's a fresh tempdir every run)
        # disk cache for the slow, decode-every-tile geo/bbox indexes --
        # see mcr.build_geo_index_cached()/build_bbox_index_cached()'s own
        # docstrings. Lives next to this script, survives across runs, so
        # re-opening the SAME disc never re-pays the real 34-55s/layer
        # decode cost (this module's own docstring) after the first time.
        self.geo_index_cache_dir = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "geo_index_cache")
        self.cty_path = None         # rns510_iso.IsoFileRef, set by load() -- no extraction (README §4)
        self.si_path = None          # rns510_iso.IsoFileRef, set by load() -- no extraction
        self.abc_path = None         # rns510_iso.IsoFileRef to eeu.abc, set by load()
        self._language_table = None  # language_table() cache
        self.fea_path = None         # rns510_iso.IsoFileRef to eeuz.fea, set by load()
        self._fea = None             # feature_reader.FeaFile, opened on first use
        self._fea_cache = {}         # {(layer, ix, iy): [Feature]} in LRU order
        self.tmc_path = None         # rns510_iso.IsoFileRef to eeu.tmc, set by load()
        self._tmc = None             # tmc_reader.TmcFile, opened on first use
        self._tmc_graph = None       # tmc_reader.RoadGraph over eeuz.mp0, built on first use
        self._il = None              # il_reader.IntersectionList, loaded on first use
        self._il_owners = None       # _il_entry_owners() cache
        self._tmc_lock = threading.Lock()  # lookups run on a worker thread (App._append_tmc_row())
        self.si_records = None      # list[si_reader.SegInfo], set by load() -- index == a feature's own "seginfo_index"
        self._si_arrays = None      # si_arrays() cache: (si_records, rank, divided, paved)

        self.layer_paths = {}       # {layer: rns510_iso.IsoFileRef into the ISO -- no extraction, see load()}
        self.directories = {}       # {layer: mcr.read_directory() result}
        self.geo_indexes = {}       # {layer: {tile_id: (lon, lat, method)}}
        self._geo_arrays = {}       # {layer: (tile_ids_np, lons_np, lats_np)}
        self.bbox_indexes = {}      # {layer: {tile_id: (lon_min,lon_max,lat_min,lat_max)}} -- README S8 item 3
        self._bbox_arrays = {}      # {layer: (tile_ids_np, lon_min_np, lon_max_np, lat_min_np, lat_max_np)}
        self.native_hints = {}      # {layer: {tile_id: (coord_degrees, axis)}} -- mcr.scan_native_geo_hints(), README S8 item 1
        self._hint_arrays = {}      # {layer: (lon_tile_ids_np, lon_coords_np, lat_tile_ids_np, lat_coords_np)} -- split by axis (see scan_native_geo_hints()'s axis-tag update), so tile_ids_in_bbox() can test each hint against only its own correct range

        self.mp0_ready = False      # True once HEAVY_LAYER's geo-index is built
        self.mp0_building = False   # True while load_heavy_layer() is running

        # Real POI display (README §10 "v19 -> v20") -- loaded lazily in
        # its OWN background task after "Open Map ISO" returns, same
        # deferred-loading pattern as mp0 (load_heavy_layer() above):
        # decoding all 4.7M Coordinate values is real, non-trivial work
        # that shouldn't block opening the disc. poi_path is an
        # rns510_iso.IsoFileRef, set by load_poi_data() -- no extraction
        # (README §4), None until that runs.
        self.poi_path = None
        self.poi_ready = False      # True once poi_cache is fully loaded
        self.poi_building = False   # True while load_poi_data() is running
        self.poi_cache = None       # poi_db_reader.load_poi_cache() result
        self.poi_icons = None       # poi_db_reader.load_poi_icons() result (raw PNG bytes per partition_id)

        # Sirius TravelLink POIs (research/swl_5238_reader.py's own "SIRIUS.DB3"
        # section) -- a completely separate, optional data source from a
        # different disc (a factory SWL/firmware disc, not the map ISO), loaded
        # on demand via App.on_load_sirius(), not automatically like poi_path
        # above. sirius_path is a plain filesystem path (a real standalone
        # SQLite file already sitting on disk, unlike POI.DB3 which lives
        # inside the map ISO) -- poi_db_reader._connect()'s existing plain-path
        # fallback handles it with zero new reader code; load_poi_cache()/
        # load_poi_partitions() both work UNCHANGED against it (verified
        # directly: same column names in Poi_BaseAttributes/
        # PoiPartition_BaseAttributes/Category_BaseAttributes as POI.DB3's own
        # schema -- 158,088 real POIs decode correctly, real category names
        # "Fuel Station"/"Weather Station"/"Movie Theater"/"Ski Resort").
        self.sirius_path = None
        self.sirius_ready = False
        self.sirius_building = False
        self.sirius_cache = None    # poi_db_reader.load_poi_cache() result
        self.sirius_icons = None    # poi_db_reader.load_poi_icons() result -- also works UNCHANGED
                                     # against SIRIUS.DB3 (real 34x39 PNGs, same Image_BaseAttributes/
                                     # ImageBlob_BaseAttributes/Image_ImageBlob_Relation chain as POI.DB3)

        self.search_project = None  # core.MapProject, for road name search
        self.rd_cache = None        # road_naming.RdCache
        self.cty_cache = None       # city_reader.CtyCache

        # Oscillation-garbage filter STATE (README S10 "v10 -> v11",
        # DEFAULT FLIPPED in "v15 -> v16" -- real-ISO testing found the ...
        # (Details: wiki Map Viewer Tool.)
        self.trim_oscillation = False
        self.tile_caches = {layer: {} for layer in ALL_LAYERS}  # per-layer decode cache
        # Per-layer REAL node-connectivity cache (a later session --
        # replaces the old resolve_topology_adjacency() search/shift-
        # scoring entirely, see the wiki's Parcel Core Sections and
        # MAP_COMPRESSED Container Format pages): {layer: {tile_id:
        # {"node_degree": {node_id: int}, "unresolved": bool}}}.
        # `node_degree` is the real, literal count of segment endpoints
        # touching each node -- no confidence, no shift, no search --
        # computed directly by decode_tile() every time (unconditionally,
        # no `want_adjacency` gate needed any more: it's part of parsing,
        # not a separate expensive resolve pass). `unresolved` is True
        # only on the rare tile whose real parcel model fails to parse
        # (see decode_tile()'s own "topology_unresolved" tag) -- not a
        # low-confidence signal, a genuine per-tile parse-failure flag.
        self.topo_caches = {layer: {} for layer in ALL_LAYERS}
        # Per-layer real node COORDINATE cache, index-aligned with
        # topo_caches' own `node_degree` (same node ids): {layer:
        # {tile_id: {node_id: (lon, lat)}}}. Needed by "Draw cross-tile
        # connections" to get a degree-1 node's own real coordinate
        # without re-deriving it from marker bits -- see
        # map_compressed_reader.build_tile_features_from_parcel()'s own
        # docstring for why this is already correctly resolved there.
        self._node_coord_caches = {layer: {} for layer in ALL_LAYERS}
        # Per-layer "pre-filter decode" cache (README §10 "v17 -> v18",
        # adjacency-backfill performance fix): {layer: {tile_id: (raw,
        # declen, features, keep_idx)}} -- the OLD model's decoded state,
        # for the handful of unrelated experimental readers that still
        # need it (`get_tile_seg_prediction()`/`get_tile_district_names()`/
        # `get_tile_pronunciations()`/the mp0 zone2/zone3a summaries).
        # (Details: wiki Map Viewer Tool.)
        self._predecode_caches = {layer: {} for layer in ALL_LAYERS}
        # Per-layer road-name-match cache (README §10 "v18 -> v19" perf
        # fix): {layer: {(tile_id, tol_m): [named_ranges per kept feature,
        # ...]}}, index-aligned with decode_tile()'s own "feature_index"
        # tag, same lifetime/invalidation policy as topo_caches (never
        # evicted; reset alongside tile_caches on set_trim_oscillation()
        # so a cached tile_id's named_ranges can never outlive the decode
        # they were built from -- no UI reaches this toggle anymore, see that
        # attribute's own comment in __init__, but it's still exercised
        # programmatically). See ensure_area_loaded()'s own docstring for why this
        # exists: avoids re-running match_feature() (a real per-vertex
        # spatial lookup) over the WHOLE pooled feature set on every single
        # pan/zoom reload, only tiles genuinely new to `self` pay that cost.
        self.name_caches = {layer: {} for layer in ALL_LAYERS}
        # Whole-result cache for `ensure_area_loaded()`'s own "named"
        # feature-list assembly (a later session, perf fix): {name_tol_m, ...
        # (Details: wiki Map Viewer Tool.)
        self._named_features_cache_key = None
        self._named_features_cache_result = []
        # Per-layer seg_list divided/non-divided PREDICTION cache (this
        # session, experimental): {layer: {tile_id: [per-feature dict or ...
        # (Details: wiki Map Viewer Tool.)
        self.seg_predict_caches = {layer: {} for layer in ALL_LAYERS}
        # Per-tile district/neighborhood NAME-TABLE cache (later session,
        # partially cracked): {layer: {tile_id: [dict, ...]}}, one dict
        # per real embedded name entry found -- see
        # map_compressed_reader.extract_district_names()'s own docstring
        # for the exact fields. ONLY ever populated for layer == "mp0"
        # (the only layer this string-table convention has been found
        # in). TILE-LEVEL, not per-point/per-segment -- there is no known
        # way yet to attribute a specific entry to a specific street/
        # point, so this is surfaced as "this tile's own area labels",
        # not tied to whichever point was actually picked.
        self.district_name_caches = {layer: {} for layer in ALL_LAYERS}
        # Per-tile `mp0` "zone 2" seg_list record cache (later session,
        # partially cracked, EXPERIMENTAL): {layer: {tile_id: dict or
        # None}}, one `mcr.decode_mp0_zone2()` result per tile. ONLY ever
        # populated for layer == "mp0". The tag byte this record format
        # uses is PER-STREET, not a fixed attribute-type code (confirmed
        # by testing on multiple real tiles -- see decode_mp0_zone2()'s
        # own docstring), so the "most categorical slot" shown in the UI
        # is computed fresh per tile via zone2_categorical_slots(), never
        # a hardcoded tag. This is a REAL, STRUCTURALLY-VALIDATED record
        # format (exhaustive DP, zero-leftover coverage on every tile
        # tested), but what any given categorical slot's VALUE means in
        # the real world remains an open question -- shown as a raw
        # candidate, not a named property.
        self.seg_zone2_caches = {layer: {} for layer in ALL_LAYERS}
        # Per-tile `mp0` "zone 3a" speed-limit-shaped record cache (later
        # session, EXPERIMENTAL): {layer: {tile_id: dict or None}}, a
        # `mcr.zone3a_speed_distribution()` result per tile (built on
        # `mcr.decode_mp0_zone3a()`, itself chained right after
        # `decode_mp0_zone2()`'s own "end"). ONLY ever populated for
        # layer == "mp0". This is the SAME candidate speed-limit field
        # found on the Vladimir Bashev ground-truth tile (4 exact values
        # -- 30/40/50/80 km/h); generalized here to any tile, tested on
        # 5 more real tiles (4 found a real run, 1 found none -- not
        # every tile necessarily has this sub-structure). NOT ground-
        # truth-confirmed on any tile including the original.
        self.seg_zone3a_caches = {layer: {} for layer in ALL_LAYERS}
        # Per-tile PRONUNCIATION-GUIDE cache (later session): {layer:
        # {tile_id: [dict, ...]}}, `mcr.extract_pronunciations()`'s own
        # output per tile. ONLY ever populated for layer == "mp0". Real,
        # confirmed TTS phonetic-transcription data (cross-referenced
        # against `eeu.abc`'s own language table -- see
        # `research/abc_reader.py`'s `(flag_a, flag_b)` UPDATE) -- not
        # a guess, unlike most of this session's other `mp0` finds.
        # TILE-LEVEL, not attributed to the specific picked point.
        self.pronunciation_caches = {layer: {} for layer in ALL_LAYERS}
        self.covered_bbox = None    # (lon_min, lon_max, lat_min, lat_max)
        self.covered_layers = None  # list of layers covered_bbox's tiles were pooled from
        self.active_tile_ids = {}   # {layer: [tile_id, ...]} currently pooled for drawing

        self._rd_index = None       # road_naming.RdSpatialIndex, current area
        self._rd_index_bbox = None  # bbox that index was built for (padded)

        # Nearby-streets lookup (eeu.iof/.il, see nearby_streets_for_point()
        # and _ensure_iof_anchor_index()) -- all lazily built on first use,
        # not at load() time, since not every session needs it.
        self._iof_records = None            # numpy structured array, whole eeu.iof
        self._iof_anchor_rd_indices = None  # eeu.rd/eeu.iof indices of real anchors
        self._iof_anchor_lon = None         # anchor longitudes (rd_cache-aligned)
        self._iof_anchor_lat = None         # anchor latitudes
        self._il_data = None                # whole eeu.il file bytes, read once

        # Route-code shield lookup (real route numbers like A1/E79/B32,
        # see _ensure_route_code_index()/nearest_route_code()) -- lazily
        # built on first use, same reasoning as the iof anchor index above.
        self._route_code_lon = None   # numpy float array, one real eeu.rd coordinate per route-code record
        self._route_code_lat = None
        self._route_code_name = None  # parallel list[str], index-aligned with the 2 arrays above

        # Address-entry keyboard feature (README §10 "v11 -> v12") -- loaded
        # lazily (see load_address_entry_data()) on first use of the "NAV"
        # bezel button, not at "Open Map ISO" time, since decompressing the
        # full 245MB eeuz.rt body is real extra work not everyone needs.
        self.address_data_ready = False
        self.rt_body = None              # decompressed eeuz.rt body (data[94:])
        self.countries = []              # list[ctr_reader.CountryRecord]
        self.country_name_index = None   # city_reader.PrefixNameIndex over country names
        self.city_name_index = None      # city_reader.PrefixNameIndex over eeu.cty place names

        # Country -> City -> Street scoping (README §10 "v13 -> v14"): the
        # explicit user correction that real nav UX cascades ("select a
        # country then you select a city only from that country then you
        # select an address only from that city") -- see
        # city_reader.build_country_tag_map()'s own docstring for the full
        # eeu.cty bytes[57:59] "country_tag" crack this relies on.
        self.country_tag_map = None       # {country_tag: ctr_reader.CountryRecord}
        self.tag_by_country_index = {}    # {CountryRecord.index: country_tag} (reverse)
        self._city_index_by_tag = {}      # {country_tag: PrefixNameIndex}, built lazily
        self._street_index_by_city = {}   # {CityRecord.index: PrefixNameIndex}, lazily

        # Global, exhaustive street-name index (README §10 "v14 -> v15") --
        # replaces the `.rt`-trie fallback street_name_index_for_city() used
        # to hand off to when a City doesn't resolve. Built lazily (see the
        # street_name_index_global property below) on first actual access,
        # NOT as part of load_address_entry_data(): the common case (a real
        # city already selected) never needs it at all, so paying its
        # one-time cost (~8.8M eeu.rd records deduplicated, see
        # road_naming.RdCache.distinct_names()) up front on every "NAV"
        # screen open would be pure waste for that common case.
        self._street_name_index_global = None

        # Confirmed-highway road names (eeu.rd's cracked `roadInfo` bit 0,
        # see wiki eeu-rd-Road-Routing-Graph.md) -- built lazily on first
        # _redraw() that needs it, same policy as street_name_index_global
        # above (a single numpy.unique() pass over all 8.8M records).
        self._highway_names = None

    # ------------------------------------------------------------- loading

    def available_layers(self):
        """The list of tile layers currently ELIGIBLE to be queried/
        rendered -- always FAST_LAYERS (mg4/mg3/mg2/mg1, eagerly geo-indexed
        on "Open Map ISO"), plus HEAVY_LAYER ("mp0") once its background
        geo-index build has finished (see load_heavy_layer()/mp0_ready).
        **As of "v16 -> v17"**, this (intersected with `allowed_layers`,
        the checked boxes) is now DIRECTLY the set ensure_area_loaded()
        pools -- there is no more scale-dependent `layers_for_scale()`
        subset picked out of it first (that was the "v5 -> v6" model; see
        ensure_area_loaded()'s own docstring for the full history). Used by
        both ensure_area_loaded() and App._maybe_reload_viewport() (the
        latter to detect mp0 becoming newly eligible, still unchanged)."""
        layers = list(FAST_LAYERS)
        if self.mp0_ready:
            layers.append(HEAVY_LAYER)
        return layers

    def _build_layer_geo_index(self, layer):
        gi = mcr.build_geo_index_cached(self.layer_paths[layer], self.geo_index_cache_dir)
        self.geo_indexes[layer] = gi
        ids = list(gi.keys())
        self._geo_arrays[layer] = (
            np.array(ids, dtype=np.int64),
            np.array([gi[t][0] for t in ids], dtype=np.float64),
            np.array([gi[t][1] for t in ids], dtype=np.float64),
        )

    def _build_layer_bbox_index(self, layer):
        """README §8 item 3 "true tile bounding boxes" -- builds this
        layer's real per-tile bbox index for tile_ids_in_bbox()'s fast
        overlap test below.

        **As of the k-d tree edge-scale resolution** (wiki MAP_COMPRESSED-
        Container-Format.md -- the earlier "proven hard wall" conclusion
        turned out to be a 4-byte reader offset bug, found via eeu.mod's
        own schema, not a real limit), this tries mcr.
        build_kdtree_bbox_index() FIRST: a single O(kd_cnt) structural
        traversal of the file's own real k-d tree, no tile decompression
        at all (~0.2s on `mg4`, FULL coverage -- 6,110/6,110 tiles vs.
        content-scanning's 5,935/6,110 -- and MORE accurate, since these
        are the tree's actual stored partition boundaries, not a content
        proxy; see build_kdtree_bbox_index()'s own docstring for the
        validation numbers). Falls back to the original content-decode
        approach (mcr.build_bbox_index_cached(), median neighbor-tile gap
        8-24m at full-layer scale) when the k-d tree can't be parsed for
        this layer (e.g. `eeuz.fea`, which doesn't use this table format
        at all) or comes back empty."""
        bi = mcr.build_kdtree_bbox_index_cached(self.layer_paths[layer], self.geo_index_cache_dir)
        if not bi:
            bi = mcr.build_bbox_index_cached(self.layer_paths[layer], self.geo_index_cache_dir)
        self.bbox_indexes[layer] = bi
        ids = list(bi.keys())
        self._bbox_arrays[layer] = (
            np.array(ids, dtype=np.int64),
            np.array([bi[t][0] for t in ids], dtype=np.float64),
            np.array([bi[t][1] for t in ids], dtype=np.float64),
            np.array([bi[t][2] for t in ids], dtype=np.float64),
            np.array([bi[t][3] for t in ids], dtype=np.float64),
        )

    def _build_layer_native_hints(self, layer):
        """README §8 item 1 "Continental's own geo-index prefix region" --
        builds this layer's native geo-index hints (mcr.
        scan_native_geo_hints(), README §8 item 1's later update):
        real per-tile coordinate values read DIRECTLY from the pre-table
        region with NO tile decompression at all, ~20-100x faster than
        _build_layer_geo_index()/_build_layer_bbox_index() (measured
        0.15-1.46s for the 4 FAST_LAYERS combined on the reference disc,
        vs tens of seconds for the geo-index alone). Cheap enough to run
        SYNCHRONOUSLY inside load() for FAST_LAYERS (unlike the bbox
        index, deliberately NOT deferred to its own background task) --
        see load()'s own call site. **Honestly scoped, per that
        function's own docstring**: each hint is ONE bound (lon_max or
        lat_max -- the axis tag resolves WHICH one, see scan_native_
        geo_hints()'s own later update, but still not a full bbox),
        validated at only ~45% exact-match coverage against real tile
        bboxes, and not individually guaranteed for any single tile.
        **NOT currently used as a live viewport filter** -- tile_ids_
        in_bbox() tried wiring this in as a 3rd union test TWICE now
        (once axis-ambiguous, once axis-precise after scan_native_
        geo_hints()'s own axis-tag update) and measured a real 4.5x-12.5x
        pooled-tile-count inflation BOTH times -- see that function's own
        docstring for the full story (a single-axis hint structurally
        can't constrain the orthogonal axis, so fixing the axis ambiguity
        alone was never going to fix the inflation). Kept here, split
        into separate lon-tagged/lat-tagged arrays, purely so this real,
        validated per-tile data is available for a future, genuinely
        different use (e.g. combined with a second, independent signal)
        without needing to re-scan -- not dead weight, but also not
        wired into any live filtering path today.

        Details: wiki Map Viewer Tool."""
        hints = mcr.scan_native_geo_hints_cached(self.layer_paths[layer], self.geo_index_cache_dir)
        self.native_hints[layer] = hints
        lon_ids = [t for t, (x, axis) in hints.items() if axis == "lon"]
        lat_ids = [t for t, (x, axis) in hints.items() if axis == "lat"]
        self._hint_arrays[layer] = (
            np.array(lon_ids, dtype=np.int64),
            np.array([hints[t][0] for t in lon_ids], dtype=np.float64),
            np.array(lat_ids, dtype=np.int64),
            np.array([hints[t][0] for t in lat_ids], dtype=np.float64),
        )

    def load(self, progress=None):
        """Resolve every FAST_LAYERS tile layer's byte extent directly
        inside the ISO (NO extraction to a temp file -- see
        rns510_iso.IsoFileRef/open_file_ref() and map_compressed_reader's
        `_open()`, README §10/§4 "direct-from-ISO reading"), build each
        fast layer's geo-index, extract eeu.cty (still a real extraction
        -- see below), and load the road-name (eeu.rd/eeu.il, via
        rns510_core.MapProject) and city (eeu.cty) in-memory caches.
        Deliberately does NOT touch HEAVY_LAYER ("mp0") -- see
        load_heavy_layer(), meant to be run afterwards in its own
        background task so "Open Map ISO" itself stays fast.

        Only the MAP_COMPRESSED tile layers (mg1-mg4, mp0) go through
        IsoFileRef: they're read exclusively via map_compressed_reader.py,
        whose readers were verified byte-identical whether given a plain
        path or an IsoFileRef (see the module's own validation). eeu.cty
        (CtyCache) and eeu.rd/.il/.iof (MapProject/RdCache) are read by
        OTHER modules that open their own path directly and were not
        part of this change -- they still get extracted. Only files
        confirmed to be a SINGLE contiguous extent on this disc can use
        IsoFileRef at all (see get_file_extent()); every layer here is."""
        if progress:
            progress("Opening ISO...")
        iso = riso.open_tolerant(self.iso_path)
        try:
            for layer in FAST_LAYERS:
                iso_layer_path = LAYER_ISO_PATHS[layer]
                if progress:
                    progress("Locating %s in the ISO..." % iso_layer_path)
                self.layer_paths[layer] = riso.open_file_ref(iso, iso_layer_path, self.iso_path)

            if progress:
                progress("Locating %s in the ISO..." % CTY_ISO_PATH)
            self.cty_path = riso.open_file_ref(iso, CTY_ISO_PATH, self.iso_path)

            if progress:
                progress("Locating %s in the ISO..." % SI_ISO_PATH)
            self.si_path = riso.open_file_ref(iso, SI_ISO_PATH, self.iso_path)
            try:
                self.abc_path = riso.open_file_ref(iso, ABC_ISO_PATH, self.iso_path)
            except Exception:
                self.abc_path = None  # sign texts then show their first variant
            try:
                self.fea_path = riso.open_file_ref(iso, FEA_ISO_PATH, self.iso_path)
            except Exception:
                self.fea_path = None  # no background map
            try:
                self.tmc_path = riso.open_file_ref(iso, TMC_ISO_PATH, self.iso_path)
            except Exception:
                self.tmc_path = None  # no TMC locations in the panel
        finally:
            iso.close()

        for layer in FAST_LAYERS:
            if progress:
                progress("Locating tiles in %s..." % layer)
            self.directories[layer] = mcr.read_directory_cached(self.layer_paths[layer], self.geo_index_cache_dir)
            if progress:
                progress("Building geo-index for %d %s tiles..." % (
                    self.directories[layer]["num_tiles"], layer))
            self._build_layer_geo_index(layer)
            if progress:
                progress("%s geo-index ready: %d/%d tiles resolved." % (
                    layer, len(self.geo_indexes[layer]), self.directories[layer]["num_tiles"]))
            self._build_layer_native_hints(layer)
            if progress:
                progress("%s native geo-hints: %d/%d tiles." % (
                    layer, len(self.native_hints[layer]), self.directories[layer]["num_tiles"]))

        if progress:
            progress("Loading road name-search index (eeu.rd / eeu.il)...")
        self.search_project = core.MapProject(
            self.iso_path, workdir=os.path.join(self.workdir, "search"), read_only=True)
        self.search_project.load(progress=progress)

        if progress:
            progress("Building in-memory road-coordinate cache (eeu.rd)...")
        self.rd_cache = rdn.RdCache(self.search_project.rd_path)

        if progress:
            progress("Building in-memory city cache (eeu.cty)...")
        self.cty_cache = cty.CtyCache(self.cty_path)
        if progress:
            progress("City cache ready: %d records." % self.cty_cache.record_count)

        if progress:
            progress("Loading road-segment classification table (eeu.si)...")
        self.si_records = sir.read_si(self.si_path)
        if progress:
            progress("Segment classification ready: %d records." % len(self.si_records))

        # Built here, during the background load, rather than lazily on the
        # first redraw that needs a route shield -- that redraw runs on the
        # UI thread and would otherwise freeze for the whole build.
        if progress:
            progress("Indexing route numbers (eeu.rd)...")
        self._ensure_route_code_index()

    def load_heavy_layer(self, progress=None):
        """Geo-index HEAVY_LAYER ("mp0") -- the slow part (README §3.6/§10:
        build_geo_index() alone measured 34-55s on the reference disc's
        2.14GB/194,705-tile mp0). No longer an EXTRACTION step (see
        load()'s own docstring, "direct-from-ISO reading") -- resolving
        mp0's byte extent is near-instant regardless of its 2.14GB size,
        since it's just one pycdlib directory-record lookup, not a copy;
        `_build_layer_geo_index()`'s own tile-by-tile decompression is
        genuinely the slow part, unchanged by this. Meant to be run in
        its OWN BackgroundTask, kicked off right after load() returns
        (see App.on_open_iso/_start_heavy_layer_load), so it finishes in
        parallel with the user's first search/pan/zoom instead of blocking
        "Open Map ISO". Sets mp0_ready=True on success; until then,
        available_layers() simply omits "mp0" from the pool -- once it
        flips True, mp0's tiles are folded ADDITIVELY into the same view
        on the next reload (see App._maybe_reload_viewport). ALSO builds
        mp0's own bbox index (README §8 item 3) and native geo-hints
        (README §8 item 1) as tail steps, AFTER mp0_ready is already True
        -- see tile_ids_in_bbox()'s docstring for how the bbox index
        arrives transparently once ready, and for why the native hints
        are no longer consumed by that method at all (a real regression,
        found and reverted in a later session: briefly making mp0_ready
        wait on the hint scan instead of geo_index was tried and also
        reverted, for the same reason -- see this method's own inline
        comment at the `mp0_ready = True` line for the full history)."""
        self.mp0_building = True
        try:
            layer = HEAVY_LAYER
            iso = riso.open_tolerant(self.iso_path)
            try:
                iso_layer_path = LAYER_ISO_PATHS[layer]
                if progress:
                    progress("Locating %s (street-level detail) in the ISO..." % iso_layer_path)
                self.layer_paths[layer] = riso.open_file_ref(iso, iso_layer_path, self.iso_path)
            finally:
                iso.close()

            if progress:
                progress("Locating tiles in %s..." % layer)
            self.directories[layer] = mcr.read_directory_cached(self.layer_paths[layer], self.geo_index_cache_dir)
            if progress:
                progress(
                    "Building geo-index for %d street-level tiles "
                    "(this can take up to a minute)..." % self.directories[layer]["num_tiles"])
            self._build_layer_geo_index(layer)
            if progress:
                progress("Street-level geo-index ready: %d/%d tiles resolved." % (
                    len(self.geo_indexes[layer]), self.directories[layer]["num_tiles"]))
            # mp0_ready flips True HERE, deliberately BEFORE the bbox index
            # build below -- mp0 must stay exactly as fast to become usable ...
            # (Details: wiki Map Viewer Tool.)
            self.mp0_ready = True
            # scan_native_geo_hints() itself is unchanged and still built
            # here -- a real, validated capability (research/
            # map_compressed_reader.py, README §8 item 1) worth having
            # available in self.native_hints for possible future use, even
            # though tile_ids_in_bbox() no longer consumes it. Cheap
            # (~4.35s on the full file) and no longer gates anything.
            if progress:
                progress(
                    "Scanning native geo-hints for %d street-level tiles..." %
                    self.directories[layer]["num_tiles"])
            self._build_layer_native_hints(layer)
            if progress:
                progress("Street-level native geo-hints: %d/%d tiles." % (
                    len(self.native_hints[layer]), self.directories[layer]["num_tiles"]))
            if progress:
                progress(
                    "Building street-level bbox index (this can take several "
                    "minutes -- mp0 is already usable in the meantime)...")
            self._build_layer_bbox_index(layer)
            if progress:
                progress("Street-level bbox index ready: %d/%d tiles." % (
                    len(self.bbox_indexes[layer]), self.directories[layer]["num_tiles"]))
            return True
        finally:
            self.mp0_building = False

    def load_bbox_indexes(self, progress=None):
        """Build FAST_LAYERS' bbox indexes (README §8 item 3, "true tile
        bounding boxes") -- mp0's own is built separately, as a tail step
        of load_heavy_layer() (see its docstring for why). Meant to run
        in its OWN BackgroundTask, kicked off right after `load()`
        returns (see App.on_open_iso/_start_bbox_index_load), same
        deferred pattern as load_heavy_layer()/load_poi_data() so it
        never blocks "Open Map ISO" -- measured at roughly the same cost
        as FAST_LAYERS' own geo-index build (a few seconds to tens of
        seconds combined, `mg1` being the largest). `tile_ids_in_bbox()`
        picks up each layer's bbox index automatically the moment this
        populates `self.bbox_indexes[layer]` -- no readiness flag to
        check, unlike mp0_ready/poi_ready (a missing/incomplete bbox
        index just means that layer's viewport query falls back to the
        original anchor-only test, never an error)."""
        for layer in FAST_LAYERS:
            if progress:
                progress("Building %s bbox index..." % layer)
            self._build_layer_bbox_index(layer)
            if progress:
                progress("%s bbox index ready: %d/%d tiles." % (
                    layer, len(self.bbox_indexes[layer]), self.directories[layer]["num_tiles"]))
        return True

    def load_poi_data(self, progress=None):
        """Locate `EDB/POI/POI.DB3` (~1.1GB) inside the ISO and decode
        all 4,733,183 real POIs at once via `poi_db_reader.
        load_poi_cache()` (README §10 "v19 -> v20") -- the real, cracked
        `Coordinate` field (research/poi_db_reader.py's Morton/Z-order
        decode) makes this possible for the first time. Also loads every
        real category icon (README §10 "v20 -> v21", `poi_db_reader.
        load_poi_icons()` -- real, standard PNG images, `ImageSet_ID=1` =
        the plain 2D set) -- cheap (61 small PNGs) compared to the POI
        decode itself, so no separate progress step. No longer an
        EXTRACTION step (README §4 "direct-from-ISO reading", a later
        session): `self.poi_path` is an `IsoFileRef`, and
        `poi_db_reader._connect()` reads its ~1.1GB byte range directly
        out of the ISO and loads it via `sqlite3.Connection.
        deserialize()` (stdlib, no intermediate file) -- see that
        function's own docstring for the real memory-residency trade-off
        this involves. Meant to run in its OWN BackgroundTask, same
        deferred pattern as load_heavy_layer() above: kicked off right
        after `load()` returns so it finishes in parallel with the
        user's first search/pan/zoom rather than blocking "Open Map
        ISO". Sets `poi_ready=True` on success; until then,
        `pois_for_bbox()` simply returns an empty list."""
        self.poi_building = True
        try:
            iso = riso.open_tolerant(self.iso_path)
            try:
                if progress:
                    progress("Locating %s (real POI database, ~1.1GB) in the ISO..." % POI_ISO_PATH)
                self.poi_path = riso.open_file_ref(iso, POI_ISO_PATH, self.iso_path)
            finally:
                iso.close()

            if progress:
                progress("Decoding 4.7 million real POI coordinates...")
            self.poi_cache = poidb.load_poi_cache(self.poi_path)
            self.poi_icons = poidb.load_poi_icons(self.poi_path)
            if progress:
                progress("POI data ready: %d real points of interest." % len(self.poi_cache["poi_id"]))
            self.poi_ready = True
            return True
        finally:
            self.poi_building = False

    def pois_for_bbox(self, lon_min, lon_max, lat_min, lat_max, max_span_m):
        """Real POIs (README §10 "v19 -> v20") within the given bbox AND
        whose own partition is visible at the current viewport's real-
        world span (`max_span_m`, meters -- see App._span_m_for_scale()):
        a POI only shows once `max_span_m` has zoomed in past its own
        partition's `MapZoomLevel` (e.g. `"airport"`'s 5,000,000 makes
        airports visible from very far out; `"downtown area"`'s 50,000
        only shows up close) -- the disc's OWN real, designed visibility
        hierarchy (`poi_db_reader.load_poi_partitions()`), not a guessed
        cutoff. Returns [] if no POI data is loaded yet (poi_ready is
        False) -- never raises for that case, so a caller can call this
        unconditionally every redraw.

        Returns a list of dicts: {"poi_id", "lon", "lat", "name",
        "partition_id", "category_name"}."""
        if not self.poi_ready or self.poi_cache is None:
            return []
        c = self.poi_cache
        mask = (
            (c["lon"] >= lon_min) & (c["lon"] <= lon_max) &
            (c["lat"] >= lat_min) & (c["lat"] <= lat_max) &
            (c["zoom_level_m"] >= max_span_m)
        )
        idxs = np.nonzero(mask)[0]
        partitions = c["partitions"]
        out = []
        for i in idxs:
            i = int(i)
            pid = int(c["partition_id"][i])
            meta = partitions.get(pid)
            out.append({
                "poi_id": int(c["poi_id"][i]),
                "lon": float(c["lon"][i]),
                "lat": float(c["lat"][i]),
                "name": c["name"][i],
                "partition_id": pid,
                "category_name": meta["category_name"] if meta else None,
            })
        return out

    def load_sirius_data(self, path, progress=None):
        """Load a `SIRIUS.DB3` file the user picked directly off disk
        (`App.on_load_sirius()`) -- a real, standalone SQLite file (a
        factory SWL/firmware disc's own `SIRIUS/SIRIUS.DB3`, see
        `research/swl_5238_reader.py`), completely independent of whatever
        map ISO is or isn't currently open. Reuses `poi_db_reader.
        load_poi_cache()` UNCHANGED -- no Sirius-specific reader code was
        needed, its `Poi_BaseAttributes`/`PoiPartition_BaseAttributes`/
        `Category_BaseAttributes` schema matches POI.DB3's own closely
        enough that the exact same SQL just works. Meant to run in its own
        BackgroundTask, same deferred pattern as load_poi_data()."""
        self.sirius_building = True
        try:
            self.sirius_path = path
            if progress:
                progress("Decoding Sirius TravelLink POIs...")
            self.sirius_cache = poidb.load_poi_cache(path)
            self.sirius_icons = poidb.load_poi_icons(path)
            if progress:
                progress("Sirius POI data ready: %d real points of interest." % len(self.sirius_cache["poi_id"]))
            self.sirius_ready = True
            return True
        finally:
            self.sirius_building = False

    def sirius_pois_for_bbox(self, lon_min, lon_max, lat_min, lat_max, max_span_m):
        """Same shape/semantics as `pois_for_bbox()` above, over
        `sirius_cache` instead of `poi_cache` -- returns [] until
        `load_sirius_data()` has actually run. Each dict also carries
        `"source": "sirius"`, purely informational (existing consumers of
        `pois_for_bbox()`'s own dict shape, e.g. click-to-identify, don't
        need to change to handle it)."""
        if not self.sirius_ready or self.sirius_cache is None:
            return []
        c = self.sirius_cache
        mask = (
            (c["lon"] >= lon_min) & (c["lon"] <= lon_max) &
            (c["lat"] >= lat_min) & (c["lat"] <= lat_max) &
            (c["zoom_level_m"] >= max_span_m)
        )
        idxs = np.nonzero(mask)[0]
        partitions = c["partitions"]
        out = []
        for i in idxs:
            i = int(i)
            pid = int(c["partition_id"][i])
            meta = partitions.get(pid)
            out.append({
                "poi_id": int(c["poi_id"][i]),
                "lon": float(c["lon"][i]),
                "lat": float(c["lat"][i]),
                "name": c["name"][i],
                "partition_id": pid,
                "category_name": meta["category_name"] if meta else None,
                "source": "sirius",
            })
        return out

    # --------------------------------------------------------------- search

    def search_address(self, query, limit=40):
        """Road + city search only, no POIs -- backs the "Address" search
        box (App.on_search_address(), user-requested: 2 separate search
        boxes instead of 1 unified one). Same underlying road/city search
        calls as search_combined() below, just without the POI part.
        Returns (hits: list[SearchHit], road_total: int, city_total: int)."""
        hits = []
        road_total = city_total = 0
        if self.search_project is not None:
            road_results, road_total = self.search_project.search(query, limit=limit)
            for r in road_results:
                hits.append(SearchHit("road", r.name, r.lon, r.lat, r))
        if self.cty_cache is not None:
            city_results, city_total = self.cty_cache.search(query, limit=limit)
            for c in city_results:
                hits.append(SearchHit("city", c.name, c.repr_point[0], c.repr_point[1], c))
        return hits, road_total, city_total

    def search_all_pois(self, query, limit=40):
        """Regular POI + Sirius POI search only, no roads/cities -- backs
        the "POI" search box (App.on_search_poi()). Sirius hits are
        tagged `SearchHit("sirius", ...)`, not `"poi"` -- distinct enough
        for label() to show "[Sirius]" instead of "[POI]", but otherwise
        handled identically (same category_name suffix, same jump
        behavior -- SearchHit.jump_span_deg()'s default branch covers
        both). Returns (hits: list[SearchHit], poi_total: int,
        sirius_total: int) -- sirius_total is always 0 if no Sirius
        database has been loaded (MapData.sirius_ready)."""
        hits = []
        poi_total = sirius_total = 0
        if self.poi_ready and self.poi_cache is not None:
            poi_results, poi_total = poidb.search_pois(self.poi_cache, query, limit=limit)
            for p in poi_results:
                hits.append(SearchHit("poi", p["name"], p["lon"], p["lat"], p))
        if self.sirius_ready and self.sirius_cache is not None:
            sirius_results, sirius_total = poidb.search_pois(self.sirius_cache, query, limit=limit)
            for p in sirius_results:
                hits.append(SearchHit("sirius", p["name"], p["lon"], p["lat"], p))
        return hits, poi_total, sirius_total

    def search_combined(self, query, limit=40):
        """Unified road+city+POI search (README §10 "v22 -> v23" added
        POIs). Returns (hits: list[SearchHit], road_total: int,
        city_total: int, poi_total: int)."""
        hits = []
        road_total = city_total = poi_total = 0
        if self.search_project is not None:
            road_results, road_total = self.search_project.search(query, limit=limit)
            for r in road_results:
                hits.append(SearchHit("road", r.name, r.lon, r.lat, r))
        if self.cty_cache is not None:
            city_results, city_total = self.cty_cache.search(query, limit=limit)
            for c in city_results:
                hits.append(SearchHit("city", c.name, c.repr_point[0], c.repr_point[1], c))
        if self.poi_ready and self.poi_cache is not None:
            poi_results, poi_total = poidb.search_pois(self.poi_cache, query, limit=limit)
            for p in poi_results:
                hits.append(SearchHit("poi", p["name"], p["lon"], p["lat"], p))
        return hits, road_total, city_total, poi_total

    # ------------------------------------------------------------- tiles

    def tile_ids_in_bbox(self, layer, lon_min, lon_max, lat_min, lat_max):
        """tile_ids in the given layer that could plausibly have content
        visible in the given viewport bbox -- the UNION of two tests,
        each vectorized with numpy over this layer's whole index:

        Details: wiki Map Viewer Tool."""
        result_ids = set()

        geo_arrays = self._geo_arrays.get(layer)
        if geo_arrays:
            tile_ids, lons, lats = geo_arrays
            if len(tile_ids):
                mask = (
                    (lons >= lon_min) & (lons <= lon_max) &
                    (lats >= lat_min) & (lats <= lat_max)
                )
                result_ids.update(int(t) for t in tile_ids[mask])

        bbox_arrays = self._bbox_arrays.get(layer)
        if bbox_arrays:
            tile_ids, t_lon_min, t_lon_max, t_lat_min, t_lat_max = bbox_arrays
            if len(tile_ids):
                mask = (
                    (t_lon_max >= lon_min) & (t_lon_min <= lon_max) &
                    (t_lat_max >= lat_min) & (t_lat_min <= lat_max)
                )
                result_ids.update(int(t) for t in tile_ids[mask])

        return list(result_ids)

    def active_tile_bboxes(self):
        """"Show tile boundaries" feature (later session, prompted by
        the real cross-tile adjacency gap found this session -- see
        `research/map_compressed_reader.py`'s `decode_topology()`
        docstring, "CONCRETE CROSS-TILE EXAMPLE" -- this makes it easy
        to SEE candidate cross-tile dead-ends directly on the map,
        rather than only after a right-click report). No known real
        per-tile grid bounding box is stored on-disc for these layers
        (checked: `decode_tile_header()`'s own 12-word header has no
        such field) -- so this computes each tile's bbox PRAGMATICALLY,
        from the min/max (lon, lat) of its own already-decoded points
        (`self.tile_caches`), same data already used for rendering, no
        extra disk I/O or re-decoding. Only covers `self.active_
        tile_ids` (the tiles the last `ensure_area_loaded()` call
        pooled) -- purely a display aid, not a claim about the real
        on-disc tile grid's own exact geometry.

        Returns {(layer, tile_id): (lon_min, lon_max, lat_min, lat_max)},
        omitting any tile with fewer than 2 total points (no meaningful
        box) or that failed to decode. Never raises."""
        boxes = {}
        for layer, tile_ids in (self.active_tile_ids or {}).items():
            cache = self.tile_caches.get(layer, {})
            for tid in tile_ids:
                tile = cache.get(tid)
                if not tile or len(tile.xy) < 2:
                    continue
                lo = tile.xy.min(axis=0).tolist()
                hi = tile.xy.max(axis=0).tolist()
                boxes[(layer, tid)] = (lo[0], hi[0], lo[1], hi[1])
        return boxes

    def _road_name_lookup(self, road_id):
        """`name_lookup` callback for `mcr.build_tile_features_from_parcel()`
        -- resolves a segment's real address-list `road_id` directly into
        its real `eeu.rd` name and `highway` bit, via the SAME whole-file
        `self.rd_cache` the old nearest-coordinate road-naming path already
        keeps resident (see `road_naming.RdCache`). `road_id` IS the literal
        `eeu.rd` record index (parcel_reader's own §7) -- no spatial lookup,
        no tolerance, no ambiguity: this is why the new parcel model can
        name a segment exactly instead of guessing from geometry."""
        if self.rd_cache is None or not (0 <= road_id < self.rd_cache.record_count):
            return None, False
        off = road_id * rdn.RD_RECORD_SIZE
        name_bytes = self.rd_cache.body[off + rdn.RD_NAME_OFFSET:off + rdn.RD_NAME_OFFSET + rdn.RD_NAME_SIZE]
        name = name_bytes.split(b"\x00", 1)[0].decode("latin-1") or None
        is_highway = bool(self.rd_cache.highway[road_id])
        return name, is_highway

    def _names_for_road_ids(self, road_ids):
        """_road_name_lookup() over an int64 array of road ids (-1 = none),
        one lookup per distinct id: (object array of names, bool array of
        highway bits), aligned with `road_ids`."""
        uniq, inv = np.unique(road_ids, return_inverse=True)
        lut_names = np.full(len(uniq), None, dtype=object)
        lut_hw = np.zeros(len(uniq), dtype=bool)
        for k, rid in enumerate(uniq.tolist()):
            if rid >= 0:
                lut_names[k], lut_hw[k] = self._road_name_lookup(rid)
        return lut_names[inv.ravel()], lut_hw[inv.ravel()]

    def si_arrays(self):
        """eeu.si's rank/divided/paved as numpy arrays (index = a segment's
        seginfo index), built once from `si_records`; None until load()
        has read eeu.si."""
        recs = self.si_records
        if recs is None:
            return None
        cached = self._si_arrays
        if cached is None or cached[0] is not recs:
            rank = np.fromiter((r.rank for r in recs), dtype=np.int64, count=len(recs))
            divided = np.fromiter((bool(r.divided) for r in recs), dtype=bool, count=len(recs))
            paved = np.fromiter((bool(r.paved) for r in recs), dtype=bool, count=len(recs))
            # Direction of travel allowed (eeu.si drivables): drivable_upper
            # = left node -> right node, driveable_lower = right -> left
            # (from the turn-ban check, see the wiki's turn-restriction page).
            l2r = np.fromiter((bool(r.drivable_upper) for r in recs), dtype=bool, count=len(recs))
            r2l = np.fromiter((bool(r.driveable_lower) for r in recs), dtype=bool, count=len(recs))
            klass = np.fromiter((r.klass for r in recs), dtype=np.int64, count=len(recs))
            cached = self._si_arrays = (recs, rank, divided, paved, l2r, r2l, klass)
        return cached[1:4]

    def si_class_array(self):
        """eeu.si `class` (sir.ROAD_CLASSES) by seginfo index, or None until
        eeu.si is loaded (see si_arrays())."""
        if self.si_arrays() is None:
            return None
        return self._si_arrays[6]

    def language_table(self):
        """{language index: (code, is_phonetic)} from eeu.abc, or {} if it
        is not available. Read once."""
        if self._language_table is None:
            table = {}
            if self.abc_path is not None:
                try:
                    import abc_reader
                    table = abc_reader.language_table(self.abc_path)
                except Exception:
                    table = {}
            self._language_table = table
        return self._language_table

    def _fea_file(self):
        """The opened feature_reader.FeaFile, or None if eeuz.fea is
        unavailable (opened on first use)."""
        if self.fea_path is None:
            return None
        if self._fea is None:
            try:
                self._fea = fear.FeaFile(self.fea_path)
            except Exception:
                self.fea_path = None
                return None
        return self._fea

    def _tmc_file(self):
        """The opened tmc_reader.TmcFile, or None if eeu.tmc is unavailable."""
        if self.tmc_path is None:
            return None
        if self._tmc is None:
            try:
                self._tmc = tmcr.TmcFile(self.tmc_path)
            except Exception:
                self.tmc_path = None
                return None
        return self._tmc

    def tmc_locations_at(self, tile_id, seg):
        """[(table code, location number, "p"/"n")] of the TMC locations
        whose segment chains start at eeuz.mp0 segment (tile_id, seg);
        [] if eeu.tmc is unavailable. The file (25 MB) and its index are
        loaded on first use (~0.5 s)."""
        tmc = self._tmc_file()
        return tmc.locations_at(tile_id, seg) if tmc is not None else []

    def tmc_locations_covering(self, tile_id, seg):
        """(locations, walked): the TMC locations whose segment chains pass
        through eeuz.mp0 segment (tile_id, seg), found by walking every
        chain that starts in that tile or a touching one
        (tmc_reader.RoadGraph, ~0.2-0.9 s cold). Falls back to chain
        starts only (walked False) until mp0's directory and tile boxes
        are loaded."""
        with self._tmc_lock:
            return self._tmc_locations_covering(tile_id, seg)

    def _tmc_locations_covering(self, tile_id, seg):
        tmc = self._tmc_file()
        if tmc is None:
            return [], False
        graph = self._mp0_graph()
        if graph is None:
            return tmc.locations_at(tile_id, seg), False
        try:
            return tmc.locations_covering(tile_id, seg, graph, graph.tiles_near(tile_id)), True
        except Exception:
            return tmc.locations_at(tile_id, seg), False

    def tmc_location_polylines(self, code, number, directions="pn"):
        """Walked road polylines ([(lon, lat), ...] per mp0 segment) of TMC
        location `number` in table `code` (e.g. "801", 3209), for the given
        directions; [] if unknown or the road graph isn't loaded yet."""
        with self._tmc_lock:
            tmc = self._tmc_file()
            graph = self._mp0_graph()
            if tmc is None or graph is None:
                return []
            ti = next((i for i, t in enumerate(tmc.tables) if t.code == code.upper()), None)
            if ti is None:
                return []
            t = tmc.tables[ti]
            index = number - t.start_location
            if not 0 <= index < t.no_of_locations:
                return []
            loc = tmc.location(ti, index)
            lines = []
            for d in directions:
                rec = loc[d]
                if rec is None:
                    continue
                for path, _ in graph.location_paths(rec):
                    for tile, seg in path:
                        pts = graph.segment_polyline(tile, seg)
                        if len(pts) >= 2:
                            lines.append(pts)
            return lines

    def country_iso3(self, index):
        """ISO alpha-3 code of eeu.ctr country `index` (road-number label
        styles are per country); eeu.ctr is read on first use. "???" if
        unknown."""
        if not self.countries and self.iso_path:
            try:
                iso = riso.open_tolerant(self.iso_path)
                try:
                    ctr_path = riso.open_file_ref(iso, CTR_ISO_PATH, self.iso_path)
                finally:
                    iso.close()
                self.countries = ctrr.load_countries(ctr_path)
            except Exception:
                return "???"
        if 0 <= index < len(self.countries):
            return self.countries[index].iso3 or "???"
        return "???"

    def _mp0_graph(self):
        """Shared tmc_reader.RoadGraph over eeuz.mp0 (node tables of decoded
        tiles, cached), or None until mp0's directory and tile boxes are
        loaded. Used for TMC chain walking and junction names."""
        if self._tmc_graph is None:
            bboxes = self.bbox_indexes.get(HEAVY_LAYER)
            directory = self.directories.get(HEAVY_LAYER)
            path = self.layer_paths.get(HEAVY_LAYER)
            if not bboxes or not directory or path is None:
                return None
            entries = directory["entries"]

            def load(t):
                offset, _, complen = entries[t]
                with mcr._open(path) as f:
                    f.seek(offset)
                    return zlib.decompress(f.read(complen))

            self._tmc_graph = tmcr.RoadGraph(load, bboxes)
        return self._tmc_graph

    def junction_roads(self, tile_id, seg):
        """{"left": [names], "right": [names], "length_m": float}: the eeu.il
        road names at the junction node of each end of mp0 segment
        (tile_id, seg), and the segment's stored length (feet on disc) (eeu.il
        entries are tied to junctions by vnodeID = tile << 12 | node). None
        until mp0's tile boxes and the road-name search data are loaded.
        Runs on a worker thread (App._append_junction_row())."""
        with self._tmc_lock:
            graph = self._mp0_graph()
            if graph is None or self.search_project is None:
                return None
            if self._intersection_list() is None:
                return None
            out = {"length_m": graph.segment(tile_id, seg)["length"] / pr.FEET_PER_METRE}
            for side, node in graph.segment_end_nodes(tile_id, seg).items():
                names = []
                if node is not None:
                    for _, _, name in self._il.entries_at(*node):
                        if name and name not in names:
                            names.append(name)
                out[side] = names
            return out

    def junction_roads_at(self, ends):
        """{"left": [names], "right": [names]} for a segment of any layer,
        from its two end coordinates: each is looked up as an mp0 node
        (exact coordinate) and named from eeu.il. None until mp0's tile
        boxes and the road-name search data are loaded."""
        with self._tmc_lock:
            graph = self._mp0_graph()
            if graph is None or self._intersection_list() is None:
                return None
            out = {}
            for side, (lon, lat) in zip(("left", "right"), ends):
                names = []
                node = graph.node_at(lon, lat)
                if node is not None:
                    for _, _, name in self._il.entries_at(*node):
                        if name and name not in names:
                            names.append(name)
                out[side] = names
            return out

    def fea_areas_at(self, lon, lat):
        """Descriptions ("park BORISOVA GRADINA", "built-up area SOFIA", ...)
        of the eeuz.fea areas under a point, topmost first; the plain land
        layer is left out."""
        fea = self._fea_file()
        if fea is None:
            return []
        try:
            feats = fea.areas_at(lon, lat)
        except (ValueError, zlib.error):
            return []
        feats = [f for f in feats if f.type not in AREA_SKIP]
        feats.sort(key=lambda f: (f.style >= AREA_ON_ISLAND_STYLE,
                                  AREA_ORDER.get(f.type, AREA_OTHER_ORDER)), reverse=True)
        out = []
        for f in feats:
            kind = fear.FEATURE_TYPES.get(f.type, "area type %d" % f.type)
            text = "%s %s" % (kind, f.names[0][1]) if f.names else kind
            if text not in out:
                out.append(text)
        return out

    def fea_scale_choice(self, scale_denominator):
        """(layer, scale index) of the eeuz.fea scale nearest a map scale
        1:n; a layer's `scales` x 100 are 1:n denominators (layer 0's 50..500
        = 1:5,000..1:50,000, matching DBAL's map_scale_table_eurometric)."""
        fea = self._fea_file()
        if fea is None:
            return None
        best = None
        for li, L in enumerate(fea.layers):
            for i, sc in enumerate(L.scales):
                d = abs(math.log(sc * 100.0) - math.log(max(scale_denominator, 1.0)))
                if best is None or d < best[0]:
                    best = (d, li, i)
        return best[1], best[2]

    def fea_features(self, lon0, lat0, lon1, lat1, max_cells=FEA_MAX_CELLS, scale_denominator=None):
        """Background-map features (feature_reader.Feature) for a degree
        bbox, from the finest eeuz.fea layer that covers it in at most
        `max_cells` parcels; [] if eeuz.fea is unavailable. Parcels are
        cached (LRU, FEA_PARCEL_CACHE)."""
        fea = self._fea_file()
        if fea is None:
            return []
        bit = None
        if scale_denominator:
            # The head unit's own rule: the layer serving this scale, and
            # only features whose scaleFlag has this scale's bit.
            li, i = self.fea_scale_choice(scale_denominator)
            bit = 1 << i
        else:
            li = fea.layer_for_bbox(lon0, lat0, lon1, lat1, max_cells)
        r = fea.cell_range(li, lon0, lat0, lon1, lat1)
        if r is None:
            return []
        cache = self._fea_cache
        out = []
        for iy in range(r[1], r[3] + 1):
            for ix in range(r[0], r[2] + 1):
                key = (li, ix, iy)
                feats = cache.pop(key, None)
                if feats is None:
                    try:
                        feats = fea.parcel_features(li, ix, iy)
                    except (ValueError, zlib.error):
                        feats = []
                cache[key] = feats
                out.extend(feats if bit is None else [f for f in feats if f.scale_flags & bit])
        while len(cache) > FEA_PARCEL_CACHE:
            cache.pop(next(iter(cache)))
        return out

    def si_drivable_arrays(self):
        """(left->right, right->left) drivable bool arrays by seginfo index,
        or None until eeu.si is loaded (see si_arrays())."""
        if self.si_arrays() is None:
            return None
        return self._si_arrays[4:6]

    def decode_tile(self, layer, tile_id, want_adjacency=False, want_seg_predict=False):
        """Decompress one tile and decode it with the REAL segment/node
        parcel model (a later session -- `mcr.build_tile_arrays_from_
        parcel()`, see the wiki's Parcel Core Sections and
        MAP_COMPRESSED Container Format pages for the full writeup of why
        this replaces `decode_features()`'s own polyline model). Returns a
        TileSegments: the tile's segments as arrays, read one at a time
        as dict-like Segment views. Each
        "feature" is now one real road SEGMENT (left node +
        shape points + right node), not an arbitrarily-chained run of
        coordinate-block points -- real connectivity (which segments
        touch which node) and real naming (`eeu.rd` via each segment's
        own address-list `road_id`, no coordinate matching) come directly
        out of the parse, with no search/confidence/shift involved.

        Details: wiki Map Viewer Tool."""
        offset, declen, complen = self.directories[layer]["entries"][tile_id]
        with mcr._open(self.layer_paths[layer]) as f:
            f.seek(offset)
            raw = zlib.decompress(f.read(complen))

        # Stored as arrays (TileSegments), not one dict per segment: at a
        # wide view an area load pools hundreds of thousands of segments,
        # and building a dict + a list of point tuples for each one was
        # most of the load time.
        try:
            arrays, node_degree, node_coord = mcr.build_tile_arrays_from_parcel(raw)
            unresolved = False
        except Exception:
            arrays, node_degree, node_coord = None, {}, {}
            unresolved = True
        names = highway = None
        if arrays is not None and len(arrays["road_id"]):
            names, highway = self._names_for_road_ids(arrays["road_id"])
        kept = TileSegments(layer, tile_id, offset, declen, unresolved, arrays, names, highway)

        self.topo_caches[layer][tile_id] = {"node_degree": node_degree, "unresolved": unresolved}
        self._node_coord_caches[layer][tile_id] = node_coord

        if want_seg_predict and layer == "mg4":
            old_features = mcr.decode_features(raw, declen, trim_oscillation=self.trim_oscillation)
            geo_index = self.geo_indexes.get(layer)
            anchor = geo_index.get(tile_id) if geo_index else None
            keep_idx = _feature_keep_indices(old_features, anchor)
            self._predecode_caches[layer][tile_id] = (raw, declen, old_features, keep_idx)
            kept_old = [old_features[i] for i in keep_idx]
            self.seg_predict_caches[layer][tile_id] = [
                _predict_seg_divided(raw, declen, feat, old_features) for feat in kept_old
            ]
        return kept

    # get_tile_adjacency() (the old lazy "fill in topo_caches for a tile
    # decoded before connected-roads mode needed it" fallback) is REMOVED
    # -- decode_tile() now computes real connectivity unconditionally, as
    # part of parsing, so topo_caches is always populated for any tile
    # that's in tile_caches at all; there is no "gap" left to lazily fill.

    def get_tile_seg_prediction(self, layer, tile_id):
        """Lazily compute + cache `_predict_seg_divided()` for one `mg4`
        tile's KEPT features -- the exact same fallback pattern as
        `get_tile_adjacency()` above (reuses `_predecode_caches` when
        available, re-reads from disk only as a defensive last resort),
        for a tile that was already decoded before the (experimental)
        "Show predicted divided" checkbox was turned on. A no-op (returns
        an empty list without touching the cache) for any layer other
        than `mg4` -- see `MapData.seg_predict_caches`'s own comment in
        `__init__` for why. Only ever called from inside
        `ensure_area_loaded()`, i.e. inside a background `BackgroundTask`
        thread, never on the Tk main thread during a redraw."""
        if layer != "mg4":
            return []
        cache = self.seg_predict_caches[layer]
        if tile_id in cache:
            return cache[tile_id]
        try:
            pre = self._predecode_caches[layer].get(tile_id)
            if pre is not None:
                raw, declen, features, keep_idx = pre
            else:
                offset, declen, complen = self.directories[layer]["entries"][tile_id]
                with mcr._open(self.layer_paths[layer]) as f:
                    f.seek(offset)
                    raw = zlib.decompress(f.read(complen))
                features = mcr.decode_features(raw, declen, trim_oscillation=self.trim_oscillation)
                geo_index = self.geo_indexes.get(layer)
                anchor = geo_index.get(tile_id) if geo_index else None
                keep_idx = _feature_keep_indices(features, anchor)
                self._predecode_caches[layer][tile_id] = (raw, declen, features, keep_idx)
            kept = [features[i] for i in keep_idx]
            result = [_predict_seg_divided(raw, declen, feat, features) for feat in kept]
        except Exception:
            n_kept = len(self.tile_caches[layer].get(tile_id, ()))
            result = [{"n8": 0, "zero_rate": None, "prediction": "unknown"} for _ in range(n_kept)]
        cache[tile_id] = result
        return result

    def get_tile_district_names(self, layer, tile_id):
        """Lazily compute + cache `mcr.extract_district_names()` for one
        `mp0` tile's raw decompressed bytes -- same fallback pattern as
        `get_tile_adjacency()`/`get_tile_seg_prediction()` (reuses
        `_predecode_caches` when available, re-reads from disk as a
        defensive last resort). A no-op (returns `[]` without touching
        the cache) for any layer other than `mp0` -- see
        `MapData.district_name_caches`'s own comment in `__init__`."""
        if layer != "mp0":
            return []
        cache = self.district_name_caches[layer]
        if tile_id in cache:
            return cache[tile_id]
        try:
            pre = self._predecode_caches[layer].get(tile_id)
            if pre is not None:
                raw, declen, features, keep_idx = pre
            else:
                offset, declen, complen = self.directories[layer]["entries"][tile_id]
                with mcr._open(self.layer_paths[layer]) as f:
                    f.seek(offset)
                    raw = zlib.decompress(f.read(complen))
            result = mcr.extract_district_names(raw)
        except Exception:
            result = []
        cache[tile_id] = result
        return result

    def get_tile_pronunciations(self, layer, tile_id):
        """Lazily compute + cache `mcr.extract_pronunciations()` for one
        `mp0` tile's raw decompressed bytes -- same fallback pattern as
        `get_tile_district_names()`. A no-op (returns `[]` without
        touching the cache) for any layer other than `mp0` -- see
        `MapData.pronunciation_caches`'s own comment in `__init__`."""
        if layer != "mp0":
            return []
        cache = self.pronunciation_caches[layer]
        if tile_id in cache:
            return cache[tile_id]
        try:
            pre = self._predecode_caches[layer].get(tile_id)
            if pre is not None:
                raw, declen, features, keep_idx = pre
            else:
                offset, declen, complen = self.directories[layer]["entries"][tile_id]
                with mcr._open(self.layer_paths[layer]) as f:
                    f.seek(offset)
                    raw = zlib.decompress(f.read(complen))
            result = mcr.extract_pronunciations(raw)
        except Exception:
            result = []
        cache[tile_id] = result
        return result

    def get_tile_seg_zone2_summary(self, layer, tile_id):
        """Lazily compute + cache a summary of `mcr.decode_mp0_zone2()`
        for one `mp0` tile's FIRST feature (feature index 0 only -- this
        session's own testing only ever used feature 0; a tile's other
        features are not attempted). Same fallback pattern as
        `get_tile_district_names()`. A no-op (returns `None` without
        touching the cache) for any layer other than `mp0` -- see
        `MapData.seg_zone2_caches`'s own comment in `__init__`. Returns
        `None` if no features, no locatable topology table for feature 0
        (a pre-existing, unrelated `decode_topology()` limitation), or no
        plausible zone-2 record run was found -- never raises. Otherwise
        returns `{"n_records": int, "top_slots": [dict, ...]}` (see
        `mcr.zone2_categorical_slots()`'s own docstring for each dict's
        fields)."""
        if layer != "mp0":
            return None
        cache = self.seg_zone2_caches[layer]
        if tile_id in cache:
            return cache[tile_id]
        result = None
        try:
            pre = self._predecode_caches[layer].get(tile_id)
            if pre is not None:
                raw, declen, features, keep_idx = pre
            else:
                offset, declen, complen = self.directories[layer]["entries"][tile_id]
                with mcr._open(self.layer_paths[layer]) as f:
                    f.seek(offset)
                    raw = zlib.decompress(f.read(complen))
                declen = len(raw)
                features = mcr.decode_features(raw, declen, trim_oscillation=self.trim_oscillation)
            if features:
                tail = mcr.seg_tail_region(raw, declen, features[0], features)
                zone2 = mcr.decode_mp0_zone2(tail)
                if zone2["records"]:
                    slots = mcr.zone2_categorical_slots(zone2["records"])
                    result = {"n_records": len(zone2["records"]), "top_slots": slots}
        except Exception:
            result = None
        cache[tile_id] = result
        return result

    def get_tile_seg_zone3a_summary(self, layer, tile_id):
        """Lazily compute + cache a summary of `mcr.decode_mp0_zone3a()`
        (chained right after `decode_mp0_zone2()`'s own `"end"`) for one
        `mp0` tile's FIRST feature. Same fallback pattern as
        `get_tile_seg_zone2_summary()`. A no-op (returns `None` without
        touching the cache) for any layer other than `mp0` -- see
        `MapData.seg_zone3a_caches`'s own comment in `__init__`. Returns
        `None` if no features, no locatable topology table, no plausible
        zone-2 run (needed first, to know where zone 3 starts), or no
        plausible zone-3a run -- never raises (not every tile
        necessarily has this sub-structure). Otherwise returns
        `{"n_records": int, "speed_distribution": {value: count, ...}}`
        (see `mcr.zone3a_speed_distribution()`'s own docstring -- values
        are raw bytes, NOT yet ground-truth-confirmed as km/h on any
        tile)."""
        if layer != "mp0":
            return None
        cache = self.seg_zone3a_caches[layer]
        if tile_id in cache:
            return cache[tile_id]
        result = None
        try:
            pre = self._predecode_caches[layer].get(tile_id)
            if pre is not None:
                raw, declen, features, keep_idx = pre
            else:
                offset, declen, complen = self.directories[layer]["entries"][tile_id]
                with mcr._open(self.layer_paths[layer]) as f:
                    f.seek(offset)
                    raw = zlib.decompress(f.read(complen))
                declen = len(raw)
                features = mcr.decode_features(raw, declen, trim_oscillation=self.trim_oscillation)
            if features:
                tail = mcr.seg_tail_region(raw, declen, features[0], features)
                zone2 = mcr.decode_mp0_zone2(tail)
                if zone2["end"] is not None:
                    zone3a = mcr.decode_mp0_zone3a(tail, zone2["end"])
                    if zone3a["records"]:
                        dist = mcr.zone3a_speed_distribution(zone3a["records"])
                        result = {"n_records": len(zone3a["records"]), "speed_distribution": dist}
        except Exception:
            result = None
        cache[tile_id] = result
        return result

    def set_trim_oscillation(self, value):
        """Toggle the oscillation-garbage filter (README S10 "v10 -> v11").
        KEPT as a `MapData`-level API after the UI checkbox that used to
        call this was REMOVED (later session, user request -- see
        `trim_oscillation`'s own comment in `__init__`) -- still used
        programmatically (e.g. by `test_map_viewer.py` to exercise both
        decode behaviors against the real ISO). A no-op if `value`
        already matches the current setting.

        Does NOT change what decode_tile() returns: decode_tile() now uses
        the real parcel/segment model, which never reads this flag. The
        flag only affects the OLD decode_features() polyline model, still
        run by decode_tile()'s mg4 `want_seg_predict` path and a few
        standalone research readers. All tile caches are still cleared on
        a change, so that one path never serves results decoded under the
        old setting."""
        value = bool(value)
        if value == self.trim_oscillation:
            return
        self.trim_oscillation = value
        self.tile_caches = {layer: {} for layer in ALL_LAYERS}
        self.topo_caches = {layer: {} for layer in ALL_LAYERS}
        self._node_coord_caches = {layer: {} for layer in ALL_LAYERS}
        self._predecode_caches = {layer: {} for layer in ALL_LAYERS}
        self.name_caches = {layer: {} for layer in ALL_LAYERS}
        self._named_features_cache_key = None
        self._named_features_cache_result = []
        self.seg_predict_caches = {layer: {} for layer in ALL_LAYERS}

    # --------------------------------------------------------- road names

    def rd_index_for_bbox(self, lon_min, lon_max, lat_min, lat_max, margin_deg=RD_INDEX_MARGIN_DEG):
        """Return a road_naming.RdSpatialIndex covering at least the given
        bbox, rebuilding from the in-memory RdCache only if the currently
        cached index (if any) doesn't already cover it -- see this class's
        docstring for the caching-granularity rationale."""
        if self._rd_index is not None and self._rd_index_bbox is not None:
            if bbox_contains(self._rd_index_bbox, (lon_min, lon_max, lat_min, lat_max)):
                return self._rd_index
        ebox = (lon_min - margin_deg, lon_max + margin_deg, lat_min - margin_deg, lat_max + margin_deg)
        self._rd_index = self.rd_cache.index_for_bbox(*ebox)
        self._rd_index_bbox = ebox
        return self._rd_index

    # ------------------------------------------------- nearby streets (eeu.iof)

    def _ensure_iof_anchor_index(self):
        """Lazily build the small in-memory index of eeu.iof "anchor"
        records (research/iof_reader.py -- an anchor's `offset` field is
        an absolute byte offset into eeu.il, its 15-bit `count` the number
        of consecutive eeu.il entries to read from there, together one road's
        own "nearby street names" list; only ~0.36% of eeu.rd's 8.8M
        records are anchors). Cheap and one-time: `read_iof_records()`
        vectorizes the whole 52.8MB eeu.iof file with numpy (a few hundred
        ms), `anchor_indices()` filters it down to ~31,318 positions, and
        each anchor's own (lon, lat) is read straight out of `rd_cache`'s
        already-resident eeu.rd coordinate arrays (index-aligned 1:1 with
        eeu.iof by construction, README S3.3/S3.1) -- no extra file I/O
        beyond the one eeu.iof read. No-op if already built."""
        if self._iof_records is not None:
            return
        self._iof_records = iofr.read_iof_records(self.search_project.iof_path)
        self._iof_anchor_rd_indices = iofr.anchor_indices(self._iof_records)
        self._iof_anchor_lon = self.rd_cache.lon[self._iof_anchor_rd_indices]
        self._iof_anchor_lat = self.rd_cache.lat[self._iof_anchor_rd_indices]

    def _intersection_list(self):
        """il_reader.IntersectionList over eeu.il (loaded once), or None."""
        if self._il is None and self.search_project is not None:
            self._il = ilr.IntersectionList(self.search_project.il_path)
        return self._il

    def _il_entry_owners(self):
        """{eeu.il entry index: [anchor eeu.rd index, ...]}: which anchor
        roads' crossing lists (eeu.iof offset/count runs) contain each
        entry. Built once."""
        if self._il_owners is None:
            self._ensure_iof_anchor_index()
            il = self._intersection_list()
            recs = self._iof_records
            owners = {}
            counts = iofr.record_count(recs[self._iof_anchor_rd_indices])
            starts = np.searchsorted(il.offsets, recs["offset"][self._iof_anchor_rd_indices])
            for rd_index, j, n in zip(self._iof_anchor_rd_indices.tolist(), starts.tolist(), counts.tolist()):
                for e in range(j, min(j + n, len(il))):
                    owners.setdefault(e, []).append(rd_index)
            self._il_owners = owners
        return self._il_owners

    def _rd_name(self, rd_index):
        off = rd_index * 67 + 24
        return self.rd_cache.body[off:off + 43].split(b"\x00", 1)[0].decode("latin-1", errors="replace")

    def intersections_for(self, country_name, city_name, street_name):
        """Streets crossing `street_name` in the given city, from the disc's
        intersection data: [{"name", "lon", "lat", "junctions"}] sorted by
        name, or None if the data is unavailable.

        Crossings come from eeu.iof anchor lists (an anchor road's run of
        eeu.il entries = its cross streets, each with the mp0 junction
        where they meet): the street's own lists if it is an anchor, plus,
        for every eeu.il entry carrying the street's name, the anchor road
        whose list holds it and any other names at that junction. Street
        names match with or without the type prefix eeu.il stores
        ("TSAR BORIS III" = "BULEVARD TSAR BORIS III"). A junction is placed
        at its mp0 node when the road graph is loaded, else at the crossing
        road's eeu.rd point."""
        if self.rd_cache is None or self.search_project is None or not street_name.strip():
            return None
        street = street_name.strip().upper()
        il = self._intersection_list()
        self._ensure_iof_anchor_index()
        country_rec = self.resolve_country(country_name) if country_name else None
        city_rec = self.resolve_city_record(city_name, country_rec=country_rec) if city_name else None
        if city_rec is not None:
            x0, y0, x1, y1 = city_rec.bbox
            pad = 0.05
            box = (x0 - pad, x1 + pad, y0 - pad, y1 + pad)
        else:
            box = None

        def in_box(lon, lat):
            return box is None or (box[0] <= lon <= box[1] and box[2] <= lat <= box[3])

        def same_street(name):
            name = name.upper()
            return name == street or name.endswith(" " + street)

        found = {}   # crossing name -> {vnode: entry road}

        def add(name, vnode, road):
            if name and not same_street(name):
                found.setdefault(name, {}).setdefault(int(vnode), int(road))

        recs = self._iof_records
        lon_a, lat_a = self._iof_anchor_lon, self._iof_anchor_lat
        for k, rd_index in enumerate(self._iof_anchor_rd_indices.tolist()):
            if not in_box(lon_a[k], lat_a[k]) or not same_street(self._rd_name(rd_index)):
                continue
            off = int(recs["offset"][rd_index])
            n = int(recs["count_and_type"][rd_index]) & 0x7FFF
            j = int(np.searchsorted(il.offsets, off))
            for e in range(j, min(j + n, len(il))):
                add(il.name(e), il.vnode[e], il.road[e])

        owners = self._il_entry_owners()
        for e in self._il_entries_for_street(street):
            road = int(il.road[e])
            if not in_box(self.rd_cache.lon[road], self.rd_cache.lat[road]):
                continue
            v = int(il.vnode[e])
            for other_e, other_road, other_name in il.entries_at(v >> 12, v & 4095):
                add(other_name, v, other_road)
            for anchor_rd in owners.get(e, ()):
                add(self._rd_name(anchor_rd), v, anchor_rd)

        # The same road can arrive under its eeu.rd name ("NIKOLA PETKOV")
        # and its prefixed eeu.il name ("BULEVARD NIKOLA PETKOV"): merge the
        # bare name into the prefixed one.
        for name in sorted(found, key=len):
            longer = [n for n in found if n != name and n.endswith(" " + name)]
            if len(longer) == 1:
                for v, r in found.pop(name).items():
                    found[longer[0]].setdefault(v, r)

        graph = self._mp0_graph()
        out = []
        for name, junctions in found.items():
            vnode, road = next(iter(junctions.items()))
            pos = None
            if graph is not None:
                try:
                    pos = graph.node_position(vnode >> 12, vnode & 4095)
                except Exception:
                    pos = None
            if pos is None:
                pos = (float(self.rd_cache.lon[road]), float(self.rd_cache.lat[road]))
            out.append({"name": name, "lon": pos[0], "lat": pos[1], "junctions": len(junctions)})
        # Named streets first, bare route numbers ("6", "82") after them.
        out.sort(key=lambda r: (r["name"][:1].isdigit(), r["name"]))
        return out

    def _il_entries_for_street(self, street):
        """eeu.il entry indices whose name is `street` with or without a
        type prefix (the name ends in `street`, starting at the name start
        or after a space): one regex pass over the raw file."""
        il = self._intersection_list()
        data, offsets = il.data, il.offsets
        out = []
        pat = re.compile(re.escape(street.encode("latin-1", errors="replace")) + b"\x00")
        for m in pat.finditer(data):
            start = m.start()
            e = int(np.searchsorted(offsets, start, side="right")) - 1
            if e < 0:
                continue
            name_start = int(offsets[e]) + ilr.ENTRY_FIXED
            if start == name_start or (start > name_start and data[start - 1:start] == b" "):
                out.append(e)
        return out

    def nearby_streets_for_point(self, lon, lat, max_radius_deg=0.03):
        """"Nearby street names" for whatever real eeu.iof anchor is
        closest to (lon, lat), within `max_radius_deg` (default ~3.3km at
        this dataset's latitudes) -- the map-viewer-facing use of this
        session's eeu.iof/eeu.il crack (research/iof_reader.py). Anchors
        are sparse (~0.36% of roads), so this deliberately looks for the
        NEAREST one rather than requiring an exact hit on the clicked
        road itself -- "what streets are named near here" is the useful
        question for a map viewer, not "is this exact point an anchor".

        Returns None if no data is loaded yet, or no anchor exists within
        `max_radius_deg`. Otherwise a dict: {"anchor_name": str, "anchor_
        lon"/"anchor_lat": float, "distance_m": float, "names": [str,
        ...]} -- `names` is the de-duplicated, order-preserved list of
        real road names from the anchor's own eeu.il entries (the anchor
        road's own name is excluded, matching this session's own finding
        that an anchor's name is essentially never inside its own list --
        research/iof_reader.py's module docstring)."""
        if self.rd_cache is None or self.search_project is None:
            return None
        self._ensure_iof_anchor_index()
        if len(self._iof_anchor_rd_indices) == 0:
            return None
        cos_lat = math.cos(math.radians(lat)) or 1e-9
        dx = (self._iof_anchor_lon - lon) * cos_lat
        dy = self._iof_anchor_lat - lat
        d2 = dx * dx + dy * dy
        best_pos = int(np.argmin(d2))
        if d2[best_pos] > max_radius_deg * max_radius_deg:
            return None
        rd_index = int(self._iof_anchor_rd_indices[best_pos])
        anchor_lon = float(self._iof_anchor_lon[best_pos])
        anchor_lat = float(self._iof_anchor_lat[best_pos])
        distance_m = math.sqrt(float(d2[best_pos])) * rdn.METERS_PER_DEG_LAT

        rec = self._iof_records[rd_index]
        offset, count = int(rec["offset"]), int(rec["count_and_type"]) & 0x7FFF
        if offset == 0 or count == 0:
            return None  # defensive -- should not happen for a real anchor

        if self._il_data is None:
            with mcr._open(self.search_project.il_path) as f:
                self._il_data = f.read()
        entries = iofr.nearby_street_entries(self._il_data, offset, count)
        if not entries:
            return None

        # Anchor's own name: read directly from the already-resident
        # eeu.rd body via rd_cache (avoids importing iof_reader's own
        # rd_record() helper, which expects a separately-opened file).
        name_off = rd_index * 67 + 24
        anchor_name_bytes = self.rd_cache.body[name_off:name_off + 43].split(b"\x00", 1)[0]
        anchor_name = anchor_name_bytes.decode("latin-1", errors="replace") or None

        seen = set()
        names = []
        for _, name_bytes in entries:
            name = name_bytes.decode("latin-1", errors="replace")
            if not name or name == anchor_name or name in seen:
                continue
            seen.add(name)
            names.append(name)

        return {
            "anchor_name": anchor_name,
            "anchor_lon": anchor_lon,
            "anchor_lat": anchor_lat,
            "distance_m": distance_m,
            "names": names,
        }

    def _ensure_route_code_index(self):
        """Lazily build an in-memory index of real route-code names (A1,
        E79, B32, ...) for drawing route-shield labels on motorway-tier
        roads (App._redraw_process_chunk()'s own "Motorway tier" comment)
        -- a later session's crack, NOT via eeuz.fea (whose own absolute-
        position problem is a likely dead end, see the wiki's eeuz.fea
        page): `eeu.rd` already carries a SEPARATE record, at or very
        near a real highway's own coordinates, whose name is JUST the
        bare route code -- e.g. a real "LYULIN" record (A6's own
        descriptive name) sits ~2m from a sibling "A6" record. Validated:
        89.75% of all real eeu.rd `highway=True` records already have a
        route-code-shaped name themselves (research/iof_reader.py's
        `is_route_like_name()`, already built for the eeu.iof anchor-
        enrichment finding -- no new regex needed here); a nearest-such-
        record lookup (nearest_route_code() below) resolves within 1km
        for 98.0% of a random highway-point sample, Bulgaria-wide.

        One-time cost, kept small: `_route_like_mask()` (a numpy version
        of `is_route_like_name()`'s regex) checks every `highway=True`
        record at once, and names are decoded only when a shield actually
        needs one (see `_LazyRdNames`). Name bytes are read straight from
        rd_cache's already-resident `body` (same reshape `road_naming.
        RdCache.highway_names()` already uses). No-op if already built."""
        if self._route_code_name is not None:
            return
        self._route_code_lon = np.array([], dtype=np.float64)
        self._route_code_lat = np.array([], dtype=np.float64)
        self._route_code_name = []
        if self.rd_cache is None:
            return
        rc = self.rd_cache
        n = rc.record_count
        arr = np.frombuffer(rc.body, dtype=np.uint8, count=n * rdn.RD_RECORD_SIZE).reshape(n, rdn.RD_RECORD_SIZE)
        idxs = np.nonzero(rc.highway)[0]
        name_cols = arr[idxs, rdn.RD_NAME_OFFSET:rdn.RD_NAME_OFFSET + rdn.RD_NAME_SIZE]
        keep = _route_like_mask(name_cols)
        rd_idx = idxs[keep]
        self._route_code_lon = np.asarray(rc.lon[rd_idx], dtype=np.float64)
        self._route_code_lat = np.asarray(rc.lat[rd_idx], dtype=np.float64)
        self._route_code_name = _LazyRdNames(rc.body, rd_idx)

    def nearest_route_code(self, lon, lat, max_radius_deg=0.009):
        """Nearest real route-code name (A1/E79/B32/...) to (lon, lat),
        within `max_radius_deg` (~1km at this dataset's latitudes, this
        session's own validated 98%-hit-rate radius -- see _ensure_
        route_code_index()'s own docstring), or None. Same vectorized
        nearest-neighbor pattern nearby_streets_for_point() already uses
        for its own eeu.iof anchor lookup."""
        self._ensure_route_code_index()
        if len(self._route_code_name) == 0:
            return None
        cos_lat = math.cos(math.radians(lat)) or 1e-9
        dx = (self._route_code_lon - lon) * cos_lat
        dy = self._route_code_lat - lat
        d2 = dx * dx + dy * dy
        best_pos = int(np.argmin(d2))
        if d2[best_pos] > max_radius_deg * max_radius_deg:
            return None
        return self._route_code_name[best_pos]

    def route_codes_in_bbox(self, lon_min, lon_max, lat_min, lat_max):
        """Route-code records (see _ensure_route_code_index()) whose own
        coordinate falls within the given bbox -- a cheap, ONE-TIME
        vectorized boolean-mask filter over the full ~520K-record index,
        letting a caller do repeated nearest-neighbor lookups against
        this much smaller filtered subset instead.

        **Why this exists (a real, user-reported perf bug)**: `nearest_
        route_code()` above re-scans the FULL index on every call --
        fine for a one-off query, but App._redraw_finish() needs one
        lookup per visible motorway-tier segment, and a dense/wide
        viewport can have thousands of those. Measured directly: 100
        calls to `nearest_route_code()` took 5.4s (~54ms each) on the
        real ~520K-record index -- an earlier fix that merely capped the
        CALL COUNT to 100 was still nowhere near fast enough and froze
        the UI ("Not Responding") for several real seconds, since
        `_redraw_finish()` runs synchronously on the main thread.
        Pre-filtering to the current viewport first (this method),
        THEN doing nearest-neighbor against just that subset per
        midpoint, is the actual fix: the expensive full-array scan
        happens ONCE per redraw, not once per segment.

        Returns `(lons, lats, names)` -- `lons`/`lats` are numpy float
        arrays, `names` a parallel list[str], all index-aligned. Empty
        (not None) if nothing falls in the bbox or no data is loaded."""
        self._ensure_route_code_index()
        if len(self._route_code_name) == 0:
            return np.array([], dtype=np.float64), np.array([], dtype=np.float64), []
        mask = (
            (self._route_code_lon >= lon_min) & (self._route_code_lon <= lon_max) &
            (self._route_code_lat >= lat_min) & (self._route_code_lat <= lat_max)
        )
        idxs = np.nonzero(mask)[0]
        lons = self._route_code_lon[idxs]
        lats = self._route_code_lat[idxs]
        names = [self._route_code_name[i] for i in idxs]
        return lons, lats, names

    # ----------------------------------------------------- area / viewport

    def ensure_area_loaded(self, lon_min, lon_max, lat_min, lat_max, scale,
                            pad_frac=AREA_PAD_FRAC, name_tol_m=75, progress=None,
                            allowed_layers=None, want_adjacency=False,
                            want_seg_predict=False):
        """The single entry point for both the initial "jump to X" load and
        every pan/zoom-triggered reload: decode any tiles covering a padded
        version of the given bbox that aren't already cached (in that
        layer's own tile_caches entry), pool all pooled layers' decoded
        features together, rebuild/reuse the road-name index for that area,
        and name every pooled feature.

        Details: wiki Map Viewer Tool."""
        # README §10 "v16 -> v17": no more layers_for_scale(scale, ...) gate
        # here -- the pooled set is purely `available_layers()` (what's
        # actually geo-indexed/ready) restricted by `allowed_layers` (the
        # checked boxes), independent of `scale`. `ALL_LAYERS`'s own
        # coarsest-to-finest order is used so the returned `layers` list
        # stays in a stable, predictable order for callers/tests.
        available = set(self.available_layers())
        if allowed_layers is None:
            layers = [l for l in ALL_LAYERS if l in available]
        else:
            allowed_layers = set(allowed_layers)
            layers = [l for l in ALL_LAYERS if l in available and l in allowed_layers]
        ebox = pad_bbox(lon_min, lon_max, lat_min, lat_max, pad_frac)

        if progress:
            progress("Finding tiles covering the visible area...")

        per_layer_tile_ids = {}
        any_tiles_with_features = False
        new_count = 0
        for layer in layers:
            tile_ids = self.tile_ids_in_bbox(layer, *ebox)
            per_layer_tile_ids[layer] = tile_ids
            cache = self.tile_caches[layer]

            for tid in tile_ids:
                if tid not in cache:
                    try:
                        cache[tid] = self.decode_tile(
                            layer, tid, want_adjacency=want_adjacency,
                            want_seg_predict=want_seg_predict)
                    except Exception:
                        cache[tid] = []
                    new_count += 1
                else:
                    # No `want_adjacency`-gated fallback needed here any
                    # more -- decode_tile() (above, on first decode)
                    # always populates topo_caches unconditionally now,
                    # so an already-cached tid can never have a gap there.
                    if want_seg_predict and layer == "mg4" and tid not in self.seg_predict_caches[layer]:
                        # Same lazy-fallback pattern as want_adjacency above,
                        # for a tile decoded before the (experimental) "Show
                        # predicted divided" checkbox was turned on.
                        try:
                            self.get_tile_seg_prediction(layer, tid)
                        except Exception:
                            pass
                if cache.get(tid):
                    any_tiles_with_features = True

        self.covered_bbox = ebox
        self.covered_layers = layers
        self.active_tile_ids = per_layer_tile_ids

        # Name matching: a later session's real parcel model (decode_tile(),
        # see its own docstring) already names almost every feature
        # directly and exactly, via its own segment's real `eeu.rd`
        # `road_id` -- no spatial matching, no tolerance, no ambiguity.
        # (Details: wiki Map Viewer Tool.)
        tile_set = frozenset((layer, tid) for layer in layers for tid in per_layer_tile_ids[layer])
        cache_key = (name_tol_m, tile_set)
        if cache_key == self._named_features_cache_key:
            named = self._named_features_cache_result
        else:
            # No per-segment copies: the pooled list is a FeatureList view
            # over the cached tiles themselves (see TileSegments).
            tiles = []
            for layer in layers:
                cache = self.tile_caches[layer]
                for tid in per_layer_tile_ids[layer]:
                    tile = cache.get(tid)
                    if tile:
                        tiles.append(tile)
            named = FeatureList(tiles)

            to_match = [t for t in named.tiles if t.unresolved or t.layer != "mp0"]
            if to_match:
                if progress:
                    progress("Matching decoded features against real road names...")
                highway_names = self.highway_names
                # Every uncached tile is matched in ONE vectorized batch
                # (road_naming.match_point_ids(): repeated junction points
                # are looked up once), then split back per tile.
                fresh = {}
                misses = [t for t in to_match
                          if (t.tile_id, name_tol_m) not in self.name_caches[t.layer]]
                if misses:
                    rd_index = self.rd_index_for_bbox(*ebox)
                    all_ids, names = rdn.match_point_ids(
                        np.concatenate([t.xy for t in misses]), rd_index, tol_m=name_tol_m)
                    hw_of_name = (np.array([nm in highway_names for nm in names] + [False], bool)
                                  if highway_names else None)
                    off = 0
                    for t in misses:
                        ids = all_ids[off:off + len(t.xy)]
                        off += len(t.xy)
                        ranges_list = rdn.runs_from_ids(ids, t.starts, names)
                        self.name_caches[t.layer][(t.tile_id, name_tol_m)] = ranges_list
                        first_hw = None
                        if hw_of_name is not None and len(t.starts) > 1 and len(ids):
                            st = t.starts
                            nonempty = st[1:] > st[:-1]
                            first_ids = np.where(nonempty, ids[np.minimum(st[:-1], len(ids) - 1)], -1)
                            first_hw = hw_of_name[first_ids] & nonempty
                        fresh[id(t)] = first_hw
                for tile in to_match:
                    ranges_list = self.name_caches[tile.layer][(tile.tile_id, name_tol_m)]
                    naming = tile.naming
                    if naming is not None and naming[0] is ranges_list and naming[2] is highway_names:
                        continue
                    # `is_highway` from the tile's own road_id lookup is
                    # never available on these layers (see above) -- fall
                    # back to the OLD name-based proxy (real eeu.rd
                    # `highway` bit, just reached via name match instead of
                    # an exact road_id) so highway coloring still works.
                    hw = tile.highway.copy()
                    if highway_names:
                        first_hw = fresh.get(id(tile))
                        if first_hw is not None:
                            hw |= first_hw
                        else:
                            for i, named_ranges in enumerate(ranges_list):
                                if not hw[i]:
                                    name = _name_at_point(named_ranges, 0)
                                    hw[i] = bool(name and name in highway_names)
                    # One assignment, so a redraw on the main thread never
                    # sees ranges and highway bits from different calls.
                    tile.naming = (ranges_list, hw, highway_names)

            self._named_features_cache_key = cache_key
            self._named_features_cache_result = named

        return {
            "bbox": ebox,
            "layers": layers,
            "tile_ids": per_layer_tile_ids,
            "new_tiles": new_count,
            "features": named,
        }

    # ------------------------------------------------------ address entry

    def load_address_entry_data(self, progress=None):
        """Load everything the "NAV" bezel button's Address Entry / letter-
        keyboard feature needs (README §10 "v11 -> v12"), run lazily (in its
        own BackgroundTask, see App.on_bezel_nav()) the first time that
        screen is opened rather than at "Open Map ISO" time:
        - `eeu.ctr` (country list, research/ctr_reader.py -- CRACKED this
        session, small/fast: 35 records) -> self.countries +
        self.country_name_index (a city_reader.PrefixNameIndex, exact
        live per-letter narrowing over a closed 35-country list).
        - `eeuz.rt` (street-name character-trie, research/
        road_index_reader.py) -> extracted + FLAT_COMPRESSED-
        decompressed (research/flat_compressed_reader.py) into
        self.rt_body. This is the slow part -- the reference disc's
        eeuz.rt is ~62MB compressed / 245,698,715 bytes decompressed,
        comparable in cost to extracting one of the FAST_LAYERS map
        tiles -- which is why this whole method is lazy/background
        rather than part of load().
        - self.city_name_index: a city_reader.PrefixNameIndex built from
        the ALREADY-loaded self.cty_cache's own real names (no extra
        file I/O) -- used for the City field's live keyboard narrowing
        INSTEAD OF the `.ct` trie (`city_reader.ct_root()`). This is a
        deliberate choice, not an oversight: `ct_root()`'s own
        docstring documents a direct, real negative finding this
        session -- "SOFIA" is a confirmed real `eeuz.cl` entry but is
        NOT reachable from any found `.ct` shard -- so `.ct`'s coverage,
        while real (`ct_root()` is fully cracked and separately unit-
        tested), cannot be trusted as the sole source of truth for a
        feature whose whole point is "never wrongly disable a real
        option". `eeu.cty` has no such gap (939,351 real records, the
        same data this viewer's own city search/labels already use).
        Deliberately does NOT build `self.street_name_index_global` (README
        §10 "v14 -> v15") -- that exhaustive global street-name index is
        built lazily on first actual access instead (see its own docstring),
        since the common case (a City has already been selected and
        resolves) never needs it, and its one-time cost is dominated by a
        `numpy.unique()` pass over all 8.8M `eeu.rd` records, not something
        worth paying on every "NAV" screen open.
        Idempotent: a second call is a silent no-op once
        `self.address_data_ready` is True.

        Details: wiki Map Viewer Tool."""
        if self.address_data_ready:
            return
        if progress:
            progress("Locating country list (eeu.ctr) in the ISO...")
        iso = riso.open_tolerant(self.iso_path)
        try:
            ctr_path = riso.open_file_ref(iso, CTR_ISO_PATH, self.iso_path)
            if progress:
                progress("Locating street name-search tree (eeuz.rt) in the ISO...")
            rt_path = riso.open_file_ref(iso, RT_ISO_PATH, self.iso_path)
        finally:
            iso.close()

        self.countries = ctrr.load_countries(ctr_path)
        self.country_name_index = cty.PrefixNameIndex(c.name for c in self.countries)

        if progress:
            progress("Decompressing street name-search tree (this can take a few seconds)...")
        doc = fcr.open_flat(rt_path)
        rt_data = fcr.decompress_all(doc)
        self.rt_body = rt_data[94:]

        if progress:
            progress("Indexing city names for live search...")
        if self.cty_cache is not None:
            names = []
            for i in range(self.cty_cache.record_count):
                rec = cty.cty_record(self.cty_cache.body, i)
                # Index just the specific place (the part before the first
                # comma) -- eeu.cty's own "<place>, <parent place>" format
                # (README §3.8) -- so typing "SOFIA" matches the place, not
                # a random "..., SOFIA" suburb entry's own literal string.
                part = rec.name.split(",", 1)[0].strip()
                if part:
                    names.append(part)
            self.city_name_index = cty.PrefixNameIndex(names)

            if progress:
                progress("Building country->city scoping map (eeu.cty country_tag)...")
            # Country -> City scoping (README §10 "v13 -> v14"): partitions
            # eeu.cty's 939,351 records by their real country_tag field
            # (city_reader.build_country_tag_map() -- CRACKED this session,
            # README §3.8 update) so the City speller can be scoped to only
            # the currently-selected Country's own records, instead of the
            # whole file. This is a cheap pass over the already-resident
            # CtyCache arrays (no extra file I/O) plus a small per-tag name
            # sample for the Cyrillic/Latin script tie-break the Russia
            # duplicate-country case needs -- see that function's own
            # extensive docstring for the full methodology and validation
            # numbers (35/35 tags assigned, 17/17 known real cities resolve
            # to their correct real country).
            self.country_tag_map = cty.build_country_tag_map(self.cty_cache, self.countries)
            self.tag_by_country_index = {
                c.index: tag for tag, c in self.country_tag_map.items()
            }
        self.address_data_ready = True
        if progress:
            progress("Address entry ready: %d countries, %d city names indexed, %d country groups." % (
                len(self.countries), len(self.city_name_index._sorted) if self.city_name_index else 0,
                len(self.country_tag_map) if self.country_tag_map else 0))

    # --------------------------------------------------- Country/City/Street
    # scoping (README §10 "v13 -> v14")

    def resolve_country(self, country_name):
        """Exact (case-insensitive) match of `country_name` against the
        closed 35-entry eeu.ctr list -- returns a ctr_reader.CountryRecord or
        None. Country is backed by an exhaustive PrefixNameIndex (no
        coverage gaps), so a value that came from actually completing/
        confirming the Country speller will always resolve here; this is
        also called defensively on whatever raw text the Address Entry
        panel currently holds, which could in principle be a partial/typo'd
        string a caller never confirmed."""
        if not country_name:
            return None
        key = country_name.strip().upper()
        for c in self.countries:
            if c.name.strip().upper() == key:
                return c
        return None

    def resolve_city_record(self, city_name, country_rec=None):
        """Resolve typed City text to one real city_reader.CityRecord,
        SAME substring-search approach resolve_address() already uses
        (self.cty_cache.search(), preferring an exact place-name match over
        a mere substring hit) -- but, when `country_rec` is given, ALSO
        prefers a hit whose own country_tag matches that country (see
        city_reader.build_country_tag_map()), so a city name that happens to
        exist in more than one country resolves to the one actually inside
        the selected country rather than whichever the substring scan finds
        first. Falls back to the best unscoped hit if nothing in that
        country matches (a real name mismatch/typo should degrade, not
        silently return nothing). Returns None if nothing matches at all."""
        if not city_name or self.cty_cache is None:
            return None
        hits, _ = self.cty_cache.search(city_name, limit=200)
        if not hits:
            return None
        name_key = city_name.strip().upper()
        exact = [h for h in hits if h.name.split(",", 1)[0].strip().upper() == name_key]
        candidates = exact if exact else hits
        if country_rec is not None and self.tag_by_country_index:
            tag = self.tag_by_country_index.get(country_rec.index)
            if tag is not None:
                scoped = [h for h in candidates if h.country_tag == tag]
                if scoped:
                    candidates = scoped
        return candidates[0]

    def city_name_index_for_country(self, country_name):
        """The City field's live-narrowing PrefixNameIndex, SCOPED to only
        the records belonging to the given Country (README §10 "v13 -> v14"
        -- the explicit user correction that real nav UX never offers a
        city from the wrong country). Returns None if `country_name` doesn't
        resolve to a real eeu.ctr country (caller should treat this the same
        as "data not ready" -- i.e. don't silently fall back to the
        unscoped, whole-file self.city_name_index, since that's exactly the
        behavior this feature exists to avoid). Built lazily per country tag
        and cached forever (self._city_index_by_tag) -- a country-sized scan
        (34 records for Liechtenstein, up to ~222K for the reference disc's
        largest single-tag group) is cheap enough to build once on first
        selection and reuse for the rest of the session."""
        country_rec = self.resolve_country(country_name)
        if country_rec is None or self.country_tag_map is None or self.cty_cache is None:
            return None
        tag = self.tag_by_country_index.get(country_rec.index)
        if tag is None:
            return None
        idx = self._city_index_by_tag.get(tag)
        if idx is None:
            names = self.cty_cache.place_names_for_tag(tag)
            idx = cty.PrefixNameIndex(names)
            self._city_index_by_tag[tag] = idx
        return idx

    def street_names_for_city(self, city_rec, pad_deg=CITY_STREET_PAD_DEG):
        """Real eeu.rd street names whose own coordinate falls inside
        `city_rec`'s eeu.cty bounding box, padded by `pad_deg` degrees on
        each side (README §10 "v13 -> v14" -- CITY_STREET_PAD_DEG's own
        comment has the padding rationale). Reuses self.rd_cache
        (road_naming.RdCache, already built at load() time for the map's own
        road-name labeling -- no extra file I/O), so this is just a numpy
        bbox mask + a Python loop over the (usually a few hundred to a few
        thousand) records actually inside the padded box. Returns a plain
        list of distinct names (not deduplicated by any name-normalization
        beyond exact string equality)."""
        if self.rd_cache is None:
            return []
        lon_min, lat_min, lon_max, lat_max = city_rec.bbox
        idx = self.rd_cache.index_for_bbox(
            lon_min - pad_deg, lon_max + pad_deg, lat_min - pad_deg, lat_max + pad_deg)
        return sorted(set(idx.exact.values()))

    def street_name_index_for_city(self, city_name, country_rec=None):
        """The Street field's live-narrowing PrefixNameIndex, SCOPED to only
        street names found within the selected City's own (padded) bounding
        box (README §10 "v13 -> v14"). Returns None if `city_name` doesn't
        resolve to a real eeu.cty record, OR if it resolves but no real
        eeu.rd street coordinate falls inside its padded bbox -- in either
        case the caller (SpellerDialog._backing_index()) falls back to
        `street_name_index_global` below (README §10 "v14 -> v15") rather
        than hard-failing, since a resolvable city with zero nearby `.rd`
        coverage is a real (if hopefully rare) possibility this project's
        own §3.9 caveats already flag, not necessarily a bug.
        Built lazily per resolved city and cached forever
        (self._street_index_by_city)."""
        city_rec = self.resolve_city_record(city_name, country_rec=country_rec)
        if city_rec is None:
            return None
        idx = self._street_index_by_city.get(city_rec.index)
        if idx is None:
            names = self.street_names_for_city(city_rec)
            if not names:
                return None
            idx = cty.PrefixNameIndex(names)
            self._street_index_by_city[city_rec.index] = idx
        return idx

    @property
    def street_name_index_global(self):
        """The Street field's GLOBAL, exhaustive live-narrowing
        PrefixNameIndex -- README §10 "v14 -> v15", the fix for this
        project's last documented Street-search coverage gap.

        Details: wiki Map Viewer Tool."""
        if self._street_name_index_global is None and self.rd_cache is not None:
            self._street_name_index_global = cty.PrefixNameIndex(self.rd_cache.distinct_names())
        return self._street_name_index_global

    @property
    def highway_names(self):
        """Set of real road names with eeu.rd's cracked `highway` bit set
        on at least one record (road_naming.RdCache.highway_names() --
        validated: route-like names are 89.95% of records with this bit
        set vs. 0.10% without, wiki eeu-rd-Road-Routing-Graph.md). Built
        lazily on first access and cached on `self._highway_names`, same
        policy as street_name_index_global above. `_redraw()` uses this to
        give a confirmed highway a distinct color, instead of the
        name-length-based importance proxy used for everything else."""
        if self._highway_names is None and self.rd_cache is not None:
            self._highway_names = self.rd_cache.highway_names()
        return self._highway_names

    def street_enabled_next_chars(self, prefix):
        """Live "which next letters are possibly valid" query over the real
        `.rt` character-trie (README §10 "v11 -> v12"), backed by
        `road_index_reader.rt_enabled_next_chars()` (see that function's own
        docstring for the full fail-safe design: an uncertain/incomplete
        accounting NEVER results in a letter being disabled, only a
        confidently-complete walk that genuinely found no such child does).
        Returns `(enabled: set[str], confident: bool)`. Requires
        `load_address_entry_data()` to have been called first.

        Details: wiki Map Viewer Tool."""
        if self.rt_body is None:
            return set(), False
        return rir.rt_enabled_next_chars(self.rt_body, prefix)

    def resolve_address(self, country_name, city_name, street_name, number, limit=200):
        """Resolve a typed Country/City/Street/Number address to a real
        (lon, lat) using the SAME already-proven search infrastructure this
        viewer's own search box and "jump to X" already use (README §10
        "v11 -> v12"'s "Start" button, per the task's explicit "reuse
        whatever coordinate-resolution logic already exists" guidance) --
        NOT the `.rt`/`.ct` tries, which are used only for the keyboard's
        live per-letter narrowing above, not for final resolution (their
        real, documented partial coverage makes them unsuitable for a
        "must actually find it" step; `.il`/`eeu.rd` search and
        `eeu.cty`/CtyCache have no such gap for names they do contain).

        Details: wiki Map Viewer Tool."""
        country_rec = self.resolve_country(country_name) if country_name else None
        city_rec = self.resolve_city_record(city_name, country_rec=country_rec) if city_name else None

        road_rec = None
        if street_name and self.search_project is not None:
            hits, _ = self.search_project.search(street_name, limit=limit)
            if hits:
                if city_rec is not None:
                    lon_min, lat_min, lon_max, lat_max = city_rec.bbox
                    pad = 0.3
                    near = [
                        h for h in hits
                        if lon_min - pad <= h.lon <= lon_max + pad and lat_min - pad <= h.lat <= lat_max + pad
                    ]
                    road_rec = near[0] if near else hits[0]
                else:
                    road_rec = hits[0]

        if road_rec is not None:
            lon, lat = road_rec.lon, road_rec.lat
            label = road_rec.name if city_rec is None else "%s, %s" % (road_rec.name, city_rec.name)
        elif city_rec is not None:
            lon, lat = city_rec.repr_point
            label = city_rec.name
        else:
            return None
        return {
            "lon": lon, "lat": lat, "label": label,
            "matched_city": city_rec.name if city_rec is not None else None,
            "matched_street": road_rec.name if road_rec is not None else None,
        }

    def close(self):
        if self.search_project is not None:
            self.search_project.close()
        if self._owns_workdir:
            shutil.rmtree(self.workdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

class MapGLFrame(OpenGLFrame):
    """GPU-accelerated replacement for the old `tk.Canvas` the map view used
    to rasterize into one PIL bitmap (README §10 "v17 -> v18"/this file's
    own `_redraw()` docstring history). Measured against the real ISO: the
    actual GPU draw of a dense real viewport (209K+ points, 128K+ line
    segments) takes **single-digit milliseconds**, vs. 2-3 SECONDS for the
    old PIL rasterization -- the chunking machinery `_redraw_process_chunk()`/
    `_redraw_finish()` needed to avoid freezing the window is no longer
    rendering-bound; what's left to chunk is the CPU-side vertex-array
    build (still real, ~0.3-1s on a dense viewport), so chunking is kept,
    now accumulating into GL vertex buckets instead of PIL draw calls.

    Details: wiki Map Viewer Tool."""

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self._render_data = None
        self._bg_color_gl = (1.0, 1.0, 1.0)
        # Power-on boot screen (App.on_power_button()) -- a full-screen GL
        # texture shown INSTEAD OF the normal map rendering while it's set,
        # suspending it entirely (see redraw()'s own early-return below).
        self._splash_tex_id = None
        # Screen-fixed images drawn over the map with their alpha (firmware
        # buttons floating on the map): {key: [(PIL RGBA, x, y, w, h)]}.
        self._screen_overlays = {}
        self._overlay_tex = {}
        # The car (current position) marker, drawn with the map in no-pan
        # space: (x, y, angle in degrees clockwise, size factor, rgb) or None.
        self._car = None
        # Turn applied on top of the built buffers until the next rebuild
        # (driving with heading up): (degrees clockwise, pivot x, pivot y).
        self._preview_rot = None
        # 3D view: (tilt in degrees, pivot x, pivot y) or None (see tilt_*).
        self._tilt = None
        # Fixed-screen-position "N" compass badge (reference photos --
        # user's explicit request, every one of them shows this in the
        # same top-right corner) -- built once, lazily, and reused every
        # frame (see _compass_texture()/redraw()'s own identity-matrix
        # draw of it, deliberately AFTER the pan-translated map/label
        # drawing above, so it never moves with the map).
        self._compass_tex_id = None

    def set_bg_color(self, rgb01):
        self._bg_color_gl = rgb01

    def _compass_texture(self):
        """Lazily build (once) and cache the small "N" compass badge GL
        texture -- a current GL context is needed to upload it
        (gl_texture_from_rgba_image()), which this has: only ever called
        from redraw(), never at __init__ time (see this class's other
        texture-creation methods' own comments on that same requirement).
        """
        if self._compass_tex_id is not None:
            return self._compass_tex_id
        size = 96
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        pad = 4
        draw.ellipse((pad, pad, size - pad, size - pad),
                      fill=(248, 247, 243, 235), outline=(30, 38, 50, 255), width=5)
        cx, cy = size // 2, size // 2 - 16
        tri = 13
        draw.polygon(
            [(cx, cy - tri), (cx - tri * 0.75, cy + tri * 0.55), (cx + tri * 0.75, cy + tri * 0.55)],
            fill=(201, 30, 30, 255))
        try:
            font = ImageFont.truetype("segoeuib.ttf", 32)
        except Exception:
            font = ImageFont.load_default()
        draw.text((cx, cy + 24), "N", fill=(20, 26, 35, 255), font=font, anchor="mm")
        self._compass_tex_id = gl_texture_from_rgba_image(img)
        return self._compass_tex_id

    def set_render_data(self, data):
        self._render_data = data
        # A real redraw with actual content means the map is up -- dismiss
        # any boot splash still showing. Deliberately NOT done for `data is
        # None` (App._redraw()'s own "no ISO loaded yet" early-return also
        # calls this with None, and that must NOT clear a splash that's
        # mid-boot, or a stray <Configure> event during loading would blank
        # the screen back to nothing until the real load finishes).
        if data is not None and self._splash_tex_id is not None:
            GL.glDeleteTextures([self._splash_tex_id])
            self._splash_tex_id = None

    def show_splash(self, pil_image):
        """Display `pil_image` full-screen (stretched to fill, same as the
        label-texture overlay) instead of the normal map rendering, until
        set_render_data() is next called with real data -- used for
        App.on_power_button()'s boot screen, shown immediately on power-on
        and dismissed automatically once the post-load jump-to-Sofia
        produces its first real redraw."""
        # Explicit tkMakeCurrent() -- this is called directly from a button
        # click (App.on_power_button()), not through pyopengltk's own
        # _display() (which calls tkMakeCurrent() itself) -- same real bug
        # already caught once this session for the label texture (see
        # App._redraw_finish()'s own comment): glGenTextures()/
        # glTexImage2D() need a current GL context, never guaranteed
        # otherwise.
        self.tkMakeCurrent()
        old = self._splash_tex_id
        self._splash_tex_id = gl_texture_from_rgba_image(pil_image.convert("RGBA"))
        self.repaint()
        if old is not None:
            GL.glDeleteTextures([old])

    def initgl(self):
        GL.glClearColor(*self._bg_color_gl, 1.0)
        GL.glEnable(GL.GL_BLEND)
        GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
        w = getattr(self, "width", 1) or 1
        h = getattr(self, "height", 1) or 1
        GL.glViewport(0, 0, w, h)
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glLoadIdentity()
        GL.glOrtho(0, w, h, 0, -1, 1)
        GL.glMatrixMode(GL.GL_MODELVIEW)
        GL.glLoadIdentity()

    def redraw(self):
        self._redraw_scene()
        self._draw_screen_overlays()

    def _draw_screen_overlays(self):
        """Firmware screens and buttons over the map (set_screen_overlay),
        drawn last, also when no map is loaded."""
        if not self.context_created:
            return
        w = getattr(self, "width", 1) or 1
        h = getattr(self, "height", 1) or 1
        GL.glMatrixMode(GL.GL_PROJECTION)       # flat, also after a 3D map
        GL.glLoadIdentity()
        GL.glOrtho(0, w, h, 0, -1, 1)
        GL.glMatrixMode(GL.GL_MODELVIEW)
        data = getattr(self, "_render_data", None)
        if data and data.get("screen_space") and self._splash_tex_id is None:
            # 3D: icons and labels upright on the screen (placed through the tilt)
            GL.glLoadIdentity()
            GL.glEnable(GL.GL_TEXTURE_2D)
            GL.glColor4f(1, 1, 1, 1)
            quads = list(data.get("icons", ()))
            if data.get("label_tex") is not None:
                quads.append((data["label_tex"], 0, 0, w, h))
            for tex, x0, y0, qw, qh in quads:
                GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
                GL.glBegin(GL.GL_QUADS)
                GL.glTexCoord2f(0, 0); GL.glVertex2f(x0, y0)
                GL.glTexCoord2f(1, 0); GL.glVertex2f(x0 + qw, y0)
                GL.glTexCoord2f(1, 1); GL.glVertex2f(x0 + qw, y0 + qh)
                GL.glTexCoord2f(0, 1); GL.glVertex2f(x0, y0 + qh)
                GL.glEnd()
            GL.glDisable(GL.GL_TEXTURE_2D)
        if self._screen_overlays:
            GL.glLoadIdentity()
            GL.glEnable(GL.GL_TEXTURE_2D)
            GL.glColor4f(1, 1, 1, 1)
            for key, items in list(self._screen_overlays.items()):
                texs = self._overlay_tex.get(key)
                if texs is None:
                    texs = self._overlay_tex[key] = [gl_texture_from_rgba_image(it[0]) for it in items]
                for tex, (_img, x0, y0, ow, oh) in zip(texs, items):
                    GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
                    GL.glBegin(GL.GL_QUADS)
                    GL.glTexCoord2f(0, 0); GL.glVertex2f(x0, y0)
                    GL.glTexCoord2f(1, 0); GL.glVertex2f(x0 + ow, y0)
                    GL.glTexCoord2f(1, 1); GL.glVertex2f(x0 + ow, y0 + oh)
                    GL.glTexCoord2f(0, 1); GL.glVertex2f(x0, y0 + oh)
                    GL.glEnd()
            GL.glDisable(GL.GL_TEXTURE_2D)


    def _redraw_scene(self):
        if not self.context_created:
            # A <Configure> event (e.g. an early programmatic .config(width=
            # ..., height=...) before the widget is actually mapped/visible)
            # can reach here before pyopengltk's own tkMap handler has ever
            # created a GL context -- GL.glClear() against no current
            # context raises GLError("invalid operation"). Real interactive
            # startup (root.mainloop()) maps the widget well before any
            # resize matters, so this only guards a rare startup-ordering
            # edge case, not normal use.
            return
        # Black screen while there is no map (unit off / nothing loaded).
        if getattr(self, "_render_data", None) is None:
            GL.glClearColor(0.0, 0.0, 0.0, 1.0)
        else:
            GL.glClearColor(*self._bg_color_gl, 1.0)
        GL.glClear(GL.GL_COLOR_BUFFER_BIT)

        if self._splash_tex_id is not None:
            # Boot screen (App.on_power_button()) -- entirely replaces the
            # normal map rendering below, not an overlay on top of it.
            w = getattr(self, "width", 1) or 1
            h = getattr(self, "height", 1) or 1
            GL.glMatrixMode(GL.GL_MODELVIEW)
            GL.glLoadIdentity()
            GL.glEnable(GL.GL_TEXTURE_2D)
            GL.glBindTexture(GL.GL_TEXTURE_2D, self._splash_tex_id)
            GL.glColor4f(1, 1, 1, 1)
            GL.glBegin(GL.GL_QUADS)
            GL.glTexCoord2f(0, 0); GL.glVertex2f(0, 0)
            GL.glTexCoord2f(1, 0); GL.glVertex2f(w, 0)
            GL.glTexCoord2f(1, 1); GL.glVertex2f(w, h)
            GL.glTexCoord2f(0, 1); GL.glVertex2f(0, h)
            GL.glEnd()
            GL.glDisable(GL.GL_TEXTURE_2D)
            return

        data = self._render_data
        if not data:
            return
        self._apply_tilt()
        GL.glTranslatef(data.get("pan_x", 0.0), data.get("pan_y", 0.0), 0.0)
        if self._preview_rot:
            deg, px, py = self._preview_rot
            GL.glTranslatef(px, py, 0.0)
            GL.glRotatef(deg, 0.0, 0.0, 1.0)
            GL.glTranslatef(-px, -py, 0.0)
        # Zoom preview (see App._on_zoom()/set_zoom_preview()): vertex
        # positions are LINEAR in `scale` (project_point()'s own x/y are
        # each a plain `* scale`), so scaling the already-built buffers by
        # exactly `current_scale / scale_the_buffers_were_built_at` around
        # the SAME pan translate above is not an approximation -- it's
        # the exact position a real rebuild at the new scale would also
        # produce. Lets a fast scroll gesture get instant, geometrically
        # correct feedback reusing the existing buffers (no rebuild),
        # the same idea as set_pan() for dragging. 1.0 (the common case,
        # no zoom in flight) is a no-op scale.
        zoom_ratio = data.get("zoom_ratio", 1.0)
        if zoom_ratio != 1.0:
            GL.glScalef(zoom_ratio, zoom_ratio, 1.0)

        # "Land & water" background (App._build_area_layer()), under
        # everything else: (texture id, x0, y0, width, height) in no-pan space.
        area = data.get("area_tex")
        if area is not None:
            tex_id, x0, y0, aw, ah = area
            GL.glEnable(GL.GL_TEXTURE_2D)
            GL.glBindTexture(GL.GL_TEXTURE_2D, tex_id)
            GL.glColor4f(1, 1, 1, 1)
            GL.glBegin(GL.GL_QUADS)
            GL.glTexCoord2f(0, 0); GL.glVertex2f(x0, y0)
            GL.glTexCoord2f(1, 0); GL.glVertex2f(x0 + aw, y0)
            GL.glTexCoord2f(1, 1); GL.glVertex2f(x0 + aw, y0 + ah)
            GL.glTexCoord2f(0, 1); GL.glVertex2f(x0, y0 + ah)
            GL.glEnd()
            GL.glDisable(GL.GL_TEXTURE_2D)

        GL.glEnableClientState(GL.GL_VERTEX_ARRAY)
        # Buckets draw in plain dict insertion order (Python 3.7+
        # guarantees it) -- App._redraw_process_chunk()'s highway
        # border/fill bucket pair relies on exactly this: the border
        # bucket is always `setdefault()`-ed into `data["lines"]` first,
        # so it always paints before (i.e. underneath) the narrower fill
        # line on top of it, faking a bordered road with no extra
        # rendering machinery here.
        for (r, g, b, width), verts in data.get("lines", {}).items():
            # `verts` is a pre-converted float32 numpy array (see
            # App._redraw_finish()) -- `len()`, not truthiness (`if not
            # verts`), since a multi-element array's truth value is
            # ambiguous to numpy and raises ValueError.
            if len(verts) == 0:
                continue
            GL.glColor3f(r, g, b)
            GL.glLineWidth(max(1, width))
            GL.glVertexPointer(2, GL.GL_FLOAT, 0, verts)
            GL.glDrawArrays(GL.GL_LINES, 0, len(verts) // 2)

        # Unpaved-road dashing (App._redraw_process_chunk()'s own
        # UNPAVED_DASH_* comment) -- real eeu.si `paved` is a per-
        # FEATURE flag, not a line-color choice, so it needs its own
        # bucket (same {(r,g,b,width): [x,y,...]} shape as "lines"
        # above) drawn with GL_LINE_STIPPLE enabled, rather than trying
        # to smuggle a dash pattern into a plain solid-line draw call.
        # First GL_LINE_STIPPLE use in this app (the picked-points
        # connecting line's own "solid, not dashed" simplification,
        # noted in App._redraw_finish()'s docstring, predates this).
        dashed = data.get("dashed_lines", {})
        if any(len(v) for v in dashed.values()):
            GL.glEnable(GL.GL_LINE_STIPPLE)
            GL.glLineStipple(UNPAVED_DASH_FACTOR, UNPAVED_DASH_PATTERN)
            for (r, g, b, width), verts in dashed.items():
                if len(verts) == 0:
                    continue
                GL.glColor3f(r, g, b)
                GL.glLineWidth(max(1, width))
                GL.glVertexPointer(2, GL.GL_FLOAT, 0, verts)
                GL.glDrawArrays(GL.GL_LINES, 0, len(verts) // 2)
            GL.glDisable(GL.GL_LINE_STIPPLE)

        for (r, g, b, size), verts in data.get("dots", {}).items():
            if len(verts) == 0:
                continue
            GL.glColor3f(r, g, b)
            GL.glPointSize(max(1.0, size))
            GL.glVertexPointer(2, GL.GL_FLOAT, 0, verts)
            GL.glDrawArrays(GL.GL_POINTS, 0, len(verts) // 2)
        GL.glDisableClientState(GL.GL_VERTEX_ARRAY)

        for tex_id, x, y, w, h in (() if data.get("screen_space") else data.get("icons", ())):
            GL.glEnable(GL.GL_TEXTURE_2D)
            GL.glBindTexture(GL.GL_TEXTURE_2D, tex_id)
            GL.glColor4f(1, 1, 1, 1)
            GL.glBegin(GL.GL_QUADS)
            GL.glTexCoord2f(0, 0); GL.glVertex2f(x, y)
            GL.glTexCoord2f(1, 0); GL.glVertex2f(x + w, y)
            GL.glTexCoord2f(1, 1); GL.glVertex2f(x + w, y + h)
            GL.glTexCoord2f(0, 1); GL.glVertex2f(x, y + h)
            GL.glEnd()
            GL.glDisable(GL.GL_TEXTURE_2D)

        label_tex = data.get("label_tex")
        if label_tex is not None and not data.get("screen_space"):
            # Deliberately NOT resetting the MODELVIEW matrix here -- the
            # label texture is built in the SAME no-pan (pan=0) convention
            # as the line/dot vertex data above (see App._build_label_
            # texture()), so the SAME pan translate must apply to both, or
            # labels would visually detach from their roads during a drag
            # (an earlier draft of this method reset the matrix here,
            # which is exactly backwards -- caught before this ever shipped).
            w = getattr(self, "width", 1) or 1
            h = getattr(self, "height", 1) or 1
            GL.glEnable(GL.GL_TEXTURE_2D)
            GL.glBindTexture(GL.GL_TEXTURE_2D, label_tex)
            GL.glColor4f(1, 1, 1, 1)
            GL.glBegin(GL.GL_QUADS)
            GL.glTexCoord2f(0, 0); GL.glVertex2f(0, 0)
            GL.glTexCoord2f(1, 0); GL.glVertex2f(w, 0)
            GL.glTexCoord2f(1, 1); GL.glVertex2f(w, h)
            GL.glTexCoord2f(0, 1); GL.glVertex2f(0, h)
            GL.glEnd()
            GL.glDisable(GL.GL_TEXTURE_2D)
        self._draw_car()

    def set_screen_overlay(self, key, items):
        """Show `items` [(PIL RGBA image, x, y, w, h)] fixed on the screen
        under `key` (empty list = remove)."""
        old = self._overlay_tex.pop(key, None)
        if old and self.context_created:
            try:
                self.tkMakeCurrent()
                GL.glDeleteTextures(old)
            except Exception:
                pass
        if items:
            self._screen_overlays[key] = items
        else:
            self._screen_overlays.pop(key, None)
        self.repaint()

    def repaint(self):
        """Explicit "redraw with whatever's currently stored" trigger --
        `_display()` is pyopengltk's own real sequence (update_idletasks +
        tkMakeCurrent + redraw + tkSwapBuffers); calling it directly (not
        just setting new data and hoping an Expose event arrives) is what
        actually makes a new frame appear, verified during this migration's
        own prototyping (a manual tkMakeCurrent()+redraw() with no swap, or
        outside the normal Tk-driven sequence, silently produced a blank or
        stale frame)."""
        self._display()

    # 3D view ----------------------------------------------------------------
    # The map plane is tilted back by `tilt` degrees about the horizontal
    # line through the pivot (the car), seen by a perspective camera whose
    # distance makes the plane through the pivot match the flat view.
    TILT_FOVY = 40.0

    def _tilt_params(self):
        w = getattr(self, "width", 1) or 1
        h = getattr(self, "height", 1) or 1
        t, fx, fy = self._tilt
        D = (h / 2.0) / math.tan(math.radians(self.TILT_FOVY / 2.0))
        return w, h, math.radians(t), fx, fy, D

    def tilt_project(self, x, y):
        """Screen pixel of map-plane point (x, y) (flat-view pixels, pan
        included); unchanged without a tilt."""
        if not self._tilt:
            return x, y
        w, h, t, fx, fy, D = self._tilt_params()
        X, Y = x - fx, y - fy
        c, s_ = math.cos(t), math.sin(t)
        z = Y * s_
        k = D / max(1e-6, D - z)
        return w / 2.0 + (fx + X - w / 2.0) * k, h / 2.0 + (fy + Y * c - h / 2.0) * k

    def tilt_scale(self, x, y):
        """How much nearer (> 1) or farther (< 1) than the car's plane the
        map point (x, y) appears in the tilted view."""
        if not self._tilt:
            return 1.0
        w, h, t, fx, fy, D = self._tilt_params()
        z = (y - fy) * math.sin(t)
        return D / max(1e-6, D - z)

    def tilt_unproject(self, sx, sy):
        """The map-plane point under screen pixel (sx, sy) (inverse of
        tilt_project())."""
        if not self._tilt:
            return sx, sy
        w, h, t, fx, fy, D = self._tilt_params()
        c, s_ = math.cos(t), math.sin(t)
        den = c * D + (sy - h / 2.0) * s_
        Y = D * (sy - fy) / den if abs(den) > 1e-9 else -1e9
        k = D / max(1e-6, D - Y * s_)
        X = (sx - w / 2.0) / k - fx + w / 2.0
        return fx + X, fy + Y

    def _apply_tilt(self):
        """Projection and the tilt for drawing the map (call with the
        modelview selected); the flat projection otherwise."""
        w = getattr(self, "width", 1) or 1
        h = getattr(self, "height", 1) or 1
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glLoadIdentity()
        if not self._tilt:
            GL.glOrtho(0, w, h, 0, -1, 1)
            GL.glMatrixMode(GL.GL_MODELVIEW)
            GL.glLoadIdentity()
            return
        w, h, t, fx, fy, D = self._tilt_params()
        n, f = 1.0, D * 50.0
        GL.glFrustum(-n * (w / 2.0) / D, n * (w / 2.0) / D, -n * (h / 2.0) / D, n * (h / 2.0) / D, n, f)
        GL.glMatrixMode(GL.GL_MODELVIEW)
        GL.glLoadIdentity()
        GL.glTranslatef(0.0, 0.0, -D)
        GL.glScalef(1.0, -1.0, 1.0)
        GL.glTranslatef(-w / 2.0, -h / 2.0, 0.0)
        GL.glTranslatef(fx, fy, 0.0)
        GL.glRotatef(math.degrees(t), 1.0, 0.0, 0.0)
        GL.glTranslatef(-fx, -fy, 0.0)

    def set_car(self, car, preview_rot=None, pan=None):
        """Move the car marker (see _car) and set the preview turn
        (_preview_rot) and pan, then repaint: one cheap frame while driving."""
        self._car = car
        self._preview_rot = preview_rot
        if pan is not None and self._render_data is not None:
            self._render_data["pan_x"], self._render_data["pan_y"] = pan
        self.repaint()

    def _draw_car(self):
        """The car marker: the head unit's red ring with an arrow pointing
        the way the car faces."""
        if self._car is None:
            return
        x, y, angle, k, (r, g, b) = self._car
        GL.glColor3f(r, g, b)
        GL.glLineWidth(max(2.0, 5 * k))
        GL.glBegin(GL.GL_LINE_LOOP)
        for i in range(28):
            a = 2 * math.pi * i / 28
            GL.glVertex2f(x + 19 * k * math.cos(a), y + 19 * k * math.sin(a))
        GL.glEnd()
        a = math.radians(angle)
        ca, sa = math.cos(a), math.sin(a)

        def pt(dx, dy):
            return x + (dx * ca - dy * sa) * k, y + (dx * sa + dy * ca) * k
        # A notched arrowhead (tip, left wing, notch, right wing): it reads
        # one way at any angle, unlike a plain triangle.
        GL.glBegin(GL.GL_TRIANGLES)
        for dx, dy in ((0, -13), (-8, 9), (0, 4), (0, -13), (0, 4), (8, 9)):
            GL.glVertex2f(*pt(dx, dy))
        GL.glEnd()

    def set_pan(self, pan_x, pan_y):
        """Cheap pan-only update for App._on_drag_move() -- mutates the
        ALREADY-STORED render data's pan offset and repaints immediately,
        reusing the SAME vertex buffers (no rebuild, see this class's own
        docstring on why that's safe/correct). Replaces the old `tk.
        Canvas`'s `canvas.move("all", dx, dy)` pixel-shift hack: a real
        redraw on every drag tick is now cheap enough to just do directly,
        giving an exact result (real vector data at the new position) with
        no stale/blank edges, instead of shifted stale pixels."""
        if self._render_data is not None:
            self._render_data["pan_x"] = pan_x
            self._render_data["pan_y"] = pan_y
        self.repaint()

    def set_zoom_preview(self, scale, pan_x, pan_y):
        """Cheap zoom-only update for App._on_zoom() -- see `redraw()`'s
        own comment for why scaling the already-built buffers by `scale /
        (the scale they were built at)` is an EXACT preview, not an
        approximation, letting a fast scroll wheel gesture get instant
        feedback reusing the same vertex buffers (no rebuild) the same
        way `set_pan()` does for dragging. `pan_x`/`pan_y` here are the
        CURRENT (not build-time) pan -- App._on_zoom() already computes
        the correct "keep the point under the cursor fixed" pan for the
        new scale on every tick; this only needs to combine that with
        however much the buffers themselves are now stale by scale."""
        if self._render_data is not None:
            build_scale = self._render_data.get("build_scale") or scale
            self._render_data["zoom_ratio"] = scale / build_scale if build_scale else 1.0
            self._render_data["pan_x"] = pan_x
            self._render_data["pan_y"] = pan_y
        self.repaint()


def gl_texture_from_rgba_image(img):
    """Upload a PIL RGBA image as a GL texture, return its texture id.
    Used for the label overlay (App._build_label_texture()) and POI/
    Sirius icons (App._get_poi_icon_texture())."""
    data = img.tobytes("raw", "RGBA")
    tex_id = GL.glGenTextures(1)
    GL.glBindTexture(GL.GL_TEXTURE_2D, tex_id)
    GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR)
    GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR)
    GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA, img.width, img.height, 0,
                     GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, data)
    GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
    return tex_id


class App:
    def __init__(self, root):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("1150x760")
        self._is_fullscreen = False
        self.root.bind("<F11>", lambda e: self.on_toggle_fullscreen())
        self.root.bind("<Escape>", lambda e: self._is_fullscreen and self.on_toggle_fullscreen())

        self.data = None          # MapData once an ISO is loaded
        # Real screen resolution, read directly out of a firmware ISO's own
        # FHDD6.FLI (App.on_open_firmware_iso() -> research/swl_5238_reader.
        # find_screen_resolution()) -- (width, height) or None until a
        # firmware ISO has actually been opened. NOT hardcoded anywhere:
        # every place this is used reads THIS attribute, never a literal
        # "800"/"480" constant, so a different firmware build's own real
        # resolution (if it ever differs) would be picked up automatically.
        self.firmware_resolution = None
        self.search_results = []  # last search hits: list[SearchHit]
        self.features = []        # currently rendered, NAMED features
        self.center_lon = None
        self.center_lat = None
        self.scale = 4000.0       # pixels per degree, adjusted on load
        self.pan_x = 0.0
        self.pan_y = 0.0
        # Cached canvas size (README §10 "v18 -> v19" perf fix): _to_canvas()
        # used to call self.canvas.winfo_width()/winfo_height() -- a real
        # Tcl round-trip, not a cheap Python attribute read -- on EVERY
        # single point/vertex it projects, i.e. hundreds of thousands of
        # times per _redraw() at a dense pooled viewport. _redraw() itself
        # already computes the canvas size exactly once at its own top for
        # its own use; it now also stores it here so _to_canvas() (and any
        # other per-point-frequency caller) reads a plain attribute instead.
        # Kept fresh by _redraw() itself and by the canvas <Configure>
        # binding (already wired to call _redraw() on every resize) -- None
        # here just means "no redraw has happened yet", handled by
        # _to_canvas()'s own live-query fallback.
        self._canvas_w = None
        self._canvas_h = None
        # Decoded POI icon cache (README §10 "v20 -> v21"): {partition_id:
        # PIL.Image.Image, RGBA}, lazily decoded once from MapData.poi_icons'
        # raw PNG bytes on first use (see _get_poi_icon()) and kept for the
        # lifetime of this App -- there are only 61 real icons total, so
        # this costs nothing to keep around, and decoding a PNG once instead
        # of on every redraw matters at real POI counts.
        self._poi_icon_images = {}
        # Same cache, for MapData.sirius_icons (see App._get_sirius_poi_icon()).
        self._sirius_poi_icon_images = {}
        # Real GL textures for the PIL images above (a later session's
        # fast-follow, finally wiring in what this whole section's own
        # docstring already called out as pending): {partition_id: GL
        # texture id}, built ONCE per partition and kept for the app's
        # lifetime (same "costs nothing, only ~61 of them" reasoning as
        # the PIL cache above) -- see App._icon_gl_texture(). Separate
        # dict from the Sirius one below since the two icon sets are
        # independently toggleable and partition_id is not guaranteed
        # unique ACROSS the 2 data sources, only within each.
        self._poi_icon_tex_cache = {}
        self._sirius_poi_icon_tex_cache = {}
        # POIs the LAST _redraw() actually drew, after decluttering (README
        # §10 "v21 -> v22") -- what click-to-identify searches, so a click
        # can only ever hit something the user could actually see. Kept
        # fresh by _redraw() itself; empty until the first one runs.
        self._rendered_pois = []
        self._drag_start = None
        self.busy = False
        self._area_loading = False
        self._viewport_check_id = None
        # Debounce for the real _redraw() after a zoom-preview tick -- see
        # _on_zoom()/_schedule_zoom_redraw()'s own comments.
        self._zoom_redraw_after_id = None
        # Generation token guarding against a stale reload's late completion
        # clobbering newer state (see _maybe_reload_viewport()'s docstring):
        # e.g. a debounced _schedule_viewport_check() reload left pending
        # from an earlier pan/zoom can still be sitting in Tk's event queue
        # when a LATER, unrelated jump/reload starts and finishes first --
        # without this guard, the stale one's own done() would fire anyway
        # once its queued completion is drained, overwriting the already-
        # current view's `_covered_bbox`/`features` with its own, unrelated
        # (and by then meaningless) result.
        self._load_token = 0
        self._covered_bbox = None    # App-level "what the CURRENT view has loaded" (see above -- NOT
        self._covered_layers = None  # the same thing as MapData.covered_bbox/covered_layers, see below)

        # Chunked redraw (a later session, perf fix -- see _redraw()'s own
        # docstring "UPDATE" note): `_redraw_gen` is bumped every time
        # _redraw() is (re-)started; `_redraw_process_chunk()`/
        # `_redraw_finish()` each check their own captured `gen` against
        # the CURRENT `self._redraw_gen` before doing any work, so a
        # superseded in-progress chunked redraw (one more _redraw() call
        # arrived before it finished) quietly aborts instead of finishing
        # late and overwriting a newer, more correct frame. `_redraw_state`
        # holds the one in-progress redraw's working state (the PIL image/
        # draw context, label candidates, which feature index it's up to,
        # etc.) between ticks -- None when no chunked redraw is in flight.
        self._redraw_gen = 0
        self._redraw_state = None

        # GL label-texture state (a still-later session, pyopengltk
        # migration -- see MapGLFrame's own docstring): the text/label
        # overlay is rebuilt and re-uploaded as a GL texture every
        # _redraw_finish(), so the PREVIOUS texture id must be explicitly
        # freed each time or every redraw leaks one GL texture object
        # (OpenGL has no reference-counted/GC'd textures the way Tkinter's
        # PhotoImage does). `_gl_font_cache` avoids re-loading the same
        # PIL TrueType font from disk on every single redraw.
        self._label_tex_id = None
        self._area_tex_id = None    # "Land & water" texture (_build_area_layer())
        # Highlighted TMC location roads: [[(lon, lat), ...], ...] polylines
        # (_append_tmc_row() / TMC-code search), drawn on top of the roads.
        self.tmc_highlight = []
        self._gl_font_cache = {}

        # Click-to-identify picks (README §10 "v6 -> v7"): a running,
        # numbered list of points the user has right-clicked, each an
        # identifying-info dict from find_nearest_point() plus a "number".
        # Independent of self.features/self.data -- once picked, a point's
        # recorded (lon, lat) is used to redraw its mark on every future
        # _redraw() regardless of what tiles are currently pooled/loaded.
        self.picked_points = []
        self._point_pick_counter = 0

        # Per-layer visibility checkboxes (README §10 "v8 -> v9"): all
        # CHECKED by default so a fresh app instance behaves EXACTLY like
        # the v6 automatic cumulative-by-zoom behavior for anyone who never
        # touches them. Unchecking a box RESTRICTS the automatically-chosen
        # layer set (layers_for_scale()) -- it never forces a layer on
        # regardless of zoom. See _get_allowed_layers()/_on_layer_visibility_changed().
        self.layer_visible = {layer: tk.BooleanVar(value=True) for layer in ALL_LAYERS}

        # "Draw connected roads" checkbox (README §10 "v9 -> v10"), CHECKED
        # by default per the explicit user request: "add a checkbox to draw
        # real connected roads and make it checked by default." When on,
        # _redraw() draws real canvas.create_line() edges (from
        # MapData.resolve_topology_adjacency()'s output, README §3.6) for
        # any feature/tile whose resolved confidence is "high", falling
        # back to the existing per-vertex dot rendering (v3 -> v4) for
        # every other feature -- never a guessed/low-confidence line. When
        # off, rendering is byte-for-byte the pre-existing dot-only
        # behavior. See _on_connected_roads_changed()/_redraw().
        self.connected_roads_var = tk.BooleanVar(value=True)

        # "Highlight junctions" checkbox (this session): marks real
        # intersections -- points whose resolved adjacency degree (from the
        # SAME graph connected-roads mode already draws lines from) is >= 3
        # -- with a distinct JUNCTION_COLOR/MAJOR_JUNCTION_COLOR dot instead
        # of the usual DOT_COLOR red, so a real junction (and especially a
        # genuine 5+-way one, see JUNCTION_COLOR's own comment) is visible
        # at a glance rather than only inferrable from where lines happen to
        # converge. UNCHECKED by default (a later session, user's explicit
        # request) -- purely additive either way (only ever recolors a dot
        # that would already be drawn) and only activates on the exact same
        # found+confidence=="high" features connected-roads mode already
        # gates on -- never a guessed/low-confidence marker. Has no effect
        # at all when connected_roads_var is off (no resolved adjacency
        # graph to compute degree from in the first place). See _redraw().
        self.show_junctions_var = tk.BooleanVar(value=False)

        # "Speed limits" checkbox: color connected roads by their ADAS speed
        # limit (parcel `adas` section, mp0 only) instead of by road tier.
        # Unchecked by default; toggling is a plain redraw.
        self.show_speed_limits_var = tk.BooleanVar(value=False)

        # "Turn restrictions" checkbox: dot every junction that has a banned
        # turn other than a U-turn (TURN_BAN_COLOR). Unchecked by default;
        # toggling is a plain redraw.
        self.show_turn_bans_var = tk.BooleanVar(value=False)

        # "Signposts" checkbox: dot the junction end of every signed segment
        # (SIGNPOST_COLOR). Unchecked by default; toggling is a plain redraw.
        self.show_signposts_var = tk.BooleanVar(value=False)

        # "Traffic signs" checkbox: dot the middle of every segment carrying
        # a traffic sign (TRAFFIC_SIGN_COLOR). Unchecked by default.
        self.show_traffic_signs_var = tk.BooleanVar(value=False)

        # "Land & water" checkbox: the eeuz.fea background map (seas, lakes,
        # rivers, forests, parks, built-up areas, borders, railways) under
        # the roads, plus water/park/island names. Toggling is a plain redraw.
        self.show_land_water_var = tk.BooleanVar(value=True)

        # "Palette" dropdown: Day / Night (the head unit's own map colours)
        # or Custom (this viewer's original look). Day by default.
        self.palette_var = tk.StringVar(value=DEFAULT_PALETTE)
        apply_palette(DEFAULT_PALETTE)

        # "Real zoom layers" checkbox: draw only the road layer the head
        # unit's own scale table picks for the current zoom step
        # (MAP_SCALE_STEPS), within the checked "Show layers" boxes. Off =
        # every checked layer at every zoom (the earlier checkbox-only mode).
        self.real_zoom_var = tk.BooleanVar(value=True)

        # "One-way arrows" checkbox: chevrons along roads that eeu.si lets
        # be driven in one direction only, at the detailed zoom steps.
        self.show_oneway_var = tk.BooleanVar(value=True)

        # "Map/GPS joystick" checkbox: off (default) = the map is dragged in
        # Map/GPS as everywhere else; on = the unit's joystick there
        # (fwm.joystick_spec(), _joy_*).
        self.joystick_var = tk.BooleanVar(value=False)
        self._joy = None
        self._joy_click = None
        # Driving simulation (arrow keys, _sim_*): the car is the current
        # position (center_lon/lat); heading in degrees clockwise from north,
        # speed in km/h. Heading up (MapOrientation button) draws the map
        # turned by map_rotation degrees (clockwise) around the car.
        self.car_heading = 0.0
        self.car_speed = 0.0
        self.map_rotation = 0.0
        self._sim_keys = set()
        self._sim_job = None
        self._sim_redraw_job = None
        self._sim_last = None
        self._sim_pos = None       # the car's live [lon, lat] while driving
        self._follow_car = True    # the map keeps the car on its centre point
        # Route guidance (rns510_route): the calculated route, how far along
        # it the car is, the split screen and the instrument cluster window.
        self.route = None
        self._router = None
        self._route_busy = False
        self._route_again = False
        self._route_along = 0.0
        self._route_off_since = None
        self._split_screen = None
        self._cluster_key = None
        self.cluster_var = tk.BooleanVar(value=True)
        self.speak_enabled = True     # spoken announcements (tests turn it off)
        # The cluster's screen page ("nav" / "trip", click to switch) and the
        # trip of the simulated drive.
        self.cluster_page = "nav"
        # Temporary route blocks (congestion ahead): [{"name", "length",
        # "keys", "points"}]; the stretch shown while its length is chosen.
        self.blocks = []
        self.congestion_preview = None
        # Setup "Suggest 3 alternative routes": [(mode, Route)] to pick from.
        self.route_alternatives = []
        # Waypoint navigation: recording ({"points"}), the loaded tour and its
        # guidance (target waypoint index, direction).
        self.wp_recording = None
        self.wp_tour = None
        self.wp_guiding = False
        self.wp_target = 0
        self.wp_step = 1
        self.trip = {"time_s": 0.0, "dist_m": 0.0}
        self._announced = set()
        self._speech_proc = None

        # Last-opened-ISO path (this session), read once at startup from
        # VIEWER_CONFIG_PATH -- see that constant's own comment. None if
        # nothing's been opened yet (or the config file is missing/corrupt).
        # Saved fresh on every SUCCESSFUL on_open_iso(); drives whether the
        # "Load last ISO" button (see _build_widgets()) is enabled and what
        # path it loads.
        self.last_iso_path = _load_last_iso_path()

        # On-screen menus (rns510_hmi): destination, home, destination
        # lists and Setup values, plus the open menu widgets.
        self.hmi = hmi.HmiState(VIEWER_CONFIG_PATH)
        self.hmi_widgets = []
        self._hmi_hidden = []
        # POI search results marked on the map (pins A-J) and the POI shown
        # from its detail screen.
        self.hmi_poi_pins = []
        self.hmi_poi_selected = None
        # Firmware map control bar: shown whenever the map is on screen with
        # no menu open, unless minimised / hidden with the MAP key.
        self._map_bar_hidden = False
        # Map options "Traffic": show the highlighted TMC location.
        self.show_traffic_var = tk.BooleanVar(value=True)
        self.hmi_fw = None
        self.skin_day_var = tk.StringVar(value=self.hmi.settings.get("skin_day", fwm.DEFAULT_DAY_SKIN))
        self.skin_night_var = tk.StringVar(value=self.hmi.settings.get("skin_night", fwm.DEFAULT_NIGHT_SKIN))
        if FW_HMI_ENABLED:
            fwm.start_loading(self, skin=self.hmi_skin_name())

        self._build_menu()
        self._build_widgets()
        self.hmi_apply_day_night()
        if FW_HMI_ENABLED:
            self.root.after(700, self._map_bar_watch)
            self.root.after(500, self._guidance_tick)
        self._set_status("No ISO loaded. Use File > Open Map ISO...")
        self._set_controls_enabled(False)
        # Real bug found and fixed (later session): MapData.__init__()
        # creates a real tempfile.mkdtemp() workdir (extracted eeu.cty/
        # eeuz.*/POI.DB3/search-index copies, often 500MB-3GB+ per ISO
        # open) and MapData.close() cleans it up correctly -- but close()
        # was previously only ever called when opening a DIFFERENT ISO in
        # the same session (see on_open_iso()). Closing the app normally
        # (the window's X button / Alt+F4) exits the process without ever
        # calling it, silently leaking the ENTIRE workdir every session --
        # confirmed directly against a real system's own temp folder (56
        # leaked `rns510_viewer_*` directories, 146GB total, going back to
        # this project's own early sessions). Fixed with a real
        # WM_DELETE_WINDOW handler.
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def on_close(self):
        """Real cleanup on window close (see the WM_DELETE_WINDOW comment
        above `_build_widgets()`'s own call site in `__init__`): closes
        `self.data` if an ISO is loaded (which deletes its real
        `tempfile.mkdtemp()` workdir via `MapData.close()`'s own
        `shutil.rmtree`), then destroys the window. `ignore_errors=True`
        inside `MapData.close()` itself already means this can't raise
        and block shutdown even if the workdir is somehow already gone or
        locked."""
        if self.data is not None:
            self.data.close()
            self.data = None
        self.root.destroy()

    # ------------------------------------------------------------- layout

    def _build_menu(self):
        menubar = tk.Menu(self.root)
        filemenu = tk.Menu(menubar, tearoff=0)
        filemenu.add_command(label="Open Map ISO...", command=self.on_open_iso)
        filemenu.add_command(label="Load Last ISO", command=self.on_load_last_iso)
        filemenu.add_command(label="Load Sirius POIs...", command=self.on_load_sirius)
        filemenu.add_command(label="Open Firmware ISO (real screen shape)...", command=self.on_open_firmware_iso)
        filemenu.add_separator()
        filemenu.add_command(label="Exit", command=self.root.quit)
        menubar.add_cascade(label="File", menu=filemenu)
        self.root.config(menu=menubar)

    def _build_widgets(self):
        # No layer picker -- per the explicit ask that started this whole
        # feature ("instead of having many layers and me having to choose ...
        # (Details: wiki Map Viewer Tool.)

        # ---- dark blue-gray "destination entry" style top panel (photo #2) ----
        search_panel = tk.Frame(self.root, bg=SEARCH_PANEL_BG)
        search_panel.pack(fill="x", side="top")
        self.search_panel = search_panel

        # ISO path field (a later session, user's explicit request): "Open
        # Map ISO"/"Load last ISO" no longer load anything themselves --
        # they only WRITE the chosen path into this field (on_open_iso()/
        # on_load_last_iso()). The power button (the left hardware knob,
        # see on_power_button()) is the one and only thing that actually
        # reads this field and starts loading, mirroring the
        # real unit's own "press power, see the boot screen, then the map
        # comes up" sequence instead of a menu action loading instantly.
        # A plain tk.Entry, not read-only -- the user can also type/paste a
        # path directly, same "it's just a text field" framing.
        iso_row = tk.Frame(search_panel, bg=SEARCH_PANEL_BG)
        iso_row.pack(fill="x", padx=10, pady=(6, 0))
        self.iso_path_var = tk.StringVar(value=self.last_iso_path or "")
        self.iso_path_entry = tk.Entry(
            iso_row, textvariable=self.iso_path_var, bg="#0f2130", fg=SEARCH_PANEL_FG,
            insertbackground=SEARCH_PANEL_FG, relief="flat", highlightthickness=1,
            highlightbackground="#3a5a72", font=("Consolas", 9))
        self.iso_path_entry.pack(side="left", fill="x", expand=True)
        # "Load last ISO" button (this session): one click writes
        # self.last_iso_path (see its own comment in __init__) into the
        # field above, without the file-picker dialog on_open_iso()
        # normally requires -- loading itself still needs the power
        # button. Disabled (not hidden -- its own label is the
        # explanation) whenever there's nothing remembered yet;
        # _refresh_last_iso_button() keeps that in sync whenever
        # last_iso_path changes.
        self.load_last_iso_btn = self._make_pill_button(iso_row, "Load last ISO", self.on_load_last_iso)
        self.load_last_iso_btn.pack(side="right")
        self._refresh_last_iso_button()

        iso_status_row = tk.Frame(search_panel, bg=SEARCH_PANEL_BG)
        iso_status_row.pack(fill="x", padx=10, pady=(2, 0))
        self.iso_label = tk.Label(
            iso_status_row, text="Enter/pick an ISO path above, then press the power button (left knob) to load it.",
            anchor="w", bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG_DIM, font=("Segoe UI", 8))
        self.iso_label.pack(side="left", fill="x", expand=True)

        # Country / city / street of the last search, selection or jump
        # (_update_breadcrumb_from_hit()/_update_breadcrumb_coords()): kept
        # as values, no longer shown -- the NAV menus and the map show it.
        self.crumb_var1 = tk.StringVar(value="NO MAP LOADED")
        self.crumb_var2 = tk.StringVar(value="")
        self.crumb_var3 = tk.StringVar(value="")

        # Address / POI search boxes, results list and Lon/Lat entry: built
        # (the search methods and tests still use them) but not shown --
        # destinations are entered through the head unit's own menus (NAV).
        controls = tk.Frame(search_panel, bg=SEARCH_PANEL_BG)

        # --- 2 SEPARATE search boxes (user-requested: "i suggest having 2
        # search text boxes, 1 for addresses, 1 for pois" -- previously one
        # unified box covered road+city+POI at once via search_combined();
        # that method is UNCHANGED/kept, since test_map_viewer.py's own
        # tests call it directly, but the UI no longer uses it -- each box
        # now calls its own focused MapData method, search_address() (road+
        # city only) or search_all_pois() (regular POI + Sirius POI), so a
        # POI-name search can't get buried under unrelated road/city
        # matches and vice versa) -- both share ONE results list below
        # (whichever box was searched last simply replaces its contents,
        # same "search replaces previous results" behavior the single box
        # already had) rather than doubling the vertical space this
        # already-compact panel has to work with.
        search_frame = tk.Frame(controls, bg=SEARCH_PANEL_BG)
        search_frame.pack(side="left", fill="both", expand=True, padx=(0, 10))

        addr_row = tk.Frame(search_frame, bg=SEARCH_PANEL_BG)
        addr_row.pack(fill="x")
        tk.Label(addr_row, text="Address:", bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG_DIM,
                 font=("Segoe UI", 8), width=8, anchor="w").pack(side="left")
        self.search_var = tk.StringVar()
        search_entry = tk.Entry(addr_row, textvariable=self.search_var,
                                 bg="#0f2130", fg=SEARCH_PANEL_FG, insertbackground=SEARCH_PANEL_FG,
                                 relief="flat", highlightthickness=1,
                                 highlightbackground="#3a5a72", highlightcolor=TEAL_ACCENT_ACTIVE)
        search_entry.pack(side="left", fill="x", expand=True, ipady=4)
        search_entry.bind("<Return>", lambda e: self.on_search_address())
        search_btn = self._make_pill_button(addr_row, "Search", self.on_search_address)
        search_btn.pack(side="left", padx=(6, 0))

        poi_row = tk.Frame(search_frame, bg=SEARCH_PANEL_BG)
        poi_row.pack(fill="x", pady=(4, 0))
        tk.Label(poi_row, text="POI:", bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG_DIM,
                 font=("Segoe UI", 8), width=8, anchor="w").pack(side="left")
        self.poi_search_var = tk.StringVar()
        poi_search_entry = tk.Entry(poi_row, textvariable=self.poi_search_var,
                                     bg="#0f2130", fg=SEARCH_PANEL_FG, insertbackground=SEARCH_PANEL_FG,
                                     relief="flat", highlightthickness=1,
                                     highlightbackground="#3a5a72", highlightcolor=TEAL_ACCENT_ACTIVE)
        poi_search_entry.pack(side="left", fill="x", expand=True, ipady=4)
        poi_search_entry.bind("<Return>", lambda e: self.on_search_poi())
        poi_search_btn = self._make_pill_button(poi_row, "Search", self.on_search_poi)
        poi_search_btn.pack(side="left", padx=(6, 0))

        self.results_list = tk.Listbox(search_frame, height=6, bg="#132635", fg=SEARCH_PANEL_FG,
                                        selectbackground=TEAL_ACCENT, selectforeground=TEAL_ACCENT_FG,
                                        relief="flat", highlightthickness=1, highlightbackground="#3a5a72",
                                        font=("Segoe UI", 9))
        self.results_list.pack(fill="both", expand=True, pady=(6, 0))
        self.results_list.bind("<Double-Button-1>", lambda e: self.on_go_to_result())
        self.results_list.bind("<<ListboxSelect>>", lambda e: self._on_result_selected())

        # --- direct coordinate entry ("Curr. pos." row style) ---
        coord_frame = tk.Frame(controls, bg=SEARCH_PANEL_BG)
        coord_frame.pack(side="left", fill="y")

        tk.Label(coord_frame, text="Lon:", bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG_DIM,
                 font=("Segoe UI", 9)).grid(row=0, column=0, sticky="w")
        self.lon_var = tk.StringVar()
        tk.Entry(coord_frame, textvariable=self.lon_var, width=12, bg="#0f2130", fg=SEARCH_PANEL_FG,
                 insertbackground=SEARCH_PANEL_FG, relief="flat", highlightthickness=1,
                 highlightbackground="#3a5a72").grid(row=0, column=1, pady=1)
        tk.Label(coord_frame, text="Lat:", bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG_DIM,
                 font=("Segoe UI", 9)).grid(row=1, column=0, sticky="w")
        self.lat_var = tk.StringVar()
        tk.Entry(coord_frame, textvariable=self.lat_var, width=12, bg="#0f2130", fg=SEARCH_PANEL_FG,
                 insertbackground=SEARCH_PANEL_FG, relief="flat", highlightthickness=1,
                 highlightbackground="#3a5a72").grid(row=1, column=1, pady=1)
        go_btn = self._make_pill_button(coord_frame, "Go", self.on_go_to_coords)
        go_btn.grid(row=0, column=2, rowspan=2, padx=(10, 0))

        # ---- per-layer visibility checkboxes (README §10 "v8 -> v9") ----
        # User request (verbatim): "add an option for me to see only ...
        # (Details: wiki Map Viewer Tool.)
        # ---- instrument cluster (fwm.cluster_image()), centred above the
        # checkbox rows; shown with the firmware and the "Instrument
        # cluster" checkbox on (_cluster_update()).
        self.cluster_label = tk.Label(search_panel, bd=0, bg=SEARCH_PANEL_BG, cursor="hand2")
        self.cluster_label.bind("<Button-1>", lambda e: self.cluster_next_page())
        self.cluster_label.bind("<Double-Button-1>", lambda e: self.trip_reset())
        self._cluster_anchor = tk.Frame(search_panel, height=0, bg=SEARCH_PANEL_BG)
        self._cluster_anchor.pack(fill="x")

        layers_row = tk.Frame(search_panel, bg=SEARCH_PANEL_BG)
        layers_row.pack(fill="x", padx=10, pady=(0, 2))
        tk.Label(layers_row, text="Show layers:", bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG_DIM,
                 font=("Segoe UI", 9)).pack(side="left", padx=(0, 8))
        self._layer_checkbuttons = {}
        for layer in ALL_LAYERS:
            cb = tk.Checkbutton(
                layers_row, text=layer, variable=self.layer_visible[layer],
                onvalue=True, offvalue=False, command=self._on_layer_visibility_changed,
                bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG, activebackground=SEARCH_PANEL_BG,
                activeforeground=SEARCH_PANEL_FG, selectcolor="#0f2130",
                font=("Segoe UI", 9), highlightthickness=0)
            cb.pack(side="left", padx=(0, 10))
            self._layer_checkbuttons[layer] = cb

        # ---- "Draw connected roads" checkbox (README §10 "v9 -> v10") ----
        # User request (verbatim): "add a checkbox to draw real connected
        # roads and make it checked by default." Placed on the same row as
        # the "Show layers:" checkboxes (a small vertical divider separates
        # them) since both rows control what the map rendering looks like,
        # and this keeps the control panel compact rather than adding a
        # whole new row for one checkbox. CHECKED by default
        # (self.connected_roads_var, set up in __init__). Toggling it
        # reuses the same _maybe_reload_viewport(force=True) path the
        # layer-visibility checkboxes already use (see
        # _on_connected_roads_changed()) so any currently-pooled tile that
        # doesn't yet have a cached resolve_topology_adjacency() result
        # gets it computed (in the background) before the next redraw.
        self._status_divider(layers_row)
        self.connected_roads_cb = tk.Checkbutton(
            layers_row, text="Draw connected roads", variable=self.connected_roads_var,
            onvalue=True, offvalue=False, command=self._on_connected_roads_changed,
            bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG, activebackground=SEARCH_PANEL_BG,
            activeforeground=SEARCH_PANEL_FG, selectcolor="#0f2130",
            font=("Segoe UI", 9), highlightthickness=0)
        self.connected_roads_cb.pack(side="left", padx=(10, 0))

        # ---- "Highlight junctions" checkbox (this session) ---- see
        # show_junctions_var's own comment in __init__ for what this does
        # and why it's checked by default. Unlike "Draw connected roads" /
        # "Show predicted divided", toggling this needs no reload at all --
        # it only recolors dots using adjacency data connected-roads mode
        # already fetched, so its command is a plain self._redraw(), not
        # the force-reload path those use (see _on_show_junctions_changed()).
        self._status_divider(layers_row)
        self.show_junctions_cb = tk.Checkbutton(
            layers_row, text="Highlight junctions", variable=self.show_junctions_var,
            onvalue=True, offvalue=False, command=self._on_show_junctions_changed,
            bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG, activebackground=SEARCH_PANEL_BG,
            activeforeground=SEARCH_PANEL_FG, selectcolor="#0f2130",
            font=("Segoe UI", 9), highlightthickness=0)
        self.show_junctions_cb.pack(side="left", padx=(10, 0))

        # ---- Second row: decoded parcel map data (speed limits, turn
        # restrictions, signposts, traffic signs). Kept off the "Show
        # layers" row, which at the default 1150 px window had no room left
        # (the last checkboxes were cut off, worse with the speed legend).
        data_row = tk.Frame(search_panel, bg=SEARCH_PANEL_BG)
        data_row.pack(fill="x", padx=10, pady=(0, 4))
        tk.Label(data_row, text="Map data:", bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG_DIM,
                 font=("Segoe UI", 9)).pack(side="left", padx=(0, 0))

        # ---- "Speed limits" checkbox + its color legend (shown only while
        # checked) ---- see show_speed_limits_var's comment in __init__.
        self.show_speed_limits_cb = tk.Checkbutton(
            data_row, text="Speed limits", variable=self.show_speed_limits_var,
            onvalue=True, offvalue=False, command=self._on_show_speed_limits_changed,
            bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG, activebackground=SEARCH_PANEL_BG,
            activeforeground=SEARCH_PANEL_FG, selectcolor="#0f2130",
            font=("Segoe UI", 9), highlightthickness=0)
        self.show_speed_limits_cb.pack(side="left", padx=(10, 0))
        self.speed_legend = tk.Frame(data_row, bg=SEARCH_PANEL_BG)
        for _, color, label in SPEED_LIMIT_BANDS:
            tk.Label(self.speed_legend, text=label, bg=color, fg="#111111",
                     font=("Segoe UI", 8), padx=3).pack(side="left", padx=1)
        tk.Label(self.speed_legend, text="none", bg=SPEED_UNKNOWN_COLOR, fg="#eeeeee",
                 font=("Segoe UI", 8), padx=3).pack(side="left", padx=1)
        tk.Label(self.speed_legend, text="km/h", bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG,
                 font=("Segoe UI", 8)).pack(side="left", padx=(2, 0))

        # ---- "Turn restrictions" checkbox ---- see show_turn_bans_var.
        self._status_divider(data_row)
        self.show_turn_bans_cb = tk.Checkbutton(
            data_row, text="Turn restrictions", variable=self.show_turn_bans_var,
            onvalue=True, offvalue=False, command=self._on_show_turn_bans_changed,
            bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG, activebackground=SEARCH_PANEL_BG,
            activeforeground=SEARCH_PANEL_FG, selectcolor="#0f2130",
            font=("Segoe UI", 9), highlightthickness=0)
        self.show_turn_bans_cb.pack(side="left", padx=(10, 0))

        # ---- "Signposts" checkbox ---- see show_signposts_var.
        self._status_divider(data_row)
        self.show_signposts_cb = tk.Checkbutton(
            data_row, text="Signposts", variable=self.show_signposts_var,
            onvalue=True, offvalue=False, command=self._on_show_turn_bans_changed,
            bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG, activebackground=SEARCH_PANEL_BG,
            activeforeground=SEARCH_PANEL_FG, selectcolor="#0f2130",
            font=("Segoe UI", 9), highlightthickness=0)
        self.show_signposts_cb.pack(side="left", padx=(10, 0))

        # ---- "Traffic signs" checkbox ---- see show_traffic_signs_var.
        self._status_divider(data_row)
        self.show_traffic_signs_cb = tk.Checkbutton(
            data_row, text="Traffic signs", variable=self.show_traffic_signs_var,
            onvalue=True, offvalue=False, command=self._on_show_turn_bans_changed,
            bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG, activebackground=SEARCH_PANEL_BG,
            activeforeground=SEARCH_PANEL_FG, selectcolor="#0f2130",
            font=("Segoe UI", 9), highlightthickness=0)
        self.show_traffic_signs_cb.pack(side="left", padx=(10, 0))

        # ---- "Land & water" checkbox ---- see show_land_water_var.
        self._status_divider(data_row)
        self.show_land_water_cb = tk.Checkbutton(
            data_row, text="Land & water", variable=self.show_land_water_var,
            onvalue=True, offvalue=False, command=self._on_show_turn_bans_changed,
            bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG, activebackground=SEARCH_PANEL_BG,
            activeforeground=SEARCH_PANEL_FG, selectcolor="#0f2130",
            font=("Segoe UI", 9), highlightthickness=0)
        self.show_land_water_cb.pack(side="left", padx=(10, 0))

        # ---- "Real zoom layers" checkbox ---- see real_zoom_var.
        self._status_divider(data_row)
        self.real_zoom_cb = tk.Checkbutton(
            data_row, text="Real zoom layers", variable=self.real_zoom_var,
            onvalue=True, offvalue=False, command=self._on_layer_visibility_changed,
            bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG, activebackground=SEARCH_PANEL_BG,
            activeforeground=SEARCH_PANEL_FG, selectcolor="#0f2130",
            font=("Segoe UI", 9), highlightthickness=0)
        self.real_zoom_cb.pack(side="left", padx=(10, 0))

        # ---- "One-way arrows" checkbox ---- see show_oneway_var.
        self._status_divider(data_row)
        self.show_oneway_cb = tk.Checkbutton(
            data_row, text="One-way arrows", variable=self.show_oneway_var,
            onvalue=True, offvalue=False, command=self._on_show_turn_bans_changed,
            bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG, activebackground=SEARCH_PANEL_BG,
            activeforeground=SEARCH_PANEL_FG, selectcolor="#0f2130",
            font=("Segoe UI", 9), highlightthickness=0)
        self.show_oneway_cb.pack(side="left", padx=(10, 0))

        # ---- "Map/GPS joystick" checkbox ---- see joystick_var.
        self._status_divider(data_row)
        self.joystick_cb = tk.Checkbutton(
            data_row, text="Map/GPS joystick", variable=self.joystick_var,
            onvalue=True, offvalue=False,
            bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG, activebackground=SEARCH_PANEL_BG,
            activeforeground=SEARCH_PANEL_FG, selectcolor="#0f2130",
            font=("Segoe UI", 9), highlightthickness=0)
        self.joystick_cb.pack(side="left", padx=(10, 0))

        # ---- "Instrument cluster" checkbox: the cluster window with the
        # guidance display (see _cluster_update()).
        self.cluster_cb = tk.Checkbutton(
            data_row, text="Instrument cluster", variable=self.cluster_var,
            onvalue=True, offvalue=False, command=lambda: self._cluster_update(force=True),
            bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG, activebackground=SEARCH_PANEL_BG,
            activeforeground=SEARCH_PANEL_FG, selectcolor="#0f2130",
            font=("Segoe UI", 9), highlightthickness=0)
        self.cluster_cb.pack(side="left", padx=(10, 0))

        # ---- "Palette" dropdown ---- see palette_var.
        self._status_divider(data_row)
        tk.Label(data_row, text="Palette:", bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG_DIM,
                 font=("Segoe UI", 9)).pack(side="left", padx=(10, 4))
        self.palette_combo = ttk.Combobox(data_row, textvariable=self.palette_var, values=PALETTE_NAMES,
                                          state="readonly", width=7, font=("Segoe UI", 9))
        self.palette_combo.pack(side="left")
        self.palette_combo.bind("<<ComboboxSelected>>", lambda e: self._on_palette_changed())

        # ---- "Menu skin" Day / Night dropdowns: which firmware skin
        # (colour table, images, fonts) the menus use in daytime and at night.
        for label, var in (("Menu day:", self.skin_day_var), ("night:", self.skin_night_var)):
            tk.Label(data_row, text=label, bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG_DIM,
                     font=("Segoe UI", 9)).pack(side="left", padx=(10, 4))
            combo = ttk.Combobox(data_row, textvariable=var, values=fwm.SKIN_NAMES, state="readonly",
                                 width=13, font=("Segoe UI", 9))
            combo.pack(side="left")
            combo.bind("<<ComboboxSelected>>", lambda e: self.hmi_apply_skin())

        # ---- "Show POIs" checkbox (README §10 "v19 -> v20") ----
        # Real POIs (gas stations, hotels, restaurants, airports, ...)
        # from EDB/POI/POI.DB3, made possible by this session's crack of
        # its own Coordinate field (research/poi_db_reader.py). CHECKED
        # by default, same as the road layers -- POI display is already
        # self-limiting via each POI's own partition zoom threshold
        # (MapData.pois_for_bbox()), so there's no dense-clutter risk at
        # a normal zoomed-out view the other checkboxes exist to guard
        # against. Purely a rendering-time filter (no background reload
        # needed, unlike the layer/connected-roads checkboxes) -- toggling
        # it just calls _redraw() directly.
        self.show_pois_var = tk.BooleanVar(value=True)
        self._status_divider(layers_row)
        self.show_pois_cb = tk.Checkbutton(
            layers_row, text="Show POIs", variable=self.show_pois_var,
            onvalue=True, offvalue=False, command=lambda: self._redraw(),
            bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG, activebackground=SEARCH_PANEL_BG,
            activeforeground=SEARCH_PANEL_FG, selectcolor="#0f2130",
            font=("Segoe UI", 9), highlightthickness=0)
        self.show_pois_cb.pack(side="left", padx=(10, 0))

        # ---- "Show Sirius POIs" checkbox ----
        # A separate, optional data source (MapData.load_sirius_data()) --
        # unchecked until the user actually loads a SIRIUS.DB3 file via
        # File > Load Sirius POIs..., since (unlike regular POIs) it isn't
        # bundled with the map ISO and most users won't have one. Same
        # rendering-time-only toggle as "Show POIs" above.
        self.show_sirius_var = tk.BooleanVar(value=True)
        self._status_divider(layers_row)
        self.show_sirius_cb = tk.Checkbutton(
            layers_row, text="Show Sirius POIs", variable=self.show_sirius_var,
            onvalue=True, offvalue=False, command=lambda: self._redraw(),
            bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG, activebackground=SEARCH_PANEL_BG,
            activeforeground=SEARCH_PANEL_FG, selectcolor="#0f2130",
            font=("Segoe UI", 9), highlightthickness=0)
        self.show_sirius_cb.pack(side="left", padx=(10, 0))

        # ---- hardware bezel + screen: the ACTUAL reference photo (a still-
        # later session, user's explicit request: "can we just use that
        # photo and set the canvas to the display" -- supersedes the
        # hand-drawn bezel restyle this replaces) ----
        # `bezel_outer` fills the window; `bezel_frame` is letterboxed/
        # pillarboxed inside it to the photo's own 1200x900 aspect ratio
        # (same pattern _apply_screen_aspect_ratio() already used for just
        # the screen), and holds the photo itself (self.bezel_photo_label,
        # resized to match on every resize -- see _update_bezel_photo())
        # plus every clickable control, each an invisible overlay placed
        # at its measured photo-pixel rectangle (BEZEL_SCREEN_BOX/
        # BEZEL_BUTTON_BOXES/etc, converted to relx/rely/relwidth/
        # relheight fractions here so they scale/move with the photo).
        bezel_outer = tk.Frame(self.root, bg="#1a1a1a")
        bezel_outer.pack(fill="both", expand=True)
        self.bezel_outer = bezel_outer

        bezel_frame = tk.Frame(bezel_outer, bg=BEZEL_COLOR)
        self.bezel_frame = bezel_frame
        bezel_outer.bind("<Configure>", lambda e: self._apply_bezel_aspect_ratio())
        self._apply_bezel_aspect_ratio()

        self.bezel_photo_label = tk.Label(bezel_frame, bd=0, highlightthickness=0, cursor="arrow")
        self.bezel_photo_label.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._bezel_photo_raw = Image.open(BEZEL_PHOTO_PATH).convert("RGB")
        self._bezel_photo_tk = None  # keeps a live ref -- see _update_bezel_photo()
        bezel_frame.bind("<Configure>", lambda e: self._update_bezel_photo())
        # Every physical button/knob the photo shows -- a (box, label,
        # command) hotspot list, box in the photo's own pixel space
        # (BEZEL_PHOTO_SIZE), checked by _on_bezel_photo_click()/_motion()
        # below against bezel_photo_label's OWN <Button-1>/<Motion>. This
        # app used to cover each button with its own small opaque tk.Frame
        # (solid-colored to the photo's average color there, to "blend
        # in") -- but an opaque Frame necessarily hides whatever the photo
        # actually draws underneath it, which for these buttons is their
        # printed RADIO/MEDIA/PHONE/... labels, so every button rendered
        # as a flat, illegible colored square instead of the real photo.
        # Hit-testing directly on the one photo Label instead means
        # nothing is ever drawn over the photo -- it stays exactly as
        # photographed, labels included, and is still fully clickable.
        self._bezel_hotspots = []  # [(box, label, command), ...]

        def _add_hotspot(box, label, command):
            self._bezel_hotspots.append((box, label, command))

        self.bezel_photo_label.bind("<Button-1>", self._on_bezel_photo_click)
        self.bezel_photo_label.bind("<Motion>", self._on_bezel_photo_motion)
        self.bezel_photo_label.bind("<Leave>", lambda e: self.bezel_photo_label.configure(cursor="arrow"))

        def _rel_box(box):
            pw, ph = BEZEL_PHOTO_SIZE
            x0, y0, x1, y1 = box
            return x0 / pw, y0 / ph, (x1 - x0) / pw, (y1 - y0) / ph

        # Glossy black inset frame around the actual screen. Stashed as
        # self.screen_frame (README §10 "v12 -> v13") so AddressEntryDialog/
        # SpellerDialog can be built as tk.Frame children of THIS SAME
        # widget and shown/hidden by place()/lift()/destroy() -- a real
        # head unit has exactly one screen, and different UI states replace
        # each other WITHIN it, never as a second floating OS window.
        # Placed (not gridded) at the screen's own measured fraction of the
        # real photo, so it sits exactly where the real screen is drawn.
        screen_frame = tk.Frame(bezel_frame, bg=SCREEN_BORDER_COLOR, bd=0)
        rx, ry, rw, rh = _rel_box(BEZEL_SCREEN_BOX)
        screen_frame.place(relx=rx, rely=ry, relwidth=rw, relheight=rh)
        self.screen_frame = screen_frame

        # Same decorative-unless-given-a-command pattern every other
        # unmapped hardware control in this app already uses (reports what
        # it is via the status bar instead of doing nothing silently).
        for label, box in BEZEL_BUTTON_BOXES.items():
            command = {
                "MAP": self.on_bezel_map, "NAV": self.on_bezel_nav,
                "TRAFFIC": self.on_bezel_traffic, "SETUP": self.on_bezel_setup,
            }.get(label)
            _add_hotspot(box, label, command)

        _add_hotspot(BEZEL_LEFT_KNOB_BOX, "POWER", self.on_power_button)
        # Right knob = zoom, like turning it on the unit: its left half zooms
        # out, its right half zooms in (one real zoom step per click).
        kx0, ky0, kx1, ky1 = BEZEL_RIGHT_KNOB_BOX
        kmid = (kx0 + kx1) // 2
        _add_hotspot((kx0, ky0, kmid, ky1), "ZOOM OUT", lambda: self.on_knob_zoom(-1))
        _add_hotspot((kmid, ky0, kx1, ky1), "ZOOM IN", lambda: self.on_knob_zoom(1))
        for box in BEZEL_DECORATIVE_BOXES:
            _add_hotspot(box, "(decorative hardware button)", None)

        # Real (non-photo) window-chrome control, deliberately placed on
        # bezel_outer itself rather than bezel_frame/the photo -- it's a
        # viewer convenience, not a simulated piece of the physical unit,
        # so it lives in the letterbox margin, not inside the "hardware".
        # bezel_outer is this widget's PARENT, so stacking order (this is
        # created after bezel_frame) already puts it on top, meaning it
        # stays clickable even at aspect ratios where the photo leaves no
        # visible margin on the corner it sits in.
        self.fullscreen_btn = tk.Button(
            bezel_outer, text="Fullscreen", command=self.on_toggle_fullscreen,
            bg="#1a1a1a", fg="#9aa0a6", activebackground="#2a2a2a", activeforeground="white",
            relief="flat", bd=0, padx=8, pady=3, font=("Segoe UI", 8), cursor="hand2")
        self.fullscreen_btn.place(relx=1.0, rely=0.0, anchor="ne", x=-4, y=4)

        # canvas_frame is placed (not packed) so it can be LETTERBOXED to
        # the real firmware screen's own aspect ratio once one is known
        # (App.on_open_firmware_iso() -> self.firmware_resolution ->
        # self._apply_screen_aspect_ratio(), bound to screen_frame's own
        # <Configure> below) -- fills screen_frame completely (the
        # original, pre-firmware-ISO behavior) whenever no firmware
        # resolution has been read yet.
        canvas_frame = tk.Frame(screen_frame, bg=SCREEN_BORDER_COLOR)
        self.canvas_frame = canvas_frame
        self.canvas = MapGLFrame(canvas_frame)
        self.canvas.set_bg_color(_hex_to_rgb01(BG_COLOR))
        self.canvas.pack(fill="both", expand=True)
        screen_frame.bind("<Configure>", lambda e: (self._apply_screen_aspect_ratio(), fwm.refresh_overlays(self)))
        self._apply_screen_aspect_ratio()
        # add="+" is required here: OpenGLFrame's own __init__ already
        # binds <Configure> (to resize the GL viewport/call initgl() again)
        # -- a plain .bind() call would silently REPLACE that binding
        # instead of adding to it, leaving the GL viewport stuck at its
        # creation size on every resize.
        self.canvas.bind("<Configure>", lambda e: (self._redraw(), fwm.refresh_overlays(self)), add="+")
        self.canvas.bind("<ButtonPress-1>", self._on_drag_start)
        self.canvas.bind("<B1-Motion>", self._on_drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._on_drag_end)
        # Zoom is on the right hardware knob (on_knob_zoom()); the mouse
        # wheel is deliberately not bound.
        # Click-to-identify a point (README §10 "v6 -> v7"): RIGHT-click,
        # not left-click -- left-click (<ButtonPress-1>/<B1-Motion>/
        # <ButtonRelease-1> above) is already the pan-drag gesture, and
        # <Button-3> is otherwise completely unused by this canvas, so this
        # is a zero-conflict binding that leaves panning byte-for-byte
        # unchanged (verified explicitly in test_map_viewer.py: a simulated
        # drag still updates pan_x/pan_y exactly as before). A "hold still
        # enough while left-clicking" distance-based alternative was
        # considered but rejected -- it would need an arbitrary movement
        # threshold and could still occasionally misfire as a tiny pan on a
        # real trackpad/mouse, where a dedicated button has none of that
        # ambiguity.
        self.canvas.bind("<Button-3>", self._on_point_pick)
        # Driving simulation: the arrow keys drive the car (_sim_key()).
        for key in ("Up", "Down", "Left", "Right"):
            self.root.bind_all("<KeyPress-%s>" % key, self._sim_key_press, add="+")
            self.root.bind_all("<KeyRelease-%s>" % key, self._sim_key_release, add="+")

        # --- on-screen dark segmented status bar (photos #3/#4 style:
        # "3D | Navigation | 9:17 am | Extras | 1.5 km"). This tool is
        # inherently 2D-only, so the mode badge honestly reads "2D" rather
        # than claiming a 3D perspective capability the tool doesn't have.
        # Lives INSIDE the screen inset (it's on-screen software UI, not
        # part of the physical bezel).
        # The viewer's own status strip: hidden when a firmware image is
        # there, whose map control bar (rns510_fwmenus.MapBar) sits at the
        # bottom instead (its variables still carry the status and scale).
        status_bar = tk.Frame(screen_frame, bg=STATUS_BAR_BG)
        self.status_bar = status_bar
        if not (FW_HMI_ENABLED and os.path.exists(fwm.DEFAULT_FIRMWARE)):
            status_bar.pack(fill="x", side="bottom", padx=4, pady=4)

        tk.Label(status_bar, text="2D", bg=STATUS_BADGE_BG, fg="white", font=("Segoe UI", 9, "bold"),
                 padx=10, pady=3).pack(side="left", padx=(4, 0), pady=3)
        self._status_divider(status_bar)

        self.status_var = tk.StringVar()
        tk.Label(status_bar, textvariable=self.status_var, bg=STATUS_BAR_BG, fg=STATUS_BAR_FG,
                 anchor="w", font=("Segoe UI", 9)).pack(side="left", fill="both", expand=True, padx=8)
        self._status_divider(status_bar)

        self.clock_var = tk.StringVar()
        tk.Label(status_bar, textvariable=self.clock_var, bg=STATUS_BAR_BG, fg=STATUS_BAR_FG,
                 font=("Segoe UI", 9)).pack(side="left", padx=8)
        self._status_divider(status_bar)

        # Subtle, non-blocking indicator for the one-time background mp0
        # ("street-level detail") geo-index build -- see
        # App._start_heavy_layer_load(). Empty/invisible-in-effect (blank
        # text) the rest of the time; deliberately a separate label from
        # self.status_var so it never gets overwritten by ordinary
        # search/pan/zoom status messages, and never disables anything.
        self.mp0_status_var = tk.StringVar()
        tk.Label(status_bar, textvariable=self.mp0_status_var, bg=STATUS_BAR_BG, fg="#8b93a0",
                 font=("Segoe UI", 8)).pack(side="left", padx=8)
        self._status_divider(status_bar)

        # Same pattern, for the background POI.DB3 load/decode (README §10
        # "v19 -> v20") -- see App._start_poi_load().
        self.poi_status_var = tk.StringVar()
        tk.Label(status_bar, textvariable=self.poi_status_var, bg=STATUS_BAR_BG, fg="#8b93a0",
                 font=("Segoe UI", 8)).pack(side="left", padx=8)
        self._status_divider(status_bar)

        # Same pattern, for a user-loaded SIRIUS.DB3 (App.on_load_sirius()).
        self.sirius_status_var = tk.StringVar()
        tk.Label(status_bar, textvariable=self.sirius_status_var, bg=STATUS_BAR_BG, fg="#8b93a0",
                 font=("Segoe UI", 8)).pack(side="left", padx=8)
        self._status_divider(status_bar)

        # Same pattern, for the background per-layer bbox index build
        # (README §8 item 3, "true tile bounding boxes") -- see
        # App._start_bbox_index_load().
        self.bbox_status_var = tk.StringVar()
        tk.Label(status_bar, textvariable=self.bbox_status_var, bg=STATUS_BAR_BG, fg="#8b93a0",
                 font=("Segoe UI", 8)).pack(side="left", padx=8)
        self._status_divider(status_bar)

        # Distance/scale indicator (photo #3/#4's rightmost segment) --
        # this tool derives it from the current view scale, see
        # _update_scale_bar()/nice_scale_step().
        scale_box = tk.Frame(status_bar, bg=STATUS_BAR_BG)
        scale_box.pack(side="right", padx=(8, 10))
        self.scale_text_var = tk.StringVar(value="--")
        tk.Label(scale_box, textvariable=self.scale_text_var, bg=STATUS_BAR_BG, fg="white",
                 font=("Segoe UI", 9, "bold")).pack()
        self.scale_bar_canvas = tk.Canvas(scale_box, width=80, height=7, bg=STATUS_BAR_BG, highlightthickness=0)
        self.scale_bar_canvas.pack()

        self.progress = ttk.Progressbar(self.root, mode="indeterminate")
        self.progress.pack(fill="x", side="bottom")

        # ---- click-to-identify picked-points panel (README §10 "v6 -> v7") ----
        # Right-click a rendered point on the map (see the <Button-3> binding
        # above) to add a numbered row here with everything a future session
        # needs to locate that exact point's raw bytes again -- see
        # find_nearest_point()/App._on_point_pick(). Packed with
        # side="bottom" AFTER the progress bar above, so it lands just above
        # it, not below it.
        points_panel = tk.Frame(self.root, bg=SEARCH_PANEL_BG)
        points_panel.pack(fill="x", side="bottom")
        self.points_panel = points_panel

        points_header = tk.Frame(points_panel, bg=SEARCH_PANEL_BG)
        points_header.pack(fill="x", padx=10, pady=(4, 0))
        tk.Label(
            points_header,
            text="Picked points -- right-click a point on the map to identify it. "
                 "Select/copy rows below to report which points connect in real life:",
            bg=SEARCH_PANEL_BG, fg=SEARCH_PANEL_FG_DIM, font=("Segoe UI", 8),
        ).pack(side="left")
        clear_points_btn = self._make_pill_button(points_header, "Clear points", self.on_clear_points)
        clear_points_btn.pack(side="right")
        undo_point_btn = self._make_pill_button(points_header, "Undo last point", self.on_undo_last_point)
        undo_point_btn.pack(side="right", padx=(0, 6))

        points_text_frame = tk.Frame(points_panel, bg=SEARCH_PANEL_BG)
        points_text_frame.pack(fill="x", padx=10, pady=(2, 6))
        # Plain tk.Text, left in normal (editable) state deliberately: Tk's
        # DISABLED state also blocks mouse-drag text selection in some Tk
        # versions, and the task only needs ordinary select/copy (Ctrl+C),
        # not read-only enforcement -- this is a scratch reporting panel the
        # user copies FROM, not a source of truth the app reads back.
        self.points_text = tk.Text(
            points_text_frame, height=6, bg="#0f2130", fg=SEARCH_PANEL_FG,
            insertbackground=SEARCH_PANEL_FG, relief="flat", highlightthickness=1,
            highlightbackground="#3a5a72", font=("Consolas", 9), wrap="none")
        points_scroll = tk.Scrollbar(points_text_frame, command=self.points_text.yview)
        self.points_text.configure(yscrollcommand=points_scroll.set)
        self.points_text.pack(side="left", fill="both", expand=True)
        points_scroll.pack(side="left", fill="y")
        self.points_text.insert("end", POINTS_PANEL_HEADER)

        self._controls = [search_entry, search_btn, poi_search_entry, poi_search_btn,
                          self.results_list, go_btn, clear_points_btn]
        self._controls.extend(self._layer_checkbuttons.values())
        self._controls.append(self.connected_roads_cb)
        self._tick_clock()

    # -------------------------------------------------------- chrome helpers

    def _apply_screen_aspect_ratio(self):
        """Re-`place()` `canvas_frame` inside `screen_frame` -- called on
        every `screen_frame` resize AND right after `self.firmware_resolution`
        changes (`on_open_firmware_iso()`). With no firmware resolution known
        yet, fills `screen_frame` completely (a 4px inset on 3 sides, matching
        this widget's own original `pack(padx=4, pady=(4,0))` look) -- the
        same behavior this app always had. Once a real resolution IS known,
        LETTERBOXES/PILLARBOXES canvas_frame to that exact real aspect ratio
        instead, centered within whatever space is actually available --
        the real RNS510 unit's own screen shape, read live off a firmware
        ISO, never a hardcoded number here."""
        sw = self.screen_frame.winfo_width()
        sh = self.screen_frame.winfo_height()
        if sw <= 1 or sh <= 1:
            return  # not yet laid out
        avail_w, avail_h = sw - 8, sh - 4  # same 4px inset as the old pack()
        if self.firmware_resolution is None:
            w, h = avail_w, avail_h
        else:
            fw, fh = self.firmware_resolution
            ratio = fw / fh
            if avail_w / avail_h > ratio:
                h = avail_h
                w = int(round(h * ratio))
            else:
                w = avail_w
                h = int(round(w / ratio))
        x = 4 + (avail_w - w) // 2
        y = 4 + (avail_h - h) // 2
        self.canvas_frame.place(x=x, y=y, width=max(1, w), height=max(1, h))

    def _apply_bezel_aspect_ratio(self):
        """Re-`place()` `bezel_frame` inside `bezel_outer`, letterboxed/
        pillarboxed to the real reference photo's own aspect ratio
        (BEZEL_PHOTO_SIZE, 1200x900) -- same pattern _apply_screen_
        aspect_ratio() already uses for the screen alone, just one level
        further out: the WHOLE bezel is now that photo, so the photo
        itself (and every overlay placed on top of it, since they're all
        relx/rely/relwidth/relheight fractions of bezel_frame) needs the
        same fixed-aspect treatment the screen used to get on its own."""
        ow = self.bezel_outer.winfo_width()
        oh = self.bezel_outer.winfo_height()
        if ow <= 1 or oh <= 1:
            return  # not yet laid out
        pw, ph = BEZEL_PHOTO_SIZE
        ratio = pw / ph
        if ow / oh > ratio:
            h = oh
            w = int(round(h * ratio))
        else:
            w = ow
            h = int(round(w / ratio))
        x = (ow - w) // 2
        y = (oh - h) // 2
        self.bezel_frame.place(x=x, y=y, width=max(1, w), height=max(1, h))

    def _update_bezel_photo(self):
        """Resize `self._bezel_photo_raw` (the real reference photo,
        loaded once at full resolution) to `bezel_frame`'s CURRENT pixel
        size and show it -- called on every `bezel_frame` resize (itself
        only ever resized by _apply_bezel_aspect_ratio() above, always at
        the photo's own locked aspect ratio, so this never has to stretch
        it off-ratio). `self._bezel_photo_tk` keeps a live Python
        reference to the PhotoImage -- same classic Tkinter gotcha
        MapGLFrame's own PhotoImage handling already documents: Tkinter
        does not itself hold a strong reference, so without this the
        image would be garbage-collected and vanish."""
        w = self.bezel_frame.winfo_width()
        h = self.bezel_frame.winfo_height()
        if w <= 1 or h <= 1:
            return
        resized = self._bezel_photo_raw.resize((w, h), Image.LANCZOS)
        self._bezel_photo_tk = ImageTk.PhotoImage(resized)
        self.bezel_photo_label.configure(image=self._bezel_photo_tk)

    def on_toggle_fullscreen(self):
        """Toggle the real OS window between fullscreen and its normal
        bordered size (F11, the on-screen "Fullscreen" button in the
        bezel's letterbox margin, or Escape to leave it). Also hides the
        real app chrome ABOVE/BELOW the bezel (search_panel, the points
        panel, the progress bar -- these are debug/viewer controls, not
        part of the simulated unit) while fullscreen, since otherwise
        their fixed height eats most of a tall window and leaves the
        bezel itself a thin, heavily pillarboxed strip (measured: at
        1920x1080 with the chrome showing, bezel_outer only got 544px of
        height, i.e. most of the window). bezel_outer is already the
        ONLY expand=True slave of self.root, so once the chrome is
        unpacked it simply absorbs the whole window on the next pack
        pass -- _apply_bezel_aspect_ratio()'s existing <Configure>
        binding then fits the photo to that, as large as its fixed
        4:3 aspect ratio allows without distorting it."""
        self._is_fullscreen = not self._is_fullscreen
        self.root.attributes("-fullscreen", self._is_fullscreen)
        self.fullscreen_btn.configure(text="Exit Fullscreen" if self._is_fullscreen else "Fullscreen")
        if self._is_fullscreen:
            self.search_panel.pack_forget()
            self.progress.pack_forget()
            self.points_panel.pack_forget()
        else:
            self.search_panel.pack(fill="x", side="top", before=self.bezel_outer)
            self.progress.pack(fill="x", side="bottom")
            self.points_panel.pack(fill="x", side="bottom")

    def _bezel_hotspot_at(self, x, y):
        """Which (box, label, command) in self._bezel_hotspots (if any)
        photo-pixel-space point (x, y) falls inside -- x/y are converted
        from bezel_photo_label's own current on-screen pixel coordinates
        by _on_bezel_photo_click()/_motion() just below, since the label
        is always resized to exactly fill bezel_frame (see
        _update_bezel_photo()), which is itself locked to BEZEL_PHOTO_SIZE's
        aspect ratio -- so a simple linear scale back to photo-pixel space
        is exact, never approximate."""
        for box, label, command in self._bezel_hotspots:
            x0, y0, x1, y1 = box
            if x0 <= x < x1 and y0 <= y < y1:
                return box, label, command
        return None

    def _bezel_event_to_photo_xy(self, event):
        w = self.bezel_photo_label.winfo_width()
        h = self.bezel_photo_label.winfo_height()
        if w <= 1 or h <= 1:
            return 0, 0
        pw, ph = BEZEL_PHOTO_SIZE
        return event.x * pw / w, event.y * ph / h

    def _on_bezel_photo_click(self, event):
        hit = self._bezel_hotspot_at(*self._bezel_event_to_photo_xy(event))
        if hit is None:
            return
        _, label, command = hit
        if command is None:
            self._set_status("%s -- not wired to a function in this read-only map-data viewer." % label)
        else:
            command()

    def _on_bezel_photo_motion(self, event):
        hit = self._bezel_hotspot_at(*self._bezel_event_to_photo_xy(event))
        self.bezel_photo_label.configure(cursor="hand2" if hit else "arrow")

    def _status_divider(self, parent):
        tk.Frame(parent, bg=STATUS_DIVIDER_COLOR, width=1).pack(side="left", fill="y", pady=6)

    def _make_pill_button(self, parent, text, command):
        """Teal/blue-accented button standing in for photo #2's rounded
        pill-shaped "Options"/"Go" style buttons. Plain tk.Button (not
        ttk) so the explicit colors below actually render on Windows;
        genuinely rounded corners aren't worth a custom canvas widget for
        this restyle, per the task's own "without excessive engineering
        effort" guidance."""
        return tk.Button(parent, text=text, command=command, bg=TEAL_ACCENT, fg=TEAL_ACCENT_FG,
                          activebackground=TEAL_ACCENT_ACTIVE, activeforeground=TEAL_ACCENT_FG,
                          relief="flat", bd=0, padx=14, pady=5, font=("Segoe UI", 9, "bold"),
                          highlightthickness=0, cursor="hand2")

    def _tick_clock(self):
        self.clock_var.set(time.strftime("%I:%M %p").lstrip("0"))
        self.root.after(30000, self._tick_clock)

    def _update_scale_bar(self):
        """Populate the on-screen distance/scale indicator (photo #3/#4's
        rightmost status-bar segment, e.g. "1.5 km" with a tick-mark bar
        beneath it) from the current view scale (pixels/degree)."""
        c = getattr(self, "scale_bar_canvas", None)
        if c is None:
            return
        c.delete("all")
        if self.center_lat is None or self.scale <= 0:
            self.scale_text_var.set("--")
            return
        cos_lat = math.cos(math.radians(self.center_lat)) or 1e-9
        meters_per_px = (111320.0 * abs(cos_lat)) / self.scale
        target_px = 70.0
        nice_m = nice_scale_step(meters_per_px * target_px)
        bar_px = max(4.0, min(78.0, nice_m / meters_per_px))
        if nice_m >= 1000:
            km = nice_m / 1000.0
            text = ("%.0f km" if km >= 10 else "%.1f km") % km
        else:
            text = "%d m" % int(nice_m)
        # On one of the head unit's own zoom steps, show its label (the
        # distance 1 cm of the real screen covers) with a bar that long.
        w = max(self.canvas.winfo_width(), 1)
        h = max(self.canvas.winfo_height(), 1)
        n, label, _ = map_scale_step(self.scale, w, h)
        step_scale = scale_for_zoom_span_m(n * SCREEN_HEIGHT_M, w, h)
        if abs(math.log(step_scale / self.scale)) < 0.02:
            label_m = float(label[:-2]) * 1000 if label.endswith("km") else float(label[:-1])
            text = label.replace("km", " km") if label.endswith("km") else label[:-1] + " m"
            bar_px = max(4.0, min(78.0, label_m / meters_per_px))
        self.scale_text_var.set(text)
        y = 4
        c.create_line(4, y, 4 + bar_px, y, fill="white", width=2)
        c.create_line(4, y - 2, 4, y + 2, fill="white", width=1)
        c.create_line(4 + bar_px, y - 2, 4 + bar_px, y + 2, fill="white", width=1)

    def _update_breadcrumb_from_hit(self, hit):
        """Best-effort breadcrumb-style display (photo #2's country/city/
        street build-up) from a single flat SearchHit -- this tool has no
        real country->city->street drill-down data, so this is a loose
        evocation, not a faithful reproduction."""
        if hit.kind == "city" and "," in hit.name:
            place, parent = hit.name.split(",", 1)
            self.crumb_var1.set(parent.strip().upper())
            self.crumb_var2.set("CITY")
            self.crumb_var3.set(place.strip().upper())
        elif hit.kind == "city":
            self.crumb_var1.set("")
            self.crumb_var2.set("CITY")
            self.crumb_var3.set(hit.name.upper())
        elif hit.kind == "poi":
            category = hit.extra.get("category_name") if hit.extra else None
            self.crumb_var1.set((category or "").upper())
            self.crumb_var2.set("POI")
            self.crumb_var3.set((hit.name or "").upper())
        else:
            self.crumb_var1.set(getattr(self, "_last_query", "").upper())
            self.crumb_var2.set("ROAD")
            self.crumb_var3.set(hit.name.upper())

    def _update_breadcrumb_coords(self, lon, lat):
        self.crumb_var1.set("DIRECT COORDINATES")
        self.crumb_var2.set("")
        self.crumb_var3.set("%.5f, %.5f" % (lon, lat))

    def _on_result_selected(self):
        sel = self.results_list.curselection()
        if not sel:
            return
        self._update_breadcrumb_from_hit(self.search_results[sel[0]])

    # -------------------------------------------------------- bezel actions

    def on_bezel_map(self):
        """"MAP" key: back to the map (closing any menu); on the map itself
        it shows or hides the map control bar (ControlBar_Map)."""
        if self.data is None or self.center_lon is None:
            self._set_status("MAP: nothing loaded yet -- search a place or enter lat/lon first.")
            return
        if fwm.available(self):
            others = [w for w in self.hmi_widgets if not getattr(w, "is_map_bar", False)]
            if others:
                for w in others:
                    self._hmi_destroy(w)
                self._map_bar_hidden = False
            elif fwm.map_bar_open(self):
                self._map_bar_hidden = True
                self.hmi_close_all()
            else:
                self._map_bar_hidden = False
                fwm.MapBar(self)
            return
        bars = [w for w in self.hmi_widgets if isinstance(w, hmi.MapControlBar)]
        others = [w for w in self.hmi_widgets if not isinstance(w, hmi.MapControlBar)]
        if others:
            for w in others:
                self._hmi_destroy(w)
            self._set_status("MAP")
            return
        if bars:
            for w in bars:
                self._hmi_destroy(w)
        else:
            hmi.MapControlBar(self)

    def on_bezel_nav(self):
        """"NAV" key: the navigation main menu (NavMainScreen). The country
        list and street-name index for address entry load in the background
        the first time."""
        if self.data is None:
            self._set_status("NAV: open a map ISO first (File > Open Map ISO...).")
            return
        if self._area_loading or self.busy:
            return
        self.hmi_close_all()
        screen = fwm.nav_main(self) if fwm.available(self) else hmi.NavMainScreen(self)
        if not self.data.address_data_ready:
            self._hmi_load_address_data()
        return screen

    def _hmi_load_address_data(self, then=None):
        if getattr(self, "_address_loading", False):
            return
        self._address_loading = True
        self._set_status("NAV: loading address-entry data (country list + street name index)...")

        def do_load(progress):
            self.data.load_address_entry_data(progress=progress)

        def done(result, error):
            self._address_loading = False
            if error:
                self._set_status("NAV: failed to load address-entry data (%s)." % error)
                return
            self._set_status("NAV: address-entry data ready.")
            if then:
                then()

        BackgroundTask(self.root, do_load, self._set_status, done).start()

    def on_bezel_traffic(self):
        """"TRAFFIC" key: traffic messages (none without a TMC broadcast)."""
        self.hmi_close_all()
        return fwm.traffic(self) if fwm.available(self) else hmi.TrafficScreen(self)

    def on_bezel_setup(self):
        """"SETUP" key: the Setup list."""
        self.hmi_close_all()
        return fwm.setup_main(self) if fwm.available(self) else hmi.SetupMainScreen(self)

    # ------------------------------------------------------- on-screen menus

    def hmi_register(self, widget):
        self.hmi_widgets.append(widget)
        widget.bind("<Destroy>", lambda e, w=widget: self._hmi_forget(w, e), add="+")

    def _hmi_forget(self, widget, event):
        if event.widget is widget and widget in self.hmi_widgets:
            self.hmi_widgets.remove(widget)

    @staticmethod
    def _hmi_destroy(widget):
        try:
            widget.destroy()
        except tk.TclError:
            pass

    def hmi_close_all(self):
        """Close every open menu (a hard key leaves the current menus)."""
        for w in list(reversed(self.hmi_widgets)):
            self._hmi_destroy(w)
        self.hmi_widgets = []
        self._hmi_hidden = []

    def hmi_hide_screens_temporarily(self):
        self._hmi_hidden = [w for w in self.hmi_widgets if w.winfo_exists() and w.winfo_ismapped()]
        for w in self._hmi_hidden:
            w.place_forget()

    def hmi_restore_screens(self):
        for w in self._hmi_hidden:
            if w.winfo_exists():
                w.place(relx=0, rely=0, relwidth=1, relheight=1)
                w.lift()
        self._hmi_hidden = []

    def map_focus_px(self):
        """Canvas pixel the map is centred on: with the firmware, the open
        map screen's own centre point (Menu_MAP_MAIN: (400, 330) of the
        800x480 screen, below the middle), else the canvas centre."""
        w, h = max(self.canvas.winfo_width(), 1), max(self.canvas.winfo_height(), 1)
        if not fwm.available(self):
            return w / 2.0, h / 2.0
        fx, fy = fwm.centre_point(self, getattr(self, "map_focus_screen", fwm.MAP_SCREEN))
        return fx * w / 800.0, fy * h / 480.0

    def home_pan(self):
        """The pan that puts the current position on the map's centre point."""
        w, h = max(self.canvas.winfo_width(), 1), max(self.canvas.winfo_height(), 1)
        fx, fy = self.map_focus_px()
        return fx - w / 2.0, fy - h / 2.0

    def set_map_focus(self, screen):
        """Switch to another firmware map screen's centre point, keeping the
        place under the old one under the new one."""
        if self.center_lon is None or not fwm.available(self):
            self.map_focus_screen = screen
            return
        ox, oy = self.map_focus_px()
        self.map_focus_screen = screen
        nx, ny = self.map_focus_px()
        self.pan_x += nx - ox
        self.pan_y += ny - oy
        self._redraw()
        self._schedule_viewport_check()

    def hmi_view_center(self):
        """(lon, lat) at the map's centre point (map_focus_px)."""
        if self.center_lon is None:
            return (0.0, 0.0)
        fx, fy = self.map_focus_px()
        return self._canvas_to_lonlat(fx, fy)

    def hmi_place_name(self, lon, lat):
        """Name for a point: the smallest eeu.cty place containing it, else
        its coordinates."""
        cache = self.data.cty_cache if self.data is not None else None
        if cache is not None:
            near = cache.query(lon - 0.02, lon + 0.02, lat - 0.02, lat + 0.02,
                               min_area=0.0, limit=20, max_area=CITY_MAX_AREA_DEG2)
            near = [c for c in near if c.bbox[0] <= lon <= c.bbox[2] and c.bbox[1] <= lat <= c.bbox[3]]
            if near:
                near.sort(key=lambda c: (c.bbox[2] - c.bbox[0]) * (c.bbox[3] - c.bbox[1]))
                return "%s (%.4f, %.4f)" % (near[0].name, lat, lon)
        return "%.5f, %.5f" % (lat, lon)

    def _poi_display(self, poi):
        """`poi` with a name and category to show. A link or entry point
        (a partition with no category; POI.DB3 names it only "Link Point"
        / "Entry Point") takes the name of the POI it belongs to
        (Poi_Relation) and "<point label>: <that POI's category>"."""
        c = self.data.poi_cache if self.data is not None else None
        meta = (c or {}).get("partitions", {}).get(poi.get("partition_id")) or {}
        if poi.get("name") or meta.get("category_name") or not c or "poi_id" not in poi:
            return poi
        label = meta.get("point_label") or ""
        k = poidb.poi_parent_index(c, poi["poi_id"])
        if k is None:
            return dict(poi, name=label or None, category_name=label or None)
        pmeta = c["partitions"].get(int(c["partition_id"][k])) or {}
        cat = pmeta.get("category_name") or ""
        return dict(poi, name=c["name"][k] or cat or label or None,
                    category_name=": ".join(x for x in (label, cat) if x) or None)

    def hmi_map_objects(self, cx, cy):
        """The map objects drawn under canvas pixel (cx, cy), for the
        firmware's map-touch flow: the destination and stopovers, saved
        destinations and home (VIP symbols), then the POI icons the last
        redraw drew, nearest first. Each is a dict with "type" ("dest",
        "fav" or "poi"), "name", "lon", "lat" and "category"."""
        k = getattr(self, "_icon_scale", 1.0)
        found = []

        def near(lon, lat, up, r):
            x, y = self._to_canvas_nopan(lon, lat)
            x, y = self.canvas.tilt_project(x + self.pan_x, y + self.pan_y)   # 3D: where it shows
            d2 = (x - cx) ** 2 + (y - up * k - cy) ** 2
            return d2 if d2 <= (r * k) ** 2 else None

        def add(kind, e, up, r, category=""):
            d2 = near(e["lon"], e["lat"], up, r)
            if d2 is not None:
                found.append((d2, kind, {"type": kind, "name": e.get("name") or category or "POI",
                                         "lon": e["lon"], "lat": e["lat"], "category": category}))
        order = {"tmc": 0, "dest": 0, "fav": 1, "poi": 2}
        if self.tmc_highlight and self.show_traffic_var.get():
            lon, lat = self.tmc_highlight[0][0]
            add("tmc", {"name": getattr(self, "tmc_highlight_label", "TMC"), "lon": lon, "lat": lat}, 15, 22)
        if self.hmi.destination:
            add("dest", self.hmi.destination, 20, 24)
        for e in self.hmi.stopovers:
            add("dest", e, 20, 24)
        if self.hmi.settings.get("vip_symbols", True):
            for e in self.hmi.memory + ([self.hmi.home] if self.hmi.home else []):
                add("fav", e, 15, 20)
        if self.show_pois_var.get():
            icons = self.data.poi_icons if self.data is not None else {}
            for poi in self._rendered_pois:
                # Hit circle on the icon's middle, (hotspot_y - h/2) pixels
                # above the POI point (pins stand on it, rings sit on it).
                e = icons.get(poi.get("partition_id")) or {}
                up = e["hotspot_y"] - e["h"] / 2.0 if e else 0.0
                shown = self._poi_display(poi)
                add("poi", shown, up, POI_PICK_RADIUS_PX + 4, shown.get("category_name") or "")
        found.sort(key=lambda t: (order[t[1]], t[0]))
        seen, out = set(), []
        for _d2, _kind, o in found:
            key = (o["type"], o["name"], round(o["lon"], 6), round(o["lat"], 6))
            if key not in seen:
                seen.add(key)
                out.append(o)
        return out

    def hmi_show_on_map(self, lon, lat):
        """Centre the map on (lon, lat), loading the area if needed."""
        self._update_breadcrumb_coords(lon, lat)
        self._follow_car = False
        if (self.center_lon is not None and self.features
                and abs(lon - self.center_lon) < 0.3 and abs(lat - self.center_lat) < 0.3):
            # Close by: pan there and let the viewport check load tiles.
            cx, cy = self._to_canvas_nopan(lon, lat)
            fx, fy = self.map_focus_px()
            self.pan_x, self.pan_y = fx - cx, fy - cy
            self._redraw()
            self._schedule_viewport_check()
            return
        w, h = max(self.canvas.winfo_width(), 1), max(self.canvas.winfo_height(), 1)
        span_m = ZOOM_LEVELS_M[nearest_zoom_level_index(self.scale, w, h)] if self.center_lon is not None else None
        self._jump_to(lon, lat, zoom_span_m=span_m)

    def hmi_go_to_destination(self, entry, ask=True):
        """Destination handler: make `entry` the destination (added to Last
        destinations), close the menus and show it on the map. The viewer
        has no route calculation, so guidance is the flag on the map. With a
        destination already set, the firmware menus first ask "New
        destination" or "Stopover" (Menu_NAV_DEST_REQUEST_NEW_OR_INTDEST_DECIDE)."""
        cur = self.hmi.destination
        if getattr(self, "_next_dest_stopover", False):
            # "Enter stopover destination" (map bar push-up): this one is a stopover.
            self._next_dest_stopover = False
            if cur:
                return self.hmi_add_stopover(entry)
        if ask and fwm.available(self) and cur and (cur["lon"], cur["lat"]) != (entry["lon"], entry["lat"]):
            def stopover():
                self.hmi_add_stopover(entry)
            fwm.pushup(self, [(hmi.T(734), lambda: self.hmi_go_to_destination(entry, ask=False), True),
                              (hmi.T(733), stopover, len(self.hmi.stopovers) < hmi.STOPOVER_LIMIT)])
            return
        self.hmi.stopovers = []
        self.hmi_poi_pins = []
        self.hmi_poi_selected = None
        self.hmi.set_destination(hmi.HmiState.entry(entry["name"], entry["lon"], entry["lat"]))
        self.hmi_close_all()
        self.hmi_show_on_map(entry["lon"], entry["lat"])
        self._set_status("NAV: destination %s." % entry["name"])
        self.hmi_route_changed(offer_alternatives=True)

    def hmi_open_address_entry(self, on_done=None):
        if not self.data.address_data_ready:
            self._hmi_load_address_data(then=lambda: AddressEntryDialog(self, on_done=on_done))
            return None
        return AddressEntryDialog(self, on_done=on_done)

    def hmi_overview(self):
        """Overview (OverallZoom): the 1:1,000,000 zoom step."""
        self.set_zoom_step(next(i for i, (n, _l, _r) in enumerate(reversed(MAP_SCALE_STEPS))
                                if n <= 1000000))

    def set_zoom_step(self, idx):
        """Jump straight to ZOOM_LEVELS_M[idx] around the map's centre point."""
        if self.center_lon is None:
            return
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        idx = max(0, min(idx, len(ZOOM_LEVELS_M) - 1))
        ratio = scale_for_zoom_span_m(ZOOM_LEVELS_M[idx], w, h) / self.scale
        fx, fy = self.map_focus_px()
        self.pan_x = self.pan_x * ratio + (fx - w / 2.0) * (1 - ratio)
        self.pan_y = self.pan_y * ratio + (fy - h / 2.0) * (1 - ratio)
        self.scale *= ratio
        self.canvas.set_zoom_preview(self.scale, self.pan_x, self.pan_y)
        self._schedule_zoom_redraw()
        self._schedule_viewport_check()

    def hmi_car_centre(self):
        """Car centre: back to the point the map was last centred on."""
        if self.center_lon is None:
            return
        self._follow_car = True
        if self._sim_pos is not None:
            self._sim_rebuild()
            return
        self.pan_x, self.pan_y = self.home_pan()
        self._redraw()
        self._schedule_viewport_check()

    def view_3d(self):
        return bool(fwm.available(self) and self.hmi.settings.get("view_3d"))

    def _apply_view_tilt(self):
        """The 3D view's tilt about the map's centre point (the car)."""
        if self.view_3d():
            fx, fy = self.map_focus_px()
            self.canvas._tilt = (MAP_TILT_3D, fx, fy)
        else:
            self.canvas._tilt = None

    def hmi_set_3d(self, on):
        """Map options 2D / 3D: the map tilted (3D) or flat (2D); the car
        moves to the centre point for the view (y 330 in 3D)."""
        moved = self.map_is_moved()
        self.hmi.settings["view_3d"] = bool(on)
        self.hmi.save()
        if not moved and self.center_lon is not None:
            self._follow_car = True
            self.pan_x, self.pan_y = self.home_pan()
            self._last_home_pan = (self.pan_x, self.pan_y)
        self._apply_view_tilt()
        if self.center_lon is not None:
            self._redraw()
            self._schedule_viewport_check()

    def map_is_moved(self):
        """True while the map is moved away from the current position (the
        car-centre button shows): not while it follows a driving car."""
        if getattr(self, "_follow_car", True) and getattr(self, "_sim_pos", None) is not None:
            return False
        hx, hy = self.home_pan()
        return abs(self.pan_x - hx) > 2 or abs(self.pan_y - hy) > 2

    # ------------------------------------------------- orientation and route

    def _target_rotation(self):
        """map_rotation for the orientation setting: 0 north up, minus the
        heading heading up (the way the car faces points up)."""
        if self.hmi.settings.get("north_up", True):
            return 0.0
        return (-self.car_heading) % 360.0

    def north_direction(self):
        """Direction of north on the screen, degrees clockwise from up
        (Nav_PositionInfo_NorthDirectionValue)."""
        return self._target_rotation() % 360.0

    def hmi_toggle_orientation(self):
        """MapOrientation button: north up <-> heading up. The map turns
        around the current position, which stays where it is on screen."""
        moved = self.map_is_moved()
        self.hmi.settings["north_up"] = not self.hmi.settings.get("north_up", True)
        self.hmi.save()
        if not moved and self.center_lon is not None:
            # The centre point moves with the orientation (y 240 / 330).
            self._follow_car = True
            self.pan_x, self.pan_y = self.home_pan()
            self._last_home_pan = (self.pan_x, self.pan_y)
        if self._sim_pos is not None:
            self._sim_rebuild()
        else:
            self.map_rotation = self._target_rotation()
            if self.center_lon is not None:
                self._redraw()
                self._schedule_viewport_check()
        self._set_status("Map: %s." % ("north up" if self.hmi.settings["north_up"] else "heading up"))

    def hmi_start_guidance(self):
        """NAV "Start": guidance to the destination (and stopovers); the map
        shows. The viewer has no route calculation: the flags mark the way."""
        if not self.hmi.destination:
            return
        self.hmi.guidance = True
        self.hmi.save()
        self.hmi_close_all()
        self.hmi_car_centre()
        self._set_status("NAV: guidance to %s." % self.hmi.destination["name"])
        self.hmi_route_changed(offer_alternatives=True)

    def hmi_stop_guidance(self):
        """NAV "Stop": guidance ends; the destination stays for a restart."""
        self.hmi.guidance = False
        self.hmi.save()
        self._set_status("NAV: guidance stopped.")
        self.hmi_route_changed()

    def hmi_add_stopover(self, entry):
        """A stopover before the destination (the tour); without a
        destination it becomes the destination."""
        if not self.hmi.destination:
            return self.hmi_go_to_destination(entry, ask=False)
        self.hmi.add_stopover(hmi.HmiState.entry(entry["name"], entry["lon"], entry["lat"]))
        self.hmi.guidance = True
        self.hmi.save()
        self.hmi_close_all()
        self.hmi_show_on_map(entry["lon"], entry["lat"])
        self._set_status("NAV: stopover %s added." % entry["name"])
        self.hmi_route_changed()

    def _car_marker(self, x, y, angle=None):
        """MapGLFrame car marker at no-pan (x, y): arrow along the heading."""
        w, h = max(self.canvas.winfo_width(), 1), max(self.canvas.winfo_height(), 1)
        k = min(w / 800.0, h / 480.0) if w > 1 and h > 1 else 1.0
        if angle is None:
            angle = self.car_heading + self.map_rotation
        return (x, y, angle, k, _hex_to_rgb01(POSITION_COLOR))

    # ------------------------------------------------------- driving simulation

    def _sim_key_press(self, event):
        """Arrow keys drive the car: Up accelerates, Down brakes and then
        reverses, Left / Right steer. Not while typing in a text field."""
        if isinstance(event.widget, (tk.Entry, tk.Text, tk.Spinbox, tk.Listbox, ttk.Entry, ttk.Combobox)):
            return None
        if self.center_lon is None:
            return None
        self._sim_keys.add(event.keysym)
        if self._sim_pos is None:
            self._sim_pos = [self.center_lon, self.center_lat]
            self._follow_car = not self.map_is_moved()
        if self._sim_job is None:
            self._sim_last = time.time()
            self._sim_job = self.root.after(SIM_TICK_MS, self._sim_tick)
        return "break"

    def _sim_key_release(self, event):
        self._sim_keys.discard(event.keysym)

    def _sim_tick(self):
        """One step of the driving simulation: speed and heading from the
        held keys, the car moved along the heading, the map following it."""
        self._sim_job = None
        if self.center_lon is None or self._sim_pos is None:
            self._sim_pos = None
            return
        now = time.time()
        dt = max(0.0, min(0.2, now - (self._sim_last or now)))
        self._sim_last = now
        keys, v = self._sim_keys, self.car_speed
        if self.demo_active() and not keys:
            self._demo_step(dt)
            self._sim_frame()
            self._sim_after_move(now)
            self._sim_job = self.root.after(SIM_TICK_MS, self._sim_tick)
            return
        if "Up" in keys:
            v += (SIM_ACCEL if v >= 0 else SIM_BRAKE) * dt
        elif "Down" in keys:
            v -= (SIM_BRAKE if v > 0 else SIM_ACCEL) * dt
        elif v:
            v = max(0.0, v - SIM_DRAG * dt) if v > 0 else min(0.0, v + SIM_DRAG * dt)
        v = max(SIM_MAX_REVERSE_KMH, min(SIM_MAX_KMH, v))
        self.car_speed = v
        turn = ("Right" in keys) - ("Left" in keys)
        if turn:
            self.car_heading = (self.car_heading + turn * SIM_TURN_DEG_S * dt * (-1 if v < 0 else 1)) % 360.0
        d = v / 3.6 * dt
        if d:
            lon, lat = self._sim_pos
            hd = math.radians(self.car_heading)
            lat2 = lat + d * math.cos(hd) / 111320.0
            lon2 = lon + d * math.sin(hd) / (111320.0 * max(1e-6, math.cos(math.radians(lat))))
            self._sim_pos = [lon2, lat2]
            self._sim_arrival()
        self._sim_frame()
        self._sim_after_move(now)
        if keys or v:
            self._sim_job = self.root.after(SIM_TICK_MS, self._sim_tick)
            if now - getattr(self, "_sim_status_t", 0) > 0.5:
                self._sim_status_t = now
                self._set_status("Driving: %d km/h, heading %03d°." % (round(v), round(self.car_heading) % 360))
        else:
            # Stopped: a last rebuild at the final position.
            self._sim_rebuild()
            self._sim_pos = None

    def demo_active(self):
        """Demo mode drives: Setup's "Demo mode", guidance with a route."""
        return bool(self.hmi.settings.get("demo_mode") and self.hmi.guidance and self.route is not None
                    and self.center_lon is not None)

    def _demo_step(self, dt):
        """Demo mode: move the car `dt` seconds along the route, easing its
        speed towards the road's speed (slower before a turn)."""
        r = self.route
        along = self._route_along
        target = min(r.speed_at(along), SIM_MAX_KMH)
        m = r.next_maneuver(along)
        if m is not None and m["at"] - along < DEMO_SLOW_M:
            target = min(target, DEMO_TURN_KMH if not m["stop"] else 15.0)
        v = self.car_speed
        v += max(-SIM_BRAKE * dt, min(SIM_ACCEL * dt, target - v))
        self.car_speed = max(0.0, v)
        along = min(r.length, along + self.car_speed / 3.6 * dt)
        self._route_along = along
        lon, lat, hd = r.point_at(along)
        self._sim_pos = [lon, lat]
        self.car_heading = hd
        # the end of the first leg is where the next stop meets the road
        self._sim_arrival(force=along >= r.leg_end[0] - 1.0)

    # ------------------------------------------------------ waypoint tours

    def wp_start_recording(self):
        """Start recording a waypoint tour from the car's position."""
        lon, lat = self.car_position()
        self.wp_recording = {"points": [{"lon": round(lon, 6), "lat": round(lat, 6)}]}
        self.wp_guiding = False
        self._set_status("NAV: recording a waypoint tour.")

    def wp_add_point(self):
        """Save current position as waypoint (while recording)."""
        if self.wp_recording is None:
            return
        lon, lat = self.car_position()
        self.wp_recording["points"].append({"lon": round(lon, 6), "lat": round(lat, 6)})

    def wp_stop_recording(self, name):
        """Stop recording: store the tour under `name`."""
        rec = self.wp_recording
        self.wp_recording = None
        if rec and len(rec["points"]) >= 2 and name:
            self.hmi.wp_tours = [t for t in self.hmi.wp_tours if t["name"] != name]
            self.hmi.wp_tours.append({"name": name, "points": rec["points"]})
            self.hmi.wp_tours.sort(key=lambda t: t["name"].upper())
            self.hmi.save()
            self.wp_tour = self.hmi.wp_tours[[t["name"] for t in self.hmi.wp_tours].index(name)]
        if self.center_lon is not None:
            self._redraw()

    def _wp_record_step(self):
        rec = self.wp_recording
        if rec is None:
            return
        lon, lat = self.car_position()
        last = rec["points"][-1]
        if rroute.dist_m(lon, lat, last["lon"], last["lat"]) >= WP_AUTO_M:
            rec["points"].append({"lon": round(lon, 6), "lat": round(lat, 6)})

    def wp_start_guidance(self, tour, start=0, step=1):
        """Guide through `tour`'s waypoints from index `start`, forwards
        (step 1) or turned around (step -1)."""
        self.wp_tour = tour
        self.wp_target = max(0, min(len(tour["points"]) - 1, start))
        self.wp_step = step
        self.wp_guiding = True
        self.hmi_close_all()
        self.hmi_car_centre()
        self._set_status("NAV: waypoint tour %s." % tour["name"])

    def wp_stop_guidance(self):
        self.wp_guiding = False
        if self.center_lon is not None:
            self._redraw()

    def wp_next(self, d=1):
        if self.wp_tour is None:
            return
        self.wp_target = max(0, min(len(self.wp_tour["points"]) - 1, self.wp_target + d * self.wp_step))
        if self.center_lon is not None:
            self._redraw()

    def wp_turn_around(self):
        self.wp_step = -self.wp_step
        if self.wp_tour is not None:
            self.wp_target = len(self.wp_tour["points"]) - 1 if self.wp_step < 0 else 0

    def wp_closest(self, tour):
        lon, lat = self.car_position()
        d = [rroute.dist_m(lon, lat, p["lon"], p["lat"]) for p in tour["points"]]
        return int(np.argmin(d)) if d else 0

    def _wp_guidance_step(self):
        """Advance to the next waypoint within WP_REACHED_M; the last one
        ends the tour."""
        if not self.wp_guiding or self.wp_tour is None:
            return
        pts = self.wp_tour["points"]
        tgt = pts[self.wp_target]
        lon, lat = self.car_position()
        if rroute.dist_m(lon, lat, tgt["lon"], tgt["lat"]) <= WP_REACHED_M:
            nxt = self.wp_target + self.wp_step
            if 0 <= nxt < len(pts):
                self.wp_target = nxt
            else:
                self.wp_guiding = False
                self.announce("You have reached the end of the waypoint tour.")
            if self.center_lon is not None:
                self._redraw()

    def _sim_after_move(self, now):
        dt = now - getattr(self, "_trip_t", now)
        self._trip_t = now
        if self.car_speed and 0 < dt < 1.0:
            self.trip["time_s"] += dt
            self.trip["dist_m"] += abs(self.car_speed) / 3.6 * dt
        if now - getattr(self, "_cluster_t", 0) > 0.1:
            self._cluster_t = now
            self._cluster_update()

    def _sim_frame(self):
        """Show the car at its live position without rebuilding the map:
        the marker moves, the map pans after it (when it follows the car)
        and turns with it heading up, until the next rebuild."""
        if self._redraw_state is not None:
            return          # a rebuild is under way: the old buffers stay as they are
        lon, lat = self._sim_pos
        x, y = self._to_canvas_nopan(lon, lat)
        delta = (self._target_rotation() - self.map_rotation + 180.0) % 360.0 - 180.0
        pan = None
        if getattr(self, "_follow_car", True):
            fx, fy = self.map_focus_px()
            self.pan_x, self.pan_y = pan = (fx - x, fy - y)
        car = self._car_marker(x, y) if fwm.available(self) else None
        self.canvas.set_car(car, (delta, x, y) if abs(delta) > 1e-6 else None, pan)
        if self._sim_redraw_job is None:
            self._sim_redraw_job = self.root.after(SIM_REDRAW_MS, self._sim_rebuild)

    def _sim_rebuild(self):
        """Make the car's live position the current position and redraw:
        the car keeps its place on screen (the map's centre point when it
        follows), the map turned for the orientation."""
        if self._sim_redraw_job is not None:
            try:
                self.root.after_cancel(self._sim_redraw_job)
            except tk.TclError:
                pass
        self._sim_redraw_job = None
        if self._sim_pos is None or self.center_lon is None:
            return
        w, h = max(self.canvas.winfo_width(), 1), max(self.canvas.winfo_height(), 1)
        x, y = self._to_canvas_nopan(*self._sim_pos)
        self.pan_x += x - w / 2.0
        self.pan_y += y - h / 2.0
        self.center_lon, self.center_lat = self._sim_pos
        self.map_rotation = self._target_rotation()
        if getattr(self, "_follow_car", True):
            self.pan_x, self.pan_y = self.home_pan()
        self._redraw()
        self._schedule_viewport_check()

    def _sim_arrival(self, force=False):
        """Reaching the next stopover takes it off the tour; reaching the
        destination ends guidance (SystemEvent_NAV_GUIDANCE_FINISHED)."""
        if not (self.hmi.guidance and self.hmi.destination):
            return
        lon, lat = self._sim_pos
        target = (self.hmi.stopovers or [self.hmi.destination])[0]
        if not force and hmi.lonlat_dist_km(lon, lat, target["lon"], target["lat"]) * 1000.0 > SIM_ARRIVE_M:
            return
        self.route = None          # the next leg's route replaces it
        if self.hmi.stopovers:
            self.hmi.stopovers.pop(0)
            self._set_status("NAV: stopover %s reached." % target["name"])
        else:
            self.hmi.guidance = False
            self._set_status("NAV: destination %s reached." % target["name"])
        self.hmi.save()
        self._sim_rebuild()
        self.hmi_route_changed()

    # ------------------------------------------------------------ guidance

    def car_position(self):
        """(lon, lat) of the car: its live position while driving."""
        if self._sim_pos is not None:
            return tuple(self._sim_pos)
        return self.center_lon, self.center_lat

    def route_along(self):
        return self._route_along

    def _get_router(self):
        if self.data is None or self.data.si_records is None:
            return None
        if self._router is None or self._router.data is not self.data:
            try:
                self._router = rroute.Router(self.data)
            except Exception:
                self._router = None
        return self._router

    def route_options(self):
        s = self.hmi.settings
        mode = {"Shortest": "shortest", "Most economic": "economic"}.get(s.get("route"), "fastest")
        return {"mode": mode, "avoid_motorways": bool(s.get("avoid_motorways")),
                "avoid_ferries": bool(s.get("avoid_ferries")), "avoid_tolls": bool(s.get("avoid_tolls"))}

    def hmi_route_changed(self, reroute=False, offer_alternatives=False):
        """Calculate the route again (on a worker thread) from the car via
        the stopovers to the destination; no route without guidance."""
        if not (self.hmi.guidance and self.hmi.destination) or self.data is None or self.center_lon is None:
            if self.route is not None:
                self.route = None
                if self.center_lon is not None:
                    self._redraw()
            return
        router = self._get_router()
        if router is None:
            self._set_status("NAV: route calculation needs the map data loaded.")
            return
        if self._route_busy:
            self._route_again = True
            return
        pts = ([self.car_position()] + [(e["lon"], e["lat"]) for e in self.hmi.stopovers]
               + [(self.hmi.destination["lon"], self.hmi.destination["lat"])])
        opts = self.route_options()
        router.set_blocks(set().union(*(b["keys"] for b in self.blocks)) if self.blocks else set(),
                          [p for b in self.blocks for p in b["points"]])
        self._route_busy = True
        t0 = time.time()

        alternatives = bool(offer_alternatives and self.hmi.settings.get("alt_routes") and fwm.available(self))

        def work(progress):
            if alternatives:
                out = []
                for mode in ("fastest", "shortest", "economic"):
                    r_ = router.route(pts, dict(opts, mode=mode))
                    if r_ is not None:
                        out.append((mode, r_))
                return out
            return router.route(pts, opts)

        def done(result, error):
            self._route_busy = False
            if alternatives and error is None and result:
                # three routes to choose from (drawn together)
                self.route_alternatives = result
                self.route = result[0][1]
                lon, lat = self.car_position()
                self._route_along = self.route.locate(lon, lat, 0.0, window_m=1e9)[0]
                if self.center_lon is not None:
                    self._redraw()
                fwm.alternative_routes(self)
                return
            if alternatives:
                result = None
            if error is not None or result is None:
                if not reroute:
                    self.route = None
                self._set_status("NAV: no route found%s." % (" (%s)" % error if error else ""))
            else:
                self.route = result
                lon, lat = self.car_position()
                self._route_along = result.locate(lon, lat, 0.0, window_m=1e9)[0]
                self._route_off_since = None
                self._set_status("NAV: route %s, %s (%.1f s)." % (
                    rroute.format_distance(result.length), rroute.format_duration(result.time),
                    time.time() - t0))
                self._refine_route(result, opts)
            if self.center_lon is not None:
                self._redraw()
            fwm.refresh_all(self) if fwm.available(self) else None
            if self._route_again:
                self._route_again = False
                self.hmi_route_changed()
        BackgroundTask(self.root, work, lambda msg: None, done).start()

    def _refine_route(self, route, opts):
        """Swap in the route on the detailed roads (Router.refine()) once it
        is ready, unless a newer route has replaced it meanwhile."""
        router = self._router
        if router is None or all(st.tg.layer == "mp0" for leg in route.legs for st in leg.steps):
            return
        self._route_refining = True

        def done(result, error):
            self._route_refining = False
            if error is not None or result is None or self.route is not route or result is route:
                return
            lon, lat = self.car_position()
            self.route = result
            self._route_along = result.locate(lon, lat, 0.0, window_m=1e9)[0]
            if self.center_lon is not None:
                self._redraw()
        BackgroundTask(self.root, lambda progress: router.refine(route, opts), lambda m: None, done).start()

    def hmi_pick_route(self, k):
        """One of the alternative routes becomes the route."""
        if not (0 <= k < len(self.route_alternatives)):
            return
        mode, r = self.route_alternatives[k]
        self.route_alternatives = []
        self.route = r
        lon, lat = self.car_position()
        self._route_along = r.locate(lon, lat, 0.0, window_m=1e9)[0]
        if self.center_lon is not None:
            self._redraw()
        self._refine_route(r, dict(self.route_options(), mode=mode))

    def hmi_block_ahead(self, length_m):
        """Congestion ahead: block the next `length_m` of the route and
        calculate a new route around it."""
        r = self.route
        if r is None:
            return False
        a0 = self._route_along
        keys, pts, name = r.stretch(a0, a0 + length_m)
        if len(keys) < 2:
            return False
        self.blocks.append({"name": name or "—", "length": length_m, "keys": keys, "points": pts})
        self.congestion_preview = None
        self.hmi_route_changed()
        return True

    def hmi_remove_block(self, k):
        if 0 <= k < len(self.blocks):
            del self.blocks[k]
            self.hmi_route_changed()
            if self.center_lon is not None:
                self._redraw()

    def wait_route(self, timeout=60.0):
        """Block (pumping Tk) until no route calculation runs (tests)."""
        end = time.time() + timeout
        while (self._route_busy or self._route_again or getattr(self, "_route_refining", False)) \
                and time.time() < end:
            self.root.update()
            time.sleep(0.02)

    def guidance_info(self):
        """What the guidance display shows: {"pictogram", "distance",
        "street", "dest"}. Without guidance the compass (Compass-NNN for the
        heading); off the route the arrow towards the next stop
        (Destination-NNN); else the next manoeuvre within
        GUIDANCE_FOLLOW_M, otherwise "Follow"."""
        def dir_name(prefix, deg):
            steps = ("000", "022", "045", "067", "090", "112", "135", "157",
                     "180", "202", "225", "247", "270", "292", "315", "337")
            return "%s-%s" % (prefix, steps[int(round((deg % 360) / 22.5)) % 16])
        if self.wp_guiding and self.wp_tour is not None and self.center_lon is not None:
            # waypoint guidance: the arrow towards the next waypoint
            lon, lat = self.car_position()
            tgt = self.wp_tour["points"][self.wp_target]
            b = rroute.bearing(lon, lat, tgt["lon"], tgt["lat"])
            n = len(self.wp_tour["points"])
            return {"pictogram": dir_name("Destination", b - self.car_heading),
                    "distance": rroute.dist_m(lon, lat, tgt["lon"], tgt["lat"]),
                    "street": "%d / %d" % (self.wp_target + 1, n), "dest": self.wp_tour["name"]}
        if not (self.hmi.guidance and self.hmi.destination) or self.center_lon is None:
            return {"pictogram": dir_name("Compass", self.car_heading), "distance": None,
                    "street": getattr(self, "road_info", {}).get("name", ""), "dest": ""}
        lon, lat = self.car_position()
        dest = self.hmi.destination
        target = (self.hmi.stopovers or [dest])[0]
        r = self.route
        off = r is None or self._route_off_since is not None
        if off:
            b = rroute.bearing(lon, lat, target["lon"], target["lat"])
            return {"pictogram": dir_name("Destination", b - self.car_heading),
                    "distance": rroute.dist_m(lon, lat, target["lon"], target["lat"]),
                    "street": target["name"], "dest": dest["name"]}
        along = self._route_along
        m = r.next_maneuver(along)
        if m is None:
            return {"pictogram": "Arrived", "distance": 0.0, "street": "", "dest": dest["name"]}
        d = m["at"] - along
        if d > GUIDANCE_FOLLOW_M:
            return {"pictogram": "Follow", "distance": d, "street": r.street_at(along), "dest": dest["name"]}
        return {"pictogram": m["pictogram"], "distance": d,
                "street": m["name"] or r.street_at(along), "dest": dest["name"],
                "lanes": list(m.get("lanes") or []) if d <= LANE_SHOW_M else [],
                "arms": list(m.get("arms") or [])}

    def _guidance_tick(self):
        try:
            self._guidance_step()
        except tk.TclError:
            return
        except Exception:
            pass
        self.root.after(250, self._guidance_tick)

    def _guidance_step(self):
        """Follow the car along the route: progress, leaving the route (a new
        route after ROUTE_REROUTE_S), and the guidance displays."""
        r = self.route
        if self.demo_active() and self._sim_job is None:
            # Demo mode: start the car along the route.
            self._sim_pos = list(self.car_position())
            self._follow_car = True
            self._sim_last = time.time()
            self._sim_job = self.root.after(SIM_TICK_MS, self._sim_tick)
        if r is not None and self.hmi.guidance and self.center_lon is not None:
            lon, lat = self.car_position()
            along, off = r.locate(lon, lat, self._route_along)
            if off <= ROUTE_OFF_M:
                self._route_along = along
                self._route_off_since = None
            elif self._route_off_since is None:
                self._route_off_since = time.time()
            elif time.time() - self._route_off_since > ROUTE_REROUTE_S and not self._route_busy:
                self._route_off_since = time.time()
                self.hmi_route_changed(reroute=True)
        self._update_road_info()
        self._wp_record_step()
        self._wp_guidance_step()
        self._announce_step()
        if self._split_screen is not None:
            self._split_screen.update()
        self._cluster_update()

    @staticmethod
    def announcement_text(m, dist, now=False):
        """The sentence for manoeuvre `m` at `dist` metres ("In 300 metres,
        turn right onto X" / "Now turn right")."""
        pic = m["pictogram"]
        if pic == "Arrived":
            return "You have reached your %s." % ("stopover" if m.get("stopover") else "destination")
        if pic.startswith("Roundabout"):
            a = m.get("angle", 0.0)
            way = ("straight on" if abs(a) < 25 else ("to the right" if a > 0 else "to the left")) \
                if abs(a) < 160 else "back the way you came"
            words = "at the roundabout, go %s" % way
        else:
            words = ANNOUNCE_WORDS.get(pic, "follow the road")
        onto = (" onto %s" % m["name"].title()) if m.get("name") else ""
        if now:
            return "Now %s%s." % (words, onto)
        d = int(round(dist / 50.0) * 50) if dist < 1000 else round(dist / 100.0) * 100
        unit = "%d metres" % d if d < 1000 else "%.1f kilometres" % (d / 1000.0)
        return "In %s, %s%s." % (unit, words, onto)

    def _announce_step(self):
        """Announce the next manoeuvre at ANNOUNCE_STAGES (Setup "Nav.
        announcements")."""
        r = self.route
        if r is None or not self.hmi.guidance or self.hmi.settings.get("announcements") == "Off":
            return
        along = self._route_along
        m = r.next_maneuver(along)
        if m is None:
            return
        d = m["at"] - along
        speed = r.speed_at(along)
        for k, (dist, min_speed) in enumerate(ANNOUNCE_STAGES):
            key = (round(m["at"]), k)
            if key in self._announced:
                continue
            if d <= dist and speed >= min_speed and (k == len(ANNOUNCE_STAGES) - 1 or d > ANNOUNCE_STAGES[-1][0]):
                self._announced.add(key)
                if k == len(ANNOUNCE_STAGES) - 1 or m["pictogram"] == "Arrived" and d <= 60:
                    text = self.announcement_text(m, d, now=True)
                else:
                    text = self.announcement_text(m, d)
                self.announce(text)
                break

    def announce(self, text):
        """Say `text` (Windows speech, in a background process) and show it."""
        self.last_announcement = text
        self._set_status("NAV: " + text)
        if not self.speak_enabled or os.name != "nt":
            return
        import subprocess
        try:
            if self._speech_proc is not None and self._speech_proc.poll() is None:
                self._speech_proc.terminate()
            cmd = ("Add-Type -AssemblyName System.Speech; "
                   "(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak('%s')" % text.replace("'", "''"))
            self._speech_proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError:
            self._speech_proc = None

    def _update_road_info(self):
        """The road the car is on (every 0.7 s, when it has moved): its name
        and its speed limit (km/h, 0 = none) for the way the car faces."""
        if self.center_lon is None or self.data is None:
            self.road_info = {"name": "", "limit": 0}
            return
        now = time.time()
        pos = self.car_position()
        last = getattr(self, "_road_info_at", None)
        if last and now - last[0] < 0.7:
            return
        if last and last[1] == pos and last[2] == round(self.car_heading):
            return
        self._road_info_at = (now, pos, round(self.car_heading))
        router = self._get_router()
        info = {"name": "", "limit": 0}
        if router is not None:
            try:
                hit = router.nearest(pos[0], pos[1], max_m=30.0)
            except Exception:
                hit = None
            if hit is not None:
                tg, i = hit[0], hit[1]
                pts = tg.points(i)
                fwd = True
                if len(pts) >= 2:
                    b = rroute.bearing(pts[0][0], pts[0][1], pts[-1][0], pts[-1][1])
                    fwd = abs((b - self.car_heading + 180.0) % 360.0 - 180.0) <= 90.0
                lim = tg.speed_lr[i] if fwd else tg.speed_rl[i]
                info = {"name": tg.name(i), "limit": int(lim) if lim and lim < 250 else 0}
        self.road_info = info

    def _cluster_update(self, force=False):
        """The instrument cluster (fwm.cluster_image()) above the checkbox
        rows: the cluster photo with the guidance display in its middle
        screen."""
        lab = getattr(self, "cluster_label", None)
        if lab is None:
            return
        if not fwm.available(self) or not self.cluster_var.get():
            if lab.winfo_ismapped():
                lab.pack_forget()
            self._cluster_key = None
            return
        # The unit off (no map yet): the cluster's screen stays dark. On: the
        # compass for the car's heading, or the guidance display.
        info = self.guidance_info() if self.center_lon is not None else None
        gauges = self.cluster_gauges()
        trip_page = self.cluster_page == "trip" and self.center_lon is not None
        if trip_page:
            info = {"trip": round(self.trip["time_s"] / 30), "km": round(self.trip["dist_m"] / 100)}
        key = (tuple(sorted((k, str(v if not isinstance(v, float) else round(v / 10)))
                            for k, v in info.items())) if info else None, self.hmi_fw.skin_name,
               round(gauges["speed"]), int(gauges["rpm"] // 50))
        if not lab.winfo_ismapped():
            lab.pack(after=self._cluster_anchor, pady=(0, 4))     # centred horizontally
            force = True
        if not force and key == self._cluster_key:
            return
        self._cluster_key = key
        img = fwm.cluster_image(self, info, width=CLUSTER_WIDTH_PX, background=SEARCH_PANEL_BG, gauges=gauges,
                                screen_img=fwm.trip_canvas(self, self.trip) if trip_page else None)
        self._cluster_img = img
        photo = ImageTk.PhotoImage(img)
        lab.configure(image=photo)
        lab.image = photo

    def cluster_next_page(self):
        """Click on the cluster: navigation <-> trip computer."""
        self.cluster_page = "trip" if self.cluster_page == "nav" else "nav"
        self._cluster_update(force=True)

    def trip_reset(self):
        self.trip = {"time_s": 0.0, "dist_m": 0.0}
        self._cluster_update(force=True)

    def cluster_gauges(self):
        """The cluster's needles: {"speed": mph (the dial is in mph), "rpm"}
        from the simulated car; 0 with the unit off."""
        if self.center_lon is None:
            return {"speed": 0.0, "rpm": 0.0}
        v = abs(self.car_speed)
        lo = 0.0
        rpm = IDLE_RPM
        if v > 0.5:
            for hi in GEAR_TOP_KMH:
                if v <= hi:
                    rpm = 1200.0 + (v - lo) / (hi - lo) * 2600.0
                    break
                lo = hi
            else:
                rpm = 3800.0
        return {"speed": v / 1.609344, "rpm": rpm}

    def _split_screen_watch(self):
        """Show the split screen (Setup Map "Split-screen") with the map."""
        want = (fwm.available(self) and self.center_lon is not None and self.hmi.settings.get("split_screen")
                and fwm.map_bar_open(self) and not any(not getattr(w, "is_map_bar", False)
                                                       for w in self.hmi_widgets))
        if want and self._split_screen is None:
            self._split_screen = fwm.SplitScreen(self)
        elif not want and self._split_screen is not None and not self.hmi.settings.get("split_screen"):
            self._split_screen.destroy()
            self._split_screen = None

    def hmi_split_screen_changed(self):
        self._split_screen_watch()

    # ------------------------------------------------------- Map/GPS joystick

    def _joystick_spec(self):
        if not (self.joystick_var.get() and fwm.available(self)) or self.center_lon is None:
            return None
        return fwm.joystick_spec(self, getattr(self, "map_focus_screen", fwm.MAP_SCREEN))

    def _joy_press(self, event, spec):
        """A press with the joystick on: on the graticule it grabs it (the
        map scrolls while it is held off centre); elsewhere it is a touch
        and the map does not move (WMap$MouseInputHandler.mousePressed)."""
        w, h = max(self.canvas.winfo_width(), 1), max(self.canvas.winfo_height(), 1)
        sx, sy = w / 800.0, h / 480.0
        fx, fy = self.map_focus_px()
        gw, gh = spec["size"]
        if abs(event.x - fx) <= gw * sx / 2.0 and abs(event.y - fy) <= gh * sy / 2.0:
            self._joy = {"start": (event.x, event.y), "off": [0.0, 0.0], "spec": spec, "t": time.time()}
            self._joy_refresh()
            self.root.after(SIM_TICK_MS, self._joy_tick)
        else:
            self._joy_click = (event.x, event.y)

    def _joy_move(self, event):
        joy = self._joy
        w, h = max(self.canvas.winfo_width(), 1), max(self.canvas.winfo_height(), 1)
        mx, my = joy["spec"]["max"]
        dx = (event.x - joy["start"][0]) * 800.0 / w
        dy = (event.y - joy["start"][1]) * 480.0 / h
        joy["off"] = [max(-mx, min(mx, dx)), max(-my, min(my, dy))]
        self._joy_refresh()

    def _joy_tick(self):
        """While the graticule is held outside the neutral box, scroll the
        map that way at the WMap's speed factors."""
        joy = self._joy
        if joy is None:
            return
        now = time.time()
        dt = min(0.2, now - joy["t"])
        joy["t"] = now
        spec = joy["spec"]
        w, h = max(self.canvas.winfo_width(), 1), max(self.canvas.winfo_height(), 1)
        moved = False
        for axis, size in ((0, w / 800.0), (1, h / 480.0)):
            off, neutral, mx = joy["off"][axis], spec["neutral"][axis], spec["max"][axis]
            if abs(off) > neutral:
                frac = 1.0 if mx <= neutral else min(1.0, (abs(off) - neutral) / float(mx - neutral))
                step = math.copysign(spec["speed"][axis] * frac * size * dt, off)
                if axis == 0:
                    self.pan_x -= step
                else:
                    self.pan_y -= step
                moved = True
        if moved:
            self._follow_car = False
            self.canvas.set_pan(self.pan_x, self.pan_y)
            self._schedule_viewport_check()
        self.root.after(SIM_TICK_MS, self._joy_tick)

    def _joy_release(self):
        """Released: the graticule goes back to the centre (TimeoutCenter)
        and the map is redrawn where it stopped."""
        spec = self._joy["spec"]
        self._joy = None
        self.root.after(max(1, int(spec.get("timeout") or 1)), self._joy_refresh)
        self._redraw()
        self._schedule_viewport_check()

    def _joy_refresh(self):
        ov = getattr(self, "_map_gps_overlay", None)
        if ov is not None and ov.winfo_exists():
            ov.refresh_extra()

    def hmi_map_option_changed(self):
        if self.data is not None and self.center_lon is not None:
            self._redraw()

    def hmi_apply_day_night(self):
        name = hmi.day_night_palette(self.hmi.settings.get("day_night", "Day"))
        if name in PALETTE_NAMES and name != self.palette_var.get():
            self.palette_var.set(name)
            self._on_palette_changed()

    def _map_bar_watch(self):
        try:
            if fwm.available(self) and getattr(self, "_fw_palettes_for", None) is not self.hmi_fw:
                # The map colours of the firmware just read (mapconfig XMLs).
                self._fw_palettes_for = self.hmi_fw
                if load_firmware_palettes(self.hmi_fw.fw) and self.palette_var.get() in ("Day", "Night"):
                    self._on_palette_changed()
                global BLOCKED_ROAD_COLOR
                BLOCKED_ROAD_COLOR = self.hmi_fw.fw.map_config("day").get("Highlight/BlockedRoad/color",
                                                                          BLOCKED_ROAD_COLOR)
            if fwm.available(self) and self.center_lon is not None:
                # Keep a map that sits on its centre point there when that
                # point moves (firmware just read, canvas resized).
                hp = self.home_pan()
                last = getattr(self, "_last_home_pan", (0.0, 0.0))
                if (getattr(self, "_drag_start", None) is None
                        and abs(self.pan_x - last[0]) <= 1 and abs(self.pan_y - last[1]) <= 1
                        and (abs(hp[0] - last[0]) > 1 or abs(hp[1] - last[1]) > 1)):
                    self.pan_x, self.pan_y = hp
                    self._redraw()
                self._last_home_pan = hp
            if (fwm.available(self) and self.center_lon is not None and not self._map_bar_hidden
                    and not self.hmi_widgets and not self.busy):
                fwm.MapBar(self)
            self._split_screen_watch()
        except tk.TclError:
            return
        self.root.after(700, self._map_bar_watch)

    def hmi_skin_name(self):
        """Firmware menu skin for the current palette: the Night dropdown's
        choice with the Night palette, else the Day one."""
        night = getattr(self, "palette_var", None) is not None and self.palette_var.get() == "Night"
        return (self.skin_night_var if night else self.skin_day_var).get()

    def hmi_apply_skin(self):
        self.hmi.settings["skin_day"] = self.skin_day_var.get()
        self.hmi.settings["skin_night"] = self.skin_night_var.get()
        self.hmi.save()
        if fwm.available(self):
            self.hmi_fw.set_skin(self.hmi_skin_name())
            fwm.refresh_all(self)

    def hmi_display_off(self):
        self.hmi_close_all()
        if fwm.available(self):
            fwm.blank_screen(self)
        else:
            hmi.DisplayOffOverlay(self)

    def hmi_about_text(self):
        return ("%s\n\nRead-only viewer for reverse-engineered VW RNS510 navigation map data. "
                "Menus follow the head unit's own HMI (firmware 1500).\n\n"
                "NAV: navigation menu. MAP: map / map control bar. TRAFFIC: traffic messages. "
                "SETUP: settings. Right knob: zoom. Left knob: power." % APP_TITLE)

    # -------------------------------------------------------------- state

    def _set_status(self, text):
        self.status_var.set(text)

    def _set_controls_enabled(self, enabled):
        state = "normal" if enabled else "disabled"
        for w in getattr(self, "_controls", []):
            try:
                w.configure(state=state)
            except tk.TclError:
                pass

    def _refresh_last_iso_button(self):
        """Keeps load_last_iso_btn (built in _build_widgets()) in sync with
        self.last_iso_path and self.busy. Deliberately NOT routed through
        _set_controls_enabled()/self._controls -- unlike those (which only
        make sense once an ISO is already open), this button's whole point
        is to work from the very first launch, before self.data exists."""
        enabled = bool(self.last_iso_path) and not self.busy
        self.load_last_iso_btn.configure(state="normal" if enabled else "disabled")

    def _begin_busy(self, msg):
        self.busy = True
        self._set_controls_enabled(False)
        self._refresh_last_iso_button()
        self._set_status(msg)
        self.progress.start(12)

    def _end_busy(self):
        self.busy = False
        self.progress.stop()
        self._set_controls_enabled(self.data is not None)
        self._refresh_last_iso_button()

    # ------------------------------------------------------------- actions

    def on_power_button(self):
        """The left hardware knob (see _bezel_hotspot_at()/_build_widgets()'s
        own comment), a later session's user's explicit request: "make the
        left volume knob be clickable and act as a power button. clicking
        the power button must show on the canvas the boot screen image
        and then start loading the files and the map, as soon as
        everything needed loads, show the map in the centre of sofia."

        Reads whatever path is currently in self.iso_path_var (written
        there by on_open_iso()/on_load_last_iso()/direct typing -- neither
        of those loads anything themselves any more), puts the boot
        screen up on the canvas via MapGLFrame.show_splash() (see its own
        docstring -- replaces the normal map rendering entirely, not an
        overlay on top of it), then starts the real load
        (_open_iso_path()), which jumps to Sofia once it succeeds. The
        splash is dismissed automatically the moment that jump's own
        first real redraw happens (MapGLFrame.set_render_data()'s own
        comment) -- this method never needs to clear it itself, including
        on failure (an error dialog over a frozen boot screen is an
        honest reflection of "it didn't come up", not a bug to hide)."""
        if self.busy:
            return
        path = self.iso_path_var.get().strip()
        if not path:
            messagebox.showinfo(
                "Power", "No ISO path set yet.\nUse File > Open Map ISO... or Load Last ISO "
                         "(or type/paste a path directly) to set one, then press power again.")
            return
        if not os.path.isfile(path):
            messagebox.showerror("Power", "ISO not found:\n%s" % path)
            return
        try:
            boot_img = Image.open(BOOT_SCREEN_PATH)
            boot_img.load()
        except Exception as e:
            self._set_status("Power: boot screen image unavailable (%s) -- loading anyway." % e)
        else:
            self.canvas.show_splash(boot_img)
        self._open_iso_path(path)

    def on_open_iso(self):
        """File > Open Map ISO... -- a later session, user's explicit
        request: this no longer loads anything itself, it only WRITES the
        picked path into self.iso_path_var (the text field next to it).
        Press the power button (on_power_button(), the left hardware
        knob) to actually load it -- see that method's own docstring for
        why."""
        if self.busy:
            return
        path = filedialog.askopenfilename(
            title="Open Map ISO",
            filetypes=[("ISO images", "*.iso *.ISO"), ("All files", "*.*")],
        )
        if not path:
            return
        self.iso_path_var.set(path)
        self._set_status("ISO path set. Press the power button (left knob) to load it.")

    def on_load_last_iso(self):
        """"Load last ISO" pill button / File > Load Last ISO -- same
        change as on_open_iso(): just writes self.last_iso_path into the
        text field, doesn't load anything itself any more."""
        if self.busy:
            return
        if not self.last_iso_path:
            messagebox.showinfo("Load Last ISO", "No previously-opened ISO is remembered yet.\n"
                                                   "Use File > Open Map ISO... first.")
            return
        if not os.path.isfile(self.last_iso_path):
            messagebox.showerror("Load Last ISO", "The remembered ISO is no longer there:\n%s" % self.last_iso_path)
            return
        self.iso_path_var.set(self.last_iso_path)
        self._set_status("ISO path set to the last-used one. Press the power button (left knob) to load it.")

    def _open_iso_path(self, path):
        """The actual load -- ONLY ever called by on_power_button() now (a
        later session, user's explicit request: on_open_iso()/
        on_load_last_iso() just populate the text field, see their own
        docstrings). Once this succeeds, jumps straight to Sofia so a
        power-on always ends with a real map on screen, matching the real
        unit's own "press power, see the boot screen, then the map comes
        up" sequence -- on_power_button() is the one that puts the boot
        screen up in the first place; this method doesn't know about it
        (MapGLFrame.set_render_data() dismisses it automatically the
        moment this chain's first real _redraw() happens, see that
        method's own comment)."""
        if self.data is not None:
            self.data.close()
        self.data = MapData(path)
        # A previous ISO's picked points reference layer/tile_id numbering
        # from a completely different disc -- clear them on a fresh Open,
        # same reasoning as why tile_caches/covered_bbox aren't carried
        # over either.
        self.on_clear_points()
        self._begin_busy("Loading %s ..." % path)

        def do_load(progress):
            self.data.load(progress=progress)
            return path

        def done(result, error):
            self._end_busy()
            if error:
                messagebox.showerror("Open failed", str(error))
                self._set_status("Failed to open ISO: %s" % error)
                self.data = None
                return
            # Remember this ISO for next launch's "Load last ISO" (saved
            # only on a CONFIRMED-working open, never on the mere attempt
            # above -- a bad/corrupt path should never become "the
            # remembered one").
            self.last_iso_path = result
            _save_last_iso_path(result)
            self._refresh_last_iso_button()
            n_tiles = sum(self.data.directories[l]["num_tiles"] for l in FAST_LAYERS)
            n_resolved = sum(len(self.data.geo_indexes[l]) for l in FAST_LAYERS)
            self.iso_label.config(text="Loaded: %s  [%d/%d overview-to-neighborhood tiles ready, %d cities]" % (
                result, n_resolved, n_tiles, self.data.cty_cache.record_count))
            self._set_status("Ready -- jumping to Sofia...")
            self._set_controls_enabled(True)
            self._start_heavy_layer_load()
            self._start_poi_load()
            self._start_bbox_index_load()
            # "As soon as everything needed loads, show the map in the
            # centre of Sofia" (user's explicit request): "everything
            # needed" is the fast layers + road/city caches above --
            # mp0/POIs/the bbox index (just kicked off) are genuinely
            # progressive background enhancements by this whole app's
            # existing design (the user can already search/pan/zoom while
            # those finish), not something a first view needs to wait on.
            self._jump_to(SOFIA_LON, SOFIA_LAT)

        BackgroundTask(self.root, do_load, self._set_status, done).start()

    def _start_poi_load(self):
        """Kick off POI.DB3 extraction + decode in its OWN background
        BackgroundTask (README §10 "v19 -> v20"), same deferred pattern as
        _start_heavy_layer_load() above -- the user can search/pan/zoom
        the whole time this runs. On success, immediately redraws so any
        already-open view gains its POI dots right away, with no user
        action needed."""
        self.poi_status_var.set("Loading real POI database in the background...")

        def do_load(progress):
            return self.data.load_poi_data(progress=progress)

        def done(result, error):
            if error:
                self.poi_status_var.set("POI data unavailable (%s)." % error)
                return
            n = len(self.data.poi_cache["poi_id"]) if self.data.poi_cache else 0
            self.poi_status_var.set("%d real POIs ready." % n)
            self.root.after(4000, lambda: self.poi_status_var.set(""))
            self._redraw()

        BackgroundTask(self.root, do_load, lambda msg: self.poi_status_var.set(msg), done).start()

    def on_load_sirius(self):
        """File > Load Sirius POIs... -- lets the user pick a real
        `SIRIUS.DB3` file directly off disk (a factory SWL/firmware disc's
        own file, see MapData.load_sirius_data()'s docstring), unlike
        `on_open_iso()` this is a plain file, not an ISO to mount. Requires
        a map ISO already open (self.data must exist -- there'd be nothing
        to render the POIs onto otherwise); runs the decode in its own
        BackgroundTask, same deferred pattern as _start_poi_load()."""
        if self.busy:
            return
        if self.data is None:
            messagebox.showinfo("Load Sirius POIs", "Open a map ISO first (File > Open Map ISO...).")
            return
        path = filedialog.askopenfilename(
            title="Load Sirius POIs",
            filetypes=[("Sirius database", "*.db3 *.DB3"), ("All files", "*.*")],
        )
        if not path:
            return

        self.sirius_status_var.set("Loading Sirius POI database in the background...")

        def do_load(progress):
            return self.data.load_sirius_data(path, progress=progress)

        def done(result, error):
            if error:
                self.sirius_status_var.set("Sirius POI data unavailable (%s)." % error)
                messagebox.showerror("Load Sirius POIs failed", str(error))
                return
            n = len(self.data.sirius_cache["poi_id"]) if self.data.sirius_cache else 0
            self.sirius_status_var.set("%d real Sirius POIs ready." % n)
            self.root.after(4000, lambda: self.sirius_status_var.set(""))
            self._redraw()

        BackgroundTask(self.root, do_load, lambda msg: self.sirius_status_var.set(msg), done).start()

    def on_open_firmware_iso(self):
        """File > Open Firmware ISO (real screen shape)... -- lets the user
        pick a real factory SWL/firmware disc ISO (a completely separate
        disc family from the map ISO, see research/swl_5238_reader.py) and
        reads its own real screen resolution DIRECTLY out of it, live, no
        hardcoding: `rns510_iso.find_file()` walks the disc's own real
        directory tree looking for `FHDD*.FLI` (works across this disc
        family's genuinely different per-market folder layouts -- EU discs
        share one path, North America discs use a different one per project
        variant, see find_file()'s own docstring), reads it directly via
        `open_file_ref()`'s byte-range (no extraction to disk, same
        direct-from-ISO pattern the map ISO already uses throughout this
        file), then `swl_5238_reader.find_screen_resolution()` scans those
        real bytes for the firmware's own actual Java UI widget/Rectangle
        bounds strings. Once found, `self.firmware_resolution` is set and
        `_apply_screen_aspect_ratio()` reshapes the on-screen canvas to
        that EXACT real aspect ratio -- entirely dynamic; a different
        firmware build with a different real resolution would be picked up
        automatically, nothing here assumes any particular value."""
        if self.busy:
            return
        path = filedialog.askopenfilename(
            title="Open Firmware ISO",
            filetypes=[("ISO images", "*.iso *.ISO"), ("All files", "*.*")],
        )
        if not path:
            return

        self._begin_busy("Reading real screen resolution from firmware ISO...")

        def do_load(progress):
            iso = riso.open_tolerant(path)
            try:
                if progress:
                    progress("Locating FHDD*.FLI in the firmware ISO's own directory tree...")
                iso_path = riso.find_file(iso, "FHDD*.FLI")
                if iso_path is None:
                    raise ValueError("No FHDD*.FLI found anywhere on this disc -- not a recognized firmware ISO?")
                ref = riso.open_file_ref(iso, iso_path, path)
            finally:
                iso.close()
            if progress:
                progress("Scanning %s (%.1f MB) for real screen-resolution strings..." % (iso_path, ref.length / 1e6))
            with open(ref.image_path, "rb") as f:
                f.seek(ref.offset)
                fli_bytes = f.read(ref.length)
            return swlfw.find_screen_resolution(fli_bytes), iso_path

        def done(result, error):
            self._end_busy()
            if error:
                messagebox.showerror("Open Firmware ISO failed", str(error))
                self._set_status("Failed to read firmware ISO: %s" % error)
                return
            resolution, iso_path = result
            if resolution is None:
                messagebox.showinfo(
                    "Open Firmware ISO",
                    "Found %s but no real screen-resolution string was found in it." % iso_path)
                self._set_status("Firmware ISO opened, but no resolution string found.")
                return
            self.firmware_resolution = resolution
            self._apply_screen_aspect_ratio()
            self._set_status(
                "Real screen resolution read from firmware (%s): %d x %d." % (iso_path, resolution[0], resolution[1]))

        BackgroundTask(self.root, do_load, self._set_status, done).start()

    def _start_bbox_index_load(self):
        """Kick off FAST_LAYERS' bbox-index build (README §8 item 3, "true
        tile bounding boxes") in its OWN background BackgroundTask, same
        deferred pattern as _start_poi_load()/_start_heavy_layer_load()
        above -- the user can search/pan/zoom the whole time this runs
        (typically tens of seconds, much cheaper than mp0's own bbox
        index, which load_heavy_layer() builds separately as its own
        tail step -- see that method's docstring). On success, re-checks
        the current viewport so any tile tile_ids_in_bbox()'s new UNION
        test newly qualifies gets folded in right away, with no user
        action needed -- same reasoning as _start_heavy_layer_load()'s
        own post-success refresh."""
        self.bbox_status_var.set("Refining tile boundaries in the background...")

        def do_load(progress):
            return self.data.load_bbox_indexes(progress=progress)

        def done(result, error):
            if error:
                self.bbox_status_var.set("Tile-boundary refinement unavailable (%s)." % error)
                return
            self.bbox_status_var.set("Tile boundaries refined.")
            self.root.after(4000, lambda: self.bbox_status_var.set(""))
            self._maybe_reload_viewport(force=True)

        BackgroundTask(self.root, do_load, lambda msg: self.bbox_status_var.set(msg), done).start()

    def _start_heavy_layer_load(self):
        """Kick off HEAVY_LAYER ("mp0", street-level detail) extraction +
        geo-index build in its OWN background BackgroundTask, separate from
        the busy/controls-disabling one "Open Map ISO" itself used -- the
        user can search/pan/zoom (using mg4-mg1) the whole time this runs.
        Shows a subtle status-bar note while it's in progress and clears it
        a few seconds after it finishes; on success, immediately re-checks
        the current viewport so an already-close-zoomed view upgrades to
        mp0 automatically the moment it's ready, with no user action
        needed (README §10)."""
        self.mp0_status_var.set("Loading detailed street-level roads in the background...")

        def do_load(progress):
            return self.data.load_heavy_layer(progress=progress)

        def done(result, error):
            if error:
                self.mp0_status_var.set(
                    "Street-level detail unavailable (%s) -- using neighborhood-level "
                    "detail instead." % error)
                return
            self.mp0_status_var.set("Detailed street-level roads ready.")
            self.root.after(4000, lambda: self.mp0_status_var.set(""))
            # Upgrade the current view right away if it's now eligible for
            # mp0 (e.g. the user is already zoomed in close and was seeing
            # the mg1 fallback) -- otherwise the ordinary pan/zoom debounce
            # would only pick this up on the NEXT pan/zoom.
            self._maybe_reload_viewport(force=True)

        BackgroundTask(self.root, do_load, lambda msg: self.mp0_status_var.set(msg), done).start()

    def on_search_address(self):
        """"Address" search box -- roads + cities only (MapData.
        search_address()). Replaces the old unified on_search(); see the
        "2 SEPARATE search boxes" comment in _build_widgets() for why."""
        if self.busy or self.data is None:
            return
        query = self.search_var.get().strip()
        if not query:
            return
        m = TMC_QUERY_RE.match(query)
        if m:
            self._search_tmc_location(m.group(1).upper(), int(m.group(2)))
            return
        self._last_query = query
        self._begin_busy("Searching addresses for %r ..." % query)

        def do_search(progress):
            return self.data.search_address(query, limit=40)

        def done(result, error):
            self._end_busy()
            if error:
                messagebox.showerror("Search failed", str(error))
                return
            hits, road_total, city_total = result
            self.search_results = hits
            self.results_list.delete(0, "end")
            for h in hits:
                self.results_list.insert("end", h.label())
            self._set_status(
                "Address search: %d result(s) shown (%d road match(es) of %d total, "
                "%d city match(es) of %d total). Double-click a result to jump there." % (
                    len(hits), sum(1 for h in hits if h.kind == "road"), road_total,
                    sum(1 for h in hits if h.kind == "city"), city_total))

        BackgroundTask(self.root, do_search, self._set_status, done).start()

    def _search_tmc_location(self, code, number):
        """Address search for a TMC location ("801 3209"): walk its segment
        chains, highlight them and jump to the middle of the stretch."""
        self._begin_busy("Looking up TMC location %s %d ..." % (code, number))
        data = self.data

        def lookup(progress):
            return data.tmc_location_polylines(code, number)

        def done(lines, error):
            self._end_busy()
            if error or not lines:
                self._set_status(
                    "TMC location %s %d: not found (or the detailed road layer is still loading)." % (code, number))
                return
            self.tmc_highlight = lines
            self.tmc_highlight_label = "TMC location %s %d" % (code, number)
            lons = [p[0] for line in lines for p in line]
            lats = [p[1] for line in lines for p in line]
            clat = (min(lats) + max(lats)) / 2
            extent_m = max((max(lons) - min(lons)) * math.cos(math.radians(clat)),
                           max(lats) - min(lats)) * rdn.METERS_PER_DEG_LAT
            span = max(max(lons) - min(lons), max(lats) - min(lats)) * 0.75
            self._jump_to((min(lons) + max(lons)) / 2, clat,
                          span_deg=max(span, TMC_MIN_JUMP_SPAN_DEG),
                          zoom_span_m=max(extent_m * 1.6, TMC_MIN_ZOOM_SPAN_M))
            self._set_status("TMC location %s %d: %d road segment(s) highlighted." % (code, number, len(lines)))

        BackgroundTask(self.root, lookup, self._set_status, done).start()

    def on_search_poi(self):
        """"POI" search box -- regular POIs + Sirius POIs only (MapData.
        search_all_pois())."""
        if self.busy or self.data is None:
            return
        query = self.poi_search_var.get().strip()
        if not query:
            return
        self._last_query = query
        self._begin_busy("Searching POIs for %r ..." % query)

        def do_search(progress):
            return self.data.search_all_pois(query, limit=40)

        def done(result, error):
            self._end_busy()
            if error:
                messagebox.showerror("Search failed", str(error))
                return
            hits, poi_total, sirius_total = result
            self.search_results = hits
            self.results_list.delete(0, "end")
            for h in hits:
                self.results_list.insert("end", h.label())
            self._set_status(
                "POI search: %d result(s) shown (%d POI match(es) of %d total, "
                "%d Sirius match(es) of %d total). Double-click a result to jump there." % (
                    len(hits), sum(1 for h in hits if h.kind == "poi"), poi_total,
                    sum(1 for h in hits if h.kind == "sirius"), sirius_total))

        BackgroundTask(self.root, do_search, self._set_status, done).start()

    def on_go_to_result(self):
        sel = self.results_list.curselection()
        if not sel:
            return
        hit = self.search_results[sel[0]]
        self._update_breadcrumb_from_hit(hit)
        self._jump_to(hit.lon, hit.lat, span_deg=hit.jump_span_deg(DEFAULT_JUMP_SPAN_DEG))
        if hit.kind == "road":
            # Nearby-streets lookup (eeu.iof/.il, MapData.nearby_streets_
            # for_point()) only needs rd_cache/search_project -- both
            # already resident, independent of the async tile load
            # _jump_to() just kicked off -- so this runs synchronously,
            # right here, rather than racing _jump_to()'s own done()
            # callback for the status bar. Previously this lookup only
            # fired after a map click (on_canvas_click's point-pick path);
            # a road SEARCH result jump never surfaced it even though the
            # data was equally available. Silent no-op if this road isn't
            # near a real eeu.iof anchor -- same "bonus enrichment" design
            # as the click path, see _append_nearby_streets_row()'s own
            # docstring.
            self._append_nearby_streets_row(hit.lon, hit.lat)

    def on_go_to_coords(self):
        try:
            lon = float(self.lon_var.get())
            lat = float(self.lat_var.get())
        except ValueError:
            messagebox.showerror("Invalid input", "Longitude/Latitude must be numbers.")
            return
        self._update_breadcrumb_coords(lon, lat)
        self._jump_to(lon, lat)

    def _jump_to(self, lon, lat, span_deg=None, zoom_span_m=None):
        """Load the area around (lon, lat) and centre the map there, at
        DEFAULT_ZOOM_SPAN_M unless `zoom_span_m` asks for another zoom."""
        if self.busy or self.data is None:
            return
        if span_deg is None:
            span_deg = DEFAULT_JUMP_SPAN_DEG
        lon_min, lon_max = lon - span_deg, lon + span_deg
        lat_min, lat_max = lat - span_deg, lat + span_deg
        self._begin_busy("Loading map area near (%.5f, %.5f) ..." % (lon, lat))

        # The real post-auto-fit scale (App._initial_scale()) isn't known
        # until AFTER the load returns (it's fit to the loaded features' own
        # bounding box) -- estimate a reasonable starting scale from the
        # requested span so ensure_area_loaded() picks a sensible cumulative
        # layer set for the first paint, same chicken-and-egg workaround v3
        # used (README §10 "v2 -> v3"'s App._estimate_scale_for_span()).
        # (Details: wiki Map Viewer Tool.)
        est_scale = self._estimate_scale_for_span(span_deg)

        # Same cross-thread-Tk-call class of bug as `est_scale` above:
        # `_get_allowed_layers()` reads each layer checkbox's `tk.BooleanVar`
        # and `connected_roads_var.get()` reads another -- both are Tk
        # `Variable.get()` calls, which are just as unsafe to make from the
        # worker thread as a `winfo_*()` call. Evaluated here, on the main
        # thread, for the same reason.
        # Layers for the zoom the jump will end at (real zoom layers), not
        # the current one -- otherwise a wide-to-close jump loads the coarse
        # layer over the whole area first, then reloads.
        allowed_layers = self._get_allowed_layers(scale_for_zoom_span_m(
            zoom_span_m or DEFAULT_ZOOM_SPAN_M, max(self.canvas.winfo_width(), 1),
            max(self.canvas.winfo_height(), 1)))
        want_adjacency = self.connected_roads_var.get()
        # "Show predicted divided" checkbox was removed (a later session,
        # user's explicit request) -- always False now, kept as a real
        # parameter (not deleted outright) since MapData.ensure_area_
        # loaded()/decode_tile() still accept it for the few standalone
        # debug readers that use it directly (get_tile_seg_prediction()),
        # independent of this UI.
        want_seg_predict = False

        # Read on the main thread (Tk variables); the worker only uses it.
        plan_key = self._current_plan_key()

        def do_load_area(progress):
            result = self.data.ensure_area_loaded(
                lon_min, lon_max, lat_min, lat_max, est_scale, progress=progress,
                allowed_layers=allowed_layers, want_adjacency=want_adjacency,
                want_seg_predict=want_seg_predict)
            self._warm_render_plans(result["features"], plan_key)
            return result

        def done(result, error):
            self._end_busy()
            if error:
                messagebox.showerror("Load area failed", str(error))
                return
            self.center_lon, self.center_lat = lon, lat
            if self._sim_pos is not None:
                self._sim_pos = [lon, lat]       # the car is put down here
            self._follow_car = True
            self.map_rotation = self._target_rotation()
            self.pan_x, self.pan_y = self.home_pan()
            self.features = result["features"]
            # README §10 "v17 -> v18", user's explicit request: a jump opens
            # at the fixed DEFAULT_ZOOM_SPAN_M (5km) level, not auto-fit to
            # whatever bbox this jump's own decoded features happened to
            # have (the old App._initial_scale() behavior -- still used
            # elsewhere for test/ground-truth framing, just not here).
            self.scale = scale_for_zoom_span_m(
                zoom_span_m or DEFAULT_ZOOM_SPAN_M, self.canvas.winfo_width(), self.canvas.winfo_height())
            self._redraw()
            n_points, n_named = _count_points_and_named_runs(self.features)
            n_tiles = sum(len(ids) for ids in result["tile_ids"].values())
            self._set_status(
                "Loaded %d tile(s) across %d layer(s) near (%.5f, %.5f): %d road features "
                "(%d named segment runs), %d total vertices. Drag to pan, scroll to zoom." % (
                    n_tiles, len(result["layers"]), lon, lat, len(self.features), n_named, n_points))
            # mp0 may finish building in the background after this initial
            # load returns -- re-check right away so the view folds in mp0's
            # points immediately, not just on the next pan/zoom.
            self._maybe_reload_viewport(force=True)

        BackgroundTask(self.root, do_load_area, self._set_status, done).start()

    def _estimate_scale_for_span(self, span_deg):
        """Rough pixels/degree estimate for a "jump to X" span, used only to
        pick a reasonable starting cumulative layer set (layers_for_scale())
        for the FIRST ensure_area_loaded() call of a jump -- before any
        tiles are decoded, the real auto-fit scale (_initial_scale(), fit to
        the loaded features' own bounding box) isn't known yet. Mirrors
        _initial_scale()'s own "fill ~45% of the smaller canvas dimension"
        formula, just against the requested span instead of a real decoded
        bounding box. Any mismatch against the real post-load scale is
        corrected by the _maybe_reload_viewport(force=True) call right after
        (see _jump_to's done())."""
        w = max(self.canvas.winfo_width(), 200)
        h = max(self.canvas.winfo_height(), 200)
        return 0.45 * min(w, h) / max(span_deg, 1e-6)

    def _initial_scale(self, features, span_deg):
        """Pick pixels/degree so the loaded area roughly fills the canvas
        on first draw -- based on the actual loaded features' bounding box
        when available, falling back to the requested jump span otherwise
        (e.g. a city jump into an area with very sparse/no decoded roads).

        Ignores points further than `outlier_limit` from the center when
        computing that bounding box. Found necessary during this session's
        own real-ISO testing: a single decoded feature can legitimately be
        a long chain whose far end is several tenths of a degree (or, in
        rare cases, close to the full MAX_FEATURE_DRIFT_DEG=3.0 tolerance)
        away from the searched point -- letting one such outlier set the
        fit collapses the initial zoom out to a near-continental scale
        (observed directly: a real Tirana-area load's initial scale, before
        this fix, was blown out by one such chain, making Kavala/Ancona/
        Bari/Split -- all genuinely large cities, just hundreds of km away
        -- outrank Tirana's own label at the resulting zoomed-out
        min-city-area threshold). Clipping to a generous multiple of the
        requested jump span keeps the initial framing sane while still
        rendering the full outlier chain (this only affects the ONE-TIME
        initial zoom pick, not what gets drawn)."""
        w = max(self.canvas.winfo_width(), 200)
        h = max(self.canvas.winfo_height(), 200)
        cos_lat = math.cos(math.radians(self.center_lat)) or 1e-9
        outlier_limit = span_deg * 2.5
        max_wx = max_wy = 1e-6
        packed = _packed_points(features)
        if packed is not None:
            xy = packed[0]
            wx = np.abs((xy[:, 0] - self.center_lon) * cos_lat)
            wy = np.abs(xy[:, 1] - self.center_lat)
            ok = ~((wx > outlier_limit) | (wy > outlier_limit))
            if ok.any():
                max_wx = max(max_wx, float(wx[ok].max()))
                max_wy = max(max_wy, float(wy[ok].max()))
        if max_wx <= 1e-6 and max_wy <= 1e-6:
            max_wx = max_wy = span_deg * cos_lat
        return 0.45 * min(w, h) / max(max_wx, max_wy)

    # ------------------------------------------------------------- canvas

    def _to_canvas(self, lon, lat):
        # Perf (README §10 "v18 -> v19"): use the canvas size _redraw()
        # already cached on self (see __init__'s own comment) instead of
        # querying Tk live -- this function runs per-vertex, potentially
        # hundreds of thousands of times per redraw. Falls back to a live
        # query only if called before the first redraw has ever run.
        w = self._canvas_w
        h = self._canvas_h
        if w is None or h is None:
            w = self.canvas.winfo_width()
            h = self.canvas.winfo_height()
        x, y = self._rotate(*project_point(lon, lat, self.center_lon, self.center_lat, self.scale))
        return w / 2 + x + self.pan_x, h / 2 + y + self.pan_y

    def _rotate(self, x, y, inverse=False):
        """Offsets from the current position turned by map_rotation degrees
        (clockwise on screen; heading up). Scalars or numpy arrays."""
        a = getattr(self, "map_rotation", 0.0)
        if not a:
            return x, y
        r = math.radians(-a if inverse else a)
        c, s_ = math.cos(r), math.sin(r)
        return x * c - y * s_, x * s_ + y * c

    def _canvas_to_lonlat(self, cx, cy):
        """canvas_to_lonlat() for the current view, map rotation included."""
        w, h = max(self.canvas.winfo_width(), 1), max(self.canvas.winfo_height(), 1)
        cx, cy = self.canvas.tilt_unproject(cx, cy)          # 3D: the point on the map plane
        x, y = self._rotate(cx - w / 2.0 - self.pan_x, cy - h / 2.0 - self.pan_y, inverse=True)
        return canvas_to_lonlat(x + w / 2.0, y + h / 2.0, self.center_lon, self.center_lat, self.scale,
                                0.0, 0.0, w, h)

    def _view_bbox(self, w, h):
        """compute_visible_bbox() for a w x h window around the view; with
        the map turned, the square around the turn that covers it; in 3D a
        larger square (the tilted view reaches further ahead)."""
        if getattr(self, "hmi", None) is not None and self.view_3d():
            d = math.hypot(w, h) * 2.6 + 2 * math.hypot(self.pan_x, self.pan_y)
            return compute_visible_bbox(self.center_lon, self.center_lat, self.scale, 0.0, 0.0, d, d)
        if not getattr(self, "map_rotation", 0.0):
            return compute_visible_bbox(self.center_lon, self.center_lat, self.scale, self.pan_x, self.pan_y, w, h)
        d = math.hypot(w, h) + 2 * math.hypot(self.pan_x, self.pan_y)
        return compute_visible_bbox(self.center_lon, self.center_lat, self.scale, 0.0, 0.0, d, d)

    def _to_canvas_nopan_vec(self, lons, lats):
        """Vectorized bulk counterpart to `_to_canvas()`, for the GL vertex-
        buffer build (`_redraw_process_chunk()`) -- same projection, but
        WITHOUT `pan_x`/`pan_y` added in. The GL frame applies pan as a
        `glTranslatef()` at draw time instead (`MapGLFrame.redraw()`), so
        panning never needs these buffers rebuilt -- only a cheap matrix
        update. `lons`/`lats` are numpy arrays; returns (`xs`, `ys`) numpy
        arrays, one whole-array pass instead of a per-point Python loop
        (measured on a real 209K-point viewport: ~0.3-0.4s vs. several
        seconds for the old per-point `_to_canvas()` loop at that count)."""
        w = self._canvas_w or 1
        h = self._canvas_h or 1
        cos_lat = math.cos(math.radians(self.center_lat))
        xs = (lons - self.center_lon) * cos_lat * self.scale
        ys = -(lats - self.center_lat) * self.scale
        xs, ys = self._rotate(xs, ys)
        return w / 2 + xs, h / 2 + ys

    def _to_canvas_nopan(self, lon, lat):
        """Scalar counterpart to `_to_canvas_nopan_vec()`, for the low-
        count items built in `_redraw_finish()` (cross-tile connections,
        POI markers, city labels, the center marker, picked points) --
        not worth vectorizing at these counts, but still needs the SAME
        no-pan convention as the bulk road data, so everything pans
        together under one `glTranslatef()` instead of labels/markers
        detaching from the roads they annotate during a drag."""
        w = self._canvas_w or 1
        h = self._canvas_h or 1
        x, y = self._rotate(*project_point(lon, lat, self.center_lon, self.center_lat, self.scale))
        return w / 2 + x, h / 2 + y

    def _circle_line_verts(self, cx, cy, r, n=16):
        """Flat [x,y,x,y,...] GL_LINES vertex list approximating a circle
        outline as an n-sided polygon -- GL's fixed-function pipeline (as
        used here) has no built-in circle primitive; used for the center/
        search marker and picked-point rings, which used to be `canvas.
        create_oval()` outline items."""
        verts = []
        for i in range(n):
            a0 = 2 * math.pi * i / n
            a1 = 2 * math.pi * (i + 1) / n
            verts.extend((cx + r * math.cos(a0), cy + r * math.sin(a0),
                          cx + r * math.cos(a1), cy + r * math.sin(a1)))
        return verts

    def _gl_font(self, size, bold=False):
        """Cached PIL TrueType font for the GL label texture -- avoids
        re-reading the same font file off disk on every single redraw."""
        key = (size, bold)
        font = self._gl_font_cache.get(key)
        if font is None:
            try:
                font = ImageFont.truetype("segoeuib.ttf" if bold else "segoeui.ttf", size)
            except Exception:
                font = ImageFont.load_default()
            self._gl_font_cache[key] = font
        return font

    def _oneway_symbols(self, w, h):
        """One-way symbol positions [(x, y, ux, uy)] in no-pan canvas space:
        every ONEWAY_SPACING_PX along roads that eeu.si lets be driven in
        exactly one direction (points run left node -> right node, so
        left->right means point order); (ux, uy) is the unit vector of the
        legal direction. Drawn by _draw_oneway_symbol()."""
        out = []
        if not self.show_oneway_var.get() or self.data is None:
            return out
        if self._scale_denominator(w, h) > ONEWAY_MAX_SCALE * 1.2:
            return out
        drv = self.data.si_drivable_arrays()
        if drv is None:
            return out
        l2r, r2l = drv
        nsi = len(l2r)
        step = ONEWAY_SPACING_PX
        for tile in _tiles_of(self.features) or ():
            si = tile.seginfo
            ok = (si >= 0) & (si < nsi)
            if not ok.any():
                continue
            sic = np.where(ok, si, 0)
            fwd, bwd = l2r[sic] & ok, r2l[sic] & ok
            oneway = np.flatnonzero(fwd != bwd)
            if not len(oneway):
                continue
            xs, ys = self._to_canvas_nopan_vec(tile.xy[:, 0], tile.xy[:, 1])
            for i in oneway.tolist():
                a, b = int(tile.starts[i]), int(tile.starts[i + 1])
                px, py = xs[a:b], ys[a:b]
                if len(px) < 2 or px.max() < 0 or py.max() < 0 or px.min() > w or py.min() > h:
                    continue
                if not fwd[i]:
                    px, py = px[::-1], py[::-1]
                dx, dy = np.diff(px), np.diff(py)
                seglen = np.hypot(dx, dy)
                total = float(seglen.sum())
                if total < step * 0.5:
                    continue
                cum = np.concatenate(([0.0], np.cumsum(seglen)))
                for t in np.arange(step / 2, total, step):
                    k = min(int(np.searchsorted(cum, t, side="right")) - 1, len(seglen) - 1)
                    if seglen[k] == 0:
                        continue
                    f = (t - cum[k]) / seglen[k]
                    x, y = px[k] + dx[k] * f, py[k] + dy[k] * f
                    if 0 <= x <= w and 0 <= y <= h:
                        out.append((x, y, dx[k] / seglen[k], dy[k] / seglen[k]))
        return out

    @staticmethod
    def _draw_oneway_symbol(draw, x, y, ux, uy):
        """The head unit's one-way symbol: a square in ONEWAY_OUTLINE_COLOR,
        turned along the road, with a white arrow pointing the legal way."""
        s = ONEWAY_SIZE_PX
        nx, ny = -uy, ux

        def pt(a, b):   # a along the road, b across it, in units of s
            return (x + (ux * a + nx * b) * s, y + (uy * a + ny * b) * s)

        draw.polygon([pt(-1, -1), pt(1, -1), pt(1, 1), pt(-1, 1)],
                     fill=ONEWAY_OUTLINE_COLOR, outline=ONEWAY_INNER_COLOR)
        draw.polygon([pt(-0.75, -0.22), pt(0.1, -0.22), pt(0.1, -0.6), pt(0.8, 0),
                      pt(0.1, 0.6), pt(0.1, 0.22), pt(-0.75, 0.22)], fill=ONEWAY_INNER_COLOR)

    def _scale_denominator(self, w, h):
        """The current view as a map scale 1:n (n = metres the smaller canvas
        dimension spans / the real screen's height)."""
        return span_m_for_scale(self.scale, w, h) / SCREEN_HEIGHT_M

    def _build_area_layer(self, w, h):
        """Rasterize the eeuz.fea background map for the current view into
        one RGBA image. Returns (image, x0, y0, label_candidates) with
        (x0, y0) the image's top-left in no-pan canvas space and
        label_candidates [(on-screen width, name, x, y, colour)], or None
        when there is nothing to draw."""
        if self.data is None or self.data.fea_path is None:
            return None
        mx, my = int(w * AREA_TEX_MARGIN), int(h * AREA_TEX_MARGIN)
        tw, th = w + 2 * mx, h + 2 * my
        lon_min, lon_max, lat_min, lat_max = self._view_bbox(tw, th)
        feats = self.data.fea_features(lon_min, lat_min, lon_max, lat_max,
                                       scale_denominator=self._scale_denominator(w, h))
        if not feats:
            return None
        x0, y0 = -self.pan_x - mx, -self.pan_y - my
        img = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        polys, lines, labels = [], [], []
        for f in feats:
            if f.type in AREA_SKIP or len(f.lon) < 2:
                continue
            if f.category == fear.CAT_POLY:
                order = AREA_ORDER.get(f.type, AREA_OTHER_ORDER)
                polys.append(((f.style >= AREA_ON_ISLAND_STYLE, order), f))
            elif f.category == fear.CAT_LINE and f.type in AREA_LINES:
                lines.append(f)
        polys.sort(key=lambda p: p[0])
        for _, f in polys:
            xs, ys = self._to_canvas_nopan_vec(f.lon, f.lat)
            xs = xs - x0
            ys = ys - y0
            if xs.max() < 0 or ys.max() < 0 or xs.min() > tw or ys.min() > th:
                continue
            fill = AREA_FILLS.get(f.type, AREA_OTHER_FILL)
            xl, yl = xs.tolist(), ys.tolist()
            for a, b in f.parts:
                if b - a >= 3:
                    draw.polygon(list(zip(xl[a:b], yl[a:b])), fill=fill)
            if f.names and f.type in AREA_LABEL_COLORS:
                width = float(xs.max() - xs.min())
                if width >= AREA_LABEL_MIN_PX:
                    if f.label is not None:
                        lx, ly = self._to_canvas_nopan(*f.label)
                    else:
                        lx, ly = float(xs.mean()) + x0, float(ys.mean()) + y0
                    labels.append((width, f.names[0][1], lx, ly, AREA_LABEL_COLORS[f.type]))
        for f in lines:
            xs, ys = self._to_canvas_nopan_vec(f.lon, f.lat)
            color, width = AREA_LINES[f.type]
            xl, yl = (xs - x0).tolist(), (ys - y0).tolist()
            for a, b in f.parts:
                if b - a >= 2:
                    draw.line(list(zip(xl[a:b], yl[a:b])), fill=color, width=width)
        return img, x0, y0, labels

    def _fea_shield_candidates(self, w, h):
        """Road-number label candidates from eeuz.fea for the visible view:
        [(sort key, code, x, y, route class)] in no-pan canvas space, best
        first (route class, then importance group, then file order)."""
        if self.data is None or self.data.fea_path is None:
            return []
        vb = self._visible_bbox()
        if vb is None:
            return []
        lon_min, lon_max, lat_min, lat_max = vb
        out = []
        for f in self.data.fea_features(lon_min, lat_min, lon_max, lat_max,
                                        scale_denominator=self._scale_denominator(w, h)):
            info = fear.route_label_info(f)
            if info is None or not f.names:
                continue
            cls, group, country = info
            code = f.names[0][1]
            # The head unit's own badge for this country and road-number
            # class (maplabel.cfg); None = it shows no badge for it.
            style = mls.label_style(self.data.country_iso3(country), cls, code)
            if style is None:
                continue
            xs, ys = self._to_canvas_nopan_vec(f.lon, f.lat)
            for x, y in zip(xs.tolist(), ys.tolist()):
                if 10 <= x <= w - 10 and 10 <= y <= h - 10:
                    out.append(((cls, -group, len(out)), code, x, y, style))
        out.sort(key=lambda c: c[0])
        return out

    @staticmethod
    def _draw_badge(draw, shape, x, y, text, fg, border, bg, font):
        """One road-number badge centred on (x, y), in a maplabel.cfg shape:
        rect, rect_frame, rect_roundframe, rect_hexagon* (elongated
        hexagon), style_round_half (pill), shield, pentagon, rhombus;
        anything else (US bitmap shields) as rect_frame."""
        tw = draw.textlength(text, font=font)
        pad_x, half_h = 4, 8
        x0, x1 = x - tw / 2 - pad_x, x + tw / 2 + pad_x
        y0, y1 = y - half_h, y + half_h
        if shape.startswith("rect_hexagon"):
            cut = half_h * 0.8
            pts = [(x0, y), (x0 + cut, y0), (x1 - cut, y0), (x1, y), (x1 - cut, y1), (x0 + cut, y1)]
            pts = [(px - cut / 2, py) if px < x else (px + cut / 2, py) for px, py in pts]
            draw.polygon(pts, fill=bg, outline=border)
        elif shape == "rect_roundframe":
            draw.rounded_rectangle((x0, y0, x1, y1), radius=4, fill=bg, outline=border, width=1)
        elif shape == "style_round_half":
            draw.rounded_rectangle((x0 - 2, y0, x1 + 2, y1), radius=half_h, fill=bg, outline=border, width=1)
        elif shape == "rect":
            draw.rectangle((x0, y0, x1, y1), fill=bg)
        elif shape == "shield":
            draw.rounded_rectangle((x0, y0, x1, y1 + 2), radius=5, fill=bg, outline=border, width=2)
        elif shape == "pentagon":
            draw.polygon([(x0, y0), (x1, y0), (x1, y1 - 4), (x, y1 + 3), (x0, y1 - 4)], fill=bg, outline=border)
        elif shape == "rhombus":
            draw.polygon([(x0 - 4, y), (x, y0 - 3), (x1 + 4, y), (x, y1 + 3)], fill=bg, outline=border)
        else:
            draw.rectangle((x0, y0, x1, y1), fill=bg, outline=border, width=1)
        draw.text((x, y), text, fill=fg, font=font, anchor="mm")

    TILT_MIN_SCALE = 0.42      # 3D: labels / icons farther than this are left out

    def _to_screen_space(self, w, h, entries, shields, icons):
        """3D: labels, badges and icons placed through the tilt onto the
        screen (upright); icons scaled with their distance; those near the
        horizon or off screen left out."""
        cv = self.canvas
        px, py = self.pan_x, self.pan_y

        def place(x, y):
            k = cv.tilt_scale(x + px, y + py)
            sx, sy = cv.tilt_project(x + px, y + py)
            ok = k >= self.TILT_MIN_SCALE and -40 <= sx <= w + 40 and -40 <= sy <= h + 40
            return ok, sx, sy, k
        ents = []
        for e in entries:
            ok, sx, sy, k = place(e[0], e[1])
            if ok:
                ents.append((sx, sy) + tuple(e[2:]))
        shs = []
        for sh in shields:
            ok, sx, sy, k = place(sh[0], sh[1])
            if ok:
                shs.append((sx, sy) + tuple(sh[2:]))
        ics = []
        for tex, x0, y0, iw, ih in icons:
            ok, sx, sy, k = place(x0 + iw / 2.0, y0 + ih)            # the icon's foot
            if ok:
                k = max(0.5, min(1.25, k))
                ics.append((tex, sx - iw * k / 2.0, sy - ih * k, iw * k, ih * k))
        return ents, shs, ics

    def _build_label_texture(self, w, h, entries, shields=(), oneway=()):
        """Render every text label this redraw needs (road/city/POI names,
        picked-point numbers) onto ONE transparent RGBA image, for upload
        as a single GL texture alpha-blended over the GPU-drawn geometry
        (see MapGLFrame's own docstring) -- OpenGL has no built-in text
        rendering, so this is still PIL, but only for the sparse text
        (tens of items), never the bulk point/line data that used to
        dominate the old PIL rasterization's cost.

        `entries`: [(x, y, text, fill_hex, font, anchor), ...] -- `anchor`
        is a PIL `ImageDraw.text()` anchor code ("mm" center, "ms" middle-
        baseline, "lm" left-middle), not Tkinter's own anchor vocabulary
        ("center"/"s"/"w") the old canvas.create_text() calls used.

        `shields`: [(x, y, text), ...] -- real route-code labels (App.
        _redraw_finish()'s own "Route-shield labels" comment), drawn
        BEFORE `entries` (so an ordinary road/city/POI label always
        paints on top of a shield's own background box, never hidden
        behind one) as a small rounded badge: a filled+outlined box
        sized to the text, then the code itself centered on top --
        visually distinct from a plain text label, the same way a real
        nav unit's own route shields read as a distinct UI element, not
        just another name.

        Returns None if there's nothing to draw (common case: zoomed out
        past where any label qualifies)."""
        if not entries and not shields and not oneway:
            return None
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        # `oneway`: [(x, y, ux, uy)] one-way symbols, under every label.
        for x, y, ux, uy in oneway:
            self._draw_oneway_symbol(draw, x, y, ux, uy)
        if shields:
            shield_font = self._gl_font(8, bold=True)
            for shield in shields:
                # (x, y, text) or (x, y, text, style) with `style` from
                # maplabel_styles.label_style(): (shape, shown text, text,
                # border and background colours).
                x, y, text = shield[:3]
                style = shield[3] if len(shield) > 3 else None
                if style:
                    shape, text, fg, border, bg = style
                else:
                    shape, fg, border, bg = "rect_roundframe", SHIELD_TEXT_COLOR, SHIELD_BORDER_COLOR, SHIELD_BG_COLOR
                self._draw_badge(draw, shape, x, y, text, fg, border, bg, shield_font)
        for x, y, text, fill_hex, font, anchor in entries:
            draw.text((x, y), text, fill=fill_hex, font=font, anchor=anchor)
        return img

    def _visible_bbox(self):
        if self.center_lon is None:
            return None
        w = max(self.canvas.winfo_width(), 50)
        h = max(self.canvas.winfo_height(), 50)
        return self._view_bbox(w, h)

    def _ensure_center_city_included(self, cities):
        """Guard against a known limitation of using raw bbox area as a
        zoom-importance proxy (see city_reader.py's docstring): a WIDE
        viewport spanning several countries/regions can contain other
        administrative entries with a bigger bounding box than the one
        place actually at the center of the current view (found directly
        during this session's own real-ISO testing -- a Tirana-centered
        view at a fairly zoomed-out scale showed Ohrid/Struga/Durres
        labels, all real and legitimately nearby, but not Tirana itself,
        because several of those happened to have larger eeu.cty bounding
        boxes). Rather than build a full importance-scoring model, this
        does the minimal fix: if none of the area-ranked `cities` actually
        contains the current center point, look up whatever eeu.cty record
        DOES contain it (any area, tight query box) and swap it in for the
        smallest-area entry already selected."""
        if self.center_lon is None or self.data is None or self.data.cty_cache is None:
            return cities
        # Look up whatever eeu.cty record MOST TIGHTLY contains the exact
        # center point (smallest bbox area among all containing records --
        # per README §3.8's nested-bbox hierarchy, that should be the most
        # specific real place at the center, e.g. "TIRANE" itself rather
        # than a much bigger surrounding rural municipality that also
        # happens to contain the point). Deliberately does NOT stop just
        # because SOME record in `cities` already contains the center --
        # a large neighboring admin area's bbox can innocently contain the
        # center point too (observed directly: with a Tirana-centered view,
        # "ZALL BASTAR", a rural municipality northeast of the city, has a
        # bbox that also covers central Tirana's coordinates) without being
        # the place actually being viewed.
        near_center = self.data.cty_cache.query(
            self.center_lon - 0.02, self.center_lon + 0.02,
            self.center_lat - 0.02, self.center_lat + 0.02,
            min_area=0.0, limit=20, max_area=CITY_MAX_AREA_DEG2)
        near_center = [
            c for c in near_center
            if c.bbox[0] <= self.center_lon <= c.bbox[2] and c.bbox[1] <= self.center_lat <= c.bbox[3]
        ]
        if not near_center:
            return cities
        near_center.sort(key=lambda c: (c.bbox[2] - c.bbox[0]) * (c.bbox[3] - c.bbox[1]))
        winner = near_center[0]
        if any(c.index == winner.index for c in cities):
            return cities  # the most-specific center match is already represented
        rest = [c for c in cities if c.index != winner.index]
        return [winner] + rest[:max(0, MAX_CITY_LABELS - 1)]

    def _get_poi_icon(self, partition_id):
        """Real POI category icon for `partition_id` (README §10 "v20 ->
        v21", `poi_db_reader.load_poi_icons()`'s cracked PNG data) as a
        decoded `PIL.Image` (RGBA), decoded once and cached on
        `self._poi_icon_images` thereafter. Returns None if no icon data
        is loaded yet, or this partition has no resolvable icon (neither
        should normally happen on the reference disc, but a caller
        should still fall back gracefully rather than assume)."""
        img = self._poi_icon_images.get(partition_id)
        if img is not None:
            return img
        if self.data is None or not self.data.poi_icons:
            return None
        entry = self.data.poi_icons.get(partition_id)
        if entry is None:
            return None
        img = Image.open(io.BytesIO(entry["png_bytes"])).convert("RGBA")
        self._poi_icon_images[partition_id] = img
        return img

    def _get_sirius_poi_icon(self, partition_id):
        """Same shape as `_get_poi_icon()` above, over `MapData.
        sirius_icons` instead of `poi_icons` -- real, cracked PNG icons
        (same schema/chain as regular POI icons, verified: partition 1
        "Fuel Station" decodes to a real, clean gas-pump icon) also just
        work, no new icon-decoding logic needed."""
        img = self._sirius_poi_icon_images.get(partition_id)
        if img is not None:
            return img
        if self.data is None or not self.data.sirius_icons:
            return None
        entry = self.data.sirius_icons.get(partition_id)
        if entry is None:
            return None
        img = Image.open(io.BytesIO(entry["png_bytes"])).convert("RGBA")
        self._sirius_poi_icon_images[partition_id] = img
        return img

    def _icon_gl_texture(self, partition_id, pil_image, tex_cache):
        """Lazily upload `pil_image` (a decoded POI icon -- _get_poi_
        icon()/_get_sirius_poi_icon()) as a GL texture, cached in
        `tex_cache` ({partition_id: tex_id}, one of App.
        _poi_icon_tex_cache/_sirius_poi_icon_tex_cache) thereafter --
        same one-time-upload-then-reuse pattern as MapGLFrame.
        _compass_texture(), just keyed per-partition instead of one
        singular badge. **MUST be called with a GL context already
        current** (see _redraw_finish()'s own `tkMakeCurrent()` call,
        right before this is ever used -- the exact same real bug class
        already caught once for the label texture: glGenTextures()/
        glTexImage2D() silently need a current context with no error if
        one isn't there)."""
        tex_id = tex_cache.get(partition_id)
        if tex_id is None:
            tex_id = gl_texture_from_rgba_image(pil_image)
            tex_cache[partition_id] = tex_id
        return tex_id

    # ------------------------------------------- firmware map icons (map/*.png)

    def _fw_poi_rules(self):
        if not fwm.available(self):
            return None
        rules = getattr(self.hmi_fw, "_poi_rules", None)
        if rules is None:
            rules = self.hmi_fw._poi_rules = self.hmi_fw.fw.poi_icon_rules()
        return rules

    def _poi_icon_is_tile(self, partition_id, img):
        """True if a POI icon fills most of its canvas (a square tile, the
        shape the firmware's POI shadows are drawn for)."""
        cache = self.__dict__.setdefault("_poi_tile_cache", {})
        if partition_id not in cache:
            ok = False
            if img is not None:
                a = np.array(img.convert("RGBA"))[..., 3]
                ok = bool((a > 128).mean() > 0.6)
            cache[partition_id] = ok
        return cache[partition_id]

    def _fw_icon_image(self, name):
        """Firmware map icon `name` (map/<name>.png) as (PIL image, anchor):
        the anchor is the lowest opaque pixel (a pin's tip, a flag's foot)."""
        cache = self.__dict__.setdefault("_fw_icon_images", {})
        if name not in cache:
            img = None
            if fwm.available(self):
                blob = self.hmi_fw.fw.map_icon(name)
                if blob:
                    img = Image.open(io.BytesIO(blob)).convert("RGBA")
            anchor = (0, 0)
            if img is not None:
                a = np.array(img)[..., 3]
                ys, xs = np.nonzero(a > 40)
                if len(ys):
                    bottom = ys.max()
                    anchor = (int(xs[ys >= bottom - 1].mean()), int(bottom))
            cache[name] = (img, anchor)
        return cache[name]

    def _fw_icon_draw(self, name, x, y, anchored=False, centred=False):
        """(texture, x, y, w, h) for a GL icon quad of firmware icon `name`,
        top-left at (x, y) or, with anchored=True, its anchor at (x, y).
        Needs a current GL context (called from _redraw_finish)."""
        img, (ax, ay) = self._fw_icon_image(name)
        if img is None:
            return None
        texs = self.__dict__.setdefault("_fw_icon_tex", {})
        tex = texs.get(name)
        if tex is None:
            tex = texs[name] = gl_texture_from_rgba_image(img)
        k = getattr(self, "_icon_scale", 1.0)
        if centred:
            x, y = x - img.width * k / 2.0, y - img.height * k / 2.0
        elif anchored:
            x, y = x - ax * k, y - ay * k
        return (tex, x, y, img.width * k, img.height * k)

    def _fw_marker_draws(self, w, h):
        """Shadow and icon quads for the firmware map markers: the car
        cursor (can_*), destination flag (Zielflagge) or, zoomed out, the
        destination marker, stopover flags (ZWISCHENZIEL), VIP symbols for
        saved destinations and home, lettered POI result pins (GooglePin_A-J)
        and the shown POI (google_blue), and the TMC sign on a highlighted
        TMC location."""
        if not fwm.available(self) or self.center_lon is None:
            return [], []
        shadows, icons = [], []

        def put(icon, shadow, lon, lat, centred=False):
            x, y = self._to_canvas_nopan(lon, lat)
            if not (-80 - self.pan_x <= x <= w + 80 - self.pan_x and -80 - self.pan_y <= y <= h + 80 - self.pan_y):
                return
            if shadow:
                d = self._fw_icon_draw(shadow, x, y, anchored=not centred, centred=centred)
                if d:
                    shadows.append(d)
            d = self._fw_icon_draw(icon, x, y, anchored=not centred, centred=centred)
            if d:
                icons.append(d)
        st = self.hmi.settings
        if st.get("vip_symbols", True):
            for e in self.hmi.memory:
                put("VIP_None", None, e["lon"], e["lat"])
            if self.hmi.home:
                put("VIP_Private", None, self.hmi.home["lon"], self.hmi.home["lat"])
        for k, e in enumerate(getattr(self, "hmi_poi_pins", [])[:10]):
            put("GooglePin_%s_UL" % "ABCDEFGHIJ"[k], "GooglePin_Shadow2D_UL", e["lon"], e["lat"])
        sel = getattr(self, "hmi_poi_selected", None)
        if sel:
            put("google_blue", "google_blue_shadow", sel["lon"], sel["lat"], centred=True)
        if self.tmc_highlight and self.show_traffic_var.get():
            lon, lat = self.tmc_highlight[0][0]
            put("DEFAULT_G", "TMC_SHADOW_TYPE1_2D", lon, lat)
        for e in self.hmi.stopovers:
            put("ZWISCHENZIEL", "ZWISCHENZIEL_SCHATTEN_2D", e["lon"], e["lat"])
        dest = self.hmi.destination
        if dest:
            n = map_scale_step(self.scale, w, h)[0]
            if n >= 1000000:
                put("DestMarker_UL", None, dest["lon"], dest["lat"])
            else:
                put("Zielflagge", "ZIELFLAGGE_SCHATTEN_2D", dest["lon"], dest["lat"])
        return shadows, icons

    def _redraw(self):
        """Full redraw of the map view.

        Details: wiki Map Viewer Tool."""
        self._redraw_gen += 1
        gen = self._redraw_gen
        if self.center_lon is None:
            self.canvas.set_render_data(None)
            self.canvas.repaint()
            self._redraw_state = None
            self._update_scale_bar()
            return
        w = max(self.canvas.winfo_width(), 1)
        h = max(self.canvas.winfo_height(), 1)
        # Cache for _to_canvas() (see __init__'s own comment, README §10
        # "v18 -> v19") -- every per-vertex/per-edge _to_canvas() call below
        # reads these instead of re-querying Tk.
        self._canvas_w, self._canvas_h = w, h

        placed = []  # [(name, x, y), ...] already-drawn labels, for de-dup

        def far_enough(name, x, y):
            for n2, x2, y2 in placed:
                if n2 == name and (x2 - x) ** 2 + (y2 - y) ** 2 < LABEL_DEDUP_PX ** 2:
                    return False
            return True

        connected_roads_on = self.connected_roads_var.get()

        # Everything from here on used to run as one single synchronous
        # pass (the big per-feature loop, then POI/labels) -- see
        # _redraw_process_chunk()'s own docstring for why that's now split
        # into chunks instead. `state` is this one redraw's working data,
        # threaded through every chunk tick and into _redraw_finish().
        # "lines"/"dots": {(r,g,b,width_or_size): [x,y,x,y,...]}, all in
        # NO-PAN projected space (see MapGLFrame's own docstring).
        self._redraw_state = {
            # Road tier buckets pre-registered in palette draw order
            # (road_bucket_order()): all outlines, then all fills.
            "lines": {k: [] for k in road_bucket_order()},
            "dashed_lines": {},
            "dots": {},
            # Road-segment vertices, as numpy chunks per bucket key, one
            # dict each for lines/dashed_lines/dots (same keys as those
            # dicts, whose own insertion order still decides GL draw order).
            # Combined with any plain-list vertices in _redraw_finish().
            "road_parts": ({}, {}, {}),
            "w": w,
            "h": h,
            "placed": placed,
            "far_enough": far_enough,
            "connected_roads_on": connected_roads_on,
            "road_label_candidates": [],
            "motorway_midpoints": [],
            # Everything a cached road render plan depends on besides the
            # segments themselves (see _tile_block_plan()). The checkbox is
            # read once per redraw: a Tk variable read is a Tcl round-trip.
            "plan_key": self._current_plan_key(),
            "features": self.features,
            "idx": 0,
            "view_span_m": span_m_for_scale(self.scale, w, h),
        }
        self._redraw_process_chunk(gen)

    _REDRAW_CHUNK_SIZE = 4000

    def _current_plan_key(self):
        """Cache key for road render plans: every redraw setting a plan
        depends on besides the segments themselves. Reads Tk variables, so
        main thread only."""
        return (self.connected_roads_var.get(), self.show_junctions_var.get(),
                self.data is not None and self.data.si_records is not None,
                self.show_speed_limits_var.get(), self.show_turn_bans_var.get(),
                self.show_signposts_var.get(), self.show_traffic_signs_var.get(),
                CURRENT_PALETTE, PALETTE_REV)

    def _warm_render_plans(self, features, plan_key):
        """Build and cache the tile render plans (_tile_block_plan()) for a
        freshly loaded feature list, so the redraw that follows only does
        the cheap per-view work. Called from the background area-load
        worker; touches no Tk state. Best-effort: on any error the redraw
        simply builds whatever plan is missing itself."""
        try:
            for tile in _tiles_of(features) or ():
                self._tile_block_plan(tile, plan_key)
        except Exception:
            pass

    def _redraw_process_chunk(self, gen):
        """One batch of _redraw()'s own big per-feature loop -- builds GL
        vertex-buffer buckets (`state["lines"]`/`state["dots"]`) instead of
        PIL draw calls (see MapGLFrame's own docstring for why rendering
        itself is no longer the thing worth chunking -- this CPU-side
        build still is). `gen`'s own meaning: a superseded sequence (a
        newer _redraw() started before this one finished) aborts here
        instead of finishing late and overwriting a newer frame -- same
        pattern this project's own App._maybe_reload_viewport()/
        `_load_token` already uses for background tile loads.

        Vectorized: everything about a segment's drawing that doesn't
        depend on the view (road tier, bucket keys, dashed/divided, dot
        sizes, label ranges, junction degrees) is precomputed ONCE into a
        cached "block plan" of numpy index arrays -- per decoded TILE
        (_tile_block_plan()) when `features` is tile-backed (a FeatureList
        or TileSegments, the normal case), else per single feature
        (_single_block_plan(), e.g. a hand-built list of feature dicts).
        Per redraw, each block costs a few numpy appends, and every bucket
        is then filled by one numpy gather over the chunk's projected
        points."""
        if gen != self._redraw_gen:
            return  # superseded -- a newer _redraw() has since started
        state = self._redraw_state
        if state is None:
            return  # this redraw already finished (a duplicate chunk call)
        feats = state["features"]
        tiles = _tiles_of(feats)
        units = tiles if tiles is not None else feats
        n_units = len(units)
        idx = state["idx"]
        plan_key = state["plan_key"]

        blocks = []
        count = 0
        while idx < n_units and count < self._REDRAW_CHUNK_SIZE:
            if tiles is not None:
                tile = tiles[idx]
                if len(tile):
                    blocks.append(self._tile_block_plan(tile, plan_key))
                count += len(tile)
            else:
                if _feat_len(feats[idx]) >= 2:
                    blocks.append(self._single_block_plan(feats[idx], plan_key))
                count += 1
            idx += 1
        if blocks:
            self._emit_road_blocks(state, blocks)

        state["idx"] = idx
        if idx < n_units:
            self.root.after(1, lambda: self._redraw_process_chunk(gen))
        else:
            self._redraw_finish(gen)

    def _tile_block_plan(self, tile, plan_key):
        """Cached block plan for one TileSegments. Reused while the redraw
        toggles (`plan_key`) and the tile's name matching (`naming`) are
        unchanged."""
        naming = tile.naming
        cached = tile.block
        if cached is not None and cached[0] == plan_key and cached[1] is naming:
            return cached[2]
        block = self._tile_render_plan(tile, plan_key)
        tile.block = (plan_key, naming, block)
        return block

    # Point index offset per segment in _tile_render_plan()'s sort keys:
    # key = segment * _SLOTS + slot (entry/label order within the segment).
    _SLOTS = 1 << 20

    def _tile_render_plan(self, tile, plan_key):
        """Vectorized _block_plan() for a whole TileSegments: the same block
        (same groups in the same first-seen order, same ranges, labels and
        midpoints) as folding _feature_render_plan() over its segments.
        Segments whose name ranges are anything but one run over the whole
        segment (possible only after nearest-coordinate name matching)
        still go through _feature_render_plan() one at a time."""
        connected_roads_on, show_junctions = plan_key[0], plan_key[1]
        show_speed = len(plan_key) > 3 and plan_key[3]
        show_turn_bans = len(plan_key) > 4 and plan_key[4]
        show_signposts = len(plan_key) > 5 and plan_key[5]
        show_traffic_signs = len(plan_key) > 6 and plan_key[6]
        data = self.data
        m = len(tile)
        st = tile.starts
        first = st[:-1]
        n = np.diff(st)
        seg = np.arange(m, dtype=np.int64)
        S = self._SLOTS

        # eeu.si rank/divided/paved per segment (see _feature_render_plan()).
        si = data.si_arrays() if data is not None else None
        if si is not None and len(si[0]):
            rank_all, div_all, paved_all = si
            sidx = tile.seginfo
            si_ok = (sidx >= 0) & (sidx < len(rank_all))
            safe = np.where(si_ok, sidx, 0)
            rank = np.where(si_ok, rank_all[safe], -1)
            divided = si_ok & div_all[safe]
            unpaved = si_ok & ~paved_all[safe]
        else:
            si_ok = np.zeros(m, dtype=bool)
            rank = np.full(m, -1, dtype=np.int64)
            divided = unpaved = si_ok
        is_mw = np.where(si_ok, rank >= 3, tile.is_highway_array())
        is_art = si_ok & (rank >= 1)
        label_max = np.where(is_mw, float(LABEL_MAX_SPAN_M_MOTORWAY),
                             np.where(is_art, float(LABEL_MAX_SPAN_M_ARTERIAL),
                                      float(LABEL_MAX_SPAN_M_LOCAL)))

        # Per-segment name (one run over the whole segment), or a
        # "complex" flag for anything else.
        naming = tile.naming
        if naming is None:
            names = tile.names
            simple = np.ones(m, dtype=bool)
        else:
            names = np.full(m, None, dtype=object)
            simple = np.ones(m, dtype=bool)
            n_list = n.tolist()
            for i, rr in enumerate(naming[0]):
                if not rr:
                    continue
                if len(rr) == 1 and rr[0][0] == 0 and rr[0][1] == n_list[i] - 1:
                    names[i] = rr[0][2]
                else:
                    simple[i] = False
        # Names are str or None: truthy = not None and not "".
        not_none = np.not_equal(names, None).astype(bool)
        named = not_none & np.not_equal(names, "").astype(bool)

        keys = []
        key_ids = {}

        def kid(gkey):
            k = key_ids.get(gkey)
            if k is None:
                k = key_ids[gkey] = len(keys)
                keys.append(gkey)
            return k

        e_order, e_gid, e_a, e_b = [], [], [], []

        def add(mask, slot, gid, a, b):
            sel = np.flatnonzero(mask)
            if not len(sel):
                return
            e_order.append(sel * S + slot)
            e_gid.append(np.broadcast_to(gid, (m,))[sel])
            e_a.append(first[sel] + np.broadcast_to(a, (m,))[sel])
            e_b.append(first[sel] + np.broadcast_to(b, (m,))[sel])

        lines_drawn = connected_roads_on and data is not None and not tile.unresolved
        if lines_drawn and show_speed:
            # "Speed limits" mode: every simple segment colored by its ADAS
            # limit band (width by road tier), or muted if it has none.
            sp = tile.speed.astype(np.int64)
            sp = np.where(sp > 0, sp, np.maximum(tile.speed_lr, tile.speed_rl).astype(np.int64))
            tier = np.where(is_mw, 0, np.where(is_art, 1, 2))
            band = np.searchsorted(np.array([b[0] for b in SPEED_LIMIT_BANDS]), sp)
            band = np.where(sp > 0, np.minimum(band, len(SPEED_LIMIT_BANDS) - 1), len(SPEED_LIMIT_BANDS))
            combo = (band * 3 + tier) * 2 + (is_mw & divided)
            g = np.empty(m, dtype=np.int64)
            for c in np.unique(combo[simple]).tolist():
                b, rest = divmod(c, 6)
                t, dv = divmod(rest, 2)
                if b < len(SPEED_LIMIT_BANDS):
                    style = (SPEED_LIMIT_BANDS[b][1], SPEED_LIMIT_WIDTHS[t])
                else:
                    style = (SPEED_UNKNOWN_COLOR, SPEED_UNKNOWN_WIDTHS[t])
                g[simple & (combo == c)] = kid((_RK_DIVIDED if dv else _RK_EDGES, 0, _rgb_key(*style)))
            add(simple, 0, g, 0, n - 1)
        elif lines_drawn:
            # Ferry routes: dashed blue, not styled as a road.
            klass_all = data.si_class_array() if data is not None else None
            ferry = np.zeros(m, dtype=bool)
            if klass_all is not None and len(klass_all):
                ksafe = np.where(si_ok, tile.seginfo, 0)
                ferry = simple & si_ok & np.isin(klass_all[ksafe], FERRY_CLASSES)
                if ferry.any():
                    add(ferry, 0, kid((_RK_EDGES, 1, _rgb_key(FERRY_COLOR, FERRY_WIDTH))), 0, n - 1)
            road = simple & ~ferry
            mw = road & is_mw
            if mw.any():
                gb = np.where(divided, kid((_RK_DIVIDED, 0, _rgb_key(HIGHWAY_BORDER_COLOR, 4.8))),
                              kid((_RK_EDGES, 0, _rgb_key(HIGHWAY_BORDER_COLOR, 4.8))))
                gf = np.where(divided, kid((_RK_DIVIDED, 0, _rgb_key(HIGHWAY_COLOR, 2.2))),
                              kid((_RK_EDGES, 0, _rgb_key(HIGHWAY_COLOR, 2.2))))
                add(mw, 0, gb, 0, n - 1)
                add(mw, 1, gf, 0, n - 1)
            tw = ROAD_TIER_WIDTHS
            art = road & ~is_mw & is_art
            if art.any():
                # Palette outlines (Day/Night) go under the fill, same edges.
                if ARTERIAL_OUTLINE_COLOR and SECONDARY_OUTLINE_COLOR:
                    go = np.where(rank >= 2,
                                  kid((_RK_EDGES, 0, _rgb_key(ARTERIAL_OUTLINE_COLOR, tw["arterial"][1]))),
                                  kid((_RK_EDGES, 0, _rgb_key(SECONDARY_OUTLINE_COLOR, tw["secondary"][1]))))
                    add(art, 0, go, 0, n - 1)
                g = np.where(rank >= 2, kid((_RK_EDGES, 0, _rgb_key(ARTERIAL_COLOR, tw["arterial"][0]))),
                             kid((_RK_EDGES, 0, _rgb_key(SECONDARY_COLOR, tw["secondary"][0]))))
                add(art, 1, g, 0, n - 1)
            plain = road & ~is_mw & ~is_art
            if plain.any():
                paved = plain & ~unpaved
                if ROAD_OUTLINE_MAJOR and ROAD_OUTLINE_UNNAMED and paved.any():
                    go = np.where(named, kid((_RK_EDGES, 0, _rgb_key(ROAD_OUTLINE_MAJOR, tw["named"][1]))),
                                  kid((_RK_EDGES, 0, _rgb_key(ROAD_OUTLINE_UNNAMED, tw["unnamed"][1]))))
                    add(paved, 0, go, 0, n - 1)
                g = np.empty(m, dtype=np.int64)
                for t in (0, 1):
                    for nm in (False, True):
                        style = (ROAD_COLOR_MAJOR, tw["named"][0]) if nm else (ROAD_COLOR_UNNAMED, tw["unnamed"][0])
                        sel = plain & (unpaved == bool(t)) & (named == nm)
                        if sel.any():
                            g[sel] = kid((_RK_EDGES, t, _rgb_key(*style)))
                add(plain, 1, g, 0, n - 1)
        else:
            g = np.empty(m, dtype=np.int64)
            for radius, sel in ((1.6, n >= 60), (1.3, (n < 60) & (n >= 15)),
                                (1.1, (n < 15) & not_none), (1.0, (n < 15) & ~not_none)):
                sel = sel & simple
                if sel.any():
                    g[sel] = kid((_RK_DOTS, 2, _rgb_key(DOT_COLOR, radius * 2)))
            add(simple, 2, g, 0, n)

        if connected_roads_on and show_junctions and data is not None:
            nd = data.topo_caches.get(tile.layer, {}).get(tile.tile_id, {}).get("node_degree", {})
            if nd:
                nk = np.fromiter(nd.keys(), dtype=np.int64, count=len(nd))
                nv = np.fromiter(nd.values(), dtype=np.int64, count=len(nd))
                order = np.argsort(nk)
                nk, nv = nk[order], nv[order]

                def degree(nodes):
                    pos = np.minimum(np.searchsorted(nk, nodes), len(nk) - 1)
                    return np.where(nk[pos] == nodes, nv[pos], 0)

                g_major = kid((_RK_DOTS, 2, _rgb_key(MAJOR_JUNCTION_COLOR, 6.4)))
                g_minor = kid((_RK_DOTS, 2, _rgb_key(JUNCTION_COLOR, 4.8)))
                for slot, nodes, a in ((3, tile.left, 0), (4, tile.right, n - 1)):
                    deg = degree(nodes)
                    add(simple & (deg >= 3), slot, np.where(deg >= 5, g_major, g_minor), a, a + 1)

        # "Turn restrictions": one dot per junction with a non-U-turn ban,
        # ordered with the segment whose end is that junction. A simple ban
        # into a one-way street against its direction only repeats the
        # one-way rule, so it is not marked.
        if show_turn_bans and not tile.unresolved and len(tile.ban_from):
            real = tile.ban_from != tile.ban_to
            drv = data.si_drivable_arrays() if data is not None else None
            if drv is not None and len(drv[0]):
                l2r_all, r2l_all = drv
                sidx = tile.seginfo[tile.ban_to]
                ok = (sidx >= 0) & (sidx < len(l2r_all))
                safe = np.where(ok, sidx, 0)
                # entering 'to' at its left end = travelling left -> right
                can_enter = np.where(tile.ban_side == 0, l2r_all[safe], r2l_all[safe])
                real &= (tile.ban_multi == 1) | ~ok | can_enter
            if real.any():
                pts = tile.ban_points()[real]
                owner = np.where(tile.ban_multi == 1, tile.ban_from, tile.ban_to)[real]
                pts, first_k = np.unique(pts, return_index=True)
                gid = kid((_RK_DOTS, 2, _rgb_key(TURN_BAN_COLOR, TURN_BAN_DOT_SIZE)))
                e_order.append(owner[first_k] * S + 6)
                e_gid.append(np.full(len(pts), gid, dtype=np.int64))
                e_a.append(pts)
                e_b.append(pts + 1)

        # "Signposts": a dot at the end of each signed segment that its sign
        # points towards (signLevel 1 = left->right = right end).
        if show_signposts and not tile.unresolved and tile.signposts:
            sg, ends = [], set()
            for i, signs in tile.signposts.items():
                for s in signs:
                    p = int(st[i + 1] - 1) if s["level"] == 1 else int(st[i])
                    if p not in ends:
                        ends.add(p)
                        sg.append((i, p))
            if sg:
                arr = np.array(sg, dtype=np.int64)
                gid = kid((_RK_DOTS, 2, _rgb_key(SIGNPOST_COLOR, SIGNPOST_DOT_SIZE)))
                e_order.append(arr[:, 0] * S + 7)
                e_gid.append(np.full(len(arr), gid, dtype=np.int64))
                e_a.append(arr[:, 1])
                e_b.append(arr[:, 1] + 1)

        # "Traffic signs": a dot at the middle point of each signed segment.
        if show_traffic_signs and not tile.unresolved and tile.traffic_signs:
            ts = np.array(sorted(tile.traffic_signs.keys()), dtype=np.int64)
            ts = ts[(ts >= 0) & (ts < m)]
            if len(ts):
                pts = first[ts] + n[ts] // 2
                gid = kid((_RK_DOTS, 2, _rgb_key(TRAFFIC_SIGN_COLOR, TRAFFIC_SIGN_DOT_SIZE)))
                e_order.append(ts * S + 8)
                e_gid.append(np.full(len(ts), gid, dtype=np.int64))
                e_a.append(pts)
                e_b.append(pts + 1)

        # Labels of simple segments: one per named segment.
        l_order = [seg[simple & named] * S]
        lsel = np.flatnonzero(simple & named)
        l_s = [first[lsel]]
        l_e = [first[lsel] + n[lsel] - 1]
        l_max = [label_max[lsel]]
        l_names = [names[lsel]]

        # Complex segments: the per-segment plan, keyed the same way.
        complex_idx = np.flatnonzero(~simple).tolist()
        if complex_idx:
            c_order, c_gid, c_a, c_b = [], [], [], []
            cl_order, cl_s, cl_e, cl_max, cl_names = [], [], [], [], []
            first_list = first.tolist()
            for i in complex_idx:
                _, _, entries, labels = self._feature_render_plan(Segment(tile, i), plan_key)
                base = first_list[i]
                for slot, (gkey, a, b) in enumerate(entries):
                    c_order.append(i * S + slot)
                    c_gid.append(kid(gkey))
                    c_a.append(base + a)
                    c_b.append(base + b)
                for slot, (s, e, name, max_span) in enumerate(labels):
                    cl_order.append(i * S + slot)
                    cl_s.append(base + s)
                    cl_e.append(base + e)
                    cl_max.append(max_span)
                    cl_names.append(name)
            if c_order:
                for dst, src in ((e_order, c_order), (e_gid, c_gid), (e_a, c_a), (e_b, c_b)):
                    dst.append(np.array(src, dtype=np.int64))
            if cl_order:
                l_order.append(np.array(cl_order, dtype=np.int64))
                l_s.append(np.array(cl_s, dtype=np.int64))
                l_e.append(np.array(cl_e, dtype=np.int64))
                l_max.append(np.array(cl_max, dtype=np.float64))
                obj = np.empty(len(cl_names), dtype=object)
                obj[:] = cl_names
                l_names.append(obj)

        groups = {}
        if e_order:
            order = np.concatenate(e_order)
            srt = np.argsort(order, kind="stable")
            gid = np.concatenate(e_gid).astype(np.int64)[srt]
            ea = np.concatenate(e_a)[srt]
            eb = np.concatenate(e_b)[srt]
            u, fi = np.unique(gid, return_index=True)
            for g in u[np.argsort(fi)].tolist():
                sel = gid == g
                groups[keys[g]] = np.stack((ea[sel], eb[sel]), axis=1).ravel()

        lo = np.concatenate(l_order)
        lsrt = np.argsort(lo, kind="stable")
        label_bounds = np.stack((np.concatenate(l_s)[lsrt], np.concatenate(l_e)[lsrt]), axis=1)
        label_max_span = np.concatenate(l_max).astype(np.float64)[lsrt]
        label_names = np.concatenate(l_names)[lsrt].tolist()

        midpoints = (first + n // 2)[is_mw]
        return (tile.xy, groups, midpoints.astype(np.int64), label_bounds.astype(np.int64),
                label_max_span, label_names)

    def _single_block_plan(self, feat, plan_key):
        """Cached block plan for one feature (anything not pooled as a
        whole decoded tile, e.g. a hand-built feature list)."""
        rc = _render_cache(feat)
        named = feat.get("named_ranges")
        cached = rc.get("block")
        if cached is not None and cached[0] == plan_key and cached[1] is named:
            return cached[2]
        block = self._block_plan([feat], plan_key, None)
        rc["block"] = (plan_key, named, block)
        return block

    def _block_plan(self, feats, plan_key, xy=None):
        """Fold the per-segment plans (_feature_render_plan()) of `feats`
        (each with >= 2 points) into one block:
        (xy, groups, midpoints, label_bounds, label_max_span, label_names)
        -- `xy` the block's (n, 2) points, `groups` {(kind, target_index,
        bucket_key): int64 [a0, b0, a1, b1, ...]} of half-open ranges into
        `xy` (dict order = first-seen order), `midpoints` the point index
        of each motorway segment's middle point, and one row per label
        candidate. `xy`, if given, must already equal the concatenation
        of the features' points (a decoded tile's own array)."""
        groups = {}
        midpoints = []
        label_bounds = []
        label_max_span = []
        label_names = []
        xy_parts = []
        pos = 0
        for feat in feats:
            n, is_motorway, entries, labels = self._feature_render_plan(feat, plan_key)
            if xy is None:
                xy_parts.append(_feat_xy(feat))
            if is_motorway:
                midpoints.append(pos + n // 2)
            for gkey, a, b in entries:
                g = groups.get(gkey)
                if g is None:
                    g = groups[gkey] = []
                g.append(pos + a)
                g.append(pos + b)
            for s, e, name, max_span in labels:
                label_bounds.append(pos + s)
                label_bounds.append(pos + e)
                label_max_span.append(max_span)
                label_names.append(name)
            pos += n
        if xy is None:
            xy = np.concatenate(xy_parts)
        return (xy,
                {k: np.asarray(v, dtype=np.int64) for k, v in groups.items()},
                np.asarray(midpoints, dtype=np.int64),
                np.asarray(label_bounds, dtype=np.int64).reshape(-1, 2),
                np.asarray(label_max_span, dtype=np.float64),
                label_names)

    def _emit_road_blocks(self, state, blocks):
        """Append one chunk's road lines/dots/label candidates/motorway
        midpoints to `state` (see _redraw_process_chunk())."""
        view_span_m = state["view_span_m"]
        targets = (state["lines"], state["dashed_lines"], state["dots"])
        road_parts = state["road_parts"]
        want_midpoints = view_span_m <= LABEL_MAX_SPAN_M_MOTORWAY

        # Concatenate the blocks, shifting each one's indices by its offset.
        # A bucket key is setdefault()-ed into its target dict the first
        # time it's seen -- the same feature order the old per-edge loop
        # used, and that dict order is the GL draw order.
        xy_parts = []
        groups = {}
        mid_parts = []
        label_parts = []
        label_names = []
        pos = 0
        for xy, bgroups, mids, lbounds, lmax, lnames in blocks:
            xy_parts.append(xy)
            for gkey, bounds in bgroups.items():
                g = groups.get(gkey)
                if g is None:
                    g = groups[gkey] = []
                    targets[gkey[1]].setdefault(gkey[2], [])
                g.append(bounds + pos)
            if want_midpoints and len(mids):
                mid_parts.append(mids + pos)
            if lnames:
                sel = np.flatnonzero(lmax >= view_span_m)
                if len(sel):
                    label_parts.append(lbounds[sel] + pos)
                    label_names.extend(lnames[i] for i in sel.tolist())
            pos += len(xy)

        # Vectorized projection for the WHOLE chunk at once. NO-PAN space
        # (see MapGLFrame's own docstring): pan_x/pan_y are applied once,
        # at draw time, as a GL translate -- not baked into these buffers.
        xy_all = np.concatenate(xy_parts)
        cx, cy = self._to_canvas_nopan_vec(xy_all[:, 0], xy_all[:, 1])

        off = DIVIDED_CARRIAGEWAY_OFFSET_PX
        for (kind, t, key), bounds_list in groups.items():
            k = _ranges_to_index(np.concatenate(bounds_list))
            if kind == _RK_DOTS:
                arr = np.stack((cx[k], cy[k]), axis=1).ravel()
            else:
                x0, y0, x1, y1 = cx[k], cy[k], cx[k + 1], cy[k + 1]
                if kind == _RK_EDGES:
                    arr = np.stack((x0, y0, x1, y1), axis=1).ravel()
                else:  # _RK_DIVIDED: each edge twice, offset to either side
                    ex, ey = x1 - x0, y1 - y0
                    elen = np.hypot(ex, ey)
                    elen[elen == 0] = 1.0
                    nx, ny = -ey / elen * off, ex / elen * off
                    plus = np.stack((x0 + nx, y0 + ny, x1 + nx, y1 + ny), axis=1)
                    minus = np.stack((x0 - nx, y0 - ny, x1 - nx, y1 - ny), axis=1)
                    arr = np.stack((plus, minus), axis=1).ravel()
            road_parts[t].setdefault(key, []).append(arr)

        if label_names:
            se = np.concatenate(label_parts)
            s, e = se[:, 0], se[:, 1]
            pix_len = np.hypot(cx[e] - cx[s], cy[e] - cy[s])
            keep = np.flatnonzero(pix_len >= MIN_LABEL_PIXEL_LEN)
            mid = (s[keep] + e[keep]) // 2
            candidates = state["road_label_candidates"]
            for i, plen, mx, my in zip(keep.tolist(), pix_len[keep].tolist(),
                                       cx[mid].tolist(), cy[mid].tolist()):
                candidates.append((plen, label_names[i], mx, my))

        if mid_parts:
            m = np.concatenate(mid_parts)
            state["motorway_midpoints"].extend(zip(
                xy_all[m, 0].tolist(), xy_all[m, 1].tolist(), cx[m].tolist(), cy[m].tolist()))

    def _feature_render_plan(self, feat, plan_key):
        """View-independent drawing plan for one road segment (n >= 2
        points): (n, is_motorway, entries, labels), where each entry is
        ((kind, target_index, bucket_key), a, b) -- a half-open point/edge
        index range -- and each label is (start, end, name, max_span_m).
        Folded into a cached block plan by _block_plan(); `plan_key` =
        (connected_roads_on, show_junctions, si_records_loaded,
        show_speed_limits); speed-limit coloring is tile-only (see
        _tile_render_plan()), so the last field is not used here."""
        connected_roads_on, show_junctions = plan_key[0], plan_key[1]
        n = _feat_len(feat)
        named_ranges = feat.get("named_ranges")
        ranges = named_ranges or [(0, n - 1, None)]

        # Connected-roads mode: a feature IS one real road SEGMENT
        # (decode_tile()'s parcel model -- left node + shape points + right
        # node), so its own point chain is always a genuine, directly-
        # connected run. The one exception is a "topology_unresolved"
        # fallback feature, which gets dots only, never a connecting line.
        lines_drawn = (connected_roads_on and self.data is not None
                       and not feat.get("topology_unresolved", False))

        # Road tier from the real eeu.si `rank` (0-4, joined via the
        # segment's own "seginfo_index"): rank >= 3 motorway, >= 1
        # arterial. Ground truth: all 3 confirmed motorways + the A6 read
        # rank 3-4, a confirmed local one-way street reads 0; the exact 1-3
        # boundary is a reasoned estimate. Falls back to the older
        # `is_highway` bit when no eeu.si record resolves.
        si_idx = feat.get("seginfo_index")
        si_records = self.data.si_records if self.data is not None else None
        seginfo = None
        if si_records is not None and si_idx is not None and 0 <= si_idx < len(si_records):
            seginfo = si_records[si_idx]
        is_motorway = seginfo.rank >= 3 if seginfo is not None else feat.get("is_highway", False)
        is_arterial = seginfo is not None and seginfo.rank >= 1
        if is_motorway:
            label_max_span_m = LABEL_MAX_SPAN_M_MOTORWAY
        elif is_arterial:
            label_max_span_m = LABEL_MAX_SPAN_M_ARTERIAL
        else:
            label_max_span_m = LABEL_MAX_SPAN_M_LOCAL

        entries = []
        if lines_drawn and is_motorway:
            # Bordered amber road (like a real nav unit's screen): the same
            # edges go into a wider dark "border" bucket and a narrower
            # bright "fill" bucket. Border is always registered first, so
            # it's always drawn first. Divided (eeu.si `divided`, cosmetic
            # -- see DIVIDED_CARRIAGEWAY_OFFSET_PX) draws the pair twice,
            # offset to either side, for a dual-carriageway look.
            kind = _RK_DIVIDED if (seginfo is not None and seginfo.divided) else _RK_EDGES
            entries.append(((kind, 0, _rgb_key(HIGHWAY_BORDER_COLOR, 4.8)), 0, n - 1))
            entries.append(((kind, 0, _rgb_key(HIGHWAY_COLOR, 2.2)), 0, n - 1))
        elif lines_drawn and is_arterial:
            # Arterial tier (rank 1-2): single tone, no border, split by
            # rank itself (see ARTERIAL_COLOR/SECONDARY_COLOR).
            tw = ROAD_TIER_WIDTHS["arterial" if seginfo.rank >= 2 else "secondary"]
            color = ARTERIAL_COLOR if seginfo.rank >= 2 else SECONDARY_COLOR
            outline = ARTERIAL_OUTLINE_COLOR if seginfo.rank >= 2 else SECONDARY_OUTLINE_COLOR
            if outline:
                entries.append(((_RK_EDGES, 0, _rgb_key(outline, tw[1])), 0, n - 1))
            entries.append(((_RK_EDGES, 0, _rgb_key(color, tw[0])), 0, n - 1))
        elif lines_drawn:
            # Plain tier: per-edge named/unnamed color, batched into runs of
            # consecutive edges sharing one (color, width). Unpaved (eeu.si
            # `paved`, this tier only -- see UNPAVED_DASH_*) goes to the
            # dashed_lines target instead.
            target = 1 if (seginfo is not None and not seginfo.paved) else 0
            fill_start = len(entries)
            tw = ROAD_TIER_WIDTHS
            if not named_ranges or (len(named_ranges) == 1 and named_ranges[0][0] <= 0
                                    and named_ranges[0][1] >= n - 1):
                # Common case: no name ranges at all, or one covering every
                # point -- every edge gets the same style, one run.
                named = named_ranges and named_ranges[0][2]
                style = (ROAD_COLOR_MAJOR, tw["named"][0]) if named else (ROAD_COLOR_UNNAMED, tw["unnamed"][0])
                entries.append(((_RK_EDGES, target, _rgb_key(*style)), 0, n - 1))
            else:
                run_start = 0
                run_style = None
                for a in range(n - 1):
                    named = _name_at_point(named_ranges, a) or _name_at_point(named_ranges, a + 1)
                    style = (ROAD_COLOR_MAJOR, tw["named"][0]) if named else (ROAD_COLOR_UNNAMED, tw["unnamed"][0])
                    if run_style is None:
                        run_style = style
                    elif style != run_style:
                        entries.append(((_RK_EDGES, target, _rgb_key(*run_style)), run_start, a))
                        run_start, run_style = a, style
                entries.append(((_RK_EDGES, target, _rgb_key(*run_style)), run_start, n - 1))
            # Palette outlines (Day/Night) for paved plain roads: the same
            # runs, outline colour, placed before the fills.
            if target == 0 and ROAD_OUTLINE_MAJOR and ROAD_OUTLINE_UNNAMED:
                major = _rgb_key(ROAD_COLOR_MAJOR, tw["named"][0])
                outl = []
                for (kind, tgt, key), a0, a1 in entries[fill_start:]:
                    if key == major:
                        outl.append(((kind, tgt, _rgb_key(ROAD_OUTLINE_MAJOR, tw["named"][1])), a0, a1))
                    else:
                        outl.append(((kind, tgt, _rgb_key(ROAD_OUTLINE_UNNAMED, tw["unnamed"][1])), a0, a1))
                entries[fill_start:fill_start] = outl

        labels = []
        for start, rng_end, name in ranges:
            n_vertices = rng_end - start + 1
            if n_vertices < 2:
                continue
            if n_vertices >= 60:
                radius = 1.6
            elif n_vertices >= 15:
                radius = 1.3
            elif name is not None:
                radius = 1.1
            else:
                radius = 1.0
            # Dots (one per decoded vertex) only where no connecting line is
            # drawn: connected-roads off, or a topology_unresolved feature.
            # GL point size is a diameter, so 2x the old PIL radius.
            if not lines_drawn:
                entries.append(((_RK_DOTS, 2, _rgb_key(DOT_COLOR, radius * 2)), start, rng_end + 1))
            if name:
                # Label candidate for the NAMED run; its on-screen length
                # (needs the view) is checked per redraw.
                labels.append((start, rng_end, name, label_max_span_m))

        # "Highlight junctions": a segment endpoint whose real node degree
        # (decode_tile()'s tile-level node_degree) is 3+ gets a bigger,
        # differently colored dot. Only the two endpoints are real nodes.
        if connected_roads_on and show_junctions and self.data is not None:
            node_degree = self.data.topo_caches.get(feat.get("layer"), {}).get(
                feat.get("tile_id"), {}).get("node_degree", {})
            for node_id, pt_idx in ((feat.get("left_node"), 0), (feat.get("right_node"), n - 1)):
                deg = node_degree.get(node_id, 0)
                if deg < 3:
                    continue
                key = _rgb_key(MAJOR_JUNCTION_COLOR, 6.4) if deg >= 5 else _rgb_key(JUNCTION_COLOR, 4.8)
                entries.append(((_RK_DOTS, 2, key), pt_idx, pt_idx + 1))

        return (n, bool(is_motorway), tuple(entries), tuple(labels))

    def _redraw_finish(self, gen):
        """Everything _redraw() still does AFTER every feature has been
        processed by _redraw_process_chunk() -- cross-tile connections,
        POIs, the center marker and picked points (all now GL line/dot
        buckets, same mechanism as roads), then the text label texture,
        then one GPU draw. See _redraw_process_chunk()'s own docstring
        for `gen`'s meaning.

        **Known simplifications from this migration's first pass** (none
        of these are silent -- flagged here and in the session's own
        report): the picked-points connecting line is solid, not dashed
        (a later session wired GL_LINE_STIPPLE in for unpaved roads --
        see UNPAVED_DASH_* -- but hasn't applied it here too); the
        center marker's triangle is an outline, not filled (would need a
        GL_TRIANGLES draw, not yet added); city markers are round dots,
        not the old square. All of these are COSMETIC -- the underlying
        data/positions are exact, nothing here affects click-to-identify,
        search, or any other non-rendering behavior.

        **UPDATE, a still later session**: POI/Sirius icons now render
        as their real per-category textures (see the POI loops' own
        docstrings below and _icon_gl_texture()) -- no longer a plain
        colored dot except as the genuine per-partition fallback when a
        partition has no resolvable icon."""
        if gen != self._redraw_gen:
            return  # superseded -- a newer _redraw() has since started
        state = self._redraw_state
        lines = state["lines"]
        dashed_lines = state["dashed_lines"]
        dots = state["dots"]
        w = state["w"]
        h = state["h"]
        placed = state["placed"]
        far_enough = state["far_enough"]
        connected_roads_on = state["connected_roads_on"]
        road_label_candidates = state["road_label_candidates"]
        motorway_midpoints = state["motorway_midpoints"]

        # Real POIs (README §10 "v19 -> v20"/"v20 -> v21", EDB/POI/POI.DB3)
        # -- rasterized into the SAME `img` bitmap as the road dots above, ...
        # (Details: wiki Map Viewer Tool.)
        poi_label_candidates = []
        # Click-to-identify for POIs (README §10 "v21 -> v22") reads THIS
        # list, not a fresh pois_for_bbox() query -- so a click can only
        # ever hit an icon the user could actually SEE (i.e. one that
        # survived the declutter pass below), never one that was suppressed
        # this redraw. Reset at the top of every redraw; only ever grows
        # again from the loop right below.
        rendered_pois = []
        # Pending icon draws, resolved to real GL textures further down
        # in this method (after tkMakeCurrent(), see _icon_gl_texture()'s
        # own docstring for why not here) -- [(partition_id, px, py), ...].
        icon_draws = []
        sirius_icon_draws = []
        if self.show_pois_var.get() and self.data is not None and self.data.poi_ready:
            vb = self._visible_bbox()
            if vb is not None:
                lon_min, lon_max, lat_min, lat_max = vb
                max_span_m = span_m_for_scale(self.scale, w, h)
                # Declutter (README §10 "v20 -> v21"): a real, dense area
                # (e.g. central Sofia at street level) can have MANY POIs
                # within one icon's own on-screen footprint -- rendering all
                # of them produces an unreadable solid wall of overlapping
                # icons (confirmed directly on a real Sofia test render).
                # Simple, cheap grid-occupancy dedup: bucket each icon's own
                # anchor point into a POI_ICON_CELL_PX-sized cell and skip
                # any POI whose cell is already taken -- keeps roughly one
                # icon per icon-width of screen space, in `pois_for_bbox()`'s
                # own return order (no particular priority weighting this
                # session -- see "what remains open" below).
                occupied_cells = set()
                poi_dot_key = _hex_to_rgb01(POI_DOT_COLOR) + (4.4,)
                for poi in self.data.pois_for_bbox(lon_min, lon_max, lat_min, lat_max, max_span_m):
                    px, py = self._to_canvas_nopan(poi["lon"], poi["lat"])
                    if not (-10 <= px <= w + 10 and -10 <= py <= h + 10):
                        continue
                    cell = (int(px // POI_ICON_CELL_PX), int(py // POI_ICON_CELL_PX))
                    if cell in occupied_cells:
                        continue
                    occupied_cells.add(cell)
                    # Real per-category icon (this method's own
                    # docstring already described this design; wiring it
                    # in was the actual fast-follow) -- falls back to a
                    # plain dot only if this partition has no resolvable
                    # icon (_get_poi_icon() also decodes+caches the PIL
                    # image here, so the texture-build step below never
                    # re-decodes the PNG).
                    if self._get_poi_icon(poi["partition_id"]) is not None:
                        icon_draws.append((poi["partition_id"], px, py))
                    else:
                        dots.setdefault(poi_dot_key, []).extend((px, py))
                    if poi["name"]:
                        poi_label_candidates.append((poi["name"], px, py, POI_LABEL_COLOR))
                    rendered_pois.append(poi)

        # Sirius TravelLink POIs (MapData.load_sirius_data(), a separate,
        # optional data source) -- same rasterize-then-declutter shape as
        # regular POIs above, INCLUDING real per-category icons (a later
        # same-session follow-up: SIRIUS.DB3 turns out to share POI.DB3's
        # own Image_BaseAttributes/ImageBlob_BaseAttributes/
        # Image_ImageBlob_Relation icon chain too -- poi_db_reader.
        # (Details: wiki Map Viewer Tool.)
        if self.show_sirius_var.get() and self.data is not None and self.data.sirius_ready:
            vb = self._visible_bbox()
            if vb is not None:
                lon_min, lon_max, lat_min, lat_max = vb
                max_span_m = span_m_for_scale(self.scale, w, h)
                occupied_cells = set()
                sirius_dot_key = _hex_to_rgb01(SIRIUS_POI_DOT_COLOR) + (5.2,)
                for poi in self.data.sirius_pois_for_bbox(lon_min, lon_max, lat_min, lat_max, max_span_m):
                    px, py = self._to_canvas_nopan(poi["lon"], poi["lat"])
                    if not (-10 <= px <= w + 10 and -10 <= py <= h + 10):
                        continue
                    cell = (int(px // POI_ICON_CELL_PX), int(py // POI_ICON_CELL_PX))
                    if cell in occupied_cells:
                        continue
                    occupied_cells.add(cell)
                    if self._get_sirius_poi_icon(poi["partition_id"]) is not None:
                        sirius_icon_draws.append((poi["partition_id"], px, py))
                    else:
                        dots.setdefault(sirius_dot_key, []).extend((px, py))
                    if poi["name"]:
                        poi_label_candidates.append((poi["name"], px, py, SIRIUS_POI_LABEL_COLOR))
                    rendered_pois.append(poi)

        self._rendered_pois = rendered_pois

        # Every text label this redraw needs, collected here and rendered
        # together into ONE GL texture at the end (_build_label_texture())
        # -- real canvas.create_text() items would work too (labels are
        # always low-count), but keeping everything in the GL frame avoids
        # mixing a real Tk widget on top of the GL surface, which Tkinter
        # can't alpha-composite (verified directly: an overlay canvas's
        # "empty" area is an OPAQUE system color, not transparent, during
        # this migration's own prototyping).
        label_entries = []

        # Draw the most visually-prominent (longest on-screen) runs' labels
        # first so they win the dedup slots over short, easily-repeated ones.
        road_label_candidates.sort(key=lambda t: -t[0])
        road_labels_drawn = 0
        for _, name, mx, my in road_label_candidates:
            if road_labels_drawn >= MAX_ROAD_LABELS:
                break
            if not (-20 <= mx <= w + 20 and -20 <= my <= h + 20):
                continue
            if not far_enough(name, mx, my):
                continue
            label_entries.append((mx, my, name, ROAD_LABEL_COLOR, self._gl_font(8), "mm"))
            placed.append((name, mx, my))
            road_labels_drawn += 1

        # Route-shield labels (real route codes -- MapData.nearest_
        # route_code(), a later session's crack via eeu.rd itself, NOT
        # eeuz.fea -- see that method's own docstring) -- resolved here,
        # once, rather than per-feature in the chunked loop above (a
        # MapData nearest-neighbor call per motorway segment would be
        # wasteful; this view's own motorway_midpoints list is already
        # small). Own SEPARATE dedup pass, keyed by route-code NAME
        # within ROUTE_SHIELD_DEDUP_PX (bigger than LABEL_DEDUP_PX -- a
        # route code should repeat far more sparsely along a real
        # highway than a street name would) -- motorway_midpoints has no
        # real priority ordering the way road_label_candidates' own
        # on-screen pixel length does, so candidates are just taken in
        # encounter order, relying on the dedup radius + MAX_ROUTE_
        # SHIELDS cap to keep the result sane.
        shields = []
        # PERF, a real user-reported bug (fixed properly here): the
        # first version of this feature called MapData.nearest_
        # route_code() once per motorway_midpoints entry -- each call a
        # genuine fresh scan over the FULL ~520K-record route-code index
        # (measured: 100 calls, 5.4s -- ~54ms each) -- and a dense/wide
        # viewport can put THOUSANDS of entries in motorway_midpoints,
        # so this froze the whole UI ("Not Responding") for several real
        # seconds, since _redraw_finish() runs synchronously on the main
        # thread. A follow-up that merely CAPPED the call count to 100
        # was STILL not fast enough (same 5.4s). The actual fix:
        # MapData.route_codes_in_bbox() does the expensive full-index
        # scan ONCE per redraw (a cheap vectorized boolean mask), not
        # once per segment -- every per-midpoint nearest-neighbor below
        # then runs against that much smaller, viewport-local subset.
        if self.data is not None and motorway_midpoints:
            vb = self._visible_bbox()
            rc_lons, rc_lats, rc_names = (np.array([]), np.array([]), [])
            if vb is not None:
                lon_min, lon_max, lat_min, lat_max = vb
                # Pad beyond the strictly-visible bbox by a bit more than
                # the match radius below (~1km) -- a motorway segment
                # right at the viewport edge can have its own nearest
                # real route-code record just outside the strict bbox.
                pad = 0.02  # ~2km at this dataset's latitudes
                rc_lons, rc_lats, rc_names = self.data.route_codes_in_bbox(
                    lon_min - pad, lon_max + pad, lat_min - pad, lat_max + pad)

            if len(rc_names):
                shield_placed = []

                def shield_far_enough(name, x, y):
                    for n2, x2, y2 in shield_placed:
                        if n2 == name and (x2 - x) ** 2 + (y2 - y) ** 2 < ROUTE_SHIELD_DEDUP_PX ** 2:
                            return False
                    return True

                # Still a safety cap on candidates EXAMINED, not just
                # accepted (same reasoning as before, just a much higher
                # bound now that each lookup is cheap) -- a stride-based
                # subsample spreads the examined set across the whole
                # visible motorway network instead of clustering on
                # whichever tile happened to be processed first.
                candidates = motorway_midpoints
                if len(candidates) > MAX_ROUTE_SHIELD_CANDIDATES:
                    step = len(candidates) / MAX_ROUTE_SHIELD_CANDIDATES
                    candidates = [candidates[int(i * step)] for i in range(MAX_ROUTE_SHIELD_CANDIDATES)]

                max_radius_deg = 0.009  # keep in sync with MapData.nearest_route_code()'s own default
                for lon_mid, lat_mid, mx, my in candidates:
                    if len(shields) >= MAX_ROUTE_SHIELDS:
                        break
                    if not (-20 <= mx <= w + 20 and -20 <= my <= h + 20):
                        continue
                    cos_lat = math.cos(math.radians(lat_mid)) or 1e-9
                    dx = (rc_lons - lon_mid) * cos_lat
                    dy = rc_lats - lat_mid
                    d2 = dx * dx + dy * dy
                    best = int(np.argmin(d2))
                    if d2[best] > max_radius_deg * max_radius_deg:
                        continue
                    code = rc_names[best]
                    if not shield_far_enough(code, mx, my):
                        continue
                    shield_placed.append((code, mx, my))
                    shields.append((mx, my, code, mls.label_style("???", 2, code)))

        # Road-number labels from eeuz.fea (type 195): every point is a
        # candidate position. Best class first; one per name within
        # ROUTE_SHIELD_DEDUP_PX, never closer than FEA_SHIELD_MIN_GAP_PX to
        # another shield, on top of the eeu.rd shields above.
        try:
            fea_cands = self._fea_shield_candidates(w, h)
        except Exception:
            fea_cands = []
        fea_added = 0
        for _, code, sx, sy, style in fea_cands:
            if fea_added >= MAX_FEA_SHIELDS:
                break
            clash = False
            for s in shields:
                d2 = (s[0] - sx) ** 2 + (s[1] - sy) ** 2
                if d2 < FEA_SHIELD_MIN_GAP_PX ** 2 or (s[2] == code and d2 < ROUTE_SHIELD_DEDUP_PX ** 2):
                    clash = True
                    break
            if clash:
                continue
            shields.append((sx, sy, code, style))
            fea_added += 1

        # POI name labels (README §10 "v19 -> v20"/"v20 -> v21") -- only up
        # to MAX_POI_LABELS of them regardless of how many markers were
        # drawn, same clutter guard MAX_CITY_LABELS uses below. Offset
        # -21px to roughly clear where a real icon's own top edge would be
        # (34x39, hotspot at y=19) once icon textures land (see this
        # method's own docstring) -- kept even though markers are plain
        # dots for now, so labels don't need repositioning later.
        for name, px, py, label_color in poi_label_candidates[:MAX_POI_LABELS]:
            if not far_enough(name, px, py):
                continue
            label_entries.append((px, py - 21, name, label_color, self._gl_font(8), "ms"))
            placed.append((name, px, py))

        # City/town labels -- queried fresh each redraw (CtyCache is cheap).
        if self.data is not None and self.data.cty_cache is not None:
            vb = self._visible_bbox()
            if vb is not None:
                lon_min, lon_max, lat_min, lat_max = vb
                min_area = city_min_area_for_scale(self.scale)
                cities = self.data.cty_cache.query(
                    lon_min, lon_max, lat_min, lat_max, min_area=min_area, limit=MAX_CITY_LABELS,
                    max_area=CITY_MAX_AREA_DEG2)
                cities = self._ensure_center_city_included(cities)
                for c in cities:
                    clon, clat = c.repr_point
                    cx, cy = self._to_canvas_nopan(clon, clat)
                    if not (0 <= cx <= w and 0 <= cy <= h):
                        continue
                    if not far_enough(c.name, cx, cy):
                        continue
                    # Round dot marker -- the old square (photo #4 style)
                    # would need a GL_QUADS draw, not yet added (see this
                    # method's own docstring); a dot reads the same at
                    # this size.
                    dots.setdefault(_hex_to_rgb01(CITY_DOT_COLOR) + (6,), []).extend((cx, cy))
                    lon_min_b, lat_min_b, lon_max_b, lat_max_b = c.bbox
                    area = (lon_max_b - lon_min_b) * (lat_max_b - lat_min_b)
                    is_big = area >= BIG_CITY_AREA_DEG2
                    font = self._gl_font(11 if is_big else 9, bold=is_big)
                    if LABEL_SHADOW_COLOR:
                        # maplabel.cfg ".CT" "shadow" style: text over a 1 px shadow
                        label_entries.append((cx + 7, cy + 1, c.name, LABEL_SHADOW_COLOR, font, "lm"))
                    label_entries.append((cx + 6, cy, c.name, CITY_LABEL_COLOR, font, "lm"))
                    placed.append((c.name, cx, cy))

        # "Land & water" background map (eeuz.fea): area fills as one texture
        # under the roads, plus names of the widest on-screen water bodies,
        # islands, parks and airports -- one label per name per view (an area
        # split across many parcels repeats its name in every piece).
        area = None
        if self.show_land_water_var.get():
            try:
                area = self._build_area_layer(w, h)
            except Exception:
                area = None
        if area is not None:
            area_names = set()
            area_drawn = 0
            for _, name, ax, ay, color in sorted(area[3], key=lambda t: -t[0]):
                if area_drawn >= MAX_AREA_LABELS:
                    break
                if name in area_names or not (0 <= ax <= w and 0 <= ay <= h):
                    continue
                if not far_enough(name, ax, ay):
                    continue
                area_names.add(name)
                label_entries.append((ax, ay, name, color, self._gl_font(8), "mm"))
                placed.append((name, ax, ay))
                area_drawn += 1

        # One-way symbols over the roads (detailed zoom steps only), drawn
        # into the label texture.
        try:
            oneway_symbols = self._oneway_symbols(w, h)
        except Exception:
            oneway_symbols = []

        # Alternative routes being chosen: each in its colour, under the route.
        for ai, (_mode, alt) in enumerate(self.route_alternatives):
            if alt is self.route or len(alt.np_pts) < 2:
                continue
            ak = min(w / 800.0, h / 480.0) if w > 1 and h > 1 else 1.0
            axs, ays = self._to_canvas_nopan_vec(alt.np_pts[:, 0], alt.np_pts[:, 1])
            av = np.empty(4 * (len(axs) - 1))
            av[0::4], av[1::4], av[2::4], av[3::4] = axs[:-1], ays[:-1], axs[1:], ays[1:]
            lines.setdefault(_hex_to_rgb01(ALT_ROUTE_COLORS[ai % 3]) + (max(3, int(round(6 * ak))),),
                             []).extend(av.tolist())
        # The calculated route (rns510_route) over the roads.
        route = self.route
        if route is not None and self.hmi.guidance and len(route.np_pts) >= 2:
            rk = min(w / 800.0, h / 480.0) if w > 1 and h > 1 else 1.0
            rxs, rys = self._to_canvas_nopan_vec(route.np_pts[:, 0], route.np_pts[:, 1])
            verts = np.empty(4 * (len(rxs) - 1))
            verts[0::4], verts[1::4], verts[2::4], verts[3::4] = rxs[:-1], rys[:-1], rxs[1:], rys[1:]
            lines.setdefault(_hex_to_rgb01(ROUTE_COLOR) + (max(3, int(round(8 * rk))),), []).extend(verts.tolist())

        # Waypoint tour (dashed, waypoints as dots) and the track being recorded.
        wp_sets = []
        if self.hmi.wp_mode and self.wp_tour is not None:
            wp_sets.append((self.wp_tour["points"], ROUTE_COLOR))
        if self.wp_recording is not None:
            wp_sets.append((self.wp_recording["points"], POSITION_COLOR))
        for pts_, col_ in wp_sets:
            arr = np.asarray([(p_["lon"], p_["lat"]) for p_ in pts_], dtype=float)
            if not len(arr):
                continue
            wx, wy = self._to_canvas_nopan_vec(arr[:, 0], arr[:, 1])
            if len(wx) >= 2:
                vv = np.empty(4 * (len(wx) - 1))
                vv[0::4], vv[1::4], vv[2::4], vv[3::4] = wx[:-1], wy[:-1], wx[1:], wy[1:]
                dashed_lines.setdefault(_hex_to_rgb01(col_) + (3,), []).extend(vv.tolist())
            dk = dots.setdefault(_hex_to_rgb01(col_) + (9,), [])
            for xx, yy in zip(wx.tolist(), wy.tolist()):
                dk.extend((xx, yy))

        # Blocked stretches (and the one being chosen) in the map's
        # blocked-road colour (Highlight/BlockedRoad/color).
        stretches = [b["points"] for b in self.blocks]
        if self.congestion_preview:
            stretches.append(self.congestion_preview)
        if stretches:
            bk = min(w / 800.0, h / 480.0) if w > 1 and h > 1 else 1.0
            bkey = _hex_to_rgb01(BLOCKED_ROAD_COLOR) + (max(4, int(round(10 * bk))),)
            for pts in stretches:
                if len(pts) < 2:
                    continue
                arr = np.asarray(pts, dtype=float)
                bx, by = self._to_canvas_nopan_vec(arr[:, 0], arr[:, 1])
                vv = np.empty(4 * (len(bx) - 1))
                vv[0::4], vv[1::4], vv[2::4], vv[3::4] = bx[:-1], by[:-1], bx[1:], by[1:]
                lines.setdefault(bkey, []).extend(vv.tolist())

        # Highlighted TMC location (tmc_highlight): a wide bright line over
        # the roads, added last so it draws on top of them.
        if self.tmc_highlight and self.show_traffic_var.get():
            key = _hex_to_rgb01(TMC_HIGHLIGHT_COLOR) + (TMC_HIGHLIGHT_WIDTH,)
            buf = lines.setdefault(key, [])
            for pts in self.tmc_highlight:
                xy = [self._to_canvas_nopan(lon, lat) for lon, lat in pts]
                for (x0, y0), (x1, y1) in zip(xy, xy[1:]):
                    buf.extend((x0, y0, x1, y1))

        # Current position (the point the map was last centred on): a red
        # ring with a red arrow, as the head unit's map engine draws it (it
        # is not one of the firmware's images).
        # Drawn as its own GL layer (MapGLFrame.set_car()) so that driving
        # moves it every frame without a rebuild; the arrow shows the heading.
        if self.center_lon is not None and fwm.available(self):
            self.canvas._car = self._car_marker(*self._to_canvas_nopan(self.center_lon, self.center_lat))
        else:
            self.canvas._car = None
        self.canvas._preview_rot = None
        self._apply_view_tilt()

        # Destination flag (NAV menus): a pole with a red pennant.
        dest = self.hmi.destination
        if dest and not fwm.available(self):
            x, y = self._to_canvas_nopan(dest["lon"], dest["lat"])
            pole = lines.setdefault(_hex_to_rgb01(DEST_FLAG_POLE_COLOR) + (3,), [])
            pole.extend((x, y, x, y - 26))
            flag = lines.setdefault(_hex_to_rgb01(DEST_FLAG_COLOR) + (4,), [])
            for dy in range(2, 13, 3):
                flag.extend((x + 1, y - 26 + dy, x + 15 - abs(dy - 7) * 2, y - 26 + dy))

        # Center/search marker -- orange circle with a directional triangle
        # outline (photos #3/#4's "current position" marker style; the
        # triangle isn't filled here -- see this method's own docstring).
        # The triangle has no real heading data behind it (this tool
        # doesn't track a direction of travel) -- it's fixed pointing up,
        # purely for the visual silhouette match.
        mx, my = self._to_canvas_nopan(self.center_lon, self.center_lat)
        r = 7
        if not fwm.available(self):  # with the firmware: the red ring above
            lines.setdefault(_hex_to_rgb01(MARKER_FILL) + (1,), []).extend(
                self._circle_line_verts(mx, my, r + 5))
            lines.setdefault(_hex_to_rgb01(MARKER_OUTLINE) + (2,), []).extend(
                self._circle_line_verts(mx, my, r))
            dots.setdefault(_hex_to_rgb01(MARKER_FILL) + (r * 2,), []).extend((mx, my))
            tri = 5
            tri_key = _hex_to_rgb01(MARKER_OUTLINE) + (1,)
            lines.setdefault(tri_key, []).extend((
                mx, my - tri, mx - tri * 0.8, my + tri * 0.6,
                mx - tri * 0.8, my + tri * 0.6, mx + tri * 0.8, my + tri * 0.6,
                mx + tri * 0.8, my + tri * 0.6, mx, my - tri,
            ))

        # Click-to-identify picks (README §10 "v6 -> v7", connecting line
        # added in "v7 -> v8") -- positioned from each pick's own stored
        # (lon, lat), not from self.features, so a mark/line stays
        # correctly placed across every future pan/zoom/reload regardless
        # of what tiles happen to be pooled at redraw time.
        #
        # Connecting line: drawn between CONSECUTIVE picks in the order the
        # user clicked them (self.picked_points' own list order, i.e. by
        # pick number), as immediate visual feedback for the ground-truth
        # connectivity workflow. Solid, not dashed -- see this method's own
        # docstring.
        if len(self.picked_points) >= 2:
            key = _hex_to_rgb01(PICK_MARK_COLOR) + (2,)
            buf = lines.setdefault(key, [])
            pick_pts = [self._to_canvas_nopan(p["lon"], p["lat"]) for p in self.picked_points]
            for i in range(len(pick_pts) - 1):
                buf.extend((pick_pts[i][0], pick_pts[i][1], pick_pts[i + 1][0], pick_pts[i + 1][1]))

        halo_key = _hex_to_rgb01(PICK_MARK_HALO) + (4,)
        pick_key = _hex_to_rgb01(PICK_MARK_COLOR) + (2,)
        for p in self.picked_points:
            px, py = self._to_canvas_nopan(p["lon"], p["lat"])
            if not (-30 <= px <= w + 30 and -30 <= py <= h + 30):
                continue  # off-screen -- still in the panel/list, just not drawn
            ring_r = 6
            lines.setdefault(halo_key, []).extend(self._circle_line_verts(px, py, ring_r, 12))
            lines.setdefault(pick_key, []).extend(self._circle_line_verts(px, py, ring_r, 12))
            label = str(p["number"])
            label_entries.append((px + ring_r + 3, py - ring_r - 3, label, PICK_MARK_HALO,
                                   self._gl_font(9, bold=True), "lm"))
            label_entries.append((px + ring_r + 2, py - ring_r - 4, label, PICK_MARK_COLOR,
                                   self._gl_font(9, bold=True), "lm"))

        # Real bug caught after this migration first shipped (user-reported
        # "very laggy" dragging + "missing street names"):
        # (Details: wiki Map Viewer Tool.)
        self.canvas.tkMakeCurrent()
        road_parts = state["road_parts"]
        lines_arr = _bucket_arrays(lines, road_parts[0])
        dashed_lines_arr = _bucket_arrays(dashed_lines, road_parts[1])
        dots_arr = _bucket_arrays(dots, road_parts[2])

        # Real per-category POI/Sirius icon textures (a later session's
        # fast-follow -- see the POI-loop's own docstring above): resolved
        # HERE, not in the POI loops themselves, for the exact same "GL
        # context must be current" reason _label_tex_id is built after
        # tkMakeCurrent() too (see this method's own real-bug comment
        # just above). `_get_poi_icon()`/`_get_sirius_poi_icon()` already
        # decoded+cached the PIL image during the POI loop; `entry`'s own
        # real `w`/`h`/`hotspot_x`/`hotspot_y` (poi_db_reader.py's cracked
        # ImageBlob_BaseAttributes fields) position the quad so the
        # icon's own real hotspot pixel, not its top-left corner, lands
        # exactly on the POI's (px, py) -- same anchoring this method's
        # docstring already described.
        icons = []
        shadows = []
        # The head unit draws map icons at their own pixel size on its
        # 800x480 screen; scale them the same way the canvas stands for it.
        isc = self._icon_scale = min(w / 800.0, h / 480.0) if w > 1 and h > 1 else 1.0
        rules = self._fw_poi_rules()
        partitions = self.data.poi_cache["partitions"] if self.data.poi_cache else {}
        for partition_id, px, py in icon_draws:
            img = self._get_poi_icon(partition_id)
            entry = self.data.poi_icons.get(partition_id)
            x0, y0 = px - entry["hotspot_x"] * isc, py - entry["hotspot_y"] * isc
            if rules:
                # Firmware map/mappoiicons.prop: a shadow under every POI
                # (per-category shapes) and the firmware's own 2D icon for
                # city centres and motorway exits / intersections.
                cat = (partitions.get(partition_id) or {}).get("category_id")
                shadow = rules["shadows"].get(rules["category_shadow"].get(cat, 0))
                if shadow and self._poi_icon_is_tile(partition_id, img):
                    sh = self._fw_icon_draw(shadow[0], x0, y0)
                    if sh:
                        # Shadows are drawn for the firmware's 34x39 icons;
                        # scale them to this icon's size.
                        tex, sx, sy, sw, shh = sh
                        shadows.append((tex, sx, sy, sw * entry["w"] / 34.0, shh * entry["h"] / 39.0))
                special = rules["perspective"].get(cat)
                if special:
                    d = self._fw_icon_draw(special[0], x0, y0)
                    if d:
                        icons.append(d)
                        continue
            tex_id = self._icon_gl_texture(partition_id, img, self._poi_icon_tex_cache)
            icons.append((tex_id, x0, y0, entry["w"] * isc, entry["h"] * isc))
        for partition_id, px, py in sirius_icon_draws:
            img = self._get_sirius_poi_icon(partition_id)
            entry = self.data.sirius_icons.get(partition_id)
            tex_id = self._icon_gl_texture(partition_id, img, self._sirius_poi_icon_tex_cache)
            icons.append((tex_id, px - entry["hotspot_x"] * isc, py - entry["hotspot_y"] * isc,
                          entry["w"] * isc, entry["h"] * isc))
        marker_shadows, markers = self._fw_marker_draws(w, h)
        icons = shadows + marker_shadows + icons + markers

        # One GL texture for every label collected above, replacing
        # whichever texture the LAST redraw uploaded -- OpenGL textures
        # aren't reference-counted/GC'd the way a Tkinter PhotoImage is,
        # so the old one must be explicitly freed or every redraw leaks
        # one GL texture object.
        screen_space = bool(self.canvas._tilt)
        if screen_space:
            label_entries, shields, icons = self._to_screen_space(w, h, label_entries, shields, icons)
            oneway_symbols = []
        label_img = self._build_label_texture(w, h, label_entries, shields, oneway_symbols)
        old_tex = self._label_tex_id
        new_tex = gl_texture_from_rgba_image(label_img) if label_img is not None else None
        if old_tex is not None:
            GL.glDeleteTextures([old_tex])
        self._label_tex_id = new_tex

        old_area = self._area_tex_id
        area_quad = None
        if area is not None:
            area_img, ax0, ay0, _ = area
            area_quad = (gl_texture_from_rgba_image(area_img), ax0, ay0,
                         area_img.width, area_img.height)
        if old_area is not None:
            GL.glDeleteTextures([old_area])
        self._area_tex_id = area_quad[0] if area_quad else None

        self.canvas.set_render_data({
            "lines": lines_arr, "dashed_lines": dashed_lines_arr, "dots": dots_arr, "icons": icons,
            "area_tex": area_quad,
            "label_tex": new_tex, "pan_x": self.pan_x, "pan_y": self.pan_y, "screen_space": screen_space,
            # The scale these buffers were projected at -- see
            # MapGLFrame.set_zoom_preview()'s own docstring. zoom_ratio
            # isn't set here (defaults to 1.0 in redraw()): a FRESH build
            # is, by definition, already exactly correct for the current
            # scale.
            "build_scale": self.scale,
        })
        self.canvas.repaint()

        self._update_scale_bar()
        self._redraw_state = None

    def _on_drag_start(self, event):
        # Firmware screens and buttons drawn on the map get the click first,
        # top-most first.
        self._click_taken = False
        self._drag_live = False
        self._joy_click = None
        for w in list(reversed(self.hmi_widgets)):
            hit = getattr(w, "canvas_hit", None)
            if hit is not None and hit(event.x, event.y):
                self._drag_start = None
                self._click_taken = True
                return "break"
        spec = self._joystick_spec()
        if spec is not None:
            # Map/GPS with the joystick option: no dragging (_joy_press()).
            self._drag_start = None
            self._joy_press(event, spec)
            return "break"
        self._drag_start = (event.x, event.y, self.pan_x, self.pan_y)

    def _on_drag_move(self, event):
        # Perf fix (README §10 "v3 -> v4", pan-drag): dragging used to call
        # the full _redraw() on every single mouse-move tick, which
        # measured ~0.4-0.5s per redraw on a moderately dense mp0-level
        # view with the OLD per-item Tk canvas -- unusably choppy for a
        # continuous drag gesture. The old fix (kept for the PIL-rasterized
        # canvas era, README §10 "v17 -> v18") was `canvas.move("all", ...)`:
        # (Details: wiki Map Viewer Tool.)
        if self._joy is not None:
            self._joy_move(event)
            return
        if self._drag_start is None:
            return
        sx, sy, px, py = self._drag_start
        if self._within_tap(event, self._drag_start) and not getattr(self, "_drag_live", False):
            return   # still a touch: the map does not move yet
        self._drag_live = True
        self._follow_car = False
        self.pan_x = px + (event.x - sx)
        self.pan_y = py + (event.y - sy)
        self.canvas.set_pan(self.pan_x, self.pan_y)
        if self.canvas._tilt:
            # 3D: labels and icons are placed on the screen; redraw shortly
            if getattr(self, "_tilt_redraw_job", None) is not None:
                self.root.after_cancel(self._tilt_redraw_job)
            self._tilt_redraw_job = self.root.after(150, lambda: (setattr(self, "_tilt_redraw_job", None),
                                                                  self._redraw()))
        self._schedule_viewport_check()

    def _within_tap(self, event, start):
        """True while a press at `start` has not moved far enough to be a
        drag. With the firmware: the open map screen's WMap
        DragDetectionThreshold (800x480 pixels, 10 on the map), as the unit;
        without it any movement drags."""
        if start is None:
            return False
        if not fwm.available(self):
            return event.x == start[0] and event.y == start[1]
        thr = fwm.drag_threshold(self, getattr(self, "map_focus_screen", fwm.MAP_SCREEN))
        w, h = max(self.canvas.winfo_width(), 1), max(self.canvas.winfo_height(), 1)
        return abs(event.x - start[0]) <= thr * w / 800.0 and abs(event.y - start[1]) <= thr * h / 480.0

    def _on_drag_end(self, event):
        # Reconcile: a real _redraw() from the final pan_x/pan_y, so item
        # positions are exact (not accumulated-move drift) and anything
        # newly revealed at the canvas edges gets drawn.
        if self._joy is not None:
            self._joy_release()
            return
        if self._joy_click is not None:
            # Joystick on, pressed off the graticule: a touch where pressed.
            x, y = self._joy_click
            self._joy_click = None
            fwm.map_clicked(self, x, y)
            return
        start = self._drag_start
        live = getattr(self, "_drag_live", False)
        self._drag_start = None
        self._drag_live = False
        if getattr(self, "_click_taken", False):
            self._click_taken = False
            return
        if self.center_lon is not None:
            # A touch that never became a drag: the firmware's map-touch
            # flow (objects under the finger -> options, a list, or "none").
            if not live and fwm.available(self) and self._within_tap(event, start):
                self.pan_x, self.pan_y = start[2], start[3]
                self.canvas.set_pan(self.pan_x, self.pan_y)
                fwm.map_clicked(self, event.x, event.y)
                return
            self._redraw()

    def on_knob_zoom(self, direction):
        """Right-knob click: one real zoom step around the map's centre point
        (direction +1 = in, -1 = out)."""
        if self.center_lon is None:
            self._set_status("No map loaded -- press the power button (left knob) first.")
            return

        class _Centre:
            pass
        ev = _Centre()
        fx, fy = self.map_focus_px()
        ev.x, ev.y = (fx, fy) if fwm.available(self) else (int(fx), int(fy))
        self._on_zoom(ev, delta=120 if direction > 0 else -120)
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        n, label, _ = map_scale_step(self.scale, w, h)
        self._set_status("Zoom %s: 1:%s (%s)." % ("in" if direction > 0 else "out", format(n, ","), label))

    def _on_zoom(self, event, delta=None):
        """Step exactly one discrete real-world ZOOM_LEVELS_M entry per
        wheel tick (README §10 "v17 -> v18", user's explicit request for
        real-hardware-style fixed zoom steps instead of the previous
        continuous `scale *= 1.15`). `nearest_zoom_level_index()` finds
        which level the CURRENT scale is closest to, so this steps
        correctly even right after a jump (which opens at
        DEFAULT_ZOOM_SPAN_M) or after a test sets `self.scale` directly to
        an arbitrary value."""
        if self.center_lon is None:
            return
        delta = event.delta if delta is None else delta
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        idx = nearest_zoom_level_index(self.scale, w, h)
        if delta > 0:
            idx = min(idx + 1, len(ZOOM_LEVELS_M) - 1)  # zoom IN -> narrower span
        else:
            idx = max(idx - 1, 0)                       # zoom OUT -> wider span
        new_scale = scale_for_zoom_span_m(ZOOM_LEVELS_M[idx], w, h)
        ratio = new_scale / self.scale

        cx, cy = event.x - w / 2, event.y - h / 2
        # keep the point under the cursor fixed on screen: pan' =
        # pan*ratio + (mouse - canvas_center)*(1-ratio)
        self.pan_x = self.pan_x * ratio + cx * (1 - ratio)
        self.pan_y = self.pan_y * ratio + cy * (1 - ratio)
        self.scale = new_scale

        # User-reported, after the GL migration shipped: zooming was
        # laggy -- this used to call the full (chunked, but still real) ...
        # (Details: wiki Map Viewer Tool.)
        self.canvas.set_zoom_preview(self.scale, self.pan_x, self.pan_y)
        self._schedule_zoom_redraw()
        self._schedule_viewport_check()

    def _schedule_zoom_redraw(self, delay_ms=150):
        """Debounce for the REAL _redraw() after a zoom-preview tick (see
        _on_zoom()'s own comment) -- same cancel-and-reschedule pattern as
        _schedule_viewport_check(), just a separate timer: that one only
        decides whether NEW TILES need loading (a no-op when the already-
        covered area doesn't change, which a pure zoom usually doesn't),
        so it can't be relied on to ever actually call _redraw() again --
        without this, the view would stay on the cheap preview forever
        once scrolling stops, never refreshing labels for the new scale."""
        if self._zoom_redraw_after_id is not None:
            try:
                self.root.after_cancel(self._zoom_redraw_after_id)
            except Exception:
                pass
        self._zoom_redraw_after_id = self.root.after(delay_ms, self._zoom_redraw_fire)

    def _zoom_redraw_fire(self):
        self._zoom_redraw_after_id = None
        if self.center_lon is not None:
            self._redraw()

    # ------------------------------------------- click-to-identify (v6 -> v7)

    def _on_point_pick(self, event):
        """Right-click handler (<Button-3>, see _build_widgets): convert the
        click to (lon, lat) via canvas_to_lonlat() (the exact inverse of
        _to_canvas()), then look up the nearest currently-rendered point
        via find_nearest_point() (a pure function -- see its own docstring
        for the pixel-distance metric and cutoff). On a hit: assign it the
        next running pick number, remember it in self.picked_points (so its
        mark survives future pans/zooms/redraws), append a row to the
        picked-points text panel, and redraw so the new ring+number shows
        immediately.

        Details: wiki Map Viewer Tool."""
        if self.data is None or self.center_lon is None:
            self._set_status("No map loaded -- nothing to identify yet.")
            return
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        click_lon, click_lat = self._canvas_to_lonlat(event.x, event.y)

        # POI click-to-identify (README §10 "v21 -> v22") -- checked FIRST,
        # not as a road-point fallback: a real icon is the visually obvious
        # "target" at its own screen position, and POI_PICK_RADIUS_PX (18px)
        # is deliberately wider than a road dot's own pick radius, so a
        # click meant for an icon should never accidentally fall through to
        # road-point/edge picking instead. find_nearest_poi() searches
        # self._rendered_pois -- exactly what the LAST redraw actually drew
        # after decluttering, so this can only ever hit something visible.
        poi = find_nearest_poi(self._rendered_pois, click_lon, click_lat, self.center_lat, self.scale)
        if poi is not None:
            self._set_status(
                "POI identified: %s%s (%.6f, %.6f)." % (
                    poi["name"] or "(unnamed)",
                    " -- %s" % poi["category_name"] if poi["category_name"] else "",
                    poi["lon"], poi["lat"]))
            return

        info = find_nearest_point(self.features, click_lon, click_lat, self.center_lat, self.scale)
        if info is not None:
            self._point_pick_counter += 1
            info = dict(info)
            info["number"] = self._point_pick_counter
            info.update(self._seginfo_for_pick(info.get("seginfo_index")))
            self.picked_points.append(info)
            self._append_picked_point_row(info)
            self._append_speed_limit_row(info)
            nearby_summary = self._append_nearby_streets_row(info["lon"], info["lat"])
            district_summary = self._append_signpost_rows(info)
            self._append_traffic_sign_rows(info)
            self._append_lane_rows(info)
            self._append_time_restriction_rows(info)
            self._append_area_row(info["lon"], info["lat"])
            self._append_tmc_row(info)
            self._append_junction_row(info)
            pron_summary = self._append_pronunciation_row(info["layer"], info["tile_id"])
            zone2_summary = self._append_seg_zone2_row(info["layer"], info["tile_id"])
            zone3a_summary = self._append_seg_zone3a_row(info["layer"], info["tile_id"])
            self._redraw()
            self._set_status(
                "Point #%d identified: layer=%s tile_id=%s feature=%s point=%s (%.6f, %.6f)%s -- "
                "see the picked-points panel below to copy its full info.%s%s%s%s%s" % (
                    info["number"], info["layer"], info["tile_id"], info["feature_index"], info["point_index"],
                    info["lon"], info["lat"], (" name=%s" % info["name"]) if info["name"] else "",
                    (" " + nearby_summary) if nearby_summary else "",
                    (" " + district_summary) if district_summary else "",
                    (" " + pron_summary) if pron_summary else "",
                    (" " + zone2_summary) if zone2_summary else "",
                    (" " + zone3a_summary) if zone3a_summary else ""))
            return

        if self.connected_roads_var.get():
            edge = find_nearest_line_segment(
                self.features, self.data.topo_caches, click_lon, click_lat, self.center_lat, self.scale)
            if edge is not None:
                self._add_edge_pick(*edge)
                return

        areas = self.data.fea_areas_at(click_lon, click_lat) if self.show_land_water_var.get() else []
        if areas:
            self._set_status("Area at (%.6f, %.6f): %s." % (click_lon, click_lat, "; ".join(areas)))
            return
        self._set_status(
            "No rendered point or road segment within %dpx of that click -- try clicking closer to a dot "
            "or a connected-roads line." % int(POINT_PICK_RADIUS_PX))

    def _add_edge_pick(self, info_a, info_b):
        """Record a picked EDGE (README §10 "v16 -> v17", find_nearest_
        line_segment()'s result): adds BOTH endpoints as two new, normally-
        numbered picks (so they appear in the picked-points panel/canvas
        exactly like any other pick, reusing all the existing pick
        infrastructure -- rings, the pick-order connecting line, undo,
        clear), but tags each with the OTHER one's pick number as
        "edge_partner" and inserts a divider row in the panel -- so it's
        unambiguous, both on screen and in the copy/paste panel text, that
        these two specific points came from clicking one specific drawn
        road segment, not two independent point-clicks."""
        self._point_pick_counter += 1
        a = dict(info_a)
        a["number"] = self._point_pick_counter
        a.update(self._seginfo_for_pick(a.get("seginfo_index")))
        self._point_pick_counter += 1
        b = dict(info_b)
        b["number"] = self._point_pick_counter
        b.update(self._seginfo_for_pick(b.get("seginfo_index")))
        a["edge_partner"] = b["number"]
        b["edge_partner"] = a["number"]
        self.picked_points.append(a)
        self.picked_points.append(b)
        self.points_text.insert(
            "end", "-- edge pick: point #%d <-> point #%d (clicked a connected-road segment) --\n" % (
                a["number"], b["number"]))
        self._append_picked_point_row(a)
        self._append_picked_point_row(b)
        self._append_speed_limit_row(a)
        self._append_signpost_rows(a)
        self._append_traffic_sign_rows(a)
        self._append_lane_rows(a)
        self._append_time_restriction_rows(a)
        self._append_area_row(a["lon"], a["lat"])
        self._append_tmc_row(a)
        self._append_tmc_row(b)
        self._append_junction_row(a)
        self._append_pronunciation_row(a["layer"], a["tile_id"])
        self._append_seg_zone2_row(a["layer"], a["tile_id"])
        self._append_seg_zone3a_row(a["layer"], a["tile_id"])
        self._redraw()
        self._set_status(
            "Edge identified: connects point #%d (layer=%s tile_id=%s point=%s, %.6f, %.6f) <-> "
            "point #%d (layer=%s tile_id=%s point=%s, %.6f, %.6f) -- these two points are LINKED by a "
            "specific drawn road segment (not two independent clicks); see the picked-points panel." % (
                a["number"], a["layer"], a["tile_id"], a["point_index"], a["lon"], a["lat"],
                b["number"], b["layer"], b["tile_id"], b["point_index"], b["lon"], b["lat"]))

    @staticmethod
    def _format_picked_point_row(info):
        """Format one plain-text row for `info` (an identifying-info dict
        from find_nearest_point()/find_nearest_line_segment(), plus
        "number") -- kept as a single "|"-separated line per pick so the
        whole panel is easy to select/copy/paste verbatim into a chat
        message. README §10 "v16 -> v17": if `info` came from an edge click
        (carries an "edge_partner" pick number), the name column also shows
        which other pick number it's linked to, so a row stays
        self-explanatory even if it's copied out of context from the
        "-- edge pick: ... --" divider line _add_edge_pick() inserts above
        it."""
        name_field = info["name"] or "-"
        partner = info.get("edge_partner")
        if partner is not None:
            name_field = "%s [edge<->#%d]" % (name_field, partner)
        rank = info.get("si_rank")
        klass = info.get("si_class")
        divided = info.get("si_divided")
        paved = info.get("si_paved")
        return "%-2d | %-5s | %-7s | %-11s | %-11s | %-16s | %-9s | %-10.6f | %-9.6f | %-4s | %-5s | %-7s | %-5s | %s\n" % (
            info["number"],
            info["layer"] or "-",
            info["tile_id"] if info["tile_id"] is not None else "-",
            info["tile_offset"] if info["tile_offset"] is not None else "-",
            info["feature_index"] if info["feature_index"] is not None else "-",
            info["feature_byte_offset"] if info["feature_byte_offset"] is not None else "-",
            info["point_index"],
            info["lon"], info["lat"],
            rank if rank is not None else "-",
            klass if klass is not None else "-",
            ("yes" if divided else "no") if divided is not None else "-",
            ("yes" if paved else "no") if paved is not None else "-",
            name_field,
        )

    def _seginfo_for_pick(self, seginfo_index):
        """Real eeu.si rank/class/divided/paved for a picked-points panel
        row -- a later session's user's explicit request to surface the
        same real classification App._redraw_process_chunk() uses for
        road styling (see that method's own "Motorway tier" comment) in
        the click-to-identify workflow too, both so a pick's full real
        attributes are visible, and so this is now the natural way to
        gather more ground truth on `divided` specifically (its own
        bulk-vs-ground-truth tension is still an open question, see the
        wiki's eeu.si page).  Resolved ONCE, here, at pick time (same
        bounds-checked lookup against `self.data.si_records` the render
        path uses) -- not re-resolved later, so a picked point's panel
        row stays stable even if the map is reloaded/panned away
        afterward. Returns plain display values, not a SegInfo
        namedtuple, so _format_picked_point_row() stays a pure string
        formatter with no `self.data` dependency of its own."""
        seginfo = None
        if self.data is not None and self.data.si_records is not None and seginfo_index is not None:
            if 0 <= seginfo_index < len(self.data.si_records):
                seginfo = self.data.si_records[seginfo_index]
        if seginfo is None:
            return {"si_rank": None, "si_class": None, "si_divided": None, "si_paved": None}
        return {
            "si_rank": seginfo.rank,
            "si_class": seginfo.klass,
            "si_divided": seginfo.divided,
            "si_paved": seginfo.paved,
        }

    def _append_picked_point_row(self, info):
        """Append one row (see _format_picked_point_row()) to the
        picked-points panel and scroll to show it."""
        self.points_text.insert("end", self._format_picked_point_row(info))
        self.points_text.see("end")

    @staticmethod
    def _format_speed_limit(info):
        """"50 km/h", "90 km/h left->right, 60 km/h right->left", or "" if
        the picked segment has no ADAS speed limit."""
        both = info.get("speed_limit")
        lr, rl = info.get("speed_limit_lr"), info.get("speed_limit_rl")
        parts = []
        if both:
            parts.append("%d km/h" % both)
        if lr:
            parts.append("%d km/h left->right" % lr)
        if rl:
            parts.append("%d km/h right->left" % rl)
        return ", ".join(parts)

    def _append_speed_limit_row(self, info):
        """Panel lines with the picked segment's road class (eeu.si class,
        named by si_reader.ROAD_CLASSES), ADAS speed limit, conditional
        limits and turn restrictions, if any."""
        klass = info.get("si_class")
        if klass is not None:
            self.points_text.insert("end", "      road class: %s (eeu.si class %d)\n" % (
                sir.ROAD_CLASSES.get(klass, "unnamed").lower().replace("_", " "), klass))
        text = self._format_speed_limit(info)
        if text:
            self.points_text.insert("end", "      speed limit (ADAS): %s\n" % text)
        for c in info.get("speed_conditions") or ():
            self.points_text.insert("end", "      conditional limit: %s\n" % _format_speed_condition(c))
        bans = info.get("turn_bans") or ()
        for line in bans[:10]:
            self.points_text.insert("end", "      turn restriction: %s\n" % line)
        if len(bans) > 10:
            self.points_text.insert("end", "      turn restriction: (+%d more)\n" % (len(bans) - 10))
        self.points_text.see("end")

    def _append_nearby_streets_row(self, lon, lat):
        """"Nearby streets" feature (eeu.iof/.il, see MapData.
        nearby_streets_for_point()): after a normal point pick, look up
        the nearest real eeu.iof anchor to the picked point and, if one
        exists within range, append a summary line to the picked-points
        panel listing the real street names from that anchor's own
        "nearby street names" list. Silent no-op (no panel line) if no
        data is loaded or no anchor is within range -- this is a bonus
        enrichment on top of an ordinary pick, never a required part of
        it. Returns a short one-line summary string for the status bar
        (empty string if nothing was found/added)."""
        if self.data is None:
            return ""
        try:
            result = self.data.nearby_streets_for_point(lon, lat)
        except Exception:
            return ""  # best-effort enrichment -- never blocks an ordinary pick
        if not result or not result["names"]:
            return ""
        names = result["names"]
        shown = names[:12]
        more = "" if len(names) <= 12 else " (+%d more)" % (len(names) - 12)
        self.points_text.insert(
            "end", "      nearby streets (via eeu.iof anchor %r, %.0fm away): %s%s\n" % (
                result["anchor_name"] or "?", result["distance_m"], ", ".join(shown), more))
        self.points_text.see("end")
        return "Nearby streets: %s%s." % (", ".join(shown), more)

    def _format_signpost(self, sign):
        """One signpost as text, e.g. "left->right: BEZHETSK / KIMRY
        (destinations, exit 3)". Each destination shows its first
        non-phonetic language variant (eeu.abc), else its first variant."""
        langs = self.data.language_table() if self.data is not None else {}
        names = []
        for variants in pr.split_sign_text(sign["text"]):
            shown = [s for code, s in variants if not langs.get(code, ("", False))[1]]
            names.append((shown or [variants[0][1]])[0])
        kind = {pr.SIGN_TYPE_DESTINATION: "destinations", pr.SIGN_TYPE_ROUTE: "route"}.get(
            sign["type"], "type %d" % sign["type"])
        extra = ", exit %s" % sign["exit"] if sign["exit"] else ""
        direction = "left->right" if sign["level"] == 1 else "right->left"
        return "%s: %s (%s%s)" % (direction, " / ".join(names) or "-", kind, extra)

    @staticmethod
    def _format_traffic_sign(sign):
        """One traffic sign as text, e.g. "left->right: curve to the right,
        in 100M(ITA)" or "right->left: warning type 14"."""
        name = TRAFFIC_SIGN_TYPES.get(sign["type"])
        if name is None:
            name = "%s type %d" % (TRAFFIC_SIGN_CATEGORIES.get(sign["category"], "category %d" % sign["category"]),
                                   sign["type"])
        parts = [name]
        if sign.get("duration_text"):
            parts.append("for %s" % sign["duration_text"])
        if sign.get("prewarning_text"):
            parts.append("in %s" % sign["prewarning_text"])
        if sign.get("vehicles"):
            parts.append("vehicles %d" % sign["vehicles"])
        direction = {1: "left->right", 2: "right->left"}.get(sign.get("direction"), "both")
        return "%s: %s" % (direction, ", ".join(parts))

    @staticmethod
    def _format_time_restriction(r):
        """One time-dependent access restriction as text."""
        if r["type"] == 1:
            l2r, r2l = r["drivable_l2r"], r["drivable_r2l"]
            what = {(0, 0): "closed both ways", (1, 0): "only left->right",
                    (0, 1): "only right->left", (1, 1): "open both ways"}[(l2r, r2l)]
            when = _format_times(r["times"]) if r["times"] else "-"
            return "%s %s (traffic type %d)" % (what, when, r["traffic_type"])
        return "restriction class %d, time info #%d" % (r["restclass"], r["time_info_id"])

    def _append_tmc_row(self, info):
        """Panel line with the TMC (ALERT-C) locations covering the picked
        mp0 segment, e.g. "TMC location: 801 3686 (positive direction)"."""
        if self.data is None or info.get("layer") != HEAVY_LAYER or info.get("seg_index") is None:
            return
        data, tile_id, seg, number = self.data, info["tile_id"], info["seg_index"], info.get("number")

        # Walking the chains takes up to ~1 s on a cold tile cache, so it
        # runs on a worker thread; the line lands when it finishes, tagged
        # with its pick number.
        def lookup(progress=None):
            locs, walked = data.tmc_locations_covering(tile_id, seg)
            lines = []
            if walked:
                for code, num, d in locs[:6]:
                    lines.extend(data.tmc_location_polylines(code, num, d))
            return locs, walked, lines

        def done(result, error):
            if error is not None or not result or not result[0]:
                return
            locs, walked, lines = result
            if lines:
                self.tmc_highlight = lines
                self.tmc_highlight_label = "TMC location " + ", ".join("%s %d" % (c, n) for c, n, _d in locs[:3])
                self._redraw()
            words = {"p": "positive", "n": "negative"}
            text = "; ".join("%s %d (%s direction)" % (code, num, words[d]) for code, num, d in locs[:6])
            if len(locs) > 6:
                text += "; (+%d more)" % (len(locs) - 6)
            label = "TMC location" if walked else "TMC location starts here"
            self.points_text.insert("end", "      %s (point #%s): %s\n" % (label, number, text))
            self.points_text.see("end")

        BackgroundTask(self.root, lookup, lambda msg: None, done).start()

    def _append_junction_row(self, info):
        """Panel line naming the roads met at each end of the picked mp0
        segment (eeu.il entries at the end junctions), e.g. "junctions: left
        end: VITOSHA; right end: PATRIARH EVTIMIY". Looked up on a worker
        thread; the clicked road's own name is left out."""
        if self.data is None or info.get("seg_index") is None:
            return
        data, tile_id, seg, number = self.data, info["tile_id"], info["seg_index"], info.get("number")
        own = info.get("name")
        mp0 = info.get("layer") == HEAVY_LAYER
        ends = info.get("seg_ends")
        if not mp0 and not ends:
            return

        def lookup(progress=None):
            # Coarse layers: junctions found by coordinate on mp0 (no length).
            return data.junction_roads(tile_id, seg) if mp0 else data.junction_roads_at(ends)

        def done(result, error):
            if error is not None or not result:
                return
            if result.get("length_m") is not None:
                self.points_text.insert("end", "      length (point #%s): %.0f m\n" % (number, result["length_m"]))
            parts = []
            for side in ("left", "right"):
                names = [n for n in result.get(side) or () if n != own]
                if names:
                    parts.append("%s end: %s" % (side, " / ".join(names[:5])))
            if parts:
                self.points_text.insert("end", "      junctions (point #%s): %s\n" % (number, "; ".join(parts)))
                self.points_text.see("end")

        BackgroundTask(self.root, lookup, lambda msg: None, done).start()

    def _append_area_row(self, lon, lat):
        """Panel line naming the eeuz.fea areas (park, lake, built-up area,
        ...) the picked point lies in, when "Land & water" is on."""
        if self.data is None or not self.show_land_water_var.get():
            return
        areas = self.data.fea_areas_at(lon, lat)
        if areas:
            self.points_text.insert("end", "      in area: %s\n" % "; ".join(areas))
            self.points_text.see("end")

    def _append_time_restriction_rows(self, info):
        """Panel lines with the picked segment's time-dependent access
        restrictions (e.g. night or school-hours closures)."""
        recs = info.get("time_restrictions") or ()
        for r in recs[:8]:
            self.points_text.insert("end", "      time restriction: %s\n" % self._format_time_restriction(r))
        if len(recs) > 8:
            self.points_text.insert("end", "      time restriction: (+%d more)\n" % (len(recs) - 8))
        if recs:
            self.points_text.see("end")

    def _append_lane_rows(self, info):
        """Panel lines with the picked segment's lanes (arrows per travel
        direction) and lane connections at its junctions."""
        lv = info.get("end_levels")
        if lv and any(lv):
            word = lambda z: "%+d (%s)" % (z, "over" if z > 0 else "under") if z else "0"
            self.points_text.insert("end", "      level (grade separation): left end %s, right end %s\n" % (
                word(lv[0]), word(lv[1])))
        lines = info.get("lanes") or ()
        for line in lines[:12]:
            self.points_text.insert("end", "      %s\n" % line)
        if len(lines) > 12:
            self.points_text.insert("end", "      (+%d more lane lines)\n" % (len(lines) - 12))
        if lines:
            self.points_text.see("end")

    def _append_traffic_sign_rows(self, info):
        """Panel lines with the picked segment's traffic signs."""
        signs = info.get("traffic_signs") or ()
        for s in signs[:8]:
            self.points_text.insert("end", "      traffic sign: %s\n" % self._format_traffic_sign(s))
        if len(signs) > 8:
            self.points_text.insert("end", "      traffic sign: (+%d more)\n" % (len(signs) - 8))
        if signs:
            self.points_text.see("end")

    def _append_signpost_rows(self, info):
        """Panel lines with the picked segment's signposts (the parcel's
        `attr` section: route numbers and destinations, per travel
        direction). Returns a short status-bar summary ('' if none)."""
        signs = info.get("signposts") or ()
        lines = []
        for s in signs[:8]:
            try:
                lines.append(self._format_signpost(s))
            except Exception:
                continue  # best-effort enrichment -- never blocks a pick
        for line in lines:
            self.points_text.insert("end", "      signpost: %s\n" % line)
        if len(signs) > 8:
            self.points_text.insert("end", "      signpost: (+%d more)\n" % (len(signs) - 8))
        if lines:
            self.points_text.see("end")
            return "Signpost: %s." % lines[0]
        return ""

    def _append_district_names_row(self, layer, tile_id):
        """District/neighborhood name-table feature (later session,
        partially cracked -- see map_compressed_reader.extract_
        district_names()'s own docstring): after a normal point pick on
        an `mp0` point, look up that tile's own embedded district-name
        entries and, if any exist, append a summary line to the picked-
        points panel. TILE-LEVEL, not attributed to the specific picked
        point/street -- there is no known way yet to tell which entry
        (if any) belongs to which segment, so this is shown as "this
        tile's own area label(s)", not a property of the picked point
        itself.

        Groups entries via `mcr.group_district_name_signs()` (a later
        session's own real find: paired entries sharing a `Y` value are
        very likely a highway-sign route<->destination pair, e.g.
        "9/E87 -> BURGAS/SOFIA" -- 84.7% validated, not perfectly clean)
        so a route/destination pair shows as ONE readable arrow-joined
        label instead of 2 unrelated-looking strings.

        Silent no-op for any other layer or if none are found. Returns
        a short one-line summary string for the status bar (empty
        string if nothing was found/added)."""
        if self.data is None or layer != "mp0":
            return ""
        try:
            entries = self.data.get_tile_district_names(layer, tile_id)
        except Exception:
            return ""  # best-effort enrichment -- never blocks an ordinary pick
        if not entries:
            return ""
        try:
            groups = mcr.group_district_name_signs(entries)
            shown = [g["label"] for g in groups[:8]]
            n_total = len(groups)
        except Exception:
            shown = [e["text"] for e in entries[:8]]
            n_total = len(entries)
        more = "" if n_total <= 8 else " (+%d more)" % (n_total - 8)
        self.points_text.insert(
            "end", "      tile area label(s) (EXPERIMENTAL, mp0 only, not attributed to this "
            "specific point; \"A -> B\" = a route/destination sign pairing, itself "
            "experimental): %s%s\n" % (", ".join(shown), more))
        self.points_text.see("end")
        return "Tile area label(s): %s%s." % (", ".join(shown), more)

    def _append_pronunciation_row(self, layer, tile_id):
        """Pronunciation-guide feature (later session -- see
        map_compressed_reader.extract_pronunciations()'s own docstring):
        after a normal point pick on an `mp0` point, look up that
        tile's own embedded name+phonetic-transcription pairs and, if
        any exist, append them to the picked-points panel. This is
        REAL, CONFIRMED data (cross-referenced against `eeu.abc`'s own
        language table, unlike most of this session's other `mp0`
        finds) -- exactly the kind of pronunciation-guide data a real
        GPS unit uses for voice announcements, which is why it's shown
        here even though (like the district-name table) it's TILE-LEVEL
        and not attributed to the specific picked point. Silent no-op
        for any other layer or if none are found. Returns a short
        one-line summary string for the status bar (empty string if
        nothing was found/added)."""
        if self.data is None or layer != "mp0":
            return ""
        try:
            prons = self.data.get_tile_pronunciations(layer, tile_id)
        except Exception:
            return ""  # best-effort enrichment -- never blocks an ordinary pick
        if not prons:
            return ""
        shown = []
        for p in prons[:6]:
            if p["name"]:
                shown.append("%s -> /%s/" % (p["name"], p["pronunciation"]))
            else:
                shown.append("/%s/" % p["pronunciation"])
        more = "" if len(prons) <= 6 else " (+%d more)" % (len(prons) - 6)
        self.points_text.insert(
            "end", "      pronunciation guide(s) (real, eeu.abc-confirmed TTS phonetic data, "
            "not attributed to this specific point): %s%s\n" % (", ".join(shown), more))
        self.points_text.see("end")
        return "Pronunciation guide(s) found: %s%s." % (", ".join(shown), more)

    def _append_seg_zone2_row(self, layer, tile_id):
        """`mp0` "zone 2" seg_list record-structure feature (later
        session, EXPERIMENTAL, partially cracked -- see
        map_compressed_reader.decode_mp0_zone2()/zone2_categorical_
        slots()'s own docstrings): after a normal point pick on an
        `mp0` point, look up that tile's own zone-2 record run (feature
        0 only) and, if a real run was found, append the most
        CATEGORICAL attribute slot(s) as a candidate flag/enum. TILE-
        LEVEL, not attributed to the specific picked point/street --
        the tag byte this format uses is PER-STREET, not a fixed
        attribute-type code (see decode_mp0_zone2()'s own docstring),
        and what any slot's value means in the real world is NOT known
        -- shown as a raw structural candidate, never a named property.
        Silent no-op for any other layer or if nothing was found.
        Returns a short one-line summary string for the status bar
        (empty string if nothing was found/added)."""
        if self.data is None or layer != "mp0":
            return ""
        try:
            summary = self.data.get_tile_seg_zone2_summary(layer, tile_id)
        except Exception:
            return ""  # best-effort enrichment -- never blocks an ordinary pick
        if not summary or not summary["top_slots"]:
            return ""
        shown = []
        for s in summary["top_slots"][:3]:
            vals = ",".join("0x%02x(x%d)" % (v, c) for v, c in sorted(s["values"].items()))
            shown.append("tag=0x%02x/sub=%d: %s" % (s["tag"], s["subidx"], vals))
        self.points_text.insert(
            "end", "      zone-2 candidate flag slot(s) (EXPERIMENTAL, mp0 only, structure "
            "validated / meaning NOT known, %d records this tile): %s\n" % (
                summary["n_records"], "; ".join(shown)))
        self.points_text.see("end")
        return "Zone-2 candidate flag slot(s) found (see panel)."

    def _append_seg_zone3a_row(self, layer, tile_id):
        """`mp0` "zone 3a" speed-limit-SHAPED record feature (later
        session, EXPERIMENTAL -- see map_compressed_reader.
        decode_mp0_zone3a()/zone3a_speed_distribution()'s own
        docstrings): after a normal point pick on an `mp0` point, look
        up that tile's own zone-3a record run (feature 0 only, chained
        right after zone 2) and, if found, append its speed-byte
        distribution. TILE-LEVEL, not attributed to the specific picked
        point/street. The candidate values (30/40/50/80 km/h on the
        original Vladimir Bashev tile) are REAL, standard speed limits,
        but this is NOT ground-truth-confirmed on any tile -- shown as a
        raw candidate distribution, never a confirmed speed limit. Not
        every tile has this sub-structure (found on 4 of 5 additional
        tiles tested). Silent no-op for any other layer or if nothing
        was found. Returns a short one-line summary string for the
        status bar (empty string if nothing was found/added)."""
        if self.data is None or layer != "mp0":
            return ""
        try:
            summary = self.data.get_tile_seg_zone3a_summary(layer, tile_id)
        except Exception:
            return ""  # best-effort enrichment -- never blocks an ordinary pick
        if not summary or not summary["speed_distribution"]:
            return ""
        dist = summary["speed_distribution"]
        shown = ", ".join("0x%02x(x%d)" % (v, c) for v, c in sorted(dist.items()))
        self.points_text.insert(
            "end", "      zone-3a candidate speed-limit-shaped value(s) (EXPERIMENTAL, mp0 "
            "only, NOT ground-truth-confirmed, %d records this tile): %s\n" % (
                summary["n_records"], shown))
        self.points_text.see("end")
        return "Zone-3a candidate speed-limit value(s) found (see panel)."

    def _rebuild_points_panel(self):
        """Fully redraw the picked-points text panel from self.picked_points
        -- used by on_undo_last_point() (and reusable for any future bulk
        edit) instead of trying to surgically delete one line from a Text
        widget, since the pick list is always small (tens of rows at most)
        and a full rebuild is simple and can't get the line indexing wrong.
        README §10 "v16 -> v17": re-inserts the "-- edge pick: ... --"
        divider line in front of the FIRST of an edge-linked pair (detected
        via each pick's own "edge_partner" tag), so the edge-click
        indication survives a rebuild (e.g. after an unrelated undo),
        not just the initial insert."""
        self.points_text.delete("1.0", "end")
        self.points_text.insert("end", POINTS_PANEL_HEADER)
        for i, p in enumerate(self.picked_points):
            partner = p.get("edge_partner")
            # Print the divider once, right before the FIRST of a pair --
            # i.e. skip it when the immediately-preceding row IS this pick's
            # own partner (that means we're at the SECOND half, already
            # introduced by the divider printed just above it).
            prev_number = self.picked_points[i - 1]["number"] if i > 0 else None
            if partner is not None and prev_number != partner:
                self.points_text.insert(
                    "end", "-- edge pick: point #%d <-> point #%d (clicked a connected-road segment) --\n" % (
                        p["number"], partner))
            self.points_text.insert("end", self._format_picked_point_row(p))
        self.points_text.see("end")

    def on_clear_points(self):
        """"Clear points" button: reset the running pick list/counter and
        the text panel back to just its header, and redraw so the marks
        (and the connecting line) disappear from the canvas immediately."""
        self.picked_points = []
        self._point_pick_counter = 0
        self.tmc_highlight = []
        self.points_text.delete("1.0", "end")
        self.points_text.insert("end", POINTS_PANEL_HEADER)
        self._redraw()
        self._set_status("Cleared all picked points.")

    def on_undo_last_point(self):
        """"Undo last point" button: remove only the most recently picked
        point (not the whole set) -- for correcting a single mis-click
        without having to re-click everything from scratch. Also rewinds
        the running pick-number counter, so the next new pick reuses the
        removed point's number rather than leaving a gap (e.g. undo #7,
        then the next click becomes #7 again, not #8)."""
        if not self.picked_points:
            self._set_status("No picked points to undo.")
            return
        removed = self.picked_points.pop()
        self._point_pick_counter = self.picked_points[-1]["number"] if self.picked_points else 0
        self._rebuild_points_panel()
        self._redraw()
        self._set_status("Undid point #%d (layer=%s point=%s) -- %d point(s) remaining." % (
            removed["number"], removed["layer"], removed["point_index"], len(self.picked_points)))

    # ------------------------------------------------- layer visibility (v8 -> v9)

    def _get_allowed_layers(self, scale=None):
        """The set of layers currently CHECKED in the "Show layers:" row --
        passed as `allowed_layers` to every MapData.ensure_area_loaded()
        call so an unchecked layer is excluded from the pooled/rendered set
        (README §10 "v8 -> v9"). As of "v16 -> v17" this is now the ONLY
        restriction on what gets pooled -- there is no more automatic,
        scale-based gate on top of it (see MapData.ensure_area_loaded()'s
        own docstring). All-checked (the default) returns the full
        ALL_LAYERS set, which is a no-op restriction -- every layer
        `available_layers()` reports gets pooled, at every scale."""
        checked = {layer for layer, var in self.layer_visible.items() if var.get()}
        if not self.real_zoom_var.get() or self.data is None or self.center_lat is None:
            return checked
        # Real zoom layers: the head unit's scale table picks one road layer
        # per zoom step; if that layer is unchecked or not loaded yet, the
        # nearest usable one (coarser on a tie) stands in.
        w = max(self.canvas.winfo_width(), 1)
        h = max(self.canvas.winfo_height(), 1)
        want = map_scale_step(scale if scale else self.scale, w, h)[2]
        usable = [lv for lv, name in ROAD_LAYER_BY_LEVEL.items()
                  if name in checked and name in self.data.available_layers()]
        if not usable:
            return checked
        best = min(usable, key=lambda lv: (abs(lv - want), -lv))
        return {ROAD_LAYER_BY_LEVEL[best]}

    def _on_layer_visibility_changed(self):
        """Checkbutton command: toggling ANY layer checkbox immediately
        reloads the current viewport so the visible layers update right
        away, without requiring a pan/zoom first. Reuses the exact same
        force-reload path the mp0-ready fold-in and jump/search already use
        (App._maybe_reload_viewport(force=True)) -- this only re-evaluates
        `available_layers() ∩ allowed_layers` (README §10 "v16 -> v17": no
        longer also intersected with a scale-dependent set), it never
        eagerly loads a layer that isn't actually available yet (e.g.
        re-checking mp0 before its own background geo-index build has
        finished still does not trigger mp0's own extraction/build or an
        mp0 tile fetch -- it just won't be in `available_layers()` yet)."""
        if self.data is None or self.center_lon is None:
            return  # nothing loaded yet -- the checkbox state is remembered for when it is
        self._maybe_reload_viewport(force=True)

    # --------------------------------------------- connected roads (v9 -> v10)

    def _on_connected_roads_changed(self):
        """Checkbutton command for "Draw connected roads" (README §10
        "v9 -> v10"): reuses the exact same force-reload path the
        layer-visibility checkboxes already use
        (App._maybe_reload_viewport(force=True)) rather than a plain
        self._redraw(), because turning connected-roads mode ON needs
        MapData.ensure_area_loaded()'s `want_adjacency` gate to actually
        run (so any currently-pooled tile that doesn't yet have a cached
        resolve_topology_adjacency() result gets it computed, in the
        background, before the next redraw) -- a plain redraw would just
        fall back to dots for every tile whose adjacency hasn't been
        resolved yet, silently doing nothing visible on the first toggle.
        Turning it OFF doesn't strictly need a reload (no new data is
        needed to fall back to dots), but reusing the same path keeps this
        one simple, consistent code path for both directions."""
        if self.data is None or self.center_lon is None:
            return  # nothing loaded yet -- the checkbox state is remembered for when it is
        self._maybe_reload_viewport(force=True)

    def _on_show_junctions_changed(self):
        """Checkbutton command for "Highlight junctions" (this session):
        a plain redraw, not a force-reload -- see show_junctions_var's own
        comment in __init__ for why no new data ever needs fetching."""
        if self.data is None or self.center_lon is None:
            return
        self._redraw()

    def _on_show_speed_limits_changed(self):
        """Checkbutton command for "Speed limits": show/hide the legend and
        redraw (the limits are already decoded with every tile)."""
        if self.show_speed_limits_var.get():
            self.speed_legend.pack(side="left", padx=(4, 0), after=self.show_speed_limits_cb)
        else:
            self.speed_legend.pack_forget()
        if self.data is None or self.center_lon is None:
            return
        self._redraw()

    def _on_palette_changed(self):
        """Palette dropdown: switch the map colours and redraw (render plans
        are keyed by palette, so they rebuild with the new colours)."""
        apply_palette(self.palette_var.get())
        self.canvas.set_bg_color(_hex_to_rgb01(BG_COLOR))
        if hasattr(self, "skin_day_var"):
            self.hmi_apply_skin()
        if self.data is None or self.center_lon is None:
            self.canvas.repaint()
            return
        self._redraw()

    def _on_show_turn_bans_changed(self):
        """Checkbutton command for "Turn restrictions" and "Signposts": a
        plain redraw (both come with every decoded tile)."""
        if self.data is None or self.center_lon is None:
            return
        self._redraw()

    # ------------------------------------------------- dynamic pan/zoom loading

    def _schedule_viewport_check(self, delay_ms=350):
        """Debounce: called on every drag-move/zoom tick, but only actually
        checks whether a reload is needed after `delay_ms` of no further
        pan/zoom activity -- avoids spamming background loads while the
        user is still actively dragging/scrolling."""
        if self._viewport_check_id is not None:
            try:
                self.root.after_cancel(self._viewport_check_id)
            except Exception:
                pass
        self._viewport_check_id = self.root.after(delay_ms, self._maybe_reload_viewport)

    def _maybe_reload_viewport(self, force=False):
        """Reload the current viewport's tiles if ANY of three things is
        true (README §10 "v5 -> v6", extended in "v8 -> v9", SIMPLIFIED in
        "v16 -> v17" -- see below): (a) the viewport has panned/zoomed
        outside the last-loaded (padded) bbox, (b) mp0 just finished
        building in the background (newly appearing in
        `data.available_layers()`) and isn't excluded by a checkbox, or (c)
        the user toggled a layer visibility checkbox, changing
        `_get_allowed_layers()`. The user also toggling "Draw connected
        roads" (README §10 "v9 -> v10") doesn't change the layer SET at
        all, so App._on_connected_roads_changed() calls this with
        `force=True` directly instead, the same as a checkbox toggle, since
        (b)/(c)'s own "did the layer SET change" check wouldn't otherwise
        notice a rendering-mode-only change.

        Details: wiki Map Viewer Tool."""
        self._viewport_check_id = None
        if self.data is None or self.center_lon is None or self.busy or self._area_loading:
            return
        vb = self._visible_bbox()
        if vb is None:
            return
        scale = self.scale
        allowed_layers = self._get_allowed_layers()
        desired_layers = [
            l for l in ALL_LAYERS
            if l in self.data.available_layers() and l in allowed_layers
        ]
        already_covered = (
            self._covered_bbox is not None and
            bbox_contains(self._covered_bbox, vb) and
            self._covered_layers == desired_layers
        )
        if already_covered and not force:
            return  # already fully covered by loaded tiles from the scale-appropriate layer set

        self._area_loading = True
        self._load_token += 1
        my_token = self._load_token
        self._set_status("Panning/zooming -- loading more map tiles for the new view...")
        self.progress.start(12)

        want_adjacency = self.connected_roads_var.get()
        # "Show predicted divided" checkbox removed -- see _jump_to()'s
        # own comment on this same constant.
        want_seg_predict = False

        # Read on the main thread (Tk variables); the worker only uses it.
        plan_key = self._current_plan_key()

        def do_load(progress):
            lon_min, lon_max, lat_min, lat_max = vb
            result = self.data.ensure_area_loaded(
                lon_min, lon_max, lat_min, lat_max, scale, progress=progress,
                allowed_layers=allowed_layers, want_adjacency=want_adjacency,
                want_seg_predict=want_seg_predict)
            self._warm_render_plans(result["features"], plan_key)
            return result

        def done(result, error):
            if my_token != self._load_token:
                # Superseded by a newer load that started after this one --
                # discard: applying this would revert the view to a stale
                # area/feature set the user (or a later test step) already
                # moved past. `_area_loading` is intentionally left alone --
                # it belongs to whichever load is CURRENT, and either it's
                # already False (the newer one already finished) or the
                # newer one's own done() will clear it when IT finishes.
                return
            self._area_loading = False
            self.progress.stop()
            if error:
                self._set_status("Background tile load failed: %s" % error)
                return
            self._covered_bbox = result["bbox"]
            self._covered_layers = result["layers"]
            self.features = result["features"]
            self._redraw()
            n_tiles = sum(len(ids) for ids in result["tile_ids"].values())
            self._set_status(
                "View updated: %d tile(s) across %d layer(s) covering the area (%d newly decoded), "
                "%d road features." % (
                    n_tiles, len(result["layers"]), result["new_tiles"], len(self.features)))

        BackgroundTask(self.root, do_load, lambda msg: None, done).start()


# ---------------------------------------------------------------------------
# Address entry / letter-keyboard feature (README §10 "v11 -> v12"; hosted ...
# (Details: wiki Map Viewer Tool.)

# Keyboard rows, approximating reference photo #2's alphabetical (not true
# QWERTY) layout. The reference photo's row 3 reads "Ö P Q R S T U" (no
# plain "O" at all) -- reproduced here as "O" instead, a deliberate,
# disclosed deviation from pixel-fidelity: this project's own test data
# needs a working plain "O" to type real names (e.g. "SOFIA"), and the
# task's own guidance is "functionally faithful... not pixel-perfect",
# prioritizing the live enable/disable behavior over exact key placement.
# "Ö"/"ÃÄÆ" (the accented cluster photo #2 also shows) are kept as their
# own always-enabled decorative keys -- this project's data can't currently
# drive live accented-letter narrowing (see road_index_reader.py's
# accented-node-variant finding), and the explicit, documented fail-safe
# policy for this feature is to never confidently disable something we
# can't actually rule out.
SPELLER_KEYBOARD_ROWS = [
    ["A", "B", "C", "D", "E", "F", "G"],
    ["H", "I", "J", "K", "L", "M", "N"],
    ["O", "P", "Q", "R", "S", "T", "U"],
    ["V", "W", "X", "Y", "Z", "-", "Ö", "ÃÄÆ"],
]
SPELLER_DECORATIVE_KEYS = {"Ö", "ÃÄÆ"}  # never disabled -- see comment above

ADDR_LABEL_BG = "#0f2130"    # lighter/bordered label box (photo #1 style)
ADDR_VALUE_BG = "#050d14"    # dark value box (photo #1 style)


class AddressEntryDialog(tk.Frame):
    """"Address entry" screen (reference photo #1), opened by the "NAV"
    bezel button (App.on_bezel_nav()).

    Details: wiki Map Viewer Tool."""

    FIELDS = [("country", hmi.T(576)), ("city", hmi.T(575)), ("street", hmi.T(585))]

    def __init__(self, app, on_done=None):
        super().__init__(app.screen_frame, bg=hmi.HMI_BG)
        self.app = app
        # on_done(entry): set instead of the destination handler (Home edit).
        self.on_done = on_done
        if hasattr(app, "hmi_register"):
            app.hmi_register(self)
        self.active_speller = None

        self.values = {"country": "", "city": "", "street": "", "number": ""}
        # Chosen crossing street (_on_intersect()): {"name", "lon", "lat"} or None.
        self.intersection = None
        self.value_vars = {k: tk.StringVar(value="") for k in self.values}

        header = tk.Frame(self, bg=hmi.HMI_BG)
        header.pack(fill="x", padx=10, pady=(10, 4))
        tk.Label(header, text=hmi.T(578), bg=hmi.HMI_BG, fg=hmi.HMI_FG,
                 font=hmi.HMI_TITLE_FONT).pack(side="left")
        tk.Button(header, text="←", command=self.destroy, bg=hmi.HMI_BTN_BG, fg=hmi.HMI_FG,
                  relief="flat", bd=0, highlightthickness=1, highlightbackground=hmi.HMI_BTN_BORDER, width=3, cursor="hand2").pack(side="right")

        rows = tk.Frame(self, bg=hmi.HMI_BG)
        rows.pack(fill="x", padx=10, pady=4)
        rows.grid_columnconfigure(0, weight=1)
        rows.grid_columnconfigure(1, weight=2)

        self.row_buttons = {}
        for i, (key, label) in enumerate(self.FIELDS):
            tk.Label(rows, text=label, bg=hmi.HMI_BTN_BG, fg=hmi.HMI_FG, anchor="w",
                     font=("Segoe UI", 9), padx=8, pady=6).grid(row=i, column=0, sticky="nsew", pady=2, padx=(0, 4))
            btn = tk.Button(rows, textvariable=self.value_vars[key], anchor="w", bg=hmi.HMI_BTN_BG,
                             fg=hmi.HMI_FG, font=("Segoe UI", 9), relief="flat", bd=0, padx=8, pady=6,
                             cursor="hand2", command=lambda k=key: self._open_speller(k))
            btn.grid(row=i, column=1, sticky="nsew", pady=2)
            self.row_buttons[key] = btn

        num_row = i + 1
        tk.Label(rows, text=hmi.T(579), bg=hmi.HMI_BTN_BG, fg=hmi.HMI_FG, anchor="w",
                 font=("Segoe UI", 9), padx=8, pady=6).grid(row=num_row, column=0, sticky="nsew", pady=2, padx=(0, 4))
        num_frame = tk.Frame(rows, bg=hmi.HMI_BG)
        num_frame.grid(row=num_row, column=1, sticky="nsew", pady=2)
        num_entry = tk.Entry(num_frame, textvariable=self.value_vars["number"], bg=hmi.HMI_BTN_BG,
                              fg=hmi.HMI_FG, insertbackground=hmi.HMI_FG, relief="flat",
                              font=("Segoe UI", 9))
        num_entry.pack(side="left", fill="both", expand=True, ipady=4)
        tk.Button(num_frame, text=hmi.T(577), command=self._on_intersect,
                  bg=hmi.HMI_BTN_BG, fg=hmi.HMI_FG, relief="flat", bd=0, highlightthickness=1, highlightbackground=hmi.HMI_BTN_BORDER,
                  font=("Segoe UI", 8), cursor="hand2").pack(side="left", padx=(6, 0))

        self.status_var = tk.StringVar(value="")
        tk.Label(self, textvariable=self.status_var, bg=hmi.HMI_BG, fg=hmi.HMI_FG_DIM,
                 font=("Segoe UI", 8), anchor="w", wraplength=430, justify="left").pack(
            fill="x", padx=10, pady=(6, 0))

        bottom = tk.Frame(self, bg=hmi.HMI_BG)
        bottom.pack(fill="x", padx=10, pady=12, side="bottom")
        for text, cmd in [
            (hmi.T(583), self._on_save),
            (hmi.T(582), self._on_poi),
            (hmi.T(580), self._on_map),
            (hmi.T(581) if on_done else hmi.T(584), self._on_start),
        ]:
            b = hmi.hmi_button(bottom, text, cmd)
            b.pack(side="left", expand=True, fill="x", padx=3)

        # Show this screen INSIDE the simulated unit's own screen area,
        # covering canvas_frame/status_bar exactly like a real head unit's
        # address-entry screen replaces its map screen (README §10
        # "v12 -> v13") -- never a second OS-level window.
        # With the firmware, the dialog only holds the logic; its screen is
        # the firmware's, drawn in OpenGL (fwm.address_panel).
        self.fw_panel = fwm.address_panel(self) if fwm.available(app) else None
        if self.fw_panel is None:
            self.place(relx=0, rely=0, relwidth=1, relheight=1)
            self.lift()

    def destroy(self):
        """Dismiss this screen, returning to whatever was showing
        underneath (the map view) -- since canvas_frame/status_bar were
        only ever COVERED, never hidden/rebuilt, they simply reappear the
        instant this overlay is gone, with the map's own state completely
        untouched. Also tears down any still-open SpellerDialog child
        screen first (normally already gone by the time a user can reach
        the back arrow or "Start" -- OK/backspace-to-empty already closes
        it -- but this is a cheap, harmless safety net against a stray
        overlay surviving this panel's own dismissal)."""
        sp = self.active_speller
        if sp is not None:
            try:
                if sp.winfo_exists():
                    sp.destroy()
            except tk.TclError:
                pass
        super().destroy()

    def _on_decorative(self, label):
        def handler():
            self.status_var.set("%s: decorative in this read-only map-data viewer." % label)
        return handler

    @staticmethod
    def _intersection_label(cross):
        return "x " + cross["name"]

    def _on_intersect(self):
        """"Intersect.": list the streets crossing the chosen Street (in
        the chosen City) from the disc's intersection data
        (MapData.intersections_for()) and let one be picked; Start then
        jumps to that junction. Looked up on a worker thread."""
        street = self.values.get("street", "").strip()
        if not self.values.get("city", "").strip() or not street:
            self.status_var.set("Intersect.: select a City and a Street first.")
            return
        data = self.app.data
        country, city = self.values.get("country", ""), self.values.get("city", "")
        self.status_var.set("Intersect.: looking up streets crossing %s..." % street)

        def lookup(progress=None):
            return data.intersections_for(country, city, street)

        def done(result, error):
            if not self.winfo_exists():
                return
            if error is not None or result is None:
                self.status_var.set("Intersect.: intersection data is not available yet -- try again in a moment.")
                return
            if not result:
                self.status_var.set("Intersect.: the disc lists no crossing streets for %s." % street)
                return
            self.status_var.set("")

            def on_pick(cross):
                self.intersection = cross
                label = self._intersection_label(cross)
                self.values["number"] = label
                self.value_vars["number"].set(label)
                self.status_var.set("Intersection chosen -- press Start to go there.")

            if fwm.available(self.app):
                self.active_speller = fwm.cross_list(self.app, street, result, on_pick)
            else:
                self.active_speller = IntersectionDialog(self.app, street, result, on_pick)

        BackgroundTask(self.app.root, lookup, lambda msg: None, done).start()

    def _open_speller(self, field_key):
        data = self.app.data
        if field_key in ("country", "city") and (
                data.country_name_index is None or data.city_name_index is None):
            self.status_var.set("Address-entry data still loading -- try again in a moment.")
            return
        if field_key == "street" and data.rt_body is None:
            self.status_var.set("Address-entry data still loading -- try again in a moment.")
            return

        # Required-order scoping (README §10 "v13 -> v14"): the explicit
        # user correction that real nav UX cascades Country -> City ->
        # Street, never showing an unscoped list. City is scoped to the
        # selected Country and Street to the selected City (see MapData.
        # (Details: wiki Map Viewer Tool.)
        if field_key == "city" and not self.values.get("country", "").strip():
            self.status_var.set("Select a Country first.")
            return
        if field_key == "city" and data.resolve_country(self.values.get("country", "")) is None:
            self.status_var.set(
                "%r is not a recognized country -- pick one from the Country list first." %
                self.values.get("country", ""))
            return
        if field_key == "street" and not self.values.get("city", "").strip():
            self.status_var.set("Select a City first.")
            return

        def on_confirm(text):
            self.values[field_key] = text
            self.value_vars[field_key].set(text)
            if field_key != "number" and self.intersection is not None:
                self.intersection = None
                self.values["number"] = ""
                self.value_vars["number"].set("")

        # Stored on self (not just a local variable) so tests can reach the
        # live panel without relying on Tk widget-tree introspection, and ...
        # (Details: wiki Map Viewer Tool.)
        self.active_speller = SpellerDialog(
            self.app, field_key, self.values.get(field_key, ""), on_confirm,
            country_name=self.values.get("country", ""),
            city_name=self.values.get("city", ""))
        return self.active_speller

    def _on_start(self):
        """"Start" (photo #1): resolve the typed City/Street to a real
        coordinate and jump the main map there -- reuses App._jump_to(),
        the SAME code path "search a place, double-click a result" and
        "enter lat/lon, Go" already use (MapData.resolve_address(), which
        in turn reuses MapProject.search()/CtyCache.search() -- the
        already-proven `.il`/`eeu.rd`/`eeu.cty` infrastructure, not the
        `.rt`/`.ct` tries, for this final step -- see resolve_address()'s
        own docstring for why)."""
        entry = self._resolve("Start")
        if entry is None:
            return
        if self.on_done is not None:
            self.destroy()
            self.on_done(entry)
            return
        if hasattr(self.app, "hmi"):
            self.app.hmi.set_destination(hmi.HmiState.entry(entry["name"], entry["lon"], entry["lat"]))
        self.app._update_breadcrumb_coords(entry["lon"], entry["lat"])
        self.app._jump_to(entry["lon"], entry["lat"])
        self.app._set_status("NAV Start: jumped to %s (%.5f, %.5f)." % (entry["name"], entry["lon"], entry["lat"]))
        if hasattr(self.app, "hmi_close_all"):
            self.app.hmi_close_all()
        else:
            self.destroy()

    def _resolve(self, action):
        """The entered address as {"name", "lon", "lat"}, or None (with the
        reason in the status line)."""
        city = self.values.get("city", "").strip()
        street = self.values.get("street", "").strip()
        number = self.values.get("number", "").strip()
        cross = self.intersection
        if cross is not None and self.value_vars["number"].get() == self._intersection_label(cross):
            return {"name": "%s x %s" % (street, cross["name"]), "lon": cross["lon"], "lat": cross["lat"]}
        if not city and not street:
            self.status_var.set("%s: enter at least a City or Street first." % action)
            return None
        result = self.app.data.resolve_address(self.values.get("country", ""), city, street, number)
        if result is None:
            self.status_var.set("%s: could not resolve %r / %r to a real location." % (action, city, street))
            return None
        return {"name": result["label"], "lon": result["lon"], "lat": result["lat"]}

    def _on_save(self):
        """Save: store the address in the destination memory."""
        entry = self._resolve(hmi.T(583))
        if entry is not None:
            self.app.hmi.add_to_memory(hmi.HmiState.entry(entry["name"], entry["lon"], entry["lat"]))
            self.status_var.set("%s: %s" % (hmi.T(811), entry["name"]))

    def _on_poi(self):
        """POI: search POIs around the entered address."""
        entry = self._resolve(hmi.T(582))
        if entry is not None:
            screen = fwm.poi_location if fwm.available(self.app) else hmi.PoiLocationScreen
            screen(self.app, entry["lon"], entry["lat"], hmi.T(721, entry["name"]))

    def _on_map(self):
        """Map: show the address on the map with the Map/GPS crosshair, to
        fine-tune the point before OK."""
        entry = self._resolve(hmi.T(580))
        if entry is None:
            return
        on_ok = self.on_done or self.app.hmi_go_to_destination
        self.app.hmi_close_all()
        self.app.hmi_show_on_map(entry["lon"], entry["lat"])
        if fwm.available(self.app):
            fwm.map_gps(self.app, on_ok)
        else:
            hmi.MapGpsScreen(self.app, on_ok=on_ok)


class IntersectionDialog(tk.Frame):
    """Pick list of the streets crossing a street (AddressEntryDialog's
    "Intersect." button), shown inside the unit's screen on top of the
    Address entry panel, the same way SpellerDialog is. `crossings` is
    MapData.intersections_for()'s list; `on_pick(crossing)` runs on OK or
    double-click, then the panel closes."""

    def __init__(self, app, street, crossings, on_pick):
        super().__init__(app.screen_frame, bg=hmi.HMI_BG)
        self.crossings = crossings
        self.on_pick = on_pick
        if hasattr(app, "hmi_register"):
            app.hmi_register(self)
        header = tk.Frame(self, bg=hmi.HMI_BG)
        header.pack(fill="x", padx=10, pady=(10, 4))
        tk.Label(header, text="Crossing %s (%d)" % (street, len(crossings)), bg=hmi.HMI_BG,
                 fg=hmi.HMI_FG, font=("Segoe UI", 11, "bold")).pack(side="left")
        tk.Button(header, text="←", command=self.destroy, bg=hmi.HMI_BTN_BG, fg=hmi.HMI_FG,
                  relief="flat", bd=0, highlightthickness=1, highlightbackground=hmi.HMI_BTN_BORDER, width=3, cursor="hand2").pack(side="right")
        body = tk.Frame(self, bg=hmi.HMI_BG)
        body.pack(fill="both", expand=True, padx=10, pady=4)
        self.listbox = tk.Listbox(body, bg=hmi.HMI_BTN_BG, fg=hmi.HMI_FG, font=("Segoe UI", 9),
                                  selectbackground=hmi.HMI_BTN_ACTIVE, activestyle="none", relief="flat",
                                  highlightthickness=0)
        scroll = tk.Scrollbar(body, command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.listbox.pack(side="left", fill="both", expand=True)
        for c in crossings:
            self.listbox.insert("end", c["name"])
        self.listbox.selection_set(0)
        self.listbox.bind("<Double-Button-1>", lambda e: self._ok())
        bottom = tk.Frame(self, bg=hmi.HMI_BG)
        bottom.pack(fill="x", padx=10, pady=10, side="bottom")
        hmi.hmi_button(bottom, "OK", self._ok).pack(side="left", expand=True, fill="x", padx=3)
        self.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.lift()

    def _ok(self):
        sel = self.listbox.curselection()
        if not sel:
            return
        cross = self.crossings[sel[0]]
        self.destroy()
        self.on_pick(cross)


class SpellerDialog(tk.Frame):
    """Letter-by-letter keyboard (reference photo #2), opened by clicking a
    Country/City/Street row in AddressEntryDialog.

    **README §10 "v12 -> v13"**: like AddressEntryDialog, this is an
    embedded panel -- a `tk.Frame` sibling of AddressEntryDialog inside the
    SAME `App.screen_frame`, shown via `.place(relx=0, rely=0, relwidth=1,
    relheight=1)` + `.lift()` (so it lands on top of AddressEntryDialog,
    which is itself on top of the map), never a separate OS window. Its
    own `.destroy()` (OK, backspace-to-empty, or the back-arrow button
    below) simply removes this overlay -- AddressEntryDialog was never
    hidden underneath it, only covered, so it's visible again immediately,
    with its own field values completely untouched except for whatever
    `on_confirm` explicitly writes back.

    The core feature: keys that cannot lead to any valid remaining match
    are disabled, recomputed LIVE after every keystroke from the real
    cracked data -- see `_recompute()` below, which is the only place this
    class talks to MapData/road_index_reader.py/city_reader.py; everything
    else here is plain Tk glue."""

    def __init__(self, app, field_key, initial_text, on_confirm, country_name="", city_name=""):
        super().__init__(app.screen_frame, bg=hmi.HMI_BG)
        self.app = app
        self.field_key = field_key
        self.on_confirm = on_confirm
        # The CURRENTLY confirmed value of the field(s) above this one in
        # AddressEntryDialog (README §10 "v13 -> v14") -- `country_name` for
        # the City speller, `city_name` for the Street speller -- used ONLY
        # to scope this speller's own live narrowing (_backing_index()
        # below); never mutated here.
        self.country_name = country_name
        self.city_name = city_name
        if hasattr(app, "hmi_register"):
            app.hmi_register(self)
        self.text_var = tk.StringVar(value=(initial_text or "").upper())
        self.count_var = tk.StringVar(value="")
        self.key_buttons = {}

        header = tk.Frame(self, bg=hmi.HMI_BG)
        header.pack(fill="x", padx=10, pady=(10, 0))
        tk.Label(header, text="%s entry" % field_key.capitalize(), bg=hmi.HMI_BG,
                 fg=hmi.HMI_FG, font=hmi.HMI_TITLE_FONT).pack(side="left")
        tk.Button(header, text="←", command=self.destroy, bg=hmi.HMI_BTN_BG, fg=hmi.HMI_FG,
                  relief="flat", bd=0, highlightthickness=1, highlightbackground=hmi.HMI_BTN_BORDER, width=3, cursor="hand2").pack(side="right")

        top = tk.Frame(self, bg=hmi.HMI_BG)
        top.pack(fill="x", padx=10, pady=(10, 4))
        entry = tk.Entry(top, textvariable=self.text_var, bg=hmi.HMI_BTN_BG, fg=hmi.HMI_FG,
                          insertbackground=hmi.HMI_FG, relief="flat", font=("Segoe UI", 14),
                          state="readonly", readonlybackground=hmi.HMI_BTN_BG, justify="left")
        entry.pack(side="left", fill="both", expand=True, ipady=6)
        tk.Label(top, textvariable=self.count_var, bg=STATUS_BADGE_BG, fg="white",
                 font=("Segoe UI", 9, "bold"), padx=8, pady=4).pack(side="left", padx=(6, 0))
        tk.Button(top, text="⌫", command=self._backspace, bg=hmi.HMI_BTN_BG, fg=hmi.HMI_FG,
                  relief="flat", bd=0, highlightthickness=1, highlightbackground=hmi.HMI_BTN_BORDER, width=3, cursor="hand2").pack(side="left", padx=(6, 0))

        grid = tk.Frame(self, bg=hmi.HMI_BG)
        grid.pack(padx=10, pady=6)
        for r, row in enumerate(SPELLER_KEYBOARD_ROWS):
            for c, key in enumerate(row):
                b = tk.Button(grid, text=key, width=4, font=("Segoe UI", 11, "bold"),
                              command=lambda k=key: self._on_key(k),
                              bg=hmi.HMI_BTN_BG, fg=hmi.HMI_FG, activebackground=hmi.HMI_BTN_ACTIVE,
                              disabledforeground="#5a5d63", relief="flat", bd=0, highlightthickness=1, highlightbackground=hmi.HMI_BTN_BORDER, cursor="hand2")
                b.grid(row=r, column=c, padx=2, pady=2)
                self.key_buttons[key] = b

        bottom = tk.Frame(self, bg=hmi.HMI_BG)
        bottom.pack(fill="x", padx=10, pady=(4, 10))
        tk.Button(bottom, text="$..% 0..9", command=self._decorative("Numeric/symbol keyboard"),
                  bg=hmi.HMI_BTN_BG, fg=hmi.HMI_FG, relief="flat", bd=0, highlightthickness=1, highlightbackground=hmi.HMI_BTN_BORDER,
                  font=("Segoe UI", 8), cursor="hand2").pack(side="left")
        tk.Button(bottom, text="⌨", command=self._decorative("Keyboard layout"),
                  bg=hmi.HMI_BTN_BG, fg=hmi.HMI_FG, relief="flat", bd=0, highlightthickness=1, highlightbackground=hmi.HMI_BTN_BORDER,
                  width=3, cursor="hand2").pack(side="left", padx=4)
        tk.Button(bottom, text="ABC/АБВ", command=self._decorative("Cyrillic input"),
                  bg=hmi.HMI_BTN_BG, fg=hmi.HMI_FG, relief="flat", bd=0, highlightthickness=1, highlightbackground=hmi.HMI_BTN_BORDER,
                  font=("Segoe UI", 8), cursor="hand2").pack(side="left", padx=4)
        self.ok_button = hmi.hmi_button(bottom, "OK", self._on_ok)
        self.ok_button.pack(side="right")

        self.status_var = tk.StringVar(value="")
        tk.Label(self, textvariable=self.status_var, bg=hmi.HMI_BG, fg=hmi.HMI_FG_DIM,
                 font=("Segoe UI", 8), wraplength=320, justify="left").pack(fill="x", padx=10, pady=(0, 8))

        self.fw_panel = None
        self._recompute()

        # Show this keyboard screen on top of the Address Entry panel
        # (itself on top of the map), all still within the SAME simulated
        # screen area (README §10 "v12 -> v13") -- never a second window.
        # With the firmware, its speller (OpenGL) replaces this Tk screen.
        if fwm.available(app):
            self.fw_panel = fwm.speller_panel(self)
        else:
            self.place(relx=0, rely=0, relwidth=1, relheight=1)
            self.lift()

    def _decorative(self, label):
        def handler():
            self.status_var.set("%s: decorative in this read-only map-data viewer." % label)
        return handler

    def _backing_index(self):
        """The exact PrefixNameIndex backing this speller's live narrowing.
        As of README §10 "v14 -> v15", this ALWAYS returns a real,
        exhaustive PrefixNameIndex for all three fields -- there is no
        longer a documented-partial-coverage trie fallback anywhere in this
        method (see `_recompute()`'s own docstring for what's left of that
        old code path and why it's kept).

        Details: wiki Map Viewer Tool."""
        data = self.app.data
        if self.field_key == "country":
            return data.country_name_index
        if self.field_key == "city":
            return data.city_name_index_for_country(self.country_name) or data.city_name_index
        if self.field_key == "street":
            return (data.street_name_index_for_city(self.city_name, country_rec=data.resolve_country(self.country_name))
                    or data.street_name_index_global)
        return None

    def _on_key(self, key):
        if key in ("Ö", "ÃÄÆ"):
            self.status_var.set("Accented/Cyrillic input is decorative in this build (see README §10).")
            return
        if key == "-":
            self.text_var.set(self.text_var.get() + "-")
        else:
            self.text_var.set(self.text_var.get() + key)
        self._recompute()

    def _backspace(self):
        cur = self.text_var.get()
        if cur:
            self.text_var.set(cur[:-1])
            self._recompute()
        else:
            self.destroy()

    def _on_ok(self):
        self.on_confirm(self.text_var.get())
        self.destroy()

    def _recompute(self):
        """The live, per-keystroke narrowing this whole feature is about --
        see README §10 "v11 -> v12" for the original design/validation
        writeup, "v13 -> v14" for the Country->City->Street SCOPING, and
        "v14 -> v15" for making Street's own last fallback exhaustive too.
        Country is backed by an exact `city_reader.PrefixNameIndex` over the
        full closed `eeu.ctr` list (no coverage gaps). City is backed by the
        SAME kind of exact PrefixNameIndex, but SCOPED to only the selected
        Country's own `eeu.cty` records (`MapData.
        city_name_index_for_country()`) instead of all 939,351, falling back
        to the unscoped-but-still-exhaustive `city_name_index` in the
        (expected-unreachable-in-practice) case no Country resolved. Street
        is normally backed by an exact PrefixNameIndex scoped to real
        `eeu.rd` street names inside the selected City's own (padded)
        bounding box (`MapData.street_name_index_for_city()`), falling back
        to the GLOBAL but still exact `MapData.street_name_index_global`
        (README §10 "v14 -> v15") when no City has resolved yet or the
        resolved City has no nearby `.rd` coverage -- as of this session,
        `_backing_index()` ALWAYS returns a real index for all three fields,
        so the `if index is not None:` branch below is now unconditionally
        taken by the live UI.

        Details: wiki Map Viewer Tool."""
        prefix = self.text_var.get()
        index = self._backing_index()
        if index is not None:
            enabled = index.enabled_next_chars(prefix)
            confident = True
            count = index.count_matches(prefix)
            count_text = str(count)
        else:
            data = self.app.data
            enabled, confident = data.street_enabled_next_chars(prefix)
            if not prefix:
                count_text = "?"
            else:
                lookup = rir.rt_lookup_prefix(data.rt_body, prefix)
                if lookup["matched"] != len(prefix) or lookup["node"] is None:
                    count_text = "0"
                else:
                    words = rir.rt_walk_strings(data.rt_body, lookup["node"], max_results=500)
                    count_text = ("%d+" % len(words)) if len(words) >= 500 else str(len(words))

        self.count_var.set(count_text)
        if getattr(self, "fw_panel", None) is not None:
            self.fw_panel.refresh_keys()
        for key, btn in self.key_buttons.items():
            if key in SPELLER_DECORATIVE_KEYS:
                btn.configure(state="normal")
                continue
            k = key.upper()
            allow = (k in enabled) or (not confident)
            btn.configure(state="normal" if allow else "disabled")


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
