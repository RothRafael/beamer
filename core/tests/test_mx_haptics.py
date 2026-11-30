"""core.mx_haptics against a fake hidapi: finding the mouse, the bytes it is sent, and silence on failure."""

from __future__ import annotations

import unittest
from unittest import mock

from core import mx_haptics


class FakeMouse:
    """One HID++ collection. `slots` maps a device index to the haptic feature index there."""

    def __init__(self, slots, mask=0, fail_writes=False):
        self.slots = slots
        self.mask = mask
        self.fail_writes = fail_writes
        self.written = []
        self.replies = []
        self.closed = False

    def open_path(self, path):
        pass

    def write(self, data):
        data = bytes(data)
        if self.fail_writes:
            raise OSError("gone")
        self.written.append(data)
        index, feature, function = data[1], data[2], data[3]
        if feature == mx_haptics.ROOT_FEATURE_INDEX:
            haptic = self.slots.get(index)
            if haptic is None:
                self.replies.append(bytes([0x11, index, 0xFF, 0x00, function, 0x05]) + bytes(14))
            elif int.from_bytes(data[4:6], "big") == mx_haptics.HAPTIC_FEATURE:
                self.replies.append(bytes([0x11, index, 0x00, function, haptic]) + bytes(15))
        elif feature == self.slots.get(index) and function >> 4 == mx_haptics.FN_CAPABILITIES:
            self.replies.append(bytes([0x11, index, feature, function, 0, 0, 0, 0])
                                + self.mask.to_bytes(4, "big") + bytes(8))
        return len(data)

    def read(self, size, timeout_ms=0):
        return list(self.replies.pop(0)) if self.replies else []

    def close(self):
        self.closed = True


class FakeHid:
    def __init__(self, *mice, usage_page=0xFF00):
        self.mice = list(mice)
        self.usage_page = usage_page
        self.enumerations = 0
        self._next = iter(self.mice)

    def enumerate(self, vid, pid):
        self.enumerations += 1
        self._next = iter(self.mice)
        return [{"path": f"path{i}".encode(), "usage_page": self.usage_page, "product_string": "MX Master 4"}
                for i in range(len(self.mice))]

    def device(self):
        return next(self._next)


class RequestTest(unittest.TestCase):
    def test_play_is_a_long_report_with_function_four_and_the_waveform(self):
        sent = mx_haptics.request(0xFF, 0x0B, mx_haptics.FN_PLAY, [0x04])
        self.assertEqual(len(sent), 20)
        self.assertEqual(sent[:5], bytes([0x11, 0xFF, 0x0B, 0x4B, 0x04]))
        self.assertEqual(sent[5:], bytes(15))


class QuarterTicksTest(unittest.TestCase):
    def test_one_tick_per_quarter_then_a_thud(self):
        ticks = mx_haptics.QuarterTicks()
        felt = []
        for pressure in (0.1, 0.26, 0.3, 0.55, 0.8, 0.9):
            felt += ticks.step(pressure, False)
        felt += ticks.step(1.0, True)
        self.assertEqual(felt, ["tick", "tick", "tick", "thud"])

    def test_a_jump_past_two_quarters_ticks_twice_and_easing_off_is_silent(self):
        ticks = mx_haptics.QuarterTicks()
        self.assertEqual(ticks.step(0.6, False), ["tick", "tick"])
        self.assertEqual(ticks.step(0.1, False), [])
        self.assertEqual(ticks.step(0.3, False), ["tick"])


class ChooseWaveformTest(unittest.TestCase):
    def test_first_choice_when_the_mouse_does_not_say(self):
        self.assertEqual(mx_haptics.choose_waveform("tick", "medium", 0), mx_haptics.WAVEFORMS["subtle_collision"])
        self.assertEqual(mx_haptics.choose_waveform("thud", "medium", 0), mx_haptics.WAVEFORMS["sharp_collision"])

    def test_skips_waveforms_the_mouse_lacks(self):
        mask = 1 << mx_haptics.WAVEFORMS["damp_collision"]
        self.assertEqual(mx_haptics.choose_waveform("tick", "medium", mask), mx_haptics.WAVEFORMS["damp_collision"])

    def test_unknown_feel_is_medium(self):
        self.assertEqual(mx_haptics.choose_waveform("tick", "?", 0), mx_haptics.WAVEFORMS["subtle_collision"])


class MouseHapticsTest(unittest.TestCase):
    def test_finds_a_bluetooth_mouse_and_plays_a_tick(self):
        mouse = FakeMouse({0xFF: 0x0B})
        haptics = mx_haptics.MouseHaptics(hid_module=FakeHid(mouse), start=False)
        haptics.handle("tick", "medium")
        self.assertEqual(mouse.written[-1][:5], bytes([0x11, 0xFF, 0x0B, 0x4B, 0x04]))

    def test_finds_a_mouse_behind_a_receiver_slot(self):
        mouse = FakeMouse({2: 0x0E}, mask=1 << 0x0C | 1 << 0x02)
        haptics = mx_haptics.MouseHaptics(hid_module=FakeHid(mouse), start=False)
        haptics.handle("thud", "firm")
        self.assertEqual(mouse.written[-1][:5], bytes([0x11, 0x02, 0x0E, 0x4B, 0x0C]))

    def test_a_device_without_the_feature_is_closed_and_left_alone(self):
        keyboard = FakeMouse({})
        hid = FakeHid(keyboard)
        haptics = mx_haptics.MouseHaptics(hid_module=hid, start=False)
        haptics.handle("tick", "medium")
        self.assertTrue(keyboard.closed)
        self.assertFalse([sent for sent in keyboard.written if sent[3] >> 4 == mx_haptics.FN_PLAY and sent[2]])

    def test_other_usage_pages_are_never_opened(self):
        hid = FakeHid(FakeMouse({0xFF: 0x0B}), usage_page=0x0001)
        with mock.patch.object(hid, "device", side_effect=AssertionError("opened")):
            mx_haptics.MouseHaptics(hid_module=hid, start=False).handle("tick", "medium")

    def test_a_mouse_that_stops_answering_is_dropped_and_not_searched_for_at_once(self):
        mouse = FakeMouse({0xFF: 0x0B})
        hid = FakeHid(mouse)
        haptics = mx_haptics.MouseHaptics(hid_module=hid, start=False)
        haptics.handle("tick", "medium")
        mouse.fail_writes = True
        haptics.handle("tick", "medium")
        self.assertTrue(mouse.closed)
        haptics.handle("tick", "medium")
        self.assertEqual(hid.enumerations, 1)

    def test_no_hidapi_is_silence(self):
        haptics = mx_haptics.MouseHaptics(start=False)
        with mock.patch.dict("sys.modules", {"hid": None}):
            haptics.handle("tick", "medium")
            haptics.tick()
        self.assertTrue(haptics._unavailable)

    def test_calls_never_block_when_the_worker_is_behind(self):
        haptics = mx_haptics.MouseHaptics(hid_module=FakeHid(), start=False)
        for _ in range(50):
            haptics.tick()
        self.assertEqual(haptics._requests.qsize(), 4)

    def test_macos_refuses_to_open_when_hidapi_would_seize_the_mouse(self):
        haptics = mx_haptics.MouseHaptics(start=False)
        with mock.patch.object(mx_haptics.sys, "platform", "darwin"), \
                mock.patch.dict("sys.modules", {"hid": mock.Mock(__file__="/nowhere/hid.so")}):
            self.assertIsNone(haptics._load())
        self.assertTrue(haptics._unavailable)


if __name__ == "__main__":
    unittest.main()
