"""Ships and aircraft around a latitude and longitude, seen from the air.

The chart is looked at from the south, down at an angle, so altitude is
height above the map. The ground is the map itself, read once at start
from the latitude and longitude in the config, and drawn tilted inside
the circle. Outside the circle is black. There is no rotating sweep. Each track keeps the last
four reports; older segments fade, and the line is removed when the
target leaves the circle. The altitude scale stops 10% above the highest
aircraft on the glass. North is at the far side unless bearing says otherwise.
"""
import logging
import math
import threading
import time
from datetime import datetime, timezone
from urllib.request import Request, urlopen

from PyQt5.QtCore import QPointF, QRectF, Qt, QThread, QTimer
from PyQt5.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PyQt5.QtWidgets import QLabel, QWidget

from PiClock3.Widget import Widget

from .feeds import (
    adsb_url,
    aishub_url,
    catcher_url,
    openwaters_url,
    opensky_url,
    planes_from_adsb,
    planes_from_opensky,
    ship_from_aisstream,
    ships_from_aishub,
    ships_from_aiscatcher,
    ships_from_openwaters,
)
from .radarmath import (
    ALT_LIFT,
    ICON_SCALE,
    bounding_box,
    ceiling_feet,
    format_radius,
    ground_basis,
    ground_from_ndc,
    in_scope,
    lift_of,
    mark_pixels,
    ndc_point,
    note_track,
    project,
    radius_meters,
    remember_identity,
    stream_note,
    view_frame,
)
from .shore import ShoreChart, recolor_ground, tile_url, tiles_for, unproject
from .stream import dumps, open_stream, Reader

logger = logging.getLogger(__name__)

WATER = QColor('#B7D8EE')
LAND = QColor('#E4D0B0')
OUTSIDE = QColor('#000000')
LAND_INK = QColor('#1C2830')
OUTSIDE_INK = QColor('#F4F1E8')
PLANE = QColor('#FFD60A')
PLANE_TRAIL = QColor('#FFD60A')
SHIP_INK = QColor('#3DDC6A')
SHIP_TRAIL = QColor('#3DDC6A')
UA = 'PiClock3-AirView/1.0'


def _path_heading(right, forward, trail):
    """Degrees true from the recent track. 0 is north. None if it has not moved."""
    if not trail:
        return None
    for older in reversed(trail[:-1]):
        east = right - older[0]
        north = forward - older[1]
        if east * east + north * north > 1e-8:
            return math.degrees(math.atan2(east, north)) % 360.0
    return None


def _plane_px(radius, span):
    # A 36 m jet is the reference, then 25% smaller than the airship scope.
    meters = 24.0 if span is None else float(span)
    raw = radius * 0.055 * (meters / 36.0)
    full = min(radius * 0.16, max(radius * 0.028, raw))
    return full * ICON_SCALE


class Scope(QWidget):
    """Angled chart. The caption is a separate label under it."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.targets = []
        self.bearing = 0.0
        self.radius_m = 1.0
        self.ceiling = 0.0
        self.rings = ('', '')
        self.shore = None
        self._ground = None
        self._ground_key = None

    def paintEvent(self, _event):
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)
            width, height = self.width(), self.height()
            if width < 8 or height < 8:
                return
            painter.fillRect(0, 0, width, height, OUTSIDE)
            to_px, center_z, frame = _fit(width, height, True)
            self._chart(painter, to_px, frame)
            self._targets(painter, to_px, center_z, width)
        finally:
            painter.end()

    def _chart(self, painter, to_px, frame):
        shore_id = id(self.shore) if self.shore is not None else 0
        key = (self.width(), self.height(), round(self.bearing, 2), shore_id)
        if self._ground is None or self._ground_key != key:
            self._ground = self._render_ground(to_px, frame)
            self._ground_key = key
        if self._ground is not None:
            painter.drawPixmap(0, 0, self._ground)

    def _render_ground(self, to_px, frame):
        width, height = self.width(), self.height()
        pixmap = QPixmap(width, height)
        if pixmap.isNull():
            return None
        shore = self.shore
        if shore is None or frame[2] <= 1.0:
            pixmap.fill(OUTSIDE)
            return pixmap
        origin_x, origin_y, focal = frame
        raw = _map_disk(
            width, height, origin_x, origin_y, focal, shore, self.bearing)
        image = QImage(raw, width, height, width * 4, QImage.Format_RGB32)
        return QPixmap.fromImage(image.copy())

    def _rings(self, painter, to_px):
        pen = QPen(LAND_INK)
        pen.setColor(QColor(28, 40, 48, 90))
        pen.setWidthF(1.0)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        for frac in (0.25, 0.5, 0.75, 1.0):
            _ground_loop(painter, to_px, frac)

    def _ticks(self, painter, to_px):
        pen = QPen(QColor(28, 40, 48, 110))
        pen.setWidthF(1.0)
        painter.setPen(pen)
        for deg in range(0, 360, 30):
            inner = _ground(to_px, 0.94, deg)
            outer = _ground(to_px, 1.0, deg)
            if inner and outer:
                painter.drawLine(QPointF(*inner), QPointF(*outer))

    def _cardinals(self, painter, to_px):
        font = painter.font()
        font.setPixelSize(13)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(OUTSIDE_INK)
        for true, text in ((0, 'N'), (90, 'E'), (180, 'S'), (270, 'W')):
            spot = _ground(to_px, 1.12, (true - self.bearing) % 360.0)
            if not spot:
                continue
            painter.drawText(QRectF(spot[0] - 14, spot[1] - 10, 28, 20),
                             Qt.AlignCenter, text)

    def _mast(self, painter, to_px):
        if self.ceiling <= 0:
            return
        base = _ground(to_px, 1.08, (102 - self.bearing) % 360.0, 0.0)
        top = _ground(to_px, 1.08, (102 - self.bearing) % 360.0, ALT_LIFT)
        if not base or not top:
            return
        pen = QPen(OUTSIDE_INK)
        pen.setWidthF(1.25)
        painter.setPen(pen)
        painter.drawLine(QPointF(*base), QPointF(*top))
        font = painter.font()
        font.setBold(False)
        font.setPixelSize(10)
        painter.setFont(font)
        for frac, label in (
            (0.0, '0'),
            (0.5, _compact_ft(self.ceiling * 0.5)),
            (1.0, _compact_ft(self.ceiling) + '  +10%'),
        ):
            spot = _ground(to_px, 1.08, (102 - self.bearing) % 360.0, ALT_LIFT * frac)
            if not spot:
                continue
            painter.drawLine(QPointF(spot[0] - 4, spot[1]), QPointF(spot[0] + 4, spot[1]))
            painter.drawText(QRectF(spot[0] + 6, spot[1] - 8, 72, 16),
                             Qt.AlignLeft | Qt.AlignVCenter, label)
        mark = _ground(to_px, 1.08, (102 - self.bearing) % 360.0, ALT_LIFT / 1.1)
        if mark:
            pen = QPen(PLANE_TRAIL)
            pen.setWidthF(2.0)
            painter.setPen(pen)
            painter.drawLine(QPointF(mark[0] - 6, mark[1]), QPointF(mark[0] + 6, mark[1]))

    def _targets(self, painter, to_px, center_z, width):
        radius = max(40.0, width * 0.36)
        drawn = []
        for item in self.targets:
            (right, forward, sog, cog, heading, kind, length, beam, layer,
             on_ground, span, rotor, alt, trail) = item
            lift = 0.0 if layer != 'plane' or on_ground else lift_of(alt, self.ceiling)
            spot = to_px(ndc_point(right, forward, lift))
            if spot is None:
                continue
            drawn.append((spot[2], spot, item, lift))
        drawn.sort(key=lambda row: -row[0])
        for depth, spot, item, lift in drawn:
            (right, forward, sog, cog, heading, kind, length, beam, layer,
             on_ground, span, rotor, alt, trail) = item
            scale = center_z / depth if depth else 1.0
            trail_color = PLANE_TRAIL if layer == 'plane' else SHIP_TRAIL
            self._trail(painter, to_px, trail, layer == 'plane' and not on_ground, scale)
            if layer == 'plane' and not on_ground and lift > 0.02:
                ground = to_px(ndc_point(right, forward, 0.0))
                if ground:
                    pen = QPen(trail_color)
                    pen.setColor(_alpha(trail_color, 80))
                    pen.setWidthF(2.4)
                    painter.setPen(pen)
                    painter.drawLine(QPointF(ground[0], ground[1]), QPointF(spot[0], spot[1]))
            rel = heading if heading is not None else cog
            if layer == 'plane':
                along = _path_heading(right, forward, trail)
                if along is not None:
                    rel = along
            if rel is None:
                rel = self.bearing
            self._mark(painter, to_px, spot, right, forward, lift, rel, radius, scale,
                       layer, on_ground, span, rotor, kind, length, beam, sog)

    def _trail(self, painter, to_px, trail, airborne, scale):
        if not trail or len(trail) < 2:
            return
        spots = []
        for right, forward, alt in trail:
            lift = lift_of(alt, self.ceiling) if airborne else 0.0
            spot = to_px(ndc_point(right, forward, lift))
            spots.append(spot)
        n = len(spots)
        color = PLANE_TRAIL if airborne else SHIP_TRAIL
        steps = 8
        for i in range(n - 1):
            a, b = spots[i], spots[i + 1]
            if not a or not b:
                continue
            for step in range(steps):
                t0 = step / float(steps)
                t1 = (step + 1) / float(steps)
                fade = ((i + t1) / float(n - 1)) ** 1.8
                pen = QPen(_alpha(color, int(255 * fade)))
                pen.setWidthF(0.35 + 0.55 * fade)
                pen.setCapStyle(Qt.RoundCap)
                painter.setPen(pen)
                painter.drawLine(
                    QPointF(a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0),
                    QPointF(a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1),
                )

    def _mark(self, painter, to_px, spot, right, forward, lift, heading, radius, scale,
              layer, on_ground, span, rotor, kind, length, beam, sog):
        ahead = to_px(ndc_point(
            right + math.sin(math.radians(heading)) * 0.05,
            forward + math.cos(math.radians(heading)) * 0.05,
            lift))
        angle = 0.0
        if ahead:
            angle = math.degrees(math.atan2(ahead[1] - spot[1], ahead[0] - spot[0])) + 90.0
        painter.save()
        painter.translate(spot[0], spot[1])
        painter.rotate(angle)
        if layer == 'plane':
            size = _plane_px(radius, span) * scale * 1.25
            paint = QColor(PLANE)
            paint.setAlpha(210 if on_ground else 245)
            pen = QPen(QColor('#FFFFFF'))
            pen.setWidthF(max(1.6, size * 0.08))
            pen.setJoinStyle(Qt.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(paint)
            if on_ground:
                dot = max(2.2 * ICON_SCALE, size * 0.34)
                painter.drawEllipse(QPointF(0, 0), dot, dot)
            elif rotor:
                self._rotor(painter, size)
            elif span is not None and span <= 13.5:
                self._prop(painter, size)
            else:
                self._aircraft(painter, size)
        else:
            len_px, beam_px = mark_pixels(length, beam, kind, radius, self.radius_m or 1)
            len_px *= ICON_SCALE * scale
            beam_px *= ICON_SCALE * scale
            if kind in (None, '', 'other') and not (length and length > 0):
                dot = max(2.0 * ICON_SCALE, radius * 0.01 * scale)
                pen = QPen(QColor('#FFFFFF'))
                pen.setWidthF(1.5)
                painter.setPen(pen)
                painter.setBrush(SHIP_INK)
                painter.drawEllipse(QPointF(0, 0), dot, dot)
            else:
                pen = QPen(QColor('#FFFFFF'))
                pen.setWidthF(max(1.4, min(len_px, beam_px) * 0.09))
                pen.setJoinStyle(Qt.RoundJoin)
                painter.setPen(pen)
                painter.setBrush(SHIP_INK)
                self._hull(painter, kind, len_px, beam_px)
        painter.restore()
        del sog

    def _aircraft(self, painter, size):
        path = QPainterPath()
        s = size
        path.moveTo(0, -s)
        path.lineTo(s * 0.16, -s * 0.2)
        path.lineTo(s * 0.92, s * 0.02)
        path.lineTo(s * 0.16, s * 0.1)
        path.lineTo(s * 0.26, s * 0.62)
        path.lineTo(0, s * 0.4)
        path.lineTo(-s * 0.26, s * 0.62)
        path.lineTo(-s * 0.16, s * 0.1)
        path.lineTo(-s * 0.92, s * 0.02)
        path.lineTo(-s * 0.16, -s * 0.2)
        path.closeSubpath()
        painter.drawPath(path)

    def _prop(self, painter, size):
        path = QPainterPath()
        s = size
        path.moveTo(0, -s * 0.78)
        path.lineTo(s * 0.12, -s * 0.22)
        path.lineTo(s * 1.05, -s * 0.28)
        path.lineTo(s * 1.05, -s * 0.1)
        path.lineTo(s * 0.14, -s * 0.02)
        path.lineTo(s * 0.16, s * 0.58)
        path.lineTo(0, s * 0.4)
        path.lineTo(-s * 0.16, s * 0.58)
        path.lineTo(-s * 0.14, -s * 0.02)
        path.lineTo(-s * 1.05, -s * 0.1)
        path.lineTo(-s * 1.05, -s * 0.28)
        path.lineTo(-s * 0.12, -s * 0.22)
        path.closeSubpath()
        painter.drawPath(path)

    def _rotor(self, painter, size):
        s = size * 0.9
        painter.drawEllipse(QPointF(0, -s * 0.05), s * 0.72, s * 0.72)
        path = QPainterPath()
        path.moveTo(0, -s * 0.42)
        path.lineTo(s * 0.16, s * 0.12)
        path.lineTo(0, s * 0.48)
        path.lineTo(-s * 0.16, s * 0.12)
        path.closeSubpath()
        painter.drawPath(path)

    def _hull(self, painter, kind, length, beam):
        path = QPainterPath()
        half_l = length / 2.0
        half_w = max(1.0, beam / 2.0)
        if kind == 'pleasure':
            path.moveTo(0, -half_l)
            path.lineTo(half_w, half_l)
            path.lineTo(-half_w, half_l)
        elif kind == 'fast':
            path.moveTo(0, -half_l)
            path.lineTo(half_w, length * 0.05)
            path.lineTo(beam * 0.14, half_l)
            path.lineTo(-beam * 0.14, half_l)
            path.lineTo(-half_w, length * 0.05)
        elif kind == 'fishing':
            path.moveTo(0, -half_l)
            path.lineTo(half_w, -length / 6.0)
            path.lineTo(half_w, half_l)
            path.lineTo(-half_w, half_l)
            path.lineTo(-half_w, -length / 6.0)
        elif kind == 'tug':
            bow = length * 0.38
            path.moveTo(0, -half_l)
            path.lineTo(half_w, -half_l + bow)
            path.lineTo(half_w, half_l)
            path.lineTo(-half_w, half_l)
            path.lineTo(-half_w, -half_l + bow)
        else:
            bow = length * (0.22 if kind == 'passenger' else 0.16 if kind == 'tanker' else 0.12)
            path.moveTo(0, -half_l)
            path.lineTo(half_w, -half_l + bow)
            path.lineTo(half_w, half_l - length * 0.05)
            path.lineTo(beam * 0.16, half_l)
            path.lineTo(-beam * 0.16, half_l)
            path.lineTo(-half_w, half_l - length * 0.05)
            path.lineTo(-half_w, -half_l + bow)
        path.closeSubpath()
        painter.drawPath(path)
        if kind == 'tanker':
            r = max(1.3 * ICON_SCALE, beam * 0.22)
            painter.drawEllipse(QPointF(0, length * 0.02), r, r)
        elif kind == 'passenger':
            painter.drawRect(QRectF(-beam * 0.28, length * 0.02, beam * 0.56, length * 0.28))
        elif kind == 'cargo':
            painter.drawLine(QPointF(-beam * 0.28, -length * 0.02),
                             QPointF(beam * 0.28, -length * 0.02))
            painter.drawLine(QPointF(-beam * 0.28, length * 0.16),
                             QPointF(beam * 0.28, length * 0.16))
        elif kind == 'fishing':
            painter.drawLine(QPointF(-beam * 0.85, -length * 0.02),
                             QPointF(beam * 0.85, -length * 0.02))


def _fit(width, height, reserve_altitude):
    """The rectangle shows the config radius, and no ground past it."""
    del reserve_altitude
    origin_x, origin_y, focal = view_frame(width, height)
    center = ndc_point(0.0, 0.0, 0.0)
    center_z = center[2] if center else 1.0

    def to_px(ndc):
        if ndc is None:
            return None
        return (origin_x + ndc[0] * focal, origin_y - ndc[1] * focal, ndc[2])

    return to_px, center_z, (origin_x, origin_y, focal)


def _ground(to_px, radius, deg, lift=0.0):
    rad = math.radians(deg)
    spot = to_px(ndc_point(math.sin(rad) * radius, math.cos(rad) * radius, lift))
    if not spot:
        return None
    return spot[0], spot[1]


def _ground_loop(painter, to_px, radius):
    points = []
    for step in range(72):
        spot = _ground(to_px, radius, step * 5.0)
        if spot:
            points.append(QPointF(spot[0], spot[1]))
    if len(points) < 3:
        return
    painter.drawPolygon(QPolygonF(points))


def _alpha(color, alpha):
    faded = QColor(color)
    faded.setAlpha(max(0, min(255, int(alpha))))
    return faded


def _compact_ft(feet):
    if feet >= 1000:
        return '%.1fk' % (feet / 1000.0)
    return '%d' % int(round(feet))


def _ring_bounds(to_px, width, height):
    xs = []
    ys = []
    for step in range(72):
        spot = _ground(to_px, 1.0, step * 5.0)
        if spot:
            xs.append(spot[0])
            ys.append(spot[1])
    if not xs:
        return 0, 0, width, height
    return (
        max(0, int(min(xs)) - 2),
        max(0, int(min(ys)) - 2),
        min(width, int(max(xs)) + 3),
        min(height, int(max(ys)) + 3),
    )


def _map_disk(width, height, origin_x, origin_y, focal, shore, bearing):
    """RGB32 bytes. The tilted map fills the whole rectangle."""
    buf = bytearray(b'\x00\x00\x00\xff') * (width * height)
    drawn = bytearray(width * height)
    basis = ground_basis(0.0)
    sample = shore.sample
    lat0 = shore.lat
    lon0 = shore.lon
    radius_m = shore.radius_m
    inv = 1.0 / focal
    for y in range(height):
        ny = (origin_y - (y + 0.5)) * inv
        row = y * width
        for x in range(width):
            nx = ((x + 0.5) - origin_x) * inv
            ground = ground_from_ndc(nx, ny, 0.0, basis)
            if ground is None:
                continue
            right, forward = ground
            lat, lon = unproject(right, forward, lat0, lon0, bearing, radius_m)
            rgb = sample(lat, lon)
            if not rgb:
                continue
            index = (row + x) * 4
            buf[index] = rgb[2]
            buf[index + 1] = rgb[1]
            buf[index + 2] = rgb[0]
            drawn[row + x] = 1
    return _soften(width, height, buf, drawn)


def _soften(width, height, buf, drawn):
    """A light blur over the tilted map only. The black outside stays sharp."""
    if width < 3 or height < 3:
        return bytes(buf)
    horizontal = bytearray(buf)
    for y in range(height):
        row = y * width
        for x in range(width):
            if not drawn[row + x]:
                continue
            red = green = blue = weight = 0
            for dx, scale in ((-1, 1), (0, 2), (1, 1)):
                nx = x + dx
                if nx < 0 or nx >= width or not drawn[row + nx]:
                    continue
                index = (row + nx) * 4
                blue += buf[index] * scale
                green += buf[index + 1] * scale
                red += buf[index + 2] * scale
                weight += scale
            if weight <= 0:
                continue
            index = (row + x) * 4
            horizontal[index] = blue // weight
            horizontal[index + 1] = green // weight
            horizontal[index + 2] = red // weight
    out = bytearray(horizontal)
    for y in range(height):
        row = y * width
        for x in range(width):
            if not drawn[row + x]:
                continue
            red = green = blue = weight = 0
            for dy, scale in ((-1, 1), (0, 2), (1, 1)):
                ny = y + dy
                if ny < 0 or ny >= height or not drawn[ny * width + x]:
                    continue
                index = (ny * width + x) * 4
                blue += horizontal[index] * scale
                green += horizontal[index + 1] * scale
                red += horizontal[index + 2] * scale
                weight += scale
            if weight <= 0:
                continue
            index = (row + x) * 4
            out[index] = blue // weight
            out[index + 1] = green // weight
            out[index + 2] = red // weight
    return bytes(out)


def _rgb_image(image):
    """(width, height, RGB bytes) with no row padding."""
    converted = image.convertToFormat(QImage.Format_RGB888)
    width = converted.width()
    height = converted.height()
    stride = converted.bytesPerLine()
    raw = converted.bits()
    raw.setsize(converted.byteCount())
    blob = bytes(raw)
    row = width * 3
    if stride == row:
        raw_rgb = blob
    else:
        out = bytearray(width * height * 3)
        for y in range(height):
            start = y * stride
            out[y * row:(y + 1) * row] = blob[start:start + row]
        raw_rgb = bytes(out)
    return (width, height, recolor_ground(raw_rgb))


class _FetchThread(QThread):
    """one HTTP GET off the UI thread."""

    def __init__(self, url, headers=None):
        super().__init__()
        self.url = url
        self.headers = headers or {}
        self.body = b''
        self.error = ''

    def run(self):
        try:
            hdrs = {
                'User-Agent': UA,
                'Accept': 'application/json',
            }
            hdrs.update(self.headers)
            req = Request(self.url, headers=hdrs)
            with urlopen(req, timeout=25) as resp:
                self.body = resp.read()
        except Exception:
            self.error = 'no reply'


class _AisThread(QThread):
    """holds the AISStream socket off the UI thread and queues texts."""

    def __init__(self, api_key, box):
        super().__init__()
        self.api_key = api_key
        self.box = box
        self.error = ''
        self.subscribed = False
        self._stop = False
        self._sock = None
        self._lock = threading.Lock()
        self._queue = []

    def stop(self):
        self._stop = True
        sock = self._sock
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def drain(self):
        with self._lock:
            items = self._queue
            self._queue = []
        return items

    def run(self):
        sock = None
        try:
            sock, rest = open_stream()
            self._sock = sock
            from .stream import send_text
            send_text(sock, dumps(self.api_key, self.box))
            self.subscribed = True
            reader = Reader(sock, rest, lambda: self._stop)
            for text in reader.messages():
                if self._stop:
                    break
                with self._lock:
                    self._queue.append(text)
                    extra = len(self._queue) - 400
                    if extra > 0:
                        del self._queue[:extra]
        except Exception as exc:
            if not self._stop:
                self.error = 'stream down'
                logger.warning('aisstream %s', type(exc).__name__)
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass


class _ShoreThread(QThread):
    """One fetch of the land/water tiles for the station in the config."""

    def __init__(self, lat, lon, radius_m):
        super().__init__()
        self.lat = lat
        self.lon = lon
        self.radius_m = radius_m
        self.zoom = None
        self.tiles = []
        self.error = ''
        self.done = False

    def run(self):
        try:
            zoom, coords = tiles_for(self.lat, self.lon, self.radius_m * 1.8)
            self.zoom = zoom
            for x, y in coords:
                try:
                    req = Request(tile_url(zoom, x, y), headers={
                        'User-Agent': UA,
                        'Accept': 'image/jpeg,image/png',
                    })
                    with urlopen(req, timeout=20) as resp:
                        data = resp.read()
                except Exception:
                    data = b''
                if data:
                    self.tiles.append((zoom, x, y, data))
            if not self.tiles:
                self.error = 'no map'
        except Exception:
            self.error = 'no map'
        finally:
            self.done = True


class TrafficRadar(Widget):
    """called whatever suits.  The loader finds the Plugin subclass."""

    def __init__(self, piclock, name, config):
        super().__init__(piclock, name, config)
        self.scope = None
        self.caption = None
        self.anim = None
        self.ships = {}
        self.planes = {}
        self.tracks = {}
        self.identity = {}
        self.last_ok = None
        self.ship_status = 'waiting'
        self.plane_status = 'waiting'
        self._sized = None
        self.stream = None
        self.stream_next = 0.0
        self._box = None
        self.ship_thread = None
        self.plane_thread = None
        self.ship_next = 0.0
        self.plane_next = 0.0
        self._ship_mode = None
        self._plane_mode = None
        self._counts = (0, 0)
        self._shore_started = False
        self._shore_done = False
        self.shore_thread = None
        self.shore_status = ''

    def start(self):
        rect = self.region.frameRect()
        self.scope = Scope(self.region)
        self.caption = QLabel(self.region)
        self.caption.setObjectName('trafficradar')
        self.caption.setAlignment(Qt.AlignHCenter | Qt.AlignVCenter)
        self.caption.setTextFormat(Qt.RichText)
        self._layout(rect)
        self.applyEffect(self.caption, rect.height())
        self.anim = QTimer(self)
        self.anim.timeout.connect(self._animate)
        self.anim.start(50)
        self._kick()
        self._load_shore_once()

    def pageChange(self):
        if self.region.isVisible():
            self.ship_next = 0.0
            self.plane_next = 0.0
            self._kick()
        else:
            self._stop_stream()

    def _animate(self):
        if self.scope is None:
            return
        rect = self.region.frameRect()
        if (rect.width(), rect.height()) != self._sized:
            self._layout(rect)
        if not self.region.isVisible():
            return
        self._load_shore_once()
        self._apply_shore()
        self._collect()
        if self.stream is not None:
            self._drain()
        self._kick()
        self.scope.bearing = self._bearing()
        try:
            self.scope.radius_m = self._place()[2]
        except (TypeError, ValueError):
            self.scope.radius_m = 1.0
        ships, planes = self._visible()
        self._counts = (len(ships), len(planes))
        alts = [item[12] for item in planes if not item[9]]
        self.scope.ceiling = ceiling_feet(alts)
        self.scope.targets = ships + planes
        self.scope.rings = self._ring_labels()
        self.scope.setFont(self.region.font())
        self.scope.update()
        self._caption()

    def _layout(self, rect):
        props = self.scaleFont({'font-size': self.config.get('font-size', 0.042)},
                               rect.height())
        px = _px(props.get('font-size'), rect.height())
        cap = max(8, int(round(px * 1.35)))
        self.scope.setGeometry(0, 0, rect.width(), max(1, rect.height() - cap))
        self.caption.setGeometry(0, rect.height() - cap, rect.width(), cap)
        color = self.color()
        if color:
            props['color'] = color
        self.caption.setStyleSheet(self.styleRule('trafficradar', props))
        self._sized = (rect.width(), rect.height())
        self._caption()

    def _caption(self):
        if self.caption is None:
            return
        ships, planes = self._counts
        text = '%d %s  ·  %d %s' % (
            ships, 'ship' if ships == 1 else 'ships',
            planes, 'airplane' if planes == 1 else 'airplanes',
        )
        if self.scope is not None and self.scope.ceiling > 0:
            text += '  ·  %s ft' % format(int(round(self.scope.ceiling)), ',')
        self.caption.setText(_esc(text))

    def _load_shore_once(self):
        """Read land and water once, from the coordinates already in config."""
        if self._shore_started:
            return
        try:
            lat, lon, radius_m = self._place()
        except (TypeError, ValueError):
            return
        self._shore_started = True
        self.shore_status = 'map'
        self.shore_thread = _ShoreThread(lat, lon, radius_m)
        self.shore_thread.start()

    def _apply_shore(self):
        thread = self.shore_thread
        if thread is None or self._shore_done or not thread.done:
            return
        self._shore_done = True
        self.shore_thread = None
        if self.scope is None:
            self.shore_status = 'no map'
            return
        tiles = {}
        for zoom, x, y, data in thread.tiles:
            image = QImage()
            if not image.loadFromData(data) or image.width() < 2 or image.height() < 2:
                continue
            tiles[(zoom, x, y)] = _rgb_image(image)
        if not tiles:
            self.shore_status = 'no map'
            logger.warning('map: no tiles for %.4f, %.4f', thread.lat, thread.lon)
            return
        self.scope.shore = ShoreChart(
            thread.zoom, tiles, thread.lat, thread.lon, thread.radius_m)
        self.scope._ground = None
        self.shore_status = ''
        logger.info('map %d tiles at z%s', len(tiles), thread.zoom)

    def _clock(self, epoch):
        try:
            zone = self.now().tzinfo
        except Exception:
            zone = None
        moment = datetime.fromtimestamp(epoch, zone or timezone.utc)
        return moment.strftime('%H:%M:%S')

    def _kick(self):
        if self.scope is None or not self.region.isVisible():
            return
        self._kick_ships()
        self._kick_planes()

    def _kick_ships(self):
        mode = self._ships_mode()
        if mode != self._ship_mode:
            self._stop_stream()
            self.ships = {}
            self._ship_mode = mode
            self.ship_status = 'off' if mode == 'off' else 'waiting'
            self.ship_next = 0.0
        if mode == 'off':
            self.ship_status = 'off'
            return
        if mode == 'aisstream':
            self._ensure_stream()
            return
        if self.ship_thread is not None:
            return
        now = time.time()
        if now < self.ship_next:
            return
        try:
            lat, lon, radius_m = self._place()
        except (TypeError, ValueError):
            self.ship_status = 'bad position'
            return
        if mode == 'aishub':
            username = self._secret('username')
            if not username:
                self.ship_status = 'no key'
                return
            url = aishub_url(username, lat, lon, radius_m, self._max_age())
            headers = None
        elif mode == 'aiscatcher':
            raw = self.config.get('aiscatcher-url') or ''
            if not isinstance(raw, str):
                raw = str(raw)
            try:
                raw = self.expand(raw).strip()
            except Exception:
                raw = raw.strip()
            url, err = catcher_url(raw, lat, lon, radius_m, self._max_age())
            if err:
                self.ship_status = err
                return
            headers = {}
            token = self._secret('token')
            if token:
                headers['Authorization'] = 'Bearer ' + token
        else:
            url = openwaters_url(lat, lon, radius_m)
            if not url:
                self.ship_status = 'radius too wide'
                return
            headers = None
        self.ship_next = now + self._interval(
            'aiscatcher' if mode == 'aiscatcher' else mode == 'aishub')
        self.ship_thread = _FetchThread(url, headers)
        self.ship_thread.mode = mode
        self.ship_thread.start()

    def _kick_planes(self):
        mode = self._planes_mode()
        if mode != self._plane_mode:
            self.planes = {}
            self._plane_mode = mode
            self.plane_status = 'off' if mode == 'off' else 'waiting'
            self.plane_next = 0.0
        if mode == 'off':
            self.plane_status = 'off'
            return
        if self.plane_thread is not None:
            return
        now = time.time()
        if now < self.plane_next:
            return
        try:
            lat, lon, radius_m = self._place()
        except (TypeError, ValueError):
            self.plane_status = 'bad position'
            return
        if mode == 'opensky':
            url = opensky_url(lat, lon, radius_m)
        else:
            url = adsb_url(lat, lon, radius_m)
        self.plane_next = now + self._interval(False)
        self.plane_thread = _FetchThread(url)
        self.plane_thread.mode = mode
        self.plane_thread.start()

    def _collect(self):
        thread = self.ship_thread
        if thread is not None and not thread.isRunning():
            self.ship_thread = None
            self._take_ships(thread)
        thread = self.plane_thread
        if thread is not None and not thread.isRunning():
            self.plane_thread = None
            self._take_planes(thread)

    def _take_ships(self, thread):
        if thread.error or not thread.body:
            self.ship_status = thread.error or 'no reply'
            return
        parser = {
            'aishub': ships_from_aishub,
            'aiscatcher': ships_from_aiscatcher,
        }.get(getattr(thread, 'mode', ''), ships_from_openwaters)
        try:
            rows, err = parser(thread.body)
        except Exception:
            logger.warning('%s: could not read ship reply', self.name)
            self.ship_status = 'bad reply'
            return
        if err:
            self.ship_status = err
            return
        now = time.time()
        limit = self._max_age() * 60
        fresh = {}
        for vessel in rows:
            age = vessel.pop('age', None)
            if age is not None and age > limit:
                continue
            vessel['seen'] = now if age is None else now - age
            remember_identity(self.identity, vessel)
            fresh[vessel['id']] = vessel
        self.ships = fresh
        self.ship_status = ''
        self.last_ok = now

    def _take_planes(self, thread):
        if thread.error or not thread.body:
            self.plane_status = thread.error or 'no reply'
            return
        parser = planes_from_opensky if getattr(thread, 'mode', '') == 'opensky' else planes_from_adsb
        try:
            rows, err = parser(thread.body)
        except Exception:
            logger.warning('%s: could not read flight reply', self.name)
            self.plane_status = 'bad reply'
            return
        if err:
            self.plane_status = err
            return
        now = time.time()
        fresh = {}
        for plane in rows:
            plane['seen'] = now
            fresh[plane['id']] = plane
        self.planes = fresh
        self.plane_status = ''
        self.last_ok = now

    def _ensure_stream(self):
        if self.stream is not None and self.stream.isRunning():
            if self.stream.box != self._wanted_box():
                self._stop_stream()
            else:
                return
        now = time.time()
        if now < self.stream_next:
            return
        key = self._secret('apikey')
        if not key:
            self.ship_status = 'no key'
            return
        try:
            box = self._wanted_box()
        except (TypeError, ValueError):
            self.ship_status = 'bad position'
            return
        self.stream_next = now + 15
        self.stream = _AisThread(key, box)
        self.stream.start()
        if not self.last_ok:
            self.ship_status = 'connecting'

    def _wanted_box(self):
        lat, lon, radius_m = self._place()
        box = bounding_box(lat, lon, radius_m)
        return (round(box['latmin'], 4), round(box['latmax'], 4),
                round(box['lonmin'], 4), round(box['lonmax'], 4))

    def _drain(self):
        if self.stream is None:
            return
        now = time.time()
        heard = False
        for text in self.stream.drain():
            try:
                note = stream_note(text)
            except Exception:
                note = None
            if note == 'live':
                if self.ship_status == 'connecting':
                    self.ship_status = 'live'
                continue
            if isinstance(note, str) and note.startswith('error:'):
                self.ship_status = note.split(':', 1)[1] or 'rejected'
                continue
            try:
                vessel = ship_from_aisstream(text)
            except Exception:
                continue
            if not vessel:
                continue
            if vessel.get('name_only'):
                remember_identity(self.identity, vessel)
                current = self.ships.get(vessel['id'])
                if current:
                    self._keep_identity(current, vessel)
                continue
            remember_identity(self.identity, vessel)
            self._remember_ship(vessel, now)
            heard = True
        if heard:
            self.last_ok = now
            self.ship_status = ''
        elif self.stream.error and not self.stream.isRunning():
            self.ship_status = self.stream.error

    def _remember_ship(self, vessel, now):
        key = vessel.get('id') or ('mmsi:' + str(vessel.get('mmsi') or ''))
        vessel['seen'] = now
        vessel['id'] = key
        previous = self.ships.get(key)
        if previous:
            self._keep_identity(vessel, previous)
        self.ships[key] = vessel
        if len(self.ships) > 4000:
            ranked = sorted(self.ships.items(), key=lambda item: item[1].get('seen', 0))
            self.ships = dict(ranked[-2000:])

    def _keep_identity(self, vessel, previous):
        if vessel.get('kind') in (None, '', 'other') and previous.get('kind') not in (None, '', 'other'):
            vessel['kind'] = previous['kind']
        if vessel.get('length') is None and previous.get('length') is not None:
            vessel['length'] = previous['length']
        if vessel.get('beam') is None and previous.get('beam') is not None:
            vessel['beam'] = previous['beam']
        if not vessel.get('name') and previous.get('name'):
            vessel['name'] = previous['name']

    def _stop_stream(self):
        thread = self.stream
        self.stream = None
        if thread is not None:
            thread.stop()

    def _visible(self):
        try:
            lat, lon, radius_m = self._place()
        except (TypeError, ValueError):
            return [], []
        bearing = self._bearing()
        self._track_seen = set()
        ships = self._project(self.ships, 'ship', lat, lon, bearing, radius_m)
        planes = self._project(self.planes, 'plane', lat, lon, bearing, radius_m)
        for key in list(self.tracks):
            if key not in self._track_seen:
                self.tracks.pop(key, None)
        return ships, planes

    def _project(self, bucket, layer, lat, lon, bearing, radius_m):
        now = time.time()
        limit = self._max_age() * 60
        found = []
        for item in bucket.values():
            key = item.get('id')
            if now - item.get('seen', 0) > limit:
                continue
            point = project(item['lat'], item['lon'], lat, lon, bearing, radius_m)
            on_scope = in_scope(point)
            samples = note_track(
                self.tracks, key, item.get('lat'), item.get('lon'),
                item.get('alt_ft'), item.get('seen'), on_scope)
            if key:
                self._track_seen.add(key)
            if not on_scope or point is None:
                continue
            trail = []
            for lat_i, lon_i, alt_i, _seen in samples:
                older = project(lat_i, lon_i, lat, lon, bearing, radius_m)
                if older is None:
                    continue
                trail.append((older[0], older[1], alt_i))
            found.append((
                point[0] ** 2 + point[1] ** 2,
                point[0], point[1],
                item.get('sog'), item.get('cog'), item.get('heading'),
                item.get('kind') or ('aircraft' if layer == 'plane' else 'other'),
                item.get('length'), item.get('beam'),
                layer, bool(item.get('on_ground')),
                item.get('span'), bool(item.get('rotor')),
                item.get('alt_ft'), trail,
            ))
        found.sort()
        cap = int(self.config.get('max-targets') or 400)
        return [(
            r, f, sog, cog, heading, kind, length, beam, lay, ground, span, rotor, alt, trail,
        ) for _d, r, f, sog, cog, heading, kind, length, beam, lay, ground, span, rotor, alt, trail
            in found[:cap]]

    def _ring_labels(self):
        try:
            radius = float(self.config['radius'])
            unit = self.config['radius-unit']
        except (TypeError, ValueError, KeyError):
            return ('', '')
        return (format_radius(radius / 3.0, unit),
                format_radius(radius * 2.0 / 3.0, unit))

    def _place(self):
        lat = self._number('latitude')
        lon = self._number('longitude')
        if not -90 <= lat <= 90 or not -180 <= lon <= 180:
            raise ValueError('position')
        radius_m = radius_meters(self.config['radius'], self.config['radius-unit'])
        return lat, lon, radius_m

    def _number(self, key):
        value = self.config[key]
        if isinstance(value, str):
            value = self.expand(value).strip()
        return float(value)

    def _bearing(self):
        try:
            return float(self.config.get('bearing') or 0) % 360.0
        except (TypeError, ValueError):
            return 0.0

    def _ships_mode(self):
        name = str(self.config.get('ships') or 'openwaters').strip().lower()
        if name in ('off', 'none', 'no'):
            return 'off'
        if name in ('aishub', 'ais-hub', 'hub'):
            return 'aishub'
        if name in ('aisstream', 'aisstream.io', 'stream'):
            return 'aisstream'
        if name in ('aiscatcher', 'ais-catcher', 'catcher', 'local'):
            return 'aiscatcher'
        return 'openwaters'

    def _planes_mode(self):
        name = str(self.config.get('flights') or 'adsb').strip().lower()
        if name in ('off', 'none', 'no'):
            return 'off'
        if name in ('opensky', 'open-sky', 'osky'):
            return 'opensky'
        return 'adsb'

    def _secret(self, key):
        raw = self.config.get(key, '')
        if raw is None:
            return ''
        if not isinstance(raw, str):
            raw = str(raw)
        try:
            value = self.expand(raw).strip()
        except Exception:
            return ''
        if not value or '{' in value or '}' in value:
            return ''
        return value

    def _max_age(self):
        try:
            return max(1, min(180, int(float(self.config.get('max-age') or 10))))
        except (TypeError, ValueError):
            return 10

    def _interval(self, aishub):
        try:
            seconds = int(float(self.config.get('refresh') or 20))
        except (TypeError, ValueError):
            seconds = 20
        if aishub is True or aishub == 'aishub':
            return max(60, seconds)
        if aishub == 'aiscatcher':
            return max(5, seconds)
        return max(15, seconds)

    def _trace(self):
        color = QColor(self.color() or '#5EE08A')
        if not color.isValid() or color.lightness() < 70:
            color = QColor('#5EE08A')
        return color


def _layer_text(mode, status, count, one, many, color):
    if mode == 'off':
        label = '%s off' % one
    elif status:
        label = '%s %s' % (one, status)
    else:
        label = '%d %s' % (count, one if count == 1 else many)
    if color:
        return '<span style="color:%s">%s</span>' % (color, _esc(label))
    return _esc(label)


def _esc(text):
    return (str(text).replace('&', '&').replace('<', '<').replace('>', '>'))


def _px(font_size, height):
    text = str(font_size or '')
    if text.endswith('px'):
        try:
            return max(8, int(float(text[:-2])))
        except ValueError:
            pass
    return max(8, int(height * 0.042))
