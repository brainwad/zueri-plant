#!/usr/bin/env python3
"""Serves the web app: python3 serve.py [--port 8080] [--data ~/zurich_plans_data].

/            -> web/ (this directory's sibling)
/data/...    -> DATA/site/data/...; 'x.json' is answered with 'x.json.gz' (Content-Encoding: gzip)
"""
import argparse
import http.server
import os
import posixpath
import urllib.parse

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'web')


def make_handler(data_dir):
  class Handler(http.server.SimpleHTTPRequestHandler):

    def translate(self):
      path = posixpath.normpath(urllib.parse.unquote(urllib.parse.urlsplit(self.path).path))
      parts = [p for p in path.split('/') if p and p not in ('.', '..')]
      if parts[:1] == ['data']:
        return os.path.join(data_dir, *parts)
      return os.path.join(WEB, *parts) if parts else os.path.join(WEB, 'index.html')

    def do_GET(self):
      fs = self.translate()
      gz = None
      if not os.path.exists(fs) and os.path.exists(fs + '.gz'):
        gz = fs + '.gz'
      target = gz or fs
      if not os.path.isfile(target):
        self.send_error(404)
        return
      ctype = self.guess_type(fs)
      size = os.path.getsize(target)
      self.send_response(200)
      self.send_header('Content-Type', ctype)
      self.send_header('Content-Length', str(size))
      if gz:
        self.send_header('Content-Encoding', 'gzip')
      self.send_header('Cache-Control', 'no-cache')
      self.end_headers()
      with open(target, 'rb') as f:
        self.copyfile(f, self.wfile)

  return Handler


def main():
  ap = argparse.ArgumentParser()
  ap.add_argument('--port', type=int, default=8080)
  ap.add_argument('--data', default=os.path.expanduser('~/zurich_plans_data'))
  a = ap.parse_args()
  srv = http.server.ThreadingHTTPServer(('', a.port), make_handler(os.path.join(a.data, 'site')))
  print(f'serving on http://{os.uname().nodename}:{a.port}/')
  srv.serve_forever()


if __name__ == '__main__':
  main()
