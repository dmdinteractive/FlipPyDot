"""
camera.py — Webcam capture and the Mirror animation.

One background thread owns the camera and keeps only the newest frame, so
however slowly the panel consumes frames (~10 fps on the wire) we never fall
behind a 30 fps camera. The camera is opened on first use and released again
after IDLE_RELEASE seconds with no readers, so its light goes off when no
mirror step is playing.

macOS note: the process that opens the camera needs Camera permission
(System Settings > Privacy & Security > Camera). A LaunchDaemon cannot show
the permission prompt, so run the console once from Terminal (./start.sh) to
grant it, or the mirror will show "NO CAMERA" and /api/camera will say why.
"""

import time
import logging
import threading

import numpy as np

log = logging.getLogger(__name__)

IDLE_RELEASE = 8.0      # seconds with no reader before the camera is closed
RETRY_AFTER  = 5.0      # seconds to wait before retrying a camera that failed


class Camera:
    def __init__(self):
        self._lock     = threading.Lock()
        self._gen      = 0
        self._running  = False
        self._frame    = None
        self._last_use = 0.0
        self._failed_at = 0.0
        self.index     = 0
        self.error     = None

    def read(self, index=0, timeout=4.0):
        """Newest grayscale frame (uint8 HxW), or None if there is no camera."""
        self._last_use = time.time()
        with self._lock:
            if self._running and index != self.index:
                self._gen += 1                       # retire the old thread
                self._running = False
                self._frame = None
            if not self._running:
                if time.time() - self._failed_at < RETRY_AFTER:
                    return None
                self._gen += 1
                self._running = True
                self.index = index
                threading.Thread(target=self._loop, args=(index, self._gen),
                                 daemon=True, name="camera").start()
        end = time.time() + timeout
        while self._frame is None and self._running and time.time() < end:
            time.sleep(0.02)
        return self._frame

    def status(self):
        return {"running": self._running, "index": self.index, "error": self.error,
                "has_frame": self._frame is not None}

    def _fail(self, msg, gen):
        log.warning(f"Camera: {msg}")
        with self._lock:
            if self._gen == gen:
                self.error = msg
                self._failed_at = time.time()
                self._running = False

    def _loop(self, index, gen):
        try:
            import cv2
        except ImportError:
            return self._fail("OpenCV is not installed — run update.sh "
                              "(pip install opencv-python-headless)", gen)
        cap = cv2.VideoCapture(index)
        if not cap.isOpened():
            cap.release()
            return self._fail(f"Camera {index} could not be opened — is it plugged in, "
                              "and does this app have Camera permission?", gen)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        log.info(f"Camera {index} opened")
        misses = 0
        try:
            while self._gen == gen and time.time() - self._last_use < IDLE_RELEASE:
                ok, img = cap.read()
                if not ok or img is None:
                    misses += 1
                    if misses > 40:
                        return self._fail(f"Camera {index} stopped delivering frames "
                                          "(permission denied or device busy?)", gen)
                    time.sleep(0.05)
                    continue
                misses = 0
                self._frame = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
                self.error = None
        finally:
            cap.release()
            with self._lock:
                if self._gen == gen:
                    self._running = False
                    self._frame = None
            log.info(f"Camera {index} released")


CAMERA = Camera()


# ── Mirror ────────────────────────────────────────────────────────

def _cover(img, tw, th, zoom=1.0):
    """Centre-crop to the panel's aspect ratio (optionally zoomed), then resize."""
    import cv2
    H, W = img.shape[:2]
    target = tw / th
    cw, ch = (H * target, H) if W / H > target else (W, W / target)
    cw, ch = int(cw / zoom), int(ch / zoom)
    x0, y0 = (W - cw) // 2, (H - ch) // 2
    return cv2.resize(img[y0:y0 + ch, x0:x0 + cw], (tw, th), interpolation=cv2.INTER_AREA)


def _message(w, h, text):
    from animations import _render
    return _render(text, w, h, size=10, x=2, y=h // 2 - 6)


def anim_mirror(w=84, h=42, duration=60, delay=0.1, mode="silhouette", camera=0,
                zoom=1.0, sensitivity=0.5, trails=0.0, flip="on", invert="off",
                idle="plasma", idle_after=15, **kw):
    """Turn the panel into a mirror.

    silhouette — background subtraction: anyone moving becomes a solid shape
                 while the empty room disappears. Best in a busy space.
    dither     — the camera image itself, dithered to dots.
    threshold  — posterised black/white image.
    edges      — outlines only.

    When nobody has moved for `idle_after` seconds an attract animation plays,
    and the mirror snaps back the moment someone walks up.
    """
    try:
        import cv2
    except ImportError:
        cv2 = None

    from generative import GENERATIVE, to_dots

    n = max(1, int(round(float(duration) / float(delay))))
    pw, ph = w * 4, h * 4                        # process at 4x, then downsample
    mog = None
    if cv2 is not None:
        mog = cv2.createBackgroundSubtractorMOG2(
            history=300, varThreshold=8 + (1 - float(sensitivity)) * 56,
            detectShadows=False)
    kernel = np.ones((7, 7), np.uint8)
    heat = np.zeros((h, w), np.float32)
    lo, hi = 0.0, 255.0
    quiet = 0.0
    idle_gen = None
    trail = float(trails)

    for _ in range(n):
        g = CAMERA.read(int(camera)) if cv2 is not None else None
        if g is None:
            yield _message(w, h, "NO CAMERA"), max(float(delay), 1.0)
            continue

        img = _cover(g, pw, ph, max(1.0, float(zoom)))
        if flip == "on":
            img = img[:, ::-1].copy()

        fg = mog.apply(img)
        fg = cv2.morphologyEx(cv2.medianBlur(fg, 5), cv2.MORPH_CLOSE, kernel)
        fg_small = cv2.resize(fg, (w, h), interpolation=cv2.INTER_AREA).astype(np.float32) / 255

        # Presence drives the attract loop.
        present = float((fg_small > 0.4).mean()) > 0.01
        quiet = 0.0 if present else quiet + float(delay)
        if idle != "none" and idle in GENERATIVE and quiet >= float(idle_after):
            if idle_gen is None:
                idle_gen = GENERATIVE[idle][0](w, h, duration=10 ** 7, delay=delay)
            yield next(idle_gen)
            continue
        idle_gen = None

        if mode == "silhouette":
            f = (fg_small > 0.4).astype(np.float32)
        elif mode == "edges":
            e = cv2.Canny(cv2.GaussianBlur(img, (5, 5), 0), 40, 110)
            f = np.clip(cv2.resize(e, (w, h), interpolation=cv2.INTER_AREA)
                        .astype(np.float32) / 255 * 4, 0, 1)
        else:
            small = cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA).astype(np.float32)
            # Auto-exposure, smoothed so a person stepping in doesn't make the
            # whole background pump.
            p_lo, p_hi = np.percentile(small, (3, 97))
            lo, hi = lo * 0.85 + p_lo * 0.15, hi * 0.85 + p_hi * 0.15
            f = (small - lo) / max(8.0, hi - lo)
            if mode == "threshold":
                f = (f >= 0.5).astype(np.float32)

        if invert == "on":
            f = 1 - f
        heat = np.maximum(heat * trail, f) if trail > 0 else f
        yield to_dots(heat, "solid" if mode in ("silhouette", "threshold") and trail == 0
                      else "dither"), delay


def _p(id_, label, type_, default, **kw):
    return dict(id=id_, label=label, type=type_, default=default, **kw)


IDLE_OPTIONS = [["none", "None (stay blank)"], ["plasma", "Plasma"], ["ocean", "Ocean"],
                ["aurora", "Aurora"], ["interference", "Interference"],
                ["topography", "Topography"], ["breathe", "Breathe"]]

CAMERA_ANIMATIONS = {
    "mirror": (anim_mirror, "Mirror", "camera", [
        _p("mode", "Mode", "select", "silhouette", options=[
            ["silhouette", "Silhouette (people only)"], ["dither", "Photo (dithered)"],
            ["threshold", "Posterised"], ["edges", "Outlines"]]),
        _p("duration", "Duration (s)", "range", 60, min=10, max=600, step=10),
        _p("sensitivity", "Sensitivity", "range", 0.5, min=0.0, max=1.0, step=0.05),
        _p("trails", "Motion Trails", "range", 0.0, min=0.0, max=0.95, step=0.05),
        _p("zoom", "Zoom", "range", 1.0, min=1.0, max=3.0, step=0.1),
        _p("flip", "Mirror Image", "select", "on", options=[["on", "On"], ["off", "Off"]]),
        _p("invert", "Invert", "select", "off", options=[["off", "Off"], ["on", "On"]]),
        _p("idle", "When Nobody's There", "select", "plasma", options=IDLE_OPTIONS),
        _p("idle_after", "Idle After (s)", "range", 15, min=3, max=120, step=1),
        _p("camera", "Camera #", "range", 0, min=0, max=4, step=1),
        _p("delay", "Frame time (s)", "range", 0.1, min=0.05, max=0.3, step=0.01),
    ]),
}
