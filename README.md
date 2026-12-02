# overhead

A film-UI tactical display of what your radios hear: ADS-B aircraft (1090 MHz), a Meshtastic
LoRa mesh and GNSS (1575 MHz). It's made to run full screen on a spare monitor. Every source
is optional; an ADS-B receiver alone is enough.

![overhead at 1024x768 with demo data: a tilted ground-plane map around home with mesh-node
antenna icons and packet lines, aircraft flying above the ground with dotted paths, target
brackets and data blocks; right column with band meters, rate sparklines, a GNSS sky dial and a
track list; RX log along the bottom](docs/screenshot.jpg)

*`index.html?still=1&demo=1`. Everything in the demo is invented, including where home is.*

## Try it

Open `index.html?demo=1` in a browser. It needs no radios and no bridge.

## What it draws

Line art throughout: solid strokes, except plane paths, which are dotted. Every moving or
blinking thing is tied to real data.

| element | rule |
|---|---|
| map | true map around home on a ground plane seen at an angle; the view swings about 15° either way every 2.5 min; zoomed so most of what is heard fills it (5 to 40 mi) |
| axes | N-S and E-W lines through home, a tick every mile (or km), labelled every 5 |
| aircraft | flies at its altitude above the ground: icon on its heading, drop line to a shadow ring, dotted 15-minute path, target brackets that lock on when first heard, data block (callsign, altitude, climb/descent, speed, distance, bearing) |
| mesh node | antenna icon where it last reported, dimmer the longer since heard (24 h) |
| packet | line on the ground from sender to home, fading over 2 min; a ring at the sender; a log line |
| home | reticle that turns at a speed set by the ADS-B message rate |
| scan line | one pass across the ground per data refresh (2 s) |
| panels | band meters with a status light that blinks on each event; 10-minute sparklines; GNSS sky dial; track list; RX log typed out as it arrives |

## Running it

```sh
cp config.example.toml config.toml   # optional: only to change something
./run.sh                             # bridge and a full-screen browser; Ctrl-C stops both
```

Needs Python 3 (3.11 or newer to read `config.toml`) and Chromium or Chrome. `--window` opens an
ordinary window, and `--no-browser` starts only the bridge, which serves
<http://127.0.0.1:8547/>.

| source | where it comes from | setting |
|---|---|---|
| aircraft | `aircraft.json` from readsb or dump1090, in a folder or at a web address | `[adsb] data` |
| their last 15 minutes | tar1090's history, in a folder or at a web address | `[adsb] history` |
| mesh | meshtasticd or a node, over TCP; needs the `meshtastic` Python package | `[mesh]` |
| satellites | gpsd | `[gps]` |

A source that isn't there stays empty. Turn it off in the config and the screen says "off".
`config.example.toml` lists every setting: title, miles or km, hiding the coordinates and the
label on the LoRa meter among them.

meshtasticd's TCP API serves one client at a time, so while overhead is connected another
program, such as [earshot](https://github.com/ecarter/earshot), can't be.

If `meshtastic` lives in its own environment, use that Python:

```sh
PYTHON=~/.local/share/pipx/venvs/meshtastic/bin/python ./run.sh
```

## Pieces

- `bridge.py`: a small local web server. Reads the sources and serves them as `/live`.
- `index.html`: the display. Two canvases: the map at 8 fps, panels, log and header at 4 fps
  (about half a CPU core on a Raspberry Pi CM4).
- `run.sh`: starts both.

## Where home is

The map is centred on the receiver. The position is `home` in `config.toml`, else the one readsb
was given; there is no built-in one. With neither, the page says so. The screen shows it to four
decimals: set `hide_home`, or add `?hide=1`, to leave the coordinates off before sharing a
picture. What's around it on the map can still give it away.

The bridge answers only this computer. If you change `bind`, anyone who can reach that address
can read where home is.

## Development

```sh
python3 -m unittest                                       # the bridge's tests
OVERHEAD_NO_MESH=1 OVERHEAD_PORT=8548 python3 bridge.py   # stays off meshtasticd
TZ=UTC chromium --headless=new --screenshot=out.png --window-size=1024,768 \
  --virtual-time-budget=5000 "file://$PWD/index.html?still=1&demo=1"
```

`?still=1` draws once and redraws after the headless resize. With `demo=1` it always shows the
same moment, so two captures match.

## License

MIT. See [LICENSE](LICENSE).
