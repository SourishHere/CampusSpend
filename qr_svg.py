"""Zero-dependency pure-Python QR Code SVG generator (ISO/IEC 18004, EC Level L,
Byte mode, Versions 1–5) so invite links never leak to third-party QR APIs.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

# GF(256) exp/log tables with QR primitive polynomial x^8 + x^4 + x^3 + x^2 + 1 (0x11D).
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> List[int]:
    poly = [1]
    for i in range(degree):
        next_poly = [0] * (len(poly) + 1)
        root = _GF_EXP[i]
        for j, coef in enumerate(poly):
            next_poly[j] ^= coef
            next_poly[j + 1] ^= _gf_mul(coef, root)
        poly = next_poly
    return poly


def rs_encode(data: List[int], ec_len: int) -> List[int]:
    """Compute Reed-Solomon error correction codewords over GF(256)."""
    gen = _rs_generator(ec_len)
    buf = list(data) + [0] * ec_len
    for i in range(len(data)):
        coef = buf[i]
        if coef != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], coef)
    return buf[len(data):]


# (version, size, data_codewords_L, ec_codewords_L, num_blocks_L, alignment_centers)
_VERSIONS: List[Tuple[int, int, int, int, int, List[int]]] = [
    (1, 21, 19, 7, 1, []),
    (2, 25, 34, 10, 1, [6, 18]),
    (3, 29, 55, 15, 1, [6, 22]),
    (4, 33, 80, 20, 1, [6, 26]),
    (5, 37, 108, 26, 1, [6, 30]),
]


def format_bits(ec_bits: int, mask: int) -> int:
    """Compute the 15-bit BCH(15,5) + mask format information word (EC=L is 0b01)."""
    data = ((ec_bits & 0x3) << 3) | (mask & 0x7)
    rem = data << 10
    poly = 0b10100110111
    for bit in range(14, 9, -1):
        if rem & (1 << bit):
            rem ^= poly << (bit - 10)
    return ((data << 10) | rem) ^ 0b101010000010010


def _choose_version(byte_len: int) -> Tuple[int, int, int, int, int, List[int]]:
    # Byte mode overhead: 4 mode bits + 8 length bits + up to 4 terminator bits => <= 2 bytes.
    for spec in _VERSIONS:
        _, _, data_cw, _, _, _ = spec
        if byte_len + 2 <= data_cw:
            return spec
    raise ValueError("Invite URL is too long for QR Version 5 (max 106 bytes).")


def _encode_data(raw: bytes, data_cw: int, ec_cw: int) -> List[int]:
    bits: List[int] = []

    def push(val: int, count: int) -> None:
        for shift in range(count - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push(0b0100, 4)  # Byte mode
    push(len(raw), 8)
    for b in raw:
        push(b, 8)
    max_bits = data_cw * 8
    term_len = min(4, max_bits - len(bits))
    push(0, term_len)
    while len(bits) % 8 != 0:
        bits.append(0)

    data: List[int] = []
    for i in range(0, len(bits), 8):
        byte = 0
        for b in bits[i:i + 8]:
            byte = (byte << 1) | b
        data.append(byte)

    pad_bytes = (0xEC, 0x11)
    idx = 0
    while len(data) < data_cw:
        data.append(pad_bytes[idx % 2])
        idx += 1

    ec = rs_encode(data, ec_cw)
    return data + ec


def _place_finder(grid: List[List[Optional[bool]]], row: int, col: int, size: int) -> None:
    for dr in range(-1, 8):
        for dc in range(-1, 8):
            r, c = row + dr, col + dc
            if not (0 <= r < size and 0 <= c < size):
                continue
            if 0 <= dr <= 6 and 0 <= dc <= 6:
                is_dark = dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
            else:
                is_dark = False
            grid[r][c] = is_dark


def _place_alignment(grid: List[List[Optional[bool]]], row: int, col: int) -> None:
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            is_dark = max(abs(dr), abs(dc)) in (0, 2)
            grid[row + dr][col + dc] = is_dark


def _build_base_matrix(spec: Tuple[int, int, int, int, int, List[int]]) -> Tuple[List[List[Optional[bool]]], List[List[bool]]]:
    version, size, _, _, _, align = spec
    grid: List[List[Optional[bool]]] = [[None] * size for _ in range(size)]

    _place_finder(grid, 0, 0, size)
    _place_finder(grid, 0, size - 7, size)
    _place_finder(grid, size - 7, 0, size)

    # Alignment patterns (skipping those overlapping finders).
    for r in align:
        for c in align:
            if (r == align[0] and c == align[0]) or (r == align[0] and c == align[-1]) or (r == align[-1] and c == align[0]):
                continue
            _place_alignment(grid, r, c)

    # Timing patterns.
    for i in range(8, size - 8):
        if grid[6][i] is None:
            grid[6][i] = (i % 2 == 0)
        if grid[i][6] is None:
            grid[i][6] = (i % 2 == 0)

    # Dark module.
    grid[4 * version + 9][8] = True

    # Reserve format info cells.
    for i in range(9):
        if grid[8][i] is None:
            grid[8][i] = False
        if grid[i][8] is None:
            grid[i][8] = False
    for i in range(size - 8, size):
        if grid[8][i] is None:
            grid[8][i] = False
    for i in range(size - 7, size):
        if grid[i][8] is None:
            grid[i][8] = False

    reserved = [[cell is not None for cell in row] for row in grid]
    return grid, reserved


def _apply_format(grid: List[List[bool]], size: int, mask: int) -> None:
    bits = format_bits(0b01, mask)  # EC Level L
    # Copy 1 around top-left finder
    for i in range(6):
        grid[8][i] = bool((bits >> (14 - i)) & 1)
    grid[8][7] = bool((bits >> 8) & 1)
    grid[8][8] = bool((bits >> 7) & 1)
    grid[7][8] = bool((bits >> 6) & 1)
    for i in range(6):
        grid[5 - i][8] = bool((bits >> (5 - i)) & 1)

    # Copy 2 around bottom-left and top-right finders
    for i in range(7):
        grid[size - 1 - i][8] = bool((bits >> (14 - i)) & 1)
    for i in range(8):
        grid[8][size - 8 + i] = bool((bits >> (7 - i)) & 1)


def _mask_fn(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _penalty(grid: List[List[bool]], size: int) -> int:
    score = 0
    for r in range(size):
        run = 1
        for c in range(1, size):
            if grid[r][c] == grid[r][c - 1]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
    for c in range(size):
        run = 1
        for r in range(1, size):
            if grid[r][c] == grid[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
    for r in range(size - 1):
        for c in range(size - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3
    dark = sum(1 for row in grid for cell in row if cell)
    pct = (dark * 100) / (size * size)
    score += int(abs(pct - 50) // 5) * 10
    return score


def make_qr_matrix(text: str) -> List[List[bool]]:
    """Generate a boolean QR matrix (True = dark module) for `text`."""
    raw = text.encode("utf-8")
    spec = _choose_version(len(raw))
    _, size, data_cw, ec_cw, _, _ = spec
    stream = _encode_data(raw, data_cw, ec_cw)
    bits: List[bool] = []
    for byte in stream:
        for shift in range(7, -1, -1):
            bits.append(bool((byte >> shift) & 1))

    base, reserved = _build_base_matrix(spec)
    bit_idx = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for c in (col, col - 1):
                if not reserved[r][c]:
                    base[r][c] = bits[bit_idx] if bit_idx < len(bits) else False
                    bit_idx += 1
        col -= 2
        upward = not upward

    best_grid: Optional[List[List[bool]]] = None
    best_score: Optional[int] = None
    for mask in range(8):
        cand: List[List[bool]] = [
            [
                (bool(base[r][c]) ^ _mask_fn(mask, r, c)) if not reserved[r][c] else bool(base[r][c])
                for c in range(size)
            ]
            for r in range(size)
        ]
        _apply_format(cand, size, mask)
        sc = _penalty(cand, size)
        if best_score is None or sc < best_score:
            best_score = sc
            best_grid = cand

    assert best_grid is not None
    return best_grid


def make_qr_svg(text: str, quiet: int = 3, dark: str = "#10291f", light: str = "#fffdf8") -> str:
    """Render a crisp, self-contained inline SVG QR code."""
    matrix = make_qr_matrix(text)
    size = len(matrix)
    dim = size + quiet * 2
    rects = [
        f'<rect x="{c + quiet}" y="{r + quiet}" width="1" height="1" fill="{dark}"/>'
        for r, row in enumerate(matrix)
        for c, is_dark in enumerate(row)
        if is_dark
    ]
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'role="img" aria-label="Invite QR code" shape-rendering="crispEdges">'
        f'<rect width="{dim}" height="{dim}" fill="{light}"/>'
        + "".join(rects)
        + "</svg>"
    )
