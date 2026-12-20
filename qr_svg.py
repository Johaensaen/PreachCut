"""Zero-dependency offline QR Code SVG generator (ISO/IEC 18004, byte mode, ECC-L, versions 1-6).

Supports URLs up to 134 UTF-8 bytes (more than enough for http://192.168.x.x:8766).
"""

# GF(256) with primitive polynomial 0x11d
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def _rs_gen_poly(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        new_poly = [0] * (len(poly) + 1)
        factor = _EXP[i]
        for j, coef in enumerate(poly):
            new_poly[j] ^= coef
            new_poly[j + 1] ^= _gf_mul(coef, factor)
        poly = new_poly
    return poly


def _rs_remainder(data: list[int], ecc_len: int) -> list[int]:
    gen = _rs_gen_poly(ecc_len)
    buf = data + [0] * ecc_len
    for i in range(len(data)):
        coef = buf[i]
        if coef != 0:
            for j, g in enumerate(gen):
                buf[i + j] ^= _gf_mul(g, coef)
    return buf[len(data):]


# (version, size, total_data_codewords, ecc_per_block, blocks_group1, data_cw_group1, blocks_group2, data_cw_group2, alignment_centers)
_VERSION_SPECS_L = [
    (1, 21, 19, 7, 1, 19, 0, 0, ()),
    (2, 25, 34, 10, 1, 34, 0, 0, (6, 18)),
    (3, 29, 55, 15, 1, 55, 0, 0, (6, 22)),
    (4, 33, 80, 20, 1, 80, 0, 0, (6, 26)),
    (5, 37, 108, 26, 1, 108, 0, 0, (6, 30)),
    (6, 41, 136, 18, 2, 68, 0, 0, (6, 34)),
]


def _pick_version(byte_len: int):
    # Byte mode overhead: 4 bits mode + 8 bits length (versions 1-9) + 4 bits terminator (up to 4)
    for spec in _VERSION_SPECS_L:
        ver, _, data_cw, *_ = spec
        if 4 + 8 + byte_len * 8 <= data_cw * 8:
            return spec
    raise ValueError(f"QR payload too long ({byte_len} bytes; max 134)")


def _encode_data_codewords(payload: bytes, data_cw_total: int) -> list[int]:
    bits: list[int] = []

    def push(val: int, count: int):
        for i in range(count - 1, -1, -1):
            bits.append((val >> i) & 1)

    push(0b0100, 4)  # Byte mode
    push(len(payload), 8)
    for b in payload:
        push(b, 8)

    cap_bits = data_cw_total * 8
    push(0, min(4, cap_bits - len(bits)))
    while len(bits) % 8 != 0:
        bits.append(0)

    out = []
    for i in range(0, len(bits), 8):
        byte = 0
        for b in bits[i:i + 8]:
            byte = (byte << 1) | b
        out.append(byte)

    pad_bytes = (0xEC, 0x11)
    idx = 0
    while len(out) < data_cw_total:
        out.append(pad_bytes[idx % 2])
        idx += 1
    return out


def _interleave_with_ecc(data_cw: list[int], spec) -> list[int]:
    _, _, _, ecc_len, g1_blocks, g1_len, g2_blocks, g2_len, _ = spec
    data_blocks = []
    ecc_blocks = []
    pos = 0
    for _ in range(g1_blocks):
        blk = data_cw[pos:pos + g1_len]
        pos += g1_len
        data_blocks.append(blk)
        ecc_blocks.append(_rs_remainder(blk, ecc_len))
    for _ in range(g2_blocks):
        blk = data_cw[pos:pos + g2_len]
        pos += g2_len
        data_blocks.append(blk)
        ecc_blocks.append(_rs_remainder(blk, ecc_len))

    result = []
    max_data = max(len(b) for b in data_blocks)
    for i in range(max_data):
        for b in data_blocks:
            if i < len(b):
                result.append(b[i])
    for i in range(ecc_len):
        for b in ecc_blocks:
            result.append(b[i])
    return result


def _format_bits(mask: int) -> int:
    # ECC level L = 01
    data = (0b01 << 3) | mask
    rem = data << 10
    gen = 0b10100110111
    for i in range(14, 9, -1):
        if (rem >> i) & 1:
            rem ^= gen << (i - 10)
    return ((data << 10) | rem) ^ 0b101010000010010


def _build_base_matrix(size: int, align_centers: tuple[int, ...]):
    grid = [[False] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def set_mod(r: int, c: int, val: bool):
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = val
            func[r][c] = True

    def draw_finder(r0: int, c0: int):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if 0 <= r < size and 0 <= c < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    on_border = dr in (0, 6) or dc in (0, 6)
                    in_center = 2 <= dr <= 4 and 2 <= dc <= 4
                    set_mod(r, c, in_outer and (on_border or in_center))

    draw_finder(0, 0)
    draw_finder(0, size - 7)
    draw_finder(size - 7, 0)

    # Alignment patterns
    for ar in align_centers:
        for ac in align_centers:
            if (ar == 6 and ac == 6) or (ar == 6 and ac == align_centers[-1]) or (ar == align_centers[-1] and ac == 6):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = max(abs(dr), abs(dc)) != 1
                    set_mod(ar + dr, ac + dc, val)

    # Timing patterns
    for i in range(8, size - 8):
        set_mod(6, i, i % 2 == 0)
        set_mod(i, 6, i % 2 == 0)

    # Dark module
    set_mod(size - 8, 8, True)

    # Reserve format info areas
    for i in range(9):
        if not func[8][i]:
            func[8][i] = True
        if not func[i][8]:
            func[i][8] = True
    for i in range(8):
        func[8][size - 1 - i] = True
        func[size - 1 - i][8] = True

    return grid, func


def _apply_format_bits(grid: list[list[bool]], size: int, mask: int):
    fb = _format_bits(mask)
    # Around top-left finder
    for i in range(6):
        grid[8][i] = bool((fb >> (14 - i)) & 1)
    grid[8][7] = bool((fb >> 8) & 1)
    grid[8][8] = bool((fb >> 7) & 1)
    grid[7][8] = bool((fb >> 6) & 1)
    for i in range(6):
        grid[5 - i][8] = bool((fb >> (5 - i)) & 1)

    # Top-right & bottom-left
    for i in range(8):
        grid[8][size - 1 - i] = bool((fb >> i) & 1)
    for i in range(7):
        grid[size - 1 - i][8] = bool((fb >> (14 - i)) & 1)


def _penalty(grid: list[list[bool]], size: int) -> int:
    score = 0
    # Run lengths in rows & cols
    for line_idx in range(size):
        for is_col in (False, True):
            run = 1
            prev = grid[0][line_idx] if is_col else grid[line_idx][0]
            for i in range(1, size):
                cur = grid[i][line_idx] if is_col else grid[line_idx][i]
                if cur == prev:
                    run += 1
                else:
                    if run >= 5:
                        score += run - 2
                    run = 1
                    prev = cur
            if run >= 5:
                score += run - 2
    # 2x2 blocks
    for r in range(size - 1):
        for c in range(size - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3
    # Finder-like patterns
    pat1 = [True, False, True, True, True, False, True, False, False, False, False]
    pat2 = list(reversed(pat1))
    for i in range(size):
        row = grid[i]
        col = [grid[r][i] for r in range(size)]
        for c in range(size - 10):
            seg_r = row[c:c + 11]
            if seg_r == pat1 or seg_r == pat2:
                score += 40
            seg_c = col[c:c + 11]
            if seg_c == pat1 or seg_c == pat2:
                score += 40
    # Dark ratio
    dark = sum(1 for r in grid for v in r if v)
    pct = (dark * 100.0) / (size * size)
    score += int(abs(pct - 50) // 5) * 10
    return score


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
        return (r // 2 + c // 3) % 2 == 0
    if mask == 5:
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask == 6:
        return ((r * c) % 2 + (r * c) % 3) % 2 == 0
    return ((r + c) % 2 + (r * c) % 3) % 2 == 0


def encode_qr_matrix(text: str) -> list[list[bool]]:
    payload = text.encode("utf-8")
    spec = _pick_version(len(payload))
    _, size, data_cw_total, *_, align_centers = spec
    data_cw = _encode_data_codewords(payload, data_cw_total)
    codewords = _interleave_with_ecc(data_cw, spec)

    bit_stream = []
    for cw in codewords:
        for i in range(7, -1, -1):
            bit_stream.append((cw >> i) & 1)

    base_grid, func = _build_base_matrix(size, align_centers)
    bit_idx = 0
    c = size - 1
    upward = True
    while c > 0:
        if c == 6:
            c -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                col = c + dc
                if not func[r][col]:
                    base_grid[r][col] = bool(bit_stream[bit_idx]) if bit_idx < len(bit_stream) else False
                    bit_idx += 1
        c -= 2
        upward = not upward

    best_grid = None
    best_score = 10**9
    for mask in range(8):
        cand = [row[:] for row in base_grid]
        for r in range(size):
            for col in range(size):
                if not func[r][col] and _mask_fn(mask, r, col):
                    cand[r][col] = not cand[r][col]
        _apply_format_bits(cand, size, mask)
        sc = _penalty(cand, size)
        if sc < best_score:
            best_score = sc
            best_grid = cand
    return best_grid


def qr_svg(text: str, border: int = 4, dark: str = "#0f172a", light: str = "#ffffff") -> str:
    matrix = encode_qr_matrix(text)
    size = len(matrix)
    total = size + border * 2
    rects = [
        f'<rect x="{c + border}" y="{r + border}" width="1" height="1"/>'
        for r, row in enumerate(matrix)
        for c, val in enumerate(row)
        if val
    ]
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'shape-rendering="crispEdges" role="img" aria-label="QR Code">'
        f'<rect width="{total}" height="{total}" fill="{light}"/>'
        f'<g fill="{dark}">{"".join(rects)}</g>'
        f'</svg>'
    )
