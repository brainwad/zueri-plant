"""Reference geodata of the cadastral survey (Amtliche Vermessung Stadt Zürich), cached as numpy."""
import json
import os
import pickle
import re

import numpy as np

_CACHE = {}
# land-cover types whose outlines are kerbs, islands and road edges
STREET_ART = re.compile(r'befestigt\.(Trottoir|Strasse_Weg|Verkehrsinsel|Bahn|uebrige_befestigte\.Parkplatz)|'
                        r'humusiert\.uebrige_humusierte\.Verkehrsteilerflaeche')


def norm_name(s):
  s = s.lower().replace('ß', 'ss')
  for a, b in (('ä', 'ae'), ('ö', 'oe'), ('ü', 'ue'), ('é', 'e'), ('è', 'e')):
    s = s.replace(a, b)
  return re.sub(r'[^a-z0-9]+', '', s)


def load(data_dir):
  if data_dir in _CACHE:
    return _CACHE[data_dir]
  ref = os.path.join(data_dir, 'ref')
  cache = os.path.join(data_dir, 'work', 'ref_cache.pkl')
  if os.path.exists(cache):
    with open(cache, 'rb') as f:
      r = pickle.load(f)
    if 'numbered' in r and 'border' in r:
      _CACHE[data_dir] = r
      return r
  with open(os.path.join(ref, 'boflaeche.json')) as f:
    bo = json.load(f)
  rings = []
  isbld = []
  isstreet = []
  src = []
  # parcel and building numbers ('AA3387', 'AA00833') -> bounding boxes of their parts
  numbered = {}

  def add_number(nr, ft):
    if nr and re.fullmatch(r'[A-Z]{2}\d{3,5}', nr) and ft.get('bbox'):
      numbered.setdefault(nr, []).append(tuple(ft['bbox'][:4]))
  for ft in bo['features']:
    g = ft['geometry']
    if not g:
      continue
    add_number(ft['properties'].get('gebaeudenummer'), ft)
    polys = g['coordinates'] if g['type'] == 'MultiPolygon' else [g['coordinates']]
    art = str(ft['properties'].get('art_txt', ''))
    b = art.startswith('Gebaeude')
    s = bool(STREET_ART.match(art))
    for poly in polys:
      for ring in poly:
        rings.append(np.asarray(ring, dtype=np.float64)[:, :2])
        isbld.append(b)
        isstreet.append(s)
        src.append(0)
  del bo
  # parcels and single objects (walls, stairs, ...): drawn on the plans' base layer as well
  for code, name in ((1, 'liegenschaft.json'), (2, 'ei_flaeche.json'), (3, 'ei_linie.json')):
    p = os.path.join(ref, name)
    if not os.path.exists(p):
      continue
    with open(p) as f:
      fc = json.load(f)
    for ft in fc['features']:
      g = ft['geometry']
      if not g:
        continue
      if code == 1:
        add_number(ft['properties'].get('nummer'), ft)
      if g['type'] in ('Polygon', 'MultiPolygon'):
        polys = g['coordinates'] if g['type'] == 'MultiPolygon' else [g['coordinates']]
        parts = [ring for poly in polys for ring in poly]
      elif g['type'] in ('LineString', 'MultiLineString'):
        parts = g['coordinates'] if g['type'] == 'MultiLineString' else [g['coordinates']]
      else:
        continue
      for ring in parts:
        if len(ring) >= 2:
          rings.append(np.asarray(ring, dtype=np.float64)[:, :2])
          isbld.append(False)
          isstreet.append(False)
          src.append(code)
    del fc
  # the canton's survey of the neighbouring municipalities along the city boundary (fetch_ref_border.py)
  for code, name in ((0, 'border_bodenbedeckung_f.json'), (1, 'border_liegenschaften_f.json'),
                     (2, 'border_einzelobjekte_f.json'), (3, 'border_einzelobjekte_l.json')):
    p = os.path.join(ref, name)
    if not os.path.exists(p):
      continue
    with open(p) as f:
      fc = json.load(f)
    for ft in fc['features']:
      g = ft['geometry']
      art = str(ft['properties'].get('art', ''))
      if g['type'] in ('Polygon', 'MultiPolygon'):
        polys = g['coordinates'] if g['type'] == 'MultiPolygon' else [g['coordinates']]
        parts = [ring for poly in polys for ring in poly]
      elif g['type'] in ('LineString', 'MultiLineString'):
        parts = g['coordinates'] if g['type'] == 'MultiLineString' else [g['coordinates']]
      else:
        continue
      for ring in parts:
        if len(ring) >= 2:
          rings.append(np.asarray(ring, dtype=np.float64)[:, :2])
          isbld.append(code == 0 and art == 'Gebäude')
          isstreet.append(code == 0 and art in ('Strasse, Weg', 'Trottoir', 'Verkehrsinsel', 'Bahngebiet'))
          src.append(code)
    del fc
  offs = np.cumsum([0] + [len(r) for r in rings])
  pts = np.concatenate(rings)
  bb = np.array([[r[:, 0].min(), r[:, 1].min(), r[:, 0].max(), r[:, 1].max()] for r in rings])
  # streets: lokalisationnummer -> name, then axis geometries
  with open(os.path.join(ref, 'lokname.json')) as f:
    names = {ft['properties']['lokalisationnummer']: ft['properties']['text']
             for ft in json.load(f)['features']}
  streets = {}
  with open(os.path.join(ref, 'strassenstueck.json')) as f:
    for ft in json.load(f)['features']:
      nm = names.get(ft['properties'].get('lokalisationnummer'))
      g = ft['geometry']
      if not nm or not g:
        continue
      lines = g['coordinates'] if g['type'] == 'MultiLineString' else [g['coordinates']]
      for ln in lines:
        streets.setdefault(nm, []).append(np.asarray(ln, dtype=np.float64)[:, :2])
  with open(os.path.join(ref, 'strnamen_t.json')) as f:
    for ft in json.load(f)['features']:
      nm = ft['properties'].get('text')
      g = ft['geometry']
      if nm and g and nm not in streets:
        streets.setdefault(nm, []).append(np.asarray([g['coordinates'][:2]], dtype=np.float64))
  addresses = {}
  with open(os.path.join(ref, 'adressen.json')) as f:
    for ft in json.load(f)['features']:
      pr, g = ft['properties'], ft['geometry']
      if g and pr.get('lokalisationsname') and pr.get('hausnummer'):
        addresses[norm_name(pr['lokalisationsname']) + ' ' + pr['hausnummer'].lower()] = tuple(g['coordinates'][:2])
  r = {'addresses': addresses, 'pts': pts, 'offs': offs, 'bb': bb, 'isbld': np.array(isbld), 'src': np.array(src), 'streets': streets,
       'street_norm': {norm_name(k): k for k in streets}, 'isstreet': np.array(isstreet), 'numbered': numbered, 'border': True}
  os.makedirs(os.path.dirname(cache), exist_ok=True)
  with open(cache, 'wb') as f:
    pickle.dump(r, f, protocol=pickle.HIGHEST_PROTOCOL)
  _CACHE[data_dir] = r
  return r


def rings_in(r, box, srcs=None):
  """Rings/lines intersecting box; srcs: 0 land cover, 1 parcels, 2 object areas, 3 object lines."""
  x0, y0, x1, y1 = box
  bb = r['bb']
  sel = (bb[:, 2] >= x0) & (bb[:, 0] <= x1) & (bb[:, 3] >= y0) & (bb[:, 1] <= y1)
  if srcs is not None:
    sel &= np.isin(r['src'], srcs)
  idx = np.nonzero(sel)[0]
  offs = r['offs']
  return [r['pts'][offs[i]:offs[i + 1]] for i in idx]


def street_only(r):
  """The reference reduced to the outlines of roads, pavements and islands (no buildings, parcels, trees)."""
  if 'street_view' not in r:
    idx = np.nonzero(r['isstreet'])[0]
    offs = r['offs']
    rings = [r['pts'][offs[i]:offs[i + 1]] for i in idx]
    r['street_view'] = dict(r, pts=np.concatenate(rings), offs=np.cumsum([0] + [len(x) for x in rings]),
                            bb=r['bb'][idx], src=r['src'][idx], isbld=r['isbld'][idx], isstreet=r['isstreet'][idx])
  return r['street_view']


SUFFIX = ('strasse', 'gasse', 'weg', 'platz', 'quai', 'bruecke', 'steig', 'allee', 'rain',
          'halde', 'hof', 'promenade', 'ring', 'graben', 'berg', 'matt', 'acker')


def find_streets(r, texts):
  """Official street names mentioned in free texts (handles 'Schaffhauser- und Friesstrasse')."""
  found = set()
  sn = r['street_norm']
  for t in texts:
    if not t:
      continue
    words = re.findall(r'[A-Za-zÄÖÜäöüéèß\.\-]+', t)
    # expand 'Schaffhauser-' style abbreviations with the suffix of the next full street word
    full = []
    for i, w in enumerate(words):
      if w.endswith('-') and len(w) > 3:
        for w2 in words[i + 1:i + 6]:
          m = re.search(r'(strasse|gasse|weg|platz|quai|brücke|steig)$', w2)
          if m:
            full.append(w[:-1] + m.group(1))
            break
      full.append(w.strip('-.'))
    # single words and pairs of words (e.g. 'Am Giessen', 'In der Ey')
    cands = set(full)
    for i in range(len(full) - 1):
      cands.add(full[i] + ' ' + full[i + 1])
    for i in range(len(full) - 2):
      cands.add(full[i] + ' ' + full[i + 1] + ' ' + full[i + 2])
    for c in cands:
      k = norm_name(c)
      if len(k) >= 5 and k in sn:
        found.add(sn[k])
  return sorted(found)


def find_addresses(r, texts):
  """Coordinates of '<street> <number>' mentions (e.g. 'Trittligasse_31', 'Bergstrasse 137')."""
  out = []
  sn = r['street_norm']
  for t in texts:
    for m in re.finditer(r"([A-Za-zÄÖÜäöüéèß.\-]+(?:[ _][A-Za-zÄÖÜäöüéèß.\-]+)?)[ _]+(\d{1,3}[a-z]?)(?![\d'’])", t or ''):
      words = re.split(r'[ _]', m.group(1))
      for k in range(len(words)):
        name = norm_name(' '.join(words[k:]))
        if name in sn:
          xy = r['addresses'].get(name + ' ' + m.group(2).lower())
          if xy:
            out.append(xy)
          break
  return out
