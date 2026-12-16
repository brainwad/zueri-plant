"""Title-block metadata of plan sheets and contact sheets (via pdftotext)."""
import collections
import html
import re
import subprocess

import numpy as np

WORD = re.compile(r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">([^<]*)</word>')
PAGE = re.compile(r'<page width="([\d.]+)" height="([\d.]+)">')


def words(pdf_path, page=1):
  # -cropbox: same page frame as pdftocairo (vector extraction)
  out = subprocess.run(['pdftotext', '-q', '-cropbox', '-bbox', '-f', str(page), '-l', str(page), pdf_path, '-'],
                       capture_output=True, timeout=300).stdout.decode('utf-8', 'replace')
  pg = PAGE.search(out)
  size = (float(pg.group(1)), float(pg.group(2))) if pg else None
  # pdftotext reports the unrotated page size but places words in the rotated frame
  info = subprocess.run(['pdfinfo', '-f', str(page), '-l', str(page), pdf_path],
                        capture_output=True, timeout=60).stdout.decode('utf-8', 'replace')
  rot = re.search(r'Page\s+%d rot:\s+(\d+)' % page, info)
  if size and rot and int(rot.group(1)) % 180 == 90:
    size = size[::-1]
  ws = [(float(a), float(b), float(c), float(d), html.unescape(t)) for a, b, c, d, t in WORD.findall(out)]
  return merge_fragments(ws), size


def raw_words(pdf_path, page=1):
  """Words in PDF stream order (-raw -bbox), preserving digit/word order on rotated labels."""
  out = subprocess.run(['pdftotext', '-q', '-cropbox', '-raw', '-bbox', '-f', str(page), '-l', str(page), pdf_path, '-'],
                       capture_output=True, timeout=300).stdout.decode('utf-8', 'replace')
  ws = [(float(a), float(b), float(c), float(d), html.unescape(t)) for a, b, c, d, t in WORD.findall(out)]
  return merge_fragments(ws)


def merge_fragments(ws):
  """Joins letter fragments of one word that pdftotext split ('Pl' 'an' -> 'Plan')."""
  out = []
  for w in ws:
    if out:
      p = out[-1]
      h = max(p[3] - p[1], 1)
      if (abs(w[1] - p[1]) < 0.2 * h and abs(w[3] - p[3]) < 0.2 * h and 0 <= w[0] - p[2] < 0.12 * h and
          re.search(r'[A-Za-zÄÖÜäöü]$', p[4]) and re.match(r'[a-zäöü]', w[4])):
        out[-1] = (p[0], min(p[1], w[1]), w[2], max(p[3], w[3]), p[4] + w[4])
        continue
    out.append(w)
  return out


def _below(ws, lab, width_f=14, height_f=3.2):
  """Words in the table cell below a label (values are often in a larger font than labels)."""
  x0, y0, x1, y1 = lab[:4]
  h = max(y1 - y0, 7.0)
  sel = [w for w in ws if y1 - 0.2 * h <= w[1] <= y1 + height_f * h and
         x0 - 3 * h <= w[0] <= x0 + width_f * h and (w[3] - w[1]) < 4 * h]
  sel.sort(key=lambda w: (round(w[1] / h), w[0]))
  return sel


def _labels(ws, first, second, maxgap=4.0):
  """Positions of two-word labels like 'Bau' 'Nr' (allowing '-' and '.' between)."""
  out = []
  word = first.split('|')[0].strip('^$')  # e.g. 'Bau'
  for i, w in enumerate(ws):
    if re.match(r'^%s\s*-?\s*Nr\.?:?$' % word, w[4], re.I):  # one word: 'Bau-Nr.'
      out.append((w[0], w[1], w[2], w[3], w[4]))
      continue
    if not re.match(first, w[4], re.I):
      continue
    h = w[3] - w[1]
    for w2 in ws[i + 1:i + 5]:
      if abs(w2[1] - w[1]) < 0.5 * h and 0 <= w2[0] - w[2] < maxgap * h and re.match(second, w2[4], re.I):
        out.append((w[0], w[1], w2[2], w2[3], w[4]))
        break
  return out


def project_number_from(text):
  m = re.search(r"(?<![\d.])(\d{2})\s?[.'’]?\s?(\d{3})(?![\d])", text)
  if not m or m.group(1) + m.group(2) == '00000':
    return None
  return m.group(1) + m.group(2)


SURVEY_NR = re.compile(r'[A-Z]{2}\d{3,5}')


def survey_labels(ws):
  """Parcel and building numbers of the survey drawn on the plan ('AA3387'): [(text, x, y)].

  Rotated labels come out of pdftotext as single characters, possibly interleaved with the
  characters of other rotated labels: they are chained by position (equal steps along a line).
  """
  out = [(w[4], (w[0] + w[2]) / 2, (w[1] + w[3]) / 2) for w in ws if SURVEY_NR.fullmatch(w[4])]
  single = [i for i, w in enumerate(ws) if len(w[4]) == 1 and w[4].isalnum()]
  pos = {i: k for k, i in enumerate(single)}
  used = set()

  def centre(i):
    w = ws[i]
    return np.array([(w[0] + w[2]) / 2, (w[1] + w[3]) / 2]), max(w[2] - w[0], w[3] - w[1])
  for i in single:
    if i in used:
      continue
    chain, step = [i], None
    while True:
      c0, s0 = centre(chain[-1])
      nxt = None
      for j in single[pos[chain[-1]] + 1:pos[chain[-1]] + 5]:
        if j in used or j in chain:
          continue
        c1, s1 = centre(j)
        d = c1 - c0
        dist = np.hypot(*d)
        if not (0.7 < s1 / s0 < 1.4 and 0.4 * s0 < dist < 1.6 * s0):
          continue
        if step is not None and (np.dot(d, step) < 0.9 * dist * np.hypot(*step)):
          continue
        nxt = (j, d)
        break
      if nxt is None:
        break
      chain.append(nxt[0])
      step = nxt[1] if step is None else step
    if len(chain) < 5:
      continue
    s = ''.join(ws[k][4] for k in chain)
    for m in SURVEY_NR.finditer(s):
      ks = chain[m.start():m.end()]
      cs = np.array([centre(k)[0] for k in ks])
      out.append((m.group(0), float(cs[:, 0].mean()), float(cs[:, 1].mean())))
      used.update(ks)
  # rotated labels may also come out in pieces in reverse order ('39' '43' 'AA'): groups of short
  # pieces lined up next to each other, read in both directions
  found = {o[0] for o in out}
  short = [i for i, w in enumerate(ws) if len(w[4]) <= 3 and w[4].isalnum() and i not in used]
  if short:
    c = np.array([[(ws[i][0] + ws[i][2]) / 2, (ws[i][1] + ws[i][3]) / 2] for i in short])
    sz = np.array([max(ws[i][2] - ws[i][0], ws[i][3] - ws[i][1]) for i in short])
    csz = np.array([min(ws[i][2] - ws[i][0], ws[i][3] - ws[i][1]) for i in short])
    par = list(range(len(short)))

    def find(a):
      while par[a] != a:
        par[a] = par[par[a]]
        a = par[a]
      return a
    order = np.argsort(c[:, 0])
    for a_i, a in enumerate(order):
      for b in order[a_i + 1:]:
        if c[b, 0] - c[a, 0] > 0.6 * (sz[a] + sz[b]) + 1:
          break
        if (np.hypot(*(c[a] - c[b])) < 0.6 * (sz[a] + sz[b]) + 1 and 0.5 < csz[a] / csz[b] < 2):
          par[find(a)] = find(b)
    groups = collections.defaultdict(list)
    for k in range(len(short)):
      groups[find(k)].append(k)
    lines = []
    for g in groups.values():
      if len(g) < 2:
        continue
      pc = c[g]
      u = pc - pc.mean(0)
      direction = np.linalg.svd(u, full_matrices=False)[2][0]
      if np.abs(u @ np.array([-direction[1], direction[0]])).max() <= 0.5 * np.median(csz[g]):
        lines.append((g, direction))
      elif len(g) <= 20:
        # building and parcel numbers stacked right on top of each other: collinear runs
        tol = 0.15 * np.median(csz[g])
        seen = set()
        for i in range(len(g)):
          for j in range(i + 1, len(g)):
            dv = c[g[j]] - c[g[i]]
            ln = np.hypot(*dv)
            if ln < 1e-3:
              continue
            dv = dv / ln
            nv = np.array([-dv[1], dv[0]])
            sub = [k for k in g if abs(np.dot(c[k] - c[g[i]], nv)) <= tol]
            if len(sub) < 3:
              continue
            sub = [sub[k] for k in np.argsort((c[sub] - c[sub].mean(0)) @ dv)]
            runs, cur = [], [sub[0]]
            for k in sub[1:]:
              if np.hypot(*(c[k] - c[cur[-1]])) <= 0.6 * (sz[k] + sz[cur[-1]]) + 1:
                cur.append(k)
              else:
                runs.append(cur)
                cur = [k]
            runs.append(cur)
            for r in runs:
              if len(r) >= 3 and tuple(sorted(r)) not in seen:
                seen.add(tuple(sorted(r)))
                lines.append((r, dv))
    for g, direction in lines:
      u = c[g] - c[g].mean(0)
      g = [g[k] for k in np.argsort(u @ direction)]
      for seq in (g, g[::-1]):
        toks = [ws[short[k]][4] for k in seq]
        s = ''.join(toks)
        owner = [k for k, t in zip(seq, toks) for _ in t]
        for m in SURVEY_NR.finditer(s):
          if m.group(0) in found:
            continue
          ks = sorted(set(owner[m.start():m.end()]))
          out.append((m.group(0), float(c[ks, 0].mean()), float(c[ks, 1].mean())))
          found.add(m.group(0))
  return out


def _extract_plan_nr(rws, plan_labels, bau_nr=None, bau_tb=False):
  for lab in plan_labels:
    x0, y0, _, y1 = lab[:4]
    h = max(y1 - y0, 7.0)
    sel = [w for w in rws if y1 - 0.35 * h <= w[1] <= y1 + 3.2 * h and (w[1] + w[3]) / 2 > y1 + 0.2 * h and
           x0 - 1.2 * h <= w[0] <= x0 + 12 * h and 0.5 * (y1 - y0) <= (w[3] - w[1]) < 4 * h]
    if not sel:
      continue
    # Compressed CAD fonts report wide glyph boxes where '-' has a smaller xMin than the digit before it;
    # grouping advancing stream runs keeps characters in stream order while ordering separate words left-to-right.
    runs = []
    for w in sel:
      if runs:
        prev = runs[-1][-1]
        wh, ph = w[3] - w[1], prev[3] - prev[1]
        wcx, pcx = (w[0] + w[2]) / 2, (prev[0] + prev[2]) / 2
        single = len(w[4]) == 1 and len(prev[4]) == 1
        advances = (wcx > pcx + 0.01 or w[0] > prev[0] + 0.1) if single else (wcx > pcx + 0.01)
        min_x0 = prev[0] - 2.0 if single else prev[2] - 0.5 * wh
        if (abs((w[1] + w[3]) / 2 - (prev[1] + prev[3]) / 2) < 0.45 * max(wh, ph) and
            0.6 <= wh / max(ph, 1e-3) <= 1.67 and advances and
            min_x0 <= w[0] <= prev[2] + 4.0 * max(wh, h)):
          runs[-1].append(w)
          continue
      runs.append([w])
    rows = []
    for r in runs:
      ry = sum((w[1] + w[3]) / 2 for w in r) / len(r)
      rh = sum(w[3] - w[1] for w in r) / len(r)
      rx0, rx1 = min(w[0] for w in r), max(w[2] for w in r)
      placed = False
      for row in rows:
        if abs(ry - row['y']) < 0.4 * max(rh, row['h']) and 0.65 <= rh / row['h'] <= 1.55:
          if not any(min(rx1, ox1) - max(rx0, ox0) > 0.5 * min(rx1 - rx0, ox1 - ox0) for ox0, ox1, _ in row['runs']):
            row['runs'].append((rx0, rx1, r))
            placed = True
            break
      if not placed:
        rows.append({'y': ry, 'h': rh, 'runs': [(rx0, rx1, r)]})
    rows.sort(key=lambda row: row['y'])
    cands = []
    for row in rows:
      row_runs = [r for _, _, r in sorted(row['runs'], key=lambda t: t[0])]
      parts = []
      prev = None
      for r in row_runs:
        for w in r:
          if prev is not None and w[0] - prev[2] > 0.2 * (w[3] - w[1]):
            parts.append(' ')
          parts.append(w[4])
          prev = w
      line = ''.join(parts)
      line = re.sub(r"(?<!\d)(\d{2})['’](\d{3})(?!\d)", r'\1\2', line)
      line = re.sub(r"(?<!\d)(\d{2})\s+(\d{3})(?=\s*[-/])", r'\1\2', line)
      line = re.sub(r'\s*([-/:])\s*', r'\1', line)
      line = re.sub(r'\b(\d{5}(?:-\d{1,3})?)\s+(\d{1,4})\b', r'\1-\2', line)
      for m in re.finditer(r'\d[\d\-./_]{3,}\d', line):
        val = m.group(0)
        if not re.fullmatch(r'\d+\.\d+/\d+\.\d+', val):
          cands.append((row['y'], -len(val), val))
    if cands:
      y_first = cands[0][0]
      return min([c for c in cands if abs(c[0] - y_first) < 4.0], key=lambda c: (c[1], c[0]))[2]
    if bau_nr and bau_tb and rows:
      first_line = ''.join(w[4] for _, _, r in sorted(rows[0]['runs'], key=lambda t: t[0]) for w in r).strip()
      if re.fullmatch(r'-?\d{2,4}', first_line):
        return f"{bau_nr}-{first_line.lstrip('-')}"
  return None


def parse_plan(pdf_path, page=1):
  ws, size = words(pdf_path, page)
  res = {'page_size': size}
  # TAZ Bau-Nr. (project number): the title-block label sits in one row with 'Plan-Nr.';
  # other 'Bau-Nr.' labels on the sheet usually refer to adjacent projects
  bau_labels = _labels(ws, r'^Bau$|^Bau-?$', r'^-?Nr')
  plan_labels = _labels(ws, r'^Plan$|^Plan-?$', r'^-?Nr')

  def in_row(lab):
    h = lab[3] - lab[1]
    return any(abs(p[1] - lab[1]) < h and 0 < p[0] - lab[0] < 40 * h for p in plan_labels)
  bau_labels.sort(key=lambda lab: not in_row(lab))
  for lab in bau_labels:
    # the value nearest to the label (wide cells may also catch the neighbours' values)
    cx = (lab[0] + lab[2]) / 2
    cands = sorted(_below(ws, lab, 10, 3.2), key=lambda w: abs((w[0] + w[2]) / 2 - cx) + abs(w[1] - lab[3]))
    pn = next((project_number_from(w[4]) for w in cands if project_number_from(w[4])), None)
    if not pn:
      pn = project_number_from(' '.join(w[4] for w in _below(ws, lab, 10, 3.2)))
    if pn:
      res['bau_nr'] = pn
      res['bau_nr_titleblock'] = in_row(lab)
      break
  joined = ' '.join(w[4] for w in ws)
  m = re.search(r'Bau\s*-?\s*Nr\.?\s*:?\s*(\d{2})\s?\.?\s?(\d{3})(?!\d)', joined)
  if m:
    res['bau_nr_text'] = m.group(1) + m.group(2)
  plan_labels.sort(key=lambda lab: not any(abs(b[1] - lab[1]) < lab[3] - lab[1] for b in bau_labels))
  if plan_labels:
    pn = _extract_plan_nr(raw_words(pdf_path, page), plan_labels, res.get('bau_nr'), res.get('bau_nr_titleblock'))
    if pn:
      res['plan_nr'] = pn
  # project leader
  for i, w in enumerate(ws):
    if re.match(r'^Projektleit', w[4], re.I):
      prev = ws[i - 1][4] if i else ''
      lab = (ws[i - 1][0], w[1], w[2], w[3]) if prev.upper().startswith('TAZ') else w[:4]
      # skip the approval sentence 'Von Direktorin genehmigt, TAZ Projektleitung'
      if i >= 2 and re.match(r'genehmigt', ws[i - 2][4], re.I):
        continue
      sel = _below(ws, lab, 16, 2.6)
      val = ' '.join(x[4] for x in sel).strip(' :')
      val = re.sub(r'\s*\.\s*', '. ', val).strip()
      if val and re.search(r'[A-Za-zÄÖÜäöü]{3}', val) and not re.search(r'Änderung|Datum|Datei', val):
        res['leader_short'] = val
        break
  # scale: '1 : 200' with the largest glyphs on the sheet
  cands = []
  for i in range(len(ws) - 2):
    a, b, c = ws[i], ws[i + 1], ws[i + 2]
    if a[4] == '1' and b[4] == ':' and re.fullmatch(r'\d{2,4}', c[4]):
      cands.append((a[3] - a[1], int(c[4])))
  for w in ws:
    m = re.fullmatch(r'1:(\d{2,4})', w[4])
    if m:
      cands.append((w[3] - w[1], int(m.group(1))))
  cands = [c for c in cands if c[1] in (100, 200, 250, 500, 1000, 2000)]
  if cands:
    res['scale'] = max(cands)[1]
    res['scales'] = sorted({c[1] for c in cands})
  try:
    info = subprocess.run(['pdfinfo', pdf_path], capture_output=True, timeout=60).stdout.decode('utf-8', 'replace')
    m = re.search(r'^Title:\s*(.*)$', info, re.M)
    if m:
      res['pdf_title'] = m.group(1).strip()
  except subprocess.SubprocessError:
    pass
  res['text'] = ' '.join(w[4] for w in ws)
  res['words'] = ws
  return res


def parse_contact(pdf_path):
  """'Auskunft zum Projekt:' name from an Ansprechpersonen / Kontakt sheet."""
  out = subprocess.run(['pdftotext', '-q', '-layout', pdf_path, '-'], capture_output=True,
                       timeout=120).stdout.decode('utf-8', 'replace')
  lines = [l.strip() for l in out.splitlines()]
  for i, l in enumerate(lines):
    if re.search(r'Auskunft\s+zum\s+Projekt|Projektleit', l, re.I):
      rest = re.split(r':', l, 1)
      cand = [rest[1].strip()] if len(rest) > 1 and rest[1].strip() else []
      cand += [x for x in lines[i + 1:i + 6] if x]
      for c in cand:
        c = re.split(r'\s{3,}', c)[0]
        if re.search(r'Auskunft|Verfahren|Werdmühle|^T\s*\+|^Tel|@|\d{3}', c, re.I):
          continue
        if re.fullmatch(r"[A-ZÄÖÜ][\wÄÖÜäöüéèàç'\-]+(?:\s+[A-ZÄÖÜ][\wÄÖÜäöüéèàç'\-.]+){1,3}", c):
          return c
  return None


def common(values):
  values = [v for v in values if v]
  if not values:
    return None
  return collections.Counter(values).most_common(1)[0][0]
