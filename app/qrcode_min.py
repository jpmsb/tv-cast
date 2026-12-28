"""Minimal QR code generator without dependencies: byte mode, correction level M, versions 1 to 10, up to 213 bytes.
qr_matrix returns rows of booleans, True for a dark module, without the quiet border."""

# version: data words, ECC per block, and pairs of number of blocks and data per block, at level M
_M = {1: (16, 10, [(1, 16)]), 2: (28, 16, [(1, 28)]), 3: (44, 26, [(1, 44)]), 4: (64, 18, [(2, 32)]),
      5: (86, 24, [(2, 43)]), 6: (108, 16, [(4, 27)]), 7: (124, 18, [(4, 31)]), 8: (154, 22, [(2, 38), (2, 39)]),
      9: (182, 22, [(3, 36), (2, 37)]), 10: (216, 26, [(4, 43), (1, 44)])}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
          9: [6, 26, 46], 10: [6, 28, 50]}


def _gf_tables():
    exp, log = [0] * 512, [0] * 256; x = 1
    for i in range(255):
        exp[i] = x; log[x] = i; x <<= 1
        if x & 0x100: x ^= 0x11D
    for i in range(255, 512): exp[i] = exp[i - 255]
    return exp, log


_EXP, _LOG = _gf_tables()


def _mul(a, b): return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _rs_remainder(data, n):
    gen = [1]
    for i in range(n):  # generator: product of x - a^i
        nxt = [0] * (len(gen) + 1)
        for j, c in enumerate(gen):
            nxt[j] ^= c; nxt[j + 1] ^= _mul(c, _EXP[i])
        gen = nxt
    rem = [0] * n
    for b in data:
        f = b ^ rem[0]; rem = rem[1:] + [0]
        for i in range(n): rem[i] ^= _mul(gen[i + 1], f)
    return rem


def _bits(value, n): return [(value >> i) & 1 for i in range(n - 1, -1, -1)]


def _make_codewords(data, ver):
    total, ecc, groups = _M[ver]
    bits = _bits(0b0100, 4) + _bits(len(data), 8 if ver < 10 else 16)
    for b in data: bits += _bits(b, 8)
    bits += [0] * min(4, total * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    cw = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(cw) < total: cw.append(pad); pad ^= 0xEC ^ 0x11
    blocks, pos = [], 0
    for n, size in groups:
        for _ in range(n): blocks.append(cw[pos:pos + size]); pos += size
    eccs = [_rs_remainder(b, ecc) for b in blocks]
    out = []
    for i in range(max(len(b) for b in blocks)):
        out += [b[i] for b in blocks if i < len(b)]
    for i in range(ecc): out += [e[i] for e in eccs]
    return out


def _format_bits(mask):
    d = (0b00 << 3) | mask  # level M is 00
    r = d
    for _ in range(10): r = (r << 1) ^ ((r >> 9) * 0x537)
    return ((d << 10) | r) ^ 0x5412


def _version_bits(ver):
    r = ver
    for _ in range(12): r = (r << 1) ^ ((r >> 11) * 0x1F25)
    return (ver << 12) | r


def qr_matrix(text):
    data = text.encode("utf-8")
    ver = next((v for v in range(1, 11) if len(data) <= _M[v][0] - (2 if v < 10 else 3)), None)
    if ver is None: raise ValueError("text too long for the QR code (at most 213 bytes)")
    n = 17 + 4 * ver
    mod = [[False] * n for _ in range(n)]; fn = [[False] * n for _ in range(n)]

    def setf(x, y, dark):
        mod[y][x] = dark; fn[y][x] = True

    for i in range(n):  # timing
        setf(6, i, i % 2 == 0); setf(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (n - 4, 3), (3, n - 4)):  # finders and separators
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < n and 0 <= y < n: setf(x, y, max(abs(dx), abs(dy)) not in (2, 4))
    pos = _ALIGN[ver]
    for i, ax in enumerate(pos):
        for j, ay in enumerate(pos):
            if (i == 0 and j == 0) or (i == 0 and j == len(pos) - 1) or (i == len(pos) - 1 and j == 0): continue
            for dy in range(-2, 3):
                for dx in range(-2, 3): setf(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)

    def draw_format(mask):
        b = _format_bits(mask)
        for i in range(6): setf(8, i, (b >> i) & 1)
        setf(8, 7, (b >> 6) & 1); setf(8, 8, (b >> 7) & 1); setf(7, 8, (b >> 8) & 1)
        for i in range(9, 15): setf(14 - i, 8, (b >> i) & 1)
        for i in range(8): setf(n - 1 - i, 8, (b >> i) & 1)
        for i in range(8, 15): setf(8, n - 15 + i, (b >> i) & 1)
        setf(8, n - 8, True)  # fixed dark module

    draw_format(0)
    if ver >= 7:
        b = _version_bits(ver)
        for i in range(18):
            a, c = n - 11 + i % 3, i // 3
            setf(a, c, (b >> i) & 1); setf(c, a, (b >> i) & 1)

    cw = _make_codewords(data, ver); bits = []
    for c in cw: bits += _bits(c, 8)
    i = 0
    for right in range(n - 1, 0, -2):  # zigzag
        if right == 6: right = 5
        for vert in range(n):
            for j in range(2):
                x = right - j; up = ((right + 1) & 2) == 0; y = n - 1 - vert if up else vert
                if not fn[y][x] and i < len(bits): mod[y][x] = bool(bits[i]); i += 1

    def masked(mask):
        f = [(lambda x, y: (x + y) % 2 == 0), (lambda x, y: y % 2 == 0), (lambda x, y: x % 3 == 0), (lambda x, y: (x + y) % 3 == 0),
             (lambda x, y: (x // 3 + y // 2) % 2 == 0), (lambda x, y: x * y % 2 + x * y % 3 == 0),
             (lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0), (lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0)][mask]
        return [[mod[y][x] ^ (not fn[y][x] and f(x, y)) for x in range(n)] for y in range(n)]

    def penalty(m):
        p = 0
        for g in (m, [list(r) for r in zip(*m)]):
            for row in g:
                run = 1
                for k in range(1, n):
                    if row[k] == row[k - 1]: run += 1
                    else:
                        if run >= 5: p += run - 2
                        run = 1
                if run >= 5: p += run - 2
                s = "".join("1" if v else "0" for v in row)
                p += 40 * (s.count("10111010000") + s.count("00001011101"))
        for y in range(n - 1):
            for x in range(n - 1):
                if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]: p += 3
        dark = sum(v for r in m for v in r); p += abs(dark * 20 - n * n * 10) // (n * n) * 10
        return p

    best = min(range(8), key=lambda k: penalty(masked(k)))
    m = masked(best)
    mod = m; draw_format(best)  # writes the final format over the masked matrix
    return mod
