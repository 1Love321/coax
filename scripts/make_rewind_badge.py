"""Make app/assets/rewind-badge.png: the mark app/logos.py puts on the logo of a channel that can be rewound.
Two left-pointing triangles in a dark disc with a light rim, 96x96, drawn at 4x and averaged down. No libraries."""
import os
import struct
import zlib

N, K = 96, 4


def inside(px, py, tri):
    signs = [(bx - ax) * (py - ay) - (by - ay) * (px - ax) for (ax, ay), (bx, by) in zip(tri, tri[1:] + tri[:1])]
    return all(s >= 0 for s in signs) or all(s <= 0 for s in signs)


def sample(x, y):
    """(r, g, b, a) at a point of the 0..1 square."""
    r = ((x - .5) ** 2 + (y - .5) ** 2) ** .5
    if r > .5:
        return 0, 0, 0, 0
    if r > .455 or any(inside(x, y, [(x0, .5), (x0 + .21, .32), (x0 + .21, .68)]) for x0 in (.22, .45)):
        return 255, 255, 255, 255
    return 16, 21, 29, 235


rows = b""
for j in range(N):
    rows += b"\x00"
    for i in range(N):
        got = [sample((i + (a + .5) / K) / N, (j + (b + .5) / K) / N) for a in range(K) for b in range(K)]
        alpha = sum(g[3] for g in got)
        rows += bytes([sum(g[c] * g[3] for g in got) // alpha if alpha else 0 for c in range(3)] + [alpha // len(got)])


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "assets", "rewind-badge.png")
with open(out, "wb") as f:
    f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", N, N, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))
print(out, os.path.getsize(out))
