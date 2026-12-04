"""
camera.py — Webcam capture, camera settings, and the Mirror animation.

One background thread owns the camera and keeps only the newest frame, so
however slowly the panel consumes frames (~10 fps on the wire) we never fall
behind a 30 fps camera. The camera is opened on first use and released again
after IDLE_RELEASE seconds with no readers, so its light goes off when nothing
is using it.

Settings live in ~/.flipdot/camera.json and are edited from the Camera tab.
They are read on every frame, so changes apply to a mirror that is already
playing on the panel — no restart. A playlist step may still override any
of them through its own animation params.

macOS note: the process that opens the camera needs Camera permission
(System Settings > Privacy & Security > Camera). A LaunchDaemon cannot show
the permission prompt, so run the console once from Terminal (./start.sh) to
grant it, or the mirror will show "NO CAMERA" and the Camera tab will say why.
"""

import re
import json
import time
import logging
import threading
import subprocess

import numpy as np

import config as cfg_mod

log = logging.getLogger(__name__)

IDLE_RELEASE = 8.0      # seconds with no reader before the camera is closed
RETRY_AFTER  = 5.0      # seconds to wait before retrying a camera that failed


# ── Settings ──────────────────────────────────────────────────────

DEFAULTS = {
    "device":      0,
    "resolution":  "640x480",
    "mode":        "silhouette",
    "flip":        "on",
    "invert":      "off",
    "zoom":        1.0,
    "pan_x":       0.0,
    "pan_y":       0.0,
    "brightness":  0.0,
    "contrast":    1.0,
    "threshold":   0.5,
    "detail":      0.5,
    "sensitivity": 0.5,
    "presence":    1.0,
    "trails":      0.0,
    "idle":        "plasma",
    "idle_after":  15,
    "delay":       0.1,
}

IDLE_OPTIONS = [["none", "Nothing (stay blank)"], ["plasma", "Plasma"], ["ocean", "Ocean"],
                ["aurora", "Aurora"], ["interference", "Interference"],
                ["topography", "Topography"], ["breathe", "Breathe"], ["wave_tank", "Wave Tank"]]


def _r(id_, label, mn, mx, step, help_=""):
    return {"id": id_, "label": label, "type": "range", "min": mn, "max": mx,
            "step": step, "help": help_}


def _s(id_, label, options, help_=""):
    return {"id": id_, "label": label, "type": "select", "options": options, "help": help_}


# Grouped for the Camera tab. "device" is rendered by the tab itself, because
# its options come from a live scan rather than a fixed list.
SCHEMA = [
    {"section": "Capture", "params": [
        _s("resolution", "Capture Resolution",
           [["640x480", "640×480 (fast)"], ["1280x720", "1280×720 (wide)"],
            ["1920x1080", "1920×1080"]],
           "Wide resolutions match the panel's 2:1 shape better, so less is cropped."),
        _r("delay", "Frame Time (s)", 0.05, 0.3, 0.01,
           "How often the panel updates. The serial link tops out around 0.1 s."),
    ]},
    {"section": "Look", "params": [
        _s("mode", "Mode", [["silhouette", "Silhouette (people only)"],
                            ["dither", "Photo (dithered)"], ["threshold", "Posterised"],
                            ["edges", "Outlines"]],
           "Silhouette hides the empty room and shows only what moves."),
        _s("flip", "Mirror Image", [["on", "On — like a mirror"], ["off", "Off — like a camera"]]),
        _s("invert", "Invert", [["off", "Off"], ["on", "On"]]),
        _r("brightness", "Brightness", -0.5, 0.5, 0.05, "Photo and Posterised modes."),
        _r("contrast", "Contrast", 0.5, 3.0, 0.1, "Photo and Posterised modes."),
        _r("threshold", "Posterise Level", 0.1, 0.9, 0.05, "Posterised mode: where black turns white."),
        _r("detail", "Outline Detail", 0.0, 1.0, 0.05, "Outlines mode: higher finds fainter edges."),
        _r("trails", "Motion Trails", 0.0, 0.95, 0.05, "Moving shapes leave a fading ghost."),
    ]},
    {"section": "Framing", "params": [
        _r("zoom", "Zoom", 1.0, 4.0, 0.1),
        _r("pan_x", "Pan ←→", -1.0, 1.0, 0.05, "Only has an effect when zoomed or cropped."),
        _r("pan_y", "Pan ↑↓", -1.0, 1.0, 0.05),
    ]},
    {"section": "Presence", "params": [
        _r("sensitivity", "Motion Sensitivity", 0.0, 1.0, 0.05,
           "Higher picks up subtler movement; lower ignores flicker and noise."),
        _r("presence", "Presence Threshold (%)", 0.2, 10.0, 0.2,
           "How much of the frame must be moving to count as someone there."),
        _s("idle", "When Nobody's There", IDLE_OPTIONS),
        _r("idle_after", "Idle After (s)", 3, 120, 1),
    ]},
]

_settings = dict(DEFAULTS)


def _coerce(key, value):
    d = DEFAULTS[key]
    if isinstance(d, bool):
        return bool(value)
    if isinstance(d, int):
        return int(float(value))
    if isinstance(d, float):
        return float(value)
    return str(value)


def _load():
    saved = cfg_mod.load("camera") or {}
    for k, v in saved.items():
        if k in DEFAULTS:
            try:
                _settings[k] = _coerce(k, v)
            except (TypeError, ValueError):
                pass


def get_settings():
    return dict(_settings)


def update_settings(changes):
    for k, v in (changes or {}).items():
        if k in DEFAULTS:
            try:
                _settings[k] = _coerce(k, v)
            except (TypeError, ValueError):
                pass
    cfg_mod.save("camera", _settings)
    return get_settings()


def reset_settings():
    _settings.clear()
    _settings.update(DEFAULTS)
    cfg_mod.save("camera", _settings)
    return get_settings()


def _effective(overrides):
    s = dict(_settings)
    for k, v in (overrides or {}).items():
        if k == "camera":
            k = "device"              # V8.6 steps called it "camera"
        if k in DEFAULTS:
            try:
                s[k] = _coerce(k, v)
            except (TypeError, ValueError):
                pass
    return s


def _resolution(s):
    try:
        w, h = (int(v) for v in str(s).lower().split("x"))
        return w, h
    except ValueError:
        return 640, 480


_load()


# ── Capture ───────────────────────────────────────────────────────

class Camera:
    def __init__(self):
        self._lock      = threading.Lock()
        self._gen       = 0
        self._running   = False
        self._frame     = None
        self._last_use  = 0.0
        self._failed_at = 0.0
        self._failed_key = None
        self.key        = None        # (device, width, height) currently open
        self.error      = None
        self.fps        = 0.0
        self.shape      = None

    def read(self, device=0, resolution="640x480", timeout=4.0):
        """Newest grayscale frame (uint8 HxW), or None if there is no camera."""
        key = (int(device),) + _resolution(resolution)
        self._last_use = time.time()
        with self._lock:
            if self._running and key != self.key:
                self._gen += 1                       # retire the old thread
                self._running = False
                self._frame = None
            if not self._running:
                if key == self._failed_key and time.time() - self._failed_at < RETRY_AFTER:
                    return None
                self._gen += 1
                self._running = True
                self.key = key
                threading.Thread(target=self._loop, args=(key, self._gen),
                                 daemon=True, name="camera").start()
        end = time.time() + timeout
        while self._frame is None and self._running and time.time() < end:
            time.sleep(0.02)
        return self._frame

    @property
    def running(self):
        return self._running

    def status(self):
        return {"running": self._running, "error": self.error,
                "device": self.key[0] if self.key else None,
                "fps": round(self.fps, 1),
                "frame": list(self.shape[::-1]) if self.shape else None}

    def _fail(self, msg, key, gen):
        log.warning(f"Camera: {msg}")
        with self._lock:
            if self._gen == gen:
                self.error = msg
                self._failed_at = time.time()
                self._failed_key = key
                self._running = False

    def _loop(self, key, gen):
        device, cw, ch = key
        try:
            import cv2
        except ImportError:
            return self._fail("OpenCV is not installed — run: .venv/bin/pip install "
                              "-r requirements.txt", key, gen)
        cap = cv2.VideoCapture(device)
        if not cap.isOpened():
            cap.release()
            return self._fail(f"Camera {device} could not be opened — is it plugged in, and "
                              "does this app have Camera permission?", key, gen)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, cw)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, ch)
        log.info(f"Camera {device} opened ({cw}x{ch} requested)")
        misses, count, t0 = 0, 0, time.time()
        try:
            while self._gen == gen and time.time() - self._last_use < IDLE_RELEASE:
                ok, img = cap.read()
                if not ok or img is None:
                    misses += 1
                    if misses > 40:
                        return self._fail(f"Camera {device} stopped delivering frames "
                                          "(permission denied or in use by another app?)",
                                          key, gen)
                    time.sleep(0.05)
                    continue
                misses = 0
                frame = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
                self._frame = frame
                self.shape = frame.shape
                self.error = None
                count += 1
                if time.time() - t0 >= 2.0:
                    self.fps = count / (time.time() - t0)
                    count, t0 = 0, time.time()
        finally:
            cap.release()
            with self._lock:
                if self._gen == gen:
                    self._running = False
                    self._frame = None
                    self.fps = 0.0
            log.info(f"Camera {device} released")


CAMERA = Camera()


# ── Device discovery ──────────────────────────────────────────────

_names_cache = {"t": 0.0, "list": []}


def _parse_unique_id(uid):
    """macOS reports a USB camera's unique id as location + vendor + product,
    e.g. 0x14200000046d0825 -> location 0x14200000, 046d:0825."""
    if not re.fullmatch(r"0x[0-9a-fA-F]{9,}", uid or ""):
        return {}
    n = int(uid, 16)
    return {"usb_location": "0x%08x" % (n >> 32),
            "vid_pid": "%04x:%04x" % ((n >> 16) & 0xFFFF, n & 0xFFFF)}


def _system_camera_names():
    """Names and USB addresses of attached cameras, from macOS. Cached briefly
    because system_profiler takes the better part of a second."""
    if time.time() - _names_cache["t"] < 10:
        return _names_cache["list"]
    out = []
    try:
        raw = subprocess.run(["system_profiler", "SPCameraDataType", "-json"],
                             capture_output=True, text=True, timeout=10).stdout
        for c in json.loads(raw).get("SPCameraDataType", []):
            uid = c.get("spcamera_unique-id", "")
            info = {"name": c.get("_name", "Camera"), "model": c.get("spcamera_model-id", ""),
                    "unique_id": uid}
            info.update(_parse_unique_id(uid))
            out.append(info)
    except Exception as e:                       # not macOS, or no profiler
        log.debug(f"system_profiler unavailable: {e}")
    _names_cache.update(t=time.time(), list=out)
    return out


def list_devices(max_index=6):
    """Probe OpenCV device indices and pair them with the system's camera list.

    OpenCV addresses cameras by index only. macOS usually enumerates them in
    the same order system_profiler lists them, but not always — which is why
    the Camera tab shows a live snapshot: pick a device and look.
    """
    names = _system_camera_names()
    try:
        import cv2
    except ImportError:
        return {"devices": [], "system": names,
                "error": "OpenCV is not installed — run: .venv/bin/pip install -r requirements.txt"}

    devices, misses = [], 0
    for i in range(max_index):
        if CAMERA.running and CAMERA.key and CAMERA.key[0] == i:
            ok, w, h = True, *(CAMERA.shape[::-1] if CAMERA.shape else (0, 0))
        else:
            cap = cv2.VideoCapture(i)
            ok = cap.isOpened()
            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) if ok else 0
            h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) if ok else 0
            cap.release()
        if not ok:
            misses += 1
            if misses >= 2:
                break
            continue
        misses = 0
        d = {"index": i, "width": w, "height": h}
        if i < len(names):
            d.update(names[i])
        devices.append(d)
    err = None
    if not devices:
        err = ("No cameras could be opened. Check the USB cable, and that this app has "
               "Camera permission (System Settings › Privacy & Security › Camera).")
    return {"devices": devices, "system": names, "error": err}


# ── Processing ────────────────────────────────────────────────────

def _crop_box(W, H, tw, th, zoom=1.0, pan_x=0.0, pan_y=0.0):
    """The region of the camera frame that maps onto the panel."""
    target = tw / th
    cw, ch = (H * target, H) if W / H > target else (W, W / target)
    cw, ch = int(cw / max(1.0, zoom)), int(ch / max(1.0, zoom))
    x0 = int((W - cw) / 2 * (1 + max(-1.0, min(1.0, pan_x))))
    y0 = int((H - ch) / 2 * (1 + max(-1.0, min(1.0, pan_y))))
    return x0, y0, cw, ch


def _message(w, h, text):
    from animations import _render
    return _render(text, w, h, size=10, x=2, y=h // 2 - 6)


class MirrorProcessor:
    """Camera frame -> panel dots. Holds the state that has to persist between
    frames: the background model, auto-exposure, trails and the presence timer."""

    def __init__(self):
        self.mog = None
        self._mog_key = None
        self.heat = None
        self.lo, self.hi = 0.0, 255.0
        self.presence = 0.0          # fraction of the panel that is moving
        self._learned = 0            # frames the background model has seen

    def process(self, g, w, h, s):
        import cv2
        from generative import to_dots

        pw, ph = w * 4, h * 4                    # work at 4x, then downsample
        # Pan is authored in the mirrored view the user sees, so flip it back.
        pan_x = -s["pan_x"] if s["flip"] == "on" else s["pan_x"]
        x0, y0, cw, ch = _crop_box(g.shape[1], g.shape[0], w, h,
                                   s["zoom"], pan_x, s["pan_y"])
        img = cv2.resize(g[y0:y0 + ch, x0:x0 + cw], (pw, ph), interpolation=cv2.INTER_AREA)
        if s["flip"] == "on":
            img = img[:, ::-1].copy()

        var = 8 + (1 - s["sensitivity"]) * 56
        if self.mog is None or self._mog_key != (pw, ph, var):
            self.mog = cv2.createBackgroundSubtractorMOG2(history=300, varThreshold=var,
                                                          detectShadows=False)
            self._mog_key = (pw, ph, var)
            self._learned = 0
        fg = self.mog.apply(img)
        self._learned += 1
        if self._learned < 4:
            fg[:] = 0       # a fresh model calls everything foreground — ignore it
        fg = cv2.morphologyEx(cv2.medianBlur(fg, 5), cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
        fg_small = cv2.resize(fg, (w, h), interpolation=cv2.INTER_AREA).astype(np.float32) / 255
        self.presence = float((fg_small > 0.4).mean())

        mode = s["mode"]
        if mode == "silhouette":
            f = (fg_small > 0.4).astype(np.float32)
        elif mode == "edges":
            hi_t = 40 + (1 - s["detail"]) * 160
            e = cv2.Canny(cv2.GaussianBlur(img, (5, 5), 0), hi_t * 0.4, hi_t)
            f = np.clip(cv2.resize(e, (w, h), interpolation=cv2.INTER_AREA)
                        .astype(np.float32) / 255 * 4, 0, 1)
        else:
            small = cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA).astype(np.float32)
            # Auto-exposure, smoothed so a person stepping in doesn't make the
            # whole background pump.
            p_lo, p_hi = np.percentile(small, (3, 97))
            self.lo = self.lo * 0.85 + p_lo * 0.15
            self.hi = self.hi * 0.85 + p_hi * 0.15
            f = (small - self.lo) / max(8.0, self.hi - self.lo)
            f = (f - 0.5) * s["contrast"] + 0.5 + s["brightness"]
            if mode == "threshold":
                f = (f >= s["threshold"]).astype(np.float32)

        if s["invert"] == "on":
            f = 1 - f
        trail = s["trails"]
        if trail > 0 and self.heat is not None and self.heat.shape == f.shape:
            self.heat = np.maximum(self.heat * trail, f)
        else:
            self.heat = f
        solid = mode in ("silhouette", "threshold") and trail == 0
        return to_dots(self.heat, "solid" if solid else "dither")

    def present(self, s):
        return self.presence * 100 >= s["presence"]


def anim_mirror(w=84, h=42, duration=60, **overrides):
    """Turn the panel into a mirror, using the Camera tab's settings.

    When nobody has moved for `idle_after` seconds an attract animation plays,
    and the mirror snaps back the moment someone walks up.
    """
    from generative import GENERATIVE

    try:
        import cv2  # noqa: F401
        have_cv = True
    except ImportError:
        have_cv = False

    proc = MirrorProcessor()
    quiet = 0.0
    idle_gen = None
    elapsed = 0.0

    while elapsed < float(duration):
        s = _effective(overrides)
        delay = max(0.03, s["delay"])
        elapsed += delay
        g = CAMERA.read(s["device"], s["resolution"]) if have_cv else None
        if g is None:
            yield _message(w, h, "NO CAMERA"), max(delay, 1.0)
            elapsed += 1.0
            continue

        dots = proc.process(g, w, h, s)
        quiet = 0.0 if proc.present(s) else quiet + delay
        idle = s["idle"]
        if idle != "none" and idle in GENERATIVE and quiet >= s["idle_after"]:
            if idle_gen is None:
                idle_gen = GENERATIVE[idle][0](w, h, duration=10 ** 7, delay=delay)
            yield next(idle_gen)
            continue
        idle_gen = None
        yield dots, delay


# ── Camera-tab live views ─────────────────────────────────────────

_preview_proc = MirrorProcessor()


def snapshot_jpeg(max_w=480):
    """The raw camera image with the panel's crop drawn on it, as JPEG bytes."""
    import cv2
    s = get_settings()
    g = CAMERA.read(s["device"], s["resolution"])
    if g is None:
        return None
    from_w, from_h = g.shape[1], g.shape[0]
    pan_x = -s["pan_x"] if s["flip"] == "on" else s["pan_x"]
    x0, y0, cw, ch = _crop_box(from_w, from_h, 84, 42, s["zoom"], pan_x, s["pan_y"])
    img = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)
    if s["flip"] == "on":
        img = img[:, ::-1].copy()
        x0 = from_w - x0 - cw
    shade = img.copy()
    shade[:] = (shade * 0.35).astype(np.uint8)
    shade[y0:y0 + ch, x0:x0 + cw] = img[y0:y0 + ch, x0:x0 + cw]
    cv2.rectangle(shade, (x0, y0), (x0 + cw - 1, y0 + ch - 1), (0, 220, 255), 2)
    scale = min(1.0, max_w / from_w)
    if scale < 1.0:
        shade = cv2.resize(shade, (int(from_w * scale), int(from_h * scale)),
                           interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", shade, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return buf.tobytes() if ok else None


def preview_frame(w, h):
    """One processed frame for the Camera tab, without touching the panel."""
    s = get_settings()
    try:
        import cv2  # noqa: F401
    except ImportError:
        return None, 0.0, False
    g = CAMERA.read(s["device"], s["resolution"])
    if g is None:
        return None, 0.0, False
    dots = _preview_proc.process(g, w, h, s)
    return dots, _preview_proc.presence, _preview_proc.present(s)


CAMERA_ANIMATIONS = {
    "mirror": (anim_mirror, "Mirror", "camera", [
        {"id": "duration", "label": "Duration (s) — other settings in the Camera tab",
         "type": "range", "min": 10, "max": 600, "step": 10, "default": 60},
    ]),
}
