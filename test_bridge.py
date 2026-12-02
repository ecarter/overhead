"""python3 -m unittest"""
import gzip, http.server, json, os, tempfile, threading, time, unittest, urllib.error, urllib.request

import bridge


def config(text="", **env):
    with tempfile.NamedTemporaryFile("w", suffix=".toml") as f:
        f.write(text)
        f.flush()
        return bridge.load_config({"OVERHEAD_CONFIG": f.name, **env})


class Config(unittest.TestCase):
    def test_example_is_the_defaults(self):
        here = os.path.dirname(os.path.abspath(__file__))
        self.assertEqual(bridge.load_config({"OVERHEAD_CONFIG": os.path.join(here, "config.example.toml")}), bridge.DEFAULTS)

    def test_settings_and_overrides(self):
        c = config('title = "X"\nhome = [1.5, -2]\nunits = "km"\n[adsb]\ndata = "http://h/d"\n')
        self.assertEqual((c["title"], c["units"], c["home"], c["adsb"]["data"]), ("X", "km", {"lat": 1.5, "lon": -2}, "http://h/d"))
        self.assertEqual(c["adsb"]["history"], "/run/tar1090")
        c = config("home = [1, 2]", OVERHEAD_HOME="51.5, -0.12", OVERHEAD_PORT="9000", OVERHEAD_NO_MESH="1")
        self.assertEqual((c["home"], c["port"], c["mesh"]["enabled"]), ({"lat": 51.5, "lon": -0.12}, 9000, False))
        self.assertTrue(bridge.DEFAULTS["mesh"]["enabled"], "the defaults themselves stay put")

    def test_mistakes_are_refused(self):
        for text in ("nope = 1", "[adsb]\nnope = 1", "adsb = 1", "title = 3", "port = true", 'port = "8547"', "port = 0",
                     "hide_home = 1", 'units = "nm"', "home = 1", "home = [1]", "home = [91, 0]", "home = [0, 181]",
                     "home = [nan, 0]", 'home = ["1", "2"]', "home = [true, 0]", "[gps]\nport = 70000", "= broken"):
            with self.subTest(text), self.assertRaises(SystemExit):
                config(text)
        for env in ({"OVERHEAD_HOME": v} for v in ("abc", "1", "91,0", "1,2,3", "nan,0")):
            with self.subTest(env), self.assertRaises(SystemExit):
                config(**env)
        with self.assertRaises(SystemExit):
            config(OVERHEAD_PORT="x")
        with self.assertRaises(SystemExit):
            bridge.load_config({"OVERHEAD_CONFIG": "/nonexistent.toml"})


class Sources(unittest.TestCase):
    """A made-up receiver, read from a folder and over HTTP."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.now = time.time()
        self.write("receiver.json", {"lat": 10.0, "lon": 20.0})
        self.write("aircraft.json", {"now": self.now, "messages": 100, "aircraft": [
            {"hex": "aaa111", "flight": "TST1 ", "lat": 10.1, "lon": 20.1, "seen_pos": 2, "alt_baro": 9000, "baro_rate": 64, "gs": 200, "track": 90},
            {"hex": "old109", "lat": 10.2, "lon": 20.2, "seen_pos": 1, "altitude": 500, "vert_rate": -64, "speed": 80},
            {"hex": "ground", "lat": 10.3, "lon": 20.3, "seen_pos": 1, "alt_baro": "ground"},
            {"hex": "stale1", "lat": 10.4, "lon": 20.4, "seen_pos": 61}, {"hex": "nopos1"}]})
        ms = int(self.now * 1000)
        for at, lat in ((ms - 3_600_000, 1.0), (ms - 60_000, 10.5)):
            row = ["aaa111", 8000, 0, 0, lat, 20.5, 0, 0, 0, 0]
            name = os.path.join(self.dir.name, f"chunk_{at}.gz")
            with gzip.open(name, "wt") as f:
                old = ["aaa111", 8000, 0, 0, 2.0, 20.5, 0, 0, 0, 0]   # from before the 15 minutes, in the same file
                json.dump({"files": [{"now": at / 1000 - 3000, "aircraft": [old]}, {"now": at / 1000, "aircraft": [row]}]}, f)
        # as tar1090 writes it: "chunks" stops short of the 15 minutes, "chunks_all" doesn't
        self.write("chunks.json", {"chunks": ["current_large.gz"], "chunks_all": [
            f"chunk_{ms - 3_600_000}.gz", f"chunk_{ms - 60_000}.gz", "current_large.gz", "chunk_../x.gz"]})
        bridge.last_home, bridge.home_at = None, 0
        bridge.rate.update(t=0, n=0, v=0.0)
        outer = self

        class Files(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a):
                super().__init__(*a, directory=outer.dir.name)

            def log_message(self, *a):
                pass
        self.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Files)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()

    def tearDown(self):
        self.web.shutdown()
        self.web.server_close()
        self.dir.cleanup()

    def write(self, name, data):
        with open(os.path.join(self.dir.name, name), "w") as f:
            json.dump(data, f)

    def use(self, base):
        bridge.cfg = config(f'[adsb]\ndata = "{base}"\nhistory = "{base}"\n')

    def test_folder_and_web_agree(self):
        for base in (self.dir.name, f"http://127.0.0.1:{self.web.server_port}", f"http://127.0.0.1:{self.web.server_port}/"):
            with self.subTest(base):
                bridge.last_home, bridge.home_at = None, 0
                self.use(base)
                self.assertEqual(bridge.home(), {"lat": 10.0, "lon": 20.0})
                seen = {a["hex"]: a for a in bridge.aircraft()}
                self.assertEqual(sorted(seen), ["aaa111", "ground", "old109"])
                self.assertEqual((seen["aaa111"]["flight"], seen["aaa111"]["alt"]), ("TST1", 9000))
                self.assertEqual((seen["old109"]["alt"], seen["old109"]["rate"], seen["old109"]["gs"]), (500, -64, 80))
                self.assertEqual(seen["ground"]["alt"], 0)
                self.assertEqual([p[1] for p in bridge.trails()["aaa111"]], [10.5], "only the last 15 minutes")

    def test_nothing_there(self):
        for base in ("/nonexistent", "http://127.0.0.1:1"):
            self.use(base)
            bridge.last_home, bridge.home_at = None, 0
            self.assertEqual((bridge.home(), bridge.aircraft(), bridge.trails()), (None, [], {}))

    def test_home_outlives_a_restart_and_config_wins(self):
        self.use(self.dir.name)
        self.assertEqual(bridge.home(), {"lat": 10.0, "lon": 20.0})
        os.remove(os.path.join(self.dir.name, "receiver.json"))
        bridge.home_at = 0
        self.assertEqual(bridge.home(), {"lat": 10.0, "lon": 20.0})
        bridge.cfg["home"] = {"lat": 1, "lon": 2}
        self.assertEqual(bridge.home(), {"lat": 1, "lon": 2})

    def test_turned_off(self):
        self.use(self.dir.name)
        bridge.cfg["adsb"]["enabled"] = False
        st = bridge.live(0)
        self.assertEqual((st["aircraft"], st["home"], st["trails"], st["sources"]["adsb"]), ([], None, {}, False))

    def test_message_rate(self):
        self.use(self.dir.name)
        bridge.aircraft()
        self.write("aircraft.json", {"now": self.now + 10, "messages": 250, "aircraft": []})
        bridge.aircraft()
        self.assertEqual(bridge.rate["v"], 15.0)

    def test_only_local_names_are_answered(self):
        self.use(self.dir.name)
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), bridge.H)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        try:
            def get(path, host=None):
                r = urllib.request.Request(f"http://127.0.0.1:{s.server_port}{path}", headers={"Host": host} if host else {})
                try:
                    with urllib.request.urlopen(r, timeout=5) as a:
                        return a.status
                except urllib.error.HTTPError as e:
                    e.close()
                    return e.code
            self.assertEqual(get("/live?since=0"), 200)
            self.assertEqual(get("/live", f"localhost:{s.server_port}"), 200)
            self.assertEqual(get("/live", "evil.example"), 403)
            self.assertEqual(get("/", "evil.example:80"), 403)
            self.assertEqual(get("/live?since=x"), 400)
            self.assertEqual(get("/config.toml"), 404)
        finally:
            s.shutdown()
            s.server_close()


if __name__ == "__main__":
    unittest.main()
