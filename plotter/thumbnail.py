"""A PNG picture of the plot, for the printer's screen (plate_1.png in the .gcode.3mf). Standard library only."""
import struct
import zlib


def _png(width, height, rgba_rows):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    raw = b"".join(b"\x00" + bytes(row) for row in rgba_rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def render(strokes, page, size=512, color=(168, 220, 255), outline=(110, 142, 159), margin=0.06):
    """strokes: pen positions in mm (bed coordinates, y up); page: (x, y, w, h) on the bed.
    The page fills the picture; lines are drawn at 3x and averaged down, so their edges are smooth."""
    ss = 3
    n = size * ss
    px, py, pw, ph = page
    if pw <= 0 or ph <= 0:
        return _png(size, size, [bytearray(size * 4)] * size)
    k = n * (1 - 2 * margin) / max(pw, ph)
    ox = (n - pw * k) / 2 - px * k
    oy = (n + ph * k) / 2 + py * k
    cov = bytearray(n * n)      # 1 = line
    edge = bytearray(n * n)     # 1 = page outline

    def line(buf, x0, y0, x1, y1, r):
        steps = int(max(abs(x1 - x0), abs(y1 - y0))) + 1
        for i in range(steps + 1):
            t = i / steps
            cx, cy = int(x0 + (x1 - x0) * t), int(y0 + (y1 - y0) * t)
            for dy in range(-r, r + 1):
                yy = cy + dy
                if 0 <= yy < n:
                    row = yy * n
                    for dx in range(-r, r + 1):
                        xx = cx + dx
                        if 0 <= xx < n:
                            buf[row + xx] = 1

    corners = [(px, py), (px + pw, py), (px + pw, py + ph), (px, py + ph), (px, py)]
    for (ax, ay), (bx, by) in zip(corners, corners[1:]):
        line(edge, ox + ax * k, oy - ay * k, ox + bx * k, oy - by * k, 0)
    for st in strokes:
        pts = [(ox + x * k, oy - y * k) for x, y in st]
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            line(cov, ax, ay, bx, by, 1)

    rows = []
    area = ss * ss
    for y in range(size):
        row = bytearray(size * 4)
        base = y * ss * n
        for x in range(size):
            c = e = 0
            for sy in range(ss):
                o = base + sy * n + x * ss
                c += cov[o] + cov[o + 1] + cov[o + 2]
                e += edge[o] + edge[o + 1] + edge[o + 2]
            if c:
                a = 255 * c // area
                row[x * 4:x * 4 + 4] = bytes((*color, a))
            elif e:
                row[x * 4:x * 4 + 4] = bytes((*outline, 120 * e // area))
        rows.append(row)
    return _png(size, size, rows)
