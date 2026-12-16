"""Downloads Planauflage metadata, documents and reference geodata.

Usage: python3 fetch.py [DATA_DIR]

Writes into DATA_DIR (default ~/zurich_plans_data):
  raw/list_aktiv.json, raw/list_archiv.json   list endpoints of the TAZ app
  raw/detail/{id}.json                         planauflage + dokuments
  raw/pdf/{id}/{file}                          plan PDFs and contact sheets
  raw/perimeter.json                           WFS perimeters of current plans
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = 'https://taz.stadt-zuerich.ch/baustellenliste-planauflage'
WFS_PERIM = ('https://www.ogd.stadt-zuerich.ch/wfs/geoportal/'
             'Oeffentliche_Planauflagen_von_Strassenbauprojekten_gemaess___13_StrG_und___16_und___17_StrG')
UA = {'User-Agent': 'zurich-public-plans-map/0.1'}

DATA = os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else '~/zurich_plans_data')


def get(url, retries=3):
  for i in range(retries):
    try:
      with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120) as r:
        return r.read()
    except Exception as e:  # pylint: disable=broad-except
      if i == retries - 1:
        raise
      print('retry', url, e)
      time.sleep(2 + 3 * i)


def save(path, data):
  os.makedirs(os.path.dirname(path), exist_ok=True)
  tmp = path + '.tmp'
  with open(tmp, 'wb') as f:
    f.write(data)
  os.replace(tmp, path)


def wanted(doc):
  """Plans, traffic-order documents (with maps) and the documents that name the project leader."""
  return (doc['art'] in ('Pläne', 'Kontakt', 'Verkehrsvorschriften') or
          doc['name'].lower().startswith('ansprech'))


def main():
  raw = os.path.join(DATA, 'raw')
  lists = {}
  for key, q in (('aktiv', 'filter_istAktiv_true'), ('archiv', 'filter_art_archiv')):
    data = get(f'{BASE}/data/planauflages_{q}.json')
    save(os.path.join(raw, f'list_{key}.json'), data)
    lists[key] = json.loads(data)['planauflages']
  ids = sorted({p['id'] for v in lists.values() for p in v
                if p.get('artTechnical') not in ('p90wsg', 'p30wsg') and
                not re.search(r'Grundwasser|Wassergesetz', p.get('name', ''), re.I)}, key=int)
  print(len(ids), 'planauflagen')

  def detail(pid):
    path = os.path.join(raw, 'detail', f'{pid}.json')
    if not os.path.exists(path):
      save(path, get(f'{BASE}/data/planauflages/{pid}.json'))
    with open(path) as f:
      return json.load(f)

  with ThreadPoolExecutor(8) as ex:
    details = list(ex.map(detail, ids))

  jobs = []
  for d in details:
    pid = d['planauflage']['id']
    has_plans = any(doc['art'] == 'Pläne' for doc in d.get('dokuments', []))
    for doc in d.get('dokuments', []):
      # without plans, the report's title page is the only source of the project number
      if doc.get('type') != 'PDF' or not (wanted(doc) or (doc['art'] == 'Bericht' and not has_plans)):
        continue
      path = os.path.join(raw, 'pdf', pid, doc['name'])
      if os.path.exists(path) and os.path.getsize(path) == doc.get('size', -1):
        continue
      url = f'{BASE}/files/planauflagen/{pid}/{urllib.parse.quote(doc["name"])}'
      jobs.append((url, path))
  print(len(jobs), 'documents to download')

  def dl(job):
    url, path = job
    try:
      save(path, get(url))
    except Exception as e:  # pylint: disable=broad-except
      print('FAILED', url, e)

  with ThreadPoolExecutor(8) as ex:
    list(ex.map(dl, jobs))

  q = urllib.parse.urlencode({
      'SERVICE': 'WFS', 'REQUEST': 'GetFeature', 'VERSION': '1.1.0',
      'TYPENAME': 'view_planauflagen_aktuell', 'OUTPUTFORMAT': 'application/json',
      'SRSNAME': 'EPSG:2056'})
  save(os.path.join(raw, 'perimeter.json'), get(f'{WFS_PERIM}?{q}'))
  print('done')


if __name__ == '__main__':
  main()
