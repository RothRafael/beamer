import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import crossing
import space_push
from crossing import DECAY_PX_PER_SECOND

BOUNDS = (0, 0, 1920, 1080)


class SpacePushTest(unittest.TestCase):
    def test_ticks_at_each_quarter_then_switches_at_the_resistance(self):
        push = space_push.SpacePush(resistance_px=100)
        steps = [push.feed(1919, 30, BOUNDS, 0.0) for _ in range(4)]
        self.assertEqual([step.tick for step in steps[:3]], [True, True, True])
        self.assertEqual([step.switch for step in steps], [None, None, None, "right"])

    def test_left_edge_pushes_with_leftward_motion(self):
        push = space_push.SpacePush(resistance_px=50)
        self.assertIsNone(push.feed(0, 30, BOUNDS, 0.0).switch)
        self.assertEqual(push.pressure, 0.0)
        push.feed(0, -30, BOUNDS, 0.0)
        self.assertEqual(push.feed(0, -30, BOUNDS, 0.0).switch, "left")

    def test_pressure_decays_like_a_crossing_push(self):
        push = space_push.SpacePush(resistance_px=1000)
        push.feed(1919, 200, BOUNDS, 0.0)
        push.feed(1919, 0, BOUNDS, 0.5)
        self.assertAlmostEqual(push.pressure, 200 - DECAY_PX_PER_SECOND * 0.5)

    def test_leaving_the_edge_or_changing_edge_starts_over(self):
        push = space_push.SpacePush(resistance_px=100)
        push.feed(1919, 60, BOUNDS, 0.0)
        push.feed(900, 10, BOUNDS, 0.0)
        self.assertEqual(push.pressure, 0.0)
        push.feed(1919, 60, BOUNDS, 0.0)
        push.feed(0, -10, BOUNDS, 0.0)
        self.assertEqual(push.pressure, 10)

    def test_a_push_carried_through_waits_for_the_space_to_settle(self):
        push = space_push.SpacePush(resistance_px=10)
        self.assertEqual(push.feed(1919, 20, BOUNDS, 0.0).switch, "right")
        self.assertIsNone(push.feed(1919, 20, BOUNDS, 0.1).switch)
        self.assertEqual(push.feed(1919, 20, BOUNDS, space_push.SETTLE_S + 0.01).switch, "right")

    def test_no_resistance_means_no_wall(self):
        push = space_push.SpacePush(resistance_px=0)
        self.assertIsNone(push.feed(1919, 500, BOUNDS, 0.0).switch)


class RapidIntervalTest(unittest.TestCase):
    def test_buzz_quickens_from_the_first_pixel_to_breakthrough(self):
        self.assertEqual(crossing.rapid_interval(0.0), crossing.RAPID_SLOW_S)
        self.assertEqual(crossing.rapid_interval(1.0), crossing.RAPID_FAST_S)
        self.assertGreater(crossing.rapid_interval(0.25), crossing.rapid_interval(0.75))
        self.assertEqual(crossing.rapid_interval(5), crossing.RAPID_FAST_S)

    def test_rapid_is_a_mouse_step_only(self):
        self.assertIn("rapid", crossing.MOUSE_HAPTIC_STEPS)
        self.assertNotIn("rapid", crossing.HAPTIC_STEPS)
        self.assertEqual(crossing.DEFAULT_CROSSING["mouse_haptic_steps"], "rapid")


if __name__ == "__main__":
    unittest.main()
