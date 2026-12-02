#!/usr/bin/env python3
"""overhead bridge: live state of what the radios hear, for the display in index.html.

  GET /                     -> index.html
  GET /live?since=SEQ       -> {now, home, ui, sources, aircraft, nodes, packets (seq > SEQ), seq, sats, mesh, msgs}
  GET /live?since=0         -> the same plus trails: last TRAIL_MIN minutes from tar1090 history

  aircraft  [{hex, flight, lat, lon, alt, rate, seen, track, gs}]   positions from readsb
  nodes     [{id, short, lat, lon, heard}]                mesh nodes with a position, heard in 24 h
  packets   [{seq, t, id, snr, hops, kind}]               mesh packets (our own node excluded)
  sats      [{az, el, used}]                              gpsd sky view

Every source is optional. Settings come from config.toml beside this file, or the file
named by OVERHEAD_CONFIG; config.example.toml lists them all. These override it:

  OVERHEAD_HOME="lat,lon"   where the receiver is, when readsb doesn't say
  OVERHEAD_PORT=8547        the port to serve on
  OVERHEAD_NO_MESH=1        leave the mesh alone (meshtasticd's TCP API serves ONE client at a time)

The mesh needs the meshtastic Python package; nothing else needs more than the standard library.
"""

import glob, gzip, json, math, os, socket, sys, threading, time, urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
TRAIL_MIN = 15
URL_TIMEOUT, MAX_BYTES = 3, 32_000_000

DEFAULTS = {
    "title": "OVERHEAD", "subtitle": "", "units": "mi", "hide_home": False, "home": None,
    "bind": "127.0.0.1", "port": 8547,
    "adsb": {"enabled": True, "data": "/run/readsb", "history": "/run/tar1090"},
    "mesh": {"enabled": True, "host": "127.0.0.1", "port": 4403, "band": "906 MHz"},
    "gps": {"enabled": True, "host": "127.0.0.1", "port": 2947},
}


def die(text):
    raise SystemExit(f"overhead: {text}")


def check_home(lat, lon, where):
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in (lat, lon)) \
            or abs(lat) > 90 or abs(lon) > 180:
        die(f"{where} must be a latitude and a longitude in decimal degrees")
    return {"lat": lat, "lon": lon}


def load_config(env=os.environ):
    path = env.get("OVERHEAD_CONFIG") or os.path.join(HERE, "config.toml")
    given = {}
    if env.get("OVERHEAD_CONFIG") or os.path.exists(path):
        try:
            import tomllib
        except ImportError:
            die("reading config.toml needs Python 3.11 or newer")
        try:
            with open(path, "rb") as f:
                given = tomllib.load(f)
        except (OSError, tomllib.TOMLDecodeError) as e:
            die(f"{path}: {e}")
    cfg = {k: dict(v) if isinstance(v, dict) else v for k, v in DEFAULTS.items()}

    def put(into, key, value, default, name):
        kind = bool if isinstance(default, bool) else int if isinstance(default, int) else str
        if type(value) is not kind:
            die(f"{name} must be {'true or false' if kind is bool else 'a whole number' if kind is int else 'text'}")
        into[key] = value

    for key, value in given.items():
        if key not in DEFAULTS:
            die(f"unknown setting {key}")
        if isinstance(DEFAULTS[key], dict):
            if not isinstance(value, dict):
                die(f"{key} must be a table")
            for k, v in value.items():
                if k not in DEFAULTS[key]:
                    die(f"unknown setting {key}.{k}")
                put(cfg[key], k, v, DEFAULTS[key][k], f"{key}.{k}")
        elif key == "home":
            if not isinstance(value, list) or len(value) != 2:
                die("home must be [latitude, longitude]")
            cfg["home"] = check_home(*value, "home")
        else:
            put(cfg, key, value, DEFAULTS[key], key)
    if env.get("OVERHEAD_HOME", "").strip():
        try:
            lat, lon = (float(v) for v in env["OVERHEAD_HOME"].split(","))
        except ValueError:
            die('OVERHEAD_HOME must be "lat,lon" in decimal degrees')
        cfg["home"] = check_home(lat, lon, "OVERHEAD_HOME")
    if env.get("OVERHEAD_PORT"):
        if not env["OVERHEAD_PORT"].isdigit():
            die("OVERHEAD_PORT must be a whole number")
        cfg["port"] = int(env["OVERHEAD_PORT"])
    if env.get("OVERHEAD_NO_MESH") == "1":
        cfg["mesh"]["enabled"] = False
    if cfg["units"] not in ("mi", "km"):
        die('units must be "mi" or "km"')
    for name, port in (("port", cfg["port"]), ("mesh.port", cfg["mesh"]["port"]), ("gps.port", cfg["gps"]["port"])):
        if not 0 < port < 65536:
            die(f"{name} must be between 1 and 65535")
    return cfg


cfg = DEFAULTS
lock = threading.Lock()
packets, nodes, sats = [], {}, []
seq, mesh_ok = 0, False


def fetch(base, name):
    """The bytes of a file in a folder, or under an http(s) address."""
    if base.startswith(("http://", "https://")):
        with urllib.request.urlopen(f"{base.rstrip('/')}/{name}", timeout=URL_TIMEOUT) as r:
            data = r.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("too big")
    else:
        with open(os.path.join(base, name), "rb") as f:
            data = f.read()
    return gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data


last_home, home_at = None, 0


def home():
    """Where the receiver is: the config, else what readsb was given, else None."""
    global last_home, home_at
    if cfg["home"]:
        return cfg["home"]
    if cfg["adsb"]["enabled"] and time.time() - home_at > (60 if last_home else 2):
        home_at = time.time()
        try:
            r = json.loads(fetch(cfg["adsb"]["data"], "receiver.json"))
            last_home = {"lat": r["lat"], "lon": r["lon"]}
        except Exception:
            pass                                      # readsb restarting: keep the last one
    return last_home


rate = {"t": 0, "n": 0, "v": 0.0}


def aircraft():
    if not cfg["adsb"]["enabled"]:
        return []
    try:
        a = json.loads(fetch(cfg["adsb"]["data"], "aircraft.json"))
        t, n = a["now"], a.get("messages", 0)
    except Exception:
        return []
    if t - rate["t"] >= 5:                            # ADS-B messages per second
        if rate["t"]:
            rate["v"] = max(0.0, (n - rate["n"]) / (t - rate["t"]))
        rate["t"], rate["n"] = t, n
    out = []
    for p in a.get("aircraft", []):
        if "lat" not in p or "lon" not in p or p.get("seen_pos", 99) > 60:
            continue
        alt = p.get("alt_baro", p.get("altitude"))    # older dump1090s use the second names
        out.append({"hex": p["hex"], "flight": (p.get("flight") or "").strip(),
                    "lat": p["lat"], "lon": p["lon"],
                    "alt": alt if isinstance(alt, (int, float)) else 0,
                    "rate": p.get("baro_rate", p.get("vert_rate", 0)) or 0, "seen": p.get("seen_pos", 0),
                    "track": p.get("track", p.get("true_heading", 0)) or 0,
                    "gs": p.get("gs", p.get("speed", 0)) or 0})
    return out


def history_chunks():
    """tar1090's timed history files (chunk_<milliseconds>.gz), oldest first."""
    base = cfg["adsb"]["history"]
    if base.startswith(("http://", "https://")):
        index = json.loads(fetch(base, "chunks.json"))
        names = index.get("chunks_all") or index.get("chunks", [])   # "chunks" is only the last few minutes
    else:
        names = [os.path.basename(f) for f in glob.glob(os.path.join(base, "chunk_*.gz"))]
    return sorted(n for n in names if n.startswith("chunk_") and n.endswith(".gz") and n[6:-3].isdigit())


def trails():
    cutoff, out = time.time() - TRAIL_MIN * 60, {}
    if not (cfg["adsb"]["enabled"] and cfg["adsb"]["history"]):
        return out
    try:
        names = history_chunks()
    except Exception:
        return out
    for name in names:
        if int(name[6:-3]) / 1000 < cutoff - 30:
            continue
        try:
            data = json.loads(fetch(cfg["adsb"]["history"], name))
        except Exception:
            continue
        for snap in data.get("files", []):
            t = snap["now"]
            if t < cutoff:
                continue
            for row in snap["aircraft"]:
                if row[4] is None:
                    continue
                pts = out.setdefault(row[0], [])
                if not pts or pts[-1][1:3] != [row[4], row[5]]:
                    alt = row[1] if isinstance(row[1], (int, float)) else 0
                    pts.append([t, row[4], row[5], alt])
    return out


def mesh_thread():
    global seq, mesh_ok
    try:
        from meshtastic.tcp_interface import TCPInterface
        from pubsub import pub
    except ImportError:
        print("overhead: no mesh: the meshtastic Python package isn't installed", file=sys.stderr)
        cfg["mesh"]["enabled"] = False
        return

    def remember(nid, n, heard=None):
        p = (n or {}).get("position") or {}
        if "latitude" not in p or "longitude" not in p:
            return
        u = (n or {}).get("user") or {}
        nodes[nid] = {"id": nid, "short": u.get("shortName") or nid[-4:],
                      "lat": p["latitude"], "lon": p["longitude"],
                      "heard": heard or n.get("lastHeard") or 0}

    def on_receive(packet, interface):
        global seq
        my = getattr(getattr(interface, "myInfo", None), "my_node_num", None)
        if my is not None and packet.get("from") == my:
            return
        fid = packet.get("fromId") or f"!{packet.get('from', 0):08x}"
        hs, hl = packet.get("hopStart"), packet.get("hopLimit")
        with lock:
            seq += 1
            packets.append({"seq": seq, "t": time.time(), "id": fid,
                            "snr": packet.get("rxSnr", 0),
                            "kind": ((packet.get("decoded") or {}).get("portnum") or "?").replace("_APP", "").lower(),
                            "hops": (hs - hl) if isinstance(hs, int) and isinstance(hl, int) else None})
            del packets[:-200]
            remember(fid, (interface.nodes or {}).get(fid), time.time())

    pub.subscribe(on_receive, "meshtastic.receive")
    while True:
        try:
            iface = TCPInterface(hostname=cfg["mesh"]["host"], portNumber=cfg["mesh"]["port"])
            mesh_ok = True
            with lock:
                for nid, n in (iface.nodes or {}).items():
                    remember(nid, n)
            while getattr(iface, "isConnected", None) is None or iface.isConnected.is_set():
                time.sleep(5)
        except Exception:
            pass
        mesh_ok = False
        time.sleep(30)


def gps_thread():
    global sats
    while True:
        try:
            s = socket.create_connection((cfg["gps"]["host"], cfg["gps"]["port"]), timeout=30)
            s.sendall(b'?WATCH={"enable":true,"json":true}\n')
            buf = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    try:
                        m = json.loads(line)
                    except Exception:
                        continue
                    if m.get("class") == "SKY" and "satellites" in m:
                        sats = [{"az": v["az"], "el": v["el"], "used": bool(v.get("used"))}
                                for v in m["satellites"]
                                if v.get("az") is not None and v.get("el") is not None]
        except Exception:
            pass
        time.sleep(15)


def live(since):
    now = time.time()
    seen, where = aircraft(), home()                  # may wait on the network, so not under the lock
    with lock:
        st = {"now": now, "home": where, "aircraft": seen,
              "nodes": [n for n in nodes.values() if now - n["heard"] < 86400],
              "packets": [p for p in packets if p["seq"] > since],
              "seq": seq, "sats": sats, "mesh": mesh_ok, "msgs": round(rate["v"], 1),
              "sources": {k: cfg[k]["enabled"] for k in ("adsb", "mesh", "gps")},
              "ui": {"title": cfg["title"], "subtitle": cfg["subtitle"], "units": cfg["units"],
                     "hide": cfg["hide_home"], "band": cfg["mesh"]["band"]}}
    if since == 0:
        st["trails"] = trails()
    return st


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        # /live says where home is. On the loopback address, answer only pages that asked for it
        # by a local name, so a website can't read it by pointing its own name here.
        name = (self.headers.get("Host") or "").rsplit(":", 1)[0].lower()
        if cfg["bind"] in ("127.0.0.1", "localhost") and name not in ("127.0.0.1", "localhost"):
            return self.send(403, b"local only", "text/plain")
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            return self.send(200, open(os.path.join(HERE, "index.html"), "rb").read(),
                             "text/html; charset=utf-8")
        if u.path == "/live":
            since = parse_qs(u.query).get("since", ["0"])[0]
            if not since.isdigit():
                return self.send(400, b"bad since", "text/plain")
            return self.send(200, json.dumps(live(int(since)), separators=(",", ":")).encode(),
                             "application/json")
        self.send(404, b"not found", "text/plain")


def main():
    global cfg
    cfg = load_config()
    if cfg["gps"]["enabled"]:
        threading.Thread(target=gps_thread, daemon=True).start()
    if cfg["mesh"]["enabled"]:
        threading.Thread(target=mesh_thread, daemon=True).start()
    try:
        server = ThreadingHTTPServer((cfg["bind"], cfg["port"]), H)
    except OSError as e:
        die(f"can't serve on {cfg['bind']}:{cfg['port']}: {e.strerror}")
    print(f"overhead: http://{cfg['bind']}:{cfg['port']}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
