"""Sleep blockers parsed from real `pmset -g assertions` output."""

import unittest

from localclean.core.machine import parse_assertions

SAMPLE = """2026-11-18 21:27:19 +0000 
Assertion status system-wide:
   BackgroundTask                 0
   ApplePushServiceTask           0
   UserIsActive                   1
   PreventUserIdleDisplaySleep    0
   SoftwareUpdateTask             0
   PreventSystemSleep             0
   PreventSystemSleepSecurityIndicator 0
   ExternalMedia                  1
   PreventUserIdleSystemSleep     1
   NetworkClientActive            0
Listed by owning process:
   pid 700(sharingd): [0x0000129300018bae] 00:07:08 PreventUserIdleSystemSleep named: "Handoff"  
   pid 581(coreaudiod): [0x0000003300018070] 01:25:32 PreventUserIdleSystemSleep named: "com.apple.audio.AudioTap-A28BFF86-8211-4B83-83AB-8B68136EB01D.context.preventuseridlesleep"  
\tCreated for PID: 739. 
\tResources: audio-in 6A46EB81-838D-436A-8413-D593FBCA5276 
   pid 678(Claude): [0x0000107600018b6f] 00:16:09 NoIdleSleepAssertion named: "Electron"  
   pid 380(powerd): [0x0000002f00018009] 01:25:37 PreventUserIdleSystemSleep named: "Powerd - Prevent sleep while display is on"  
   pid 380(powerd): [0x0000002e00088000] 01:25:37 ExternalMedia named: "com.apple.powermanagement.externalmediamounted"  
   pid 437(WindowServer): [0x0000003200098049] 00:00:01 UserIsActive named: "com.apple.iohideventsystem.queue.tickle serviceID:100000fb7 service:AppleUserHIDEventService product:USB Receiver eventType:17"  
\tTimeout will fire in 599 secs Action=TimeoutActionRelease
   pid 442(runningboardd): [0x0000144000018bfd] 00:00:00 PreventUserIdleSystemSleep named: "app<application.com.grammarly.ProjectLlama.249705557.249706554(501)>442-1515-11593:com.apple.CFNetwork.StorageDB"  
\tCreated for PID: 1515. 
Kernel Assertions: 0x124=USB,THNDR,MAGICWAKE
   id=548  level=255 0x20=THNDR mod=18/11/2026, 20:21 description=acio3 owner=AppleThunderboltHALType5
"""


class ParseAssertionsTests(unittest.TestCase):
    def test_real_output(self):
        got = parse_assertions(SAMPLE, name_for_pid=lambda pid: {739: "SomeApp"}.get(pid, ""))
        labels = [b.label for b in got]
        self.assertEqual(labels, [
            "Handoff (sharingd)",
            "Microphone in use by SomeApp",
            "Claude",
            "External drive mounted",
        ])

    def test_zero_valued_system_rows_are_not_counted(self):
        # Only the system-wide table: nothing is actually held.
        table = SAMPLE.split("Listed by owning process:")[0]
        self.assertEqual(parse_assertions(table), [])

    def test_display_on_and_momentary_assertions_are_skipped(self):
        labels = [b.label for b in parse_assertions(SAMPLE)]
        self.assertNotIn("powerd", labels)
        self.assertFalse(any("grammarly" in l.lower() for l in labels))

    def test_external_media_counted_once(self):
        self.assertEqual(sum(b.kind == "ExternalMedia" for b in parse_assertions(SAMPLE)), 1)

    def test_live_captions_is_expected_not_a_problem(self):
        got = parse_assertions(SAMPLE, name_for_pid=lambda pid: {739: "Live Captions"}.get(pid, ""))
        lc = [b for b in got if b.label == "Live Captions on"]
        self.assertEqual(len(lc), 1)
        self.assertTrue(lc[0].expected)
        self.assertFalse(any(b.expected for b in got if b is not lc[0]))

    def test_external_drive_can_be_marked_expected(self):
        got = parse_assertions(SAMPLE, expected=("Live Captions", "External drive"))
        drive = [b for b in got if b.kind == "ExternalMedia"]
        self.assertTrue(drive[0].expected)
        self.assertFalse([b for b in got if b.label == "Claude"][0].expected)

    def test_blank_expected_name_hides_nothing(self):
        """A stray "" in the config must not mark every blocker as expected."""
        got = parse_assertions(SAMPLE, expected=("", "  "))
        self.assertFalse(any(b.expected for b in got))

    def test_drive_is_a_problem_by_default(self):
        drive = [b for b in parse_assertions(SAMPLE) if b.kind == "ExternalMedia"]
        self.assertFalse(drive[0].expected)

    def test_config_reads_sleep_expected(self):
        try:
            import tomllib  # noqa: F401
        except ImportError:
            self.skipTest("needs Python 3.11+ (tomllib)")
        import tempfile
        from pathlib import Path
        from localclean.core.config import load_config
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.toml"
            p.write_text('[sleep]\nexpected = ["Live Captions", "External drive"]\n')
            self.assertEqual(load_config(p).sleep_expected, ["Live Captions", "External drive"])
            self.assertEqual(load_config(Path(d) / "missing.toml").sleep_expected, ["Live Captions"])

    def test_microphone_without_name_lookup(self):
        self.assertIn("Microphone in use", [b.label for b in parse_assertions(SAMPLE)])


if __name__ == "__main__":
    unittest.main()
