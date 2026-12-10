"""Parsers and findings for `localclean updates` (no network, no macOS needed)."""

import unittest
from datetime import datetime, timedelta, timezone

from localclean.maintenance import updates as u

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)

SU_PENDING = """Software Update Tool

Finding available software
Software Update found the following new or updated software:
* Label: macOS Golden Gate 27.1-26B50
\tTitle: macOS Golden Gate 27.1, Version: 27.1, Size: 1843200KiB, Recommended: YES, Action: restart,
* Label: Command Line Tools for Xcode-27.1
\tTitle: Command Line Tools for Xcode, Version: 27.1, Size: 812000KiB, Recommended: YES,
"""


class ParserTests(unittest.TestCase):
    def test_softwareupdate_list(self):
        items = u.parse_softwareupdate_list(SU_PENDING)
        self.assertEqual(len(items), 2)
        mac, clt = items
        self.assertTrue(mac.is_macos)
        self.assertTrue(mac.recommended)
        self.assertTrue(mac.restart)
        self.assertEqual(mac.version, "27.1")
        self.assertFalse(clt.is_macos)
        self.assertFalse(clt.restart)

    def test_softwareupdate_none(self):
        self.assertEqual(u.parse_softwareupdate_list("No new software available.\n"), [])

    def test_mas_outdated(self):
        items = u.parse_mas_outdated("497799835 Xcode (26.0 -> 27.1)\n1333542190 1Password 7 (7.9 -> 7.10)\n")
        self.assertEqual([(i.name, i.installed, i.latest) for i in items],
                         [("Xcode", "26.0", "27.1"), ("1Password 7", "7.9", "7.10")])

    def test_brew_outdated_json(self):
        blob = ('{"formulae":[{"name":"openssl@3","installed_versions":["3.4.0"],"current_version":"3.4.1"}],'
                '"casks":[{"name":"zoom","installed_versions":"6.2.0","current_version":"6.3.1"}]}')
        items = u.parse_brew_outdated(blob)
        self.assertEqual({(i.name, i.source) for i in items},
                         {("zoom", "brew-cask"), ("openssl@3", "brew-formula")})
        self.assertEqual(u.parse_brew_outdated("not json"), [])

    def test_auto_settings(self):
        got = u.auto_settings_from_prefs({"AutomaticCheckEnabled": True, "CriticalUpdateInstall": 0,
                                          "ConfigDataInstall": "1"})
        self.assertTrue(got["AutomaticCheckEnabled"])
        self.assertFalse(got["CriticalUpdateInstall"])
        self.assertTrue(got["ConfigDataInstall"])
        self.assertIsNone(got["AutomaticallyInstallMacOSUpdates"])

    def test_defaults_output(self):
        txt = '{\n    AutomaticCheckEnabled = 1;\n    CriticalUpdateInstall = 0;\n    LastResultCode = 2;\n}\n'
        got = u.auto_settings_from_prefs(u._parse_defaults_output(txt))
        self.assertTrue(got["AutomaticCheckEnabled"])
        self.assertFalse(got["CriticalUpdateInstall"])

    def test_install_history(self):
        entries = [
            {"displayName": "XProtectPlistConfigData", "date": datetime(2026, 9, 1),
             "packageIdentifiers": ["com.apple.pkg.XProtectPlistConfigData_10_15.16U4321"]},
            {"displayName": "XProtectPayloads", "date": datetime(2026, 10, 5)},
            {"displayName": "macOS Golden Gate 27.0.1", "date": datetime(2026, 10, 20),
             "processName": "softwareupdated"},
            {"displayName": "Some App", "date": datetime(2026, 11, 1)},
        ]
        xp, mac = u.install_history_dates(entries)
        self.assertEqual(xp.date().isoformat(), "2026-10-05")
        self.assertEqual(mac.date().isoformat(), "2026-10-20")


class FindingsTests(unittest.TestCase):
    def _report(self, **kw):
        base = dict(checked_at=NOW.isoformat(), apple_silicon=True, online_checked=True,
                    auto_settings={k: True for k, _, _ in u.AUTO_SETTINGS},
                    xprotect_last_change=(NOW - timedelta(days=5)).isoformat())
        base.update(kw)
        return u.UpdatesReport(**base)

    def test_clean_report_has_no_findings(self):
        self.assertEqual(self._report().findings(now=NOW), [])

    def test_recommended_macos_update_is_urgent_and_mentions_firmware(self):
        r = self._report(pending=u.parse_softwareupdate_list(SU_PENDING))
        f = r.findings(now=NOW)
        mac = [x for x in f if x.area == "macOS"]
        self.assertEqual(mac[0].severity, "bad")
        self.assertIn("firmware", mac[0].text)
        self.assertTrue(any(x.area == "Apple software" for x in f))

    def test_security_switches_off_are_bad(self):
        auto = {k: True for k, _, _ in u.AUTO_SETTINGS}
        auto["ConfigDataInstall"] = False
        auto["AutomaticallyInstallMacOSUpdates"] = False
        f = self._report(auto_settings=auto).findings(now=NOW)
        sev = {x.text: x.severity for x in f}
        self.assertEqual(sev["Switched off: Install XProtect / malware definition updates"], "bad")
        self.assertEqual(sev["Switched off: Install macOS updates automatically"], "info")

    def test_stale_xprotect(self):
        f = self._report(xprotect_last_change=(NOW - timedelta(days=90)).isoformat()).findings(now=NOW)
        self.assertTrue(any(x.area == "XProtect" and "90 days" in x.text for x in f))

    def test_apps_and_blocked_updaters(self):
        r = self._report(
            outdated=[u.OutdatedApp("zoom", "6.2.0", "6.3.1", "brew-cask")],
            blocked_updaters=["Citrix Workspace (com.citrix.ctxworkspaceupdater.plist)"],
            bad_signatures=[{"name": "Thinned", "path": "/Applications/Thinned.app",
                             "error": "a sealed resource is missing or invalid"}],
        )
        f = r.findings(now=NOW)
        self.assertIn("brew upgrade --cask zoom", [x.action for x in f])
        self.assertTrue(any("Citrix" in x.text for x in f))
        self.assertTrue(any(x.area == "Signatures" and x.severity == "bad" for x in f))

    def test_offline_report_does_not_claim_up_to_date_macos(self):
        r = self._report(online_checked=False, online_error="timed out after 180s")
        f = r.findings(now=NOW)
        self.assertEqual([x.severity for x in f if x.area == "macOS"], ["info"])


class StaleAppsTests(unittest.TestCase):
    def _app(self, root, rel, version, bundle_id, age_days):
        import os, plistlib
        from pathlib import Path
        app = Path(root) / rel
        (app / "Contents").mkdir(parents=True)
        info = app / "Contents" / "Info.plist"
        info.write_bytes(plistlib.dumps({"CFBundleShortVersionString": version,
                                         "CFBundleIdentifier": bundle_id}))
        t = (NOW - timedelta(days=age_days)).timestamp()
        os.utime(info, (t, t))
        return app

    def test_folder_counts_once_and_old_copy_flagged(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as root:
            apps = [
                self._app(root, "Maxon Cinema 4D 2024/Cinema 4D.app", "2024.5", "net.maxon.c4d", 853),
                self._app(root, "Maxon Cinema 4D 2024/c4dpy.app", "2024.5", "net.maxon.c4dpy", 853),
                self._app(root, "Maxon Cinema 4D 2024/Commandline.app", "2024.5", "net.maxon.cl", 853),
                self._app(root, "Maxon Cinema 4D 2025/Cinema 4D.app", "2025.3", "net.maxon.c4d", 20),
                self._app(root, "Proton Mail Uninstaller.app", "", "ch.proton.uninst", 670),
                self._app(root, "Old Tool.app", "1.0", "com.example.old", 900),
                self._app(root, "Safari.app", "26.0", "com.apple.Safari", 900),
            ]
            rows = u.stale_apps(apps, now=NOW, root=Path(root))
        names = {r["name"]: r for r in rows}
        self.assertEqual(set(names), {"Maxon Cinema 4D 2024", "Old Tool"})
        self.assertEqual(names["Maxon Cinema 4D 2024"]["superseded_by"], "Maxon Cinema 4D 2025")
        self.assertEqual(names["Maxon Cinema 4D 2024"]["version"], "2024.5")
        self.assertNotIn("superseded_by", names["Old Tool"])

    def test_superseded_copy_is_a_warning(self):
        r = u.UpdatesReport(stale_apps=[{"name": "Maxon Cinema 4D 2024", "version": "2024.5", "age_days": 853,
                                         "superseded_by": "Maxon Cinema 4D 2025"}])
        f = [x for x in r.findings(now=NOW) if x.area == "Apps"]
        self.assertEqual(f[0].severity, "warn")
        self.assertIn("won't get updates", f[0].text)


class SignatureTests(unittest.TestCase):
    # The exact messages from a real macOS 27 run.
    REAL = {
        "Authenticator": ("resource envelope is obsolete (custom omit rules)", "strict_only"),
        "Bionic": ("a sealed resource is missing or invalid", "modified"),
        "Brave Browser": ("In subcomponent: /Contents/Frameworks/Brave Browser Framework.framework/"
                          "Versions/Current/Helpers/app_mode_loader", "strict_only"),
        "uninstall": ("code object is not signed at all", "unsigned"),
        "zoom.us": ("resource fork, Finder information, or similar detritus not allowed", "strict_only"),
    }

    def test_classify_real_messages(self):
        for name, (err, kind) in self.REAL.items():
            with self.subTest(name=name):
                self.assertEqual(u.classify_signature_error(err), kind)

    def test_only_modified_apps_are_red(self):
        bad = [{"name": n, "path": f"/Applications/{n}.app", "error": e} for n, (e, _) in self.REAL.items()]
        f = [x for x in u.UpdatesReport(bad_signatures=bad).findings(now=NOW) if x.area == "Signatures"]
        sev = {x.text.split(":")[0]: x.severity for x in f}
        self.assertEqual(sev, {"Authenticator": "info", "Bionic": "bad", "Brave Browser": "info",
                               "uninstall": "warn", "zoom.us": "info"})

    def test_vendor_uninstaller_in_folder_is_a_note(self):
        b = {"name": "uninstall", "path": "/Applications/Maxon Cinema 4D 2026/uninstall.app",
             "error": "code object is not signed at all"}
        self.assertEqual(u.signature_kind(b), "vendor_uninstaller")
        f = [x for x in u.UpdatesReport(bad_signatures=[b]).findings(now=NOW) if x.area == "Signatures"]
        self.assertEqual(f[0].severity, "info")
        top = {"name": "Uninstall Foo", "path": "/Applications/Uninstall Foo.app",
               "error": "code object is not signed at all"}
        self.assertEqual(u.signature_kind(top), "unsigned")

    def test_recheck_clears_fixed_app(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            app = Path(d) / "Bionic.app"
            app.mkdir()
            cache = Path(d) / "updates-last.json"
            r = u.UpdatesReport(checked_at=NOW.isoformat(), online_checked=True, signatures_checked=True,
                                bad_signatures=[{"name": "Bionic", "path": str(app),
                                                 "error": "a sealed resource is missing or invalid"}],
                                pending=[u.PendingUpdate("macOS 27.3")],
                                outdated=[u.OutdatedApp("zoom", "1", "2", "brew-cask")])
            with patch.object(u, "cache_path", return_value=cache):
                u.save_cache(r)
                with patch.object(u, "verify_app_signature", return_value=None):
                    out = u.recheck_signature(str(app))
        self.assertEqual(out["bad_signatures"], [])
        self.assertEqual(out["pending"][0]["label"], "macOS 27.3")
        self.assertFalse(any(f["area"] == "Signatures" for f in out["findings"]))


class HealthRowTests(unittest.TestCase):
    def test_not_checked_yet(self):
        self.assertEqual(u.health_row(None, {}, now=NOW)[0], "unknown")

    def test_live_security_switch_off_wins(self):
        status, _, _, penalty = u.health_row(None, {"CriticalUpdateInstall": False}, now=NOW)
        self.assertEqual((status, penalty), ("bad", 10))

    def test_cached_findings(self):
        cache = {"checked_at": (NOW - timedelta(days=2)).isoformat(),
                 "online_checked": True, "findings": [{"severity": "warn"}, {"severity": "info"}]}
        status, details, _, penalty = u.health_row(cache, {}, now=NOW)
        self.assertEqual((status, penalty), ("warn", 4))
        self.assertIn("2d ago", details)

    def test_old_clean_check_nudges_recheck(self):
        cache = {"checked_at": (NOW - timedelta(days=10)).isoformat(), "online_checked": True, "findings": []}
        self.assertEqual(u.health_row(cache, {}, now=NOW)[0], "warn")

    def test_failed_or_offline_check_is_not_up_to_date(self):
        cache = {"checked_at": NOW.isoformat(), "online_checked": False, "findings": []}
        self.assertEqual(u.health_row(cache, {}, now=NOW)[0], "unknown")

    def test_recent_clean_check_is_ok(self):
        cache = {"checked_at": NOW.isoformat(), "online_checked": True, "findings": []}
        self.assertEqual(u.health_row(cache, {}, now=NOW)[0], "ok")


if __name__ == "__main__":
    unittest.main()


class UpdatePageTests(unittest.TestCase):
    def test_known_products_get_developer_page(self):
        self.assertEqual(u.update_page_url("Python 3.14"), "https://www.python.org/downloads/macos/")
        self.assertEqual(u.update_page_url("Maxon Cinema 4D 2026"), "https://www.maxon.net/en/downloads")

    def test_unknown_products_get_a_search_with_name_only(self):
        url = u.update_page_url("Some App 2.1")
        self.assertTrue(url.startswith("https://duckduckgo.com/?q="))
        self.assertIn("some+app+mac+download", url)
        self.assertNotIn("2.1", url)

