"""Network watch (localclean.core.netwatch) — `privacy --net`.

nettop, lsof, ioreg and DNS are replaced with stand-ins; the sample text has
the shape of real macOS 27 output with the names and addresses changed.
"""

import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from localclean.core import netwatch as nw

NETTOP_J = """,bytes_in,bytes_out,
launchd.1,0,0,
mDNSResponder.501,1000,2000,
Creative Cloud .1659,7087,21962,
com.apple.WebKi.90247,23330,4440,
Brave Browser H.82067,12749,4259,
Claude Helper.16617,1142546,2851047,
"""

NETTOP_FULL = """time,,interface,state,bytes_in,bytes_out,rx_dupe,rx_ooo,re-tx,rtt_avg,rcvsize,tx_win,tc_class,tc_mgt,cc_algo,P,C,R,W,arch,
12:57:01.652245,launchd.1,,,0,0,0,0,0,,,,,,,,,,,,
12:57:01.652261,Creative Cloud .1659,,,7087,21962,0,0,0,,,,,,,,,,,,
"""

LSOF = r"""COMMAND                                    PID         USER   FD   TYPE             DEVICE SIZE/OFF NODE NAME
ControlCenter                              703 someone    9u  IPv4 0xaa56e21415861d3c      0t0  TCP *:7000 (LISTEN)
rapportd                                   755 someone   26u  IPv4 0x118e7c97e19e9ae0      0t0  TCP 192.168.1.10:50828->192.168.1.24:49279 (ESTABLISHED)
corespeechd                                782 someone    4u  IPv6 0xd8e4af66e18ec8e7      0t0  TCP [fe80:11::148e:79ff:fe8e:c1fa]:50587->[fe80:11::148e:79ff:fe8e:c105]:49227 (ESTABLISHED)
Adobe\x20Desktop\x20Service               1604 someone   37u  IPv4 0x8ad2a3c6270488fc      0t0  TCP 127.0.0.1:15292 (LISTEN)
Claude\x20Helper                         16617 someone   24u  IPv4 0x2ba998b41b5bebc8      0t0  UDP 192.168.1.10:51025->93.184.216.34:443
Claude\x20Helper                         16617 someone   26u  IPv4 0xbb92fdeca430e31f      0t0  TCP 192.168.1.10:50638->93.184.216.34:443 (ESTABLISHED)
Brave\x20Browser\x20Helper\x20(Aperitif) 82067 someone   32u  IPv4 0x5a8633b75952ab1a      0t0  TCP 192.168.1.10:52058->140.82.112.3:443 (ESTABLISHED)
Brave\x20Browser\x20Helper\x20(Aperitif) 82067 someone   33u  IPv4 0xdc348949939044cc      0t0  TCP 127.0.0.1:51404->127.0.0.1:3847 (CLOSE_WAIT)
"""

IOREG_IDLE = '    | | |   "HIDIdleTime" = {ns}\n'

DNS = {
    "93.184.216.34": "edge-12.lhr.example-cdn.net",
    "140.82.112.3": "lb-140-82-112-3-iad.github.com",
}


def fake_dns(ip):
    if ip in DNS:
        return (DNS[ip], [], [ip])
    raise OSError("no PTR")


class FakeMac:
    """Answers nettop / lsof / ioreg; tests change the fields between samples."""

    def __init__(self):
        self.nettop = NETTOP_J
        self.lsof = LSOF
        self.idle_s = 1.0
        self.nettop_rc = 0
        self.ages = {}            # pid → seconds since start; others are a day old
        self.calls = []

    def run(self, cmd, **kwargs):
        self.calls.append(cmd[0])
        tool = cmd[0].rsplit("/", 1)[-1]
        if tool == "nettop":
            return subprocess.CompletedProcess(cmd, self.nettop_rc, self.nettop, "nettop: boom")
        if tool == "lsof":
            return subprocess.CompletedProcess(cmd, 0, self.lsof, "")
        if tool == "ioreg":
            return subprocess.CompletedProcess(cmd, 0, IOREG_IDLE.format(ns=int(self.idle_s * 1e9)), "")
        if tool == "ps":
            pids = {int(l.split(",")[0].rpartition(".")[2]) for l in self.nettop.splitlines()[1:] if l}
            lines = []
            for pid in sorted(pids):
                age = self.ages.get(pid, 86400 + 5)
                lines.append(f"{pid:>6} {age // 86400}-{age % 86400 // 3600:02d}:{age % 3600 // 60:02d}:{age % 60:02d}")
            return subprocess.CompletedProcess(cmd, 0, "\n".join(lines) + "\n", "")
        raise AssertionError(cmd)


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class ParseTests(unittest.TestCase):
    def test_nettop_with_J(self):
        got = nw.parse_nettop(NETTOP_J)
        self.assertEqual(got[1659], ("Creative Cloud", 7087, 21962))      # trailing space trimmed
        self.assertEqual(got[90247], ("com.apple.WebKi", 23330, 4440))    # dots in the name
        self.assertEqual(got[16617][0], "Claude Helper")

    def test_nettop_full_format_finds_columns_from_header(self):
        got = nw.parse_nettop(NETTOP_FULL)
        self.assertEqual(got[1659], ("Creative Cloud", 7087, 21962))
        self.assertEqual(got[1], ("launchd", 0, 0))

    def test_nettop_garbage_is_empty(self):
        self.assertEqual(nw.parse_nettop("nettop: something went wrong\n"), {})

    def test_lsof_full_names_and_only_internet_destinations(self):
        names, remotes = nw.parse_lsof(LSOF)
        self.assertEqual(names[1604], "Adobe Desktop Service")
        self.assertEqual(names[82067], "Brave Browser Helper (Aperitif)")
        # LAN, link-local, loopback and listening sockets are left out; UDP counts; no duplicates.
        self.assertEqual(remotes, [(16617, "93.184.216.34"), (82067, "140.82.112.3")])

    def test_public_ip(self):
        self.assertEqual(nw.public_ip("[2a00:1450:4009:81f::200e]"), "2a00:1450:4009:81f::200e")
        self.assertIsNone(nw.public_ip("10.0.0.2"))
        self.assertIsNone(nw.public_ip("[::1]"))
        self.assertIsNone(nw.public_ip("*"))
        self.assertEqual(nw.public_ip("::ffff:93.184.216.34"), "93.184.216.34")

    def test_etime(self):
        self.assertEqual(nw.parse_etime("03:04"), 184)
        self.assertEqual(nw.parse_etime("02:03:04"), 7384)
        self.assertEqual(nw.parse_etime("1-02:03:04"), 93784)
        self.assertIsNone(nw.parse_etime("x"))
        self.assertEqual(nw.parse_ps_ages("  555 00:30\n 1 12-01:00:00\n"), {555: 30, 1: 12 * 86400 + 3600})

    def test_idle(self):
        self.assertAlmostEqual(nw.parse_idle_seconds(IOREG_IDLE.format(ns=141178166)), 0.141178166)
        self.assertIsNone(nw.parse_idle_seconds("nothing here"))

    def test_app_label(self):
        self.assertEqual(nw.app_label("Brave Browser Helper (Aperitif)"), "Brave Browser")
        self.assertEqual(nw.app_label("Claude Helper"), "Claude")
        self.assertEqual(nw.app_label("Helper"), "Helper")
        self.assertEqual(nw.app_label("com.apple.WebKit.Networking"), "com.apple.WebKit.Networking")

    def test_domain_of(self):
        self.assertEqual(nw.domain_of("lhr25s34-in-f14.1e100.net"), "1e100.net")
        self.assertEqual(nw.domain_of("news.bbc.co.uk."), "bbc.co.uk")
        self.assertEqual(nw.domain_of("apple.com"), "apple.com")


class ReverseLookupTests(unittest.TestCase):
    def test_names_misses_and_slow_answers(self):
        def resolve(ip):
            if ip == "slow":
                time.sleep(1)
            return fake_dns(ip)
        got = nw.reverse_lookup(["93.184.216.34", "1.1.1.1", "slow"], resolve, wait_s=0.2)
        self.assertEqual(got["93.184.216.34"], "edge-12.lhr.example-cdn.net")
        self.assertIsNone(got["1.1.1.1"])
        self.assertNotIn("slow", got)   # tried again next time


class SampleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.mac = FakeMac()
        self.clock = Clock()

    def tearDown(self):
        self.tmp.cleanup()

    def sample(self, force=False):
        return nw.maybe_sample(force=force, run=self.mac.run, resolve=fake_dns,
                               now=self.clock, folder=self.folder)

    def test_first_sample_is_baseline_only(self):
        res = self.sample()
        self.assertTrue(res.taken)
        self.assertEqual(res.new, [])
        self.assertEqual(nw.read_history(self.folder), [])     # nothing to compare with yet
        seen = nw.load_state(self.folder)["seen"]
        self.assertEqual(seen["Claude"], {"example-cdn.net": self.clock.t})
        self.assertIn("github.com", seen["Brave Browser"])

    def test_waits_15_minutes_between_samples(self):
        self.sample()
        self.clock.t += 60
        self.assertFalse(self.sample().taken)
        self.assertTrue(self.sample(force=True).taken)

    def test_traffic_is_the_change_since_last_sample(self):
        self.sample()
        self.clock.t += 15 * 60
        self.mac.nettop = NETTOP_J.replace("Claude Helper.16617,1142546,2851047",
                                           "Claude Helper.16617,1142646,2852047")
        self.mac.nettop += "newapp.555,10,20,\n"          # started since the last sample
        self.mac.ages[555] = 60
        self.mac.nettop += "oldapp.777,5000,9000,\n"      # running for a day, first time listed
        self.sample()
        row = nw.read_history(self.folder)[-1]
        self.assertEqual(row["interval_s"], 900)
        self.assertEqual(row["apps"]["Claude"], [100, 1000])   # full name from lsof, helper → app
        self.assertEqual(row["apps"]["newapp"], [10, 20])
        self.assertNotIn("oldapp", row["apps"])                  # its old total is not new traffic
        self.assertNotIn("Creative Cloud", row["apps"])          # no change, not listed

    def test_app_missing_from_one_sample_is_not_counted_twice(self):
        # The real bug: Grammarly 'sent' 76.4 MB at 10:48, was missing at 11:04,
        # and 'sent' the same 76.4 MB again at 11:19.
        grammarly = "Grammarly Deskt.90243,15000000,76400000,\n"
        self.mac.nettop = NETTOP_J + grammarly
        self.sample()
        self.clock.t += 15 * 60
        self.mac.nettop = NETTOP_J                              # left out of this sample
        self.sample()
        self.clock.t += 15 * 60
        self.mac.nettop = NETTOP_J + "Grammarly Deskt.90243,15000100,76400500,\n"
        self.sample()
        rows = nw.read_history(self.folder)
        self.assertNotIn("Grammarly Deskt", rows[-2]["apps"])
        self.assertEqual(rows[-1]["apps"]["Grammarly Deskt"], [100, 500])

    def test_totals_going_down_are_not_counted_as_traffic(self):
        self.sample()
        self.clock.t += 15 * 60
        self.mac.nettop = NETTOP_J.replace("Claude Helper.16617,1142546,2851047", "Claude Helper.16617,10,20")
        self.sample()
        self.assertNotIn("Claude", nw.read_history(self.folder)[-1]["apps"])

    def test_reused_pid_counts_from_zero(self):
        self.sample()
        self.clock.t += 15 * 60
        self.mac.nettop = NETTOP_J.replace("Claude Helper.16617,1142546,2851047", "Claude Helper.16617,10,20")
        self.mac.ages[16617] = 30                               # a new process got the same pid
        self.sample()
        self.assertEqual(nw.read_history(self.folder)[-1]["apps"]["Claude"], [10, 20])

    def test_only_real_network_interfaces(self):
        self.sample()
        nettop = next(c for c in self.mac.calls if c.endswith("nettop"))
        self.assertTrue(nettop)
        self.assertIn("external", nw.NETTOP)
        self.assertEqual(nw.NETTOP[nw.NETTOP.index("-t") + 1], "external")

    def test_old_data_is_discarded_once(self):
        nw.save_state({"started": 1.0, "last": {"t": self.clock.t - 3600, "procs": {"1": [0, 0]}},
                       "seen": {"App": {"x.com": 2.0}}}, self.folder)
        (self.folder / "net-history.jsonl").write_text('{"ts": "2026-12-10T12:00:00", "apps": {"X": [1, 999]}}\n')
        self.sample()
        state = nw.load_state(self.folder)
        self.assertEqual(state["version"], nw.DATA_VERSION)
        self.assertEqual(state["seen"]["App"], {"x.com": 2.0})  # destinations kept
        self.assertEqual(nw.read_history(self.folder), [])       # wrong traffic gone, counting restarts

    def test_new_destinations_only_after_the_learning_day(self):
        self.sample()
        self.clock.t += 3600
        self.mac.lsof = LSOF + (
            "Claude\\x20Helper 16617 someone 30u IPv4 0x1 0t0 TCP 192.168.1.10:50000->151.101.1.1:443 (ESTABLISHED)\n")
        self.assertEqual(self.sample().new, [])                 # still learning
        self.clock.t += nw.BASELINE_S
        self.mac.lsof += "node 3208 someone 24u IPv4 0x2 0t0 TCP 192.168.1.10:50975->8.8.4.4:443 (ESTABLISHED)\n"
        res = self.sample()
        self.assertEqual(res.new, [("node", "8.8.4.4")])          # no reverse name → the address
        self.assertEqual(nw.read_history(self.folder)[-1]["new"], [["node", "8.8.4.4"]])

    def test_idle_window(self):
        self.sample()
        self.clock.t += 15 * 60
        self.mac.idle_s = 20 * 60          # nobody touched it for the whole window
        self.sample()
        self.assertTrue(nw.read_history(self.folder)[-1]["idle"])
        self.clock.t += 15 * 60
        self.mac.idle_s = 5 * 60           # used part of the window
        self.sample()
        self.assertFalse(nw.read_history(self.folder)[-1]["idle"])
        self.clock.t += 5 * 3600
        self.mac.idle_s = 6 * 3600         # long gap = the Mac slept: no judgement
        self.sample()
        self.assertFalse(nw.read_history(self.folder)[-1]["idle"])

    def test_nettop_failure_is_reported_and_nothing_is_saved(self):
        self.mac.nettop_rc = 1
        res = self.sample()
        self.assertFalse(res.taken)
        self.assertIn("nettop", res.error)
        self.assertEqual(nw.load_state(self.folder), {})

    def test_dns_is_cached(self):
        lookups = []

        def counting(ip):
            lookups.append(ip)
            return fake_dns(ip)
        nw.maybe_sample(run=self.mac.run, resolve=counting, now=self.clock, folder=self.folder)
        self.clock.t += 15 * 60
        nw.maybe_sample(run=self.mac.run, resolve=counting, now=self.clock, folder=self.folder)
        self.assertEqual(sorted(lookups), ["140.82.112.3", "93.184.216.34"])


class ReportTests(unittest.TestCase):
    NOW = 1_800_000_000.0

    def row(self, hours_ago, apps, idle=False):
        return {"ts": nw._iso(self.NOW - hours_ago * 3600), "interval_s": 900, "idle": idle, "apps": apps}

    def test_top_senders_and_idle(self):
        mb = 1024 ** 2
        rows = [
            self.row(30, {"Old": [0, 999 * mb]}),                       # older than 24 h
            self.row(2, {"A": [5, 3 * mb], "B": [1, 1]}),
            self.row(1, {"A": [5, 1 * mb], "C": [0, 2 * mb], "D": [9, 0]}, idle=True),
            self.row(0.5, {"C": [0, mb // 2]}, idle=True),              # under 1 MB: not counted
        ] + [self.row(0.1, {f"X{i}": [0, i]}) for i in range(1, 6)]
        state = {"started": self.NOW - 3 * nw.DAY_S, "last": {"t": self.NOW}}
        rep = nw.build_report(state, rows, self.NOW)
        self.assertEqual([a for a, _, _ in rep.top], ["A", "C", "X5", "X4", "X3"])
        self.assertEqual(rep.top[0], ("A", 4 * mb, 10))
        self.assertEqual(rep.idle, [("C", 2 * mb, 1)])                  # A sent exactly 1 MB: not over
        self.assertIsNone(rep.learning_until)

    def test_new_since_viewed(self):
        started = self.NOW - 3 * nw.DAY_S
        state = {"started": started, "viewed_at": self.NOW - 3600, "seen": {
            "App": {"early.com": started + 60, "old.com": self.NOW - 7200, "fresh.com": self.NOW - 60},
        }}
        rep = nw.build_report(state, [], self.NOW)
        self.assertEqual([(a, d) for a, d, _ in rep.new], [("App", "fresh.com")])
        self.assertEqual(nw.summary_line(rep), "1 new destination (App)")

    def test_learning_and_empty(self):
        rep = nw.build_report({"started": self.NOW - 3600}, [], self.NOW)
        self.assertEqual(rep.learning_until, self.NOW - 3600 + nw.BASELINE_S)
        self.assertEqual(nw.summary_line(rep), "")
        self.assertIsNone(nw.build_report({}, [], self.NOW).watching_since)

    def test_report_to_dict_is_plain_json(self):
        import json
        rep = nw.NetReport(watching_since=1.0, learning_until=None, last_sample=2.0, hours_covered=3.33,
                           new=[("App", "x.com", 5.0)], top=[("App", 10, 20)], idle=[("App", 9, 1)])
        d = json.loads(json.dumps(nw.report_to_dict(rep)))
        self.assertEqual(d["new"], [{"app": "App", "dest": "x.com", "first_seen": 5.0}])
        self.assertEqual(d["top"], [{"app": "App", "sent": 10, "received": 20}])
        self.assertEqual(d["idle"], [{"app": "App", "sent": 9, "windows": 1}])
        self.assertEqual(d["hours_covered"], 3.3)

    def test_look_shows_new_once_then_clears(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            now = nw.BASELINE_S + 100
            # last sample just taken, so look() doesn't run any commands
            nw.save_state({"version": nw.DATA_VERSION, "started": 0, "last": {"t": now, "procs": {}},
                           "seen": {"App": {"x.com": now - 50}}}, folder)
            rep, error = nw.look(now=now, folder=folder)
            self.assertEqual(error, "")
            self.assertEqual([(a, d) for a, d, _ in rep.new], [("App", "x.com")])
            rep, _ = nw.look(now=now + 1, folder=folder)
            self.assertEqual(rep.new, [])

    def test_mark_viewed_clears_new(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            nw.save_state({"started": 0, "seen": {"App": {"x.com": nw.BASELINE_S + 5}}}, folder)
            self.assertEqual(len(nw.new_destinations(nw.load_state(folder))), 1)
            nw.mark_viewed(nw.BASELINE_S + 10, folder)
            self.assertEqual(nw.new_destinations(nw.load_state(folder)), [])


if __name__ == "__main__":
    unittest.main()
