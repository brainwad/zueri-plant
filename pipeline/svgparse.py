"""Parses the SVG written by `pdftocairo -svg` into flat vector features.

Coordinates stay in PDF page space (points, y pointing down, origin top left).
Feature tuples: (kind, coords, style) where
  kind   'F' filled polygon (coords: list of rings), 'L' stroked polyline
         (coords: list of lines), 'G' text glyph (like 'F')
  coords list of flat [x0, y0, x1, y1, ...] lists
  style  dict: c (hex colour), a (alpha), w (stroke width, points)
Clip paths are applied (exactly for convex clips, by centre test otherwise);
dash patterns are expanded into separate line pieces.
"""
import base64
import io
import math
import re
import xml.etree.ElementTree as ET

import cairo
import gi
import numpy as np

gi.require_version('GdkPixbuf', '2.0')
from gi.repository import GdkPixbuf  # pylint: disable=g-import-not-at-top

XL = '{http://www.w3.org/1999/xlink}href'
NUM = re.compile(r'[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?|[MLCZmlczHhVvQq]')
IDENT = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_STENCIL_CACHE = {}


def mmul(m, n):
  """Returns the matrix applying m first, then n (SVG matrix(a b c d e f))."""
  a, b, c, d, e, f = m
  A, B, C, D, E, F = n
  return (a * A + b * C, a * B + b * D, c * A + d * C, c * B + d * D,
          e * A + f * C + E, e * B + f * D + F)


def parse_transform(s):
  m = IDENT
  if not s:
    return m
  for fn, args in re.findall(r'(\w+)\s*\(([^)]*)\)', s):
    v = [float(x) for x in re.findall(r'[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?', args)]
    if fn == 'matrix':
      t = tuple(v)
    elif fn == 'translate':
      t = (1, 0, 0, 1, v[0], v[1] if len(v) > 1 else 0)
    elif fn == 'scale':
      t = (v[0], 0, 0, v[1] if len(v) > 1 else v[0], 0, 0)
    elif fn == 'rotate':
      r = math.radians(v[0])
      t = (math.cos(r), math.sin(r), -math.sin(r), math.cos(r), 0, 0)
    else:
      continue
    m = mmul(t, m)
  return m


def flatten_d(d, tol=0.3):
  """Returns subpaths [(closed, [x, y, ...]), ...] of an SVG path (absolute M/L/C/Z only)."""
  toks = NUM.findall(d)
  out = []
  cur = None
  i = 0
  n = len(toks)
  cmd = None
  while i < n:
    t = toks[i]
    if t.isalpha():
      cmd = t
      i += 1
      if cmd in 'Zz':
        if cur and len(cur) >= 2:
          out.append((True, cur))
        cur = None
      continue
    if cur is None and cmd != 'M':
      cmd = 'M'
    if cmd == 'M':
      if cur and len(cur) >= 4:
        out.append((False, cur))
      cur = [float(toks[i]), float(toks[i + 1])]
      i += 2
      cmd = 'L'
    elif cmd == 'L':
      cur.extend((float(toks[i]), float(toks[i + 1])))
      i += 2
    elif cmd == 'C':
      x0, y0 = cur[-2], cur[-1]
      x1, y1, x2, y2, x3, y3 = (float(v) for v in toks[i:i + 6])
      i += 6
      ln = (math.hypot(x1 - x0, y1 - y0) + math.hypot(x2 - x1, y2 - y1) +
            math.hypot(x3 - x2, y3 - y2))
      k = max(1, min(32, int(math.sqrt(ln / tol))))
      for j in range(1, k + 1):
        u = j / k
        v = 1 - u
        cur.extend((v * v * v * x0 + 3 * v * v * u * x1 + 3 * v * u * u * x2 + u * u * u * x3,
                    v * v * v * y0 + 3 * v * v * u * y1 + 3 * v * u * u * y2 + u * u * u * y3))
    else:  # unsupported command; skip a number
      i += 1
  if cur and len(cur) >= 4:
    out.append((False, cur))
  return out


def xform(pts, m):
  a, b, c, d, e, f = m
  if m == IDENT:
    return pts
  out = [0.0] * len(pts)
  for k in range(0, len(pts), 2):
    x, y = pts[k], pts[k + 1]
    out[k] = a * x + c * y + e
    out[k + 1] = b * x + d * y + f
  return out


def parse_color(s):
  if not s or s == 'none' or s.startswith('url('):
    return None
  m = re.match(r'rgb\(\s*([\d.]+)%,\s*([\d.]+)%,\s*([\d.]+)%\)', s)
  if m:
    return '#%02x%02x%02x' % tuple(int(round(float(v) * 2.55)) for v in m.groups())
  m = re.match(r'rgb\(\s*(\d+),\s*(\d+),\s*(\d+)\)', s)
  if m:
    return '#%02x%02x%02x' % tuple(int(v) for v in m.groups())
  if s.startswith('#'):
    return s if len(s) == 7 else '#' + ''.join(ch * 2 for ch in s[1:4])
  return {'black': '#000000', 'white': '#ffffff'}.get(s, '#000000')


def bbox(pts):
  xs = pts[0::2]
  ys = pts[1::2]
  return min(xs), min(ys), max(xs), max(ys)


# ---------------------------------------------------------------- clipping


def signed_area(p):
  s = 0.0
  n = len(p) // 2
  for i in range(n):
    j = (i + 1) % n
    s += p[2 * i] * p[2 * j + 1] - p[2 * j] * p[2 * i + 1]
  return s / 2


def is_convex(p):
  n = len(p) // 2
  if n < 3:
    return False
  sign = 0
  for i in range(n):
    x0, y0 = p[2 * i], p[2 * i + 1]
    x1, y1 = p[2 * ((i + 1) % n)], p[2 * ((i + 1) % n) + 1]
    x2, y2 = p[2 * ((i + 2) % n)], p[2 * ((i + 2) % n) + 1]
    cr = (x1 - x0) * (y2 - y1) - (y1 - y0) * (x2 - x1)
    if abs(cr) < 1e-9:
      continue
    s = 1 if cr > 0 else -1
    if sign and s != sign:
      return False
    sign = s
  return True


def dedup_ring(p):
  out = []
  for k in range(0, len(p), 2):
    if out and abs(out[-2] - p[k]) < 1e-6 and abs(out[-1] - p[k + 1]) < 1e-6:
      continue
    out.extend((p[k], p[k + 1]))
  if len(out) >= 4 and abs(out[0] - out[-2]) < 1e-6 and abs(out[1] - out[-1]) < 1e-6:
    out = out[:-2]
  return out


class Clip:
  """A clip region: convex polygon (exact clipping) or general polygon (centre test)."""

  def __init__(self, rings):
    self.rings = [dedup_ring(r) for r in rings if len(r) >= 6]
    self.rings = [r for r in self.rings if len(r) >= 6]
    pts = [v for r in self.rings for v in r]
    self.bb = bbox(pts) if pts else (0, 0, 0, 0)
    self.convex = None
    if len(self.rings) == 1 and is_convex(self.rings[0]):
      r = self.rings[0]
      if signed_area(r) < 0:  # make counter-clockwise (in y-down space: any fixed orientation)
        r = [v for k in range(len(r) - 2, -2, -2) for v in (r[k], r[k + 1])]
      self.convex = r
    self.is_rect = False
    if self.convex and len(self.convex) == 8:
      xs = set(round(v, 3) for v in self.convex[0::2])
      ys = set(round(v, 3) for v in self.convex[1::2])
      self.is_rect = len(xs) == 2 and len(ys) == 2

  def contains_bbox(self, bb):
    if not self.is_rect:
      return False
    return (bb[0] >= self.bb[0] and bb[1] >= self.bb[1] and bb[2] <= self.bb[2] and
            bb[3] <= self.bb[3])

  def disjoint_bbox(self, bb):
    return bb[2] < self.bb[0] or bb[0] > self.bb[2] or bb[3] < self.bb[1] or bb[1] > self.bb[3]

  def inside_pt(self, x, y):
    c = False
    for r in self.rings:
      n = len(r) // 2
      j = n - 1
      for i in range(n):
        xi, yi, xj, yj = r[2 * i], r[2 * i + 1], r[2 * j], r[2 * j + 1]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi + 1e-300) + xi:
          c = not c
        j = i
    return c

  def _edges(self):
    r = self.convex
    n = len(r) // 2
    for i in range(n):
      j = (i + 1) % n
      yield r[2 * i], r[2 * i + 1], r[2 * j], r[2 * j + 1]

  def clip_poly(self, p):
    """Sutherland-Hodgman against the convex clip."""
    for ax, ay, bx, by in self._edges():
      if len(p) < 6:
        return []
      out = []
      n = len(p) // 2

      def side(x, y):
        return (bx - ax) * (y - ay) - (by - ay) * (x - ax)

      px, py = p[-2], p[-1]
      ps = side(px, py)
      for k in range(n):
        cx, cy = p[2 * k], p[2 * k + 1]
        cs = side(cx, cy)
        if cs >= 0:
          if ps < 0:
            t = ps / (ps - cs)
            out.extend((px + t * (cx - px), py + t * (cy - py)))
          out.extend((cx, cy))
        elif ps >= 0:
          t = ps / (ps - cs)
          out.extend((px + t * (cx - px), py + t * (cy - py)))
        px, py, ps = cx, cy, cs
      p = out
    return p if len(p) >= 6 else []

  def clip_line(self, p):
    """Cyrus-Beck clipping of a polyline; returns a list of polylines."""
    edges = list(self._edges())
    res = []
    cur = None
    for k in range(0, len(p) - 2, 2):
      x0, y0, x1, y1 = p[k], p[k + 1], p[k + 2], p[k + 3]
      t0, t1 = 0.0, 1.0
      dx, dy = x1 - x0, y1 - y0
      ok = True
      for ax, ay, bx, by in edges:
        # inside: (b-a) x (p-a) >= 0
        ex, ey = bx - ax, by - ay
        num = ex * (y0 - ay) - ey * (x0 - ax)
        den = ex * dy - ey * dx
        if abs(den) < 1e-12:
          if num < 0:
            ok = False
            break
          continue
        t = -num / den
        if den > 0:
          t0 = max(t0, t)
        else:
          t1 = min(t1, t)
        if t0 > t1:
          ok = False
          break
      if not ok:
        if cur:
          res.append(cur)
          cur = None
        continue
      sx, sy = x0 + t0 * dx, y0 + t0 * dy
      ex_, ey_ = x0 + t1 * dx, y0 + t1 * dy
      if cur and t0 == 0.0:
        cur.extend((ex_, ey_))
      else:
        if cur:
          res.append(cur)
        cur = [sx, sy, ex_, ey_]
      if t1 < 1.0:
        res.append(cur)
        cur = None
    if cur:
      res.append(cur)
    return res


  def clip_line_general(self, p):
    """Clips a polyline against arbitrary (even-odd) clip rings; returns polylines."""
    if not hasattr(self, '_edges_np'):
      import numpy as np  # pylint: disable=g-import-not-at-top
      e = []
      for r in self.rings:
        a = np.asarray(r, dtype=float).reshape(-1, 2)
        e.append(np.hstack([a, np.roll(a, -1, axis=0)]))
      self._np = np
      self._edges_np = np.concatenate(e)
    np = self._np
    ed = self._edges_np
    res = []
    cur = None
    for k in range(0, len(p) - 2, 2):
      x0, y0, x1, y1 = p[k], p[k + 1], p[k + 2], p[k + 3]
      dx, dy = x1 - x0, y1 - y0
      ex, ey = ed[:, 2] - ed[:, 0], ed[:, 3] - ed[:, 1]
      den = dx * ey - dy * ex
      ok = np.abs(den) > 1e-12
      with np.errstate(divide='ignore', invalid='ignore'):
        t = ((ed[:, 0] - x0) * ey - (ed[:, 1] - y0) * ex) / den
        u = ((ed[:, 0] - x0) * dy - (ed[:, 1] - y0) * dx) / den
      ts = np.sort(t[ok & (t > 0) & (t < 1) & (u >= 0) & (u <= 1)])
      ts = [0.0] + ts.tolist() + [1.0]
      for t0, t1 in zip(ts[:-1], ts[1:]):
        if t1 - t0 < 1e-9:
          continue
        tm = (t0 + t1) / 2
        if self.inside_pt(x0 + tm * dx, y0 + tm * dy):
          sx, sy, qx, qy = x0 + t0 * dx, y0 + t0 * dy, x0 + t1 * dx, y0 + t1 * dy
          if cur and abs(cur[-2] - sx) < 1e-9 and abs(cur[-1] - sy) < 1e-9:
            cur.extend((qx, qy))
          else:
            if cur:
              res.append(cur)
            cur = [sx, sy, qx, qy]
        elif cur:
          res.append(cur)
          cur = None
    if cur:
      res.append(cur)
    return res


  def clip_poly_general(self, p):
    """Clips a polygon against a non-convex or multi-ring clip path; returns a list of rings."""
    pb = bbox(p)
    if self.disjoint_bbox(pb):
      return []
    if not hasattr(self, '_ed_bb'):
      if not hasattr(self, '_edges_np'):
        e = []
        for r in self.rings:
          a = np.asarray(r, dtype=float).reshape(-1, 2)
          e.append(np.hstack([a, np.roll(a, -1, axis=0)]))
        self._np = np
        self._edges_np = np.concatenate(e) if e else np.zeros((0, 4))
      if len(self._edges_np):
        ed = self._edges_np
        self._ed_bb = np.column_stack([
            np.minimum(ed[:, 0], ed[:, 2]),
            np.minimum(ed[:, 1], ed[:, 3]),
            np.maximum(ed[:, 0], ed[:, 2]),
            np.maximum(ed[:, 1], ed[:, 3]),
        ])
      else:
        self._ed_bb = np.zeros((0, 4))
    eb = self._ed_bb
    near = ((eb[:, 2] >= pb[0]) & (eb[:, 0] <= pb[2]) &
            (eb[:, 3] >= pb[1]) & (eb[:, 1] <= pb[3]))
    if not near.any():
      return [p] if self.inside_pt(p[0], p[1]) else []
    c_cl = Clip([p])
    if c_cl.convex is not None:
      if c_cl.contains_bbox(self.bb):
        return list(self.rings)
      out = []
      for r in self.rings:
        if not c_cl.disjoint_bbox(bbox(r)):
          q = c_cl.clip_poly(r)
          if q and abs(signed_area(q)) > 1e-6:
            out.append(q)
      return out
    if all(self.inside_pt(p[k], p[k + 1]) for k in range(0, len(p), 2)):
      return [p]
    return [p] if self.inside_pt((pb[0] + pb[2]) / 2, (pb[1] + pb[3]) / 2) else []


def apply_clips(kind, coords, clips):
  for cl in clips:
    if not coords:
      return coords
    pts = [v for c in coords for v in c]
    bb = bbox(pts)
    if cl.contains_bbox(bb):
      continue
    if cl.disjoint_bbox(bb):
      return []
    if cl.convex is None and kind == 'L' and cl.rings:
      coords = [q for c in coords for q in cl.clip_line_general(c)]
      continue
    if cl.convex is None and kind == 'F' and cl.rings:
      coords = [q for c in coords for q in cl.clip_poly_general(c)]
      continue
    if cl.convex is None or kind == 'G':
      if not cl.inside_pt((bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2):
        return []
      continue
    if kind == 'L':
      coords = [q for c in coords for q in cl.clip_line(c)]
    else:
      coords = [q for q in (cl.clip_poly(c) for c in coords) if q]
  return coords


# ---------------------------------------------------------------- dashes


def dash_line(p, pattern, offset):
  total = sum(pattern)
  if total <= 0:
    return [p]
  out = []
  idx = 0
  rem = pattern[0]
  on = True
  off = offset % total
  while off > 0:
    if off >= rem:
      off -= rem
      idx = (idx + 1) % len(pattern)
      rem = pattern[idx]
      on = not on
    else:
      rem -= off
      off = 0
  cur = [p[0], p[1]] if on else None
  for k in range(0, len(p) - 2, 2):
    x0, y0, x1, y1 = p[k], p[k + 1], p[k + 2], p[k + 3]
    seg = math.hypot(x1 - x0, y1 - y0)
    pos = 0.0
    while seg - pos > rem:
      pos += rem
      t = pos / seg
      x, y = x0 + t * (x1 - x0), y0 + t * (y1 - y0)
      if on:
        cur.extend((x, y))
        out.append(cur)
        cur = None
      else:
        cur = [x, y]
      on = not on
      idx = (idx + 1) % len(pattern)
      rem = pattern[idx]
    rem -= seg - pos
    if on:
      cur.extend((x1, y1))
  if on and cur and len(cur) >= 4:
    out.append(cur)
  return out


# ---------------------------------------------------------------- mask stencils


def _rdp_open(pts, eps):
  """Simplifies an open polyline [(x, y), ...] with Ramer-Douglas-Peucker."""
  if len(pts) <= 2:
    return pts
  keep = [False] * len(pts)
  keep[0] = keep[-1] = True
  stack = [(0, len(pts) - 1)]
  eps2 = eps * eps
  while stack:
    i, j = stack.pop()
    if j - i <= 1:
      continue
    x0, y0 = pts[i]
    x1, y1 = pts[j]
    dx, dy = x1 - x0, y1 - y0
    l2 = dx * dx + dy * dy
    max_d2 = -1.0
    max_k = i
    for k in range(i + 1, j):
      px, py = pts[k]
      if l2 == 0:
        d2 = (px - x0) ** 2 + (py - y0) ** 2
      else:
        t = max(0.0, min(1.0, ((px - x0) * dx + (py - y0) * dy) / l2))
        d2 = (px - (x0 + t * dx)) ** 2 + (py - (y0 + t * dy)) ** 2
      if d2 > max_d2:
        max_d2 = d2
        max_k = k
    if max_d2 > eps2:
      keep[max_k] = True
      stack.append((i, max_k))
      stack.append((max_k, j))
  return [p for p, k in zip(pts, keep) if k]


def _rdp_closed(pts, eps):
  """Simplifies a closed ring [(x, y), ...] (pts[0] == pts[-1]) into >= 3 vertices."""
  if len(pts) <= 5:
    return pts[:-1]
  x0, y0 = pts[0]
  i2 = max(range(1, len(pts) - 1), key=lambda i: (pts[i][0] - x0) ** 2 + (pts[i][1] - y0) ** 2)
  if (pts[i2][0] - x0) ** 2 + (pts[i2][1] - y0) ** 2 == 0:
    i2 = len(pts) // 2
  r1 = _rdp_open(pts[:i2 + 1], eps)
  r2 = _rdp_open(pts[i2:], eps)
  res = r1[:-1] + r2[:-1]
  return res if len(res) >= 3 else pts[:-1]


def _trace_mask_contours(mask_bool, eps=0.85):
  """Traces 1-pixel grid boundary contours of a boolean mask into flat [x0, y0, ...] rings."""
  p = np.pad(mask_bool, 1, constant_values=False)
  fg = p[1:-1, 1:-1]
  adj = {}
  # Top edges: (x, y) -> (x + 1, y)
  ys, xs = np.nonzero(fg & ~p[:-2, 1:-1])
  for y, x in zip(ys.tolist(), xs.tolist()):
    adj.setdefault((x, y), []).append((x + 1, y))
  # Bottom edges: (x + 1, y + 1) -> (x, y + 1)
  ys, xs = np.nonzero(fg & ~p[2:, 1:-1])
  for y, x in zip(ys.tolist(), xs.tolist()):
    adj.setdefault((x + 1, y + 1), []).append((x, y + 1))
  # Left edges: (x, y + 1) -> (x, y)
  ys, xs = np.nonzero(fg & ~p[1:-1, :-2])
  for y, x in zip(ys.tolist(), xs.tolist()):
    adj.setdefault((x, y + 1), []).append((x, y))
  # Right edges: (x + 1, y) -> (x + 1, y + 1)
  ys, xs = np.nonzero(fg & ~p[1:-1, 2:])
  for y, x in zip(ys.tolist(), xs.tolist()):
    adj.setdefault((x + 1, y), []).append((x + 1, y + 1))

  rings = []
  while adj:
    start = next(iter(adj))
    nxt_list = adj[start]
    curr = nxt_list.pop()
    if not nxt_list:
      del adj[start]
    loop = [start, curr]
    prev = start
    while curr != start:
      nxt = adj.get(curr)
      if not nxt:
        break
      if len(nxt) == 1:
        nx = nxt.pop()
        del adj[curr]
      else:
        dx, dy = curr[0] - prev[0], curr[1] - prev[1]
        pref = (curr[0] - dy, curr[1] + dx)
        if pref in nxt:
          nxt.remove(pref)
          nx = pref
        else:
          nx = nxt.pop()
      prev, curr = curr, nx
      loop.append(curr)
    if len(loop) >= 5 and loop[0] == loop[-1]:
      simp = _rdp_closed(loop, eps)
      if len(simp) >= 3:
        rings.append([float(v) for pt in simp for v in pt])
  return rings


def _decode_uri(uri):
  """Decodes a data:image/*;base64 URI into an (H, W, 3) uint8 RGB array, or None."""
  head, b64 = uri.split(',', 1)
  raw = base64.b64decode(b64)
  if 'image/png' in head:
    s = cairo.ImageSurface.create_from_png(io.BytesIO(raw))
    h, w, st = s.get_height(), s.get_width(), s.get_stride()
    if h * w > 40_000_000:
      return None
    buf = np.frombuffer(s.get_data(), dtype=np.uint8)
    if s.get_format() == cairo.FORMAT_A8:
      g = buf.reshape(h, st)[:, :w]
      return np.stack([g, g, g], axis=-1)
    return buf.reshape(h, st // 4, 4)[:, :w, [2, 1, 0]].copy()
  loader = GdkPixbuf.PixbufLoader.new()
  loader.write(raw)
  loader.close()
  pb = loader.get_pixbuf()
  h, w, ch, rs = pb.get_height(), pb.get_width(), pb.get_n_channels(), pb.get_rowstride()
  if h * w > 40_000_000:
    return None
  buf = np.frombuffer(pb.get_pixels(), dtype=np.uint8).reshape(h, rs)[:, :w * ch].reshape(h, w, ch)
  return buf[:, :, :3].copy()


def _decode_stencil(msrc_uri, isrc_uri):
  """Returns (hex_color, alpha, rings) if (msrc_uri, isrc_uri) is a plan-colored CAD stencil."""
  if not (msrc_uri.startswith('data:image/') and isrc_uri.startswith('data:image/')):
    return None
  key = (hash(msrc_uri), len(msrc_uri), hash(isrc_uri), len(isrc_uri))
  if key in _STENCIL_CACHE:
    return _STENCIL_CACHE[key]
  if len(_STENCIL_CACHE) >= 512:
    _STENCIL_CACHE.clear()
  try:
    m_arr = _decode_uri(msrc_uri)
    i_arr = _decode_uri(isrc_uri)
  except Exception:  # pylint: disable=broad-except
    _STENCIL_CACHE[key] = None
    return None
  if m_arr is None or i_arr is None or m_arr.shape[:2] != i_arr.shape[:2]:
    _STENCIL_CACHE[key] = None
    return None
  m_val = m_arr[:, :, 0]
  max_m = int(m_val.max())
  if max_m == 0 or len(np.unique(m_val)) > 16:
    _STENCIL_CACHE[key] = None
    return None
  fg = m_val >= (max_m * 0.5)
  if not fg.any():
    _STENCIL_CACHE[key] = None
    return None
  p = np.pad(fg, 1, constant_values=False)
  fg_int = fg & p[:-2, 1:-1] & p[2:, 1:-1] & p[1:-1, :-2] & p[1:-1, 2:]
  rgb = i_arr[:, :, :3][fg_int if fg_int.any() else fg]
  if float(np.std(rgb, axis=0).max()) > 20.0:
    _STENCIL_CACHE[key] = None
    return None
  med = np.median(rgb, axis=0)
  if float(med.min()) >= 250.0:
    _STENCIL_CACHE[key] = None
    return None
  r, g, b = int(round(med[0])), int(round(med[1])), int(round(med[2]))
  if r >= 245 and g <= 8 and b <= 8:
    color = '#ff0000'
  elif abs(r - 0xd9) <= 2 and abs(g - 0xdd) <= 2 and abs(b - 0xb9) <= 3:
    color = '#d9ddb9'
  else:
    color = f'#{r:02x}{g:02x}{b:02x}'
  alpha = round(max_m / 255.0, 2)
  rings = _trace_mask_contours(fg)
  res = (color, alpha, rings) if rings else None
  _STENCIL_CACHE[key] = res
  return res


def _hex_to_rgb(c):
  return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)


# ---------------------------------------------------------------- main


def parse(path, tol=0.3, trace_masks=True):
  tree = ET.parse(path)
  root = tree.getroot()
  ns = root.tag[:root.tag.index('}') + 1] if root.tag.startswith('{') else ''
  glyphs = {}
  clipdefs = {}
  images = {}
  mask_alpha = {}
  mask_img = {}
  paints = {}
  filters = {}
  by_id = {}
  for defs in root.iter(ns + 'defs'):
    for el in defs.iter():
      tag = el.tag[len(ns):]
      i = el.get('id')
      if i:
        by_id[i] = el
      if tag == 'g' and i and i.startswith('glyph'):
        subs = []
        for pe in el.iter(ns + 'path'):
          subs += [c for _, c in flatten_d(pe.get('d', ''), tol / 2)]
        glyphs[i] = subs
      elif tag == 'clipPath' and i:
        rings = []
        for pe in el:
          ptag = pe.tag[len(ns):]
          m = parse_transform(pe.get('transform'))
          if ptag == 'path':
            rings += [xform(c, m) for _, c in flatten_d(pe.get('d', ''), tol)]
          elif ptag == 'rect':
            x, y = float(pe.get('x', 0)), float(pe.get('y', 0))
            w, h = float(pe.get('width', 0)), float(pe.get('height', 0))
            rings.append(xform([x, y, x + w, y, x + w, y + h, x, y + h], m))
        clipdefs[i] = rings
      elif tag == 'image' and i:
        images[i] = el.get(XL) or el.get('href') or ''
      elif tag in ('linearGradient', 'radialGradient') and i:
        rgbs = []
        ops = []
        for stp in el.iter(ns + 'stop'):
          sc = stp.get('stop-color')
          so = stp.get('stop-opacity')
          if stp.get('style'):
            for kv in stp.get('style').split(';'):
              if ':' in kv:
                k, v = kv.split(':', 1)
                k, v = k.strip(), v.strip()
                if k == 'stop-color':
                  sc = v
                elif k == 'stop-opacity':
                  so = v
          hc = parse_color(sc)
          if hc:
            rgbs.append(_hex_to_rgb(hc))
            ops.append(float(so) if so is not None else 1.0)
        if rgbs:
          mr = int(round(sum(x[0] for x in rgbs) / len(rgbs)))
          mg = int(round(sum(x[1] for x in rgbs) / len(rgbs)))
          mb = int(round(sum(x[2] for x in rgbs) / len(rgbs)))
          paints[i] = (f'#{mr:02x}{mg:02x}{mb:02x}', round(sum(ops) / len(ops), 3))
      elif tag == 'filter' and i:
        frefs = []
        for fe in el.iter(ns + 'feImage'):
          href = (fe.get(XL) or fe.get('href') or '')[1:]
          if href:
            frefs.append(href)
        if frefs:
          filters[i] = frefs
  for defs in root.iter(ns + 'defs'):
    for el in defs.iter(ns + 'pattern'):
      pid = el.get('id')
      if not pid:
        continue
      rgbs = []
      ops = []
      stack = [(el, 0)]
      while stack:
        cur, d = stack.pop()
        if d > 6:
          continue
        ctag = cur.tag[len(ns):]
        if ctag in ('rect', 'path'):
          fc = cur.get('fill')
          fo = cur.get('fill-opacity')
          if cur.get('style'):
            for kv in cur.get('style').split(';'):
              if ':' in kv:
                k, v = kv.split(':', 1)
                k, v = k.strip(), v.strip()
                if k == 'fill':
                  fc = v
                elif k == 'fill-opacity':
                  fo = v
          hc = parse_color(fc)
          if hc:
            rgbs.append(_hex_to_rgb(hc))
            ops.append(float(fo) if fo is not None else 1.0)
        elif ctag == 'image':
          uri = cur.get(XL) or cur.get('href') or ''
          if uri.startswith('data:image/'):
            try:
              arr = _decode_uri(uri)
              if arr is not None:
                rgbs.append((float(arr[:, :, 0].mean()), float(arr[:, :, 1].mean()), float(arr[:, :, 2].mean())))
                ops.append(1.0)
            except Exception:  # pylint: disable=broad-except
              pass
        elif ctag == 'use':
          href = (cur.get(XL) or cur.get('href') or '')[1:]
          if href in by_id:
            stack.append((by_id[href], d + 1))
        for ch in cur:
          stack.append((ch, d + 1))
      if rgbs:
        mr = int(round(sum(x[0] for x in rgbs) / len(rgbs)))
        mg = int(round(sum(x[1] for x in rgbs) / len(rgbs)))
        mb = int(round(sum(x[2] for x in rgbs) / len(rgbs)))
        paints[pid] = (f'#{mr:02x}{mg:02x}{mb:02x}', round(sum(ops) / len(ops), 3))
    for el in defs.iter(ns + 'mask'):
      mid = el.get('id')
      if not mid:
        continue
      uses = list(el.iter(ns + 'use'))
      if len(uses) == 1:
        iid = (uses[0].get(XL) or uses[0].get('href') or '')[1:]
        if iid in images:
          mask_img[mid] = images[iid]
        continue
      rects = list(el.iter(ns + 'rect'))
      if len(rects) == 1 and not uses:
        fo = rects[0].get('fill-opacity')
        if fo is None and rects[0].get('style'):
          for kv in rects[0].get('style').split(';'):
            if ':' in kv and kv.split(':', 1)[0].strip() == 'fill-opacity':
              fo = kv.split(':', 1)[1].strip()
        if fo is not None:
          mask_alpha[mid] = float(fo)
  feats = []
  last_fill = {'c': None, 'v': set()}

  def style_of(el, inh):
    st = dict(inh)
    st.pop('opacity', None)
    for k in ('fill', 'stroke', 'stroke-width', 'stroke-dasharray', 'stroke-dashoffset',
              'fill-opacity', 'stroke-opacity', 'opacity', 'fill-rule'):
      v = el.get(k)
      if v is not None:
        st[k] = v
    sa = el.get('style')
    if sa:
      for kv in sa.split(';'):
        if ':' in kv:
          k, v = kv.split(':', 1)
          st[k.strip()] = v.strip()
    return st

  def resolve_paint(val):
    if not val or val == 'none':
      return None, 1.0
    if val.startswith('url('):
      pid = val[val.find('#') + 1:val.rfind(')')]
      return paints.get(pid, (None, 1.0))
    return parse_color(val), 1.0

  def emit(kind, coords, color, alpha, width, clips, outline=False, evenodd=False):
    coords = apply_clips(kind, coords, clips)
    if coords:
      st = {'c': color, 'a': alpha, 'w': width}
      if outline:
        st['fo'] = 1  # stroke of a filled shape
      if evenodd:
        st['eo'] = 1
      if clips:
        # bounding box of the clip region (intersection of the nested clips), e.g. the map viewport
        bb = [max(c.bb[0] for c in clips), max(c.bb[1] for c in clips),
              min(c.bb[2] for c in clips), min(c.bb[3] for c in clips)]
        st['clip'] = tuple(round(v, 1) for v in bb)
      feats.append((kind, coords, st))

  def resolve_filter_groups(fid):
    out = []
    seen = set()

    def collect(gid):
      if gid in seen or gid not in groups:
        return
      seen.add(gid)
      g = groups[gid]
      flt = g.get('filter')
      if flt and '#' in flt:
        sub_fid = flt[flt.find('#') + 1:flt.rfind(')')]
        for target in filters.get(sub_fid, ()):
          collect(target)
        return
      ch_list = list(g)
      if ch_list and all(c.tag[len(ns):] == 'use' and ((c.get(XL) or c.get('href') or '')[1:]).startswith('compositing-group-') for c in ch_list):
        for c in ch_list:
          collect((c.get(XL) or c.get('href') or '')[1:])
        return
      out.append(g)

    for target in filters.get(fid, ()):
      collect(target)
    return out

  def walk(el, m, clips, inh, depth):
    tag = el.tag[len(ns):]
    if tag in ('defs', 'clipPath', 'mask', 'pattern', 'image', 'symbol', 'filter', 'linearGradient', 'radialGradient'):
      return
    m = mmul(parse_transform(el.get('transform')), m)
    cp = el.get('clip-path')
    if cp:
      cid = cp[cp.find('#') + 1:cp.rfind(')')]
      rings = clipdefs.get(cid)
      if rings is not None:
        # the clip path is expressed in the user space of the element that references it
        clips = clips + [Clip([xform(r, m) for r in rings])]
    st = style_of(el, inh)
    scale = math.sqrt(abs(m[0] * m[3] - m[1] * m[2]))
    op = float(inh.get('_op', 1.0)) * float(st.get('opacity', 1.0))
    flt = el.get('filter')
    if flt and '#' in flt and depth < 20:
      fid = flt[flt.find('#') + 1:flt.rfind(')')]
      if fid in filters:
        st['_op'] = op
        for fg in resolve_filter_groups(fid):
          walk(fg, m, clips, st, depth + 1)
        return
    mk = el.get('mask')
    if mk:
      mid = mk[mk.find('#') + 1:mk.rfind(')')]
      if mid in mask_alpha:
        op *= mask_alpha[mid]
      elif trace_masks and mid in mask_img:
        msrc_uri = mask_img[mid]
        for u in el.iter(ns + 'use'):
          iid = (u.get(XL) or u.get('href') or '')[1:]
          isrc_uri = images.get(iid)
          if not isrc_uri:
            continue
          res = _decode_stencil(msrc_uri, isrc_uri)
          if not res:
            continue
          color, alpha, raw_rings = res
          um = mmul(parse_transform(u.get('transform')),
                    (1, 0, 0, 1, float(u.get('x', 0)), float(u.get('y', 0))))
          mm = mmul(um, m)
          rings = [xform(c, mm) for c in raw_rings if len(c) >= 6]
          if rings:
            emit('F', rings, color, round(op * alpha, 3), 0, clips, evenodd=True)
        return
      else:
        return
    st['_op'] = op
    if tag == 'path' or tag == 'rect':
      if tag == 'path':
        subs = flatten_d(el.get('d', ''), tol / max(scale, 1e-9))
      else:
        x, y = float(el.get('x', 0)), float(el.get('y', 0))
        w, h = float(el.get('width', 0)), float(el.get('height', 0))
        subs = [(True, [x, y, x + w, y, x + w, y + h, x, y + h])]
      if not subs:
        return
      fill, fill_pa = resolve_paint(st.get('fill', 'black'))
      if fill:
        last_fill['c'] = fill
        last_fill['v'] = {(round(v[k] * 20), round(v[k + 1] * 20))
                          for _, c in subs for v in [xform(c, m)] for k in range(0, len(v), 2)}
        rings = [xform(c, m) for _, c in subs if len(c) >= 6]
        if rings:
          emit('F', rings, fill, round(op * float(st.get('fill-opacity', 1)) * fill_pa, 3), 0, clips,
               evenodd=(st.get('fill-rule') == 'evenodd'))
      stroke, stroke_pa = resolve_paint(st.get('stroke', 'none'))
      w = float(st.get('stroke-width', 1)) * scale
      if stroke and w <= 0.25 and (stroke == fill or (
          not fill and stroke == last_fill['c'] and
          all(any((rx + dx, ry + dy) in last_fill['v']
                  for dx in (-1, 0, 1) for dy in (-1, 0, 1))
              for _, c in subs for v in [xform(c, m)] for k in range(0, len(v), 2)
              for rx, ry in [(round(v[k] * 20), round(v[k + 1] * 20))]))):
        # hairline outline of a fill in its own colour (closes anti-aliasing seams between
        # mesh triangles); drawn above all fills it would stripe whatever covers the fill
        stroke = None
      if stroke:
        lines = []
        for closed, c in subs:
          c = xform(c, m)
          if closed:
            c = c + c[:2]
          lines.append(c)
        da = st.get('stroke-dasharray')
        if da and da != 'none':
          pat = [float(v) * scale for v in re.findall(r'[\d.]+', da)]
          if len(pat) % 2:
            pat = pat * 2
          if pat and sum(pat) > 0 and min(pat) >= 0:
            offs = float(st.get('stroke-dashoffset', 0)) * scale
            lines = [q for c in lines for q in dash_line(c, pat, offs)]
        lines = [c for c in lines if len(c) >= 4]
        if lines:
          emit('L', lines, stroke, round(op * float(st.get('stroke-opacity', 1)) * stroke_pa, 3), w, clips,
               outline=bool(fill))
    elif tag == 'use':
      href = el.get(XL) or el.get('href') or ''
      gid = href[1:]
      if gid in glyphs:
        mm = mmul((1, 0, 0, 1, float(el.get('x', 0)), float(el.get('y', 0))), m)
        fill, fill_pa = resolve_paint(st.get('fill', 'black'))
        if fill and glyphs[gid]:
          emit('G', [xform(c, mm) for c in glyphs[gid] if len(c) >= 6], fill,
               round(op * float(st.get('fill-opacity', 1)) * fill_pa, 3), 0, clips)
      elif gid in groups and depth < 20:
        # groups (transparency groups, forms) that cairo writes once into <defs>
        mm = mmul((1, 0, 0, 1, float(el.get('x', 0)), float(el.get('y', 0))), m)
        walk(groups[gid], mm, clips, st, depth + 1)
    elif tag in ('g', 'svg'):
      for ch in el:
        walk(ch, m, clips, st, depth)

  groups = {}
  for defs in root.iter(ns + 'defs'):
    for el in defs.iter():
      i = el.get('id')
      if i and el.tag[len(ns):] in ('g', 'path', 'rect') and not i.startswith('glyph'):
        groups[i] = el
  walk(root, IDENT, [], {}, 0)
  return feats
