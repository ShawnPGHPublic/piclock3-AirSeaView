"""Geometry and feed parsing. No Qt, no network."""
import json
from urllib.parse import parse_qsl, urlsplit

from feeds import (
    aircraft_mark,
    catcher_url,
    planes_from_adsb,
    planes_from_opensky,
    ships_from_aiscatcher,
    ships_from_openwaters,
)
from radarmath import (
    catcher_request,
    ceiling_feet,
    ground_from_ndc,
    ground_basis,
    in_scope,
    ndc_point,
    note_track,
    project,
    view_frame,
)
from shore import (
    ShoreChart,
    blacken_water,
    choose_zoom,
    is_osm_water,
    mercator_tile,
    pixel_latlon,
    recolor_ground,
    tiles_for,
    unproject,
)


def test_full_circle_keeps_the_back_half():
    south = project(40.0, -74.0, 40.2, -74.0, 0, 50000)
    assert south is not None
    assert south[1] < 0
    assert in_scope(south)
    assert in_scope((0.2, -0.2))
    assert not in_scope((0.9, 0.9))
    assert in_scope((0.0, 1.0))
    assert not in_scope((0.0, 1.02))


def test_north_is_up():
    point = project(40.7, -74.0, 40.6, -74.0, 0, 50000)
    assert point[1] > 0
    assert abs(point[0]) < 0.05


def test_openwaters_ship():
    body = json.dumps({
        'features': [{
            'geometry': {'type': 'Point', 'coordinates': [-74.01, 40.66]},
            'properties': {
                'kind': 'vessel', 'mmsi': 367759510, 'name': 'CIRCLE LINE',
                'sog': 6.2, 'cog': 90, 'type': 60, 'length': 47, 'beam': 10,
            },
        }],
    })
    rows, err = ships_from_openwaters(body)
    assert err is None
    assert rows[0]['kind'] == 'passenger'
    assert rows[0]['layer'] == 'ship'
    assert rows[0]['sog'] == 6.2


def test_adsb_plane():
    body = json.dumps({'ac': [{
        'hex': 'a4ef3c', 'flight': 'N417MH  ', 't': 'C25A',
        'lat': 40.75, 'lon': -74.1, 'alt_baro': 10475,
        'gs': 206.6, 'track': 262.7,
    }]})
    rows, err = planes_from_adsb(body)
    assert err is None and len(rows) == 1
    assert rows[0]['name'] == 'N417MH'
    assert rows[0]['alt_ft'] == 10475
    assert rows[0]['on_ground'] is False
    assert 14 < rows[0]['span'] < 17
    assert rows[0]['rotor'] is False


def test_aircraft_sizes():
    light, light_rotor = aircraft_mark('C172', 'A1')
    jet, jet_rotor = aircraft_mark('B738', 'A3')
    heavy, heavy_rotor = aircraft_mark('A388', 'A5')
    unknown, heli = aircraft_mark('', 'A7')
    bare, bare_rotor = aircraft_mark('ZZZZ', '')
    assert light < 14 < jet < 40 < heavy
    assert heavy > jet > light * 2
    assert light_rotor is jet_rotor is heavy_rotor is False
    assert heli is True and unknown == 12
    assert bare is None and bare_rotor is False


def test_opensky_plane():
    body = json.dumps({'states': [[
        'a34215', 'EDV5455 ', 'United States', 1, 1,
        -74.18, 40.85, 4351.02, False, 164.72, 271.97,
    ]]})
    rows, err = planes_from_opensky(body)
    assert err is None and rows[0]['name'] == 'EDV5455'
    assert rows[0]['alt_ft'] > 14000
    assert 300 < rows[0]['sog'] < 340


def test_aiscatcher_ships():
    body = json.dumps({
        'count': 2,
        'error': False,
        'ships': [
            {
                'mmsi': 367000001, 'lat': 40.66, 'lon': -74.04,
                'speed': 12.4, 'cog': 150, 'heading': 148,
                'to_bow': 90, 'to_stern': 30, 'to_port': 8, 'to_starboard': 10,
                'shiptype': 80, 'shipname': 'HARBOR', 'last_signal': 7,
            },
            {
                'mmsi': 999, 'lat': 40.7, 'lon': -74.1,
                'shiptype': 0, 'shipclass': 9, 'shipname': 'N1',
            },
        ],
    })
    rows, err = ships_from_aiscatcher(body)
    assert err is None and len(rows) == 1
    ship = rows[0]
    assert ship['layer'] == 'ship' and ship['id'] == 'mmsi:367000001'
    assert ship['kind'] == 'tanker' and ship['name'] == 'HARBOR'
    assert ship['sog'] == 12.4 and ship['cog'] == 150 and ship['heading'] == 148
    assert ship['length'] == 120 and ship['beam'] == 18 and ship['age'] == 7
    empty, err = ships_from_aiscatcher('{"count": 0, "error": false, "ships": []}')
    assert empty == [] and err is None
    rows, err = ships_from_aiscatcher('{"error": true, "error_message": "nope"}')
    assert rows == [] and err == 'nope'
    rows, err = ships_from_aiscatcher('{')
    assert rows == [] and err == 'bad reply'


def test_aiscatcher_v1_and_geojson():
    body = json.dumps({'data': [{
        'mmsi': 244000001, 'name': 'FAST', 'lat': 40.7, 'lon': -74.0,
        'speed_kn': 18.5, 'course_deg': 90, 'heading_deg': 511,
        'ship_type': 40, 'to_bow_m': 40, 'to_stern_m': 10,
        'to_port_m': 5, 'to_starboard_m': 6, 'age_s': 4,
        'last_signal': 1700000000,
    }]})
    rows, err = ships_from_aiscatcher(body)
    assert err is None and rows[0]['kind'] == 'fast'
    assert rows[0]['heading'] is None and rows[0]['age'] == 4
    assert rows[0]['length'] == 50 and rows[0]['beam'] == 11
    body = json.dumps({
        'type': 'Feature',
        'geometry': {'type': 'Point', 'coordinates': [-74.02, 40.68]},
        'properties': {
            'mmsi': 1, 'shipname': 'DOT', 'speed': 102.3, 'cog': 360,
            'shiptype': 0, 'shipclass': 6,
        },
    })
    rows, err = ships_from_aiscatcher(body)
    assert err is None and rows[0]['kind'] == 'tanker'
    assert rows[0]['lat'] == 40.68 and rows[0]['lon'] == -74.02
    assert rows[0]['sog'] is None and rows[0]['cog'] is None
    assert 'age' not in rows[0]
    body = json.dumps({'ships': [{
        'mmsi': 2, 'lat': 1, 'lon': 2, 'class': 'class_b', 'last_signal': 1700000000,
    }]})
    rows, err = ships_from_aiscatcher(body)
    assert err is None and rows[0]['kind'] == 'pleasure' and 'age' not in rows[0]
    rows, err = ships_from_aiscatcher(json.dumps({
        'ships': [{'mmsi': 3, 'lat': 91, 'lon': 0}],
    }))
    assert rows == [] and err is None


def test_catcher_url():
    url, err = catcher_url('192.168.1.50:8100', 40.66, -74.05, 40000, 10)
    assert err is None
    assert url == 'http://192.168.1.50:8100/api/ships.json'
    url, err = catcher_request('http://192.168.1.50:8100/api/ships.json', {
        'latmin': 40, 'latmax': 41, 'lonmin': -75, 'lonmax': -73,
    }, 600)
    assert err is None and url == 'http://192.168.1.50:8100/api/ships.json'
    url, err = catcher_url('http://192.168.1.50:8111/api/v1/vessels', 40.66, -74.05, 20000, 10)
    assert err is None
    query = dict(parse_qsl(urlsplit(url).query))
    assert query['limit'] == '1000' and query['max_age_s'] == '600'
    assert query['bbox'].count(',') == 3
    url, err = catcher_request(
        'http://h/api/v1/vessels?limit=10&bbox=0,0,1,1&max_age_s=30',
        {'latmin': 1, 'latmax': 2, 'lonmin': 3, 'lonmax': 4}, 600)
    assert err is None
    assert parse_qsl(urlsplit(url).query) == [
        ('limit', '10'), ('bbox', '0,0,1,1'), ('max_age_s', '30')]
    assert catcher_request('', None, None) == ('', 'no station')
    assert catcher_request('ftp://radio/ships', None, None)[1] == 'bad station'


def test_ceiling_and_trails():
    assert ceiling_feet([]) == 0
    assert ceiling_feet([0, None]) == 0
    assert abs(ceiling_feet([41000, 36000]) - 45100) < 0.01
    tracks = {}
    first = note_track(tracks, 'a', 40.0, -74.0, 10000, 1, True)
    assert len(first) == 1
    second = note_track(tracks, 'a', 40.1, -74.0, 11000, 2, True)
    assert len(second) == 2
    note_track(tracks, 'a', 40.2, -74.0, 12000, 3, True)
    note_track(tracks, 'a', 40.3, -74.0, 13000, 4, True)
    fifth = note_track(tracks, 'a', 40.4, -74.0, 14000, 5, True)
    assert len(fifth) == 4
    assert fifth[0][0] == 40.1
    assert fifth[-1][2] == 14000
    assert note_track(tracks, 'a', 40.5, -74.0, 15000, 6, False) == []
    assert 'a' not in tracks
    east = ndc_point(1, 0, 0)
    west = ndc_point(-1, 0, 0)
    assert east[0] > 0 > west[0]


def test_shore_once_geometry():
    assert is_osm_water(170, 211, 223)
    assert not is_osm_water(221, 221, 221)
    assert not is_osm_water(173, 208, 157)
    assert not is_osm_water(232, 146, 162)
    painted = recolor_ground(bytes((208, 207, 212, 255, 255, 255, 235, 235, 235)))
    assert painted[0:3] == b'\x00\x00\x00'
    assert painted[4] > painted[7] > painted[1]
    assert painted[3] < 40 and painted[5] < 50
    assert painted[6] < painted[3]
    # A pale tile-edge seam next to water is painted black. Land is not.
    width, height = 4, 2
    row = [(170, 211, 223), (170, 211, 223), (170, 211, 223), (208, 208, 208)]
    raw = bytes(channel for pixel in row * height for channel in pixel)
    painted = blacken_water(width, height, raw)
    assert painted[0:3] == b'\x00\x00\x00'
    assert painted[9:12] == b'\x00\x00\x00'
    land = bytes([120, 150, 100] * (width * height))
    assert blacken_water(width, height, land)[0:3] == bytes([120, 150, 100])
    # Two pale rows above water, the horizontal tile seam, become black.
    pale = (205, 235, 176)
    water_px = (170, 211, 223)
    ground = (120, 150, 100)
    wide, tall = 3, 6
    grid = [pale, pale, water_px, ground, ground, ground]
    raw_rows = bytes(channel for row in grid for _x in range(wide) for channel in row)
    closed = blacken_water(wide, tall, raw_rows)
    assert closed[0:3] == b'\x00\x00\x00'
    assert closed[wide * 3:wide * 3 + 3] == b'\x00\x00\x00'
    assert closed[wide * 3 * 3 + 3:wide * 3 * 3 + 6] == bytes(ground)
    lat, lon = 30.3322, -81.6557
    radius = 10 * 1609.344
    point = project(30.40, -81.55, lat, lon, 35, radius)
    back = unproject(point[0], point[1], lat, lon, 35, radius)
    assert abs(back[0] - 30.40) < 1e-4
    assert abs(back[1] - (-81.55)) < 1e-4
    zoom, coords = tiles_for(lat, lon, radius)
    assert 8 <= zoom <= 14
    assert 1 <= len(coords) <= 25
    assert zoom == choose_zoom(lat, radius) or zoom < choose_zoom(lat, radius)
    xf, yf = mercator_tile(lat, lon, zoom)
    assert (int(xf) % (1 << zoom), int(yf)) in coords
    x, y = coords[0]
    center = pixel_latlon(zoom, x, y, 0.5, 0.5)
    land = ShoreChart(zoom, {(zoom, x, y): (8, 8, bytes(64))}, lat, lon, radius)
    assert land.is_water(*center) is False
    wet = ShoreChart(zoom, {(zoom, x, y): (8, 8, bytes([1] * 64))}, lat, lon, radius)
    assert wet.is_water(*center) is True
    assert wet.is_water(0.0, 0.0) is True
    for right, forward in ((0.0, 0.0), (0.45, -0.2), (-0.7, 0.3), (0.2, 0.8)):
        ndc = ndc_point(right, forward, 0.0)
        assert ndc is not None
        back = ground_from_ndc(ndc[0], ndc[1], 0.0)
        assert abs(back[0] - right) < 1e-4
        assert abs(back[1] - forward) < 1e-4
    tile_z, tile_x, tile_y = 12, 100, 200
    spot = pixel_latlon(tile_z, tile_x, tile_y, 0.1, 0.1)
    pixels = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 4, 5, 6])
    chart = ShoreChart(tile_z, {(tile_z, tile_x, tile_y): (2, 2, pixels)}, spot[0], spot[1], radius)
    assert chart.sample(*spot) == (255, 0, 0)
    assert chart.sample(0.0, 0.0) is None


def test_rectangle_width_is_two_radii():
    for width, height in ((800, 480), (640, 700), (400, 400), (1200, 400)):
        origin_x, origin_y, focal = view_frame(width, height)
        left = ndc_point(-1.0, 0.0, 0.0)
        right = ndc_point(1.0, 0.0, 0.0)
        assert abs((origin_x + left[0] * focal) - 0.0) < 0.01
        assert abs((origin_x + right[0] * focal) - width) < 0.01
        station = ndc_point(0.0, 0.0, 0.0)
        station_x = origin_x + station[0] * focal
        assert abs(station_x - width / 2.0) < 0.01
    outside = project(30.3322 + 0.2, -81.6557, 30.3322, -81.6557, 0, 10 * 1609.344)
    assert not in_scope(outside)


if __name__ == '__main__':
    test_full_circle_keeps_the_back_half()
    test_north_is_up()
    test_openwaters_ship()
    test_adsb_plane()
    test_aircraft_sizes()
    test_opensky_plane()
    test_aiscatcher_ships()
    test_aiscatcher_v1_and_geojson()
    test_catcher_url()
    test_ceiling_and_trails()
    test_shore_once_geometry()
    test_rectangle_width_is_two_radii()
    print('ok')

