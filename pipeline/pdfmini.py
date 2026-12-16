"""Minimal PDF reader/writer (pure Python): xref streams, object streams, Flate + PNG predictors,
object parsing/serialising and incremental updates.  Enough for editing one CAD plan."""
import re
import zlib


class Name(str):
    pass


class Ref(tuple):
    def __new__(cls, n, g=0):
        return tuple.__new__(cls, (n, g))

    @property
    def num(self):
        return self[0]


class PStr(bytes):
    pass


class Stream:
    def __init__(self, d, raw):
        self.d, self.raw = d, raw


WS = b' \t\r\n\x0c\x00'
DELIM = b'()<>[]{}/%'


class Lexer:
    def __init__(self, data, pos=0):
        self.d, self.p = data, pos

    def skip(self):
        d, n = self.d, len(self.d)
        while self.p < n:
            c = d[self.p]
            if c in WS:
                self.p += 1
            elif c == 0x25:  # %
                while self.p < n and d[self.p] not in b'\r\n':
                    self.p += 1
            else:
                break

    def token(self):
        self.skip()
        d, p = self.d, self.p
        if p >= len(d):
            return None
        c = d[p:p + 1]
        if c == b'/':
            q = p + 1
            while q < len(d) and d[q] not in WS and d[q] not in DELIM:
                q += 1
            self.p = q
            raw = d[p + 1:q]
            nm = re.sub(rb'#([0-9a-fA-F]{2})', lambda m: bytes([int(m.group(1), 16)]), raw)
            return Name(nm.decode('latin-1'))
        if c == b'(':
            return self._lit()
        if c == b'<':
            if d[p + 1:p + 2] == b'<':
                self.p = p + 2
                return '<<'
            q = d.index(b'>', p)
            hx = re.sub(rb'\s', b'', d[p + 1:q])
            if len(hx) % 2:
                hx += b'0'
            self.p = q + 1
            return PStr(bytes.fromhex(hx.decode()))
        if c == b'>':
            if d[p + 1:p + 2] == b'>':
                self.p = p + 2
                return '>>'
        if c in (b'[', b']', b'{', b'}'):
            self.p = p + 1
            return c.decode()
        q = p
        while q < len(d) and d[q] not in WS and d[q] not in DELIM:
            q += 1
        if q == p:
            q = p + 1
        self.p = q
        w = d[p:q]
        try:
            if re.fullmatch(rb'[+-]?\d+', w):
                return int(w)
            if re.fullmatch(rb'[+-]?(\d+\.\d*|\.\d+|\d+\.)', w):
                return float(w)
        except ValueError:
            pass
        return ('kw', w.decode('latin-1'))

    def _lit(self):
        d, p = self.d, self.p + 1
        out = bytearray()
        depth = 1
        while True:
            c = d[p]
            if c == 0x5c:  # backslash
                e = d[p + 1]
                p += 2
                m = {0x6e: 10, 0x72: 13, 0x74: 9, 0x62: 8, 0x66: 12, 0x28: 40, 0x29: 41, 0x5c: 92}
                if e in m:
                    out.append(m[e])
                elif 0x30 <= e <= 0x37:
                    o = bytes([e])
                    while len(o) < 3 and 0x30 <= d[p] <= 0x37:
                        o += bytes([d[p]]); p += 1
                    out.append(int(o, 8) & 255)
                elif e == 0x0d:
                    if d[p] == 0x0a:
                        p += 1
                elif e == 0x0a:
                    pass
                else:
                    out.append(e)
                continue
            if c == 0x28:
                depth += 1
            elif c == 0x29:
                depth -= 1
                if depth == 0:
                    self.p = p + 1
                    return PStr(bytes(out))
            out.append(c)
            p += 1

    def obj(self, tok=None):
        t = self.token() if tok is None else tok
        if t == '<<':
            dct = {}
            while True:
                k = self.token()
                if k == '>>':
                    break
                dct[k] = self.obj()
            return dct
        if t == '[':
            arr = []
            while True:
                k = self.token()
                if k == ']':
                    break
                arr.append(self.obj(k))
            return arr
        if isinstance(t, int):
            save = self.p
            t2 = self.token()
            if isinstance(t2, int):
                t3 = self.token()
                if t3 == ('kw', 'R'):
                    return Ref(t, t2)
            self.p = save
            return t
        if isinstance(t, tuple) and t[0] == 'kw':
            if t[1] == 'true':
                return True
            if t[1] == 'false':
                return False
            if t[1] == 'null':
                return None
        return t


def png_unpredict(data, columns, colors=1, bpc=8):
    bpp = max(1, colors * bpc // 8)
    row = columns * colors * bpc // 8
    out = bytearray()
    prev = bytearray(row)
    i = 0
    while i < len(data):
        ft = data[i]
        cur = bytearray(data[i + 1:i + 1 + row])
        i += 1 + row
        for j in range(len(cur)):
            a = cur[j - bpp] if j >= bpp else 0
            b = prev[j]
            c = prev[j - bpp] if j >= bpp else 0
            if ft == 1:
                cur[j] = (cur[j] + a) & 255
            elif ft == 2:
                cur[j] = (cur[j] + b) & 255
            elif ft == 3:
                cur[j] = (cur[j] + (a + b) // 2) & 255
            elif ft == 4:
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                cur[j] = (cur[j] + pr) & 255
        out += cur
        prev = cur
    return bytes(out)


class PDF:
    def __init__(self, path):
        self.path = path
        self.data = open(path, 'rb').read()
        self.xref = {}
        self.cache = {}
        sx = self.data.rindex(b'startxref')
        off = int(self.data[sx + 9:].split()[0])
        self.trailer = None
        while off is not None:
            tr = self._read_xref(off)
            if self.trailer is None:
                self.trailer = tr
            off = tr.get('Prev')

    def _read_xref(self, off):
        d = self.data
        if d[off:off + 4] == b'xref':
            lx = Lexer(d, off + 4)
            while True:
                t = lx.token()
                if t == ('kw', 'trailer'):
                    tr = lx.obj()
                    if 'XRefStm' in tr:
                        self._read_xref(tr['XRefStm'])
                    return tr
                start, cnt = t, lx.token()
                for k in range(cnt):
                    o, g, ty = lx.token(), lx.token(), lx.token()
                    n = start + k
                    if n not in self.xref and ty == ('kw', 'n'):
                        self.xref[n] = (1, o, g)
        num, gen, st = self._parse_indirect(off)
        dct = st.d
        raw = self.decode(st)
        W = dct['W']
        idx = dct.get('Index', [0, dct['Size']])
        rec = sum(W)
        p = 0
        for a in range(0, len(idx), 2):
            for n in range(idx[a], idx[a] + idx[a + 1]):
                f = []
                for w in W:
                    f.append(int.from_bytes(raw[p:p + w], 'big') if w else None)
                    p += w
                ty = f[0] if W[0] else 1
                if n not in self.xref:
                    if ty == 1:
                        self.xref[n] = (1, f[1], f[2] or 0)
                    elif ty == 2:
                        self.xref[n] = (2, f[1], f[2])
        return dct

    def _parse_indirect(self, off):
        lx = Lexer(self.data, off)
        num, gen, kw = lx.token(), lx.token(), lx.token()
        assert kw == ('kw', 'obj'), (off, num, gen, kw)
        o = lx.obj()
        save = lx.p
        t = lx.token()
        if t == ('kw', 'stream'):
            p = lx.p
            if self.data[p:p + 2] == b'\r\n':
                p += 2
            elif self.data[p:p + 1] in (b'\n', b'\r'):
                p += 1
            ln = o['Length']
            if isinstance(ln, Ref):
                ln = self.get(ln.num)
            return num, gen, Stream(o, self.data[p:p + ln])
        lx.p = save
        return num, gen, o

    def get(self, n):
        if isinstance(n, Ref):
            n = n.num
        if n in self.cache:
            return self.cache[n]
        e = self.xref.get(n)
        if e is None:
            return None
        if e[0] == 1:
            o = self._parse_indirect(e[1])[2]
        else:
            st = self.get(e[1])
            if not hasattr(st, '_objs'):
                raw = self.decode(st)
                N, first = st.d['N'], st.d['First']
                lx = Lexer(raw, 0)
                pairs = [(lx.token(), lx.token()) for _ in range(N)]
                st._objs = {on: first + oo for on, oo in pairs}
                st._raw = raw
            o = Lexer(st._raw, st._objs[n]).obj()
        self.cache[n] = o
        return o

    def r(self, x):
        return self.get(x) if isinstance(x, Ref) else x

    def decode(self, st):
        data = st.raw
        flt = self.r(st.d.get('Filter'))
        parms = self.r(st.d.get('DecodeParms'))
        if flt is None:
            return data
        if not isinstance(flt, list):
            flt, parms = [flt], [parms]
        elif not isinstance(parms, list):
            parms = [parms] * len(flt)
        for f, pm in zip(flt, parms):
            pm = self.r(pm) or {}
            if f == 'FlateDecode':
                data = zlib.decompress(data)
                if pm.get('Predictor', 1) >= 10:
                    data = png_unpredict(data, pm.get('Columns', 1), pm.get('Colors', 1), pm.get('BitsPerComponent', 8))
            else:
                raise NotImplementedError(f)
        return data


def ser(o):
    if isinstance(o, Name):
        return b'/' + re.sub(rb'[^!-~]|[#()<>\[\]{}/%]', lambda m: b'#%02X' % m.group(0)[0], o.encode('latin-1'))
    if isinstance(o, Ref):
        return b'%d %d R' % o
    if isinstance(o, PStr):
        return b'(' + o.replace(b'\\', b'\\\\').replace(b'(', b'\\(').replace(b')', b'\\)').replace(b'\r', b'\\r') + b')'
    if isinstance(o, bool):
        return b'true' if o else b'false'
    if o is None:
        return b'null'
    if isinstance(o, int):
        return b'%d' % o
    if isinstance(o, float):
        s = ('%.6f' % o).rstrip('0').rstrip('.')
        return (s if s not in ('', '-0') else '0').encode()
    if isinstance(o, dict):
        return b'<<' + b''.join(ser(Name(k)) + b' ' + ser(v) + b'\n' for k, v in o.items()) + b'>>'
    if isinstance(o, list):
        return b'[' + b' '.join(ser(v) for v in o) + b']'
    if isinstance(o, tuple) and o[0] == 'kw':
        return o[1].encode()
    if isinstance(o, str):
        return ser(PStr(o.encode('latin-1')))
    raise TypeError(type(o))


class Raw(bytes):
    """Already-serialised object body, written verbatim."""
    pass


def incremental_update(pdf, objs, out_path, trailer_extra=None):
    """objs: {objnum: python object, Raw or Stream}.  Appends them plus an xref stream to the original file."""
    data = pdf.data
    out = bytearray(data)
    if not out.endswith(b'\n'):
        out += b'\n'
    offs = {}
    for n in sorted(objs):
        o = objs[n]
        offs[n] = len(out)
        if isinstance(o, Stream):
            d = dict(o.d)
            d['Length'] = len(o.raw)
            out += b'%d 0 obj\n' % n + ser(d) + b'\nstream\n' + o.raw + b'\nendstream\nendobj\n'
        elif isinstance(o, Raw):
            out += b'%d 0 obj\n' % n + bytes(o) + b'\nendobj\n'
        else:
            out += b'%d 0 obj\n' % n + ser(o) + b'\nendobj\n'
    size = max(pdf.trailer['Size'], max(objs) + 1) + 1
    xn = size - 1
    offs[xn] = len(out)
    nums = sorted(offs)
    idx, rows = [], bytearray()
    for n in nums:
        if idx and idx[-2] + idx[-1] == n:
            idx[-1] += 1
        else:
            idx += [n, 1]
        rows += bytes([1]) + offs[n].to_bytes(4, 'big') + (0).to_bytes(2, 'big')
    sx = data.rindex(b'startxref')
    prev = int(data[sx + 9:].split()[0])
    tr = {'Type': Name('XRef'), 'Size': size, 'W': [1, 4, 2], 'Index': idx, 'Prev': prev,
          'Root': pdf.trailer['Root'], 'Filter': Name('FlateDecode')}
    if 'Info' in pdf.trailer:
        tr['Info'] = pdf.trailer['Info']
    if 'ID' in pdf.trailer:
        tr['ID'] = pdf.trailer['ID']
    if trailer_extra:
        tr.update(trailer_extra)
    comp = zlib.compress(bytes(rows))
    tr['Length'] = len(comp)
    out += b'%d 0 obj\n' % xn + ser(tr) + b'\nstream\n' + comp + b'\nendstream\nendobj\n'
    out += b'startxref\n%d\n%%%%EOF\n' % offs[xn]
    open(out_path, 'wb').write(out)
    return size
