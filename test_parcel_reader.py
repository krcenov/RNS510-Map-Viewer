"""
test_parcel_reader.py -- tests for the readers in research/ (parcel_reader
and the others), on small real samples kept under test_data/, so no disc is
needed.

    python test_parcel_reader.py
    python test_parcel_reader.py --map "D:\\path\\EEUZ.MP0" [--catalog-offset 0x26cf63] [--samples 10]

With --map it also decodes randomly chosen tiles of a real road layer.
"""
import argparse, os, random, sys  # noqa: E401

HERE = os.path.dirname(os.path.realpath(__file__))
for _d in (HERE, os.path.join(HERE, 'research')):
    sys.path.insert(0, _d)
import parcel_reader as pr  # noqa: E402,I100

# Tile 170360 of the reference disc's eeuz.mp0 (decompressed), and what it
# holds: header size, the five core section counts, the address lists.
FIXTURE = os.path.join(HERE, 'test_data', 'mp0_tile_' + '170360' + '.bin')
FIXTURE_SIZE = 22224
FIXTURE_COUNTS = dict(positions=255, exc_positions=47, segments=335, nodes=255, shapes=148)
FIXTURE_ADDRESSES = dict(abs=726, short=32, long=0)
# eeu.rd holds this many 67-byte road records.
RD_RECORDS = 8_809_081


def check_fixture():  # the main parcel sample
    with open(FIXTURE, mode='rb') as f:
        blob = f.read()
    assert len(blob) == FIXTURE_SIZE, len(blob)
    p = pr.parse_parcel(bytes(blob))
    assert p['header']['header_size'] == pr.PCL_OFFS_SIZE
    assert p['counts'] == FIXTURE_COUNTS, p['counts']
    # the walk over the nodes ends on the last position (node ids are
    # position indexes, a long node taking two)
    assert p['node_max'] == FIXTURE_COUNTS['positions'] == len(p['positions'])
    assert {k: len(v) for k, v in p['addresses'].items()} == FIXTURE_ADDRESSES
    assert not p['segments_tail'], 'segment records fill their section'

    # Full 326-byte pcl_offs header: agrees with the 17-entry table, the
    # non-empty sections are distinct offsets inside the blob, and the 24
    # adas_shape_counts rows partition the segments (shape rows first).
    # Fixed-size records fill their section exactly once every section's
    # end is known (short_addr: 32 x 11 bytes, then abs_addr_list_2).
    h = pr.read_pcl_offs(blob)
    t = p['header']['table']
    for name, i in (('pos', 0), ('exc_pos', 2), ('node', 4), ('seg', 5),
                    ('abs_addr', 7), ('short_addr', 8), ('shape', 16)):
        assert (h[name + '_list'], h[name + '_cnt']) == t[i], (name, t[i])
    offs = [o for _, o, _ in pr.section_offsets(blob)]
    assert len(set(offs)) == len(offs) and offs[0] == 326 and offs[-1] <= len(blob)
    for name, rec in (('abs_addr', 7), ('short_addr', 11), ('abs_addr_list_2', 7),
                      ('short_addr_list_2', 11)):
        lf = name if name.endswith('_2') else name + '_list'
        cf = lf.replace('_list', '_cnt')
        nxt = [o for o in offs if o > h[lf]]
        assert (min(nxt) if nxt else len(blob)) - h[lf] == rec * h[cf], name
    rows = h['adas_shape_counts']
    assert len(rows) == 24
    assert sum(r['no_of_segments'] for r in rows) == FIXTURE_COUNTS['segments']
    assert sum(r['no_of_segments'] for r in rows if r['shape_present']) == FIXTURE_COUNTS['shapes']
    later = [o for o in offs if o > h['shape_list']]
    assert h['shape_size'] == (min(later) if later else len(blob)) - h['shape_list']

    # ADAS (speed limits): 147 records filling the section, one per
    # segment in ascending order, their per-record speed-limit counts
    # summing to the adas_speed section's count. Moscow embankment:
    # 60 km/h (Russia's urban limit), both-direction or per direction.
    adas = pr.decode_adas(blob)
    assert len(adas) == 147 == h['adas_cnt']
    segs_with = [r['seg'] for r in adas]
    assert segs_with == sorted(set(segs_with)) and segs_with[-1] < FIXTURE_COUNTS['segments']
    assert sum(r['no_of_speed_limits'] for r in adas) == h['adas_speed_cnt']
    both = [r['speed'] for r in adas if r['speed']]
    assert both == [60] * 30, both
    assert sum(1 for r in adas if r['speed_lr'] == 60) == 56
    assert sum(1 for r in adas if r['speed_rl'] == 60) == 56
    assert {r['speed_lr'] for r in adas} | {r['speed_rl'] for r in adas} == {None, 40, 60}

    # Turn restrictions: two multi-segment records (turn_res), mirror images
    # of each other through the short connector segment 128, plus the
    # segment records' restr_left/restr_right bitmasks (simple bans).
    tr = pr.decode_turn_res(blob)
    assert tr == [{'seg': 134, 'direction': 1, 'hand': 1, 'arms': [1, 3]},
                  {'seg': 306, 'direction': 0, 'hand': 1, 'arms': [0, 3]}], tr
    bans = pr.banned_turns(p, blob)
    multi = [b['segs'] for b in bans if b['kind'] == 'multi']
    assert multi == [[134, 128, 306], [306, 128, 134]], multi
    simple = [b for b in bans if b['kind'] == 'simple']
    assert len(simple) == 466 and sum(b['uturn'] for b in simple) == 195, len(simple)
    refs = {nd['node']: nd['refs'] for nd in p['nodes']}
    for b in simple:  # every ban is between two roads that really meet there
        assert b['segs'][0] in [s for s, _ in refs[b['node']]], b
        assert b['segs'][1] in [s for s, _ in refs[b['node']]], b

    # Signposts (attr section): 11 records chaining through the section,
    # every one on a real segment, texts as language-tagged variants.
    signs = pr.decode_signposts(blob)
    assert len(signs) == 11 == h['attr_cnt'], len(signs)
    assert all(s['attr_id'] == 1 and s['seg'] < FIXTURE_COUNTS['segments'] for s in signs)
    assert {(s['level'], s['type']) for s in signs} <= {(0, 1), (1, 1), (0, 4), (1, 4)}
    first = signs[0]
    assert (first['seg'], first['level'], first['type']) == (28, 0, pr.SIGN_TYPE_DESTINATION), first
    assert pr.split_sign_text(first['text'])[0] == [(67, 'SOFIYSKAYA NABEREZHNAYA'),
                                                   (66, 'СОФИЙСКАЯ НАБЕРЕЖНАЯ')], first['text']

    # Z-levels (alt / exc_alt): signed grade-separation levels per node.
    z_pos, z_exc = pr.decode_z_levels(blob)
    assert len(z_pos) == h['alt_cnt'] == 11 and len(z_exc) == h['exc_alt_cnt'] == 3
    assert set(z_pos.values()) == {1} and set(z_exc.values()) == {1}
    assert all(i < FIXTURE_COUNTS['positions'] for i in z_pos)
    assert all(i < FIXTURE_COUNTS['exc_positions'] for i in z_exc)

    # Lanes: lane_offs offsets are byte offsets into `lane` (3 bytes per
    # lane); connections point at real junction slots (1-based arms).
    lanes, conns = pr.decode_lanes(blob)
    assert (len(lanes), sum(len(v) for v in lanes.values()), len(conns)) == (165, 480, 232)
    assert sum(len(v) for v in lanes.values()) == h['lane_cnt']
    assert [l['arrows'] for l in lanes[27]] == [1, 1, 1]        # 3 x straight
    assert {l['flow'] for v in lanes.values() for l in v} <= {2, 3}
    slots = {nd['node']: nd['refs'] for nd in p['nodes']}
    for c in conns:
        seg = p['segments'][c['seg']]
        if seg['marker'] & (2 if c['hand'] else 1):
            continue  # junction in a neighbouring parcel
        r = slots[seg['right_node'] if c['hand'] else seg['left_node']]
        assert all(1 <= a1 <= len(r) for a1, _ in c['arms']), c
        assert all(1 <= f <= len(lanes[c['seg']]) for f, _ in c['pairs']), c
    # node_slots() on the nodes section alone == the full node decode
    hdr = p['header']
    n_off, _ = hdr['nodes']
    n_size = pr._section_size(blob, hdr['table'], pr.TAB_NODES)
    assert pr.node_slots(blob[n_off:n_off + n_size]) == slots

    # nodes and segments agree: a node's slot sets that end of its segment
    # to the node, and every segment end indexes its position list
    nseg = len(p['segments'])
    for node in p['nodes']:
        nd = node
        for si, end in nd['refs']:
            assert si < nseg and p['segments'][si][end + '_node'] == nd['node'], (nd['node'], si, end)
    for s in p['segments']:
        for end, bit in (('left', 1), ('right', 2)):
            pool = p['exc_positions'] if s['marker'] & bit else p['positions']
            assert 0 <= s[end + '_node'] < len(pool), (s['seg'], end)
    # shapes belong to the first shape_count segments
    assert [s['hasShape'] for s in p['segments']] == [k < FIXTURE_COUNTS['shapes'] for k in range(nseg)]

    # one polyline per segment, from its left node to its right node, close
    # to the parcel (shape points may stray a little past the nodes)
    polys = list(pr.build_polylines(p))
    assert [q['seg'] for q in polys] == list(range(nseg))
    lo_x, lo_y, hi_x, hi_y = pr.parcel_bbox(p)
    margin = 5000
    for q in polys:
        s = p['segments'][q['seg']]
        assert q['points'][0] == pr.node_coord(s, 'left', p['positions'], p['exc_positions'])
        assert q['points'][-1] == pr.node_coord(s, 'right', p['positions'], p['exc_positions'])
        assert all(lo_x - margin <= x <= hi_x + margin and lo_y - margin <= y <= hi_y + margin
                   for x, y in q['points']), q['seg']

    # address records point at real segments and real eeu.rd roads
    assert all(a['seg'] < nseg and 0 <= a['road_id'] < RD_RECORDS for a in p['addresses']['abs'])

    print('fixture: OK (%d bytes, %d polylines)' % (len(blob), len(polys)))
    return (p, polys)


# Second fixture: tile 114988 (southern Poland, 20.06E 49.69N), with
# conditional speed limits -- Poland's 60 km/h night limit in built-up
# areas (base 50, 23:00-05:00).
FIXTURE_COND = os.path.join(HERE, 'test_data', 'mp0_tile_114988.bin')


# Third fixture: tile 99549 (central Turkey, 36.41E 39.37N), with traffic
# signs (curves, winding road, no overtaking) and overtaking zones.
FIXTURE_SIGNS = os.path.join(HERE, 'test_data', 'mp0_tile_99549.bin')


def check_traffic_sign_fixture():
    blob = open(FIXTURE_SIGNS, 'rb').read()
    assert len(blob) == 2554, len(blob)
    h = pr.read_pcl_offs(blob)
    signs = pr.decode_traffic_signs(blob)
    assert len(signs) == h['traffic_sign_cnt'] == 18, len(signs)
    assert all(s['seg'] < h['seg_cnt'] and s['direction'] in (1, 2) for s in signs)
    types = [s['type'] for s in signs]
    assert types == [1, 12, 15, 15, 17, 0, 1, 1, 18, 19, 18, 0, 0, 1, 15, 0, 16, 0], types
    # category follows the type group: overtaking signs 1, warnings 3
    assert all(s['category'] == (1 if s['type'] in (0, 1) else 3) for s in signs)
    assert signs[1]['prewarning_text'] == '200M(TUR)' and signs[1]['duration_text'] is None
    texts = sum(len(s[k]) + 1 for s in signs for k in ('duration_text', 'prewarning_text') if s[k])
    assert texts == h['traffic_sign_total_text_length'], texts
    # Every overtaking record points at a "no overtaking" (type 0) sign in
    # traffic_sign followed by traffic_sign_exc (here one exc sign, index 18).
    exc = pr.decode_traffic_signs_exc(blob)
    assert len(exc) == h['traffic_sign_exc_cnt'] == 1 and exc[0]['type'] == 0, exc
    ov = pr.decode_overtaking(blob)
    assert len(ov) == h['overtaking_cnt'] == 15, len(ov)
    allsigns = signs + exc
    assert all(allsigns[o['sign_index']]['type'] == 0 for o in ov), ov
    print(f'traffic sign fixture: OK ({len(signs)} signs, {len(ov)} overtaking zone records)')


def check_conditional_fixture():
    blob = open(FIXTURE_COND, 'rb').read()
    assert len(blob) == 3516, len(blob)
    h = pr.read_pcl_offs(blob)
    adas = pr.decode_adas(blob)
    speeds = pr.decode_adas_speed(blob)
    oots = pr.decode_adas_oot(blob)
    assert len(speeds) == h['adas_speed_cnt'] == sum(r['no_of_speed_limits'] for r in adas)
    assert len(oots) == h['adas_oot_cnt'] == sum(s['no_of_op_or_time'] for s in speeds)
    cond = pr.decode_adas_conditions(blob, adas=adas)
    recs = [c for lst in cond.values() for c in lst]
    assert len(recs) == 10, len(recs)
    base = {r['seg']: r['speed'] or max(r['speed_lr'] or 0, r['speed_rl'] or 0) for r in adas}
    for seg, lst in cond.items():
        assert base[seg] == 50, (seg, base[seg])
        for c in lst:
            assert (c['speed'], c['type'], c['time_zone_id']) == (60, 4, 1), c
            # postfix: [23:00 +1h] [00:00 +5h] OR, in either order
            kinds = [t['type'] for t in c['times']]
            assert kinds == [4, 4, 2], kinds
            windows = sorted((t['start_hour'], t['duration_hours']) for t in c['times'][:2])
            assert windows == [(0, 5), (23, 1)], windows
    print(f'conditional fixture: OK ({len(recs)} conditional limits, 60 km/h 23:00-05:00)')


# Fourth fixture: an eeuz.fea background-map parcel (layer 0, cell 278/124,
# central Sofia), decoded with research/feature_reader.py.
FIXTURE_FEA = os.path.join(HERE, 'test_data', 'fea_parcel_0_278_124.bin')


def check_fea_fixture():
    import collections
    import feature_reader as fr
    blob = open(FIXTURE_FEA, 'rb').read()
    assert len(blob) == 13088, len(blob)
    feats = fr.decode_parcel(blob)
    assert len(feats) == 85, len(feats)
    types = collections.Counter(f[1] for f in feats)
    assert types[55] == 52 and types[14] == 5 and types[35] == 1, types
    # First feature: the land polygon, a box filling the whole 16000 x 8000
    # parcel around its centre.
    cat, typ, _, _, _, _, pts = feats[0]
    corners = fr.accumulate(pts).tolist()
    assert (cat, typ) == (fr.CAT_POLY, 11), (cat, typ)
    assert corners == [[8000, -4000], [-8000, -4000], [-8000, 4000], [8000, 4000]], corners
    names = {fr.split_names(f[5])[0][1]: f for f in feats if f[5]}
    sofia = fr.split_names(names['SOFIA'][5])
    assert len(sofia) == 10 and (41, 'SZÓFIA') in sofia, sofia
    # Borisova gradina's label point, relative to the parcel centre
    # (23.30885E 42.67631N): 23.33763E 42.69039N.
    att = names['BORISOVA GRADINA'][4]
    assert names['BORISOVA GRADINA'][1] == 55 and len(att) == 10
    assert fr.struct.unpack_from('>hh', att, 2) == (2878, 1408)
    # A (0, 0) delta after the first point splits a chain into pieces; the
    # delta after it moves to the next piece's start without drawing.
    import numpy as np
    chain = np.array([[5, 3], [2, -1], [0, 0], [10, 0], [1, 1], [0, 0], [0, 0], [2, 2]])
    coords, parts = fr.split_parts(chain)
    assert coords.tolist() == [[5, 3], [7, 2], [17, 2], [18, 3], [20, 5]], coords
    assert parts == [(0, 2), (2, 4), (4, 5)], parts
    rail = [f for f in feats if f[1] == 200][0]
    assert len(fr.split_parts(rail[6])[1]) > 1
    # Point-in-area: Borisova gradina in degrees (layer 0 cell centre
    # 2330885/4267631, 1 local unit = 1e-5 degree) contains its own middle,
    # not a point 1 km west of it.
    coords, parts = fr.split_parts(names['BORISOVA GRADINA'][6])
    lon = (2330885 + coords[:, 0]) * 1e-5
    lat = (4267631 + coords[:, 1]) * 1e-5
    park = fr.Feature(fr.CAT_POLY, 55, 0, 0, 0, 0, [], lon, lat, parts, None, b'')
    assert fr.polygon_contains(park, 23.343, 42.684)
    assert not fr.polygon_contains(park, 23.330, 42.684)
    # Road-number label attributes: label_type 137 = motorway (class 2),
    # importance group 4; byte 3 = eeu.ctr country 19 (Bulgaria).
    lbl = fr.Feature(fr.CAT_LABEL, 195, 0, 0, 137, 0, [(13, 'A1')], lon[:1], lat[:1],
                     [(0, 1)], None, bytes([137, 0, 0, 19]))
    assert fr.route_label_info(lbl) == (2, 4, 19), fr.route_label_info(lbl)
    assert fr.ROUTE_CLASSES[2] == 'motorway'
    assert fr.route_label_info(park) is None
    print(f'fea fixture: OK ({len(feats)} features, {types[55]} parks)')


def check_tmc_records():
    """eeu.tmc location records (research/tmc_reader.py), using real bytes
    of table 117 locations 7001 and 7003 from the reference disc."""
    import tmc_reader as tr
    p = tr.decode_location(bytes.fromhex('01f541441505008a09'))
    assert (p['total_chains'], p['internal_chains']) == (1, 0)
    c = p['chains'][0]
    # vseg_id = mp0 tile << 12 | segment; side is bit 31 of the same u32
    assert (c['vseg_id'], c['tile'], c['seg'], c['side']) == (356794869, 87108, 501, 0), c
    assert c['no_of_segments'] == 5
    assert (c['start_exception_arm'], c['start_exception_valid']) == (2, True)
    assert (c['end_exception_arm'], c['end_exception_valid']) == (0, True)
    assert p['exploration_points'] == [(1, 1)]
    n = tr.decode_location(bytes.fromhex('012f1146954300a9121212111212'))
    c = n['chains'][0]
    assert (c['tile'], c['seg'], c['side'], c['no_of_segments']) == (87137, 303, 1, 67), c
    assert n['exploration_points'] == [(2, 2)] * 3 + [(1, 2)] + [(2, 2)] * 2
    assert tr.decode_location(b'') is None
    # Junction decisions: two per exploration-point byte, arm0 then arm1.
    assert tr.location_decisions(n) == [2, 2, 2, 2, 2, 2, 1, 2, 2, 2, 2, 2]
    print('tmc records: OK (vseg_id -> mp0 tile/segment, exception arms, exploration points)')


def check_node_rank():
    """Node `rank` (s/lRank) is the coarsest road layer 0-4 holding the same
    junction; the Moscow fixture tile has junctions reaching mg layers."""
    import collections
    p = pr.parse_parcel(open(FIXTURE, 'rb').read())
    ranks = collections.Counter(nd['rank'] for nd in p['nodes'])
    assert set(ranks) <= {0, 1, 2, 3, 4}, ranks
    assert ranks[0] > 0 and sum(v for r, v in ranks.items() if r > 0) > 0, ranks
    print(f'node rank: OK ({dict(sorted(ranks.items()))})')


def check_iof_records():
    """eeu.iof countAndType (research/iof_reader.py): count = bits 0-14,
    type = bit 15 of one u16 -- the "0x80" common case is type 1."""
    import numpy as np
    import iof_reader as ir
    raw = bytes.fromhex('000000000580') + bytes.fromhex('a0b10b002c01')
    recs = np.frombuffer(raw, dtype=ir._IOF_DTYPE)
    assert ir.record_count(recs).tolist() == [5, 300]
    assert ir.record_type(recs).tolist() == [1, 0]
    assert ir.anchor_indices(recs).tolist() == [1]
    assert int(recs['offset'][1]) == 0x000BB1A0
    print('iof records: OK (15-bit count, type bit)')


def check_il_entries():
    """eeu.il entries (research/il_reader.py): roadID, vnodeID = mp0
    tile << 12 | node, 3 zero bytes, NUL-terminated name. Uses the real
    vnodeID of the Hristo Botev / Aleksandar Stamboliyski junction in
    Sofia (tile 88146, node 216)."""
    import struct
    import tempfile
    import il_reader as il
    vnode = 88146 << 12 | 216
    body = b''.join(struct.pack('<II', road, v) + b'\0\0\0' + name + b'\0' for road, v, name in (
        (1001, vnode, b'BULEVARD HRISTO BOTEV'),
        (1002, 88146 << 12 | 208, b'ULITSA POZITANO'),
        (1003, vnode, b'BULEVARD ALEKSANDAR STAMBOLIYSKI')))
    with tempfile.NamedTemporaryFile(suffix='.il', delete=False) as f:
        f.write(b'\0' * il.HEADER_SIZE + body)
    try:
        lst = il.IntersectionList(f.name)
        assert len(lst) == 3 and lst.road.tolist() == [1001, 1002, 1003]
        at = [(road, name) for _, road, name in lst.entries_at(88146, 216)]
        assert at == [(1001, 'BULEVARD HRISTO BOTEV'), (1003, 'BULEVARD ALEKSANDAR STAMBOLIYSKI')], at
        assert lst.entries_at(88146, 217) == []
    finally:
        os.unlink(f.name)
    print('il entries: OK (vnodeID -> mp0 junction)')


def check_maplabel_styles():
    """Road-number badge styles from the head unit's maplabel.cfg
    (research/maplabel_styles.py): German Autobahn = number only in a blue
    hexagon, unlisted countries fall back to "???", local roads (type 5)
    get no badge there."""
    import maplabel_styles as m
    assert m.label_style('DEU', 2, 'A6') == ('rect_hexagon_ext', '6', '#f8f8f8', '#000000', '#2848b0')
    assert m.label_style('DEU', 3, 'B96')[1:] == ('96', '#000000', '#000000', '#e0d810')
    assert m.label_style('ITA', 2, 'A14')[0] == 'rect_hexagon_circ' and m.label_style('ITA', 2, 'A14')[4] == '#207020'
    assert m.label_style('BGR', 1, 'E-80') == ('rect_frame', 'E-80', '#f8f8f8', '#f8f8ff', '#207020')
    assert m.label_style('BGR', 5, '1') is None
    print(f'maplabel styles: OK ({len(m.STYLES)} country/type entries)')


A_HDD_1500 = os.path.join(HERE, 'BASE', 'Firmware', '1500', 'APPS', 'SILVER_1', 'RNSMIDEC', 'PROG',
                          'A_HDD.frg')


def check_hmi_text():
    """Language-table reader (research/bgl_reader.py) on a synthetic table,
    and every menu label in rns510_hmi.HMI_TEXT against firmware 1500's
    English table when that firmware image is present."""
    import struct
    import bgl_reader as bgl
    import rns510_hmi as hmi
    words = ['Select', 'Repeat', 'CD list']
    text = b''.join(w.encode('utf-16-be') for w in words)
    ints, off = [len(words)], 0
    for w in words:
        n = len(w.encode('utf-16-be'))
        ints += [off, n]
        off += n
    blob = (b'junk' + text + b'\xac\xed\x00\x05ur\x00\x02[I' + b'\0' * 8 + b'\x02\x00\x00xp'
            + struct.pack('>I', len(ints)) + struct.pack('>%di' % len(ints), *ints))
    assert bgl.find_tables(blob) == [(4, words)]
    assert bgl.english_table(blob) == words
    if not os.path.exists(A_HDD_1500):
        print(f'hmi text: OK (synthetic only; {A_HDD_1500} not present)')
        return
    with open(A_HDD_1500, 'rb') as f:
        en = bgl.english_table(f.read())
    assert en is not None and len(en) == 3425
    bad = {i: (t, en[i]) for i, t in hmi.HMI_TEXT.items() if en[i] != t}
    assert not bad, bad
    print(f'hmi text: OK ({len(hmi.HMI_TEXT)} labels match Language_EnglishUK.bgl)')


def check_hmi_firmware():
    """Firmware screen layouts, keyboards and skins (research/hmi_firmware.py)
    from firmware 1500, when present."""
    if not os.path.exists(A_HDD_1500):
        print('hmi firmware: skipped (firmware 1500 not present)')
        return
    import hmi_firmware as h
    fw = h.HmiFirmware(A_HDD_1500)
    screens = fw.screens()
    assert len(screens) == 865
    addr = screens['Menu_NAV_DEST_INPUT_ADDRESS_MAIN_EU']
    city = h.find_node(addr, 'Button_City_1')
    assert city['Bounds'] == [10, 155, 200, 80] and city['Appearances'] == 51
    assert h.find_node(city, 'LabelText_3')['LabelIdx'] == 575
    assert h.find_node(addr, 'Close_Button_1')['Bounds'] == [700, 0, 100, 75]
    keys = [k for k in fw.keyboards()['Upper_Match'] if not k['sub']]
    assert (keys[0]['label'], keys[0]['x'], keys[0]['y'], keys[0]['w'], keys[0]['h']) == ('A', 10, 75, 97, 80)
    assert [k['template'] for k in keys].count('ButtonDel') == 2
    tpl = h.list_templates(fw, screens['Menu_SETUP_MAIN'], 'List_1')
    assert len(tpl) == 10 and tpl[0]['Bounds'] == [0, 0, 390, 80]
    skin = h.HmiSkin(fw, 'HighLine/Day')
    assert skin.colors[59] == (24, 16, 72, 255)
    img, hotspots = skin.render(addr, {'Text_1': 'BALGARIA'})
    assert img.size == (800, 480) and hotspots[0][0] == 'Button_MAP_1'
    assert skin.image(13727).size == (100, 74)
    print(f'hmi firmware: OK ({len(screens)} screens, {len(fw.keyboards())} keyboards)')


def check_map(path, catalog_offset=None, samples=10):  # noqa: C901
    """Decode `samples` random tiles of a real road layer and check each:
    one polyline per segment, all close to the tile's positions."""
    cat = pr.read_catalog(path, catalog_offset=catalog_offset)
    print('%s: %d tiles, directory at %#x' % (path, cat['num_tiles'], cat['table_offset']))
    for idx in sorted(random.Random(2026).sample(range(cat['num_tiles']), min(samples, cat['num_tiles']))):
        p = pr.parse_parcel(pr.read_parcel_blob(path, idx, catalog=cat))
        polys = list(pr.build_polylines(p))
        assert len(polys) == p['counts']['segments'], idx
        box = pr.parcel_bbox(p)
        if box is not None:
            lo_x, lo_y, hi_x, hi_y = box
            bad = [q['seg'] for q in polys for x, y in q['points']
                   if not (lo_x - 10000 <= x <= hi_x + 10000 and lo_y - 10000 <= y <= hi_y + 10000)]
            assert not bad, (idx, bad[:5])
        print('  tile %d: %s' % (idx, p['counts']))
    print('map sample: OK (%d tiles)' % min(samples, cat['num_tiles']))


def main(argv=None):  # noqa: C901
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument('--map', help='a road layer file: EEUZ.MP0 or EEUZ.MG1..MG4')
    ap.add_argument('--catalog-offset', type=lambda v: int(v, 0), default=0x26CF63,
                    help='its directory table offset (hex ok)')
    ap.add_argument('--samples', type=int, default=10, help='tiles to decode')
    args = ap.parse_args(args=argv)
    check_fixture()  # first: the core sections
    check_conditional_fixture()
    check_traffic_sign_fixture()
    check_fea_fixture()
    check_tmc_records()
    check_iof_records()
    check_il_entries()
    check_node_rank()
    check_maplabel_styles()
    check_hmi_text()
    check_hmi_firmware()
    if args.map:
        check_map(args.map, catalog_offset=args.catalog_offset, samples=args.samples)
    return 0


if __name__ == "__main__":
    sys.exit(main())
