"""
generative.py — Field-based generative animations.

The classic animations in animations.py draw dots directly. These work the
other way round: each frame is a continuous brightness FIELD (float 0..1 per
dot), and only at the very end is it turned into dots. That one step is what
lets a 1-bit panel show gradients, soft edges, glows and fading trails.

The conversion is ordered (Bayer) dithering, chosen deliberately over error
diffusion. Bayer thresholds are fixed per dot, so a dot only flips when the
field underneath it actually crosses its threshold. A slowly moving field
therefore produces a slow, quiet ripple of flips — the signature flipdot
"wash" sound — instead of the whole panel buzzing every frame as
Floyd-Steinberg would.

Every animation is vectorised numpy: at 84x42 a frame costs well under a
millisecond, so the serial link (~10 fps) is always the bottleneck, never us.

Time is derived from frame index * delay, not the wall clock, so the browser
preview and the real panel show exactly the same motion.
"""

import math
import random

import numpy as np


# ── field -> dots ─────────────────────────────────────────────────

def _bayer(n):
    m = np.array([[0, 2], [3, 1]])
    while m.shape[0] < n:
        m = np.block([[4 * m, 4 * m + 2], [4 * m + 3, 4 * m + 1]])
    return (m + 0.5) / m.size


BAYER8 = _bayer(8)
_THRESH = {}
_GRIDS = {}


def threshold_map(w, h):
    t = _THRESH.get((w, h))
    if t is None:
        t = np.tile(BAYER8, (h // 8 + 1, w // 8 + 1))[:h, :w].astype(np.float32)
        _THRESH[(w, h)] = t
    return t


def grid(w, h):
    g = _GRIDS.get((w, h))
    if g is None:
        y, x = np.mgrid[0:h, 0:w].astype(np.float32)
        g = (x, y)
        _GRIDS[(w, h)] = g
    return g


def to_dots(field, style="dither", bands=5):
    """Field (0..1 floats) -> uint8 dots.

    dither  — ordered dither: brightness becomes dot density
    solid   — hard threshold at 0.5: crisp shapes
    contour — 1px isolines between brightness bands: topographic look
    invert  — dither, negative
    """
    f = np.clip(field, 0.0, 1.0)
    h, w = f.shape
    if style == "solid":
        out = f >= 0.5
    elif style == "contour":
        q = np.floor(f * max(1, int(bands)) - 1e-6).astype(np.int16)
        out = np.zeros((h, w), dtype=bool)
        out[:, 1:] |= q[:, 1:] != q[:, :-1]
        out[1:, :] |= q[1:, :] != q[:-1, :]
    elif style == "invert":
        out = (1.0 - f) > threshold_map(w, h)
    else:
        out = f > threshold_map(w, h)
    return out.astype(np.uint8)


def _times(duration, delay, speed=1.0):
    """Yield animation time for each frame. Time is frame-index based so the
    preview and the panel agree, and `speed` scales motion without changing
    the frame rate (which is the wire's business, not the animation's)."""
    delay = max(0.01, float(delay))
    n = max(1, int(round(float(duration) / delay)))
    s = float(speed)
    for i in range(n):
        yield i * delay * s


def _smooth(t):
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def _deposit(buf, xs, ys, vals):
    """Max-blend point values into a float buffer, ignoring off-panel points."""
    h, w = buf.shape
    xi = np.round(xs).astype(int)
    yi = np.round(ys).astype(int)
    ok = (xi >= 0) & (xi < w) & (yi >= 0) & (yi < h)
    if np.any(ok):
        np.maximum.at(buf, (yi[ok], xi[ok]), np.broadcast_to(vals, xs.shape)[ok])


def _line(buf, x0, y0, x1, y1, val=1.0):
    n = int(max(abs(x1 - x0), abs(y1 - y0))) + 2
    xs = np.linspace(x0, x1, n)
    ys = np.linspace(y0, y1, n)
    _deposit(buf, xs, ys, np.full(n, val, dtype=np.float32))


# ── WAVES ─────────────────────────────────────────────────────────

def anim_plasma(w=84, h=42, duration=30, delay=0.1, speed=1.0, scale=1.0,
                style="dither", **kw):
    x, y = grid(w, h)
    s = 0.12 / max(0.2, float(scale))
    cx, cy = x * s, y * s
    mx, my = w * s / 2, h * s / 2
    for t in _times(duration, delay, speed):
        v  = np.sin(cx + t)
        v += np.sin((cy + t) * 0.9)
        v += np.sin((cx + cy + t) * 0.6)
        v += np.sin(np.sqrt((cx - mx - 3 * math.sin(t * 0.5)) ** 2 +
                            (cy - my - 2 * math.cos(t * 0.3)) ** 2) * 1.5 + t)
        yield to_dots(0.5 + v / 5.5, style), delay


def anim_interference(w=84, h=42, duration=30, delay=0.1, speed=1.0,
                      sources=3, wavelength=8, style="solid", **kw):
    x, y = grid(w, h)
    n = max(1, int(sources))
    k = 2 * math.pi / max(2.0, float(wavelength))
    for t in _times(duration, delay, speed):
        acc = np.zeros((h, w), dtype=np.float32)
        for i in range(n):
            ph = i * 2 * math.pi / n
            sx = w / 2 + w * 0.38 * math.sin(t * 0.37 * (1 + i * 0.21) + ph)
            sy = h / 2 + h * 0.38 * math.cos(t * 0.29 * (1 + i * 0.17) + ph * 1.3)
            acc += np.sin(k * np.hypot(x - sx, y - sy) - t * 3)
        yield to_dots(0.5 + 0.5 * acc / n, style), delay


def anim_ocean(w=84, h=42, duration=30, delay=0.1, speed=1.0, swell=1.0,
               level=0.5, style="dither", **kw):
    x, y = grid(w, h)
    xs = np.arange(w, dtype=np.float32)
    sw = float(swell)
    for t in _times(duration, delay, speed):
        surf = h * (1 - float(level)) + sw * (
            h * 0.12 * np.sin(xs * 0.08 - t * 1.1) +
            h * 0.06 * np.sin(xs * 0.19 + t * 1.7) +
            h * 0.03 * np.sin(xs * 0.41 - t * 2.9))
        depth = y - surf[None, :]
        body = 0.45 + 0.55 * np.clip(depth / (h * 0.6), 0, 1)
        body += 0.12 * np.sin(x * 0.5 + np.sin(y * 0.3 + t * 2) * 2)   # caustics
        f = np.where(depth < 0, 0.0, body)
        f = np.where((depth >= 0) & (depth < 1.5), 1.0, f)              # crest
        yield to_dots(f, style), delay


def anim_wave_tank(w=84, h=42, duration=40, delay=0.1, drops=1.0,
                   damping=0.97, style="dither", **kw):
    """A real 2D wave equation. Raindrops land, rings spread, reflect off
    the panel edges and interfere — nothing here is faked with circles."""
    x, y = grid(w, h)
    u  = np.zeros((h, w), dtype=np.float32)
    up = np.zeros((h, w), dtype=np.float32)
    damp = float(damping)
    rate = float(drops) * float(delay)
    first = True
    for _ in _times(duration, delay):
        if first or random.random() < rate:
            first = False
            cx, cy = random.uniform(4, w - 4), random.uniform(4, h - 4)
            bump = 2.5 * np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / 4.0)
            u -= bump
            up -= bump
        for _ in range(3):
            p = np.pad(u, 1, mode="edge")
            lap = p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:] - 4 * u
            un = (2 * u - up + 0.4 * lap) * damp       # c^2 = 0.4 < 0.5: stable
            up, u = u, un
        # Still water is dark; crests and troughs both light up, so a ring
        # reads as a bright double line spreading across a black pond.
        yield to_dots(np.abs(u) * 1.6 - 0.08, style), delay


def anim_topography(w=84, h=42, duration=30, delay=0.1, speed=1.0, bands=6,
                    style="contour", **kw):
    x, y = grid(w, h)
    rng = random.Random()
    waves = []
    for i in range(7):
        ang = rng.uniform(0, 2 * math.pi)
        k = rng.uniform(0.04, 0.16)
        waves.append((k * math.cos(ang), k * math.sin(ang),
                      rng.uniform(-0.6, 0.6), rng.uniform(0, 6.3), 1.0 / (1 + i * 0.4)))
    total = sum(wv[4] for wv in waves)
    for t in _times(duration, delay, speed):
        v = np.zeros((h, w), dtype=np.float32)
        for kx, ky, om, ph, a in waves:
            v += a * np.sin(kx * x + ky * y + om * t + ph)
        yield to_dots(0.5 + 0.5 * v / total, style, bands), delay


# ── GEOMETRIC ─────────────────────────────────────────────────────

def anim_tunnel(w=84, h=42, duration=30, delay=0.1, speed=0.6, segments=8,
                twist=0.5, style="solid", **kw):
    x, y = grid(w, h)
    seg = max(2, int(segments))
    for t in _times(duration, delay, speed):
        cx = w / 2 + w * 0.15 * math.sin(t * 0.7)
        cy = h / 2 + h * 0.15 * math.cos(t * 0.9)
        dx, dy = x - cx, y - cy
        r = np.hypot(dx, dy) + 0.5
        a = np.arctan2(dy, dx)
        u = 60.0 / r + t * 3
        v = a / (2 * math.pi) * seg + t * float(twist) + u * 0.2
        chk = (np.floor(u) + np.floor(v)) % 2
        fog = np.clip((r - 2) / (min(w, h) * 0.45), 0, 1)
        yield to_dots(chk * (0.2 + 0.8 * fog), style), delay


def anim_spiral(w=84, h=42, duration=30, delay=0.1, speed=1.0, arms=3,
                tightness=4.0, style="solid", **kw):
    x, y = grid(w, h)
    dx, dy = x - w / 2, y - h / 2
    r = np.hypot(dx, dy) + 0.5
    a = np.arctan2(dy, dx)
    lr = np.log(r)
    for t in _times(duration, delay, speed):
        f = 0.5 + 0.5 * np.sin(int(arms) * a + float(tightness) * lr - t * 3)
        yield to_dots(f, style), delay


def anim_kaleidoscope(w=84, h=42, duration=30, delay=0.1, speed=1.0, wedges=6,
                      style="solid", **kw):
    x, y = grid(w, h)
    dx, dy = x - w / 2, y - h / 2
    r = np.hypot(dx, dy)
    a0 = np.arctan2(dy, dx)
    seg = 2 * math.pi / max(2, int(wedges))
    for t in _times(duration, delay, speed):
        a = np.abs(((a0 + t * 0.2) % seg) - seg / 2)
        px, py = r * np.cos(a), r * np.sin(a)
        f = 0.5 + 0.25 * (np.sin(px * 0.35 + t) +
                          np.sin(py * 0.5 - t * 1.3 + np.sin(px * 0.2 + t * 0.7) * 2))
        yield to_dots(f, style), delay


def anim_moire(w=84, h=42, duration=30, delay=0.1, speed=0.6, period=8,
               pattern="rings", **kw):
    """Two simple gratings XORed. Neither moves much; the interference
    between them produces huge sweeping shapes that neither contains."""
    x, y = grid(w, h)
    p = max(2.0, float(period))
    for t in _times(duration, delay, speed):
        if pattern == "lines":
            th1, th2 = t * 0.05, -t * 0.07 + 0.3
            s1 = np.floor((x * math.cos(th1) + y * math.sin(th1)) / p * 2) % 2
            s2 = np.floor((x * math.cos(th2) + y * math.sin(th2)) / p * 2) % 2
        else:
            c1 = (w * 0.5 + w * 0.3 * math.sin(t * 0.4), h * 0.5 + h * 0.3 * math.cos(t * 0.3))
            c2 = (w * 0.5 - w * 0.3 * math.sin(t * 0.33), h * 0.5 - h * 0.3 * math.cos(t * 0.45))
            s1 = np.floor(np.hypot(x - c1[0], y - c1[1]) / p * 2) % 2
            s2 = np.floor(np.hypot(x - c2[0], y - c2[1]) / p * 2) % 2
        yield (s1 != s2).astype(np.uint8), delay


def anim_lissajous(w=84, h=42, duration=30, delay=0.1, speed=1.0, ratio_a=3,
                   ratio_b=2, trails=0.75, **kw):
    buf = np.zeros((h, w), dtype=np.float32)
    s = np.linspace(0, 2 * math.pi, 900)
    a, b = int(ratio_a), int(ratio_b)
    ax, ay = (w - 3) / 2, (h - 3) / 2
    for t in _times(duration, delay, speed):
        buf *= float(trails)
        xs = w / 2 - 0.5 + ax * np.sin(a * s + t * 0.6)
        ys = h / 2 - 0.5 + ay * np.sin(b * s)
        _deposit(buf, xs, ys, np.ones_like(s, dtype=np.float32))
        yield to_dots(buf, "dither"), delay


def _shape(name):
    import itertools
    if name == "tesseract":
        v = np.array(list(itertools.product([-1, 1], repeat=4)), dtype=np.float32)
    elif name == "octahedron":
        v = np.array([[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]],
                     dtype=np.float32) * 1.4
        e = [(i, j) for i in range(6) for j in range(i + 1, 6) if i // 2 != j // 2]
        return v, e
    else:
        v = np.array(list(itertools.product([-1, 1], repeat=3)), dtype=np.float32)
    e = [(i, j) for i in range(len(v)) for j in range(i + 1, len(v))
         if np.sum(v[i] != v[j]) == 1]
    return v, e


def anim_polyhedron(w=84, h=42, duration=30, delay=0.1, speed=1.0,
                    shape="tesseract", trails=0.0, **kw):
    verts, edges = _shape(shape)
    buf = np.zeros((h, w), dtype=np.float32)
    scale = h * (0.42 if shape != "tesseract" else 0.55)
    for t in _times(duration, delay, speed):
        p = verts.copy()
        if p.shape[1] == 4:
            # rotate in the XW and ZW planes, then perspective-project 4D -> 3D
            for (i, j, ang) in ((0, 3, t * 0.7), (2, 3, t * 0.45)):
                c, s_ = math.cos(ang), math.sin(ang)
                pi, pj = p[:, i].copy(), p[:, j].copy()
                p[:, i], p[:, j] = c * pi - s_ * pj, s_ * pi + c * pj
            p = p[:, :3] * (2.2 / (3.2 - p[:, 3:4]))
        for (i, j, ang) in ((1, 2, t * 0.5), (0, 2, t * 0.8)):
            c, s_ = math.cos(ang), math.sin(ang)
            pi, pj = p[:, i].copy(), p[:, j].copy()
            p[:, i], p[:, j] = c * pi - s_ * pj, s_ * pi + c * pj
        z = 4.0 / (4.0 + p[:, 2])
        sx = w / 2 - 0.5 + p[:, 0] * z * scale * 0.5
        sy = h / 2 - 0.5 + p[:, 1] * z * scale * 0.5
        buf *= float(trails)
        for i, j in edges:
            _line(buf, sx[i], sy[i], sx[j], sy[j])
        yield to_dots(buf, "dither"), delay


# ── WASHES ────────────────────────────────────────────────────────

WASH_SHAPES = [["linear", "Linear sweep"], ["radial", "Radial bloom"],
               ["diamond", "Diamond"], ["clock", "Clock sweep"],
               ["dissolve", "Dissolve"]]


def anim_wash(w=84, h=42, shape="linear", angle=0, softness=14, sweep=2.5,
              hold=0.6, mode="in_out", delay=0.1, style="dither", **kw):
    """A soft-edged front that floods the panel, then drains it. With
    dithering, the edge is a gradient of dot density rather than a line."""
    x, y = grid(w, h)
    soft = max(1.0, float(softness))
    if shape == "radial":
        d = np.hypot(x - w / 2 + 0.5, y - h / 2 + 0.5)
    elif shape == "diamond":
        d = np.abs(x - w / 2 + 0.5) + np.abs(y - h / 2 + 0.5) * 2
    elif shape == "clock":
        d = ((np.arctan2(y - h / 2, x - w / 2) + math.pi / 2) % (2 * math.pi)) * (w / 4)
    elif shape == "dissolve":
        d = np.random.rand(h, w).astype(np.float32) * w
    else:
        th = math.radians(float(angle))
        d = x * math.cos(th) + y * math.sin(th)
    d = d - d.min()
    span = float(d.max()) + soft

    def sweep_frames(filling):
        n = max(2, int(float(sweep) / float(delay)))
        for i in range(n + 1):
            front = -soft + _smooth(i / n) * (span + soft)
            f = np.clip((front - d) / soft, 0, 1)
            yield to_dots(f if filling else 1 - f, style), delay

    if mode in ("in_out", "in"):
        yield from sweep_frames(True)
        yield to_dots(np.ones((h, w)), style), float(hold)
    if mode in ("in_out", "out"):
        yield from sweep_frames(False)
        yield to_dots(np.zeros((h, w)), style), float(hold)


def anim_breathe(w=84, h=42, duration=30, delay=0.1, period=6.0, depth=1.0, **kw):
    x, y = grid(w, h)
    r = np.hypot((x - w / 2) / (w / 2), (y - h / 2) / (h / 2)) / math.sqrt(2)
    for t in _times(duration, delay):
        level = (0.5 - 0.5 * math.cos(2 * math.pi * t / max(1.0, float(period)))) * float(depth)
        yield to_dots(level * 1.7 - r * 0.7, "dither"), delay


def anim_aurora(w=84, h=42, duration=30, delay=0.1, speed=1.0, **kw):
    x, y = grid(w, h)
    xs = np.arange(w, dtype=np.float32)
    for t in _times(duration, delay, speed):
        phase = np.sin(xs * 0.07 + t * 0.5) * 3 + np.sin(xs * 0.023 - t * 0.3) * 5
        col = 0.55 + 0.45 * np.sin(xs * 0.15 + phase + t)
        y0 = h * 0.25 + h * 0.15 * np.sin(xs * 0.05 + t * 0.4)
        dy = y - y0[None, :]
        tail = np.where(dy > 0, np.exp(-dy / (h * 0.35)), np.exp(-(dy / 3.0) ** 2))
        yield to_dots(col[None, :] * tail, "dither"), delay


# ── EXPLOSIONS ────────────────────────────────────────────────────

class _Particles:
    def __init__(self):
        self.x = np.zeros(0, np.float32); self.y = np.zeros(0, np.float32)
        self.vx = np.zeros(0, np.float32); self.vy = np.zeros(0, np.float32)
        self.life = np.zeros(0, np.float32); self.max = np.zeros(0, np.float32)

    def burst(self, cx, cy, n, power, life=(10, 22), ring=False):
        ang = np.random.uniform(0, 2 * math.pi, n)
        spd = (np.full(n, 1.0) if ring else np.random.uniform(0.3, 1.0, n) ** 0.5) * power
        lf = np.random.uniform(*life, n)
        self.x = np.concatenate([self.x, np.full(n, cx, np.float32)])
        self.y = np.concatenate([self.y, np.full(n, cy, np.float32)])
        self.vx = np.concatenate([self.vx, (np.cos(ang) * spd).astype(np.float32)])
        self.vy = np.concatenate([self.vy, (np.sin(ang) * spd).astype(np.float32)])
        self.life = np.concatenate([self.life, lf.astype(np.float32)])
        self.max = np.concatenate([self.max, lf.astype(np.float32)])

    def step(self, drag=0.92, gravity=0.06):
        self.vx *= drag; self.vy = self.vy * drag + gravity
        self.x += self.vx; self.y += self.vy
        self.life -= 1
        keep = self.life > 0
        for k in ("x", "y", "vx", "vy", "life", "max"):
            setattr(self, k, getattr(self, k)[keep])

    def draw(self, buf, sparkle=0.0):
        v = (self.life / self.max).astype(np.float32) * 0.6 + 0.4
        if sparkle:
            v = v * (np.random.rand(len(v)) > sparkle)
        _deposit(buf, self.x, self.y, v)


def _blast(w, h, cx, cy, power, debris, delay, style, heat=None):
    x, y = grid(w, h)
    d = np.hypot(x - cx, y - cy)
    heat = np.zeros((h, w), np.float32) if heat is None else heat
    parts = _Particles()
    parts.burst(cx, cy, int(debris), 3.2 * power, life=(14, 30))
    rmax = math.hypot(w, h) * 0.8
    yield np.ones((h, w), np.uint8), delay                 # the flash
    for i in range(int(46 * min(1.5, max(0.6, power)))):
        heat *= 0.8
        R = i * 2.6 * power
        if R < rmax:
            ring = np.clip(1 - np.abs(d - R) / 2.2, 0, 1) * (1 - R / rmax)
            heat = np.maximum(heat, ring)
        fb_r = 11 * power * math.sin(min(1.0, i / 16) * math.pi) if i < 16 else 0
        if fb_r > 0:
            heat = np.maximum(heat, np.clip(1 - d / fb_r, 0, 1) * 1.2)
        parts.step(drag=0.9, gravity=0.05)
        parts.draw(heat)
        yield to_dots(heat, style), delay


def anim_explosion(w=84, h=42, count=3, power=1.0, debris=90, pause=0.8,
                   delay=0.1, style="dither", **kw):
    for _ in range(max(1, int(count))):
        cx = random.uniform(w * 0.25, w * 0.75)
        cy = random.uniform(h * 0.3, h * 0.7)
        yield from _blast(w, h, cx, cy, float(power), debris, delay, style)
        yield np.zeros((h, w), np.uint8), float(pause)


def anim_supernova(w=84, h=42, count=2, power=1.2, delay=0.1, style="dither", **kw):
    """Matter collapses inward, stalls, then detonates."""
    x, y = grid(w, h)
    cx, cy = w / 2, h / 2
    for _ in range(max(1, int(count))):
        n = 260
        ang = np.random.uniform(0, 2 * math.pi, n)
        rad = np.random.uniform(0.5, 1.0, n) * math.hypot(w, h) * 0.6
        heat = np.zeros((h, w), np.float32)
        for i in range(28):
            k = _smooth(i / 27) ** 1.5
            rr = rad * (1 - k) + 0.5
            heat *= 0.55
            _deposit(heat, cx + np.cos(ang + k * 2.5) * rr,
                     cy + np.sin(ang + k * 2.5) * rr * 0.6, np.float32(1.0))
            core = np.clip(1 - np.hypot(x - cx, y - cy) / (1 + 4 * k), 0, 1) * k
            yield to_dots(np.maximum(heat, core), style), delay
        yield to_dots(np.clip(1 - np.hypot(x - cx, y - cy) / 3, 0, 1), style), 0.4
        yield from _blast(w, h, cx, cy, float(power), 160, delay, style)
        yield np.zeros((h, w), np.uint8), 1.0


def anim_fireworks_show(w=84, h=42, duration=30, delay=0.1, rate=0.8,
                        style="dither", **kw):
    heat = np.zeros((h, w), np.float32)
    sparks = _Particles()
    rockets = []                 # [x, y, vy, peak_y]
    for _ in _times(duration, delay):
        heat *= 0.72
        if random.random() < float(rate) * float(delay) * 3 or not rockets and not len(sparks.x):
            rockets.append([random.uniform(w * 0.15, w * 0.85), h - 1,
                            -random.uniform(2.2, 3.2), random.uniform(h * 0.15, h * 0.45)])
        alive = []
        for r in rockets:
            r[1] += r[2]; r[2] += 0.07; r[0] += random.uniform(-0.3, 0.3)
            _deposit(heat, np.array([r[0]]), np.array([r[1]]), np.float32(1.0))
            if r[1] <= r[3] or r[2] >= -0.3:
                sparks.burst(r[0], r[1], random.randint(30, 60),
                             random.uniform(1.6, 2.6), life=(12, 22), ring=random.random() < 0.5)
            else:
                alive.append(r)
        rockets = alive
        sparks.step(drag=0.93, gravity=0.05)
        sparks.draw(heat, sparkle=0.25)
        yield to_dots(heat, style), delay


def anim_shatter(w=84, h=42, tile=6, direction="shatter", delay=0.1, **kw):
    """The full panel cracks into tiles that blast away from an impact point
    and fall. 'assemble' plays the same physics backwards."""
    ts = max(2, int(tile))
    ix, iy = random.uniform(w * 0.3, w * 0.7), random.uniform(h * 0.3, h * 0.7)
    tiles = []
    for ty in range(0, h, ts):
        for tx in range(0, w, ts):
            cx, cy = tx + ts / 2, ty + ts / 2
            dx, dy = cx - ix, cy - iy
            dist = math.hypot(dx, dy) + 1
            sp = 14.0 / dist ** 0.5
            tiles.append([float(tx), float(ty), dx / dist * sp + random.uniform(-.4, .4),
                          dy / dist * sp - random.uniform(0.5, 1.5), int(dist / 6)])
    frames = [np.ones((h, w), np.uint8)]
    x, y = grid(w, h)
    cracks = np.ones((h, w), np.uint8)
    cracks[::ts, :] = 0; cracks[:, ::ts] = 0
    cracks[np.hypot(x - ix, y - iy) < 1.6] = 0
    frames.append(cracks)
    for f in range(60):
        fr = np.zeros((h, w), np.uint8)
        any_on = False
        for t in tiles:
            if f >= t[4]:
                t[0] += t[2]; t[1] += t[3]; t[3] += 0.35
            x0, y0 = int(round(t[0])), int(round(t[1]))
            xa, xb = max(0, x0), min(w, x0 + ts - 1)
            ya, yb = max(0, y0), min(h, y0 + ts - 1)
            if xa < xb and ya < yb:
                fr[ya:yb, xa:xb] = 1
                any_on = True
        frames.append(fr)
        if not any_on:
            break
    if direction == "assemble":
        frames.reverse()
        frames = frames[:-2] + [np.ones((h, w), np.uint8)]
    for i, fr in enumerate(frames):
        yield fr, (0.5 if i in (0, len(frames) - 1) else delay)


# ── Registry ──────────────────────────────────────────────────────

STYLES = [["dither", "Dithered (gradients)"], ["solid", "Solid"],
          ["contour", "Contour lines"], ["invert", "Inverted"]]


def _style(default="dither"):
    return {"id": "style", "label": "Render", "type": "select",
            "options": STYLES, "default": default}


def _dur(default=30):
    return {"id": "duration", "label": "Duration (s)", "type": "range",
            "min": 5, "max": 180, "step": 5, "default": default}


def _speed(default=1.0):
    return {"id": "speed", "label": "Speed", "type": "range",
            "min": 0.2, "max": 3.0, "step": 0.1, "default": default}


def _frame(default=0.1):
    return {"id": "delay", "label": "Frame time (s)", "type": "range",
            "min": 0.05, "max": 0.3, "step": 0.01, "default": default}


def _rng(id_, label, mn, mx, step, default):
    return {"id": id_, "label": label, "type": "range",
            "min": mn, "max": mx, "step": step, "default": default}


def _sel(id_, label, options, default):
    return {"id": id_, "label": label, "type": "select",
            "options": options, "default": default}


GENERATIVE = {
    # waves
    "plasma":       (anim_plasma, "Plasma", "waves",
                     [_dur(), _speed(), _rng("scale", "Scale", 0.4, 3, 0.1, 1.0), _style(), _frame()]),
    "interference": (anim_interference, "Interference", "waves",
                     [_dur(), _speed(), _rng("sources", "Sources", 1, 5, 1, 3),
                      _rng("wavelength", "Wavelength", 4, 20, 1, 8), _style("solid"), _frame()]),
    "ocean":        (anim_ocean, "Ocean Swell", "waves",
                     [_dur(), _speed(), _rng("swell", "Swell", 0.2, 2.0, 0.1, 1.0),
                      _rng("level", "Sea Level", 0.2, 0.8, 0.05, 0.5), _style(), _frame()]),
    "wave_tank":    (anim_wave_tank, "Wave Tank", "waves",
                     [_dur(40), _rng("drops", "Drops / sec", 0.2, 5, 0.1, 1.0),
                      _rng("damping", "Persistence", 0.9, 0.995, 0.005, 0.97), _style(), _frame()]),
    "topography":   (anim_topography, "Topography", "waves",
                     [_dur(), _speed(), _rng("bands", "Bands", 2, 12, 1, 6), _style("contour"), _frame()]),
    # geometric
    "tunnel":       (anim_tunnel, "Tunnel", "geometric",
                     [_dur(), _speed(0.6), _rng("segments", "Segments", 2, 16, 1, 8),
                      _rng("twist", "Twist", -2, 2, 0.1, 0.5), _style("solid"), _frame()]),
    "spiral":       (anim_spiral, "Spiral", "geometric",
                     [_dur(), _speed(), _rng("arms", "Arms", 1, 8, 1, 3),
                      _rng("tightness", "Tightness", 0, 10, 0.5, 4.0), _style("solid"), _frame()]),
    "kaleidoscope": (anim_kaleidoscope, "Kaleidoscope", "geometric",
                     [_dur(), _speed(), _rng("wedges", "Wedges", 2, 12, 1, 6), _style("solid"), _frame()]),
    "moire":        (anim_moire, "Moiré", "geometric",
                     [_dur(), _speed(0.6), _rng("period", "Period", 4, 16, 1, 8),
                      _sel("pattern", "Pattern", [["rings", "Rings"], ["lines", "Lines"]], "rings"), _frame()]),
    "lissajous":    (anim_lissajous, "Lissajous", "geometric",
                     [_dur(), _speed(), _rng("ratio_a", "Ratio A", 1, 7, 1, 3),
                      _rng("ratio_b", "Ratio B", 1, 7, 1, 2),
                      _rng("trails", "Trails", 0, 0.95, 0.05, 0.75), _frame()]),
    "polyhedron":   (anim_polyhedron, "3D Shape", "geometric",
                     [_dur(), _speed(),
                      _sel("shape", "Shape", [["tesseract", "Tesseract (4D)"], ["cube", "Cube"],
                                              ["octahedron", "Octahedron"]], "tesseract"),
                      _rng("trails", "Trails", 0, 0.9, 0.05, 0.0), _frame()]),
    # washes
    "wash":         (anim_wash, "Wash", "washes",
                     [_sel("shape", "Shape", WASH_SHAPES, "linear"),
                      _sel("mode", "Mode", [["in_out", "Fill then clear"], ["in", "Fill"],
                                            ["out", "Clear"]], "in_out"),
                      _rng("angle", "Angle (linear)", 0, 360, 15, 0),
                      _rng("softness", "Softness", 1, 40, 1, 14),
                      _rng("sweep", "Sweep (s)", 0.5, 8, 0.5, 2.5),
                      _rng("hold", "Hold (s)", 0, 5, 0.1, 0.6), _style(), _frame()]),
    "breathe":      (anim_breathe, "Breathe", "washes",
                     [_dur(), _rng("period", "Period (s)", 2, 20, 0.5, 6.0),
                      _rng("depth", "Depth", 0.2, 1.0, 0.05, 1.0), _frame()]),
    "aurora":       (anim_aurora, "Aurora", "washes", [_dur(), _speed(), _frame()]),
    # explosions
    "explosion":    (anim_explosion, "Explosion", "explosions",
                     [_rng("count", "Blasts", 1, 10, 1, 3), _rng("power", "Power", 0.5, 2.0, 0.1, 1.0),
                      _rng("debris", "Debris", 20, 250, 10, 90),
                      _rng("pause", "Pause (s)", 0, 3, 0.1, 0.8), _style(), _frame()]),
    "supernova":    (anim_supernova, "Supernova", "explosions",
                     [_rng("count", "Cycles", 1, 5, 1, 2), _rng("power", "Power", 0.5, 2.0, 0.1, 1.2),
                      _style(), _frame()]),
    "fireworks_show": (anim_fireworks_show, "Fireworks Show", "explosions",
                     [_dur(), _rng("rate", "Launch Rate", 0.2, 3, 0.1, 0.8), _style(), _frame()]),
    "shatter":      (anim_shatter, "Shatter", "explosions",
                     [_rng("tile", "Shard Size", 3, 14, 1, 6),
                      _sel("direction", "Direction", [["shatter", "Shatter"], ["assemble", "Assemble"]],
                           "shatter"), _frame()]),
}
