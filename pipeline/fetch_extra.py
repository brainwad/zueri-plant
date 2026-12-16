"""Plans of the IG Quartierparkplätze archive that the official list no longer has.

Usage: python3 fetch_extra.py [DATA_DIR]

The archive (quartierparkplaetze.ch/archiv) mirrors the city's Planauflagen back to
2020. Entries that match an official Planauflage (same start date, similar title)
are skipped. The others are stored like official ones, under ids 'X<n>':
  raw/detail/X<n>.json   same shape as the official detail files, plus 'source'
  raw/pdf/X<n>/<file>    plan PDFs (and reports of Planauflagen without plans)
The unofficial site is never linked: an entry gets an 'url' only if the Wayback
Machine has the city's own page for it (old TAZ app ids found in archived lists).
"""
import datetime
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

DATA = os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else '~/zurich_plans_data')
SITE = 'https://www.quartierparkplaetze.ch'
UA = {'User-Agent': 'Mozilla/5.0 (zurich-public-plans-map)'}
WB = 'http://web.archive.org'
ART = {'dreizehn': ('p13', 'Planauflage gemäss §13 StrG'),
       'sechzehn': ('p1617', 'Planauflage gemäss §§16 und 17 StrG')}


def get(url, retries=4, timeout=120):
  for i in range(retries):
    try:
      with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()
    except Exception as e:  # pylint: disable=broad-except
      if i == retries - 1:
        raise
      print('retry', url, e)
      time.sleep(5 + 10 * i)


def save(path, data):
  os.makedirs(os.path.dirname(path), exist_ok=True)
  tmp = path + '.tmp'
  with open(tmp, 'wb') as f:
    f.write(data)
  os.replace(tmp, path)


def text(s):
  return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', s))).strip()


def parse_archive(page):
  """[{section, title, subtitle, from, to, docs: [(name, url)]}] of the §13 and §16 tabs."""
  bounds = sorted((m.start(), m.group(1)) for m in re.finditer(r'id=["\'](dreizehn|sechzehn|verkehrsvorschriften)["\']', page))
  starts = [m.start() for m in re.finditer(r'class="trending-place-item"', page)] + [len(page)]
  out = []
  for a, b in zip(starts, starts[1:]):
    sec = None
    for pos, name in bounds:
      if pos < a:
        sec = name
    if sec not in ART:
      continue
    block = page[a:b]
    title = text((re.search(r'<h4>(.*?)</h4>', block, re.S) or [None, ''])[1])
    sub = [text(x) for x in re.findall(r'<p><strong>(.*?)</strong></p>', block, re.S)]
    m = re.search(r'von (\d\d)\.(\d\d)\.(\d{4}) bis (\d\d)\.(\d\d)\.(\d{4})', block)
    if not m:
      continue
    docs = [(html.unescape(t), html.unescape(u)) for u, t in
            re.findall(r'href="(/getattachment/Planauflagen/[^"]+)"[^>]*title="([^"]+)"', block)]
    out.append({'section': sec, 'title': title, 'subtitle': next((x for x in sub if x and x != 'Pläne'), ''),
                'from': f'{m.group(3)}-{m.group(2)}-{m.group(1)}', 'to': f'{m.group(6)}-{m.group(5)}-{m.group(4)}',
                'docs': docs})
  return out


def words(s):
  s = s.lower()
  for a, b in (('ä', 'ae'), ('ö', 'oe'), ('ü', 'ue'), ('é', 'e')):
    s = s.replace(a, b)
  return set(re.findall(r'[a-z0-9]{3,}', s))


def official():
  """[(start date, id, name)] of the official Planauflagen already downloaded."""
  out = []
  for f in os.listdir(os.path.join(DATA, 'raw', 'detail')):
    if f.startswith('X'):
      continue
    with open(os.path.join(DATA, 'raw', 'detail', f)) as fh:
      p = json.load(fh)['planauflage']
    out.append((datetime.datetime.strptime(p['auflage_von'], '%d.%m.%Y').date(), p['id'], p['name']))
  return out


def similar(a, b, share):
  wa, wb = words(a), words(b)
  return bool(wa and wb) and len(wa & wb) >= share * min(len(wa), len(wb))


def wayback_ids():
  """{(start date, title words): (id, wayback url of the city's page)} from archived lists of the old TAZ app."""
  cdx = get(f'{WB}/cdx/search/cdx?url=taz.stadt-zuerich.ch/planauflage/planauflage&matchType=prefix&output=json'
            '&fl=timestamp,original&filter=statuscode:200&filter=mimetype:text/html', timeout=180)
  rows = json.loads(cdx)[1:]
  found = {}
  for ts, url in rows:
    if 'info.aspx' in url:
      continue
    try:
      page = get(f'{WB}/web/{ts}id_/{url}').decode('utf-8', 'replace')
    except Exception:  # pylint: disable=broad-except
      continue
    for m in re.finditer(r'<span class="title">(.*?)</span>\s*<a href="[^"]*planauflage_info\.html\?id=(\d+)"[^>]*>(.*?)</a>',
                         page, re.S):
      title, pid, dur = text(m.group(1)), m.group(2), text(m.group(3))
      dm = re.search(r'(\d{1,2})\. (\w+) (\d{4}) bis', dur)
      if dm:
        found.setdefault(pid, (title, dm.group(0)))
  # which of those city pages the Wayback Machine has
  cdx = get(f'{WB}/cdx/search/cdx?url=www.stadt-zuerich.ch/ted/de/index/taz/planauflagen/planauflage_info.html'
            '&matchType=prefix&output=json&fl=timestamp,original&filter=statuscode:200&collapse=urlkey', timeout=180)
  pages = {}
  for ts, url in json.loads(cdx)[1:]:
    m = re.search(r'[?&]id=(\d+)', url)
    if m:
      pages.setdefault(m.group(1), f'{WB}/web/{ts}/{url}')
  return found, pages


MONTHS = {m: i + 1 for i, m in enumerate(['Januar', 'Februar', 'März', 'April', 'Mai', 'Juni', 'Juli', 'August',
                                          'September', 'Oktober', 'November', 'Dezember'])}


def main():
  raw = os.path.join(DATA, 'raw')
  page = get(SITE + '/archiv').decode('utf-8', 'replace')
  entries = parse_archive(page)
  print(len(entries), 'archive entries (§13, §16)')
  off = official()
  extra = []
  for e in entries:
    if re.match(r'Permanente Verkehrsvorschrift', e['title']):
      continue  # traffic orders, not Planauflagen
    d = datetime.date.fromisoformat(e['from'])
    t = e['title'] + ' ' + e['subtitle']
    # the archive's dates sometimes differ from the official ones by a few weeks
    if any((od == d and similar(t, n, 0.5)) or (abs((od - d).days) <= 60 and similar(t, n, 0.75)) for od, _, n in off):
      continue
    extra.append(e)
  print(len(extra), 'not in the official list')
  for f in os.listdir(os.path.join(raw, 'detail')):
    if f.startswith('X'):
      os.remove(os.path.join(raw, 'detail', f))
  try:
    found, pages = wayback_ids()
  except Exception as e:  # pylint: disable=broad-except
    print('wayback unavailable:', e)
    found, pages = {}, {}
  print(len(found), 'old TAZ ids in archived lists,', len(pages), 'archived city pages')
  wb_by_date = {}
  for pid, (title, dur) in found.items():
    dm = re.match(r'(\d{1,2})\. (\w+) (\d{4})', dur)
    if dm and dm.group(2) in MONTHS:
      d = datetime.date(int(dm.group(3)), MONTHS[dm.group(2)], int(dm.group(1))).isoformat()
      wb_by_date.setdefault(d, []).append((pid, title))
  jobs = []
  off_ids = {pid for _, pid, _ in off}

  def doc_id(name):
    # the archive keeps the city's file names: '<old TAZ id>_<nnn>_<Type>_<name>.pdf'
    m = re.match(r'(\d{4,5})_\d{3}_', name)
    return m.group(1) if m else None
  for k, e in enumerate(sorted(extra, key=lambda e: (e['from'], e['title']))):
    # documents of an official Planauflage we already have (the archive sometimes files them twice)
    e['docs'] = [(n, u) for n, u in e['docs'] if doc_id(n) not in off_ids]
    if not e['docs']:
      continue
    ids = [doc_id(n) for n, _ in e['docs'] if doc_id(n)]
    old = (max(set(ids), key=ids.count) if ids else
           next((pid for pid, t in wb_by_date.get(e['from'], []) if similar(e['title'] + ' ' + e['subtitle'], t, 0.5)), None))
    xid = 'X' + (old or f'{e["from"].replace("-", "")}{k:03d}')
    while os.path.exists(os.path.join(raw, 'detail', xid + '.json')):
      xid += 'b'
    code, label = ART[e['section']]

    def art_of(name):
      # the city's file names carry the document type: '<id>_<nnn>_<Plan|Bericht|Inserat|Kontakt|...>_<name>'
      tm = re.match(r'\d{4,5}_\d{3}_([A-Za-zäöü]+)_', name)
      if tm:
        return {'Plan': 'Pläne', 'Bericht': 'Bericht', 'Inserat': 'Inserat', 'Kontakt': 'Kontakt'}.get(tm.group(1), tm.group(1))
      return 'Bericht' if re.search(r'bericht', name, re.I) else 'Inserat' if re.search(r'inserat', name, re.I) else 'Pläne'
    has_plans = any(art_of(n) == 'Pläne' for n, _ in e['docs'])
    docs = []
    for i, (name, url) in enumerate(e['docs']):
      art = art_of(name)
      docs.append({'id': f'{xid}-{i}', 'name': name, 'art': art, 'type': 'PDF'})
      if art in ('Pläne', 'Kontakt') or (art == 'Bericht' and not has_plans):
        jobs.append((SITE + urllib.parse.quote(url, safe='/:()%'), os.path.join(raw, 'pdf', xid, name)))
    d = datetime.date.fromisoformat(e['from'])
    detail = {'planauflage': {'id': xid, 'name': e['title'] + (', ' + e['subtitle'] if e['subtitle'] and e['subtitle'] not in e['title'] else ''),
                              'auflage_von': d.strftime('%d.%m.%Y'),
                              'auflage_bis': datetime.date.fromisoformat(e['to']).strftime('%d.%m.%Y'),
                              'art': label, 'artTechnical': code, 'kreis': ''},
              'dokuments': docs, 'source': 'extra', 'official_url': pages.get(old) if old else None}
    save(os.path.join(raw, 'detail', xid + '.json'), json.dumps(detail, ensure_ascii=False).encode())
  print(len(jobs), 'documents')

  def dl(job):
    url, path = job
    if os.path.exists(path):
      return
    try:
      save(path, get(url))
    except Exception as e:  # pylint: disable=broad-except
      print('FAILED', url, e)

  with ThreadPoolExecutor(6) as ex:
    list(ex.map(dl, jobs))
  print('done')


if __name__ == '__main__':
  main()
