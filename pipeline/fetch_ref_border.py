"""Cadastral survey of the neighbouring municipalities along the city boundary.

Usage: python3 fetch_ref_border.py [DATA_DIR]

Plans at the city limits reach into Zollikon, Schlieren, ...; the city's survey (fetch_ref.sh)
stops at the boundary. This fetches the canton's survey (AV Kanton Zürich, WFS) within BAND m
outside the city, in 500 m tiles, as ref/border_<layer>.json (features of other municipalities).
"""
import json
import math
import os
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import numpy as np

DATA = os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else '~/zurich_plans_data')
WFS = 'https://maps.zh.ch/wfs/AVZHWFS'
LAYERS = ['bodenbedeckung_f', 'liegenschaften_f', 'einzelobjekte_f', 'einzelobjekte_l']
CITY = 261
BAND = 300
TILE = 500


def get(layer, box, start=0):
  q = {'SERVICE': 'WFS', 'VERSION': '2.0.0', 'REQUEST': 'GetFeature', 'TYPENAMES': 'ms:' + layer,
       'BBOX': '%d,%d,%d,%d,EPSG:2056' % box, 'OUTPUTFORMAT': 'geojson', 'COUNT': 5000, 'STARTINDEX': start}
  for attempt in range(4):
    try:
      with urllib.request.urlopen(WFS + '?' + urllib.parse.urlencode(q), timeout=300) as r:
        return json.load(r)['features']
    except Exception:  # pylint: disable=broad-except
      if attempt == 3:
        raise
  return []


def get_all(layer, box):
  out, start = [], 0
  while True:
    fs = get(layer, box, start)
    out += fs
    if len(fs) < 5000:
      return out
    start += len(fs)


def main():
  # city boundary
  city = [f for f in get_all('gemeinden_f', (2676000, 1241000, 2690000, 1255000)) if f['properties']['bfsnr'] == CITY]
  g = city[0]['geometry']
  polys = g['coordinates'] if g['type'] == 'MultiPolygon' else [g['coordinates']]
  rings = [np.array(r)[:, :2] for p in polys for r in p]
  segs = np.concatenate([np.hstack([r[:-1], r[1:]]) for r in rings])
  allp = np.concatenate(rings)
  x0, y0 = allp.min(0) - BAND
  x1, y1 = allp.max(0) + BAND
  tiles = []
  for tx in np.arange(math.floor(x0 / TILE) * TILE, x1, TILE):
    for ty in np.arange(math.floor(y0 / TILE) * TILE, y1, TILE):
      c = np.array([tx + TILE / 2, ty + TILE / 2])
      a, b = segs[:, :2], segs[:, 2:]
      ab = b - a
      t = np.clip(((c - a) * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-9), 0, 1)
      if np.hypot(*(a + ab * t[:, None] - c).T).min() <= BAND + TILE * 0.71:
        tiles.append((int(tx), int(ty), int(tx + TILE), int(ty + TILE)))
  print(len(tiles), 'tiles')
  for layer in LAYERS:
    with ThreadPoolExecutor(8) as ex:
      parts = list(ex.map(lambda box: get_all(layer, box), tiles))
    seen, feats = set(), []
    for fs in parts:
      for f in fs:
        pr = f['properties']
        if pr.get('bfsnr') == CITY or not f.get('geometry') or pr['geodb_oid'] in seen:
          continue
        seen.add(pr['geodb_oid'])
        feats.append(f)
    p = os.path.join(DATA, 'ref', 'border_%s.json' % layer)
    with open(p, 'w') as f:
      json.dump({'type': 'FeatureCollection', 'features': feats}, f)
    print(p, len(feats))
  cache = os.path.join(DATA, 'work', 'ref_cache.pkl')
  if os.path.exists(cache):
    os.remove(cache)


if __name__ == '__main__':
  main()
