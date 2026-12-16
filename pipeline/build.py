#!/usr/bin/env python3
"""Builds the data of the web app from the downloaded plans.

Usage: python3 build.py [--data DIR] [--jobs N] [--force] [--only DOCID,...]

Reads DATA/raw (see fetch.py) and DATA/ref, caches per-document results in
DATA/work/docs, writes DATA/site/data/index.json and DATA/site/data/plans/*.
"""
import argparse
import collections
import colorsys
import datetime
import gzip
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
import traceback
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import Pool

import cairo
import numpy as np

import georef
import layers
import lv95
import meta
import pdfmini
import refdata
import vvmap

SKIP_DOC = re.compile(
    r'normalprofil|querprofil|profile?\b|l[äa]ngenprofil|l[äa]ngs(?:schnitt|profil)|querschnitt|rechtserwerb|'
    r'titelblatt|gew[äa]sserschutz|grundwasser|w[äa]rmenutzung|inventar|akustisch|'
    r'verkehrsvorschrift|inserat|bericht|ansprech|kontakt|detail|(ü|ue|u)bersicht|(?:^|_Plan_)\W*(?:schnitte?|ansicht(?:en)?)\b|schema|'
    r'geb[äa]udeschnitt|grundriss', re.I)
# images, not plans: left out entirely
EXCLUDE_DOC = re.compile(r'visualisierung', re.I)
GEOREF_V = 10           # first VERSION with the current georeferencing search
ACCEPT_V = 14          # bump to retry failed documents after changing the acceptance rule
VERSION = 40            # bump to invalidate cached per-document results

ART_ORDER = {'p13': 1, 'be13': 2, 'p1617': 3}

ARGS = None
REF = None
PERIMS = {}
VV_VERSION = 10
ERZ_V = 5


def log(*a):
  print(time.strftime('%H:%M:%S'), *a, flush=True)


# ------------------------------------------------------------------ search windows


def street_windows(ref, names, max_windows=8):
  streets = ref['streets']
  geoms = {}
  for n in names:
    lines = streets.get(n)
    if lines:
      pts = np.concatenate([georef.sample_lines([l.ravel().tolist()], 10) if len(l) > 1 else l
                            for l in lines])
      geoms[n] = pts
  if not geoms:
    return []
  wins = []
  keys = list(geoms)
  meets = []
  for i in range(len(keys)):
    for j in range(i + 1, len(keys)):
      a, b = geoms[keys[i]], geoms[keys[j]]
      if len(a) * len(b) > 4e6:
        a = a[::max(1, len(a) // 1500)]
        b = b[::max(1, len(b) // 1500)]
      d = np.hypot(a[:, None, 0] - b[None, :, 0], a[:, None, 1] - b[None, :, 1])
      k = np.argwhere(d < 40)
      for ia, ib in k[:200]:
        meets.append((a[ia] + b[ib]) / 2)
  if meets:
    meets = np.array(meets)
    used = np.zeros(len(meets), bool)
    for i in range(len(meets)):
      if used[i]:
        continue
      near = np.hypot(*(meets - meets[i]).T) < 800
      used |= near
      g = meets[near]
      wins.append((g[:, 0].min(), g[:, 1].min(), g[:, 0].max(), g[:, 1].max()))
  for n in keys:
    p = geoms[n]
    x0, y0, x1, y1 = p[:, 0].min(), p[:, 1].min(), p[:, 0].max(), p[:, 1].max()
    if x1 - x0 < 2500 and y1 - y0 < 2500:
      wins.append((x0, y0, x1, y1))
    else:
      # tiles along the street
      step = 1200
      sel = [p[0]]
      for q in p:
        if min(np.hypot(*(q - s)) for s in sel) > step:
          sel.append(q)
      wins += [(q[0] - 600, q[1] - 600, q[0] + 600, q[1] + 600) for q in sel]
  # merge duplicates
  out = []
  for w in wins:
    if not any(abs(w[0] - o[0]) < 50 and abs(w[1] - o[1]) < 50 and abs(w[2] - o[2]) < 50 and
               abs(w[3] - o[3]) < 50 for o in out):
      out.append(w)
  return out[:max_windows]


# ------------------------------------------------------------------ geometry helpers


def ring_area(r):
  x, y = r[0::2], r[1::2]
  return 0.5 * (np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def pip(x, y, r):
  c = False
  n = len(r) // 2
  j = n - 1
  for i in range(n):
    xi, yi, xj, yj = r[2 * i], r[2 * i + 1], r[2 * j], r[2 * j + 1]
    if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi + 1e-300) + xi:
      c = not c
    j = i
  return c


def on_ring(x, y, r):
  n = len(r) // 2
  for i in range(n):
    ax, ay, bx, by = r[2 * i - 2], r[2 * i - 1], r[2 * i], r[2 * i + 1]
    if (min(ax, bx) <= x <= max(ax, bx) and min(ay, by) <= y <= max(ay, by) and
        abs((bx - ax) * (y - ay) - (by - ay) * (x - ax)) <= 1e-9 * ((bx - ax) ** 2 + (by - ay) ** 2)):
      return True
  return False


def ring_inside(ri, rj):
  """Whether ring ri lies inside rj, judged by all vertices of ri not on rj's boundary.

  Pieces of one fill (e.g. the two triangles of a quad) share vertices, and a point
  on the boundary gives an arbitrary point-in-polygon answer.
  """
  ix, iy = ri[0::2], ri[1::2]
  jx, jy = rj[0::2], rj[1::2]
  if min(ix) < min(jx) or max(ix) > max(jx) or min(iy) < min(jy) or max(iy) > max(jy):
    return False
  found = False
  for k in range(0, len(ri), 2):
    if not on_ring(ri[k], ri[k + 1], rj):
      if not pip(ri[k], ri[k + 1], rj):
        return False
      found = True
  if found:
    return True
  return pip(sum(ix) / len(ix), sum(iy) / len(iy), rj)


def group_rings(rings, evenodd=False):
  """Nesting -> list of polygons [outer, hole, ...] (indices)."""
  if len(rings) == 1:
    return [[0]]
  signed = [ring_area(np.asarray(r)) for r in rings]
  areas = [abs(a) for a in signed]
  order = sorted(range(len(rings)), key=lambda i: -areas[i])
  depth = {}
  parent = {}
  polys = {}
  for i in order:
    best = None
    for j in order:
      if j == i:
        break
      if (best is None or areas[j] < areas[best]) and ring_inside(rings[i], rings[j]):
        best = j
    if best is None or (not evenodd and depth[best] % 2 == 0 and signed[i] * signed[best] > 0):
      depth[i] = 0
    else:
      depth[i] = depth[best] + 1
    if depth[i] % 2 == 0:
      polys[i] = [i]
      parent[i] = i
    else:
      parent[i] = parent[best]
      polys[parent[best]].append(i)
  return list(polys.values())


def cells_of(xy, cell):
  return set(map(tuple, np.floor(np.asarray(xy) / cell).astype(np.int64).tolist()))


# words of title blocks, legends and plan tables
FURNITURE_WORD = re.compile(
    r'^(?:[\w.]+-)?(Legende|Zeichenerkl|Bestehend|Bestand|Projekt|Projektiert|Plan-?Nr|Massstab|Format|Datum|Bearb|Gepr|'
    r'Gez\.|Gezeichnet|Geprüft|Tiefbauamt|Auflageplan|Planauflage|genehmigt|Direktor|Revision|Änderung|'
    r'Projektleitung|Projektverfasser|Bauherr|Ausführung|Dateipfad|Bilanz|Signatur|Differenz|Best\.$|Proj\.$)', re.I)


def label_runs(mask):
  """Connected components (8-neighbourhood) of a boolean image: (row_runs, runs, labels), where
  runs[k] = (row, x0, x1) and row_runs[row] = (first, end) index range into runs."""
  runs, row_runs = [], []
  for y in range(mask.shape[0]):
    dd = np.diff(np.concatenate([[0], mask[y].astype(np.int8), [0]]))
    s, e = np.nonzero(dd == 1)[0], np.nonzero(dd == -1)[0]
    row_runs.append((len(runs), len(runs) + len(s)))
    runs.extend(zip([y] * len(s), s.tolist(), e.tolist()))
  par = list(range(len(runs)))

  def find(i):
    while par[i] != i:
      par[i] = par[par[i]]
      i = par[i]
    return i
  for y in range(1, mask.shape[0]):
    a0, a1 = row_runs[y - 1]
    b0, b1 = row_runs[y]
    i, j = a0, b0
    while i < a1 and j < b1:
      _, s1, e1 = runs[i]
      _, s2, e2 = runs[j]
      if s1 <= e2 and s2 <= e1:  # touching incl. diagonally
        ri, rj = find(i), find(j)
        if ri != rj:
          par[ri] = rj
      if e1 < e2:
        i += 1
      else:
        j += 1
  return row_runs, runs, [find(i) for i in range(len(runs))]


def furniture_rings(res, words, pts, d, page_size, kpt):
  """{(cat, feature index, ring index)} of rings in sheet furniture: connected groups of drawing
  (gaps < 3 pt) that are not part of the survey-matched map and either hold title/legend words or
  lie mostly away from the matched map (> 10 m)."""
  tight = pts[d < 0.1]
  if not page_size or len(tight) < 500:
    return set(), []
  w, h = page_size
  s = 0.5  # px per pt
  W, H = int(w * s) + 2, int(h * s) + 2
  surf = cairo.ImageSurface(cairo.FORMAT_A8, W, H)
  cr = cairo.Context(surf)
  cr.scale(s, s)
  cr.set_line_width(3.0)
  cr.set_line_cap(cairo.LINE_CAP_ROUND)
  rings = []
  # occupancy for the white-space test: also long lines (streets), but not sheet frames/dividers
  osurf = cairo.ImageSurface(cairo.FORMAT_A8, W, H)
  ocr = cairo.Context(osurf)
  ocr.scale(s, s)
  ocr.set_line_width(3.0)
  for cat, fl in res.items():
    if cat == 'titel':
      continue
    for fi, f in enumerate(fl):
      for ri, c in enumerate(f[1]):
        xs, ys = c[0::2], c[1::2]
        if len(c) < 2:
          continue
        big = max(xs) - min(xs) > 0.3 * w or max(ys) - min(ys) > 0.3 * h
        if big and all(abs(xs[k + 1] - xs[k]) < 0.5 or abs(ys[k + 1] - ys[k]) < 0.5 for k in range(len(xs) - 1)):
          continue
        ocr.move_to(c[0], c[1])
        for k in range(2, len(c), 2):
          ocr.line_to(c[k], c[k + 1])
        if big:
          continue  # frames and long lines would join everything
        cr.move_to(c[0], c[1])
        for k in range(2, len(c), 2):
          cr.line_to(c[k], c[k + 1])
        if len(c) == 2:
          cr.line_to(c[0] + 0.1, c[1])
        rings.append((cat, fi, ri, c[0], c[1]))
  cr.stroke()
  surf.flush()
  ocr.stroke()
  osurf.flush()
  img = np.ndarray((H, surf.get_stride()), np.uint8, surf.get_data())[:, :W] > 0
  occ = img | (np.ndarray((H, osurf.get_stride()), np.uint8, osurf.get_data())[:, :W] > 0)
  row_runs, runs, lab = label_runs(img)
  labimg = np.full((H, W), -1, dtype=np.int32)
  boxes = {}
  for (y, x0, x1), l in zip(runs, lab):
    labimg[y, x0:x1] = l
    b = boxes.get(l)
    boxes[l] = (x0, y, x1, y) if b is None else (min(b[0], x0), min(b[1], y), max(b[2], x1), max(b[3], y))
  del row_runs

  def label_at(x, y):
    px, py = int(x * s), int(y * s)
    if not (0 <= py < H and 0 <= px < W) or labimg[py, px] < 0:
      return None
    return int(labimg[py, px])
  ring_lab = [label_at(x, y) for _, _, _, x, y in rings]
  tight_lab = collections.Counter(label_at(x, y) for x, y in tight)
  pts_lab = collections.Counter(label_at(x, y) for x, y in pts)
  main = {l for l, n in tight_lab.items() if l is not None and n >= 0.05 * len(tight)}
  if not main:
    return set(), []
  rate = sum(tight_lab[l] for l in main) / max(sum(pts_lab[l] for l in main), 1)
  vocab = collections.defaultdict(set)
  bl = list(boxes)
  ba = np.array([boxes[l] for l in bl], dtype=np.float64).reshape(-1, 4)
  barea = (ba[:, 2] - ba[:, 0] + 1) * (ba[:, 3] - ba[:, 1] + 1)
  for wd in words:
    if FURNITURE_WORD.match(wd[4]):
      # the smallest drawing group around the word, e.g. the table whose cell holds it (not the
      # word's own glyphs)
      m = 4 * s
      wx0, wy0, wx1, wy1 = wd[0] * s - m, wd[1] * s - m, wd[2] * s + m, wd[3] * s + m
      k = np.nonzero((ba[:, 0] <= wx0) & (wx1 <= ba[:, 2]) & (ba[:, 1] <= wy0) & (wy1 <= ba[:, 3]))[0]
      if len(k):
        vocab[bl[k[np.argmin(barea[k])]]].add(wd)
  # 2 m cells near tight matches of the map (main groups, and long lines within their extent; legend
  # samples and frame lines may match by chance), grown by 10 m
  cell = 2 * kpt
  mb = np.array([boxes[l] for l in main], dtype=np.float64) / s

  def on_map(p):
    lab = label_at(*p)
    if lab is not None:
      return lab in main
    return bool(((mb[:, 0] <= p[0]) & (p[0] <= mb[:, 2]) & (mb[:, 1] <= p[1]) & (p[1] <= mb[:, 3])).any())
  near = dilate(cells_of([p for p in tight if on_map(p)], cell), 5)
  inside, total = collections.Counter(), collections.Counter()
  for (_, _, _, x, y), l in zip(rings, ring_lab):
    if l is not None:
      total[l] += 1
      inside[l] += (math.floor(x / cell), math.floor(y / cell)) in near
  bad = set()
  # extent of the survey-matched map drawing (px)
  matched = np.array([p for p in pts[d < 0.5] if on_map(p)]).reshape(-1, 2)
  if len(matched) < 100:
    matched = pts[d < 0.5]
  (tx0, ty0), (tx1, ty1) = np.percentile(matched, 2, axis=0) * s, np.percentile(matched, 98, axis=0) * s
  mx0, my0, mx1, my1 = int(tx0), int(ty0), int(tx1), int(ty1)

  def gutter(b):
    """An empty band (>= 6 pt) separates box b from the matched extent, across both."""
    bands = []
    if b[2] < mx0:
      bands.append((occ[min(b[1], my0):max(b[3], my1) + 1, b[2] + 1:mx0], 0))
    if b[0] > mx1:
      bands.append((occ[min(b[1], my0):max(b[3], my1) + 1, mx1 + 1:b[0]], 0))
    if b[3] < my0:
      bands.append((occ[b[3] + 1:my0, min(b[0], mx0):max(b[2], mx1) + 1], 1))
    if b[1] > my1:
      bands.append((occ[my1 + 1:b[1], min(b[0], mx0):max(b[2], mx1) + 1], 1))
    for band, ax in bands:
      if band.size == 0:
        continue
      empty = np.concatenate([[0], (~band.any(axis=ax)).astype(np.int8), [0]])
      dd = np.diff(empty)
      if (np.nonzero(dd == -1)[0] - np.nonzero(dd == 1)[0]).max(initial=0) >= 3:
        return True
    return False
  for l in total:
    if l in main:
      continue
    weak = tight_lab[l] < 0.5 * rate * max(pts_lab[l], 1)
    # away from the matched map and cut off from it by white space (map parts without survey
    # counterpart, e.g. trees or new streets, are not)
    apart = inside[l] < 0.3 * total[l] and gutter(boxes[l])
    if (len({wd[4].lower() for wd in vocab[l]}) >= 2 and weak) or apart:
      bad.add(l)
  # text and symbols inside a table, legend or title block, and notes aligned right next to one
  gap = 12 * s
  for l in list(bad):
    b = boxes[l]
    if (b[2] - b[0]) * (b[3] - b[1]) > 0.15 * W * H:
      continue
    k = np.nonzero((ba[:, 0] >= b[0]) & (ba[:, 2] <= b[2]) & (ba[:, 1] >= b[1]) & (ba[:, 3] <= b[3]))[0]
    bad.update(bl[i] for i in k if bl[i] not in main)
    xo = np.minimum(ba[:, 2], b[2]) - np.maximum(ba[:, 0], b[0])
    yo = np.minimum(ba[:, 3], b[3]) - np.maximum(ba[:, 1], b[1])
    k = np.nonzero(((xo >= 0.8 * (ba[:, 2] - ba[:, 0])) & (yo > -gap)) |
                   ((yo >= 0.8 * (ba[:, 3] - ba[:, 1])) & (xo > -gap)))[0]
    bad.update(bl[i] for i in k if bl[i] not in main and not tight_lab[bl[i]])
  kept_words = [wd for l, ws in vocab.items() if l not in bad for wd in ws]
  return {(cat, fi, ri) for (cat, fi, ri, _, _), l in zip(rings, ring_lab) if l in bad}, kept_words


def dilate(cells, r):
  out = set()
  for (i, j) in cells:
    for di in range(-r, r + 1):
      for dj in range(-r, r + 1):
        out.add((i + di, j + dj))
  return out


def feat_center(coords):
  xs = [v for c in coords for v in c[0::2]]
  ys = [v for c in coords for v in c[1::2]]
  return (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, min(xs), min(ys), max(xs), max(ys)


# ------------------------------------------------------------------ bus / tram stop plans


def is_grey(col):
  """Mid-grey stroke colour ('#919191'): how base maps are usually drawn."""
  m = re.match(r'#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$', col or '', re.I)
  if not m:
    return False
  r, g, b = (int(x, 16) for x in m.groups())
  return max(r, g, b) - min(r, g, b) < 8 and 0x40 <= r <= 0xd0


def stop_names(title):
  """Public-transport stops named in a title, as official stop names.

  'Limmattalstrasse, Abschnitt Haltestelle Zwielplatz' -> ['Zürich, Zwielplatz'];
  'Bahnhof Seebach, Begegnungszone' -> ['Zürich Seebach'] (railway stations have no comma).
  """
  out = []
  m = re.search(r'(?:Haltestellen?|\bHst\.?)\s+([^,()]+)', title)
  if m:
    s = re.sub(r'-/', '/', m.group(1))
    out += ['Zürich, ' + p.strip() for p in re.split(r'\s+(?:und|bis)\s+', s) if p.strip()]
  m = re.search(r'\bBahnhof\s+([A-ZÄÖÜ][\w-]+)', title)
  if m:
    out.append('Zürich ' + m.group(1))
  return out


def lookup_stop(name):
  """LV95 position of the public-transport stop with this official name (geo.admin.ch), None, or False on error."""
  url = ('https://api3.geo.admin.ch/rest/services/api/MapServer/find?layer=ch.bav.haltestellen-oev'
         '&searchField=name&returnGeometry=true&sr=2056&contains=true&searchText=' + urllib.parse.quote(name))
  try:
    with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'zurich-public-plans-map'}),
                                timeout=30) as r:
      res = json.load(r).get('results', [])
  except Exception:  # pylint: disable=broad-except
    return False
  for x in res:
    if x['attributes'].get('name') == name:
      p = x['geometry'].get('points', [[x['geometry'].get('x'), x['geometry'].get('y')]])[0]
      return [float(p[0]), float(p[1])]
  return None


def stop_correlate(ref, pts_m, stop, rad, resol=1.0):
  """Like georef.correlate, but only poses with the drawing's centre within 0.5 rad of the stop.

  Returns [(score, theta, t)] sorted by score: per rotation the best pose and the best
  one at least 15 m away from it (to detect poses sliding along a street).
  """
  sx, sy = stop
  lim = 0.5 * rad
  box = (sx - lim - rad - 10, sy - lim - rad - 10, sx + lim + rad + 10, sy + lim + rad + 10)
  x0, y0, x1, y1 = box
  a = georef.raster_rings(refdata.rings_in(ref, box), box, resol)
  a = (a > 0.02).astype(np.float32)
  a = a - georef.box_blur(a, max(2, int(round(12 / resol))))
  ha, wa = a.shape
  ext = rad * 2 + 4 * resol
  np_ = int(math.ceil(ext / resol)) + 2
  sh = (int(2 ** math.ceil(math.log2(ha + np_))), int(2 ** math.ceil(math.log2(wa + np_))))
  fa = np.fft.rfft2(a, sh)
  ctr = pts_m.mean(0)
  out = []
  for th in np.radians(np.arange(0, 360, 1.0)):
    q = (pts_m - ctr) @ georef.rot(th).T
    qx0, qy1 = q[:, 0].min(), q[:, 1].max()
    col = ((q[:, 0] - qx0) / resol).astype(np.int64)
    row = ((qy1 - q[:, 1]) / resol).astype(np.int64)
    hp, wp = row.max() + 1, col.max() + 1
    p = np.minimum(np.bincount(row * wp + col, minlength=hp * wp).reshape(hp, wp).astype(np.float32), 4)
    sc = np.fft.irfft2(fa * np.conj(np.fft.rfft2(p, sh)), sh) / p.sum()
    # centre t = (x0 - qx0 + dx * resol, y1 - qy1 - dy * resol), restricted around the stop
    dxs = np.arange(int(math.floor((sx - lim - x0 + qx0) / resol)), int(math.ceil((sx + lim - x0 + qx0) / resol)) + 1)
    dys = np.arange(int(math.floor((y1 - qy1 - sy - lim) / resol)), int(math.ceil((y1 - qy1 - sy + lim) / resol)) + 1)
    sub = sc[np.ix_(dys % sh[0], dxs % sh[1])].copy()
    for _ in range(2):
      k = np.unravel_index(int(np.argmax(sub)), sub.shape)
      t = np.array([x0 - qx0 + dxs[k[1]] * resol, y1 - qy1 - dys[k[0]] * resol])
      out.append((float(sub[k]), float(th), t))
      yy, xx = np.ogrid[:sub.shape[0], :sub.shape[1]]
      sub[(yy - k[0]) ** 2 + (xx - k[1]) ** 2 < (15 / resol) ** 2] = -1e9
  out.sort(key=lambda x: -x[0])
  return out


def stop_register(ref, res, scales, stops, log):
  """Looser registration of small stop plans: exhaustive 1 m search with the sheet over the stop.

  The survey is often updated after a stop was rebuilt, so the residuals stay larger
  than for other plans. Accepted when the best pose clearly beats every other pose,
  most linework lies near survey edges and the named stop lies on the drawing.
  """
  def lines(cats):
    return [co + co[:2] if k == 'F' else co for c in cats for k, cs, _ in res.get(c, [])
            if k in ('L', 'F') for co in cs]
  # the survey-like linework may sit in any layer (e.g. kerbs and islands in unnamed layers)
  cats = [c for c in res if c != 'titel']
  sets = [georef.plan_polys(res)] + [lines([c]) for c in cats] + [lines(cats)]
  best = None
  allc = np.concatenate([np.asarray(p, dtype=np.float64).reshape(-1, 2) for p in lines(cats)] or [np.zeros((1, 2))])
  for scale in scales:
    kpt = georef.PT_PER_M_AT_1 / scale
    # extent of the whole drawing (metres, y up), for the stop test
    lo = np.array([np.percentile(allc[:, 0], 1), -np.percentile(allc[:, 1], 99)]) / kpt
    hi = np.array([np.percentile(allc[:, 0], 99), -np.percentile(allc[:, 1], 1)]) / kpt
    for polys in sets:
      big = [p for p in polys if len(p) >= 4 and
             math.hypot(max(p[0::2]) - min(p[0::2]), max(p[1::2]) - min(p[1::2])) > 2.0 * kpt]
      pts = georef.sample_lines(big, 0.5 * kpt)
      if len(pts) < 200:
        continue
      pts_m = np.column_stack([pts[:, 0] / kpt, -pts[:, 1] / kpt])
      if len(pts_m) > 60000:
        pts_m = pts_m[np.random.default_rng(0).choice(len(pts_m), 60000, replace=False)]
      ctr = pts_m.mean(0)
      half = np.abs(pts_m - ctr).max(0)
      rad = float(np.hypot(*half))
      if rad > 250:
        continue
      for sx, sy in stops:
        peaks = stop_correlate(ref, pts_m, (sx, sy), rad)
        if not peaks:
          continue
        sc, th, t = peaks[0]
        # strongest pose that differs in rotation or position
        other = next((p[0] for p in peaks[1:] if abs(math.remainder(p[1] - th, 2 * math.pi)) > math.radians(15)
                      or np.hypot(*(p[2] - t)) > 15), 0)
        m0 = georef.rot(th)
        fb = (t[0] - rad - 40, t[1] - rad - 40, t[0] + rad + 40, t[1] + rad + 40)
        m, tt, st = georef.icp(ref, pts_m, m0, t - m0 @ ctr, fb)
        # the stop lies on the drawing
        q = np.linalg.solve(m, np.array([sx, sy]) - tt)
        on = bool(np.all(q >= lo) and np.all(q <= hi))
        ratio = sc / other if other > 0 else 9
        log(f'    stop 1:{scale} peak {sc:.3f} next {other:.3f} th {math.degrees(th):.0f} -> inl {st.get("inl", 0):.3f} '
            f'inl50 {st.get("inl50", 0):.3f} med {st.get("med", 9):.3f} on_stop {on}')
        ok = (on and ratio >= 1.2 and st.get('inl50', 0) >= 0.45 and st.get('med', 9) <= 0.2 and
              abs(math.sqrt(abs(np.linalg.det(m))) - 1) < 0.03)
        if ok and (best is None or st['inl50'] > best[4]['inl50']):
          best = (ratio, scale, m, tt, st, kpt)
  if not best:
    return None
  _, scale, m, tt, st, kpt = best
  a, b = m[0, 0] / kpt, -m[0, 1] / kpt
  d, e = m[1, 0] / kpt, -m[1, 1] / kpt
  return {'affine': [a, b, float(tt[0]), d, e, float(tt[1])], 'scale': scale, 'stats': st,
          'rotation_deg': math.degrees(math.atan2(m[1, 0], m[0, 0])),
          'scale_factor': math.sqrt(abs(np.linalg.det(m))), 'src': 'stop', 'approx': True}


_BL = r'(?<![A-Za-z\d.\'’`\-])(?<!\d\s)(?<!\d[\'’`.]\s)(?<!\d\s[\'’`.]\s)'
_BR = r'(?![A-Za-z\d.]|\s+[\d.])'
_SP5 = _BL + r'(?:0\s[1-9]|[1-2]\s\d)\s*[.\'’`]?\s*\d\s\d\s\d' + _BR
_TIGHT5 = _BL + r'[0-29]\d\s?[.\'’`]?\s?\d{3}' + _BR
_MIX5 = _BL + r'(?:(?:0\s?[1-9]|[1-2]\s?\d|00)\s*[.\'’`]?\s*\d\s?\d\s?\d|9\d\s*[.\'’`]?\s*\d{3})' + _BR
_NUM5 = f'(?:{_TIGHT5}|{_SP5})'
_NR_KW = r'(?:B\s*a\s*u|P\s*r\s*o\s*j(?:\s*e\s*k\s*t)?|P\s*l\s*a\s*n)\s*-?\s*N\s*(?:r\s*\.?|u\s*m\s*m\s*e\s*r)\s*:?'
_DRITT_KW = (r'(?:(?:D\s*r\s*i\s*t\s*t|A\s*n\s*s\s*c\s*h\s*l\s*u\s*s\s*s\s*-?\s*|N\s*a\s*c\s*h\s*b\s*a\s*r)'
             r'\s*p\s*r\s*o\s*j\s*e\s*k\s*t(?:\s*e)?|t\s*t\s*p\s*r\s*o\s*j|o\s*j\s*p\s*r\s*t\s*t\s*i\s*D\s*r)\s*:?')
_PROJ_KW = r'P\s*r\s*o\s*j\s*e\s*k\s*t(?!\s*(?:i\s*e\s*r\s*t|s\s*t\s*a\s*n\s*d|v\s*e\s*r\s*f|l\s*e\s*i\s*t))\s*:?'

DRITT_NUM = [
    re.compile(_NR_KW + r'\s*(' + _MIX5 + r')', re.I),
    re.compile(_PROJ_KW + r'\s*(' + _NUM5 + r')', re.I),
    re.compile(_DRITT_KW + r'.{0,100}?(' + _MIX5 + r')', re.I),
    re.compile(r'(' + _NUM5 + r').{0,55}?' + _DRITT_KW, re.I),
    re.compile(_BL + r'([0-29]\s?\d\s*[\'’`]\s*\d\s?\d\s?\d)' + _BR),
]
_HAS_DRITT_OR_NR = re.compile(_NR_KW + r'|' + _DRITT_KW, re.I)
_PLAIN5 = re.compile(r'(' + _NUM5 + r')')
_PARCEL_PFX = re.compile(r'(?<![A-Za-z])[A-Z]\s?[A-Z]\s+$')


def numbers_in(text, generic=True):
  out = []

  def add(m):
    st = m.start(1)
    if _PARCEL_PFX.search(text[max(0, st - 6):st]):
      return
    v = re.sub(r'[\s.\'’`]+', '', m.group(1))
    if v != '00000' and v not in out:
      out.append(v)

  for k, p in enumerate(DRITT_NUM):
    if k >= 4 and not generic:
      continue
    for m in p.finditer(text):
      add(m)
  for kw in _HAS_DRITT_OR_NR.finditer(text):
    for m in _PLAIN5.finditer(text, max(0, kw.start() - 60), min(len(text), kw.end() + 140)):
      add(m)
  return out


# ------------------------------------------------------------------ per document


def process_doc(job):
  global REF
  try:
    if REF is None:
      REF = refdata.load(ARGS.data)
    return _process_doc(job)
  except Exception as e:  # pylint: disable=broad-except
    return {'doc': job['doc'], 'pa': job['pa'], 'error': repr(e), 'tb': traceback.format_exc()[-2000:]}


def _process_doc(job):
  ref = REF
  path = job['path']
  out = {'doc': job['doc'], 'pa': job['pa'], 'name': job['name'], 'v': VERSION, 'accept_v': ACCEPT_V}
  t0 = time.time()
  res, lnames, all_names = layers.extract(path, tmpdir=ARGS.tmp)
  md = meta.parse_plan(path)
  words = md.pop('words')
  text = md.pop('text')
  out['meta'] = md
  res = titel_basemap(res, md.get('page_size'))
  if 'geoz' in res and 'geoz' not in lnames:
    lnames = dict(lnames, geoz=['(Titelblatt)'])
  out['layers'] = lnames
  nums = []
  if md.get('bau_nr'):
    nums.append(md['bau_nr'])
  for n in all_names:
    for m in re.finditer(r"(?<!\d)(\d{2})[ .'’]?(\d{3})-\d{1,4}", n):
      nums.append(m.group(1) + m.group(2))
  for m in re.finditer(r'(?<!\d)(\d{2})(\d{3})-\d{2}(?:-\d{3})?(?!\d)', text):
    nums.append(m.group(1) + m.group(2))
  for m in re.finditer(r'(?<!\d)(\d{2})(\d{3})-\d{2,3}', job['name']):
    nums.append(m.group(1) + m.group(2))
  out['numbers'] = [n for n, _ in collections.Counter(nums).most_common()]
  out['streets_text'] = refdata.find_streets(ref, [text])
  scales = [md['scale']] if md.get('scale') else [200, 500]
  scales_all = scales
  res_reg = res
  # ERZ collection-point plans (BASöG), other 'Auflageplan' sheets and sheets with sections next to the
  # situation: only the panel titled 'Situation' is a map
  panel = situation_panel(res, words, md.get('page_size'))
  if not panel and len(words) < 30 and md.get('page_size'):
    panel = basemap_panel(res, md['page_size'])  # text drawn as outlines: the drawing on the base map
  if panel and (ERZ_RE.search(job['name'] + ' ' + job['pa_name']) or re.search(r'Auflageplan', job['name'], re.I)
                or panel[5]):
    out['panel'] = list(panel[:2]) + list(panel[3:5])
    # per ring: items of one style are grouped across the sheet (e.g. the survey in the situation and
    # in the key plan)
    res_reg = {}
    for c, fl in res.items():
      for f in fl:
        rs = [co for co in f[1] if panel[0] < feat_center([co])[0] < panel[1] and panel[3] < feat_center([co])[1] < panel[4]]
        if rs:
          res_reg.setdefault(c, []).append((f[0], rs, f[2]))
    if panel[2]:
      scales = [panel[2]]
  win_groups = []
  if job.get('windows'):
    win_groups.append(('hint', job['windows']))
  if job.get('perimeter'):
    win_groups.append(('perimeter', [job['perimeter']]))
  if job.get('stops'):
    win_groups.append(('stop', [(x - 150, y - 150, x + 150, y + 150) for x, y in job['stops']]))
  addr = refdata.find_addresses(ref, [job['pa_name'], job['name']])
  if not addr and not ERZ_RE.search(job['name'] + ' ' + job['pa_name']):
    # house numbers on a street of the title, written on the sheet ('Lenggstrasse 70 bis Lenggstrasse 79';
    # not the planner's office address)
    tnorm = refdata.norm_name(job['pa_name'] + ' ' + job['name'])
    for m in re.finditer(r"([A-Za-zÄÖÜäöüéèß.\-]+)\s+(\d{1,3}[a-z]?)(?![\d'’])", text):
      nm = refdata.norm_name(m.group(1))
      if nm in ref['street_norm'] and nm in tnorm and nm + ' ' + m.group(2).lower() in ref['addresses']:
        addr.append(ref['addresses'][nm + ' ' + m.group(2).lower()])
  if addr:
    a = np.array(addr)
    win_groups.append(('address', [(a[:, 0].min() - 150, a[:, 1].min() - 150,
                                    a[:, 0].max() + 150, a[:, 1].max() + 150)]))
  erz = bool(ERZ_RE.search(job['name'] + ' ' + job['pa_name']))
  if erz:
    out['erz_v'] = ERZ_V
  if erz:
    # small 1:100 sheets of a single collection point: anywhere else they fit by chance
    win_groups = [(s, [(a[:, 0].min() - 60, a[:, 1].min() - 60, a[:, 0].max() + 60, a[:, 1].max() + 60)])
                  for s in ['address'] if addr]
    title_streets = []
  else:
    title_streets = refdata.find_streets(ref, [job['pa_name'], job['name']])
  if title_streets:
    win_groups.append(('title', street_windows(ref, title_streets)))
  other = [s for s in out['streets_text'] if s not in title_streets]
  if other and len(other) <= 10 and not erz:
    win_groups.append(('text', street_windows(ref, other, 8)))
  # parcel and building numbers of the survey on the plan pin down the place
  anchors = survey_anchors(ref, words, scales + scales_all)
  if anchors:
    out['survey_numbers'] = [a[3] for a in anchors]
    c = np.array([a[1] for a in anchors])
    win_groups.append(('numbers', [(c[:, 0].min() - 60, c[:, 1].min() - 60, c[:, 0].max() + 60, c[:, 1].max() + 60)]))
  best = None
  logs = []
  deadline = time.time() + 300
  saved_groups = win_groups
  if job.get('known'):
    best = dict(job['known'])
    win_groups = []
    # found at another scale than the one now read off the sheet (e.g. a 'Situation 1:200' panel on a
    # sheet whose title block says 1:100): search again
    if ('rescaled' not in str(best.get('src', '')) and not best.get('approx') and
        not any(abs(best['scale'] - s) < 1 for s in scales)):
      logs.append(f'  known georef at 1:{best["scale"]:.0f}, sheet says {scales}: searching again')
      best = None
      win_groups = saved_groups
    elif job.get('known_titel_geoz') and lnames.get('geoz') != ['(Titelblatt)']:
      # matched to title-layer items taken for base data that are no longer (e.g. a table on the map)
      logs.append('  known georef matched title-layer items: searching again')
      best = None
      win_groups = saved_groups
  # non-ERZ sheets whose 'Situation' panel does not register: retry with the whole sheet
  variants = [(res_reg, scales, '', 2.0, None)]
  if res_reg is not res and not erz:
    variants.append((res, scales_all, '+whole', 2.0, None))
  # small plans (e.g. a single bus stop) can be missed by the 2 m rotation search: 1 m
  variants += [(v[0], v[1], v[2] + '+1m', 1.0, 400) for v in variants]
  # the stated scale may be wrong (a 1:100 drawing labelled 1:200): half and double it
  variants += [(v[0], [s / 2 for s in v[1]] + [s * 2 for s in v[1]], v[2] + '+rescaled', v[3], v[4])
               for v in variants[len(variants) // 2:]]
  # plans whose base map is not on its own layer: its grey linework alone (no trees, project, hatching)
  grey = {'plan': [f for c, fl in res_reg.items() if c != 'titel' for f in fl if f[0] == 'L' and is_grey(f[2].get('c'))]}
  if sum(len(co) for f in grey['plan'] for co in f[1]) > 4000:
    variants += [(grey, scales, '+grey', 2.0, None), (grey, scales, '+grey+1m', 1.0, 400)]
  # survey-like linework spread over several layers: all of it, near a known address or survey numbers
  variants.append(({'plan': [('L', all_lines(res_reg), {})]}, scales, '+all+1m', 1.0, 400))
  def labels_ok(g):
    q = georef.apply_affine(g['affine'], [a[0] for a in anchors])
    return int(sum(abs(x - a[1][0]) <= a[2][0] + 2 and abs(y - a[1][1]) <= a[2][1] + 2
                   for (x, y), a in zip(q, anchors)))

  def erz_ok(g):
    # the collection point is at the address: the drawing that matched the survey must be centred there
    mp = georef.sample_lines(georef.plan_polys(res_reg), georef.PT_PER_M_AT_1 / g['scale'])
    mp = mp[georef.match_dist(ref, g['affine'], mp) < 0.25] if len(mp) else mp
    cxy = np.median(georef.apply_affine(g['affine'], mp), axis=0) if len(mp) else (0, 0)
    # (unless survey numbers on the plan confirm the place: the address may be the building's only)
    return ((bool(addr) and min(math.hypot(cxy[0] - x, cxy[1] - y) for x, y in addr) <= 40) or
            bool(anchors and labels_ok(g) >= 2))

  for vres, vscales, tag, cres, max_rad in variants:
    if cres != 2.0:
      deadline = max(deadline, time.time() + 300)
    for src, wins in win_groups:
      if not wins or ('+all' in tag and src not in ('address', 'numbers')):
        continue
      r = georef.register(ref, vres, vscales, wins, log=logs.append, deadline=deadline, coarse_res=cres,
                          max_rad=max_rad)
      # a scale other than the stated one must fit tightly
      if r and 'rescaled' in tag and not (r['stats'].get('inl', 0) >= 0.45 and r['stats'].get('med', 9) <= 0.05):
        r = None
      if r and erz and not erz_ok(r):
        logs.append('    rejected: not at the address')
        r = None
      if r and '+all' in tag:
        r['linework'] = 'all'
      if r and (best is None or georef.quality(r['stats']) > georef.quality(best['stats'])
                or (georef.accepted(r['stats']) and not georef.accepted(best['stats']))):
        best = r
        best['src'] = src + tag
      if best and georef.accepted(best['stats']):
        break
    if best and georef.accepted(best['stats']):
      break
  if (best and str(best.get('src', '')).startswith('text') and job.get('stops') and
      re.search(r'haltestelle', job['name'] + ' ' + job['pa_name'], re.I)):
    # a stop plan found only via street names elsewhere in the sheet text (e.g. the other stop of
    # the project): it must lie at the named stop
    kpt = georef.PT_PER_M_AT_1 / best['scale']
    mp = georef.sample_lines(georef.plan_polys(res_reg), 2 * kpt)
    cxy = np.median(georef.apply_affine(best['affine'], mp), axis=0) if len(mp) else None
    if cxy is not None and min(math.hypot(x - cxy[0], y - cxy[1]) for x, y in job['stops']) > 300:
      logs.append('  rejected: found via other street names, far from the named stop')
      best = None
  if best and '+whole' in str(best.get('src', '')):
    res_reg = res  # the panel stays for drawing if the matched linework lies in it (see write_plan)
  if anchors and not (best and georef.accepted(best['stats']) and labels_ok(best) >= min(2, len(anchors))):
    # poses that put the survey numbers on their parcels/buildings: a weaker linework match will do.
    # Also with the grey linework and grey areas alone (the base map under a dominant project drawing)
    grey_polys = [co + co[:2] if k == 'F' else co for c, fl in res_reg.items() if c != 'titel'
                  for k, cs, st in fl if k in ('L', 'F') and is_grey(st.get('c')) for co in cs]
    for s in scales:
      cands = [georef.register_anchored(ref, res_reg, s, [a[:3] for a in anchors], log=logs.append, polys=p)
               for p in (None, grey_polys, all_lines(res_reg))]
      for r, lw in zip(cands[1:], ('grey', 'all')):
        if r:
          r['linework'] = lw
      # an accepted pose is only replaced by an accepted one that puts more labels in place
      cur = labels_ok(best) if best and georef.accepted(best['stats']) else -1
      cands = [r for r in cands if r and r['anchors_ok'] >= min(2, len(anchors)) and r['anchors_ok'] > cur and
               (georef.accepted(r['stats']) or
                (cur < 0 and r['stats'].get('inl', 0) >= 0.3 and r['stats'].get('med', 9) <= 0.15))]
      if cands:
        best = max(cands, key=lambda r: (r['anchors_ok'], georef.quality(r['stats'])))
        best['src'] = 'numbers'
        best['approx'] = not georef.accepted(best['stats'])
        break
  sref = None
  if addr and not (best and (georef.accepted(best['stats']) or best.get('approx'))):
    # small plans at a known address: a denser search there
    a = np.array(addr)
    win = (a[:, 0].min() - 30, a[:, 1].min() - 30, a[:, 0].max() + 30, a[:, 1].max() + 30)
    for s in scales:
      r = georef.register_dense(ref, res_reg, s, win, log=logs.append)
      if r and georef.accepted(r['stats']):
        best = r
        best['src'] = 'address+dense'
        break
  if job.get('siblings') and md.get('scale') and not erz and not (best and georef.accepted(best['stats'])):
    for sib in job['siblings']:
      cand_ref = sibling_ref(sib)
      if cand_ref is None:
        continue
      fp = np.array(sib['footprint'])
      box = (fp[:, 0].min(), fp[:, 1].min(), fp[:, 0].max(), fp[:, 1].max())
      logs.append(f'  sibling {sib["doc"]}')
      r = georef.register(cand_ref, res_reg, scales, [box], log=logs.append)
      # plan-to-plan matching is denser than against the survey: demand more
      st = r['stats'] if r else {}
      if r and st.get('n', 0) >= 3000 and st.get('inl', 0) >= 0.45 and st.get('med', 9) <= 0.1:
        # another sheet of the same planauflage may show another place: a sheet naming an address
        # must land near it
        if sib.get('pa') == job['pa'] and addr:
          cen = np.median(np.array([feat_center(f[1])[:2] for fl in res_reg.values() for f in fl]), axis=0)
          c = georef.apply_affine(r['affine'], [cen])[0]
          if min(math.hypot(c[0] - x, c[1] - y) for x, y in addr) > 150:
            logs.append('    rejected: not near the address')
            continue
        best, sref = r, cand_ref
        best['src'] = 'sibling:' + sib['doc']
        break
  if job.get('stops') and not erz and not (best and (georef.accepted(best['stats']) or best.get('approx'))):
    r = stop_register(ref, res_reg, scales + [s / 2 for s in scales] + [s * 2 for s in scales], job['stops'],
                      logs.append)
    if r:
      best = r
  out['georef_log'] = logs
  out['t_georef'] = round(time.time() - t0, 1)
  if not best:
    out['status'] = 'nowindow' if not any(w for _, w in win_groups) else 'failed'
    return out
  out['georef'] = {k: best[k] for k in ('affine', 'scale', 'stats', 'rotation_deg', 'scale_factor', 'src')}
  if best.get('linework'):
    out['georef']['linework'] = best['linework']  # matched with this linework only (see write_plan)
  if out.get('panel'):
    out['georef']['panel'] = True  # reuse the panel when only the vector extraction is redone
  if best.get('approx'):
    out['georef']['approx'] = True  # looser stop-plan registration
  if not (georef.accepted(best['stats']) or best.get('approx')):
    out['status'] = 'failed'
    return out
  if erz and not erz_ok(best):
    out['status'] = 'failed'
    out['reject'] = 'not at the address'
    return out
  out['status'] = 'ok'
  write_plan(out, res, words, best, ref=sref, rwords=meta.raw_words(path))
  out['t_total'] = round(time.time() - t0, 1)
  return out


# ERZ collection-point plans; a bare 'Auflageplan' only with an ERZ plan number ('Auflageplan_8002_204_...')
ERZ_RE = re.compile(r'BAS[öo]G|Sammelstelle|biogene|Auflageplan[ _]8\d{3}[ _]\d{3}(?!\d)', re.I)



def erz_id(name, plan_nr):
  """Plan number of ERZ collection-point plans ('BASöG_8001_245_...' -> '8001-245'), or None."""
  if not ERZ_RE.search(name):
    return None
  for s in (name, plan_nr or ''):
    m = re.search(r'(?<!\d)(8\d{3})[ _-](\d{3})(?!\d)', s)
    if m:
      return m.group(1) + '-' + m.group(2)
  return None


def empty_strip(res, w):
  """x of the rightmost vertical strip (>= 1 % of the width) in 4-50 % of the width that no item
  crosses: the gutter between a title/legend column without separator line and the map."""
  cov = np.zeros(int(w) + 2, dtype=np.int32)
  for fl in res.values():
    for _, coords, _ in fl:
      for c in coords:
        x0, x1 = min(c[0::2]), max(c[0::2])
        if x1 - x0 < 0.5 * w:
          cov[max(0, int(x0)):min(len(cov), int(x1) + 2)] += 1
  empty = cov[:int(w)] == 0
  xl = None
  run = 0
  for x in range(int(0.04 * w), int(0.5 * w)):
    run = run + 1 if empty[x] else 0
    if run >= 0.01 * w:
      xl = x
  return xl


def all_lines(res):
  """All linework but the title layer, with the outlines of filled areas."""
  return [co + co[:2] if k == 'F' else co for c, fl in res.items() if c != 'titel'
          for k, cs, _ in fl if k in ('L', 'F') for co in cs]


def survey_anchors(ref, words, scales=(500,)):
  """[((x, y) page, (E, N), (half width, half height) m, number)] for survey numbers on the plan
  whose parcel/building is small enough to locate the label (not streets or large estates)."""
  out = []
  numbered = ref.get('numbered', {})
  for nr, x, y in meta.survey_labels(words):
    if nr in {a[3] for a in out} or nr not in numbered:
      continue
    b = np.array(numbered[nr])
    x0, y0, x1, y1 = b[:, 0].min(), b[:, 1].min(), b[:, 2].max(), b[:, 3].max()
    if max(x1 - x0, y1 - y0) > 120:
      continue
    out.append(((x, y), ((x0 + x1) / 2, (y0 + y1) / 2), ((x1 - x0) / 2, (y1 - y0) / 2), nr))
  if len(out) >= 2:
    # misread or misnumbered labels: keep the largest group whose distances on the ground fit
    # their distances on the sheet (at the largest stated scale)
    m_per_pt = max(scales) / georef.PT_PER_M_AT_1

    def fits(a, b):
      dp = math.hypot(a[0][0] - b[0][0], a[0][1] - b[0][1]) * m_per_pt
      dw = math.hypot(a[1][0] - b[1][0], a[1][1] - b[1][1])
      return dw <= 1.2 * dp + math.hypot(*a[2]) + math.hypot(*b[2]) + 20
    groups = [[b for b in out if b is a or fits(a, b)] for a in out]
    out = max(groups, key=len)
    if len(out) < 2:
      return []  # no two agree: none is trusted
  return out


def titel_basemap(res, page_size):
  """Moves map content drawn in the title-block layer to 'geoz' (some exports put the survey there).

  Title-layer items lying entirely between the full-height lines that separate the
  title/legend column(s) from the map. Only for sheets without a base-data layer.
  """
  if 'geoz' in res or 'titel' not in res or not page_size:
    return res
  w, h = page_size
  xs = []
  for fl in res.values():
    for kind, coords, _ in fl:
      if kind != 'L':
        continue
      for c in coords:
        for k in range(0, len(c) - 2, 2):
          x0, y0, x1, y1 = c[k:k + 4]
          if abs(y1 - y0) > 0.75 * h and abs(x1 - x0) < 0.005 * abs(y1 - y0):
            xs.append((x0 + x1) / 2)
  left = [x for x in xs if 0.04 * w < x < 0.45 * w]
  right = [x for x in xs if 0.55 * w < x < 0.96 * w]
  if left:
    xl = max(left)
  else:
    # no separator line: the rightmost empty vertical strip between title column and map
    xl = empty_strip(res, w)
    if xl is None:
      return res
  xr = min(right, default=w)
  inside, rest = [], []
  for kind, coords, st in res['titel']:
    # items of one style are grouped: split the group's rings
    cin = [c for c in coords if xl < min(c[0::2]) and max(c[0::2]) < xr]
    cout = [c for c in coords if not (xl < min(c[0::2]) and max(c[0::2]) < xr)]
    if cin:
      inside.append((kind, cin, st))
    if cout:
      rest.append((kind, cout, st))
  if sum(len(f[1]) for f in inside if f[0] != 'G') < 200:
    return res
  # a survey spreads over the map; tables and legends placed on the map do not
  ix = [v for f in inside if f[0] != 'G' for c in f[1] for v in c[0::2]]
  iy = [v for f in inside if f[0] != 'G' for c in f[1] for v in c[1::2]]
  if (np.percentile(ix, 95) - np.percentile(ix, 5) < 0.3 * (xr - xl) or
      np.percentile(iy, 95) - np.percentile(iy, 5) < 0.3 * h):
    return res
  res = dict(res)
  res['geoz'] = inside
  res['titel'] = rest
  return res


def situation_panel(res, words, page_size):
  """(x0, x1, scale, y0, y1, sections) of the sheet panel headed 'Situation', or None.

  x range: between full-height frame lines. y range: limited by section headings
  ('Schnitt', 'Querschnitt', ...) above or below it in the same column; sections is
  True if the sheet has two or more such headings.
  """
  if not page_size or not words:
    return None
  w, h = page_size
  heights = sorted(wd[3] - wd[1] for wd in words)
  med = heights[len(heights) // 2]
  heads = [wd for wd in words if wd[3] - wd[1] > 1.3 * med]
  labels = [wd for wd in heads if re.match(r'^Situation', wd[4], re.I)]
  if not labels:
    return None
  xs = []
  vsegs = []
  for fl in res.values():
    for kind, coords, _ in fl:
      if kind != 'L':
        continue
      for c in coords:
        for k in range(0, len(c) - 2, 2):
          x0, y0, x1, y1 = c[k:k + 4]
          if abs(y1 - y0) > 0.2 * h and abs(x1 - x0) < 0.01 * abs(y1 - y0):
            vsegs.append(((x0 + x1) / 2, min(y0, y1), max(y0, y1)))
          if abs(y1 - y0) > 0.6 * h and abs(x1 - x0) < 0.01 * abs(y1 - y0):
            xs.append((x0 + x1) / 2)
  sections = [wd for wd in heads if re.match(r'^(Schnitt|Querschnitt|L[äa]ngsschnitt|Ansicht|Detail\b)', wd[4], re.I)]
  # 'Situation, Schnitt 1:200 / 1:50' in the title block is one caption, not two panels
  def caption(lb, wd):
    hh = lb[3] - lb[1]
    same_line = abs((wd[1] + wd[3]) / 2 - (lb[1] + lb[3]) / 2) < 0.5 * hh and 0 < wd[0] - lb[2] < 0.1 * w
    next_line = abs(wd[0] - lb[0]) < hh and 0 <= wd[1] - lb[3] < hh
    return same_line or next_line
  captions = [lb for lb in labels if any(caption(lb, wd) for wd in sections)]
  sections = [wd for wd in sections if not any(caption(lb, wd) for lb in labels)]
  labels = [lb for lb in labels if lb not in captions] or labels
  # the frame of the title block holding such a caption bounds the panel on that side: the
  # nearest long vertical line beside the caption, towards the middle of the sheet
  frames = []
  for cap in captions:
    cx, cy = (cap[0] + cap[2]) / 2, (cap[1] + cap[3]) / 2
    toward_right = cx < w / 2
    best = None
    for fl in res.values():
      for _, coords, _ in fl:
        for c in coords:
          for k in range(0, len(c) - 2, 2):
            x0, y0, x1, y1 = c[k:k + 4]
            if not (abs(x1 - x0) < 1 and min(y0, y1) < cy < max(y0, y1) and abs(y1 - y0) > 0.15 * h):
              continue
            x = (x0 + x1) / 2
            if toward_right and cap[2] < x < 0.4 * w and (best is None or x < best):
              best = x
            if not toward_right and 0.6 * w < x < cap[0] and (best is None or x > best):
              best = x
    if best is not None:
      frames.append((best, toward_right))
  centers = np.array([feat_center(f[1])[:2] for c, fl in res.items() if c != 'titel' for f in fl] or [[-1, -1]])

  def panel_of(lab):
    left = max([x for x in xs if x < lab[0]], default=0.0)
    right = min([x for x in xs if x > lab[2]], default=w)
    # headings of neighbouring panels in the same row bound it too
    row = [wd for wd in sections if abs((wd[1] + wd[3]) / 2 - (lab[1] + lab[3]) / 2) < 0.1 * h]
    right = min([right] + [wd[0] - 0.02 * w for wd in row if wd[0] > lab[2]])
    left = max([left] + [wd[2] + 0.02 * w for wd in row if wd[2] < lab[0]])
    left = max([left] + [x for x, tr in frames if tr and x < lab[0]])
    right = min([right] + [x for x, tr in frames if not tr and x > lab[2]])
    # section headings below or above, within the panel's width and not behind a frame line
    lc, ly = (lab[0] + lab[2]) / 2, (lab[1] + lab[3]) / 2

    def separated(xa, xb, y):
      return any(min(xa, xb) < x < max(xa, xb) and lo <= y <= hi for x, lo, hi in vsegs)
    col = [wd for wd in sections if left < (wd[0] + wd[2]) / 2 < right and
           not separated((wd[0] + wd[2]) / 2, lc, ly) and
           not separated((wd[0] + wd[2]) / 2, lc, (wd[1] + wd[3]) / 2)]
    y0 = lab[1] - 2 * (lab[3] - lab[1]) if any(wd[3] < lab[1] for wd in col) else 0.0
    y1 = min([wd[1] for wd in col if wd[1] > lab[3]], default=h)
    if y1 - y0 < 0.9 * h:
      # a panel in a row of panels: its own frame lines span its height
      local = [x for x, lo, hi in vsegs if min(hi, y1) - max(lo, y0) >= 0.8 * (y1 - y0)]
      left = max([left] + [x for x in local if x < lab[0]])
      right = min([right] + [x for x in local if x > lab[2]])
    n = ((centers[:, 0] > left) & (centers[:, 0] < right) & (centers[:, 1] > y0) & (centers[:, 1] < y1)).sum()
    return n, left, right, y0, y1, [wd for wd in row if abs(wd[0] - 0.02 * w - right) < 1], \
        [wd for wd in row if abs(wd[2] + 0.02 * w - left) < 1]
  # the title block may repeat 'Situation 1:200': take the heading of the panel with the most drawing
  lab = max(labels, key=lambda wd: (panel_of(wd)[0], wd[3] - wd[1]))
  _, left, right, y0, y1, row_r, row_l = panel_of(lab)

  def gutter(lo_x, hi_x):
    """Middle of the widest empty vertical strip in [lo_x, hi_x] within the panel's height."""
    if hi_x - lo_x < 0.01 * w:
      return None
    cov = np.zeros(int(hi_x - lo_x) + 2, dtype=np.int32)
    for fl in res.values():
      for _, coords, _ in fl:
        for c in coords:
          if max(c[1::2]) < y0 or min(c[1::2]) > y1 or max(c[0::2]) - min(c[0::2]) > 0.3 * w:
            continue
          a, b = max(min(c[0::2]), lo_x), min(max(c[0::2]), hi_x)
          if b >= a:
            cov[int(a - lo_x):int(b - lo_x) + 2] += 1
    best, run = None, 0
    for i, v in enumerate(cov[:-1]):
      run = run + 1 if v == 0 else 0
      if run >= 0.003 * w and (best is None or run > best[0]):
        best = (run, lo_x + i - run / 2)
    return best[1] if best else None
  # a heading of a neighbouring panel stands over the middle of its drawing: the gutter between
  # the drawings bounds the panel
  if row_r:
    g = gutter(lab[2] + 0.6 * (right - lab[2]), right)
    right = g if g is not None else right
  if row_l:
    g = gutter(left, lab[0] - 0.6 * (lab[0] - left))
    left = g if g is not None else left
  scale = None
  i = words.index(lab)
  m = re.search(r'1\s*:\s*(\d{2,4})', ' '.join(wd[4] for wd in words[i:i + 4]))
  if m and int(m.group(1)) in (50, 100, 200, 250, 500, 1000):
    scale = int(m.group(1))
  return left, right, scale, y0, y1, len(sections) >= 2


def basemap_panel(res, page_size, cell=4.0, gap=8):
  """(x0, x1, None, y0, y1, True) of the drawing holding most of the grey base-map fills, for sheets
  whose text is drawn as outlines (no 'Situation' heading to read), or None.

  Drawings are split recursively at empty strips >= gap cells wide (XY cut), ignoring frame lines.
  """
  w, h = page_size
  nw, nh = int(w / cell) + 1, int(h / cell) + 1
  occ = np.zeros((nh, nw), bool)
  grey = np.zeros((nh, nw), np.float32)
  for fl in res.values():
    for k, cs, st in fl:
      for co in cs:
        x0, x1, y0, y1 = min(co[0::2]), max(co[0::2]), min(co[1::2]), max(co[1::2])
        if x1 - x0 > 0.6 * w or y1 - y0 > 0.6 * h:
          continue
        i0, i1 = max(int(y0 / cell), 0), min(int(y1 / cell) + 1, nh)
        j0, j1 = max(int(x0 / cell), 0), min(int(x1 / cell) + 1, nw)
        occ[i0:i1, j0:j1] = True
        m = re.match(r'#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$', st.get('c') or '', re.I)
        if k == 'F' and m:
          r, g, b = (int(v, 16) for v in m.groups())
          if max(r, g, b) - min(r, g, b) < 8 and 0x90 <= r <= 0xf0:
            grey[i0:i1, j0:j1] += 1
  leaves = []

  def cut(i0, i1, j0, j1):
    sub = occ[i0:i1, j0:j1]
    if not sub.any():
      return
    rows, cols = np.nonzero(sub.any(1))[0], np.nonzero(sub.any(0))[0]
    i0, i1, j0, j1 = i0 + rows[0], i0 + rows[-1] + 1, j0 + cols[0], j0 + cols[-1] + 1
    sub = occ[i0:i1, j0:j1]
    for axis in (0, 1):
      best, run = None, 0
      for t, v in enumerate(sub.any(axis)):
        run = run + 1 if not v else 0
        if run >= gap and (best is None or run > best[0]):
          best = (run, t - run + 1)
      if best:
        a = best[1] + best[0] // 2
        if axis == 0:
          cut(i0, i1, j0, j0 + a)
          cut(i0, i1, j0 + a, j1)
        else:
          cut(i0, i0 + a, j0, j1)
          cut(i0 + a, i1, j0, j1)
        return
    leaves.append((j0 * cell, j1 * cell, i0 * cell, i1 * cell, float(grey[i0:i1, j0:j1].sum())))
  cut(0, nh, 0, nw)
  total = sum(lf[4] for lf in leaves)
  if not total:
    return None
  x0, x1, y0, y1, g = max(leaves, key=lambda lf: lf[4])
  if g < 0.7 * total or (x1 - x0) * (y1 - y0) > 0.6 * w * h:
    return None
  return x0, x1, None, y0, y1, True


def cut_edges(res, page_size):
  """([x, ...] left, [x, ...] right) where map linework was cut off at a frame drawn without a
  line: >= 30 line ends at the same x (+-1 pt), spread over half the sheet height, in the outer
  45 % of the width, and hardly any linework crossing that x."""
  w, h = page_size
  xs, ys, segs = [], [], []
  for fl in res.values():
    for kind, coords, _ in fl:
      if kind != 'L':
        continue
      for c in coords:
        if len(c) >= 4:
          xs += [c[0], c[-2]]
          ys += [c[1], c[-1]]
          a = np.asarray(c, dtype=float).reshape(-1, 2)
          segs.append(np.column_stack([np.minimum(a[:-1, 0], a[1:, 0]), np.maximum(a[:-1, 0], a[1:, 0])]))
  if not segs:
    return [], []
  xs, ys, segs = np.array(xs), np.array(ys), np.concatenate(segs)
  out = []
  for lo, hi in ((0.04, 0.45), (0.55, 0.96)):
    found = []
    sel = (xs > lo * w) & (xs < hi * w)
    vals, cnt = np.unique(np.round(xs[sel]).astype(int), return_counts=True)
    for v in vals[cnt >= 10]:
      m = sel & (np.abs(xs - v) <= 1)
      if m.sum() < 30 or ys[m].max() - ys[m].min() < 0.5 * h or any(abs(v - f) <= 2 for f in found):
        continue
      crossing = ((segs[:, 0] < v - 2) & (segs[:, 1] > v + 2)).sum()
      if crossing <= 0.1 * m.sum():
        found.append(float(v))
    out.append(found)
  return out


def furniture_columns(res, page_size, matched):
  """x range of the map area: full-height vertical lines that separate a title/legend column.

  A line counts if it spans most of the sheet height, lies in the outer 45 % of the width
  (55 % for a dark line from frame to frame: title and legend columns side by side can take half
  the sheet) and hardly any matched survey linework lies beyond it.
  """
  if not page_size:
    return -1e9, 1e9
  w, h = page_size
  xs = []
  # long vertical segments; a separator may be drawn in a few pieces (e.g. interrupted by a frame)
  segs = []
  for fl in res.values():
    for kind, coords, st in fl:
      if kind != 'L':
        continue
      m = re.match(r'#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$', st.get('c') or '', re.I)
      dark = bool(m) and max(int(v, 16) for v in m.groups()) < 0x60
      for c in coords:
        for k in range(0, len(c) - 2, 2):
          x0, y0, x1, y1 = c[k:k + 4]
          if abs(y1 - y0) > 0.15 * h and abs(x1 - x0) < 0.005 * abs(y1 - y0):  # not hatching
            segs.append(((x0 + x1) / 2, min(y0, y1), max(y0, y1), dark))
  segs.sort()

  def coverage(pieces):
    cover, end = 0.0, -1e9
    for a, b in sorted(pieces):
      if b > end:
        cover += b - max(a, end)
        end = b
    return cover / h
  k = 0
  while k < len(segs):
    j = k
    while j + 1 < len(segs) and segs[j + 1][0] - segs[k][0] < 1.5:
      j += 1
    grp = segs[k:j + 1]
    cover = coverage([(s[1], s[2]) for s in grp])
    if cover > 0.75:
      # a dark line from frame to frame (not a long map or hatch line)
      frame = coverage([(s[1], s[2]) for s in grp if s[3]]) > 0.9
      xs.append((sum(s[0] for s in grp) / len(grp), frame))
    k = j + 1
  mx = matched[:, 0] if len(matched) else np.zeros(0)
  xl, xr = -1e9, 1e9
  # near the middle only lines from frame to frame (not long map lines)
  left = [x for x, fr in xs if 0.04 * w < x < (0.55 if fr else 0.45) * w and (mx < x).mean() < 0.03] if len(mx) else []
  right = [x for x, fr in xs if (0.45 if fr else 0.55) * w < x < 0.96 * w and (mx > x).mean() < 0.03] if len(mx) else []
  if left:
    xl = max(left)
  if right:
    xr = min(right)
  return xl, xr


def split_abbruch(kept, m_per_pt):
  """Moves demolition double-slash (\\\\) markings into the 'abbruch' category."""
  ep_cnt = collections.Counter()
  seg_dups = collections.defaultdict(list)
  all_segs = collections.defaultdict(list)
  cands = []
  for cat in ('projekt', 'vbz', 'bestand', 'other', 'plan'):
    for fi, (kind, coords, st) in enumerate(kept.get(cat, ())):
      col = st.get('c') or ''
      if kind != 'L' or is_grey(col):
        continue
      w = int(round(st['w'] * m_per_pt * 1000))
      key = (cat, col, w)
      for ri, c in enumerate(coords):
        if len(c) != 4:
          for k in range(0, len(c), 2):
            ep_cnt[(key, round(c[k] * m_per_pt * 200), round(c[k + 1] * m_per_pt * 200))] += 1
          continue
        x0, y0 = c[0] * m_per_pt, c[1] * m_per_pt
        x1, y1 = c[2] * m_per_pt, c[3] * m_per_pt
        p0 = (round(x0 * 200), round(y0 * 200))
        p1 = (round(x1 * 200), round(y1 * 200))
        ckey = (key, min(p0, p1), max(p0, p1))
        seg_dups[ckey].append((cat, fi, ri))
        if len(seg_dups[ckey]) > 1:
          continue
        ep_cnt[(key, p0[0], p0[1])] += 1
        ep_cnt[(key, p1[0], p1[1])] += 1
        dx, dy = x1 - x0, y1 - y0
        ln = math.hypot(dx, dy)
        if 0.10 <= ln <= 5.0:
          mx, my = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
          ux, uy = dx / ln, dy / ln
          all_segs[key].append((mx, my, ux, uy, ln))
          if 0.25 <= ln <= 2.20:
            cands.append((ckey, key, x0, y0, x1, y1, mx, my, ux, uy, ln))

  def ep_free(key, x, y):
    gx, gy = round(x * 200), round(y * 200)
    return sum(ep_cnt.get((key, gx + dx, gy + dy), 0) for dx in (-1, 0, 1) for dy in (-1, 0, 1)) <= 1

  by_key = collections.defaultdict(list)
  for item in cands:
    _, key, x0, y0, x1, y1, *_ = item
    if ep_free(key, x0, y0) and ep_free(key, x1, y1):
      by_key[key].append(item)

  abbruch = collections.defaultdict(set)
  for key, segs in by_key.items():
    if len(segs) < 2:
      continue
    s_grid = collections.defaultdict(list)
    for idx, s in enumerate(segs):
      s_grid[(int(math.floor(s[6] / 2.0)), int(math.floor(s[7] / 2.0)))].append(idx)
    a_grid = collections.defaultdict(list)
    for s2 in all_segs[key]:
      a_grid[(int(math.floor(s2[0] / 8.0)), int(math.floor(s2[1] / 8.0)))].append(s2)
    nbs = collections.defaultdict(list)
    for i, s_i in enumerate(segs):
      _, _, _, _, _, _, mx_i, my_i, ux_i, uy_i, ln_i = s_i
      gx, gy = int(math.floor(mx_i / 2.0)), int(math.floor(my_i / 2.0))
      for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
          for j in s_grid.get((gx + dx, gy + dy), ()):
            if j <= i:
              continue
            _, _, _, _, _, _, mx_j, my_j, ux_j, uy_j, ln_j = segs[j]
            if abs(ux_i * ux_j + uy_i * uy_j) < 0.995:
              continue
            if abs(ln_i - ln_j) > 0.12 * max(ln_i, ln_j):
              continue
            vx, vy = mx_j - mx_i, my_j - my_i
            ln = 0.5 * (ln_i + ln_j)
            a_perp = abs(-vx * uy_i + vy * ux_i)
            a_along = abs(vx * ux_i + vy * uy_i)
            dist = math.hypot(vx, vy)
            if 0.06 <= a_perp <= 0.30 and 0.045 * ln <= a_perp <= 0.45 * ln and a_along <= 0.45 * ln and dist <= 0.60:
              nbs[i].append((dist, a_perp, j))
              nbs[j].append((dist, a_perp, i))
    for i in nbs:
      nbs[i].sort()
    for i, nb_i in nbs.items():
      dist, pair_perp, j = nb_i[0]
      nb_j = nbs.get(j)
      if i >= j or not nb_j or nb_j[0][2] != i:
        continue
      if (len(nb_i) >= 2 and nb_i[1][0] <= 1.4 * dist) or (len(nb_j) >= 2 and nb_j[1][0] <= 1.4 * dist):
        continue
      ok = True
      col_near = [0, 0]
      col_tot = [0, 0]
      for side, (idx, partner) in enumerate(((i, j), (j, i))):
        _, _, _, _, _, _, mx, my, ux, uy, ln = segs[idx]
        mx_p, my_p = segs[partner][6], segs[partner][7]
        p_perp = -(mx_p - mx) * uy + (my_p - my) * ux
        ax, ay = int(math.floor(mx / 8.0)), int(math.floor(my / 8.0))
        for dx in (-1, 0, 1):
          for dy in (-1, 0, 1):
            for mx2, my2, ux2, uy2, ln2 in a_grid.get((ax + dx, ay + dy), ()):
              if abs(ux * ux2 + uy * uy2) < 0.985:
                continue
              vx, vy = mx2 - mx, my2 - my
              if vx * vx + vy * vy < 1e-6 or (abs(mx2 - mx_p) < 1e-4 and abs(my2 - my_p) < 1e-4):
                continue
              perp = -vx * uy + vy * ux
              a_perp = abs(perp)
              a_along = abs(vx * ux + vy * uy)
              if a_perp < 0.035 and abs(ln - ln2) <= 0.25 * ln:
                if 0.8 * ln <= a_along <= 1.85 * ln:
                  col_near[side] += 1
                if 0.8 * ln <= a_along <= 3.4 * ln:
                  col_tot[side] += 1
              if a_along <= 0.45 * ln and ln2 >= 0.65 * ln:
                if (perp * p_perp < 0 and a_perp <= 1.6 * pair_perp) or (perp * p_perp > 0 and a_perp <= 2.4 * pair_perp):
                  ok = False
                  break
            if not ok:
              break
          if not ok:
            break
        if not ok:
          break
      if ok and not (col_near[0] >= 1 and col_near[1] >= 1 and (col_tot[0] + col_tot[1]) >= 3):
        for ckey in (segs[i][0], segs[j][0]):
          for cat, fi, ri in seg_dups[ckey]:
            abbruch[(cat, fi)].add(ri)

  if not abbruch:
    return
  ab_list = kept.setdefault('abbruch', [])
  for cat in ('projekt', 'vbz', 'bestand', 'other', 'plan'):
    fl = kept.get(cat)
    if not fl or not any(c == cat for c, _ in abbruch):
      continue
    new_fl = []
    for fi, (kind, coords, st) in enumerate(fl):
      bad = abbruch.get((cat, fi))
      if not bad or (cat == 'plan' and len(bad) < len(coords)):
        new_fl.append((kind, coords, st))
        continue
      ab_list.append((kind, [coords[ri] for ri in sorted(bad)], st))
      rem = [c for ri, c in enumerate(coords) if ri not in bad]
      if rem:
        new_fl.append((kind, rem, st))
    kept[cat] = new_fl


DRITT_HEX = {
    '#9c7713', '#a18300', '#b28f00', '#996600', '#997e41', '#945429',
    '#803300', '#93705d', '#c0c066', '#998d6b', '#caa993',
}
BEST_TREE_HEX = {'#6c8c76', '#7a7860', '#919168'}
BEST_FIXED_HEX = {'#99aa66', '#a09e95', '#ebe4dc', '#d9ddb9'}


def _is_circle_ring(xs, ys, min_diam=1.2, max_diam=15.0):
  if len(xs) < 12:
    return False
  if abs(float(xs[0] - xs[-1])) > 0.40 or abs(float(ys[0] - ys[-1])) > 0.40:
    return False
  w = float(xs.max() - xs.min())
  h = float(ys.max() - ys.min())
  if w < min_diam or h < min_diam or w > max_diam or h > max_diam:
    return False
  if min(w, h) / max(w, h) < 0.72:
    return False
  cx, cy = float(xs.max() + xs.min()) * 0.5, float(ys.max() + ys.min()) * 0.5
  rads = np.hypot(xs - cx, ys - cy)
  mean_r = float(rads.mean())
  if mean_r < min_diam * 0.4:
    return False
  return float(rads.std()) / mean_r < 0.14


def _is_curved_icon_ring(xs, ys, min_d=0.08, max_d=1.5):
  if _is_circle_ring(xs, ys, min_d, max_d):
    return True
  if len(xs) < 8:
    return False
  w = float(xs.max() - xs.min())
  h = float(ys.max() - ys.min())
  span = w if w >= h else h
  if span < min_d or span > max_d:
    return False
  dx = np.diff(xs, append=xs[0])
  dy = np.diff(ys, append=ys[0])
  seglens = np.hypot(dx, dy)
  nz = seglens[seglens > 1e-4]
  if len(nz) < 7:
    return False
  long_edges = int(np.sum(nz > 0.25 * span))
  short_edges = int(np.sum(nz <= 0.20 * span))
  return long_edges <= 2 and short_edges >= len(nz) - 2


def _fit_circle_arc(xs, ys, r_min=0.85, r_max=9.5):
  n = len(xs)
  if n < 5 or n > 40:
    return None
  chord = math.hypot(float(xs[0] - xs[-1]), float(ys[0] - ys[-1]))
  if chord < 0.15 or chord > 2.0 * r_max:
    return None
  p1x, p1y = float(xs[0]), float(ys[0])
  p2x, p2y = float(xs[n // 2]), float(ys[n // 2])
  p3x, p3y = float(xs[-1]), float(ys[-1])
  if math.hypot(p2x - p1x, p2y - p1y) < 0.04 or math.hypot(p3x - p2x, p3y - p2y) < 0.04:
    return None
  d = 2.0 * (p1x * (p2y - p3y) + p2x * (p3y - p1y) + p3x * (p1y - p2y))
  if abs(d) < 1e-5:
    return None
  s1 = p1x * p1x + p1y * p1y
  s2 = p2x * p2x + p2y * p2y
  s3 = p3x * p3x + p3y * p3y
  ux = (s1 * (p2y - p3y) + s2 * (p3y - p1y) + s3 * (p1y - p2y)) / d
  uy = (s1 * (p3x - p2x) + s2 * (p1x - p3x) + s3 * (p2x - p1x)) / d
  r = math.hypot(p1x - ux, p1y - uy)
  if r < r_min or r > r_max:
    return None
  steps = np.hypot(np.diff(xs), np.diff(ys))
  if float(steps.max()) > max(0.65, 0.45 * r):
    return None
  dists = np.abs(np.hypot(xs - ux, ys - uy) - r)
  if float(dists.max()) > max(0.045, 0.035 * r):
    return None
  ang_span = 2.0 * math.asin(min(1.0, chord / (2.0 * r)))
  if ang_span < 0.08:
    return None
  return ux, uy, r, ang_span


def _fit_closed_canopy(xs, ys, d_min=1.7, d_max=18.0):
  if len(xs) < 12:
    return None
  if abs(float(xs[0] - xs[-1])) > 0.45 or abs(float(ys[0] - ys[-1])) > 0.45:
    return None
  if math.hypot(float(xs[0] - xs[-1]), float(ys[0] - ys[-1])) > 0.45:
    return None
  w = float(xs.max() - xs.min())
  h = float(ys.max() - ys.min())
  if w < d_min or h < d_min or w > d_max or h > d_max:
    return None
  if min(w, h) / max(w, h) < 0.72:
    return None
  cx, cy = float(xs.max() + xs.min()) * 0.5, float(ys.max() + ys.min()) * 0.5
  rads = np.hypot(xs - cx, ys - cy)
  rmax = float(rads.max())
  if rmax < d_min * 0.45:
    return None
  outer = rads[rads >= 0.82 * rmax]
  if len(outer) < 0.60 * len(rads):
    return None
  r = float(outer.mean())
  if float(outer.std()) / r > 0.065:
    return None
  is_notched = float(rads.min()) <= 0.78 * r and float(rads.std()) / float(rads.mean()) >= 0.08
  return cx, cy, r, is_notched


def _is_scalloped_chain(xs, ys, max_sub):
  if max_sub < 6 or len(xs) < 15:
    return None
  dx = np.diff(xs)
  dy = np.diff(ys)
  ds = np.hypot(dx, dy)
  keep = np.concatenate([[True], ds > 1e-3])
  xs, ys = xs[keep], ys[keep]
  n = len(xs)
  if n < 15:
    return None
  dx = np.diff(xs)
  dy = np.diff(ys)
  ds = np.hypot(dx, dy)
  if float(ds.max()) > 3.0 or float(np.median(ds)) > 0.65:
    return None
  w = float(xs.max() - xs.min())
  h = float(ys.max() - ys.min())
  if max(w, h) < 1.2 or max(w, h) > 20.0 or min(w, h) < 0.8:
    return None
  angs = np.arctan2(dy, dx)
  turns = (angs[1:] - angs[:-1] + math.pi) % (2.0 * math.pi) - math.pi
  if len(turns) < 4 or float(np.mean(turns[:-1] * turns[1:] > 0)) < 0.22:
    return None
  notches = 0
  for i in range(1, len(turns) - 1):
    t0, t1, t2 = turns[i - 1], turns[i], turns[i + 1]
    s0, s1 = ds[i], ds[i + 1]
    if 0.06 <= s0 <= 1.2 and 0.06 <= s1 <= 1.2:
      if abs(t1) >= 0.9 and t0 * t1 < 0 and t2 * t1 < 0 and abs(t0) >= 0.30 and abs(t2) >= 0.30:
        notches += 1
  min_notches = 6 if max(w, h) > 6.5 else 3
  if notches < min_notches or notches < n / 8.5:
    return None
  cx = float(xs.max() + xs.min()) * 0.5
  cy = float(ys.max() + ys.min()) * 0.5
  r = max(w, h) * 0.5
  closed = math.hypot(float(xs[-1] - xs[0]), float(ys[-1] - ys[0])) <= 0.45
  return cx, cy, r, closed, xs, ys


def _point_in_poly(x, y, px, py):
  inside = False
  n = len(px)
  j = n - 1
  for i in range(n):
    yi, yj = float(py[i]), float(py[j])
    xi, xj = float(px[i]), float(px[j])
    if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi + 1e-12) + xi:
      inside = not inside
    j = i
  return inside


def _parse_hex_color(c):
  r, g, b = int(c[1:3], 16) / 255.0, int(c[3:5], 16) / 255.0, int(c[5:7], 16) / 255.0
  h, l, s = colorsys.rgb_to_hls(r, g, b)
  return r, g, b, h * 360.0, l, s, max(r, g, b) - min(r, g, b)


def _detect_tree_rings(ring_items, col_info, style_rings, has_taupe_bestand, ring_refs=None):
  """Detects existing and project tree crowns, notches, and concentric trunks."""
  tree_cat = {}
  best_cand = []
  proj_cand = []
  confirmed_trees = []
  scalloped_canopies = []
  scalloped_best_styles = set()

  for idx, (k, c, a, xs, ys, _) in enumerate(ring_items):
    if k == 2:
      continue
    _, _, _, h_deg, l, s, ch = col_info[c]
    w = float(xs.max() - xs.min())
    h = float(ys.max() - ys.min())
    span = w if w >= h else h
    if c in DRITT_HEX or (24 <= h_deg <= 54 and s >= 0.22 and 0.15 <= l <= 0.65):
      continue
    if 110 <= h_deg <= 178 and s >= 0.30 and 0.20 <= l <= 0.68 and span <= 18.0:
      if k == 1 and len(xs) <= 5 and (len(xs) < 2 or float(np.hypot(np.diff(xs), np.diff(ys)).max()) >= 1.0):
        continue
      tree_cat[idx] = 'projekt_baeume'
      if span >= 1.2:
        confirmed_trees.append((
            'projekt_baeume',
            float(xs.max() + xs.min()) * 0.5,
            float(ys.max() + ys.min()) * 0.5,
            span * 0.5,
        ))
      continue
    if c in BEST_TREE_HEX and a < 100 and span <= 15.0:
      tree_cat[idx] = 'bestand_baeume'
      if span >= 1.2:
        confirmed_trees.append((
            'bestand_baeume',
            float(xs.max() + xs.min()) * 0.5,
            float(ys.max() + ys.min()) * 0.5,
            span * 0.5,
        ))
      continue
    if k == 0 and 100 <= h_deg <= 150 and s >= 0.25 and l >= 0.68:
      fc = _fit_closed_canopy(xs, ys, 1.2, 15.0)
      if fc is not None:
        tree_cat[idx] = 'bestand_baeume'
        confirmed_trees.append(('bestand_baeume', fc[0], fc[1], fc[2]))
        continue

    if span > 18.5:
      continue
    if (h_deg <= 18 or h_deg >= 345) and s >= 0.60 and 0.25 <= l <= 0.60:
      proj_cand.append(idx)
    elif has_taupe_bestand and c == '#000000' and a == 100:
      proj_cand.append(idx)
    elif (ch < 0.08 and c != '#c6c6d4') or (has_taupe_bestand and c == '#4a3f47'):
      best_cand.append(idx)

  for target_cat, cand_idxs in (('projekt_baeume', proj_cand), ('bestand_baeume', best_cand)):
    if not cand_idxs:
      continue
    cand_grid = collections.defaultdict(list)
    for idx in cand_idxs:
      _, _, _, xs, ys, _ = ring_items[idx]
      gx = int(math.floor(float(xs[0]) / 4.0))
      gy = int(math.floor(float(ys[0]) / 4.0))
      cand_grid[(gx, gy)].append(idx)

    def nearby_cands(xc, yc, rad):
      g0x, g1x = int(math.floor((xc - rad) / 4.0)), int(math.floor((xc + rad) / 4.0))
      g0y, g1y = int(math.floor((yc - rad) / 4.0)), int(math.floor((yc + rad) / 4.0))
      out = []
      for gx in range(g0x, g1x + 1):
        for gy in range(g0y, g1y + 1):
          out.extend(cand_grid.get((gx, gy), ()))
      return out

    def find_concentric_trunks(xc, yc, r, exclude_idx=-1):
      r_lim = min(0.75, 0.42 * r)
      trunks = []
      for j in nearby_cands(xc, yc, r_lim + 1.5):
        if j == exclude_idx:
          continue
        _, _, _, xsj, ysj, nj = ring_items[j]
        if nj < 6 or nj > 40:
          continue
        if abs(float(xsj[0]) - xc) > r_lim + 0.2 or abs(float(ysj[0]) - yc) > r_lim + 0.2:
          continue
        rads = np.hypot(xsj - xc, ysj - yc)
        rmax, rmin = float(rads.max()), float(rads.min())
        if rmax <= r_lim and rmin >= 0.05 and float(rads.std()) <= 0.045:
          if math.hypot(float(xsj[0] - xsj[-1]), float(ysj[0] - ysj[-1])) <= 0.15:
            tcx, tcy = float(xsj.max() + xsj.min()) * 0.5, float(ysj.max() + ysj.min()) * 0.5
            if math.hypot(tcx - xc, tcy - yc) <= 0.35:
              trunks.append(j)
          else:
            trunks.append(j)
      return trunks

    for idx in cand_idxs:
      if idx in tree_cat:
        continue
      _, _, a, xs, ys, _ = ring_items[idx]
      fc = _fit_closed_canopy(xs, ys, 1.7, 18.0)
      if fc is None:
        continue
      xc, yc, r, is_notched = fc
      trunks = find_concentric_trunks(xc, yc, r, exclude_idx=idx)
      if is_notched or trunks or a < 100:
        tree_cat[idx] = target_cat
        for tj in trunks:
          tree_cat[tj] = target_cat
        confirmed_trees.append((target_cat, xc, yc, r))

    chains = []
    cur = None
    for idx in cand_idxs:
      k, c, a, xs, ys, n = ring_items[idx]
      if k != 1:
        if cur is not None:
          chains.append(cur)
          cur = None
        continue
      key = (c, a)
      if cur is not None:
        ckey, cxs, cys, cidxs, max_sub = cur
        if (
            ckey == key
            and idx == cidxs[-1] + 1
            and math.hypot(float(cxs[-1] - xs[0]), float(cys[-1] - ys[0])) <= 0.15
        ):
          cxs.extend(xs[1:])
          cys.extend(ys[1:])
          cidxs.append(idx)
          if n > max_sub:
            cur[4] = n
          if (
              len(cxs) >= 15
              and math.hypot(float(cxs[-1] - cxs[0]), float(cys[-1] - cys[0])) <= 0.15
          ):
            chains.append(cur)
            cur = None
          continue
        chains.append(cur)
        cur = None
      cur = [key, list(xs), list(ys), [idx], n]
      if len(xs) >= 15 and math.hypot(float(xs[-1] - xs[0]), float(ys[-1] - ys[0])) <= 0.15:
        chains.append(cur)
        cur = None
    if cur is not None:
      chains.append(cur)

    for (c, a), cxs, cys, cidxs, max_sub in chains:
      sc = _is_scalloped_chain(np.asarray(cxs), np.asarray(cys), max_sub)
      if sc is None:
        continue
      xc, yc, r, closed, sxs, sys = sc
      for ci_idx in cidxs:
        tree_cat[ci_idx] = target_cat
      trunks = find_concentric_trunks(xc, yc, r)
      for tj in trunks:
        tree_cat[tj] = target_cat
      confirmed_trees.append((target_cat, xc, yc, r))
      scalloped_canopies.append((target_cat, c, sxs, sys, closed))
      if target_cat == 'bestand_baeume' and c != '#000000':
        scalloped_best_styles.add((c, a))

    clusters = []
    cl_grid = collections.defaultdict(list)
    for idx in cand_idxs:
      if idx in tree_cat:
        continue
      k, _, a, xs, ys, _ = ring_items[idx]
      if k != 1:
        continue
      res = _fit_circle_arc(xs, ys)
      if res is None:
        continue
      ux, uy, r, _ = res
      angs = np.arctan2(ys - uy, xs - ux)
      bins = set(((angs + math.pi) / (2.0 * math.pi) * 16).astype(int) % 16)
      cgx, cgy = int(math.floor(ux / 2.0)), int(math.floor(uy / 2.0))
      placed = False
      for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
          for cl in cl_grid.get((cgx + dx, cgy + dy), ()):
            if math.hypot(ux - cl['ux'], uy - cl['uy']) <= 0.45 and abs(r - cl['R']) <= max(0.30, 0.10 * cl['R']):
              w = cl['n']
              cl['ux'] = (cl['ux'] * w + ux) / (w + 1)
              cl['uy'] = (cl['uy'] * w + uy) / (w + 1)
              cl['R'] = (cl['R'] * w + r) / (w + 1)
              cl['n'] += 1
              cl['idxs'].append(idx)
              cl['bins'].update(bins)
              if a < 100:
                cl['semi'] = True
              placed = True
              break
          if placed:
            break
        if placed:
          break
      if not placed:
        cl = {'ux': ux, 'uy': uy, 'R': r, 'n': 1, 'idxs': [idx], 'bins': set(bins), 'semi': a < 100}
        clusters.append(cl)
        cl_grid[(cgx, cgy)].append(cl)

    for cl in clusters:
      if cl['n'] < 2:
        continue
      ux, uy, r = cl['ux'], cl['uy'], cl['R']
      arc_set = set(cl['idxs'])
      tol = max(0.09, 0.045 * r)
      for j in nearby_cands(ux, uy, r + 2.0):
        if j in arc_set or j in tree_cat:
          continue
        kj, _, _, xsj, ysj, nj = ring_items[j]
        if kj != 1 or nj < 5 or nj > 30:
          continue
        if abs(float(xsj[0]) - ux) > r + 0.5 or abs(float(ysj[0]) - uy) > r + 0.5:
          continue
        steps = np.hypot(np.diff(xsj), np.diff(ysj))
        if float(steps.max()) > max(0.65, 0.45 * r):
          continue
        rads = np.hypot(xsj - ux, ysj - uy)
        on_circle = np.abs(rads - r) <= tol
        if on_circle.all() and math.hypot(float(xsj[0] - xsj[-1]), float(ysj[0] - ysj[-1])) >= 0.15:
          cl['idxs'].append(j)
          arc_set.add(j)
          angs = np.arctan2(ysj - uy, xsj - ux)
          cl['bins'].update(((angs + math.pi) / (2.0 * math.pi) * 16).astype(int) % 16)
        elif int(on_circle.sum()) >= max(4, nj - 2) and float(rads.max()) <= r + tol and 0.18 * r <= float(rads.min()) <= 0.90 * r:
          cl['idxs'].append(j)
          arc_set.add(j)
          angs = np.arctan2(ysj - uy, xsj - ux)
          cl['bins'].update(((angs + math.pi) / (2.0 * math.pi) * 16).astype(int) % 16)

      ep_list = []
      for ai in cl['idxs']:
        _, _, _, axs, ays, _ = ring_items[ai]
        ep_list.append((float(axs[0]), float(ays[0])))
        ep_list.append((float(axs[-1]), float(ays[-1])))
      eps = np.array(ep_list)

      notches = []
      half_notches = []
      for j in nearby_cands(ux, uy, r + 2.0):
        if j in arc_set or j in tree_cat:
          continue
        kj, _, _, xsj, ysj, nj = ring_items[j]
        if kj != 1 or nj < 2 or nj > 6:
          continue
        if abs(float(xsj[0]) - ux) > r + 0.5 or abs(float(ysj[0]) - uy) > r + 0.5:
          continue
        rads = np.hypot(xsj - ux, ysj - uy)
        rmax, rmin = float(rads.max()), float(rads.min())
        if rmax <= r + 0.15 and 0.18 * r <= rmin <= 0.90 * r:
          d0 = float(np.hypot(eps[:, 0] - xsj[0], eps[:, 1] - ysj[0]).min())
          d1 = float(np.hypot(eps[:, 0] - xsj[-1], eps[:, 1] - ysj[-1]).min())
          if nj >= 3 and max(d0, d1) <= 0.08:
            notches.append(j)
          elif nj == 2 and min(d0, d1) <= 0.05 and rmin >= 0.60 * r:
            inner = (float(xsj[-1]), float(ysj[-1])) if d0 <= d1 else (float(xsj[0]), float(ysj[0]))
            half_notches.append((j, inner[0], inner[1]))
      for a_idx in range(len(half_notches)):
        for b_idx in range(a_idx + 1, len(half_notches)):
          ja, ax, ay = half_notches[a_idx]
          jb, bx, by = half_notches[b_idx]
          if math.hypot(ax - bx, ay - by) <= 0.05:
            notches.append(ja)
            notches.append(jb)

      trunks = find_concentric_trunks(ux, uy, r)
      has_trunk = len(trunks) > 0
      if (
          (cl['n'] >= 4 and len(cl['bins']) >= 7 and (len(notches) >= 2 or has_trunk or cl['semi']))
          or len(notches) >= 2
          or (has_trunk and len(cl['bins']) >= 4)
      ):
        for ai in cl['idxs']:
          tree_cat[ai] = target_cat
        for ni in notches:
          tree_cat[ni] = target_cat
        for ti in trunks:
          tree_cat[ti] = target_cat
        confirmed_trees.append((target_cat, ux, uy, r))

  if confirmed_trees:
    ct_grid = collections.defaultdict(list)
    for tcat, ux, uy, r in confirmed_trees:
      ct_grid[(int(math.floor(ux / 2.0)), int(math.floor(uy / 2.0)))].append((tcat, ux, uy, r))
    for idx, (k, c, a, xs, ys, _) in enumerate(ring_items):
      if k == 2 or idx in tree_cat:
        continue
      w = float(xs.max() - xs.min())
      h = float(ys.max() - ys.min())
      span = w if w >= h else h
      if span < 0.08 or span > 1.5 or (k == 0 and a < 100):
        continue
      cx, cy = float(xs.max() + xs.min()) * 0.5, float(ys.max() + ys.min()) * 0.5
      cgx, cgy = int(math.floor(cx / 2.0)), int(math.floor(cy / 2.0))
      nearby_ct = []
      for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
          nearby_ct.extend(ct_grid.get((cgx + dx, cgy + dy), ()))
      if not nearby_ct:
        continue
      _, _, _, h_deg, l, s, _ = col_info[c]
      if c in DRITT_HEX or (24 <= h_deg <= 54 and s >= 0.22 and 0.15 <= l <= 0.65):
        continue
      for tcat, ux, uy, r in nearby_ct:
        if math.hypot(cx - ux, cy - uy) <= 0.35 and span <= min(1.5, 0.85 * r):
          if len(xs) >= 6:
            rads = np.hypot(xs - ux, ys - uy)
            if _is_circle_ring(xs, ys, 0.10, min(1.5, 0.85 * r)) or (
                float(rads.max()) <= min(0.75, 0.42 * r)
                and float(rads.min()) >= 0.04
                and float(rads.std()) <= 0.045
            ):
              tree_cat[idx] = tcat
              break

    if ring_refs is not None:
      feat_idxs = collections.defaultdict(list)
      for idx, (fi, _) in enumerate(ring_refs):
        feat_idxs[fi].append(idx)
      for fi, fidxs in feat_idxs.items():
        if len(fidxs) != 4 or any(i in tree_cat for i in fidxs):
          continue
        if not all(ring_items[i][0] == 1 and 3 <= ring_items[i][5] <= 7 for i in fidxs):
          continue
        _, c, a, _, _, _ = ring_items[fidxs[0]]
        all_xs = np.concatenate([ring_items[i][3] for i in fidxs])
        all_ys = np.concatenate([ring_items[i][4] for i in fidxs])
        w = float(all_xs.max() - all_xs.min())
        h = float(all_ys.max() - all_ys.min())
        if w < 0.10 or h < 0.10 or w > 1.0 or h > 1.0 or min(w, h) / max(w, h) < 0.72:
          continue
        cx = float(all_xs.max() + all_xs.min()) * 0.5
        cy = float(all_ys.max() + all_ys.min()) * 0.5
        rads = np.hypot(all_xs - cx, all_ys - cy)
        if float(rads.std()) / max(float(rads.mean()), 1e-6) >= 0.14:
          continue
        matched_tcat = None
        if (c, a) in scalloped_best_styles and max(w, h) <= 0.75:
          matched_tcat = 'bestand_baeume'
        else:
          for tcat, can_c, cxs, cys, closed in scalloped_canopies:
            if c != can_c:
              continue
            if (
                cx < float(cxs.min()) - 0.5
                or cx > float(cxs.max()) + 0.5
                or cy < float(cys.min()) - 0.5
                or cy > float(cys.max()) + 0.5
            ):
              continue
            dmin = float(np.hypot(cxs - cx, cys - cy).min())
            if closed:
              if dmin >= 0.20 and _point_in_poly(cx, cy, cxs, cys):
                matched_tcat = tcat
                break
            elif 0.20 <= dmin <= 4.8:
              matched_tcat = tcat
              break
        if matched_tcat is not None:
          for i in fidxs:
            tree_cat[i] = matched_tcat

  return tree_cat


PROJ_SIT_FILL_HEX = frozenset({
    '#ffa8a8',
    '#ff8c8c',
    '#ff7070',
    '#ff5454',
    '#ff9999',
    '#ffffa8',
    '#fffc91',
})


def _classify_flat_rings(ring_items, rd_all, col_info, style_rings, n_chromatic, ring_refs=None):
  """Classifies flat-plan rings into geoz, bestand, trees, projekt, areas, and dritt."""
  has_taupe_bestand = style_rings[(1, '#4a3f47', 100)] > 5000 and n_chromatic < 100
  has_opaque_black = style_rings[(1, '#000000', 100)] > 500
  tree_cat = _detect_tree_rings(
      ring_items, col_info, style_rings, has_taupe_bestand, ring_refs=ring_refs
  )
  feat_ring_cnt = collections.Counter()
  if ring_refs is not None:
    for fi, _ in ring_refs:
      feat_ring_cnt[fi] += 1
  style_max_span = collections.defaultdict(float)
  style_tiny_cnt = collections.Counter()
  style_tri_cnt = collections.Counter()
  for idx, (k, c, a, xs, ys, n) in enumerate(ring_items):
    if k != 0 or idx in tree_cat:
      continue
    w = float(xs.max() - xs.min())
    h = float(ys.max() - ys.min())
    span = w if w >= h else h
    key = (k, c, a)
    if span > style_max_span[key]:
      style_max_span[key] = span
    if span <= 0.20:
      style_tiny_cnt[key] += 1
    if (ring_refs is None or feat_ring_cnt[ring_refs[idx][0]] == 1) and (
        n == 3
        or (n == 4 and abs(float(xs[0] - xs[-1])) < 1e-3 and abs(float(ys[0] - ys[-1])) < 1e-3)
    ):
      style_tri_cnt[key] += 1

  cats = []
  pos = 0
  for idx, (k, c, a, xs, ys, n) in enumerate(ring_items):
    rd = rd_all[pos : pos + n]
    pos += n
    if idx in tree_cat:
      cats.append(tree_cat[idx])
      continue
    _, _, _, h_deg, l, s, ch = col_info[c]
    w = float(xs.max() - xs.min())
    h = float(ys.max() - ys.min())
    span = w if w >= h else h
    if c in DRITT_HEX or (24 <= h_deg <= 54 and s >= 0.22 and 0.15 <= l <= 0.65):
      cat = 'dritt'
    elif has_taupe_bestand and c == '#000000' and a == 100:
      cat = 'projekt'
    elif ch < 0.08 or (s < 0.25 and 195 <= h_deg <= 265 and l >= 0.60) or c in BEST_FIXED_HEX or (has_taupe_bestand and c == '#4a3f47'):
      if c in BEST_FIXED_HEX or (has_taupe_bestand and c == '#4a3f47') or (c == '#c6c6d4' and has_opaque_black):
        cat = 'bestand'
      elif a < 100 and has_opaque_black and c != '#ffffff':
        cat = 'bestand'
      elif l > 0.97:
        lo_i = max(0, idx - 20)
        hi_i = min(len(ring_items), idx + 21)
        near_proj = any(col_info[ring_items[m][1]][6] >= 0.15 for m in range(lo_i, hi_i))
        cat = 'projekt' if near_proj else 'bestand'
      elif k == 0 and l >= 0.80:
        cat = 'geoz'
      elif k == 1:
        cat = 'geoz' if ((rd < 0.30).mean() >= 0.60 and np.median(rd) <= 0.22) else 'bestand'
      elif k == 0:
        cat = 'geoz' if (span <= 0.50 and (rd < 0.35).any()) else 'bestand'
      else:
        cat = 'geoz' if (rd < 0.45).any() else 'bestand'
    else:
      if k == 0:
        key = (0, c, a)
        is_single = ring_refs is None or feat_ring_cnt[ring_refs[idx][0]] == 1
        if c == '#ff0000':
          if a == 100 and n in (4, 5) and span <= 0.032 and style_tiny_cnt[key] >= 200:
            cat = 'projekt_flaeche'
          else:
            cat = 'projekt'
        elif c in PROJ_SIT_FILL_HEX or (c == '#ffff80' and span <= 2.5):
          cat = 'projekt'
        elif l >= 0.62 or a < 85:
          if style_max_span[key] <= 1.5 and style_tiny_cnt[key] < 30:
            cat = 'projekt'
          elif (
              is_single
              and (h_deg <= 25 or h_deg >= 342)
              and _is_curved_icon_ring(xs, ys, 0.08, 1.5)
          ):
            cat = 'projekt'
          elif (
              is_single
              and (h_deg <= 20 or h_deg >= 340)
              and style_tri_cnt[key] < 10
              and 0.08 <= span <= 0.65
              and not (span <= 0.20 and style_tiny_cnt[key] >= 20)
          ):
            cat = 'projekt'
          else:
            cat = 'projekt_flaeche'
        else:
          cat = 'projekt'
      elif k == 1 and (l >= 0.64 or (a < 100 and (h_deg <= 25 or h_deg >= 330))):
        if (c == '#ff0000' and a >= 40 and span <= 2.0) or c in PROJ_SIT_FILL_HEX:
          cat = 'projekt'
        else:
          cat = 'projekt_flaeche'
      else:
        cat = 'projekt'
    cats.append(cat)
  return cats


def split_flat_plan(kept, ref, affine):
  """Splits unlayered 'plan' features into geoz, bestand, trees, projekt, areas, and dritt."""
  fl = kept.get('plan')
  if not fl:
    return
  col_info = {}
  style_rings = collections.Counter()
  n_chromatic = 0
  all_pts = []
  ring_items = []
  ring_refs = []
  for fi, (kind, coords, st) in enumerate(fl):
    c = (st.get('c') or '#000000').lower()
    if c not in col_info:
      col_info[c] = _parse_hex_color(c)
    _, _, _, _, _, _, ch = col_info[c]
    a = int(round(st.get('a', 1.0) * 100))
    k = 1 if kind == 'L' else (2 if kind == 'G' else 0)
    style_rings[(k, c, a)] += len(coords)
    if ch >= 0.15:
      n_chromatic += len(coords)
    for ri, co in enumerate(coords):
      pts = np.asarray(co, dtype=np.float64).reshape(-1, 2)
      lv = georef.apply_affine(affine, pts)
      all_pts.append(lv)
      ring_items.append((k, c, a, lv[:, 0], lv[:, 1], len(lv)))
      ring_refs.append((fi, ri))
  if not all_pts:
    return
  pts_arr = np.vstack(all_pts)
  rd_all = georef.match_dist(ref, [1.0, 0.0, 0.0, 0.0, 1.0, 0.0], pts_arr)
  cats = _classify_flat_rings(
      ring_items, rd_all, col_info, style_rings, n_chromatic, ring_refs=ring_refs
  )

  feat_ring_idxs = collections.defaultdict(list)
  for idx, (fi, _) in enumerate(ring_refs):
    feat_ring_idxs[fi].append(idx)

  prev_cobble = False
  for fi, fidxs in sorted(feat_ring_idxs.items()):
    if len(fidxs) < 4 or fl[fi][0] != 'L':
      prev_cobble = False
      continue
    st = fl[fi][2]
    c = (st.get('c') or '#000000').lower()
    if c != '#ff0000' or any(cats[i] != 'projekt' for i in fidxs):
      prev_cobble = False
      continue
    all_x = np.concatenate([ring_items[i][3] for i in fidxs])
    all_y = np.concatenate([ring_items[i][4] for i in fidxs])
    fspan = max(float(all_x.max() - all_x.min()), float(all_y.max() - all_y.min()))
    if fspan < 1.5:
      prev_cobble = False
      continue
    sub_spans = []
    lens = []
    closed = 0
    for i in fidxs:
      _, _, _, xs, ys, n = ring_items[i]
      lens.append(n)
      sub_spans.append(max(float(xs.max() - xs.min()), float(ys.max() - ys.min())))
      if n >= 3 and math.hypot(float(xs[0] - xs[-1]), float(ys[0] - ys[-1])) < 0.02:
        closed += 1
    max_sub = max(sub_spans)
    if max_sub <= 0.12 and closed >= 0.6 * len(fidxs) and (len(fidxs) >= 7 or min(lens) >= 5):
      for i in fidxs:
        cats[i] = 'projekt_flaeche'
      prev_cobble = False
    elif (
        st.get('w', 1.0) <= 0.16
        and max(lens) <= 3
        and max_sub <= 0.85
        and (
            (len(fidxs) >= 30 and sum(1 for l_i in lens if l_i == 3) >= 4)
            or (prev_cobble and len(fidxs) >= 6)
        )
    ):
      for i in fidxs:
        cats[i] = 'projekt_flaeche'
      prev_cobble = True
    else:
      prev_cobble = False

  for fi, fidxs in feat_ring_idxs.items():
    if len(fidxs) <= 1 or fl[fi][0] != 'L':
      continue
    t_idxs = [i for i in fidxs if cats[i] in ('bestand_baeume', 'projekt_baeume')]
    nt_idxs = [i for i in fidxs if cats[i] not in ('bestand_baeume', 'projekt_baeume')]
    if not t_idxs or not nt_idxs:
      continue
    tcat = cats[t_idxs[0]]
    tx = np.concatenate([ring_items[i][3] for i in t_idxs])
    ty = np.concatenate([ring_items[i][4] for i in t_idxs])
    tx0, tx1, ty0, ty1 = float(tx.min()), float(tx.max()), float(ty.min()), float(ty.max())
    for i in nt_idxs:
      _, _, _, xs, ys, n = ring_items[i]
      if (
          n <= 15
          and float(xs.max()) >= tx0 - 3.0
          and float(xs.min()) <= tx1 + 3.0
          and float(ys.max()) >= ty0 - 3.0
          and float(ys.min()) <= ty1 + 3.0
      ):
        cats[i] = tcat

  feat_cat = {}
  feat_best = collections.defaultdict(lambda: collections.defaultdict(float))
  for idx, ((fi, _), cat) in enumerate(zip(ring_refs, cats)):
    k, _, _, xs, ys, _ = ring_items[idx]
    w = float(xs.max() - xs.min())
    h = float(ys.max() - ys.min())
    span = max(w, h, 1e-4)
    if k == 1:
      feat_best[fi][cat] += span
    else:
      if span > feat_best[fi][cat]:
        feat_best[fi][cat] = span
  for fi, b in feat_best.items():
    feat_cat[fi] = max(b.items(), key=lambda kv: kv[1])[0]

  for fi, (kind, coords, st) in enumerate(fl):
    fidxs = feat_ring_idxs.get(fi, ())
    if kind == 'L' and len(fidxs) > 1 and int(round(st.get('a', 1.0) * 100)) == 100:
      t_idxs = [
          i for i in fidxs if cats[i] in ('bestand_baeume', 'projekt_baeume')
      ]
      nt_idxs = [
          i
          for i in fidxs
          if cats[i] not in ('bestand_baeume', 'projekt_baeume')
      ]
      if t_idxs and nt_idxs:
        tx = np.concatenate([ring_items[i][3] for i in t_idxs])
        ty = np.concatenate([ring_items[i][4] for i in t_idxs])
        nx = np.concatenate([ring_items[i][3] for i in nt_idxs])
        ny = np.concatenate([ring_items[i][4] for i in nt_idxs])
        if (
            max(
                float(tx.min() - nx.max()),
                float(nx.min() - tx.max()),
                float(ty.min() - ny.max()),
                float(ny.min() - ty.max()),
            )
            >= 5.0
        ):
          t_set = {ring_refs[i][1] for i in t_idxs}
          tcat = cats[t_idxs[0]]
          nt_cats = [cats[i] for i in nt_idxs]
          nt_cat = max(set(nt_cats), key=nt_cats.count)
          kept.setdefault(tcat, []).append(
              (kind, [coords[ri] for ri in range(len(coords)) if ri in t_set], dict(st))
          )
          kept.setdefault(nt_cat, []).append(
              (kind, [coords[ri] for ri in range(len(coords)) if ri not in t_set], dict(st))
          )
          continue
    cat = feat_cat.get(fi, 'bestand')
    kept.setdefault(cat, []).append((kind, coords, st))
  kept.pop('plan', None)


def encode_plan(out, kept, affine, m_per_pt, dmap):
  """Writes the compact vector file: lon/lat in 1e-7 degrees, delta-encoded per ring."""
  feats = []
  colors = {}
  origin = None
  for cat in layers.CAT_KEYS:
    fl = kept.get(cat)
    if not fl:
      continue
    ci = layers.CAT_KEYS.index(cat)
    flat = np.concatenate([np.asarray(c, dtype=np.float64) for f in fl for c in f[1]]).reshape(-1, 2)
    lv = georef.apply_affine(affine, flat)
    lo, la = lv95.lv95_to_wgs84(lv[:, 0], lv[:, 1])
    qi = np.column_stack([np.round(lo * 1e7), np.round(la * 1e7)]).astype(np.int64)
    if origin is None:
      origin = qi.min(0)
    qi -= origin
    pos = 0
    for fi, (kind, coords, st) in enumerate(fl):
      rings = []
      for c in coords:
        n = len(c) // 2
        rings.append(qi[pos:pos + n])
        pos += n
      col = colors.setdefault(st['c'], len(colors))
      a = int(round(st['a'] * 100))
      d = dmap.get(fi, -1) if cat == 'dritt' else -1

      def enc(r, line=False):
        r = r.copy()
        r[1:] -= r[:-1].copy()
        if line and not r[1:].any():
          return [int(r[0, 0]), int(r[0, 1]), 1, 0]
        return r.ravel().tolist()
      if kind == 'L':
        geom = [enc(r, True) for r in rings if len(r) >= 2]
        w = int(round(st['w'] * m_per_pt * 1000))
        k = 1
      else:
        closed = []
        for r in rings:
          if len(r) < 3:
            continue
          r = r[np.concatenate([[True], (r[1:] != r[:-1]).any(axis=1)])]
          if len(r) >= 2 and (r[0] == r[-1]).all():
            r = r[:-1]
          if len(r) >= 3 and ring_area(r.ravel()) != 0:
            closed.append(r)
        if not closed:
          continue
        if len(closed) > 1:
          groups = group_rings([r.ravel().astype(np.float64).tolist() for r in closed],
                               evenodd=bool(st.get('eo')))
        else:
          groups = [[0]]
        geom = [[enc(closed[i]) for i in gidx] for gidx in groups]
        w = 0
        k = 2 if kind == 'G' else 0
      if geom:
        feats.append([ci, k, col, w, a, d, geom, st.get('z', -1)])
  # paint order of the sheet across categories (the web app draws by feature index)
  feats.sort(key=lambda f: f[7])
  feats = [f[:7] for f in feats]
  os.makedirs(os.path.join(ARGS.site, 'data', 'plans'), exist_ok=True)
  doc = {'o': origin.tolist() if origin is not None else [0, 0],
         'col': sorted(colors, key=colors.get), 'f': feats}
  data = json.dumps(doc, separators=(',', ':')).encode()
  with gzip.open(os.path.join(ARGS.site, 'data', 'plans', out['doc'] + '.json.gz'), 'wb', 6) as f:
    f.write(data)
  out['size'] = len(data)


def furniture_by_match_ratio(pts, d, page_size):
  """Title/legend column as an x range where little of the linework lies on survey edges.

  Fallback for sheets without separator lines or viewport clips (e.g. re-exported from
  a graphics program): the share of linework on survey edges jumps from < 30 % in the
  column to > 45 % in the map.
  """
  if not page_size or not len(pts):
    return -1e9, 1e9
  w = page_size[0]
  nb = 100
  bins = np.clip((pts[:, 0] / w * nb).astype(int), 0, nb - 1)
  tot = np.bincount(bins, minlength=nb).astype(float)
  hit = np.bincount(bins, weights=(d < 0.5).astype(float), minlength=nb)

  def ratio(a, b):
    a, b = max(a, 0), min(b, nb)
    t = tot[a:b].sum()
    return hit[a:b].sum() / t if t > 50 else None
  xl, xr = -1e9, 1e9
  best = 0
  for k in range(5, 47):
    l, r = ratio(k - 12, k), ratio(k, k + 12)
    if l is not None and r is not None and l < 0.3 and r > 0.45 and r - l > best:
      best, xl = r - l, k * w / nb
  best = 0
  for k in range(67, 96):
    l, r = ratio(k - 12, k), ratio(k, k + 12)
    if l is not None and r is not None and r < 0.3 and l > 0.45 and l - r > best:
      best, xr = l - r, k * w / nb
  return xl, xr


def snap_to_gap(res, xl, xr, page_size):
  """Moves column boundaries (within 4 % of the width) to where the fewest items cross."""
  if not page_size:
    return xl, xr
  w = page_size[0]
  spans = np.array([feat_center(f[1])[2:5:2] for fl in res.values() for f in fl])  # (x0, x1)
  if not len(spans):
    return xl, xr

  def snap(x, prefer_right):
    xs = np.arange(max(0, x - 0.04 * w), min(w, x + 0.04 * w), 1.0)
    cross = np.array([((spans[:, 0] < v) & (spans[:, 1] > v)).sum() for v in xs])
    cand = xs[cross == cross.min()]
    return float(cand.max() if prefer_right else cand.min())
  def clean(x):
    # a column boundary is a clean gutter: (almost) nothing crosses it
    return ((spans[:, 0] < x) & (spans[:, 1] > x)).sum() <= max(3, 0.002 * len(spans))
  if xl > -1e8:
    xl = snap(xl, True)
    if not clean(xl):
      xl = -1e9
  if xr < 1e8:
    xr = snap(xr, False)
    if not clean(xr):
      xr = 1e9
  return xl, xr


def map_viewport(res, page_size, matched):
  """Clip rectangle of the map drawing (CAD exports clip the map to its viewport), or None.

  The clip region that holds most of the drawing (and most matched survey linework)
  and is clearly smaller than the sheet; title block and legend lie outside it.
  """
  if not page_size or not len(matched):
    return None
  w, h = page_size
  count = collections.Counter()
  for cat, fl in res.items():
    if cat == 'titel':
      continue
    for f in fl:
      if 'clip' in f[2]:
        count[f[2]['clip']] += 1
  total = sum(len(fl) for c, fl in res.items() if c != 'titel')
  for bb, n in count.most_common(3):
    area = max(0, bb[2] - bb[0]) * max(0, bb[3] - bb[1])
    if n < 0.3 * total or area > 0.92 * w * h or area < 0.2 * w * h:
      continue
    inside = ((matched[:, 0] >= bb[0]) & (matched[:, 0] <= bb[2]) &
              (matched[:, 1] >= bb[1]) & (matched[:, 1] <= bb[3])).mean()
    if inside > 0.8:
      pad = 0.005 * max(w, h)
      return [bb[0] - pad, bb[1] - pad, bb[2] + pad, bb[3] + pad]
  return None


def sibling_ref(sib):
  """Linework of an already georeferenced version of the same plan, as registration reference."""
  try:
    res, _, _ = layers.extract(sib['path'], tmpdir=ARGS.tmp)
  except Exception:  # pylint: disable=broad-except
    return None
  fp = np.array(sib['footprint'])
  x0, y0, x1, y1 = fp[:, 0].min(), fp[:, 1].min(), fp[:, 0].max(), fp[:, 1].max()
  rings = []
  for cat, fl in res.items():
    if cat == 'titel':
      continue
    for kind, coords, _ in fl:
      if kind == 'G':
        continue
      for co in coords:
        a = georef.apply_affine(sib['affine'], co + co[:2] if kind == 'F' else co)
        cx, cy = a[:, 0].mean(), a[:, 1].mean()
        if len(a) >= 2 and x0 <= cx <= x1 and y0 <= cy <= y1:
          rings.append(a)
  if len(rings) < 100:
    return None
  return {'pts': np.concatenate(rings), 'offs': np.cumsum([0] + [len(r) for r in rings]),
          'bb': np.array([[r[:, 0].min(), r[:, 1].min(), r[:, 0].max(), r[:, 1].max()] for r in rings]),
          'src': np.zeros(len(rings), dtype=int)}


def write_plan(out, res, words, g, ref=None, rwords=None):
  ref = ref or REF
  affine = g['affine']
  kpt = georef.PT_PER_M_AT_1 / g['scale']
  # area of the sheet that shows the georeferenced map: cells near matched base linework
  if g.get('linework') == 'grey':
    polys = [co + co[:2] if k == 'F' else co for c, fl in res.items() if c != 'titel'
             for k, cs, st in fl if k in ('L', 'F') and is_grey(st.get('c')) for co in cs]
  elif g.get('linework') == 'all':
    polys = all_lines(res)
  else:
    polys = georef.plan_polys(res)
  pts = georef.sample_lines(polys, 1.0 * kpt)
  d = georef.match_dist(ref, affine, pts)
  matched = pts[d < 0.5]
  cell = 10 * kpt
  mask = dilate(cells_of(matched, cell), 4)
  # survey hidden under the opaque white background of title/legend columns or off the page does not make
  # them map (it matches where the reference data reaches beyond the city)
  ps = out['meta'].get('page_size')
  vis = matched
  if ps and len(matched):
    vis = vis[(vis[:, 0] >= 0) & (vis[:, 0] <= ps[0]) & (vis[:, 1] >= 0) & (vis[:, 1] <= ps[1])]
    for k, cs, st in res.get('titel', []):
      if k != 'F' or (st.get('c') or '').lower() != '#ffffff':
        continue
      for co in cs:
        x0, x1, y0, y1 = min(co[0::2]), max(co[0::2]), min(co[1::2]), max(co[1::2])
        if 0.02 * ps[0] * ps[1] < (x1 - x0) * (y1 - y0) < 0.5 * ps[0] * ps[1]:
          vis = vis[~((vis[:, 0] > x0) & (vis[:, 0] < x1) & (vis[:, 1] > y0) & (vis[:, 1] < y1))]
  xl, xr = furniture_columns(res, ps, vis)
  pn = out.get('panel')
  tight = pts[d < 0.1]  # chance hits are rare this close

  def in_panel(p):
    return ((p[:, 0] > pn[0]) & (p[:, 0] < pn[1]) & (p[:, 1] > (pn[2] if len(pn) == 4 else -1e9)) &
            (p[:, 1] < (pn[3] if len(pn) == 4 else 1e9)))
  # ERZ collection-point sheets have a fixed layout: the map is the 'Situation' panel, the rest are
  # sections and details, however many chance hits they collect
  if pn and len(tight) and not ERZ_RE.search(out['name']):
    t_in, p_in = in_panel(tight), in_panel(pts)
    share = t_in.mean()
    # dense section/detail drawings next to the panel collect chance hits, but at a far lower
    # rate than the map itself (large hatched sections may still collect most hits in total)
    r_in = t_in.sum() / max(p_in.sum(), 1)
    r_out = (~t_in).sum() / max((~p_in).sum(), 1)
    if not (share >= 0.8 or (share >= 0.2 and r_out < 0.3 * r_in)):
      out.pop('panel')  # the map is not (only) in the panel headed 'Situation'
  py0, py1 = out['panel'][2:4] if out.get('panel') and len(out['panel']) == 4 else (-1e9, 1e9)
  vp = map_viewport(res, out['meta'].get('page_size'), matched)
  if out.get('panel'):
    # the panel, narrowed further by a title column found on the sheet
    xl, xr = max(xl, out['panel'][0]), min(xr, out['panel'][1])
  elif xl < -1e8 and xr > 1e8 and vp is None:
    xl, xr = furniture_by_match_ratio(pts, d, out['meta'].get('page_size'))
    xl, xr = snap_to_gap(res, xl, xr, out['meta'].get('page_size'))
    # a column boundary must not cut off map linework that matches the survey (chance
    # hits in a key plan are > 5 % of tight matches too, but much sparser than in the map)
    def tight_ratio(sel_t, sel_p):
      return sel_t.sum() / max(sel_p.sum(), 1)
    r_in = tight_ratio((tight[:, 0] >= xl) & (tight[:, 0] <= xr), (pts[:, 0] >= xl) & (pts[:, 0] <= xr))
    if (len(tight) and (tight[:, 0] < xl).mean() > 0.05 and
        tight_ratio(tight[:, 0] < xl, pts[:, 0] < xl) >= 0.15 * r_in):
      xl = -1e9
    if (len(tight) and (tight[:, 0] > xr).mean() > 0.05 and
        tight_ratio(tight[:, 0] > xr, pts[:, 0] > xr) >= 0.15 * r_in):
      xr = 1e9
  if (xl < -1e8 or out.get('panel')) and vp is None and out['meta'].get('page_size') and len(matched):
    # title/legend column without separator line: the empty gutter before the map
    xg = empty_strip(res, out['meta']['page_size'][0])
    if xg is not None and xg > xl and (matched[:, 0] < xg).mean() < 0.03:
      xl = xg
  if (xl < -1e8 or xr > 1e8) and vp is None and not out.get('panel') and out['meta'].get('page_size'):
    # still no column found: the edge where the map linework was cut off at a frame without line,
    # if the drawing beyond it holds few survey matches, at a far lower rate (a key plan in the
    # title column matches by chance)
    def rate(sel):
      return (d[sel] < 0.1).mean() if sel.sum() > 200 else None
    n_tight = max(int((d < 0.1).sum()), 1)
    cl, cr = cut_edges(res, out['meta']['page_size'])
    best_l = best_r = None
    for x in cl:
      a, b = rate(pts[:, 0] < x), rate(pts[:, 0] >= x)
      if (a is not None and b is not None and a < 0.35 * b and ((d < 0.1) & (pts[:, 0] < x)).sum() < 0.1 * n_tight
          and (best_l is None or b / max(a, 1e-3) > best_l[0])):
        best_l = (b / max(a, 1e-3), x)
    for x in cr:
      a, b = rate(pts[:, 0] > x), rate(pts[:, 0] <= x)
      if (a is not None and b is not None and a < 0.35 * b and ((d < 0.1) & (pts[:, 0] > x)).sum() < 0.1 * n_tight
          and (best_r is None or b / max(a, 1e-3) > best_r[0])):
        best_r = (b / max(a, 1e-3), x)
    if xl < -1e8 and best_l:
      xl = best_l[1]
    if xr > 1e8 and best_r:
      xr = best_r[1]
  out['furniture_columns'] = [xl, xr]
  out['viewport'] = vp
  # title blocks, legends and tables next to the map that the columns above did not catch
  fur, fwords = furniture_rings(res, words, pts, d, out['meta'].get('page_size'), kpt)
  out['furniture_rings'] = len(fur)

  def on_map_at(cx, cy):
    return ((math.floor(cx / cell), math.floor(cy / cell)) in mask and xl < cx < xr and py0 < cy < py1 and
            (vp is None or vp[0] <= cx <= vp[2] and vp[1] <= cy <= vp[3]))
  # for review: title/legend words left on the map
  out['furniture_words'] = sorted({wd[4] for wd in fwords if on_map_at((wd[0] + wd[2]) / 2, (wd[1] + wd[3]) / 2)})
  kept = collections.defaultdict(list)
  for cat, fl in res.items():
    for fi, f in enumerate(fl):
      f[2].setdefault('z', fi)
      if fur and cat != 'titel':
        bad = [ri for ri in range(len(f[1])) if (cat, fi, ri) in fur]
        if bad:
          kept['titel'].append((f[0], [f[1][ri] for ri in bad], f[2]))
          if len(bad) == len(f[1]):
            continue
          f = (f[0], [c for ri, c in enumerate(f[1]) if (cat, fi, ri) not in fur], f[2])
      if out.get('panel') and cat != 'titel':
        # in a panel, rings reaching beyond it (sheet frame, neighbouring panels) are not map
        tol = 0.01 * out['meta']['page_size'][0]
        ok = [min(c[0::2]) > xl - tol and max(c[0::2]) < xr + tol and
              min(c[1::2]) > py0 - tol and max(c[1::2]) < py1 + tol for c in f[1]]
        inside = [c for c, o in zip(f[1], ok) if o]
        if len(inside) < len(f[1]):
          kept['titel'].append((f[0], [c for c, o in zip(f[1], ok) if not o], f[2]))
          if not inside:
            continue
          f = (f[0], inside, f[2])
      cx, cy = feat_center(f[1])[:2]
      # sheet furniture (title block, legend, tables) goes to the title layer
      on_map = ((math.floor(cx / cell), math.floor(cy / cell)) in mask and xl < cx < xr and py0 < cy < py1 and
                (vp is None or vp[0] <= cx <= vp[2] and vp[1] <= cy <= vp[3]))
      kept[cat if cat == 'titel' or on_map else 'titel'].append(f)
  kept = dict(kept)
  m_per_pt = 1 / kpt * g['scale_factor']
  was_flat = 'plan' in kept
  if was_flat:
    split_abbruch(kept, m_per_pt)
    split_flat_plan(kept, ref, affine)
  # third-party fragments: spatial clusters and the project numbers in their labels
  dritt = kept.get('dritt', [])
  clusters = []
  dfeat = []
  if dritt:
    gap = 4 * kpt
    boxes = [feat_center(f[1])[2:] for f in dritt]
    par = list(range(len(dritt)))

    def find(i):
      while par[i] != i:
        par[i] = par[par[i]]
        i = par[i]
      return i
    grid = collections.defaultdict(list)
    gc = 20 * kpt
    for i, b in enumerate(boxes):
      for gi in range(int((b[0] - gap) // gc), int((b[2] + gap) // gc) + 1):
        for gj in range(int((b[1] - gap) // gc), int((b[3] + gap) // gc) + 1):
          for j in grid[(gi, gj)]:
            bj = boxes[j]
            if (b[0] - gap <= bj[2] and bj[0] <= b[2] + gap and b[1] - gap <= bj[3] and
                bj[1] <= b[3] + gap):
              par[find(i)] = find(j)
          grid[(gi, gj)].append(i)
    groups = collections.defaultdict(list)
    for i in range(len(dritt)):
      groups[find(i)].append(i)
    for gi, (_, idx) in enumerate(sorted(groups.items(), key=lambda kv: kv[1][0])):
      bx = [min(boxes[i][0] for i in idx), min(boxes[i][1] for i in idx),
            max(boxes[i][2] for i in idx), max(boxes[i][3] for i in idx)]
      pad = 2 * kpt
      t1 = ' '.join(w[4] for w in words if bx[0] - pad <= (w[0] + w[2]) / 2 <= bx[2] + pad and
                    bx[1] - pad <= (w[1] + w[3]) / 2 <= bx[3] + pad)
      t2 = ' '.join(w[4] for w in (rwords or ()) if bx[0] - pad <= (w[0] + w[2]) / 2 <= bx[2] + pad and
                    bx[1] - pad <= (w[1] + w[3]) / 2 <= bx[3] + pad)
      txt = t1 if not t2 or t2 == t1 else t1 + '\n' + t2
      corners = georef.apply_affine(affine, [[bx[0], bx[1]], [bx[2], bx[1]], [bx[2], bx[3]], [bx[0], bx[3]]])
      clusters.append({'id': gi, 'numbers': numbers_in(txt), 'text': txt,
                       'lv95': [float(corners[:, 0].min()), float(corners[:, 1].min()),
                                float(corners[:, 0].max()), float(corners[:, 1].max())]})
      for i in idx:
        dfeat.append((i, gi))
  dmap = dict(dfeat)
  m_per_pt = 1 / kpt * g['scale_factor']
  if not was_flat:
    split_abbruch(kept, m_per_pt)
  # affected streets: street axes inside project content
  pc = []
  for cat in ('projekt', 'projekt_flaeche', 'projekt_baeume', 'abbruch', 'vbz'):
    for f in kept.get(cat, []):
      for c in f[1]:
        pc.append(c[:2])
  if not pc:
    for cat, fl in kept.items():
      if cat != 'titel':
        pc += [c[:2] for f in fl for c in f[1]]
  out['streets_affected'] = affected_streets(georef.apply_affine(affine, pc)) if pc else []
  # footprint (non-title content), transformed
  allc = np.array([xy for cat, fl in kept.items() if cat != 'titel'
                   for f in fl for xy in (feat_center(f[1])[2:4], feat_center(f[1])[4:6])])
  if len(allc) == 0:
    allc = matched
  # extent of the content, without stray items: 5 m cells, clusters joined across gaps of up to
  # 10 m; the smallest clusters holding together < 3 % of the points (none of them >= 2 %) are
  # dropped (percentiles of the points would cut off the edges of plans whose content is dense in
  # one place, e.g. triangulated area fills)
  cell = 5 * kpt
  cidx, inv, cnt = np.unique(np.floor(allc / cell).astype(np.int64), axis=0, return_inverse=True,
                             return_counts=True)
  inv = inv.ravel()
  pos = {tuple(c): i for i, c in enumerate(cidx.tolist())}
  comp = [-1] * len(cidx)
  clusters_fp = []
  for s in range(len(cidx)):
    if comp[s] >= 0:
      continue
    comp[s] = s
    stack, members = [s], []
    while stack:
      i = stack.pop()
      members.append(i)
      ci, cj = cidx[i]
      for di in range(-2, 3):
        for dj in range(-2, 3):
          j = pos.get((ci + di, cj + dj))
          if j is not None and comp[j] < 0:
            comp[j] = s
            stack.append(j)
    clusters_fp.append((int(cnt[members].sum()), members))
  clusters_fp.sort(key=lambda m: -m[0])
  keep = np.zeros(len(cidx), dtype=bool)
  acc = 0
  for n, members in clusters_fp:
    if acc < 0.97 * len(allc) or n >= 0.02 * len(allc):
      keep[members] = True
    acc += n
  sel = allc[keep[inv]]
  x0, y0 = sel[:, 0].min(), sel[:, 1].min()
  x1, y1 = sel[:, 0].max(), sel[:, 1].max()
  fp = georef.apply_affine(affine, [[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
  out['footprint_lv95'] = fp.tolist()
  lon, lat = lv95.lv95_to_wgs84(fp[:, 0], fp[:, 1])
  out['footprint'] = [[round(a, 6), round(b, 6)] for a, b in zip(lon, lat)]
  out['bbox'] = [round(float(lon.min()), 6), round(float(lat.min()), 6), round(float(lon.max()), 6),
                 round(float(lat.max()), 6)]
  out['dritt'] = clusters
  out['counts'] = {c: len(v) for c, v in kept.items()}
  encode_plan(out, kept, affine, 1 / kpt * g['scale_factor'], dmap)


_STREET_HASH = None


def affected_streets(lv):
  global _STREET_HASH
  if _STREET_HASH is None:
    h = collections.defaultdict(set)
    for name, lines in REF['streets'].items():
      for l in lines:
        if len(l) < 2:
          continue
        p = georef.sample_lines([l.ravel().tolist()], 5)
        for key in cells_of(p, 10):
          h[key].add(name)
    _STREET_HASH = h
  names = collections.Counter()
  for key in cells_of(lv, 10):
    for n in _STREET_HASH.get(key, ()):
      names[n] += 1
  return [n for n, c in names.most_common() if c >= 2]


# ------------------------------------------------------------------ aggregation


def iso(d):
  try:
    return datetime.datetime.strptime(d, '%d.%m.%Y').date().isoformat()
  except (TypeError, ValueError):
    return None


def main():
  global ARGS, REF
  ap = argparse.ArgumentParser()
  ap.add_argument('--data', default=os.path.expanduser('~/zurich_plans_data'))
  ap.add_argument('--jobs', type=int, default=max(1, (os.cpu_count() or 2) - 4))
  ap.add_argument('--force', action='store_true')
  ap.add_argument('--only', default='')
  ap.add_argument('--tmp', default='/tmp')
  ap.add_argument('--regeoref', action='store_true', help='redo georeferencing of cached documents')
  ARGS = ap.parse_args()
  ARGS.site = os.path.join(ARGS.data, 'site')
  raw = os.path.join(ARGS.data, 'raw')
  wdir = os.path.join(ARGS.data, 'work', 'docs')
  os.makedirs(wdir, exist_ok=True)
  ref = refdata.load(ARGS.data)
  REF = ref
  affected_streets(np.zeros((0, 2)))  # build the street index before forking workers

  pas = {}
  for key in ('aktiv', 'archiv'):
    with open(os.path.join(raw, f'list_{key}.json')) as f:
      for p in json.load(f)['planauflages']:
        if (p.get('artTechnical') in ('p90wsg', 'p30wsg') or
            re.search(r'Grundwasser|Wassergesetz', p.get('name', ''), re.I)):
          continue
        pas[p['id']] = p
  details = {}
  for pid in pas:
    with open(os.path.join(raw, 'detail', f'{pid}.json')) as f:
      details[pid] = json.load(f)
  # older planauflagen from the unofficial archive (fetch_extra.py): ids 'X...'
  for fn in sorted(os.listdir(os.path.join(raw, 'detail'))):
    if fn.startswith('X'):
      with open(os.path.join(raw, 'detail', fn)) as f:
        d = json.load(f)
      p = dict(d['planauflage'])
      if (p.get('artTechnical') in ('p90wsg', 'p30wsg') or
          re.search(r'Grundwasser|Wassergesetz', p.get('name', ''), re.I)):
        continue
      p['reihenfolge'] = int(datetime.datetime.strptime(p['auflage_von'], '%d.%m.%Y').strftime('%Y%m%d'))
      pas[p['id']] = p
      details[p['id']] = d
  perims = {}
  with open(os.path.join(raw, 'perimeter.json')) as f:
    for ft in json.load(f)['features']:
      g = ft.get('geometry')
      if not g:
        continue
      polys = g['coordinates'] if g['type'] == 'MultiPolygon' else [g['coordinates']]
      c = np.array([p for poly in polys for p in poly[0]])
      perims[str(ft['properties']['id1'])] = (c[:, 0].min(), c[:, 1].min(), c[:, 0].max(), c[:, 1].max())
  PERIMS.update(perims)

  jobs = []
  aux_jobs = []
  reports = []
  contacts = {}
  # the same file is sometimes published under another name: a profile/section sheet filed as
  # 'Situation' is recognised by an identical copy named as such
  hcache_path = os.path.join(ARGS.data, 'work', 'pdf_md5.json')
  hcache = json.load(open(hcache_path)) if os.path.exists(hcache_path) else {}

  def content_hash(path):
    st = os.stat(path)
    k = f'{st.st_size}:{int(st.st_mtime)}'
    if hcache.get(path, [None])[0] != k:
      with open(path, 'rb') as f:
        hcache[path] = [k, hashlib.md5(f.read()).hexdigest()]
    return hcache[path][1]
  plan_docs = [(pid, doc, os.path.join(raw, 'pdf', pid, doc['name'])) for pid, d in details.items()
               for doc in d.get('dokuments', []) if doc['art'] == 'Pläne' and not EXCLUDE_DOC.search(doc['name'])]
  plan_docs = [(pid, doc, p, content_hash(p)) for pid, doc, p in plan_docs if os.path.exists(p)]
  with open(hcache_path, 'w') as f:
    json.dump(hcache, f)
  not_map = {h for _, doc, _, h in plan_docs if SKIP_DOC.search(doc['name'])}
  doc_hash = {(pid, doc['id']): h for pid, doc, _, h in plan_docs}
  for pid, d in details.items():
    for doc in d.get('dokuments', []):
      path = os.path.join(raw, 'pdf', pid, doc['name'])
      if not os.path.exists(path):
        continue
      if doc['art'] == 'Kontakt' or doc['name'].lower().startswith('ansprech'):
        c = meta.parse_contact(path)
        if c:
          contacts[pid] = c
        continue
      if doc['art'] == 'Bericht':
        reports.append((pid, path))
        continue
      if doc['art'] != 'Pläne' or EXCLUDE_DOC.search(doc['name']):
        continue
      if SKIP_DOC.search(doc['name']) or doc_hash.get((pid, doc['id'])) in not_map:
        aux_jobs.append((pid, doc['id'], path, doc['name']))
        continue
      jobs.append({'doc': doc['id'], 'pa': pid, 'name': doc['name'], 'path': path,
                   'pa_name': pas[pid]['name'], 'perimeter': perims.get(pid)})
  # bus/tram stop plans: position of the named stop
  stop_cache = os.path.join(ARGS.data, 'work', 'stops.json')
  stops = json.load(open(stop_cache)) if os.path.exists(stop_cache) else {}
  for j in jobs:
    pts = []
    for name in stop_names(j['pa_name']):
      if name not in stops:
        p = lookup_stop(name)
        if p is False:  # network error: try again next time
          continue
        stops[name] = p
      if stops[name]:
        pts.append(stops[name])
    j['stops'] = pts
  with open(stop_cache, 'w') as f:
    json.dump(stops, f, ensure_ascii=False)
  # project-number evidence of every plan document (incl. profiles etc. not drawn on the map)
  aux = collections.defaultdict(list)
  adir = os.path.join(ARGS.data, 'work', 'numbers')
  os.makedirs(adir, exist_ok=True)

  def numbers_of(item):
    pid, did, path, name = item
    cp = os.path.join(adir, did + '.json')
    if os.path.exists(cp):
      with open(cp) as f:
        return pid, json.load(f)
    ev = {}
    try:
      md = meta.parse_plan(path)
      ev = {k: md.get(k) for k in ('bau_nr', 'bau_nr_titleblock', 'bau_nr_text', 'plan_nr')}
      ev['title'] = sorted({m.group(1) + m.group(2) for m in re.finditer(
          r"(?<![\d.])(\d{2})['’]?(\d{3})-\d{2,4}(?!\d)", md.get('pdf_title') or '')})
      ocg = layers.Ocg(pdfmini.PDF(path)) if not pdfmini.PDF(path).trailer.get('Encrypt') else None
      ev['ocg'] = sorted({m.group(1) + m.group(2) for n in (ocg.names.values() if ocg else [])
                          for m in re.finditer(r"(?<!\d)(\d{2})[ .'’]?(\d{3})-\d{1,4}", n)})
    except Exception:  # pylint: disable=broad-except
      pass
    ev['erz'] = erz_id(name, ev.get('plan_nr'))
    ev['file'] = sorted({m.group(1) + m.group(2) for m in re.finditer(
        r"(?<!\d)(\d{2})[ '’]?(\d{3})[- ]\d{2,3}(?!\d)", name)})
    with open(cp, 'w') as f:
      json.dump(ev, f)
    return pid, ev
  items = [(j['pa'], j['doc'], j['path'], j['name']) for j in jobs] + aux_jobs
  with ThreadPoolExecutor(ARGS.jobs) as ex:
    for pid, ev in ex.map(numbers_of, items):
      aux[pid].append(ev)

  # reports (only downloaded for planauflagen without plans): 'Bau Nr. 14007' on the title page
  def report_number(item):
    pid, path = item
    try:
      txt = subprocess.run(['pdftotext', '-l', '1', path, '-'], capture_output=True, text=True, timeout=60).stdout
    except Exception:  # pylint: disable=broad-except
      return pid, None
    m = re.search(r"Bau[- ]?Nr\.?\s*:?\s*(\d{2})[ .'’]?(\d{3})(?!\d)", txt)
    return pid, m.group(1) + m.group(2) if m else None
  with ThreadPoolExecutor(ARGS.jobs) as ex:
    for pid, n in ex.map(report_number, reports):
      if n:
        aux[pid].append({'bau_nr': n, 'bau_nr_titleblock': True})
  only = set(ARGS.only.split(',')) if ARGS.only else None
  results = {}
  todo = []
  for j in jobs:
    cp = os.path.join(wdir, j['doc'] + '.json')
    in_only = bool(only and (j['doc'] in only or j['pa'] in only))
    if os.path.exists(cp) and not ARGS.force:
      with open(cp) as f:
        r = json.load(f)
      erz_stale = bool(ERZ_RE.search(j['name'] + ' ' + j['pa_name']) and r.get('erz_v') != ERZ_V)
      if not in_only and erz_stale:
        todo.append(j)
        continue
      if not in_only and r.get('v') == VERSION and 'error' not in r and (r.get('status') == 'ok' or r.get('accept_v') == ACCEPT_V):
        results[j['doc']] = r
        continue
      if 'error' not in r and not ARGS.regeoref:
        if r.get('status') == 'ok' and (in_only or not str(r['georef'].get('src', '')).startswith('sibling')):
          j['known'] = r['georef']  # vector extraction changed only: keep the georeferencing
          j['known_titel_geoz'] = r.get('layers', {}).get('geoz') == ['(Titelblatt)']
        elif not in_only and r.get('status') != 'ok' and r.get('accept_v') == ACCEPT_V and r.get('v', 0) >= GEOREF_V:
          results[j['doc']] = r     # same search would fail again
          continue
    if only and j['doc'] not in only and j['pa'] not in only:
      continue
    todo.append(j)
  log(len(jobs), 'plan documents,', len(todo), 'to process with', ARGS.jobs, 'workers')

  def run(batch):
    with Pool(ARGS.jobs) as pool:
      for k, r in enumerate(pool.imap_unordered(process_doc, batch)):
        results[r['doc']] = r
        with open(os.path.join(wdir, r['doc'] + '.json'), 'w') as f:
          json.dump(r, f, ensure_ascii=False)
        st = r.get('status', 'error')
        inl = r.get('georef', {}).get('stats', {}).get('inl')
        log(f'[{k + 1}/{len(batch)}] {r["pa"]}/{r["doc"]} {st} inl={inl} {r.get("name", "")[:60]}'
            + (f' {r.get("error")}' if 'error' in r else ''))

  if todo:
    run(todo)
  # second pass: failures get windows around georeferenced siblings (same planauflage / project)
  by_pa = collections.defaultdict(list)
  by_num = collections.defaultdict(list)
  for r in results.values():
    if r.get('status') == 'ok':
      by_pa[r['pa']].append(r)
      for n in set(r.get('numbers', [])[:1] + [r.get('meta', {}).get('bau_nr')]) - {None}:
        by_num[n].append(r)
  retry = []
  for j in jobs:
    r = results.get(j['doc'])
    if not r or r.get('status') == 'ok' or r.get('retried') == f'{GEOREF_V}.{ACCEPT_V}':
      continue
    nums = set(r.get('numbers', [])[:1] + [r.get('meta', {}).get('bau_nr')]) - {None}
    sib = by_pa.get(j['pa'], []) + [s for n in nums for s in by_num.get(n, [])]
    sib = list({s['doc']: s for s in sib}.values())
    if not sib:
      continue
    fp = np.array([p for s in sib for p in s['footprint_lv95']])
    j = dict(j)
    j['windows'] = [(fp[:, 0].min() - 800, fp[:, 1].min() - 800, fp[:, 0].max() + 800, fp[:, 1].max() + 800)]
    # other versions of the same plan share most of the drawing: register against them too (other sheets
    # of the same planauflage may overlap, but may also show other places: see the address check)
    j['siblings'] = [{'path': os.path.join(raw, 'pdf', s['pa'], s['name']), 'affine': s['georef']['affine'],
                      'footprint': s['footprint_lv95'], 'doc': s['doc'], 'pa': s['pa']} for s in sib[:3]]
    retry.append(j)
  if retry:
    log('second pass:', len(retry))
    run(retry)
    for j in retry:
      results[j['doc']]['retried'] = f'{GEOREF_V}.{ACCEPT_V}'
      with open(os.path.join(wdir, j['doc'] + '.json'), 'w') as f:
        json.dump(results[j['doc']], f, ensure_ascii=False)

  aggregate(pas, details, contacts, results, aux)


def process_vv(job):
  global REF
  try:
    if REF is None:
      REF = refdata.load(ARGS.data)
    return _process_vv(job)
  except Exception as e:  # pylint: disable=broad-except
    return {'doc': job['doc'], 'pa': job['pa'], 'name': job['name'], 'error': repr(e), 'tb': traceback.format_exc()[-2000:]}


def _process_vv(job):
  ref = REF
  out = {'doc': job['doc'], 'pa': job['pa'], 'name': job['name'], 'vv': VV_VERSION, 'kind': 'verkehrsvorschriften'}
  wins = [job['perimeter']] if job.get('perimeter') else []
  wins += street_windows(ref, refdata.find_streets(ref, [job['pa_name'], job['name']]), 3)
  os.makedirs(os.path.join(ARGS.site, 'data', 'raster'), exist_ok=True)
  img = os.path.join(ARGS.site, 'data', 'raster', job['doc'] + '.jpg')
  logs = []
  r = vvmap.process(ref, job['path'], wins, img, log=logs.append, title=job['pa_name'])
  out['georef_log'] = logs
  if not r:
    out['status'] = 'failed'
    return out
  st = r['stats']
  out['georef'] = {'affine': r['affine'], 'scale': None, 'stats': st}
  out['status'] = 'georef'  # accepted or not in run_vv
  affine = r['affine']
  # the panel's vectors sit on a web map: drop opaque white boxes that would hide the base map
  px, py, pw, ph = r['rect']

  def backdrop(f):
    if f[0] != 'F' or not re.match(r'#(f[a-f0-9]){3}$', f[2]['c']):
      return False
    x0, y0, x1, y1 = feat_center(f[1])[2:]
    return (x1 - x0) * (y1 - y0) > 0.2 * pw * ph
  r['features'] = [f for f in r['features'] if not backdrop(f)]
  kept = {'vv': r['features']} if r['features'] else {}  # own layer, off by default in the web app
  c = np.array(r['corners_lv95'])
  lon, lat = lv95.lv95_to_wgs84(c[:, 0], c[:, 1])
  out['raster'] = {'url': f'data/raster/{job["doc"]}.jpg',
                   'corners': [[round(a, 7), round(b_, 7)] for a, b_ in zip(lon, lat)]}
  out['footprint_lv95'] = c.tolist()
  out['footprint'] = [[round(a, 6), round(b_, 6)] for a, b_ in zip(lon, lat)]
  out['bbox'] = [round(float(lon.min()), 6), round(float(lat.min()), 6), round(float(lon.max()), 6),
                 round(float(lat.max()), 6)]
  out['dritt'] = []
  pc = [co[:2] for f in r['features'] for co in f[1]]
  out['streets_affected'] = affected_streets(georef.apply_affine(affine, pc)) if pc else []
  m_per_pt = math.sqrt(abs(affine[0] * affine[4] - affine[1] * affine[3]))
  encode_plan(out, kept, affine, m_per_pt, {})
  return out


def run_vv(jobs):
  vdir = os.path.join(ARGS.data, 'work', 'vv')
  os.makedirs(vdir, exist_ok=True)
  done, todo = [], []
  for j in jobs:
    cp = os.path.join(vdir, j['doc'] + '.json')
    if os.path.exists(cp) and not ARGS.force:
      with open(cp) as f:
        r = json.load(f)
      if r.get('vv') == VV_VERSION and 'error' not in r:
        done.append(r)
        continue
    todo.append(j)
  if todo:
    log(len(todo), 'traffic-order documents to georeference')
    with Pool(min(ARGS.jobs, len(todo))) as pool:
      for r in pool.imap_unordered(process_vv, todo):
        with open(os.path.join(vdir, r['doc'] + '.json'), 'w') as f:
          json.dump(r, f, ensure_ascii=False)
        log('  vv', r['pa'], r['doc'], r.get('status', 'error'), r.get('georef', {}).get('stats'), r.get('error', ''))
        done.append(r)
  # the business number of the traffic order (the web app's sheet label); kept in the cache file
  # (before the acceptance below, which must not be cached)
  path_of = {j['doc']: j['path'] for j in jobs}
  for r in done:
    if 'elo' not in r and r['doc'] in path_of and 'error' not in r:
      r['elo'] = elo_number(path_of[r['doc']])
      with open(os.path.join(vdir, r['doc'] + '.json'), 'w') as f:
        json.dump(r, f, ensure_ascii=False)
  for r in done:
    st = r.get('georef', {}).get('stats')
    if r.get('status') in ('georef', 'ok'):
      r['status'] = 'ok' if vv_accepted(st) else 'failed'
  return done


ELO_RE = re.compile(r'ELO[\s-]*Gesch(?:ä|ae)fts[\s-]*N(?:r|ummer)\.?\s*:?\s*(\d[\d_.]*(?:-\s*\d+)?)')


def elo_number(path):
  """'ELO Geschäfts-Nr. 2555_300.150.450-1089171' of a traffic-order document (the first one), or None."""
  try:
    txt = subprocess.run(['pdftotext', path, '-'], capture_output=True, text=True, timeout=120).stdout
  except Exception:  # pylint: disable=broad-except
    return None
  m = ELO_RE.search(txt)
  return re.sub(r'\s+', '', m.group(1)) if m else None


def vv_accepted(st):
  return vvmap.accepted(st)


def project_kind(key, versions, details):
  """'noise' (Strassenlärmsanierung), 'waste' (collection points) or 'road'."""
  names = ' '.join(v['name'] for v in versions)
  docs = ' '.join(d['name'] for v in versions for d in details[v['pa']].get('dokuments', []))
  if key.startswith('ERZ') or re.search(r'Sammelstelle|biogene Abf|Kehricht|Unterflur(?:beh|container)', names):
    return 'waste'
  # noise abatement only if nothing is built: no situation plan of construction works, just traffic orders
  builds = any(d['art'] == 'Pläne' and not SKIP_DOC.search(d['name']) and not EXCLUDE_DOC.search(d['name']) and not re.search(r'l[äa]rm', d['name'], re.I)
               for v in versions for d in details[v['pa']].get('dokuments', []))
  if (re.search(r'[Ll]ärm', names) or re.search(r'Akustisch|L[äa]rmschutz', docs)) and not builds:
    return 'noise'
  return 'road'


def aggregate(pas, details, contacts, results, aux):
  """aux: {planauflage: [project-number evidence of each of its plan documents]}."""
  # project number per planauflage, weighted by source reliability
  pa_docs = collections.defaultdict(list)
  for r in results.values():
    pa_docs[r['pa']].append(r)
  pa_num = {}
  for pid in pas:
    c = collections.Counter()
    for ev in aux.get(pid, []):
      if ev.get('bau_nr'):
        c[ev['bau_nr']] += 5 if ev.get('bau_nr_titleblock') else 2
      pn = meta.project_number_from(ev.get('plan_nr') or '')
      if pn:
        c[pn] += 4
      for n in ev.get('ocg', []):
        c[n] += 3
      for n in ev.get('file', []) + ev.get('title', []):
        c[n] += 3
      if ev.get('bau_nr_text'):
        c[ev['bau_nr_text']] += 1
    c.pop('00000', None)  # empty title-block placeholder
    # a number mentioned only in free text (often an adjacent project's label) is not enough
    pa_num[pid] = c.most_common(1)[0][0] if c and c.most_common(1)[0][1] >= 3 else None
    if not pa_num[pid]:
      erz = [ev['erz'] for ev in aux.get(pid, []) if ev.get('erz')]
      if erz:
        pa_num[pid] = 'ERZ' + collections.Counter(erz).most_common(1)[0][0]

  # unnumbered planauflagen: join an earlier one only if the titles (nearly) agree
  def fp_box(pid):
    b = [r['footprint_lv95'] for r in pa_docs.get(pid, []) if r.get('status') == 'ok']
    if not b:
      return None
    a = np.array([p for x in b for p in x])
    return (a[:, 0].min(), a[:, 1].min(), a[:, 0].max(), a[:, 1].max())

  def overlap(a, b):
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    small = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return ix * iy / small if small > 0 else 0

  def name_key(n):
    return set(refdata.norm_name(w) for w in re.findall(r'[A-Za-zÄÖÜäöüé0-9]{2,}', n))

  def same_title(p, q):
    a, b = name_key(pas[p]['name']), name_key(pas[q]['name'])
    if not (a and b) or len(a & b) / len(a | b) < 0.75:
      return False
    # titles that only differ in the street/address are different projects
    sa = refdata.find_streets(REF, [pas[p]['name']])
    sb = refdata.find_streets(REF, [pas[q]['name']])
    na = set(re.findall(r'\d+', pas[p]['name']))
    nb = set(re.findall(r'\d+', pas[q]['name']))
    return sa == sb and na == nb

  boxes = {pid: fp_box(pid) for pid in pas}
  proj_of = {pid: pa_num[pid] for pid in pas if pa_num[pid]}
  for pid in sorted(pas, key=lambda p: pas[p]['reihenfolge']):
    if pid in proj_of:
      continue
    proj_of[pid] = 'PA' + pid
    for q in sorted(proj_of, key=lambda x: -pas[x]['reihenfolge']):
      if q == pid or not same_title(pid, q):
        continue
      if boxes[pid] and boxes[q] and overlap(boxes[pid], boxes[q]) < 0.2:
        continue
      proj_of[pid] = proj_of[q]
      break
  projects = collections.defaultdict(list)
  for pid, key in proj_of.items():
    projects[key].append(pid)
  # projects without a georeferenced plan: use the map of their traffic-order documents
  vv_jobs = []
  for key, pids in projects.items():
    if any(r.get('status') == 'ok' for p in pids for r in pa_docs.get(p, [])):
      continue
    for p in pids:
      for doc in details[p].get('dokuments', []):
        path = os.path.join(ARGS.data, 'raw', 'pdf', p, doc['name'])
        # some are filed as 'Bericht'
        if ((doc['art'] == 'Verkehrsvorschriften' or re.search(r'Verkehrsvorschriften', doc['name']))
            and os.path.exists(path)):
          vv_jobs.append({'doc': doc['id'], 'pa': p, 'name': doc['name'], 'path': path,
                          'pa_name': pas[p]['name'], 'perimeter': PERIMS.get(p)})
  for r in run_vv(vv_jobs):
    # failed ones too: listed as maps that could not be placed
    pa_docs[r['pa']].append(r)
  registered = {key for key, pids in projects.items()
                if any(r.get('status') == 'ok' for p in pids for r in pa_docs.get(p, []))}
  item_url = ('https://www.stadt-zuerich.ch/de/planen-und-bauen/projekte-und-ausschreibungen/'
              'oeffentliche-ausschreibungen-auflage/ausschreibungen-im-strassenraum/'
              'oeffentliche-planauflagen/planauflage-info.html?id=')

  def file_url(p, name):
    # files of the unofficial archive are not linked
    if details[p].get('source'):
      return None
    return f'https://taz.stadt-zuerich.ch/baustellenliste-planauflage/files/planauflagen/{p}/{name}'
  out_projects = []
  stats = collections.Counter()
  for key, pids in projects.items():
    pids.sort(key=lambda p: (pas[p]['reihenfolge'], ART_ORDER.get(pas[p]['artTechnical'], 0), int(p) if p.isdigit() else 0),
              reverse=True)
    versions = []
    leaders = []
    streets = []
    for p in pids:
      pa = pas[p]
      sheets = []
      for r in sorted(pa_docs.get(p, []), key=lambda r: r['name']):
        stats[r.get('status', 'error')] += 1
        if r.get('status') != 'ok':
          continue
        hide = []
        for c in r.get('dritt', []):
          c['numbers'] = numbers_in(c['text']) if c.get('text') else c.get('numbers', [])
          if not r.get('layers'):
            continue
          nums = [n for n in c['numbers'] if n != key]
          if any(n in registered for n in nums):
            hide.append(c['id'])
        sheets.append({'doc': r['doc'], 'name': r['name'], 'bbox': r['bbox'], 'footprint': r['footprint'],
                       'size': r.get('size'),  # uncompressed plan JSON: the web app's memory budget
                       # traffic orders: ELO business number; plans: plan number from the title block
                       'planNr': r.get('elo') or (r.get('meta') or {}).get('plan_nr'),
                       'scale': r['georef'].get('scale'),
                       'quality': round(r['georef']['stats'].get('inl', r['georef']['stats'].get('inl1', 0)), 3),
                       **({'raster': r['raster']} if r.get('raster') else {}),
                       'dritt': [{'id': c['id'], 'numbers': c['numbers']} for c in r.get('dritt', [])],
                       'hideDritt': hide,
                       'url': file_url(p, r['name'])})
        streets += r.get('streets_affected', [])
        ls = r.get('meta', {}).get('leader_short') or ''
        if re.fullmatch(r'[A-ZÄÖÜ]\.\s?[A-ZÄÖÜ][a-zäöüéè]+(?:-[A-ZÄÖÜ][a-zäöüéè]+)?', ls):
          leaders.append(ls)
      unreg = [{'name': r['name'], 'status': r.get('status', 'error'), 'url': file_url(p, r['name'])}
               for r in pa_docs.get(p, []) if r.get('status') != 'ok']
      versions.append({'pa': p, 'name': pa['name'].strip(), 'from': iso(pa.get('auflage_von')),
                       'to': iso(pa.get('auflage_bis')), 'art': pa['artTechnical'], 'artLabel': pa['art'],
                       'active': bool(pa.get('istAktiv')), 'kreis': pa.get('kreis'),
                       # entries from the unofficial archive link only to an archived city page, if any
                       'url': details[p].get('official_url') if details[p].get('source') else item_url + p,
                       'sheets': sheets, 'other': unreg,
                       'leader': contacts.get(p)})
    title_streets = refdata.find_streets(REF or refdata.load(ARGS.data), [pas[p]['name'] for p in pids])
    st = list(dict.fromkeys(title_streets + [s for s, _ in collections.Counter(streets).most_common()]))
    bb = [s['bbox'] for v in versions for s in v['sheets']]
    leader = next((v['leader'] for v in versions if v['leader']), None)
    if re.fullmatch(r'\d{5}', key):
      number = key
    elif key.startswith('ERZ'):
      number = 'BASöG ' + key[3:]
    else:
      number = None
    out_projects.append({
        'id': key, 'number': number, 'kind': project_kind(key, versions, details),
        'title': versions[0]['name'], 'leader': leader,
        'leaders': list(dict.fromkeys([v['leader'] for v in versions if v['leader']] + leaders)),
        'streets': st, 'versions': versions,
        'bbox': [min(b[0] for b in bb), min(b[1] for b in bb), max(b[2] for b in bb), max(b[3] for b in bb)]
                if bb else None})
  # newest publication first
  out_projects.sort(key=lambda p: (max((v['from'] or '') for v in p['versions']), p['id']), reverse=True)
  idx = {'generated': datetime.datetime.now().isoformat(timespec='seconds'),
         'categories': [{'key': k, 'de': de, 'en': en, 'visible': vis} for k, de, en, vis in layers.CATEGORIES],
         'projects': out_projects}
  os.makedirs(os.path.join(ARGS.site, 'data'), exist_ok=True)
  with open(os.path.join(ARGS.site, 'data', 'index.json'), 'w') as f:
    json.dump(idx, f, ensure_ascii=False, separators=(',', ':'))
  log('projects', len(out_projects), 'with map', sum(1 for p in out_projects if p['bbox']), dict(stats))


if __name__ == '__main__':
  sys.exit(main())
