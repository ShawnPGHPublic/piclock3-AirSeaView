# Air View

A [PiClock3](https://github.com/n0bel/PiClock3) widget. Ships and aircraft
around a latitude and longitude, drawn as if you are looking down at an
angle. Altitude is height above the water. There is no rotating sweep.

<img width="481" height="404" alt="3DFlight" src="https://github.com/user-attachments/assets/b7a4aeab-f92a-475c-90ef-ad45b06780af" />

The ground is the map, read once when the widget starts from the
latitude, longitude, and radius already in the config. It is not read
again if you change page. The map fills the whole region, tilted, so
altitude is height above it. There is no circle and no altitude scale.
Aircraft are lifted off the map. Ships stay on the map.

Each track keeps the last four reports. The line is thin and fades
out toward the older end. When a target leaves the view, its line is
removed with it.

Icons are the Air Ship Radar marks at 75% of that size. Under the scope,
in small text, is the ship count, the airplane count, and the altitude
ceiling with no label on it.

```
140 ships  ·  86 airplanes  ·  45,100 ft
```

The widget fills the layout region it is given. `font-size` is a fraction
of that region's height. To make the scope bigger on the page, change the
region in `layouts/circle.yaml`.

This plugin is derived from
[piclock3-airshipradar](https://github.com/ShawnPGHPublic/piclock3-airshipradar),
which is itself derived from piclock3-ais-radar. The feeds, the hull
marks, and the AISStream socket come from there, under the same MIT license.
The ground is an unlabeled map (roads, water, and parks, no names),
from Esri's light gray canvas
([sources](https://www.esri.com/en-us/legal/copyright-trademarks)),
fetched once for the station in the config and drawn, tilted.


## Feeds

Ships and aircraft are separate settings. Both can be on. Either can be
`off`. The defaults need no key.

| Setting | Value | What it is | Key |
|---|---|---|---|
| `ships` | `openwaters` | Polls the [Open Waters](https://openwaters.io/ais/) AIS snapshot | none |
| `ships` | `aishub` | Polls [AISHub](https://www.aishub.net/api), at most once a minute | `username` |
| `ships` | `aisstream` | Holds [AISStream](https://aisstream.io/documentation) open while the page is showing | `apikey` |
| `ships` | `aiscatcher` | Polls an [AIS-catcher](https://github.com/jvde-github/AIS-catcher) on this LAN | none for the web viewer. `token` only if `aiscatcher-url` is an `/api/v1` service that requires a key |
| `flights` | `adsb` | Polls [adsb.lol](https://api.adsb.lol/v2/lat/0/lon/0/dist/25), a free ADS-B feed | none |
| `flights` | `opensky` | Polls the [OpenSky Network](https://openskynetwork.github.io/opensky-api/rest.html) state vectors | none |

Open Waters anonymous reads stay inside about a hundred square degrees.
A radius that would ask for more is not requested; the caption says
`radius too wide`. adsb.lol is asked for the circle in nautical miles,
capped at 250. OpenSky is asked for the bounding box of the circle.

AISHub and AISStream keys do not belong in `config.yaml`. Put them in
`ApiKeys.yaml` beside `PyQtPiClock3.py`:

```yaml
aishub: YOUR_USERNAME
aisstream: YOUR_KEY
```

And, once, in the clock config:

```yaml
apikeys: !include ApiKeys.yaml
```

The defaults are already `{apikeys.aishub}` and `{apikeys.aisstream}`.
With no key, an AISHub or AISStream scope still draws and the caption
says `no key`. It does not invent ships. `openwaters` and `adsb` do not
look at those keys.

## AIS-catcher on the same network

`ships: aiscatcher` reads a station you run. Aircraft stay on `flights`
(`adsb` or `opensky`) unless you turn them `off`. This is your receiver,
not the aiscatcher.org sharing site.

On the machine with the radio, managed mode (`AIS-catcher -E ... 0.0.0.0:8118`)
serves the control panel on 8118 and the web viewer on the next port, 8119.
The viewer is the page with the map. The control panel is not this list.
A standalone `AIS-catcher -N 8100` is the same list on 8100 instead. In the widget:

```yaml
ships: aiscatcher
aiscatcher-url: http://192.168.1.50:8119
refresh: 10
```

A host and port is enough. The widget requests `/api/ships.json`.
`http://127.0.0.1:8119` is the default, for AIS-catcher on the Pi itself.
`refresh` may be as short as 5 seconds. AISHub's one-minute floor does
not apply. Planes, base stations, and aids to navigation in that list are
not drawn as ships. See `examples/aiscatcher.yaml`.

If `/api/ships.json` answers 404 because only the newer HTTP API is on,
give the full path:

```yaml
aiscatcher-url: http://192.168.1.50:8111/api/v1/vessels
```

The widget then asks for the box around the station, at most 1000 ships.
A v1 API bound to the LAN rather than only `127.0.0.1` requires a key, or
`"public": true` in the AIS-catcher config. The key goes out as
`Authorization: Bearer`, and only to this ship feed:

```yaml
token: '{apikeys.aiscatcher}'
```

```yaml
# ApiKeys.yaml
aiscatcher: YOUR_KEY
```

Do not put the AISStream key in `token`. The open web viewer needs no
token. Ships the station no longer lists leave the scope on the next
reply. A ship it still lists is aged from how long ago the station heard
it, then dropped after `max-age`.

A page that is not showing closes the AISStream socket and does not poll.

## Install

From the top of a PiClock3 checkout:

```
# unzip AirView-piclock3.zip into the PiClock3 plugins folder, so the
# folder is plugins/AirView
python3 PyQtPiClock3.py plugins/AirView/examples/example.yaml
```

The folder name is the plugin name:

```yaml
widgets:
  traffic:
    plugin: plugins.AirView
    region: radar
    latitude: 30.3322
    longitude: -81.6557
    bearing: 0
    radius: 10
    radius-unit: mi
    ships: openwaters
    flights: adsb
```

The example looks at Jacksonville. `bearing` is degrees true at the far
side of the chart. `0` is north. The `circle` layout ships in `layouts/`.
It adds a `radar` region. It does not replace any region a shipped layout
already has.

`radius-unit` is `mi`, `km`, or `nm`.

To check the shape without Qt or a network:

```
python3 selftest.py
```

To check the clock config:

```
python3 PyQtPiClock3.py plugins/AirView/examples/example.yaml --check
```

## Settings

| | |
|---|---|
| `latitude`, `longitude` | Center of the circle. A number, or `{location.latitude}`. |
| `bearing` | Degrees true at the top. `0` is north. Tracking stays 360 either way. |
| `radius`, `radius-unit` | Reach of the circle. `mi`, `km`, or `nm`. |
| `ships` | `openwaters`, `aishub`, `aisstream`, `aiscatcher`, or `off`. Also `catcher` or `local`. |
| `flights` | `adsb`, `opensky`, or `off`. |
| `aiscatcher-url` | AIS-catcher web viewer. A host and port uses `/api/ships.json`. Default `http://127.0.0.1:8119`. |
| `username`, `apikey` | `{apikeys.aishub}` and `{apikeys.aisstream}`. |
| `token` | `{apikeys.aiscatcher}`, or empty. Bearer token for a locked v1 API. |
| `refresh` | Seconds. AISHub waits at least 60. The free feeds wait at least 15. AIS-catcher may be every 5. |
| `max-age` | Minutes a target stays after its last report. The trail is removed with it, and also the moment it leaves the circle. |
| `max-targets` | Nearest targets kept, per layer, when the circle is crowded. |
| `legend` | Color the two counts. On by default. |
| `font-size` | Caption size, a fraction of the region height. |

Ships are green. Aircraft are yellow, a quarter larger, and point along their recent track. The ground is the map, tilted,
across the whole region. Aircraft are lifted by altitude, with a thin
yellow trail that fades toward the older end. Ships leave a thin green
trail that fades the same way. There is no circle and no altitude scale.
The map is recolored: water is black, and the ground is dark green,
lighter where the canvas was lighter. It is filtered so the tilt does
not leave hard, stretched pixels. A failed map read is not tried again.

## Credit

Vessel positions and aircraft positions are other people's receivers.

- Open Waters AIS — [openwaters.io](https://openwaters.io/ais/)
- Esri light gray canvas — map with no labels, one read at start — [esri.com](https://www.esri.com/en-us/legal/copyright-trademarks)
- adsb.lol contributors
- OpenSky Network — [opensky-network.org](https://opensky-network.org)
- AISHub — [aishub.net](https://www.aishub.net)
- AISStream — [aisstream.io](https://aisstream.io)
- AIS-catcher — the receiver on your own network, [jvde-github/AIS-catcher](https://github.com/jvde-github/AIS-catcher)
- Hull marks, AIS parsing, and the AISStream socket are derived from
  piclock3-ais-radar by ShawnPGHPublic, MIT.
