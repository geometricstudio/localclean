"""Background Items parsing (per-UID, disallowed = switched off) and agent recommendations."""

import subprocess
import unittest
from unittest.mock import patch

from localclean.maintenance.agents import bootout_user_agent, recommend_agent
from localclean.maintenance.btm import BtmReport, parse_dumpbtm

# Shape of real macOS 27 `sfltool dumpbtm` output, with made-up apps.
SAMPLE = """
========================
 Records for UID -2 : FFFFEEEE-DDDD-CCCC-BBBB-AAAAFFFFFFFE
========================

 Items:

 #1:
                 Name: Example VPN
       Developer Name: Example VPN
                 Type: developer (0x20)
          Disposition: [disabled, allowed, not notified] (0x2)
           Identifier: Example VPN
 #2:
                 Name: Example VPN
       Developer Name: Example Inc.
                 Type: legacy daemon (0x10010)
          Disposition: [enabled, disallowed, notified] (0xb)
           Identifier: 16.com.example.vpn.updater
                  URL: /Library/LaunchDaemons/com.example.vpn.updater.plist
    Parent Identifier: Example VPN
 #3:
                 Name: Example VPN
                 Type: app (0x2)
          Disposition: [disabled, allowed, not notified] (0x2)
           Identifier: 2.com.example.vpn
                  URL: /Applications/Example VPN.app

========================
 Records for UID 0 : FFFFEEEE-DDDD-CCCC-BBBB-AAAA00000000
========================

 Items:

 #1:
                 Name: Example VPN
                 Type: app (0x2)
          Disposition: [disabled, allowed, not notified] (0x2)
           Identifier: 2.com.example.vpn
                  URL: /Applications/Example VPN.app

========================
 Records for UID 501 : 11111111-2222-3333-4444-555555555555
========================

 Items:

 #1:
                 Name: Example VPN
       Developer Name: Example Inc.
                 Type: legacy agent (0x10008)
          Disposition: [enabled, disallowed, not notified] (0xb)
           Identifier: 8.com.example.vpn.helper
                  URL: /Library/LaunchAgents/com.example.vpn.helper.plist
    Parent Identifier: Example VPN
 #2:
                 Name: Example VPN
       Developer Name: Example Inc.
                 Type: legacy agent (0x10008)
          Disposition: [enabled, allowed, notified] (0xb)
           Identifier: 8.com.example.vpn.broker
                  URL: /Library/LaunchAgents/com.example.vpn.broker.plist
    Parent Identifier: Example VPN
 #3:
                 Name: Example VPN
                 Type: app (0x2)
          Disposition: [disabled, allowed, not notified] (0x2)
           Identifier: 2.com.example.vpn
                  URL: /Applications/Example VPN.app
 #4:
                 Name: Old Tool Agent
       Developer Name: Old Tool
                 Type: legacy agent (0x10008)
          Disposition: [enabled, allowed, notified] (0xb)
           Identifier: 8.com.oldtool.agent
                  URL: /Library/LaunchAgents/com.oldtool.agent.plist

========================
 Records for UID 502 : 66666666-7777-8888-9999-000000000000
========================

 Items:

 #1:
                 Name: Other User Thing
                 Type: legacy agent (0x10008)
          Disposition: [enabled, allowed, notified] (0xb)
           Identifier: 8.com.other.thing
                  URL: /Users/502/Library/LaunchAgents/com.other.thing.plist
"""


def _report():
    return BtmReport(items=parse_dumpbtm(SAMPLE), current_uid="501")


class BtmParsingTests(unittest.TestCase):
    def test_uid_assigned_and_developer_parents_skipped(self):
        items = parse_dumpbtm(SAMPLE)
        self.assertEqual({i.uid for i in items}, {"-2", "0", "501", "502"})
        self.assertFalse(any(i.item_type.startswith("developer") for i in items))

    def test_relevant_drops_other_users_and_repeats(self):
        rel = _report().relevant
        ids = [i.identifier for i in rel]
        self.assertNotIn("8.com.other.thing", ids)
        # App record appears under -2, 0 and 501: counted once, user's record wins.
        self.assertEqual(ids.count("2.com.example.vpn"), 1)
        app = next(i for i in rel if i.identifier == "2.com.example.vpn")
        self.assertEqual(app.uid, "501")

    def test_disallowed_is_switched_off_not_running(self):
        r = _report()
        running = {i.identifier for i in r.enabled}
        blocked = {i.identifier for i in r.blocked}
        self.assertEqual(running, {"8.com.example.vpn.broker", "8.com.oldtool.agent"})
        self.assertEqual(blocked, {"16.com.example.vpn.updater", "8.com.example.vpn.helper"})

    def test_blocked_updater_flagged(self):
        names = [i.identifier for i in _report().blocked_updaters]
        self.assertEqual(names, ["16.com.example.vpn.updater"])

    def test_helpers_grouped_by_app(self):
        groups = _report().groups()
        self.assertEqual(len(groups["Example VPN"]), 3)
        self.assertEqual(len(groups["Old Tool"]), 1)

    def test_group_name_maps_parent_identifier_to_app_name(self):
        r = BtmReport(items=parse_dumpbtm(
            "\n #1:\n Name: Zoom\n Type: app (0x2)\n"
            " Disposition: [disabled, allowed, not notified] (0x2)\n"
            " Identifier: 2.us.zoom.xos\n"
            "\n #2:\n Name: Zoom\n Type: legacy agent (0x8)\n"
            " Disposition: [enabled, allowed, notified] (0xb)\n"
            " Identifier: 8.us.zoom.updater\n Parent Identifier: 2.us.zoom.xos\n"
        ), current_uid="501")
        self.assertEqual(list(r.groups()), ["Zoom"])

    def test_leftover_hints_skip_updaters(self):
        r = BtmReport(items=parse_dumpbtm(
            "\n #1:\n Name: Acrobat Update Helper\n Type: legacy agent (0x8)\n"
            " Disposition: [enabled, allowed, notified] (0xb)\n"
            " Identifier: 8.com.adobe.ARMDCHelper.abc\n"
            "\n #2:\n Name: agcinvokerutility\n Type: legacy agent (0x8)\n"
            " Disposition: [enabled, allowed, notified] (0xb)\n"
            " Identifier: 8.com.adobe.GC.Invoker-1.0\n"
        ), current_uid="501")
        self.assertEqual([i.name for i in r.leftover_hints], ["agcinvokerutility"])

    def test_orphans_use_absolute_paths_only(self):
        gone = {"/Library/LaunchAgents/com.oldtool.agent.plist"}
        orphans = _report().orphans(exists=lambda p: p not in gone)
        self.assertEqual([i.identifier for i in orphans], ["8.com.oldtool.agent"])

    def test_disposition_tokens_not_substrings(self):
        items = parse_dumpbtm(
            "\n #1:\n Name: X\n Type: legacy agent (0x8)\n"
            " Disposition: [enabled, disallowed, notified] (0xb)\n"
        )
        self.assertTrue(items[0].enabled)
        self.assertFalse(items[0].allowed)
        self.assertFalse(items[0].active)


class RealPathTests(unittest.TestCase):
    def test_uid_home_is_mapped(self):
        import os, pwd
        from localclean.maintenance.btm import real_path
        uid = os.getuid()
        home = pwd.getpwuid(uid).pw_dir
        self.assertEqual(real_path(f"/Users/{uid}/Library/LaunchAgents/x.plist"),
                         f"{home}/Library/LaunchAgents/x.plist")
        self.assertEqual(real_path("/Library/LaunchAgents/x.plist"), "/Library/LaunchAgents/x.plist")
        self.assertEqual(real_path("/Users/999999/x"), "/Users/999999/x")  # unknown uid untouched

    def _report(self, url, exe):
        import os
        text = ("\n #1:\n Name: H\n Type: legacy agent (0x8)\n"
                " Disposition: [enabled, allowed, notified] (0xb)\n"
                f" Identifier: 8.h\n URL: {url}\n Executable Path: {exe}\n")
        return BtmReport(items=parse_dumpbtm(text), current_uid=str(os.getuid()))

    def test_home_plist_is_not_reported_missing(self):
        import os, pwd
        uid = os.getuid()
        real = pwd.getpwuid(uid).pw_dir + "/Library/LaunchAgents/com.grammarly.Shepherd.plist"
        r = self._report(f"/Users/{uid}/Library/LaunchAgents/com.grammarly.Shepherd.plist", "/bin/zsh")
        self.assertEqual(r.orphans(exists=lambda p: p in (real, "/bin/zsh")), [])

    def test_dead_helper_when_program_gone(self):
        r = self._report("/Library/LaunchAgents/com.citrix.PluginBroker.plist",
                         "/Applications/Citrix Workspace.app/Contents/MacOS/Citrix Plugin Broker")
        exists = lambda p: p == "/Library/LaunchAgents/com.citrix.PluginBroker.plist"
        self.assertEqual([i.name for i in r.dead_helpers(exists=exists)], ["H"])
        self.assertEqual(r.orphans(exists=exists), [])

    def test_not_dead_when_program_exists(self):
        r = self._report("/Library/LaunchAgents/com.citrix.devicetrust.plist",
                         "/Library/Application Support/deviceTRUST/Bin/deviceTRUST Location")
        self.assertEqual(r.dead_helpers(exists=lambda p: True), [])


class RecommendAgentTests(unittest.TestCase):
    def test_updaters_are_kept(self):
        for label in (
            "com.microsoft.update.agent",
            "us.zoom.updater",
            "com.google.keystone.agent.sparkle",
            "org.example.Sparkle.Autoupdate",
        ):
            with self.subTest(label=label):
                self.assertEqual(recommend_agent(label)[0], "keep")

    def test_leftovers_still_removed(self):
        for label in (
            "com.macpaw.CleanMyMac4.Updater",
            "com.adobe.GC.Invoker-1.0",
            "com.grammarly.ProjectLlama.Uninstaller",
        ):
            with self.subTest(label=label):
                self.assertEqual(recommend_agent(label)[0], "remove")

    def test_bootout_targets_user_domain(self):
        calls = []

        def run(cmd, *a, **k):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with patch("localclean.maintenance.agents.subprocess.run", side_effect=run), \
                patch("localclean.maintenance.agents.os.getuid", return_value=501):
            self.assertTrue(bootout_user_agent("com.example.agent"))
        self.assertEqual(calls, [["launchctl", "bootout", "gui/501/com.example.agent"]])


if __name__ == "__main__":
    unittest.main()
