"""Maps from 'Verkehrsvorschriften' documents (traffic orders, e.g. Strassenlärmsanierungen).

These PDFs contain a page with two web-map screenshots, 'Bestand' and 'Geplanter
Vollzug': a north-up raster base map with the planned measures drawn on top as
vectors. The 'Geplanter Vollzug' panel is georeferenced by matching the edges of
the raster against the cadastral survey (scale search with FFT correlation, then
ICP), and checked against the street-name labels on the panel.
"""
import base64
import html
import math
import os
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET

import cairo
import numpy as np

import georef
import refdata
import svgparse


def find_page(pdf_path):
  out = subprocess.run(['pdftotext', '-q', '-layout', pdf_path, '-'], capture_output=True,
                       timeout=300).stdout.decode('utf-8', 'replace')
  pages = out.split('\f')
  for pat in (r'Geplante[rn]?\s+Vollzug', r'Geplante.*Verf[üu]gungstext|Verf[üu]gungstext.*Geplante'):
    for i, page in enumerate(pages):
      if re.search(pat, page, re.S):
        return i + 1
  return None


def page_images(svg_path):
  """[(x, y, w, h, px_w, px_h, data_uri, matrix, order)] of raster images placed on the page (page
  points); order: position in painting order (see svg_after)."""
  tree = ET.parse(svg_path)
  root = tree.getroot()
  ns = root.tag[:root.tag.index('}') + 1] if root.tag.startswith('{') else ''
  sizes = {}
  data = {}
  for el in root.iter(ns + 'image'):
    if el.get('id'):
      sizes[el.get('id')] = (float(el.get('width', 0)), float(el.get('height', 0)))
      data[el.get('id')] = el.get(svgparse.XL) or el.get('href') or ''
  out = []
  count = [0]

  def walk(el, m):
    m = svgparse.mmul(svgparse.parse_transform(el.get('transform')), m)
    tag = el.tag[len(ns):]
    if tag == 'defs':
      return
    count[0] += 1
    if tag == 'use':
      href = (el.get(svgparse.XL) or el.get('href') or '')[1:]
      if href in sizes:
        w, h = sizes[href]
        pts = svgparse.xform([0, 0, w, 0, w, h, 0, h], m)
        xs, ys = pts[0::2], pts[1::2]
        out.append((min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys), w, h, data[href], m, count[0]))
    for ch in el:
      walk(ch, m)
  walk(root, svgparse.IDENT)
  return out


def svg_after(svg_path, order, out_path):
  """Writes the page without the drawing painted before position `order` (e.g. a template text
  hidden under the map image)."""
  tree = ET.parse(svg_path)
  root = tree.getroot()
  ns = root.tag[:root.tag.index('}') + 1] if root.tag.startswith('{') else ''
  doomed = []
  count = [0]

  def walk(el, parent):
    tag = el.tag[len(ns):]
    if tag == 'defs':
      return
    count[0] += 1
    if count[0] < order and tag in ('path', 'rect', 'use') and parent is not None:
      doomed.append((parent, el))
    for ch in list(el):
      walk(ch, el)
  walk(root, None)
  for parent, el in doomed:
    parent.remove(el)
  tree.write(out_path)


def words(pdf_path, page):
  out = subprocess.run(['pdftotext', '-q', '-cropbox', '-bbox', '-f', str(page), '-l', str(page), pdf_path, '-'],
                       capture_output=True, timeout=120).stdout.decode('utf-8', 'replace')
  return [(float(a), float(b), float(c), float(d), html.unescape(t)) for a, b, c, d, t in re.findall(
      r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">([^<]*)</word>', out)]


def edge_points(img, keep=0.12):
  g = img.mean(2)
  gx = np.zeros_like(g)
  gy = np.zeros_like(g)
  gx[:, 1:-1] = g[:, 2:] - g[:, :-2]
  gy[1:-1, :] = g[2:, :] - g[:-2, :]
  mag = np.hypot(gx, gy)
  thr = np.quantile(mag, 1 - keep)
  rows, cols = np.nonzero(mag > max(thr, 20))
  return np.column_stack([cols + 0.5, rows + 0.5])


def register(ref, img, windows, street_labels, log=print):
  """Returns (m 2x2, t, m_px, stats): LV95 = m @ (col * m_px, -row * m_px) + t, or None."""
  pix = edge_points(img)
  if len(pix) < 500:
    return None
  rng = np.random.default_rng(0)
  if len(pix) > 30000:
    pix = pix[rng.choice(len(pix), 30000, replace=False)]
  h, w = img.shape[:2]
  best = None
  for win in windows:
    box = (win[0] - 800, win[1] - 800, win[2] + 800, win[3] + 800)
    av = georef.raster_rings(refdata.rings_in(ref, box, [0, 1]), box, 2.0)
    res = []
    # the panel shows between ~120 m and 4 km (smaller scales match noise in dense areas)
    for mpx in np.geomspace(120.0 / w, 4000.0 / w, 180):
      pts_m = np.column_stack([pix[:, 0] * mpx, -pix[:, 1] * mpx])
      sc, th, t = georef.correlate(av, box, 2.0, pts_m, [0.0], blur=1)[0]
      res.append((sc, mpx, t, pts_m.mean(0)))
    res.sort(key=lambda r: -r[0])
    # best correlation per scale band (x1.3): correlation alone favours small scales
    bands = {}
    for r_ in res:
      bands.setdefault(int(math.floor(math.log(r_[1]) / 0.26)), r_)
    picks = sorted(bands.values(), key=lambda r_: -r_[0])[:6]
    for sc, mpx, t, ctr in picks:
      # how much the correlation peak stands out against other scales
      others = [r[0] for r in res if abs(math.log(r[1] / mpx)) > 0.1]
      margin = sc / max(max(others) if others else 1e-9, 1e-9)
      # finer scale search, then ICP on the edge points (similarity, small rotation)
      fb = (t[0] - w * mpx, t[1] - h * mpx, t[0] + w * mpx, t[1] + h * mpx)
      step = max(0.5, min(2.0, mpx * 0.75))
      avf = georef.raster_rings(refdata.rings_in(ref, fb, [0, 1]), fb, step)
      fine = []
      for m2 in mpx * np.geomspace(0.95, 1.05, 11):
        pts_m = np.column_stack([pix[:, 0] * m2, -pix[:, 1] * m2])
        fsc, fth, ft = max(georef.correlate(avf, fb, step, pts_m, np.radians([-0.5, 0, 0.5]), blur=2),
                           key=lambda r: r[0])
        fine.append((fsc, m2, fth, ft, pts_m.mean(0)))
      fsc, m2, fth, ft, c2 = max(fine, key=lambda r: r[0])
      pts_m = np.column_stack([pix[:, 0] * m2, -pix[:, 1] * m2])
      m0 = georef.rot(fth)
      t0 = ft - m0 @ c2
      mm, tt, d = _icp(ref, pts_m, m0, t0, fb)
      lab = label_check(mm, tt, m2, street_labels, ref)
      med = float(np.median(d[d < 2.0])) if (d < 2).any() else 9
      st = {'med_px': med / m2, 'corr': float(fsc), 'margin': float(margin), 'inl1': float((d < 1.0).mean()), 'med': float(np.median(d[d < 2.0])) if (d < 2).any() else 9,
            'labels': lab, 'mpx': float(m2)}
      log(f'    vv mpx {m2:.3f} med_px {st["med_px"]:.2f} corr {fsc:.3f} margin {margin:.2f} inl1 {st["inl1"]:.3f} med {st["med"]:.2f} labels {lab}')
      key = st['inl1'] - 0.25 * st['med_px']
      if best is None or key > best[0]:
        best = (key, mm, tt, m2, st)
  return best[1:] if best else None


def _icp(ref, pts, m, t, box):
  q0 = pts @ m.T + t
  box = (float(q0[:, 0].min() - 30), float(q0[:, 1].min() - 30),
         float(q0[:, 0].max() + 30), float(q0[:, 1].max() + 30))
  min_cell = max(0.25, math.sqrt((box[2] - box[0]) * (box[3] - box[1]) / 4e6))
  rings = refdata.rings_in(ref, box, [0, 1])
  for rad in (8.0, 5.0, 3.0, 2.0, 1.5, 1.2):
    grid = georef.SegGrid(rings, box, max(min_cell, rad / 3))
    d, p = grid.nearest(pts @ m.T + t)
    ok = d < rad
    if ok.sum() < 50:
      break
    m, t = georef.similarity(pts[ok], p[ok])
  q1 = pts @ m.T + t
  box1 = (float(q1[:, 0].min() - 10), float(q1[:, 1].min() - 10),
          float(q1[:, 0].max() + 10), float(q1[:, 1].max() + 10))
  min_c1 = max(0.5, math.sqrt((box1[2] - box1[0]) * (box1[3] - box1[1]) / 4e6))
  d, _ = georef.SegGrid(refdata.rings_in(ref, box1, [0, 1]), box1, min_c1).nearest(q1)
  return m, t, d


def label_check(m, t, mpx, labels, ref):
  """Share of street labels (pixel position, name) within 40 m of their street, and count."""
  if not labels:
    return None
  ok = 0
  for (cx, cy), name in labels:
    p = m @ np.array([cx * mpx, -cy * mpx]) + t
    best = min(np.hypot(*(seg - p).T).min() for seg in ref['streets'][name])
    ok += best < 40
  return [ok / len(labels), len(labels)]


def accepted(st):
  """Raster edges on survey edges: median residual within ~1.5 pixels, half of them within 1 m;
  or, for maps whose edges match less well (e.g. tinted zones, many labels), a fit that agrees
  with the street section named in the title."""
  if st.get('med_px', 9) <= 1.5 and st['inl1'] >= 0.5 and st['med'] <= 1.5:
    return True
  if 'prior_d' not in st or (st.get('labels') and st['labels'][0] < 0.5):
    return False
  # the residual in metres: fine rasters have more pixels per metre of map generalisation
  return (st['prior_d'] <= max(25, 0.25 * st.get('prior_len', 0)) and st['inl1'] >= 0.3 and st['med'] <= 1.5 and
          (st.get('med_px', 9) <= 1.6 or st['med'] <= 1.0))


def _dense(polylines, step=2.0):
  out = []
  for pl in polylines:
    for a, b in zip(pl[:-1], pl[1:]):
      n = max(2, int(math.ceil(np.hypot(*(b - a)) / step)) + 1)
      out.append(np.linspace(a, b, n))
  return np.concatenate(out) if out else np.zeros((0, 2))


def _closest(a, b):
  """(distance, midpoint) of the closest pair of points of two point sets."""
  best = None
  for i in range(0, len(a), 2000):
    d = np.hypot(a[i:i + 2000, None, 0] - b[None, :, 0], a[i:i + 2000, None, 1] - b[None, :, 1])
    k = np.unravel_index(np.argmin(d), d.shape)
    if best is None or d[k] < best[0]:
      best = (d[k], (a[i + k[0]] + b[k[1]]) / 2)
  return best


def _expand_hyphens(s):
  return re.sub(
      r'\b([A-Za-zÄÖÜäöüß-]{3,})-(/|\s+(?:(?:bis|und|oder)\s+(?:zur?\s+|zum\s+)?)?)([A-Za-zÄÖÜäöüß]*?(?:strasse|gasse|weg|platz|allee|quai|graben|brücke|rain|steig|promenade|hof|ried))\b',
      lambda m: f'{m.group(1)}strasse{m.group(2)}{m.group(3)}', s, flags=re.I)


def section_ends(ref, title, main_hint=None):
  """LV95 ends of the street section 'Street, A bis B' named in a title, or None. An end is the
  junction with A, or for 'A (Höhe C)' the point of the street nearest to the junction of A and C."""
  t = _expand_hyphens(title or '')
  m = re.search(r'([^,]+),\s*(?:Teilst\w+\s+|Abschnitt\s+)?([^,]+?)\s+bis\s+([^,]+?)\s*$', t)
  if m:
    main = refdata.find_streets(ref, [m.group(1)])
    p1, p2 = m.group(2), m.group(3)
  elif main_hint:
    m2 = re.search(r'(?:Teilst\w+\s+|Abschnitt\s+)?([^,]+?)\s+bis\s+([^,]+?)\s*$', t)
    if not m2:
      return None
    main = refdata.find_streets(ref, [_expand_hyphens(main_hint)])
    p1, p2 = m2.group(1), m2.group(2)
  else:
    return None
  if not (1 <= len(main) <= 2):
    return None
  if ' bis ' in p2:
    p2 = p2.rsplit(' bis ', 1)[-1]
  ms = np.concatenate([_dense(ref['streets'][s]) for s in main])
  ends = []
  for part in p1, p2:
    if 'stadtgrenze' in part.lower():
      ends.append('stadtgrenze')
      continue
    addrs = refdata.find_addresses(ref, [part])
    if addrs:
      ax, ay = addrs[0]
      k = np.argmin(np.hypot(ms[:, 0] - ax, ms[:, 1] - ay))
      if np.hypot(ms[k, 0] - ax, ms[k, 1] - ay) < 80:
        ends.append(ms[k])
        continue
    names = [n for n in refdata.find_streets(ref, [part]) if n not in main]
    if not names:
      return None
    if len(names) == 1:
      j = _closest(ms, _dense(ref['streets'][names[0]]))
      if j[0] >= 80:
        return None
      ends.append(j[1])
      continue
    js = [_closest(_dense(ref['streets'][a]), _dense(ref['streets'][b]))
          for i, a in enumerate(names) for b in names[i + 1:]]
    j = min(js, key=lambda r: r[0])
    if j[0] >= 80:
      return None
    k = np.argmin(np.hypot(ms[:, 0] - j[1][0], ms[:, 1] - j[1][1]))
    if np.hypot(*(ms[k] - j[1])) >= 100:
      return None
    ends.append(ms[k])
  for i in (0, 1):
    if isinstance(ends[i], str) and ends[i] == 'stadtgrenze':
      other = ends[1 - i]
      if isinstance(other, str):
        return None
      ends[i] = ms[np.argmax(np.hypot(ms[:, 0] - other[0], ms[:, 1] - other[1]))]
  if np.hypot(*(ends[1] - ends[0])) <= 30:
    for idx, part in enumerate((p1, p2)):
      names = [n for n in refdata.find_streets(ref, [part]) if n not in main]
      if len(names) == 1:
        other_end = ends[1 - idx]
        far_ms = ms[np.hypot(ms[:, 0] - other_end[0], ms[:, 1] - other_end[1]) > 100]
        if len(far_ms):
          j = _closest(far_ms, _dense(ref['streets'][names[0]]))
          if j[0] < 80:
            ends[idx] = j[1]
            break
  return ends if np.hypot(*(ends[1] - ends[0])) > 30 else None


def _is_highlight(c):
  if not re.match(r'^#[0-9a-f]{6}$', c or ''):
    return False
  r, g, b = int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)
  return (r >= 100 and r > 1.5 * max(g, b)) or (r >= 220 and g >= 220 and b < 50)


def overlay_ends(feats, words_, x, y, sx, sy, w, h):
  """Pixel ends (col, row) of the longest outline of the new measure in the image rect: drawn
  in the colour of the legend entry 'Neu...' / 'Erweiterung' / 'Ergänzung', else in red/yellow."""
  colour = None
  for wd in words_:
    if not re.match(r'(Neu|Erweiterung|Ergänzung)', wd[4]):
      continue
    cy, hh = (wd[1] + wd[3]) / 2, wd[3] - wd[1]
    for kind, coords, st in feats:
      if kind != 'L' or not _is_highlight(st.get('c')):
        continue
      p = np.array([v for co in coords for v in co]).reshape(-1, 2)
      if 0 < wd[0] - p[:, 0].max() < 40 and abs((p[:, 1].min() + p[:, 1].max()) / 2 - cy) < hh:
        colour = st['c']
    if colour:
      break
  best = None
  for kind, coords, st in feats:
    c = st.get('c') or ''
    if kind not in ('L', 'F') or not (c == colour if colour else _is_highlight(c)):
      continue
    p = np.array([v for co in coords for v in co]).reshape(-1, 2)
    if not ((p[:, 0] > x - 10) & (p[:, 0] < x + w + 10) & (p[:, 1] > y - 10) & (p[:, 1] < y + h + 10)).all():
      continue
    ext = np.hypot(*(p.max(0) - p.min(0)))
    if best is None or ext > best[0]:
      best = (ext, p)
  if best is None or best[0] < 0.2 * math.hypot(w, h):
    return None
  p = np.column_stack([(best[1][:, 0] - x) / sx, (best[1][:, 1] - y) / sy])
  ctr = p.mean(0)
  ax = np.linalg.svd(p - ctr)[2][0]
  pr = (p - ctr) @ ax
  return p[np.argmin(pr)], p[np.argmax(pr)]


def register_prior(ref, img, ends_px, ends_m, labels, log=print):
  """Like register, but starting from the overlay ends matched to the section ends."""
  pix = edge_points(img)
  if len(pix) < 500:
    return None
  rng = np.random.default_rng(0)
  if len(pix) > 30000:
    pix = pix[rng.choice(len(pix), 30000, replace=False)]
  h, w = img.shape[:2]
  best = None
  for e0, e1 in (ends_px, ends_px[::-1]):
    a = np.array([[e0[0], -e0[1]], [e1[0], -e1[1]]])  # pixel units, y up
    m, t = georef.similarity(a, np.array(ends_m))
    mpx = math.sqrt(abs(np.linalg.det(m)))
    th = math.atan2(m[1, 0], m[0, 0])
    corners = np.array([[0, 0], [w, 0], [w, -h], [0, -h]]) @ m.T + t
    fb = tuple(corners.min(0) - 150) + tuple(corners.max(0) + 150)
    step = max(1.0, min(2.0, mpx * 1.2))
    avf = georef.raster_rings(refdata.rings_in(ref, fb, [0, 1]), fb, step)
    ths = list(np.radians(np.arange(-8, 8.1, 1.0)) + th)
    for card in (0.0, 90.0, -90.0, 180.0, -180.0):
      if abs(math.degrees(th) - card) < 12.0:
        ths.append(math.radians(card))
    fine = []
    for m2 in mpx * np.geomspace(0.85, 1.18, 15):
      pts_m = np.column_stack([pix[:, 0] * m2, -pix[:, 1] * m2])
      fsc, fth, ft = max(georef.correlate(avf, fb, step, pts_m, ths, blur=2),
                         key=lambda r: r[0])
      fine.append((fsc, m2, fth, ft, pts_m.mean(0)))
    fsc, m2, fth, ft, c2 = max(fine, key=lambda r: r[0])
    pts_m = np.column_stack([pix[:, 0] * m2, -pix[:, 1] * m2])
    m0 = georef.rot(fth)
    mm, tt, d = _icp(ref, pts_m, m0, ft - m0 @ c2, fb)
    # the section ends under the fitted transform
    pd = max(np.hypot(*(mm @ (np.array([e[0], -e[1]]) * m2) + tt - em)) for e, em in zip((e0, e1), ends_m))
    med = float(np.median(d[d < 2.0])) if (d < 2).any() else 9
    st = {'med_px': med / m2, 'corr': float(fsc), 'inl1': float((d < 1.0).mean()), 'med': med,
          'labels': label_check(mm, tt, m2, labels, ref), 'mpx': float(m2), 'prior_d': float(pd),
          'prior_len': float(np.hypot(*(ends_m[1] - ends_m[0])))}
    log(f'    vv prior mpx {m2:.3f} med_px {st["med_px"]:.2f} corr {fsc:.3f} inl1 {st["inl1"]:.3f} '
        f'med {med:.2f} prior_d {pd:.1f}')
    key = (accepted(st), st['inl1'] - 0.25 * st['med_px'])
    if best is None or key > best[0]:
      best = (key, mm, tt, m2, st)
  return best[1:] if best else None


def decode_image(uri, td):
  """RGB float array (rows, cols, 3) of an embedded data-URI image, or None."""
  m = re.match(r'data:image/(\w+);base64,(.*)', uri, re.S)
  if not m:
    return None
  raw = os.path.join(td, 'raw.' + ('jpg' if m.group(1) == 'jpeg' else m.group(1)))
  with open(raw, 'wb') as fo:
    fo.write(base64.b64decode(m.group(2)))
  png = os.path.join(td, 'img.png')
  subprocess.run(['convert', raw, '-type', 'TrueColor', 'PNG24:' + png], check=True, timeout=120)
  s_ = cairo.ImageSurface.create_from_png(png)
  return np.ndarray((s_.get_height(), s_.get_stride() // 4, 4), np.uint8,
                    s_.get_data())[:, :s_.get_width(), :3][:, :, ::-1].astype(np.float32)


def load_oriented(uri, matrix, td):
  """Decodes an embedded image and turns it like it is displayed on the page (rows down, cols right)."""
  img = decode_image(uri, td)
  if img is None:
    return None
  a, b, c, d = matrix[:4]  # pixel (u, v) -> page (a u + c v, b u + d v)
  if abs(a) + abs(d) >= abs(b) + abs(c):
    if a < 0:
      img = img[:, ::-1]
    if d < 0:
      img = img[::-1]
  else:
    img = img.transpose(1, 0, 2)  # rows now follow u, which runs along page y
    if b < 0:
      img = img[::-1]
    if c < 0:
      img = img[:, ::-1]
  return np.ascontiguousarray(img)


def save_jpeg(img, path, td):
  h, w = img.shape[:2]
  surf = cairo.ImageSurface(cairo.FORMAT_RGB24, w, h)
  a = np.ndarray((h, surf.get_stride() // 4, 4), np.uint8, surf.get_data())
  a[:, :w, 0] = img[:, :, 2]
  a[:, :w, 1] = img[:, :, 1]
  a[:, :w, 2] = img[:, :, 0]
  surf.mark_dirty()
  png = os.path.join(td, 'out.png')
  surf.write_to_png(png)
  subprocess.run(['convert', png, '-quality', '85', path], check=True, timeout=120)


def icon_images(svg_path, order, max_w, max_h):
  """[(uri, mask_uri, matrix, w, h)] of the small raster images (e.g. traffic signs) painted after
  position `order` (the map image; see page_images) and at most max_w x max_h page points. mask_uri:
  the image's soft mask (grey levels are alpha), or None."""
  root = ET.parse(svg_path).getroot()
  ns = root.tag[:root.tag.index('}') + 1] if root.tag.startswith('{') else ''
  images = {el.get('id'): el for el in root.iter(ns + 'image') if el.get('id')}
  masks = {}
  for el in root.iter(ns + 'mask'):
    u = next(el.iter(ns + 'use'), None)
    if el.get('id') and u is not None:
      masks[el.get('id')] = (u.get(svgparse.XL) or u.get('href') or '')[1:]
  out = []
  count = [0]

  def walk(el, m, mask):
    m = svgparse.mmul(svgparse.parse_transform(el.get('transform')), m)
    tag = el.tag[len(ns):]
    if tag == 'defs':
      return
    count[0] += 1  # as in page_images
    mk = el.get('mask')
    if mk:
      mask = mk[mk.find('#') + 1:mk.rfind(')')]
    if tag == 'use' and count[0] > order:
      im = images.get((el.get(svgparse.XL) or el.get('href') or '')[1:])
      if im is not None:
        w, h = float(im.get('width', 0)), float(im.get('height', 0))
        pts = svgparse.xform([0, 0, w, 0, w, h, 0, h], m)
        if 0 < max(pts[0::2]) - min(pts[0::2]) <= max_w and 0 < max(pts[1::2]) - min(pts[1::2]) <= max_h:
          mi = images.get(masks.get(mask)) if mask else None
          muri = (mi.get(svgparse.XL) or mi.get('href')) if mi is not None else None
          out.append((im.get(svgparse.XL) or im.get('href') or '', muri, m, w, h))
    for ch in el:
      walk(ch, m, mask)
  walk(root, svgparse.IDENT, None)
  return out


def _contours(f):
  """Closed rings (lists of (x, y), pixel units, pixel centres at +0.5) of the 0.5 level of f."""
  f = np.pad(f, 1)
  ins = f >= 0.5
  rows, cols = f.shape

  def pt(key):
    kind, r, c = key
    r2, c2 = (r, c + 1) if kind == 'h' else (r + 1, c)
    a, b = f[r, c], f[r2, c2]
    t = (0.5 - a) / (b - a)
    return (c + t * (c2 - c) - 0.5, r + t * (r2 - r) - 0.5)
  nb = {}

  def link(k1, k2):
    nb.setdefault(k1, []).append(k2)
    nb.setdefault(k2, []).append(k1)
  for r in range(rows - 1):
    for c in range(cols - 1):
      tl, tr, br, bl = ins[r, c], ins[r, c + 1], ins[r + 1, c + 1], ins[r + 1, c]
      if tl == tr == br == bl:
        continue
      top, right, bottom, left = ('h', r, c), ('v', r, c + 1), ('h', r + 1, c), ('v', r, c)
      crossed = [e for e, p, q in ((top, tl, tr), (right, tr, br), (bottom, br, bl), (left, bl, tl)) if p != q]
      if len(crossed) == 2:
        link(*crossed)
        continue
      # saddle: the two corners whose state differs from the cell centre are cut off
      centre = (f[r, c] + f[r, c + 1] + f[r + 1, c + 1] + f[r + 1, c]) / 4 >= 0.5
      if tr != centre:
        link(top, right)
        link(bottom, left)
      else:
        link(left, top)
        link(right, bottom)
  rings = []
  seen = set()
  for start in nb:
    if start in seen:
      continue
    ring, prev, cur = [], None, start
    while cur not in seen:
      seen.add(cur)
      ring.append(pt(cur))
      nxt = [k for k in nb[cur] if k != prev and k not in seen]
      if not nxt:
        break
      prev, cur = cur, nxt[0]
    if len(ring) >= 3:
      rings.append(ring)
  return rings


def icon_features(rgb, alpha, m, w, h):
  """Filled polygons ('F' features, page points) tracing a small raster image with a few flat
  colours, e.g. a traffic sign: one stacked layer per colour, from the outermost colour (the whole
  opaque shape) to the innermost (e.g. the digits on the sign)."""
  ph, pw = alpha.shape
  opaque = alpha >= 0.5
  if opaque.sum() < 20:
    return []
  # palette from pixels like one of their neighbours (thin strokes too), without the anti-aliased
  # mixtures of two palette colours along edges
  pad = np.pad(rgb, ((1, 1), (1, 1), (0, 0)), mode='edge')
  diff = np.min([np.abs(pad[1 + dr:ph + 1 + dr, 1 + dc:pw + 1 + dc] - rgb).max(2)
                 for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1))], axis=0)
  flat = opaque & (alpha > 0.9) & (diff < 12)
  if flat.sum() < 10:
    flat = opaque
  px = rgb[flat]
  _, inv, counts = np.unique((px // 32).astype(int), axis=0, return_inverse=True, return_counts=True)
  inv = inv.ravel()
  palette = []

  def mixture(col):
    for i, p in enumerate(palette):
      for q in palette[i + 1:]:
        t = np.clip(np.dot(col - p, q - p) / max(np.dot(q - p, q - p), 1e-9), 0, 1)
        if np.linalg.norm(col - (p + t * (q - p))) < 40:
          return True
    return False
  for k in np.argsort(-counts):
    if counts[k] < max(3, 0.01 * len(px)) or len(palette) >= 6:
      break
    col = px[inv == k].mean(0)
    if all(np.abs(col - p).sum() > 120 for p in palette) and not mixture(col):
      palette.append(col)
  pal = np.array(palette)
  dist = np.abs(rgb[:, :, None, :] - pal[None, None]).sum(3)
  label = np.argmin(dist, 2)
  # depth of each pixel inside the opaque shape (erosion steps): outer colours first
  depth = np.zeros((ph, pw))
  cur = opaque.copy()
  while cur.any():
    depth += cur
    p = np.pad(cur, 1)
    cur = cur & p[:-2, 1:-1] & p[2:, 1:-1] & p[1:-1, :-2] & p[1:-1, 2:]
  order = sorted(range(len(pal)), key=lambda i: depth[opaque & (label == i)].mean() if (opaque & (label == i)).any() else 1e9)
  sx, sy = w / pw, h / ph
  out = []
  for k, ci in enumerate(order):
    if k == 0:
      field = alpha
    else:
      # share of the colours of this and the inner layers in the pixel: projection of its colour
      # onto the line from the nearest outer colour to the nearest inner one
      s = pal[order[k:]][np.argmin(dist[:, :, order[k:]], 2)]
      n = pal[order[:k]][np.argmin(dist[:, :, order[:k]], 2)]
      sn = s - n
      t = ((rgb - n) * sn).sum(2) / np.maximum((sn * sn).sum(2), 1e-9)
      field = alpha * np.clip(t, 0, 1)
    rings = []
    for ring in _contours(field):
      q = np.array(ring) * (sx, sy)
      if abs(svgparse.signed_area(q.ravel().tolist())) < sx * sy:
        continue
      rings.append(svgparse.xform(q.ravel().tolist(), m))
    if rings:
      c = pal[ci]
      out.append(('F', rings, {'c': '#%02x%02x%02x' % tuple(int(round(v)) for v in np.clip(c, 0, 255)),
                               'a': 1.0, 'w': 0}))
  return out


def icons(svg_path, order, max_w, max_h, td):
  """Traced small raster images (see icon_images, icon_features) on the page."""
  out = []
  for uri, muri, m, w, h in icon_images(svg_path, order, max_w, max_h):
    rgb = decode_image(uri, td)
    if rgb is None:
      continue
    alpha = np.ones(rgb.shape[:2], np.float32)
    if muri:
      mimg = decode_image(muri, td)
      if mimg is not None and mimg.shape[:2] == rgb.shape[:2]:
        alpha = mimg.mean(2) / 255
    out += icon_features(rgb, alpha, m, w, h)
  return out


def _runs_1d(mask, min_len=180, max_gap=15):
  idx = np.nonzero(mask)[0]
  if not len(idx):
    return []
  splits = np.nonzero(np.diff(idx) > max_gap)[0] + 1
  return [(int(g[0]), int(g[-1]) + 1) for g in np.split(idx, splits) if g[-1] - g[0] >= min_len]


def _section_ends_candidates(ref, title, ws):
  ends_m = section_ends(ref, title)
  if not ends_m:
    return []
  out = [ends_m]
  if any(w[4].startswith('Abschnitt') for w in ws):
    main = refdata.find_streets(ref, [_expand_hyphens((title or '').split(',')[0])])
    if len(main) == 1:
      ms = _dense(ref['streets'][main[0]])
      p60 = ms[np.argmin(np.hypot(ms[:, 0] - (0.4 * ends_m[0][0] + 0.6 * ends_m[1][0]),
                                  ms[:, 1] - (0.4 * ends_m[0][1] + 0.6 * ends_m[1][1])))]
      out.append([ends_m[0], p60])
    elif len(main) == 2:
      j_mid = _closest(_dense(ref['streets'][main[0]]), _dense(ref['streets'][main[1]]))[1]
      out.append([ends_m[0], j_mid])
  return out


def process(ref, pdf_path, windows, out_img_path, log=print, title=None):
  """Returns dict(features, affine, corners_lv95, stats) or None. title: of the planauflage."""
  page = find_page(pdf_path)
  if not page:
    return None
  best = None
  with tempfile.TemporaryDirectory() as td:
    svg = os.path.join(td, 'p.svg')
    subprocess.run(['pdftocairo', '-svg', '-f', str(page), '-l', str(page), pdf_path, svg], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300)
    imgs = [i for i in page_images(svg) if i[2] > 100 and i[3] > 100]
    ws = words(pdf_path, page)
    vz = [w for w in ws if w[4].startswith('Vollzug')]
    if not imgs:
      return None

    def consider(r, img, x, y, w, h, sx, sy, inside, feats):
      nonlocal best
      m, t, mpx, st = r
      key = (accepted(st), st['inl1'] - 0.25 * st['med_px'])
      if best is None or key > best[0]:
        # page (px, py) -> pixel ((px - x) / sx, (py - y) / sy) -> metres (col*mpx, -row*mpx) -> LV95
        a, b = m[0, 0] * mpx / sx, -m[0, 1] * mpx / sy
        d, e = m[1, 0] * mpx / sx, -m[1, 1] * mpx / sy
        affine = [float(a), float(b), float(t[0] - a * x - b * y), float(d), float(e), float(t[1] - d * x - e * y)]
        corners = georef.apply_affine(affine, [[x, y], [x + w, y], [x + w, y + h], [x, y + h]])
        panel = [f for f in feats if inside(*_center(f[1]))]
        save_jpeg(img, out_img_path, td)
        best = (key, {'features': panel, 'affine': affine, 'corners_lv95': corners.tolist(), 'stats': st,
                      'page': page, 'rect': [x, y, w, h], 'scale_px_m': mpx})

    if not vz:
      root = ET.parse(svg).getroot()
      pw = float((root.get('width') or '595').replace('pt', ''))
      ph = float((root.get('height') or '842').replace('pt', ''))
      pref = os.path.join(td, 'full')
      subprocess.run(['pdftocairo', '-png', '-r', '150', '-f', str(page), '-l', str(page), '-singlefile',
                      pdf_path, pref], check=True, timeout=120)
      s_ = cairo.ImageSurface.create_from_png(pref + '.png')
      fimg = np.ndarray((s_.get_height(), s_.get_stride() // 4, 4), np.uint8,
                        s_.get_data())[:, :s_.get_width(), :3][:, :, ::-1].astype(np.float32)
      fh, fw = fimg.shape[:2]
      nonwhite = (fimg.min(2) < 245) | ((fimg.max(2) - fimg.min(2)) > 15)
      strip_labels = []
      for i, w_ in enumerate(ws):
        if w_[4] == 'bis':
          ctx = [u[4] for u in ws[max(0, i - 2):min(len(ws), i + 3)]
                 if abs(u[0] - w_[0]) < 150 and abs(u[1] - w_[1]) < 150]
          strip_labels.append(((w_[1] + w_[3]) / 2, ' '.join(ctx)))
      main_hint = (title or '').split(',')[0]
      strip_ems = [(wy, section_ends(ref, lt, main_hint=main_hint))
                   for wy, lt in strip_labels if ' bis ' in lt]
      strip_ems = [(wy, em) for wy, em in strip_ems if em]
      for r0, r1 in _runs_1d(nonwhite.mean(1) > 0.15, min_len=180, max_gap=15):
        col_runs = _runs_1d(nonwhite[r0:r1].mean(0) > 0.15, min_len=200, max_gap=15)
        if not col_runs:
          continue
        c0, c1 = col_runs[-1]
        sub = np.ascontiguousarray(fimg[r0:r1, c0:c1])
        x, y = c0 * pw / fw, r0 * ph / fh
        w, h = (c1 - c0) * pw / fw, (r1 - r0) * ph / fh
        if any(y <= (w_[1] + w_[3]) / 2 <= y + h and w_[4].startswith('Bestehend') for w_ in ws):
          continue
        sx, sy = w / sub.shape[1], h / sub.shape[0]
        red = (sub[:, :, 0] > 190) & (sub[:, :, 0] - sub[:, :, 1] > 45) & (sub[:, :, 0] - sub[:, :, 2] > 30)
        red[:, :min(55, sub.shape[1] // 6)] = False
        if red.sum() < 50:
          continue
        rr, cc = np.nonzero(red)
        pts = np.column_stack([cc, rr]).astype(np.float64)
        ctr = pts.mean(0)
        ax = np.linalg.svd(pts - ctr, full_matrices=False)[2][0]
        pr = (pts - ctr) @ ax
        p_lo, p_hi = np.percentile(pr, [2, 98])
        ends_px = [pts[np.argmin(np.abs(pr - p_lo))], pts[np.argmin(np.abs(pr - p_hi))]]
        em_cands = [em for wy, em in strip_ems if y <= wy <= y + h]
        if not strip_ems:
          em_cands.extend(_section_ends_candidates(ref, title, ws))
        for em in em_cands:
          r = register_prior(ref, sub, ends_px, em, [], log=log)
          if r:
            consider(r, sub, x, y, w, h, sx, sy, lambda px, py: False, [])
      return best[1] if best else None

    vx = (vz[0][0] + vz[0][2]) / 2
    # images of the 'Geplanter Vollzug' panel: below the title, horizontally nearest to it
    imgs = [i for i in imgs if i[1] + i[3] > vz[0][3]]
    imgs.sort(key=lambda i: abs(i[0] + i[2] / 2 - vx))
    if not imgs:
      return None
    near = abs(imgs[0][0] + imgs[0][2] / 2 - vx)
    cands = [i for i in imgs if abs(i[0] + i[2] / 2 - vx) < near + 50][:2]
    # the panel may be a full base map with tinted tiles (e.g. zones) drawn over parts of it: try
    # the largest image spanning the title's x too
    spans = [i for i in imgs if i[0] <= vx <= i[0] + i[2]]
    if spans:
      big = max(spans, key=lambda i: i[2] * i[3])
      if big not in cands:
        cands.append(big)
    loaded = []
    for x, y, w, h, _, _, uri, mat, order in cands:
      img = load_oriented(uri, mat, td)
      if img is None:
        continue
      # the drawing over the map image: what is painted before it is hidden
      svg_c = os.path.join(td, f'after{order}.svg')
      svg_after(svg, order, svg_c)
      feats = svgparse.parse(svg_c, trace_masks=False)
      # small raster symbols on the map (e.g. speed-limit signs), traced into polygons; small enough
      # never to be taken for the measure's outline in overlay_ends
      feats += icons(svg, order, 0.15 * w, 0.15 * h, td)
      ih, iw = img.shape[:2]
      sx, sy = w / iw, h / ih  # page points per pixel

      def inside(px, py, x=x, y=y, w=w, h=h):
        return x <= px <= x + w and y <= py <= y + h
      labels = []
      for wd in ws:
        cx, cy = (wd[0] + wd[2]) / 2, (wd[1] + wd[3]) / 2
        if inside(cx, cy):
          k = refdata.norm_name(wd[4])
          if k in ref['street_norm']:
            labels.append((((cx - x) / sx, (cy - y) / sy), ref['street_norm'][k]))
      loaded.append((img, x, y, w, h, sx, sy, labels, inside, feats))

    for ends_m in _section_ends_candidates(ref, title, ws):
      for img, x, y, w, h, sx, sy, labels, inside, feats in loaded:
        ends_px = overlay_ends(feats, ws, x, y, sx, sy, w, h)
        if ends_px:
          r = register_prior(ref, img, ends_px, ends_m, labels, log=log)
          if r:
            consider(r, img, x, y, w, h, sx, sy, inside, feats)
      if best and best[0][0]:
        break
    if best is None or not best[0][0]:
      for img, x, y, w, h, sx, sy, labels, inside, feats in loaded:
        names = sorted({n for _, n in labels})
        win = list(windows)
        if names:
          pts = np.concatenate([np.concatenate(ref['streets'][n]) for n in names])
          win.append((pts[:, 0].min(), pts[:, 1].min(), pts[:, 0].max(), pts[:, 1].max()))
        win = [b_ for b_ in win if (b_[2] - b_[0]) < 6000 and (b_[3] - b_[1]) < 6000][:4]
        if not win:
          continue
        r = register(ref, img, win, labels, log=log)
        if r:
          consider(r, img, x, y, w, h, sx, sy, inside, feats)
  return best[1] if best else None


def _center(coords):
  xs = [v for c in coords for v in c[0::2]]
  ys = [v for c in coords for v in c[1::2]]
  return (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
