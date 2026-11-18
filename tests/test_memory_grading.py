"""Memory pressure grading: current signals outrank leftover swap."""

import unittest

from localclean.core.machine import grade_memory


class GradeMemoryTests(unittest.TestCase):
    def test_leftover_swap_with_normal_kernel_is_normal(self):
        # The case that showed HIGH: 1.6 GB swap, quiet compressor, 77% free.
        self.assertEqual(grade_memory(1.6, 0.58, 1, 77), ("NORMAL", True))

    def test_lots_of_leftover_swap_is_only_moderate(self):
        self.assertEqual(grade_memory(2.5, 0.5, 1, 70), ("MODERATE", True))

    def test_kernel_warn_and_critical_win(self):
        self.assertEqual(grade_memory(0.0, 0.2, 2, 60)[0], "HIGH")
        self.assertEqual(grade_memory(0.0, 0.2, 4, 60)[0], "CRITICAL")

    def test_busy_compressor_counts_even_when_kernel_normal(self):
        self.assertEqual(grade_memory(0.0, 3.2, 1, 40), ("HIGH", False))
        self.assertEqual(grade_memory(0.0, 4.5, 1, 40)[0], "CRITICAL")

    def test_swap_counts_when_compressor_is_also_busy(self):
        self.assertEqual(grade_memory(2.2, 1.8, 1, 40), ("HIGH", False))

    def test_without_kernel_level_old_swap_thresholds_apply(self):
        self.assertEqual(grade_memory(1.6, 0.58, None, 77), ("HIGH", False))
        self.assertEqual(grade_memory(2.1, 0.0, None, 77)[0], "CRITICAL")

    def test_very_low_free_rules_out_normal(self):
        self.assertEqual(grade_memory(0.0, 0.1, 1, 10)[0], "HIGH")

    def test_all_quiet(self):
        self.assertEqual(grade_memory(0.0, 0.3, 1, 80), ("NORMAL", False))


if __name__ == "__main__":
    unittest.main()
