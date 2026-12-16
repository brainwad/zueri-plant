"""Georeferencing of plan sheets against the cadastral survey.

A plan's base-data linework (page points) is matched against the boundaries of
the official land-cover polygons (LV95 metres):
  1. coarse search over all rotations with FFT cross-correlation (2 m raster),
  2. fine search around the best candidates (0.5 m raster, 0.2 degree steps),
  3. ICP refinement (similarity transform) against the exact polygon edges.
The result maps page coordinates (x right, y down, points) to LV95.
"""
import math
import time

import cairo
import numpy as np

import refdata

PT_PER_M_AT_1 = 72 / 0.0254  # points per metre of paper
GOOD_ENOUGH = 0.6            # stop searching once this share of linework matches


def sample_lines(polys, step):
  out = []
  for p in polys:
    a = np.asarray(p, dtype=np.float64).reshape(-1, 2)
    if len(a) < 2:
      continue
    d = a[1:] - a[:-1]
    ln = np.hypot(d[:, 0], d[:, 1])
    n = np.maximum(1, np.ceil(ln / step)).astype(np.int64)
    idx = np.repeat(np.arange(len(ln)), n)
    start = np.repeat(np.cumsum(n) - n, n)
    t = (np.arange(n.sum()) - start) / np.repeat(n, n)
    out.append(a[idx] + d[idx] * t[:, None])
    out.append(a[-1:])
  return np.concatenate(out) if out else np.zeros((0, 2))


def plan_polys(res):
  """Linework used for matching: base data if present, else existing situation, else all.

  Outlines of filled shapes are left out when there is enough stroked linework:
  CAD exports often triangulate solid hatches into many small filled pieces.
  """
  def lines(cats):
    strokes, outlines = [], []
    for c in cats:
      for kind, coords, st in res.get(c, []):
        if kind == 'G':
          continue
        for co in coords:
          if kind == 'F':
            outlines.append(co + co[:2])
          elif st.get('fo'):
            outlines.append(co)
          else:
            strokes.append(co)
    if sum(len(x) for x in strokes) > 4000:
      return strokes
    return strokes + outlines
  def extent(ls):
    a = np.concatenate([np.asarray(x, dtype=np.float64).reshape(-1, 2) for x in ls])
    return np.percentile(a, 95, axis=0) - np.percentile(a, 5, axis=0)
  full = None
  for cats in (['geoz'], ['geoz', 'bestand'], ['bestand'], ['plan', 'other'],
               [c for c in res if c != 'titel']):
    ls = lines(cats)
    npt = sum(len(x) for x in ls)
    if npt > 2000 or (cats == ['geoz'] and npt > 1000):
      # a layer covering a small part of the drawing only (e.g. a table, one building) is no base map
      if full is None:
        full = extent(lines([c for c in res if c != 'titel']))
      if (extent(ls) >= (0.25 if npt > 2000 else 0.5) * full).all():
        return ls
  return lines([c for c in res if c != 'titel'])


def rot(theta):
  c, s = math.cos(theta), math.sin(theta)
  return np.array([[c, -s], [s, c]])


def raster_rings(rings, box, resol):
  x0, y0, x1, y1 = box
  w = int(math.ceil((x1 - x0) / resol))
  h = int(math.ceil((y1 - y0) / resol))
  surf = cairo.ImageSurface(cairo.FORMAT_A8, w, h)
  ctx = cairo.Context(surf)
  ctx.set_line_width(1.0)
  ctx.set_source_rgba(0, 0, 0, 1)
  for k, r in enumerate(rings):
    px = (r[:, 0] - x0) / resol
    py = (y1 - r[:, 1]) / resol
    ctx.move_to(px[0], py[0])
    for i in range(1, len(px)):
      ctx.line_to(px[i], py[i])
    if k % 500 == 499:
      ctx.stroke()
  ctx.stroke()
  surf.flush()
  a = np.ndarray((h, surf.get_stride()), dtype=np.uint8, buffer=surf.get_data())[:, :w]
  return a.astype(np.float32) / 255.0


def box_blur(a, r):
  if r <= 0:
    return a
  for axis in (0, 1):
    c = np.cumsum(np.pad(a, [(r + 1, r) if ax == axis else (0, 0) for ax in (0, 1)]), axis=axis)
    if axis == 0:
      a = c[2 * r + 1:] - c[:-2 * r - 1]
    else:
      a = c[:, 2 * r + 1:] - c[:, :-2 * r - 1]
  return a / (2 * r + 1) ** 2


def correlate(av, box, resol, pts_m, thetas, blur=1):
  """Best translation per rotation. pts_m: plan points in metres (x right, y up).

  Score: share of plan points on (dilated) survey edges minus the local edge
  density around them, so that dense areas and empty margins do not win.
  """
  x0, y0, x1, y1 = box
  a = (box_blur(av, blur) > 0.02).astype(np.float32)
  a = a - box_blur(a, max(2, int(round(12 / resol))))
  ha, wa = a.shape
  ext = np.hypot(*(pts_m - pts_m.mean(0)).T).max() * 2 + 4 * resol  # any rotation fits
  np_ = int(math.ceil(ext / resol)) + 2
  sh = (int(2 ** math.ceil(math.log2(ha + np_))), int(2 ** math.ceil(math.log2(wa + np_))))
  fa = np.fft.rfft2(a, sh)
  ctr = pts_m.mean(0)
  out = []
  for th in thetas:
    q = (pts_m - ctr) @ rot(th).T
    qx0, qy1 = q[:, 0].min(), q[:, 1].max()
    col = ((q[:, 0] - qx0) / resol).astype(np.int64)
    row = ((qy1 - q[:, 1]) / resol).astype(np.int64)
    hp, wp = row.max() + 1, col.max() + 1
    p = np.bincount(row * wp + col, minlength=hp * wp).reshape(hp, wp).astype(np.float32)
    p = np.minimum(p, 4)  # limit the weight of dense hatching
    sc = np.fft.irfft2(fa * np.conj(np.fft.rfft2(p, sh)), sh) / p.sum()
    k = int(np.argmax(sc))
    dy, dx = divmod(k, sh[1])
    if dy > sh[0] - hp:
      dy -= sh[0]
    if dx > sh[1] - wp:
      dx -= sh[1]
    score = sc.flat[k]
    # translation such that E,N = R (p - ctr) + t
    t = np.array([x0 - qx0 + dx * resol, y1 - qy1 - dy * resol])
    out.append((float(score), th, t))
  return out


class SegGrid:
  """Nearest polygon edge lookup on a regular grid."""

  def __init__(self, rings, box, cell):
    segs = [np.hstack([r[:-1], r[1:]]) for r in rings if len(r) >= 2]
    self.segs = np.concatenate(segs) if segs else np.zeros((0, 4))
    self.box = box
    self.cell = cell
    x0, y0, x1, y1 = box
    self.w = int(math.ceil((x1 - x0) / cell)) + 1
    self.h = int(math.ceil((y1 - y0) / cell)) + 1
    self.grid = np.full(self.w * self.h, -1, dtype=np.int64)
    s = self.segs
    if len(s):
      ln = np.hypot(s[:, 2] - s[:, 0], s[:, 3] - s[:, 1])
      n = np.maximum(1, np.ceil(ln / (cell * 0.5))).astype(np.int64) + 1
      idx = np.repeat(np.arange(len(s)), n)
      start = np.repeat(np.cumsum(n) - n, n)
      t = (np.arange(n.sum()) - start) / np.repeat(n - 1, n)
      px = s[idx, 0] + (s[idx, 2] - s[idx, 0]) * t
      py = s[idx, 1] + (s[idx, 3] - s[idx, 1]) * t
      ci = ((px - x0) / cell).astype(np.int64)
      cj = ((py - y0) / cell).astype(np.int64)
      ok = (ci >= 0) & (ci < self.w) & (cj >= 0) & (cj < self.h)
      self.grid[cj[ok] * self.w + ci[ok]] = idx[ok]

  def nearest(self, q, k=3):
    x0, y0 = self.box[0], self.box[1]
    ci = np.floor((q[:, 0] - x0) / self.cell).astype(np.int64)
    cj = np.floor((q[:, 1] - y0) / self.cell).astype(np.int64)
    best_d = np.full(len(q), np.inf)
    best_p = np.zeros_like(q)
    for dj in range(-k, k + 1):
      for di in range(-k, k + 1):
        ii, jj = ci + di, cj + dj
        ok = (ii >= 0) & (ii < self.w) & (jj >= 0) & (jj < self.h)
        sid = np.full(len(q), -1, dtype=np.int64)
        sid[ok] = self.grid[jj[ok] * self.w + ii[ok]]
        m = sid >= 0
        if not m.any():
          continue
        s = self.segs[sid[m]]
        qa = q[m]
        dxs, dys = s[:, 2] - s[:, 0], s[:, 3] - s[:, 1]
        l2 = dxs * dxs + dys * dys + 1e-12
        t = np.clip(((qa[:, 0] - s[:, 0]) * dxs + (qa[:, 1] - s[:, 1]) * dys) / l2, 0, 1)
        px, py = s[:, 0] + t * dxs, s[:, 1] + t * dys
        d = np.hypot(qa[:, 0] - px, qa[:, 1] - py)
        upd = d < best_d[m]
        mi = np.nonzero(m)[0][upd]
        best_d[mi] = d[upd]
        best_p[mi, 0] = px[upd]
        best_p[mi, 1] = py[upd]
    return best_d, best_p


def similarity(src, dst):
  ms, md = src.mean(0), dst.mean(0)
  s, d = src - ms, dst - md
  a = (s[:, 0] * d[:, 0] + s[:, 1] * d[:, 1]).sum()
  b = (s[:, 0] * d[:, 1] - s[:, 1] * d[:, 0]).sum()
  th = math.atan2(b, a)
  sc = math.hypot(a, b) / (s * s).sum()
  r = sc * rot(th)
  return r, md - r @ ms


def icp(ref, pts, m, t, box):
  """pts: plan points in metres; m (2x2), t: initial transform. Returns (m, t, stats)."""
  rings = refdata.rings_in(ref, box)
  stats = {}
  for rad in (4.0, 2.5, 1.5, 1.0, 0.6, 0.4, 0.3, 0.3):
    grid = SegGrid(rings, box, max(0.15, rad / 3))
    q = pts @ m.T + t
    d, p = grid.nearest(q)
    ok = d < rad
    if ok.sum() < 50:
      return m, t, {'inl': 0.0, 'n': int(ok.sum())}
    m, t = similarity(pts[ok], p[ok])

  def residuals(m, t):
    d, _ = SegGrid(rings, box, 0.15).nearest(pts @ m.T + t)
    return d
  d = residuals(m, t)
  # final affine refinement: some CAD exports are slightly anisotropic
  ma, ta = m, t
  for rad in (0.4, 0.3, 0.2, 0.2, 0.15):
    dd, p = SegGrid(rings, box, 0.1).nearest(pts @ ma.T + ta, k=4)
    ok = dd < rad
    if ok.sum() < 50:
      break
    sol = np.linalg.lstsq(np.column_stack([pts[ok], np.ones(ok.sum())]), p[ok], rcond=None)[0]
    ma, ta = sol[:2].T, sol[2]
  sv = np.linalg.svd(ma, compute_uv=False)
  if sv[0] / sv[1] < 1.01 and np.linalg.det(ma) * np.linalg.det(m) > 0:
    da = residuals(ma, ta)
    if np.median(da[da < 0.5]) < np.median(d[d < 0.5]) if (da < 0.5).any() and (d < 0.5).any() else False:
      m, t, d = ma, ta, da
  q = pts @ m.T + t
  inside = (q[:, 0] > box[0]) & (q[:, 0] < box[2]) & (q[:, 1] > box[1]) & (q[:, 1] < box[3])
  stats['inl'] = float((d[inside] < 0.25).mean()) if inside.any() else 0.0
  stats['inl50'] = float((d[inside] < 0.5).mean()) if inside.any() else 0.0
  stats['med'] = float(np.median(d[inside][d[inside] < 0.5])) if (d[inside] < 0.5).any() else 9.0
  stats['n'] = int(inside.sum())
  return m, t, stats


def apply_affine(affine, xy):
  a, b, c, d, e, f = affine
  xy = np.asarray(xy, dtype=np.float64).reshape(-1, 2)
  return np.column_stack([a * xy[:, 0] + b * xy[:, 1] + c, d * xy[:, 0] + e * xy[:, 1] + f])


def match_dist(ref, affine, xy_page):
  """Distance (m) of page points to the nearest cadastral edge after georeferencing."""
  q = apply_affine(affine, xy_page)
  if not len(q):
    return np.zeros(0)
  box = (q[:, 0].min() - 5, q[:, 1].min() - 5, q[:, 0].max() + 5, q[:, 1].max() + 5)
  grid = SegGrid(refdata.rings_in(ref, box), box, 0.5)
  d, _ = grid.nearest(q, k=2)
  return d


def quality(st):
  """Match quality: share of linework on survey edges, discounted unless the residuals are tight.

  Correct matches have a median residual of a few centimetres among the points within 50 cm;
  wrong ones are near 25 cm (uniform).
  """
  inl = st.get('inl', 0)
  return inl if st.get('med', 9) <= 0.05 else inl * 0.5


def accepted(st):
  inl, med = st.get('inl', 0), st.get('med', 9)
  # a low share on survey edges is only trustworthy with enough matched linework: sheets with
  # little vector drawing (e.g. a raster base map) fit somewhere by chance
  if inl < 0.3 and inl * st.get('n', 0) < 2000:
    return False
  return ((med <= 0.04 and inl >= 0.15) or (med <= 0.05 and inl >= 0.25) or
          (inl >= 0.45 and med <= 0.1))


def register_anchored(ref, res, scale, anchors, log=print, slack=15.0, polys=None):
  """Registration constrained by survey numbers on the plan.

  anchors: [((x, y) page, (E, N) centre of the numbered parcel/building, half its extent in m)].
  Poses are searched only where the labels land within `slack` m of their objects; the result is
  returned with 'anchors_ok', the number of labels lying on their objects (bounding box + 2 m).
  polys: linework to match (default: plan_polys).
  """
  kpt = PT_PER_M_AT_1 / scale
  if polys is None:
    polys = plan_polys(res)
  big = [p for p in polys if len(p) >= 4 and
         math.hypot(max(p[0::2]) - min(p[0::2]), max(p[1::2]) - min(p[1::2])) > 2.0 * kpt]
  pts = sample_lines(big, 0.5 * kpt)
  if len(pts) < 200:
    return None
  pts_m = np.column_stack([pts[:, 0] / kpt, -pts[:, 1] / kpt])
  if len(pts_m) > 60000:
    pts_m = pts_m[np.random.default_rng(0).choice(len(pts_m), 60000, replace=False)]
  ctr = pts_m.mean(0)
  am = np.array([[a[0][0] / kpt, -a[0][1] / kpt] for a in anchors])
  bm = np.array([a[1] for a in anchors], dtype=np.float64)
  ext = np.array([a[2] for a in anchors])
  thetas = np.radians(np.arange(0, 360, 1.0))
  # labels lie anywhere in their objects: only far apart ones give the rotation
  if len(anchors) >= 2 and np.hypot(*(am - am.mean(0)).T).max() > 40:
    m, _ = similarity(am, bm)
    if 0.7 < math.sqrt(abs(np.linalg.det(m))) < 1.4:
      th0 = math.atan2(m[1, 0], m[0, 0])
      thetas = th0 + np.radians(np.arange(-45, 45.1, 1.0))
  rad = float(np.hypot(*(pts_m - ctr).T).max())
  c = bm.mean(0)
  box = (c[0] - rad - slack - 60, c[1] - rad - slack - 60, c[0] + rad + slack + 60, c[1] + rad + slack + 60)
  resol = 0.5
  a = (box_blur(raster_rings(refdata.rings_in(ref, box), box, resol), 1) > 0.02).astype(np.float32)
  a = a - box_blur(a, int(round(12 / resol)))
  ha, wa = a.shape
  np_ = int(math.ceil(2 * rad / resol)) + 4
  sh = (int(2 ** math.ceil(math.log2(ha + np_))), int(2 ** math.ceil(math.log2(wa + np_))))
  fa = np.fft.rfft2(a, sh)
  x0, y1 = box[0], box[3]
  cands = []
  for th in thetas:
    q = (pts_m - ctr) @ rot(th).T
    qx0, qy1 = q[:, 0].min(), q[:, 1].max()
    col = ((q[:, 0] - qx0) / resol).astype(np.int64)
    row = ((qy1 - q[:, 1]) / resol).astype(np.int64)
    hp, wp = row.max() + 1, col.max() + 1
    p = np.minimum(np.bincount(row * wp + col, minlength=hp * wp).reshape(hp, wp).astype(np.float32), 4)
    sc = np.fft.irfft2(fa * np.conj(np.fft.rfft2(p, sh)), sh) / p.sum()
    # translations that put the labels' centroid within `slack` of their objects' centroid
    te = bm.mean(0) - (am.mean(0) - ctr) @ rot(th).T
    dxe, dye = (te[0] - x0 + qx0) / resol, (y1 - qy1 - te[1]) / resol
    r = int(slack / resol)
    dxs = np.arange(int(dxe) - r, int(dxe) + r + 1)
    dys = np.arange(int(dye) - r, int(dye) + r + 1)
    win = sc[np.ix_(dys % sh[0], dxs % sh[1])]
    k = int(np.argmax(win))
    dy, dx = dys[k // len(dxs)], dxs[k % len(dxs)]
    cands.append((float(win.flat[k]), th, np.array([x0 - qx0 + dx * resol, y1 - qy1 - dy * resol])))
  cands.sort(key=lambda x: (int((np.abs((am - ctr) @ rot(x[1]).T + x[2] - bm) <= ext + 2).all(axis=1).sum()) < min(2, len(anchors)), -x[0]))
  # three or more labels that agree on a pose: start there too (the correlation peak within the
  # window may belong to another pose). Pairs of labels propose poses; the one most labels agree
  # with wins (some labels may belong to another panel or be misread).
  if len(anchors) >= 3:
    rng = np.random.default_rng(0)
    pairs = [(i, j) for i in range(len(am)) for j in range(i + 1, len(am))]
    if len(pairs) > 400:
      pairs = [pairs[k] for k in rng.choice(len(pairs), 400, replace=False)]
    top = None
    for i, j in pairs:
      if np.hypot(*(am[i] - am[j])) < 10:
        continue
      m, t = similarity(am[[i, j]], bm[[i, j]])
      if not 0.8 < math.sqrt(abs(np.linalg.det(m))) < 1.25:
        continue
      inl = (np.abs(am @ m.T + t - bm) <= ext + 2).all(axis=1)
      if top is None or inl.sum() > top.sum():
        top = inl
    if top is not None and top.sum() >= max(3, 0.3 * len(am)):
      m, t = similarity(am[top], bm[top])
      th = math.atan2(m[1, 0], m[0, 0])
      cands.insert(0, (None, th, bm[top].mean(0) - (am[top].mean(0) - ctr) @ rot(th).T))
  best = None
  done = []
  for sc, th, t in cands:
    if sc is not None:
      if any(abs(math.remainder(th - d, 2 * math.pi)) < math.radians(4) for d in done):
        continue
      done.append(th)
      if len(done) > 4:
        break
    pb = (pts_m - ctr) @ rot(th).T + t
    fb = (pb[:, 0].min() - 40, pb[:, 1].min() - 40, pb[:, 0].max() + 40, pb[:, 1].max() + 40)
    m0 = rot(th)
    q0 = am @ m0.T + (t - m0 @ ctr)
    ok0 = int((np.abs(q0 - bm) <= ext + 2).all(axis=1).sum())
    m, tt, st = icp(ref, pts_m, m0, t - m0 @ ctr, fb)
    sc_ratio = math.sqrt(abs(np.linalg.det(m)))
    q = am @ m.T + tt
    ok = int((np.abs(q - bm) <= ext + 2).all(axis=1).sum())
    log(f'    anchored 1:{scale} {"labels" if sc is None else f"{sc:.3f}"} th {math.degrees(th):.1f} -> inl {st.get("inl", 0):.3f} '
        f'inl50 {st.get("inl50", 0):.3f} med {st.get("med", 9):.3f} s {sc_ratio:.4f} labels {ok}/{len(anchors)} '
        f'(before icp {ok0})')
    if abs(sc_ratio - 1) > 0.03:
      continue
    key = (ok, quality(st))
    if best is None or key > best[0]:
      best = (key, m, tt, st, ok)
  if best is None:
    return None
  _, m, tt, st, ok = best
  a_, b_ = m[0, 0] / kpt, -m[0, 1] / kpt
  d_, e_ = m[1, 0] / kpt, -m[1, 1] / kpt
  return {'affine': [a_, b_, float(tt[0]), d_, e_, float(tt[1])], 'scale': scale, 'stats': st,
          'rotation_deg': math.degrees(math.atan2(m[1, 0], m[0, 0])),
          'scale_factor': math.sqrt(abs(np.linalg.det(m))), 'anchors_ok': ok, 'anchors_n': len(anchors)}


def register_dense(ref, res, scale, window, log=print, max_rad=60.0):
  """For small plans (a single collection point): a denser search in a small window.

  The coarse search keeps one translation per rotation, and ICP converges only within a few
  metres; a street-dominated drawing slides along the street. Here: several distinct correlation
  peaks per rotation, each refined over +-12 m / +-3 deg against a raster of survey edges (share of
  plan points within 25 cm), then ICP from the best ones.
  """
  kpt = PT_PER_M_AT_1 / scale
  polys = plan_polys(res)
  big = [p for p in polys if len(p) >= 4 and
         math.hypot(max(p[0::2]) - min(p[0::2]), max(p[1::2]) - min(p[1::2])) > 2.0 * kpt]
  pts = sample_lines(big, 0.5 * kpt)
  if len(pts) < 200:
    return None
  pts_m = np.column_stack([pts[:, 0] / kpt, -pts[:, 1] / kpt])
  if len(pts_m) > 20000:
    pts_m = pts_m[np.random.default_rng(0).choice(len(pts_m), 20000, replace=False)]
  ctr = pts_m.mean(0)
  rad = float(np.hypot(*(pts_m - ctr).T).max())
  if rad > max_rad:
    return None
  box = (window[0] - rad - 30, window[1] - rad - 30, window[2] + rad + 30, window[3] + rad + 30)
  rings = refdata.rings_in(ref, box)
  # correlation peaks
  resol = 0.5
  av = (box_blur(raster_rings(rings, box, resol), 1) > 0.02).astype(np.float32)
  ha, wa = av.shape
  np_ = int(math.ceil(2 * rad / resol)) + 4
  sh = (int(2 ** math.ceil(math.log2(ha + np_))), int(2 ** math.ceil(math.log2(wa + np_))))
  fa = np.fft.rfft2(av, sh)
  x0, y1 = box[0], box[3]
  cands = []
  for th in np.radians(np.arange(0, 360, 2.0)):
    q = (pts_m - ctr) @ rot(th).T
    qx0, qy1 = q[:, 0].min(), q[:, 1].max()
    col = ((q[:, 0] - qx0) / resol).astype(np.int64)
    row = ((qy1 - q[:, 1]) / resol).astype(np.int64)
    hp, wp = row.max() + 1, col.max() + 1
    pm = np.minimum(np.bincount(row * wp + col, minlength=hp * wp).reshape(hp, wp).astype(np.float32), 1)
    sc = np.fft.irfft2(fa * np.conj(np.fft.rfft2(pm, sh)), sh) / pm.sum()
    # plan centre within the window
    dxs = np.arange(int((window[0] - x0 + qx0) / resol), int((window[2] - x0 + qx0) / resol))
    dys = np.arange(int((y1 - qy1 - window[3]) / resol), int((y1 - qy1 - window[1]) / resol))
    wsc = sc[np.ix_(dys % sh[0], dxs % sh[1])]
    picked = []
    for k in np.argsort(wsc.ravel())[::-1][:400]:
      iy, ix = divmod(int(k), len(dxs))
      if any(abs(iy - a) < 6 and abs(ix - b) < 6 for a, b in picked):
        continue
      picked.append((iy, ix))
      cands.append((th, np.array([x0 - qx0 + dxs[ix] * resol, y1 - qy1 - dys[iy] * resol])))
      if len(picked) >= 12:
        break
  # survey edges grown by 25 cm, 10 cm raster
  fr = 0.1
  surf = cairo.ImageSurface(cairo.FORMAT_A8, int(math.ceil((box[2] - box[0]) / fr)), int(math.ceil((box[3] - box[1]) / fr)))
  cx = cairo.Context(surf)
  cx.set_line_width(0.5 / fr)
  for rg in rings:
    cx.move_to((rg[0, 0] - box[0]) / fr, (box[3] - rg[0, 1]) / fr)
    for v in rg[1:]:
      cx.line_to((v[0] - box[0]) / fr, (box[3] - v[1]) / fr)
    cx.stroke()
  surf.flush()
  mh, mw = surf.get_height(), surf.get_width()
  mask = np.ndarray((mh, surf.get_stride()), np.uint8, surf.get_data())[:, :mw] > 0

  def share(th, t):
    q = (pts_m - ctr) @ rot(th).T + t
    ix = ((q[:, 0] - box[0]) / fr).astype(np.int64)
    iy = ((box[3] - q[:, 1]) / fr).astype(np.int64)
    ok = (ix >= 0) & (ix < mw) & (iy >= 0) & (iy < mh)
    return float(mask[iy[ok], ix[ok]].sum()) / len(q)
  cands.sort(key=lambda c: -share(*c))
  refined = []
  offs = [(dx, dy) for dx in range(-12, 13) for dy in range(-12, 13)]
  for th, t in cands[:8]:
    top = max(((share(th + math.radians(dth), t + np.array(o)), th + math.radians(dth), t + np.array(o))
               for dth in (-3, -2, -1, 0, 1, 2, 3) for o in offs), key=lambda x: x[0])
    refined.append(top)
  refined.sort(key=lambda x: -x[0])
  best = None
  for _, th, t in refined[:5]:
    m0 = rot(th)
    m, tt, st = icp(ref, pts_m, m0, t - m0 @ ctr, box)
    if abs(math.sqrt(abs(np.linalg.det(m))) - 1) > 0.03:
      continue
    if best is None or quality(st) > quality(best[2]):
      best = (m, tt, st)
  if best is None:
    return None
  m, tt, st = best
  log(f'    dense 1:{scale} -> inl {st.get("inl", 0):.3f} inl50 {st.get("inl50", 0):.3f} med {st.get("med", 9):.3f} '
      f'th {math.degrees(math.atan2(m[1, 0], m[0, 0])):.1f}')
  a_, b_ = m[0, 0] / kpt, -m[0, 1] / kpt
  d_, e_ = m[1, 0] / kpt, -m[1, 1] / kpt
  return {'affine': [a_, b_, float(tt[0]), d_, e_, float(tt[1])], 'scale': scale, 'stats': st,
          'rotation_deg': math.degrees(math.atan2(m[1, 0], m[0, 0])),
          'scale_factor': math.sqrt(abs(np.linalg.det(m)))}


def register(ref, res, scales, windows, max_pts=60000, log=print, deadline=None, coarse_res=2.0, max_rad=None):
  """Returns dict(affine=[a,b,c,d,e,f], scale, stats) mapping page (x,y) -> (E,N), or None.

  coarse_res: raster of the rotation search (a finer one finds small plans that 2 m misses);
  max_rad: skip scales at which the plan extends further than this (metres from its centre).
  """
  polys = plan_polys(res)
  best = None
  for scale in scales:
    kpt = PT_PER_M_AT_1 / scale  # page points per metre on the ground
    # ignore small items (text outlines, symbols, hatching dots): they are not in the survey data
    big = [p for p in polys if len(p) >= 4 and
           math.hypot(max(p[0::2]) - min(p[0::2]), max(p[1::2]) - min(p[1::2])) > 2.0 * kpt]
    pts = sample_lines(big, 0.5 * kpt)
    if len(pts) < 200:
      continue
    pts_m = np.column_stack([pts[:, 0] / kpt, -pts[:, 1] / kpt])
    rng = np.random.default_rng(0)
    if len(pts_m) > max_pts:
      pts_m = pts_m[rng.choice(len(pts_m), max_pts, replace=False)]
    ctr = pts_m.mean(0)
    half = np.abs(pts_m - ctr).max(0)
    rad = float(np.hypot(*half))
    if max_rad and rad > max_rad:
      continue
    for win in windows:
      if deadline and time.time() > deadline:
        log('    time budget exhausted')
        break
      box = (win[0] - rad - 100, win[1] - rad - 100, win[2] + rad + 100, win[3] + rad + 100)
      av = raster_rings(refdata.rings_in(ref, box), box, coarse_res)
      coarse = correlate(av, box, coarse_res, pts_m, np.radians(np.arange(0, 360, 1.0)), blur=0)
      coarse.sort(key=lambda x: -x[0])
      cands = []
      for sc, th, t in coarse:
        if all(abs(math.remainder(th - c[1], 2 * math.pi)) > math.radians(4) or
               np.hypot(*(t - c[2])) > 40 for c in cands):
          cands.append((sc, th, t))
        if len(cands) >= 3:
          break
      for sc, th, t in cands:
        # fine search
        pb = (pts_m - ctr) @ rot(th).T + t
        fb = (pb[:, 0].min() - 40, pb[:, 1].min() - 40, pb[:, 0].max() + 40, pb[:, 1].max() + 40)
        avf = raster_rings(refdata.rings_in(ref, fb), fb, 0.5)
        fine = correlate(avf, fb, 0.5, pts_m, th + np.radians(np.arange(-1.2, 1.21, 0.2)), blur=0)
        fsc, fth, ft = max(fine, key=lambda x: x[0])
        m0 = rot(fth)
        t0 = ft - m0 @ ctr
        m, tt, st = icp(ref, pts_m, m0, t0, fb)
        sc_ratio = math.sqrt(abs(np.linalg.det(m)))
        log(f'    scale 1:{scale} coarse{"" if coarse_res == 2.0 else f"@{coarse_res:g}m"} {sc:.3f} '
            f'th {math.degrees(th):.1f} -> inl {st.get("inl", 0):.3f} '
            f'inl50 {st.get("inl50", 0):.3f} med {st.get("med", 9):.3f} s {sc_ratio:.4f}')
        if abs(sc_ratio - 1) > 0.03:
          continue
        key = quality(st)
        if best is None or key > best[0]:
          best = (key, scale, m, tt, st, kpt)
        if key >= GOOD_ENOUGH:
          break
      if best and best[0] >= GOOD_ENOUGH:
        break
    if best and best[0] >= GOOD_ENOUGH:
      break
  if best is None:
    return None
  key, scale, m, tt, st, kpt = best
  # page (x, y) -> metres (x/k, -y/k) -> m @ . + t
  a, b = m[0, 0] / kpt, -m[0, 1] / kpt
  d, e = m[1, 0] / kpt, -m[1, 1] / kpt
  return {'affine': [a, b, float(tt[0]), d, e, float(tt[1])], 'scale': scale, 'stats': st,
          'rotation_deg': math.degrees(math.atan2(m[1, 0], m[0, 0])),
          'scale_factor': math.sqrt(abs(np.linalg.det(m)))}
