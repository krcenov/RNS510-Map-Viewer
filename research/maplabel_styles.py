"""Road-number label styles from the head unit's maplabel.cfg (firmware
1500, A_HDD.frg, "V2.0 03-july-2007"). Write-up: wiki page
"Zoom-Levels-and-Detail" (section maplabel.cfg).

STYLES[(iso3, label type)] = (style, pattern, text colour, border colour,
background colour, importance). Label type = the road-number class
(1 E-road, 2 motorway, 3 national, 4 regional, ...; eeuz.fea
route_label_info()). Colours are indices into LABEL_COLORS (the
firmware palette's Labeling/Colors/Label_custom_NN, day values). A
country without an entry for a type uses "???"; a type missing there
too gets no label. `pattern` (a regular expression) picks the part of
the road number that is shown, e.g. "6" from "A6".
"""

import re

LABEL_COLORS = {
    0: "#f8f8ff", 1: "#e0d810", 2: "#000000", 3: "#2848b0", 4: "#2848b0",
    5: "#207020", 6: "#b02020", 7: "#787878", 8: "#000000",
    14: "#f8f8f8", 15: "#e0d810", 16: "#000000", 17: "#2848b0", 18: "#2848b0", 19: "#207020",
}

STYLES = {
    ('???', 1): ('rect_frame', None, 14, 0, 5, 15),
    ('???', 2): ('rect_frame', None, 14, 0, 3, 15),
    ('???', 3): ('rect_frame', None, 16, 2, 1, 14),
    ('???', 4): ('rect', None, 16, 2, 0, 14),
    ('AND', 1): ('rect_frame', None, 14, 0, 5, 15),
    ('AUS', 1): ('rect_frame', None, 15, 1, 5, 15),
    ('AUS', 2): ('rect_frame', None, 16, 2, 0, 14),
    ('AUS', 3): ('rect_frame', None, 14, 0, 3, 13),
    ('AUS', 4): ('rect_frame', None, 17, 3, 0, 12),
    ('AUS', 5): ('rect', None, 15, 1, 5, 11),
    ('AUS', 6): ('rect', None, 15, 1, 5, 10),
    ('AUT', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('AUT', 2): ('rect_roundframe', None, 14, 0, 3, 15),
    ('AUT', 3): ('rect_roundframe', None, 14, 2, 4, 14),
    ('AUT', 4): ('rect_roundframe', '\\d+[A-Za-z]{0,1}', 14, 2, 4, 14),
    ('BEL', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('BEL', 2): ('rect_roundframe', None, 16, 2, 0, 15),
    ('BEL', 3): ('rect_hexagon_ext', None, 14, 3, 3, 14),
    ('CAN', 1): ('bitmap', '\\d+[A-Za-z]{0,1}', 16, 6, 3, 15),
    ('CAN', 2): ('bitmap', '\\d+[A-Za-z]{0,1}', 14, 2, 0, 14),
    ('CAN', 3): ('bitmap', '\\d+[A-Za-z]{0,1}', 16, 2, 0, 13),
    ('CHE', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('CHE', 2): ('rect_hexagon', '\\d+[A-Za-z]{0,1}', 14, 2, 6, 15),
    ('CHE', 3): ('rect_roundframe', None, 14, 0, 3, 14),
    ('CHN', 1): ('shield', None, 19, 5, 1, 15),
    ('CHN', 2): ('shield', None, 17, 3, 1, 14),
    ('CZE', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('CZE', 2): ('rect_hexagon_ext', '\\d+[A-Za-z]{0,1}', 14, 6, 6, 15),
    ('CZE', 3): ('rect_hexagon_ext', None, 14, 3, 3, 14),
    ('CZE', 4): ('rect_hexagon_ext', None, 14, 3, 3, 13),
    ('CZE', 5): ('rect_hexagon_ext', None, 14, 3, 3, 12),
    ('DEU', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('DEU', 2): ('rect_hexagon_ext', '\\d+[A-Za-z]{0,1}', 14, 2, 3, 15),
    ('DEU', 3): ('rect_hexagon_ext', '\\d+[A-Za-z]{0,1}', 16, 2, 1, 14),
    ('DNK', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('DNK', 2): ('rect_roundframe', None, 16, 2, 1, 15),
    ('DNK', 3): ('rect_roundframe', None, 16, 2, 0, 14),
    ('ESP', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('ESP', 2): ('rect_roundframe', None, 14, 0, 3, 15),
    ('ESP', 3): ('rect_roundframe', None, 14, 0, 6, 14),
    ('FIN', 1): ('rect_frame', None, 14, 0, 5, 15),
    ('FIN', 2): ('rect_frame', None, 14, 0, 6, 15),
    ('FIN', 3): ('rect_frame', None, 16, 2, 1, 14),
    ('FIN', 4): ('rect_frame', None, 16, 2, 0, 13),
    ('FIN', 5): ('rect', None, 14, 0, 3, 12),
    ('FRA', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('FRA', 2): ('rect_roundframe', None, 14, 2, 6, 15),
    ('FRA', 3): ('rect_roundframe', None, 14, 2, 6, 14),
    ('FRA', 4): ('rect_roundframe', None, 16, 2, 1, 13),
    ('GBR', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('GBR', 2): ('rect_roundframe', None, 14, 0, 3, 15),
    ('GBR', 3): ('rect_roundframe', None, 14, 0, 5, 14),
    ('GBR', 4): ('rect_roundframe', None, 14, 0, 5, 13),
    ('GRC', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('GRC', 2): ('rect_hexagon', '\\d+[A-Za-z]{0,1}', 14, 2, 5, 15),
    ('GRC', 3): ('rect_roundframe', None, 17, 2, 0, 14),
    ('HKG', 1): ('shield', None, 19, 5, 1, 15),
    ('HKG', 2): ('shield', None, 17, 3, 1, 14),
    ('HUN', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('HUN', 2): ('rect_roundframe', None, 14, 0, 3, 15),
    ('HUN', 3): ('rect_roundframe', None, 14, 0, 5, 14),
    ('IRL', 1): ('rect_frame', None, 14, 0, 3, 15),
    ('IRL', 2): ('rect_frame', None, 15, 0, 5, 14),
    ('IRL', 3): ('rect_frame', None, 16, 2, 0, 13),
    ('ITA', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('ITA', 2): ('rect_hexagon_circ', None, 14, 5, 5, 15),
    ('ITA', 3): ('rect_hexagon_ext', None, 14, 3, 3, 14),
    ('ITA', 4): ('rect_roundframe', None, 16, 3, 0, 13),
    ('LIE', 1): ('rect_frame', None, 14, 0, 5, 15),
    ('LIE', 2): ('rect_frame', None, 16, 2, 0, 15),
    ('LIE', 3): ('rect_frame', None, 14, 0, 3, 14),
    ('LUX', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('LUX', 2): ('rect_roundframe', None, 16, 2, 0, 15),
    ('LUX', 3): ('rect_hexagon_ext', None, 14, 3, 3, 14),
    ('MCO', 1): ('rect_frame', None, 14, 0, 5, 15),
    ('MCO', 2): ('rect_frame', None, 14, 0, 6, 15),
    ('MCO', 3): ('rect', None, 14, 0, 6, 14),
    ('MCO', 4): ('rect', None, 16, 2, 1, 13),
    ('MEX', 1): ('rect_frame', '\\d+[A-Za-z]{0,1}', 14, 0, 5, 15),
    ('MEX', 2): ('rect_frame', '\\d+[A-Za-z]{0,1}', 14, 0, 3, 15),
    ('MEX', 3): ('rect_frame', '\\d+[A-Za-z]{0,1}', 16, 2, 1, 14),
    ('MEX', 4): ('rect', '\\d+[A-Za-z]{0,1}', 16, 2, 0, 14),
    ('NLD', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('NLD', 2): ('rect_roundframe', None, 14, 2, 6, 15),
    ('NLD', 3): ('rect_roundframe', None, 16, 2, 1, 14),
    ('NLD', 4): ('rect_roundframe', None, 16, 2, 1, 13),
    ('NOR', 1): ('rect_frame', None, 14, 0, 5, 15),
    ('NOR', 2): ('rect_frame', None, 16, 2, 0, 14),
    ('POL', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('POL', 2): ('rect_roundframe', None, 14, 0, 6, 15),
    ('POL', 3): ('rect_roundframe', None, 14, 0, 6, 14),
    ('POL', 4): ('rect_roundframe', None, 14, 2, 6, 13),
    ('POL', 5): ('rect_roundframe', None, 16, 2, 1, 12),
    ('PRT', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('PRT', 2): ('style_round_half', None, 14, 0, 3, 15),
    ('PRT', 3): ('style_round_half', None, 14, 2, 5, 14),
    ('PRT', 4): ('style_round_half', None, 14, 2, 5, 13),
    ('PRT', 5): ('style_round_half', None, 14, 2, 5, 12),
    ('SGP', 1): ('rect', None, 15, 1, 5, 14),
    ('SMR', 1): ('rect_frame', None, 14, 0, 5, 15),
    ('SMR', 2): ('rect_frame', None, 14, 0, 5, 15),
    ('SMR', 3): ('rect_frame', None, 14, 0, 3, 14),
    ('SMR', 4): ('rect_frame', None, 14, 0, 3, 13),
    ('SVK', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('SVK', 2): ('rect_hexagon_ext', '\\d+[A-Za-z]{0,1}', 14, 6, 6, 15),
    ('SVK', 3): ('rect_hexagon_ext', None, 14, 3, 3, 14),
    ('SVK', 4): ('rect_hexagon_ext', None, 14, 3, 3, 13),
    ('SVK', 5): ('rect_hexagon_ext', None, 14, 3, 3, 12),
    ('SWE', 1): ('rect_hexagon_ext', None, 14, 2, 5, 15),
    ('SWE', 2): ('rect_roundframe', None, 14, 0, 3, 15),
    ('SWE', 3): ('rect_roundframe', None, 16, 2, 0, 14),
    ('USA', 1): ('bitmap', '\\d+[A-Za-z]{0,1}', 14, 6, 3, 15),
    ('USA', 2): ('bitmap', '\\d+[A-Za-z]{0,1}', 16, 2, 0, 14),
    ('USA', 3): ('bitmap', '\\d+[A-Za-z]{0,1}', 16, 2, 0, 13),
    ('USA', 4): ('bitmap', '\\d+[A-Za-z]{0,1}', 16, 2, 0, 12),
    ('VAT', 1): ('rect_frame', None, 14, 0, 5, 15),
    ('VAT', 2): ('rect_frame', None, 14, 0, 5, 15),
    ('VAT', 3): ('rect_frame', None, 14, 0, 3, 14),
    ('VAT', 4): ('rect_frame', None, 14, 0, 3, 13),
    ('ZAF', 1): ('pentagon', '\\d+[A-Za-z]{0,1}', 15, 0, 5, 15),
    ('ZAF', 2): ('rhombus', '\\d+[A-Za-z]{0,1}', 15, 0, 5, 14),
    ('ZAF', 3): ('rhombus', '\\d+[A-Za-z]{0,1}', 15, 0, 5, 13),
}


def label_style(iso3, label_type, text):
    """(style, shown text, text colour, border colour, background colour) for
    a road number, or None when the head unit shows no label for it."""
    entry = STYLES.get((iso3, label_type)) or STYLES.get(("???", label_type))
    if entry is None:
        return None
    style, pattern, fg, border, bg, _ = entry
    shown = text
    if pattern:
        m = re.search(pattern, text)
        if m:
            shown = m.group(0)
    color = lambda i: LABEL_COLORS.get(i, "#000000")
    return style, shown, color(fg), color(border), color(bg)
