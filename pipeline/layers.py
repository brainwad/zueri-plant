"""Optional-content (OCG) handling: layer classification and per-layer vector extraction.

Every plan layer is mapped onto one of the common categories of the Tiefbauamt
plan standard (01 Titelblatt ... 09 Anschlussprojekte). Vector content per
category is obtained by rendering the page with poppler (`pdftocairo -svg`)
with only that category's OCGs switched on, and subtracting what is visible
when only their ancestor groups are on.
"""
import collections
import colorsys
import os
import re
import subprocess
import tempfile

import pdfmini
import svgparse

# key, German label, English label, visible by default
CATEGORIES = [
    ('titel', 'Titelblatt, Legende', 'Title block, legend', False),
    ('geoz', 'Grundlagen (amtliche Vermessung)', 'Base data (cadastral survey)', True),
    ('bestand', 'Situation', 'Situation', True),
    ('bestand_baeume', 'Bäume', 'Trees', True),
    ('projekt', 'Situation', 'Situation', True),
    ('projekt_flaeche', 'Flächen', 'Areas', True),
    ('projekt_baeume', 'Bäume', 'Trees', True),
    ('vbz', 'Öffentlicher Verkehr', 'Public transport', True),
    ('abbruch', 'Abbruch', 'Demolition', True),
    ('dritt', 'Anschluss- und Drittprojekte', 'Adjacent and third-party projects', True),
    ('other', 'Übrige Ebenen', 'Other layers', True),
    # the vectors of traffic-order maps (drawn over the base map; 'raster' is the map image itself)
    ('vv', 'Vordergrund (Verkehrsvorschriften)', 'Foreground (traffic orders)', False),
    ('raster', 'Hintergrund (Verkehrsvorschriften)', 'Background (traffic orders)', False),
]
CAT_KEYS = [c[0] for c in CATEGORIES]
BY_NUMBER = {1: 'titel', 2: 'geoz', 3: 'bestand', 4: 'bestand_baeume', 5: 'projekt',
             6: 'projekt_flaeche', 7: 'projekt_baeume', 8: 'vbz', 9: 'dritt'}


def norm(s):
  s = s.lower()
  for a, b in (('ä', 'ae'), ('ö', 'oe'), ('ü', 'ue'), ('é', 'e')):
    s = s.replace(a, b)
  return s


def classify_dgn(name):
  """Returns the category key for a single-purpose CAD reference model name, or None."""
  n = norm(name)
  if not re.search(r'\.(dgn|bla|dxf|dwg)(<|$)', n):
    return None
  if re.search(r'anschluss+proj|drittproj|fremd|^3\.?\s*projekt\b|_drit_', n):
    return 'dritt'
  if re.search(r'legende|titelblatt|(?:^|[\W_])tb(?:\.dgn|[\W_])', n):
    return 'titel'
  if re.search(r'(?:^|[\W_])vbz(?:$|[\W_])', n):
    return 'vbz'
  if re.search(r'geoz|(?:^|[\W_])av(?:$|[\W_])|abstandslinie', n):
    return 'geoz'
  if re.search(r'(?:^|[\W_])(?:b|best)_|bestvariante|feldaufnahmen|katasterergaenzung|_0_(?:be|wl)_|(?:^|[\W_])bp-g-si-(?:wl|kataster)', n):
    return 'bestand'
  if re.search(r'variante.*flaech|_sb_si_fl\.', n):
    return 'projekt_flaeche'
  if re.search(r'_sb_si_li\.|^proj_|(?:^|[\W_])bp-a-si-sb\.', n):
    return 'projekt'
  return None


def classify(name, anc_cats=()):
  """Returns the category key for a layer name, or None."""
  n = norm(name)
  if re.search(r'\.(dgn|bla|dxf|dwg)(<|$)', n):
    return None
  if re.search(r'anschluss+proj|drittproj|fremdproj|^3\.?\s*projekt\b|^d\s+\w{3,5}\s+(frb|fla|lin|sra|sym|txt|bem)\b', n):
    return 'dritt'
  if re.search(r'titelbla|titelbaltt|plankopf|tbf[-\s]+(?:kopf|schraffur)|legende|nordpfeil|^lay\b|^vp lay\b|^[bp]\s+bla\b|'
               r'(?:^|[\W_])tb[_\-]|^tb$|^pf[_\-]|planrahmen|planlayout|format\s*-\s*rahmen|planausschnitt|planeinteilung|unterschrift|'
               r'(?:^|[\W_])(?:baum|parkplatz)[-\s]*bilanz|^uebersichtsplan$|^9[-_]?logo|^taz\s+ebene\s+1\b|^umgebung global$', n):
    return 'titel'
  if re.search(r'(?:^|[\W_])vbz(?:$|[\W_])', n) and not re.search(r'(?:ausser|ohne)\s+vbz', n):
    return 'vbz'
  baum = re.search(r'baeume|(?:^|[\W_])baum(?:$|[\W_])', n) and not re.search(
      r'bandierung|umrandung|baumscheibe|baumgrube|baumkranz|baumabdeckung|bilanz', n)
  if baum:
    if 'bestand' in anc_cats or re.search(r'(?:^|[\W_])(?:best(ehend[a-z]*|\.|and)?|b)(?:$|[\W_])|^\s*°|taz\s*101-5', n):
      return 'bestand_baeume'
    if 'projekt' in anc_cats or re.search(r'(?:^|[\W_])(?:proj(ekt|ektiert[a-z]*|\.)?|pro|vp|p|sb)(?:$|[\W_])|^\s*\*|neue ebene', n):
      return 'projekt_baeume'
  if re.match(r'^b\s+(?:gbv|avs)\b', n):
    if re.search(r'\b(diverses|markierung|moeblierung|txt|sym)\b', n):
      return 'bestand'
    return 'geoz'
  if re.search(r'^b\s+\w{3,5}(?:\s+taz)?\s+(frb|fla|lin|sra|sym|txt|bem)\b|(?:^|\$|\|)(ccz|dav_|lkz|scz|taz\s+\d|wvz-|fwz\d|gzz\d|erz\d|upc-)', n):
    return 'bestand'
  if re.match(r'^p\s+\w{3,5}(?:\s+taz)?\s+(frb|fla|lin|sra|sym|txt|bem|3d)\b', n):
    return 'projekt_flaeche' if re.search(r'\b(frb|fla|sra)\b', n) else 'projekt'
  if re.search(r'projekt\s*taz', n):
    if re.search(r'flaech', n):
      return 'projekt_flaeche'
    return 'projekt'
  if re.search(r'geoz|amtliche vermessung|grundlage|grunddaten|kataster|(^|\|)grundl\b|(^|\|)av[_-]|'
               r'\bav[-\s]*daten|(?:^|[\W_])01\d{3}p?(?:$|[\W_])|\(avz01\d{3}', n):
    return 'geoz'
  if re.search(r'(?:^|\|)\s*(vp|vorprojekt|bauprojekt)\b', n):
    return 'projekt_flaeche' if re.search(r'flaech|schraff', n) else 'projekt'
  if re.search(r'^\W*(?:ebene\s*|taz[-_\s]*)?0?3[a-z]?\W.*best|^\W*bestand(?:$|[\W_])|^\W*bestehend(?:$|[\W_])', n):
    return 'bestand'
  m = re.match(r'^(?:\(keine\)\s*\(|\W)*(?:ebene\s*|taz[-_\s]*)?0([1-9])[a-z]?(?:\.|\s|_|-|$)', n)
  if m:
    return BY_NUMBER[int(m.group(1))]
  if re.match(r'^\s*°', n):
    return 'projekt' if re.search(r'projekt', n) else 'bestand'
  if re.match(r'^\s*\*', n):
    return 'projekt_flaeche' if re.search(r'flaech', n) else 'projekt'
  if re.search(r'\(taz\s*1\d{2}-\d\)', n):
    if re.match(r'^(fl\.?\s*-|flaeche|gehweg|strassen|parkflaechen)', n):
      return 'projekt_flaeche'
    return 'bestand'
  if re.match(r'^(?:flaeche\b|fl\.?\s*-\s*|gehweg\s*-\s*(?:flaechen|raster)|raster\s*-\s*gehweg|strassen\s*-\s*(?:flaechen|raster)|parkflaechen|pflaesterungen$)', n):
    return 'projekt_flaeche'
  if re.match(r'^(?:.*\|)?b_[a-z]{2,}(?:_|\b)', n):
    return 'bestand'
  if re.match(r'^(?:.*\|)?(?:sb_(?:fl|sf)_|pro-sit-fl-)', n) and not re.search(r'signalisation|baumkranz', n):
    return 'projekt_flaeche'
  if re.match(r'^(?:.*\|)?(?:p_)?(?:sb|ma|la|lw|bw|eh)_(?:fl|sf|li|sy|tx|ab|ax|bm)_|^pro-sit-', n):
    return 'projekt'
  m_sbb = re.match(r'^[a-z]{2}-[a-z]{1,3}-([abmnp])-', n)
  if m_sbb:
    return 'bestand' if m_sbb.group(1) == 'b' else 'projekt'
  if re.match(r'^s-(?:veg|belag|abschluss)\b', n) and not re.search(r'bestand', n):
    return 'projekt_flaeche'
  if re.match(r'^l-(?:veg|belag|abschluss|ausstattung|grenze)\b', n) and not re.search(r'bestand', n):
    return 'projekt'
  # free-form layer names (e.g. Allplan / GeoZ survey object names, '... Bestehend', '... Projekt')
  if re.match(r'^(gebaeude|gebaeudeteil|unterir|strasse, ?wege|uebrige (befest|humus|bestock)|gartenanlage|brunnen|'
              r'parzelle|hauseingang|hausnummern|assekuranznummern|(?:abstandslinie_)?baulinie|gebaeudenummer|parzellennummer|polizeinummer|'
              r'[lh]fp\d|markstein|bolzen|(unversicherter )?grenzpunkt|grenzen\b|kulturgrenzen|einzelobjekte|'
              r'gleisanlagen|bahngeleise|bruecke\b|tunnel|unterniveauflaechen|gewaesserlinien|offenes[- ]gewaesser|'
              r'strassen- und gewaessernamen|polygone punkte|mauerflaechen|mauern und treppen|'
              r'objektname|wichtige[- ]treppe|mauer, ?(sockel|hecken)|'
              r'einfahrt$|hochkamin, mast, pfeiler, an|eingedolt gewaesser|acker, wiese|'
              r'signatur treppe|kreuz$|trockenwiesen national|flussrichtung$|wasserbecken$|'
              r'silo, turm, gasometer, aussi)', n):
    return 'geoz'
  if re.search(r'(?:^|[\W_])(?:best(ehend[a-z]*|\.|and)?|feldaufnahmen|bestvariante)(?:$|[\W_])', n):
    return 'bestand'
  if re.search(r'(?:^|[\W_])(?:proj(ekt|ektiert[a-z]*|\.)?|abbruch|neubau|neu|neue ebene)(?:$|[\W_])|_n_', n):
    return 'projekt_flaeche' if re.search(r'flaech|stil+fl|schraff', n) else 'projekt'
  if n.strip() == 'verax':
    return 'abbruch'
  return None


COLOR_PROJ_BEST = frozenset({
    'strassrand', 'randabschluesse', 'belagsgrenze', 'randabschluss',
    'randabschluesse text', 'fahrtrichtung', 'tiefbau geometrie',
    'bahn', 'luftseil-, gondelbahn, skili',
})


def _is_achromatic(c):
  if not c or len(c) != 7 or c[0] != '#':
    return False
  r, g, b = int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)
  return max(r, g, b) - min(r, g, b) < 16


def _str(b):
  if isinstance(b, bytes):
    if b.startswith(b'\xfe\xff'):
      return b[2:].decode('utf-16-be', 'replace')
    try:
      return b.decode('utf-8')
    except UnicodeDecodeError:
      return b.decode('latin-1')
  return str(b)


class Ocg:
  """OCG structure of a document."""

  def __init__(self, pdf):
    self.pdf = pdf
    root = pdf.get(pdf.trailer['Root'][0])
    self.root_num = pdf.trailer['Root'][0]
    self.root = root
    r = lambda x: pdf.get(x[0]) if isinstance(x, pdfmini.Ref) else x
    self.r = r
    ocp = r(root.get('OCProperties'))
    self.names = {}
    self.parent = {}
    self.has_children = set()
    self.labels = {}
    if not ocp:
      return
    for o in r(ocp.get('OCGs', [])):
      self.names[o[0]] = _str(r(o).get('Name', b'?'))
    d = r(ocp.get('D', {})) or {}
    self.ocgs = r(ocp.get('OCGs', []))

    def walk(lst, parent, label):
      prev = None
      for x in r(lst) or []:
        if isinstance(x, pdfmini.Ref):
          if x[0] in self.names:
            self.parent.setdefault(x[0], parent)
            self.labels.setdefault(x[0], label)
            prev = x[0]
        elif isinstance(x, list):
          lab = label
          items = x
          if x and isinstance(x[0], (bytes, pdfmini.PStr)):
            lab = label + [_str(x[0])]
            items = x[1:]
            walk(items, parent, lab)
          else:
            if prev is not None:
              self.has_children.add(prev)
            walk(items, prev if prev is not None else parent, lab)
        elif isinstance(x, (bytes, pdfmini.PStr)):
          label = label + [_str(x)]

    walk(d.get('Order', []), None, [])

  def ancestors(self, n):
    out = []
    p = self.parent.get(n)
    while p is not None and p not in out:
      out.append(p)
      p = self.parent.get(p)
    return out

  def category(self, n):
    if self.parent and n not in self.parent:
      return None
    anc_cats = []
    for a in self.ancestors(n):
      ac = classify(self.names[a]) or classify_dgn(self.names[a])
      if ac:
        anc_cats.append(ac)
    c = classify(self.names[n], anc_cats)
    if not c and n not in self.has_children:
      c = classify_dgn(self.names[n])
    if c:
      return c
    if anc_cats:
      return anc_cats[0]
    for lab in reversed(self.labels.get(n, [])):
      c = classify(lab) or classify_dgn(lab)
      if c:
        return c
    return None


def is_container(ocg, n):
  if ocg.parent and n not in ocg.parent:
    return True
  if n in ocg.has_children:
    return True
  nm = norm(ocg.names[n]).strip()
  if nm in ('ebenen', 'referenzen', 'layers', 'levels', 'bilder', 'images',
            'defpoints', '', 'default', 'standard', '(keine) (default)',
            '0', 'keine', '(keine) (keine)', 'null'):
    return True
  return bool(re.search(r'\.(dgn|bla|dxf|dwg)(<|$)', nm))


def write_variant(pdf, ocg, on, out_path):
  root = dict(ocg.root)
  ocp = dict(ocg.r(root['OCProperties']))
  allr = [pdfmini.Ref(n) for n in ocg.names]
  ocp['OCGs'] = allr
  ocp['D'] = {'BaseState': pdfmini.Name('OFF'), 'ON': [pdfmini.Ref(n) for n in on],
              'OFF': [pdfmini.Ref(n) for n in ocg.names if n not in on],
              'Order': allr}
  root['OCProperties'] = ocp
  pdfmini.incremental_update(pdf, {ocg.root_num: root}, out_path)


def render_svg(pdf_path, svg_path, page=1):
  subprocess.run(['pdftocairo', '-svg', '-f', str(page), '-l', str(page), pdf_path, svg_path],
                 check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)


def sig(f):
  kind, coords, st = f
  c0 = coords[0]
  return (kind, st['c'], round(st['w'], 2), len(coords), sum(len(c) for c in coords),
          round(c0[0], 1), round(c0[1], 1), round(c0[-2], 1), round(c0[-1], 1))


def subtract(feats, base):
  cnt = collections.Counter(sig(f) for f in base)
  out = []
  for f in feats:
    s = sig(f)
    if cnt[s] > 0:
      cnt[s] -= 1
    else:
      out.append(f)
  return out


def _dritt_hue(c):
  """Olive, brown, ochre and yellow: the colours third-party projects are drawn in (projects: red)."""
  if not c or len(c) != 7 or c[0] != '#':
    return False
  h, l, s = colorsys.rgb_to_hls(*(int(c[i:i + 2], 16) / 255 for i in (1, 3, 5)))
  return 20 <= h * 360 <= 70 and s >= 0.2 and 0.15 <= l <= 0.85


def move_dritt_colour(res):
  """Moves content drawn in the colour of the third-party layer from 'other' and the project layers to it.

  Adjacent projects are often referenced drawings whose levels (e.g. 'XR$4$133-4 Projekt Markierung') read
  like project layers, or are not in any OCG at all.
  """
  if not res.get('dritt'):
    return
  cols = {f[2]['c'] for f in res['dritt'] if _dritt_hue(f[2]['c'])}
  if not cols:
    return
  for c in ('projekt', 'projekt_flaeche', 'other'):
    fl = res.get(c)
    if not fl:
      continue
    res['dritt'] += [f for f in fl if f[2]['c'] in cols]
    rest = [f for f in fl if f[2]['c'] not in cols]
    if rest:
      res[c] = rest
    else:
      del res[c]


def extract(pdf_path, page=1, tmpdir=None):
  """Returns ({category: [features]}, {category: [layer names]}, [all OCG names])."""
  pdf = pdfmini.PDF(pdf_path)
  if pdf.trailer.get('Encrypt'):
    # cannot rewrite the layer configuration; take the page as a whole
    with tempfile.TemporaryDirectory(dir=tmpdir) as td:
      svg = os.path.join(td, 'out.svg')
      render_svg(pdf_path, svg, page)
      feats = svgparse.parse(svg)
      for i, f in enumerate(feats):
        f[2]['z'] = i
      return {'plan': feats}, {}, []
  ocg = Ocg(pdf)
  all_names = list(ocg.names.values())
  with tempfile.TemporaryDirectory(dir=tmpdir) as td:
    svg = os.path.join(td, 'out.svg')
    if not ocg.names:
      render_svg(pdf_path, svg, page)
      feats = svgparse.parse(svg)
      for i, f in enumerate(feats):
        f[2]['z'] = i
      return {'plan': feats}, {}, all_names
    # Unclassified OCGs (structural groups such as reference files, 'Ebenen', and
    # unknown layers) stay on in every render: content may require several OCGs
    # at once (nesting or membership dictionaries). Their own content is the
    # baseline that is subtracted, and forms the 'other' category.
    cats = collections.defaultdict(set)
    unclassified = set()
    for n in ocg.names:
      c = ocg.category(n)
      if c:
        cats[c].add(n)
      else:
        unclassified.add(n)
    cache = {}

    def render(on):
      key = frozenset(on)
      if key not in cache:
        vp = os.path.join(td, 'v.pdf')
        write_variant(pdf, ocg, key, vp)
        render_svg(vp, svg, page)
        cache[key] = svgparse.parse(svg)
      return cache[key]

    res = {}
    layer_names = {}
    for c, members in cats.items():
      anc = set()
      for n in members:
        anc.update(ocg.ancestors(n))
      base_on = (anc | unclassified) - members
      feats = subtract(render(members | base_on), render(base_on))
      if feats:
        res[c] = feats
        layer_names[c] = sorted(ocg.names[n] for n in members)
    # content of unclassified layers and outside all OCGs (always visible)
    if set(cats) - {'titel'}:
      containers = {n for n in unclassified if is_container(ocg, n)}
      base = render(containers)
      if base:
        res['titel'] = res.get('titel', []) + base
        layer_names.setdefault('titel', [])
      leafs = unclassified - containers
      pb_ocgs = {n for n in leafs if norm(ocg.names[n]).strip() in COLOR_PROJ_BEST}
      gg_ocgs = {n for n in leafs if norm(ocg.names[n]).strip() == 'geometer global'}
      rem_leafs = leafs - pb_ocgs - gg_ocgs
      pb_feats = subtract(render(containers | pb_ocgs), base) if pb_ocgs else []
      for f in pb_feats:
        c = 'bestand' if _is_achromatic(f[2]['c']) else 'projekt'
        res.setdefault(c, []).append(f)
      if pb_ocgs:
        pb_names = sorted(ocg.names[n] for n in pb_ocgs)
        for c in ('bestand', 'projekt'):
          if c in res:
            layer_names[c] = sorted(set(layer_names.get(c, [])) | set(pb_names))
      gg_feats = subtract(render(containers | gg_ocgs), base) if gg_ocgs else []
      if gg_feats:
        has_brown = any(_dritt_hue(f[2]['c']) for f in gg_feats)
        for f in gg_feats:
          c = 'dritt' if (_dritt_hue(f[2]['c']) or (has_brown and f[2]['c'] == '#ffffff')) else 'titel'
          res.setdefault(c, []).append(f)
        gg_cat = 'dritt' if has_brown else 'titel'
        layer_names[gg_cat] = sorted(set(layer_names.get(gg_cat, [])) | {ocg.names[n] for n in gg_ocgs})
      if not rem_leafs:
        other = []
      elif not pb_ocgs and not gg_ocgs:
        other = subtract(render(unclassified), base)
      else:
        other = subtract(subtract(render(unclassified), base), pb_feats + gg_feats)
      if other:
        res['other'] = other
        layer_names['other'] = sorted(ocg.names[n] for n in rem_leafs)
    else:
      plan = render(unclassified)
      if plan:
        res['plan'] = plan
    move_dritt_colour(res)
    # paint order across categories, from the render with all layers on (e.g. area fills
    # lie below the linework of other layers); unmatched features follow their predecessor
    pos = collections.defaultdict(collections.deque)
    for i, f in enumerate(render(set(ocg.names))):
      pos[sig(f)].append(i)
    for feats in res.values():
      z = -1
      for f in feats:
        q = pos.get(sig(f))
        if q:
          z = q.popleft()
        f[2]['z'] = z
    return res, layer_names, all_names
