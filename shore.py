"""Map tiles for one station.

The widget asks Esri for the unlabeled canvas tiles that cover the
config coordinates, once, when it starts. Those tiles are the ground,
drawn tilted under the scope. No Qt here.
"""
import math

M_PER_DEG_LAT = 111320.0
EQUATOR_M = 40075016.68557849
# Roads, water, and parks. No place names and no road numbers.
# Esri's path is zoom/y/x.
TILE_URL = (
    'https://server.arcgisonline.com/ArcGIS/rest/services/'
    'Canvas/World_Light_Gray_Base/MapServer/tile/%d/%d/%d'
)


def recolor_ground(data):
    """Water becomes black. Land keeps its shading, drawn in dark green.

    The canvas tiles are light gray. Water is the flat blue-gray around
    (208, 207, 212). Everything else is land or a road.
    """
    buf = bytearray(data)
    index = 0
    end = len(buf) - 2
    while index < end:
        red = buf[index]
        green = buf[index + 1]
        blue = buf[index + 2]
        if blue >= red + 3 and blue >= green and red < 220:
            buf[index] = 0
            buf[index + 1] = 0
            buf[index + 2] = 0
        else:
            shade = (red + green + blue) / 3.0
            span = (shade - 180.0) / 80.0
            if span < 0.0:
                span = 0.0
            elif span > 1.0:
                span = 1.0
            buf[index] = int(4 + span * 22)
            buf[index + 1] = int(22 + span * 58)
            buf[index + 2] = int(10 + span * 22)
        index += 3
    return bytes(buf)


def is_osm_water(r, g, b):
    """True for OpenStreetMap Carto water, including a soft edge.

    Roads, parks, and buildings stay land. The water fill used by the
    public tiles is a blue around (170, 211, 223).
    """
    return b > r + 15 and b > 140 and g > r and b >= g - 10 and r < 190


def is_pale_seam(r, g, b):
    """Light tile-edge pixels. Red buildings and dark parks stay land."""
    if r > b + 35 and r > g:
        return False
    return min(r, g, b) >= 150 and (r + g + b) >= 500


def blacken_water(width, height, data):
    """Water becomes black, including the pale horizontal seam on a tile edge.

    OpenStreetMap leaves two or three light rows where water tiles meet.
    Those rows are painted black. Land away from that seam is left alone.
    """
    buf = bytearray(data)
    if width < 1 or height < 1 or len(buf) < width * height * 3:
        return bytes(buf)

    def at(x, y):
        index = (y * width + x) * 3
        return buf[index], buf[index + 1], buf[index + 2]

    def paint(x, y):
        index = (y * width + x) * 3
        buf[index] = 0
        buf[index + 1] = 0
        buf[index + 2] = 0

    water = bytearray(width * height)
    for y in range(height):
        row = y * width
        for x in range(width):
            if is_osm_water(*at(x, y)):
                water[row + x] = 1
                paint(x, y)
    if width < 2 or height < 2:
        return bytes(buf)

    def touches_water(x, y):
        y0 = y - 1 if y > 0 else 0
        y1 = y + 1 if y + 1 < height else y
        x0 = x - 1 if x > 0 else 0
        x1 = x + 1 if x + 1 < width else x
        for ny in range(y0, y1 + 1):
            row = ny * width
            for nx in range(x0, x1 + 1):
                if water[row + nx]:
                    return True
        return False

    for y in range(height):
        for x in (0, width - 1):
            if not water[y * width + x] and touches_water(x, y):
                paint(x, y)
    for x in range(width):
        for y in (0, height - 1):
            if not water[y * width + x] and touches_water(x, y):
                paint(x, y)

    # A pale pixel with water directly above and below is a crack in the water.
    for y in range(1, height - 1):
        for x in range(width):
            if water[y * width + x]:
                continue
            if water[(y - 1) * width + x] and water[(y + 1) * width + x]:
                if is_pale_seam(*at(x, y)):
                    paint(x, y)
                    water[y * width + x] = 1

    # The horizontal join is often two or three pale rows, not one.
    band = 4
    for edge, step in ((0, 1), (height - 1, -1)):
        for x in range(width):
            seen = False
            for d in range(band):
                y = edge + step * d
                if y < 0 or y >= height:
                    break
                if water[y * width + x]:
                    seen = True
                    break
            if not seen:
                continue
            for d in range(band):
                y = edge + step * d
                if y < 0 or y >= height:
                    break
                if water[y * width + x]:
                    continue
                if is_pale_seam(*at(x, y)):
                    paint(x, y)
                    water[y * width + x] = 1
    return bytes(buf)


def unproject(right, forward, center_lat, center_lon, bearing_deg, radius_m):
    """Inverse of radarmath.project. right/forward are in radii."""
    bearing = math.radians(bearing_deg)
    north = (forward * math.cos(bearing) - right * math.sin(bearing)) * radius_m
    east = (forward * math.sin(bearing) + right * math.cos(bearing)) * radius_m
    lat = center_lat + north / M_PER_DEG_LAT
    cos = math.cos(math.radians(center_lat))
    if abs(cos) < 0.01:
        cos = 0.01 if cos >= 0 else -0.01
    lon = center_lon + east / (M_PER_DEG_LAT * cos)
    return lat, lon


def mercator_tile(lat, lon, zoom):
    """Fractional tile x, y. y grows south, the same way the tiles do."""
    n = 2.0 ** zoom
    lat = max(-85.05112878, min(85.05112878, lat))
    xf = (lon + 180.0) / 360.0 * n
    yf = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n
    return xf, yf


def pixel_latlon(zoom, x, y, fx, fy):
    """fx, fy are 0..1 inside tile (x, y)."""
    n = 2.0 ** zoom
    lon = (x + fx) / n * 360.0 - 180.0
    yf = y + fy
    lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * yf / n))))
    return lat, lon


def choose_zoom(lat, radius_m):
    """Zoom where the circle is about four tiles across."""
    cos = max(0.2, abs(math.cos(math.radians(lat))))
    diameter = max(2000.0, float(radius_m) * 2.0)
    ratio = (EQUATOR_M * cos * 4.0) / diameter
    if ratio <= 1.0:
        zoom = 0
    else:
        zoom = int(round(math.log(ratio, 2)))
    return max(8, min(14, zoom))


def _cover(lat, lon, radius_m, zoom):
    dlat = (radius_m * 1.12) / M_PER_DEG_LAT
    cos = max(0.2, abs(math.cos(math.radians(lat))))
    dlon = (radius_m * 1.12) / (M_PER_DEG_LAT * cos)
    xs = []
    ys = []
    for la, lo in (
        (lat - dlat, lon - dlon),
        (lat - dlat, lon + dlon),
        (lat + dlat, lon - dlon),
        (lat + dlat, lon + dlon),
    ):
        xf, yf = mercator_tile(la, lo, zoom)
        xs.append(xf)
        ys.append(yf)
    x0 = int(math.floor(min(xs)))
    x1 = int(math.floor(max(xs)))
    y0 = int(math.floor(min(ys)))
    y1 = int(math.floor(max(ys)))
    n = 1 << zoom
    coords = []
    for x in range(x0, x1 + 1):
        for y in range(y0, y1 + 1):
            if 0 <= y < n:
                coords.append((x % n, y))
    return coords


def tiles_for(lat, lon, radius_m):
    """(zoom, [(x, y), ...]) covering the circle. At most 25 tiles."""
    zoom = choose_zoom(lat, radius_m)
    coords = _cover(lat, lon, radius_m, zoom)
    while zoom > 8 and len(coords) > 25:
        zoom -= 1
        coords = _cover(lat, lon, radius_m, zoom)
    return zoom, coords


def tile_url(zoom, x, y):
    return TILE_URL % (zoom, y, x)


def _bilinear(colors, tx, ty):
    weights = (
        (1.0 - tx) * (1.0 - ty),
        tx * (1.0 - ty),
        (1.0 - tx) * ty,
        tx * ty,
    )
    total = 0.0
    red = green = blue = 0.0
    for color, weight in zip(colors, weights):
        if color is None or weight <= 0.0:
            continue
        total += weight
        red += color[0] * weight
        green += color[1] * weight
        blue += color[2] * weight
    if total <= 0.0:
        return None
    return (
        int(red / total + 0.5),
        int(green / total + 0.5),
        int(blue / total + 0.5),
    )


class ShoreChart:
    """Map tiles for the station that was current when the widget started.

    Each tile is (width, height, RGB bytes), row-major, three bytes a pixel.
    """

    def __init__(self, zoom, tiles, lat, lon, radius_m):
        self.zoom = zoom
        self.tiles = tiles
        self.masks = tiles
        self.lat = lat
        self.lon = lon
        self.radius_m = radius_m

    def sample(self, lat, lon):
        """(r, g, b) filtered from the tiles, or None.

        Bilinear, so the tilted ground does not show hard pixels.
        """
        if not self.tiles or self.zoom is None:
            return None
        xf, yf = mercator_tile(lat, lon, self.zoom)
        n = 1 << self.zoom
        x = int(math.floor(xf)) % n
        y = int(math.floor(yf))
        rec = self.tiles.get((self.zoom, x, y))
        if rec is None:
            return None
        width, height, buf = rec
        if width < 1 or height < 1 or len(buf) < width * height * 3:
            return None
        gx = xf * width - 0.5
        gy = yf * height - 0.5
        x0 = math.floor(gx)
        y0 = math.floor(gy)
        tx = gx - x0
        ty = gy - y0
        c00 = self._texel(x0, y0, width, height, n)
        c10 = self._texel(x0 + 1, y0, width, height, n)
        c01 = self._texel(x0, y0 + 1, width, height, n)
        c11 = self._texel(x0 + 1, y0 + 1, width, height, n)
        return _bilinear((c00, c10, c01, c11), tx, ty)

    def _texel(self, ix, iy, width, height, n):
        if width < 1 or height < 1:
            return None
        tx = int(math.floor(ix / float(width)))
        ty = int(math.floor(iy / float(height)))
        if ty < 0 or ty >= n:
            return None
        rec = self.tiles.get((self.zoom, tx % n, ty))
        if rec is None:
            return None
        tw, th, buf = rec
        if tw != width or th != height or len(buf) < width * height * 3:
            return None
        px = int(ix - tx * width)
        py = int(iy - ty * height)
        if px < 0 or py < 0 or px >= width or py >= height:
            return None
        index = (py * width + px) * 3
        return buf[index], buf[index + 1], buf[index + 2]

    def is_water(self, lat, lon):
        if not self.masks or self.zoom is None:
            return True
        xf, yf = mercator_tile(lat, lon, self.zoom)
        n = 1 << self.zoom
        x = int(math.floor(xf)) % n
        y = int(math.floor(yf))
        rec = self.masks.get((self.zoom, x, y))
        if rec is None:
            return True
        width, height, buf = rec
        if len(buf) != width * height:
            return False
        fx = xf - math.floor(xf)
        fy = yf - math.floor(yf)
        ix = min(width - 1, max(0, int(fx * width)))
        iy = min(height - 1, max(0, int(fy * height)))
        return buf[iy * width + ix] == 1
