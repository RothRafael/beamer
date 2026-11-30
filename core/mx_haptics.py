"""Haptic feedback on Logitech mice with a haptic motor, such as the MX Master 4, shared by both apps.

The mouse speaks HID++ 2.0. Feature 0x19B0 is its haptic motor, and function 4 of that feature
plays one of the motor's built-in waveforms. Beamer finds the mouse through hidapi, either
connected directly over Bluetooth (device index 0xFF) or behind a Bolt or Unifying receiver
(slots 1 to 6). Each tick of the push plays a short, soft waveform, and the breakthrough plays a
firmer one, the way a Mac's Force Touch trackpad ticks.

Nothing here may slow down or break crossing:
- every read and write happens on one worker thread, and a request that arrives while the
  worker is busy is dropped rather than queued behind it;
- a missing hidapi, a missing mouse or a mouse that stops answering is silence, and the search
  for the mouse runs again at most every RESCAN_S seconds;
- on macOS, hidapi seizes a device it opens unless told not to, and a seized mouse stops moving
  the pointer. The mouse is only opened once hidapi has confirmed it will share it.
"""

from __future__ import annotations

import ctypes
import logging
import queue
import sys
import threading
import time

LOGITECH_VID = 0x046D
# The vendor collection HID++ travels on: 0xFF00 over USB receivers, 0xFF43 over Bluetooth LE.
HIDPP_USAGE_PAGES = (0xFF00, 0xFF43)
LONG_REPORT = 0x11
LONG_LENGTH = 20
DIRECT = 0xFF
RECEIVER_SLOTS = tuple(range(1, 7))
ROOT_FEATURE_INDEX = 0x00
HAPTIC_FEATURE = 0x19B0
FN_GET_FEATURE = 0
FN_CAPABILITIES = 0
FN_PLAY = 4
# The low nibble of the function byte names the caller, so its replies can be told from another
# program's (Logi Options+, Solaar). Any non-zero value works; 0xB is Beamer's.
SOFTWARE_ID = 0x0B
# HID++ 2.0 error reports carry 0xFF where the feature index would be.
ERROR_FEATURE_INDEX = 0xFF
# HID++ 1.0 error reports, which a receiver sends for an empty slot.
HIDPP10_ERROR = 0x8F

REPLY_TIMEOUT_S = 0.25
RESCAN_S = 10.0

# The motor's built-in waveforms, as Solaar names them.
WAVEFORMS = {
    "sharp_state_change": 0x00,
    "damp_state_change": 0x01,
    "sharp_collision": 0x02,
    "damp_collision": 0x03,
    "subtle_collision": 0x04,
    "happy_alert": 0x05,
    "angry_alert": 0x06,
    "completed": 0x07,
    "square": 0x08,
    "wave": 0x09,
    "firework": 0x0A,
    "mad": 0x0B,
    "knock": 0x0C,
    "jingle": 0x0D,
    "ringing": 0x0E,
    "whisper_collision": 0x1B,
}

# For each feel (crossing.HAPTIC_FEELS on the Mac), the waveforms for a tick and for the
# breakthrough, best first. The first one the mouse says it has is played.
FEELS = {
    "light": {"tick": ("whisper_collision", "subtle_collision", "damp_collision"),
              "thud": ("damp_collision", "sharp_collision", "subtle_collision")},
    "medium": {"tick": ("subtle_collision", "whisper_collision", "damp_collision"),
               "thud": ("sharp_collision", "knock", "damp_collision")},
    "firm": {"tick": ("damp_collision", "sharp_collision", "subtle_collision"),
             "thud": ("knock", "sharp_collision", "damp_collision")},
}

_log = logging.getLogger(__name__)


def choose_waveform(kind, feel, mask):
    """The waveform id to play for `kind` ("tick" or "thud") at `feel`, given the mouse's
    capability bitmask. A mask of 0 means the mouse did not say, so the first choice is used."""
    names = FEELS.get(feel, FEELS["medium"])[kind]
    if mask:
        for name in names:
            if mask & (1 << WAVEFORMS[name]):
                return WAVEFORMS[name]
    return WAVEFORMS[names[0]]


def request(device_index, feature_index, function, params=b""):
    """A long HID++ 2.0 request, report id first, padded to LONG_LENGTH bytes."""
    body = bytes([LONG_REPORT, device_index, feature_index, ((function & 0x0F) << 4) | SOFTWARE_ID])
    body += bytes(params)[:LONG_LENGTH - len(body)]
    return body + bytes(LONG_LENGTH - len(body))


class QuarterTicks:
    """Turns the pressure of a push (0 to 1) into the ticks to feel: "tick" each time it passes a
    quarter, half or three quarters, "thud" when it goes through, nothing while it holds or eases.
    For an app whose crossing code reports pressure but not ticks."""

    def __init__(self):
        self.quarter = 0

    def step(self, pressure, crossed):
        if crossed:
            self.quarter = 0
            return ["thud"]
        quarter = min(3, max(0, int(4 * pressure + 1e-9)))
        fired = ["tick"] * max(0, quarter - self.quarter)
        self.quarter = quarter
        return fired


def _allow_shared_open(hid):
    """On macOS, tell the hidapi inside `hid` to share devices instead of seizing them. True when
    it is safe to open the mouse. Elsewhere hidapi always shares."""
    if sys.platform != "darwin":
        return True
    try:
        lib = ctypes.CDLL(hid.__file__)
        lib.hid_darwin_set_open_exclusive.argtypes = [ctypes.c_int]
        lib.hid_darwin_set_open_exclusive.restype = None
        lib.hid_darwin_get_open_exclusive.restype = ctypes.c_int
        lib.hid_darwin_set_open_exclusive(0)
        return lib.hid_darwin_get_open_exclusive() == 0
    except (OSError, AttributeError, TypeError):
        return False


class _Link:
    """One open HID++ collection and the device index the haptic mouse answers on."""

    def __init__(self, handle, device_index, feature_index, mask):
        self.handle = handle
        self.device_index = device_index
        self.feature_index = feature_index
        self.mask = mask

    def play(self, waveform):
        written = self.handle.write(list(request(self.device_index, self.feature_index, FN_PLAY, [waveform])))
        if written is not None and written < 0:
            raise OSError("write failed")
        _drain(self.handle)

    def close(self):
        try:
            self.handle.close()
        except Exception:
            pass


def _drain(handle):
    """Reads and drops whatever replies are waiting, so they never pile up."""
    for _ in range(16):
        try:
            if not handle.read(64, 0):
                return
        except Exception:
            return


def _ask(handle, device_index, feature_index, function, params=b""):
    """Sends one request and returns the reply's parameters, or None for an error or no answer."""
    sent = request(device_index, feature_index, function, params)
    written = handle.write(list(sent))
    if written is not None and written < 0:
        return None
    deadline = time.monotonic() + REPLY_TIMEOUT_S
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        reply = bytes(handle.read(64, max(1, int(left * 1000))) or b"")
        if len(reply) < 4 or reply[1] != device_index:
            continue
        if reply[0] == 0x10 and reply[2] == HIDPP10_ERROR:
            return None
        if reply[2] == ERROR_FEATURE_INDEX and reply[3] == feature_index and reply[4:5] == sent[3:4]:
            return None
        if reply[2] == feature_index and reply[3] == sent[3]:
            return reply[4:]


def _haptic_feature_on(handle, device_index):
    """The index of 0x19B0 on the device at `device_index`, or None."""
    params = _ask(handle, device_index, ROOT_FEATURE_INDEX, FN_GET_FEATURE, HAPTIC_FEATURE.to_bytes(2, "big"))
    if not params or params[0] == 0:
        return None
    return params[0]


def find_mouse(hid, logger=_log):
    """Opens the first haptic Logitech mouse found and returns its _Link, or None."""
    seen = set()
    for info in hid.enumerate(LOGITECH_VID, 0):
        if info.get("usage_page") not in HIDPP_USAGE_PAGES:
            continue
        path = info.get("path")
        if not path or path in seen:
            continue
        seen.add(path)
        handle = hid.device()
        try:
            handle.open_path(path)
        except Exception:
            continue
        found = None
        try:
            for device_index in (DIRECT,) + RECEIVER_SLOTS:
                feature_index = _haptic_feature_on(handle, device_index)
                if feature_index is None:
                    continue
                caps = _ask(handle, device_index, feature_index, FN_CAPABILITIES) or b""
                mask = int.from_bytes(caps[4:8], "big") if len(caps) >= 8 else 0
                found = _Link(handle, device_index, feature_index, mask)
                logger.info("haptic mouse found: %s, device %#04x, feature %#04x, waveforms %#010x",
                            info.get("product_string") or "Logitech", device_index, feature_index, mask)
                return found
        except Exception:
            logger.debug("haptic probe failed on one HID++ collection", exc_info=True)
        finally:
            if found is None:
                try:
                    handle.close()
                except Exception:
                    pass
    return None


class MouseHaptics:
    """tick() and thud() on a haptic Logitech mouse, if one is connected. Safe to call from any
    thread at any rate: each call returns at once, and every failure is silence."""

    def __init__(self, logger=None, hid_module=None, start=True):
        self.logger = logger or _log
        self._hid = hid_module
        self._requests = queue.Queue(maxsize=4)
        self._link = None
        self._next_scan = 0.0
        self._unavailable = False
        self._thread = None
        if start:
            self._thread = threading.Thread(target=self._run, name="mouse-haptics", daemon=True)
            self._thread.start()

    def tick(self, feel="medium"):
        self._offer("tick", feel)

    def thud(self, feel="medium"):
        self._offer("thud", feel)

    def close(self):
        self._offer(None, None)

    def _offer(self, kind, feel):
        if self._unavailable:
            return
        try:
            self._requests.put_nowait((kind, feel))
        except queue.Full:
            pass

    def _run(self):
        while True:
            kind, feel = self._requests.get()
            if kind is None:
                if self._link is not None:
                    self._link.close()
                    self._link = None
                return
            self.handle(kind, feel)

    def handle(self, kind, feel):
        """Plays one request on the calling thread. The worker calls this; tests call it directly."""
        link = self._connected()
        if link is None:
            return
        try:
            link.play(choose_waveform(kind, feel, link.mask))
        except Exception:
            self.logger.info("haptic mouse stopped answering; looking for it again later")
            link.close()
            self._link = None
            self._next_scan = time.monotonic() + RESCAN_S

    def _connected(self):
        if self._link is not None:
            return self._link
        now = time.monotonic()
        if now < self._next_scan:
            return None
        self._next_scan = now + RESCAN_S
        hid = self._load()
        if hid is None:
            return None
        try:
            self._link = find_mouse(hid, self.logger)
        except Exception:
            self.logger.debug("haptic mouse search failed", exc_info=True)
            self._link = None
        return self._link

    def _load(self):
        if self._hid is None:
            try:
                import hid  # the hidapi package
            except ImportError:
                self.logger.info("hidapi is not installed; mouse haptics are off")
                self._unavailable = True
                return None
            if not _allow_shared_open(hid):
                self.logger.warning("hidapi cannot open devices without seizing them here; mouse haptics are off")
                self._unavailable = True
                return None
            self._hid = hid
        return self._hid
