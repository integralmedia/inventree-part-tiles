"""Pure-stdlib barcode encoders: Code 128 (B/C) and QR Code (Byte mode V1-V6).

Zero external dependencies so both Raspberry Pi 3B and headless unit tests
generate deterministic, integer-module barcodes that render identically on
screen and on 300 DPI thermal label printers.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Code 128 (ISO/IEC 15417) — 107 symbol patterns (0..106)
# Each tuple is alternating widths: (bar, space, bar, space, bar, space)
# Stop symbol (106) has 7 elements ending with a 2-module bar.
# ---------------------------------------------------------------------------
_CODE128_PATTERNS: list[tuple[int, ...]] = [
    (2, 1, 2, 2, 2, 2), (2, 2, 2, 1, 2, 2), (2, 2, 2, 2, 2, 1), (1, 2, 1, 2, 2, 3),
    (1, 2, 1, 3, 2, 2), (1, 3, 1, 2, 2, 2), (1, 2, 2, 2, 1, 3), (1, 2, 2, 3, 1, 2),
    (1, 3, 2, 2, 1, 2), (2, 2, 1, 2, 1, 3), (2, 2, 1, 3, 1, 2), (2, 3, 1, 2, 1, 2),
    (1, 1, 2, 2, 3, 2), (1, 2, 2, 1, 3, 2), (1, 2, 2, 2, 3, 1), (1, 1, 3, 2, 2, 2),
    (1, 2, 3, 1, 2, 2), (1, 2, 3, 2, 2, 1), (2, 2, 3, 2, 1, 1), (2, 2, 1, 1, 3, 2),
    (2, 2, 1, 2, 3, 1), (2, 1, 3, 2, 1, 2), (2, 2, 3, 1, 1, 2), (3, 1, 2, 1, 3, 1),
    (3, 1, 1, 2, 2, 2), (3, 2, 1, 1, 2, 2), (3, 2, 1, 2, 2, 1), (3, 1, 2, 2, 1, 2),
    (3, 2, 2, 1, 1, 2), (3, 2, 2, 2, 1, 1), (2, 1, 2, 1, 2, 3), (2, 1, 2, 3, 2, 1),
    (2, 3, 2, 1, 2, 1), (1, 1, 1, 3, 2, 3), (1, 3, 1, 1, 2, 3), (1, 3, 1, 3, 2, 1),
    (1, 1, 2, 3, 1, 3), (1, 3, 2, 1, 1, 3), (1, 3, 2, 3, 1, 1), (2, 1, 1, 3, 1, 3),
    (2, 3, 1, 1, 1, 3), (2, 3, 1, 3, 1, 1), (1, 1, 2, 1, 3, 3), (1, 1, 2, 3, 3, 1),
    (1, 3, 2, 1, 3, 1), (1, 1, 3, 1, 2, 3), (1, 1, 3, 3, 2, 1), (1, 3, 3, 1, 2, 1),
    (3, 1, 3, 1, 2, 1), (2, 1, 1, 3, 3, 1), (2, 3, 1, 1, 3, 1), (2, 1, 3, 1, 1, 3),
    (2, 1, 3, 3, 1, 1), (2, 1, 3, 1, 3, 1), (3, 1, 1, 1, 2, 3), (3, 1, 1, 3, 2, 1),
    (3, 3, 1, 1, 2, 1), (3, 1, 2, 1, 1, 3), (3, 1, 2, 3, 1, 1), (3, 3, 2, 1, 1, 1),
    (3, 1, 4, 1, 1, 1), (2, 2, 1, 4, 1, 1), (4, 3, 1, 1, 1, 1), (1, 1, 1, 2, 2, 4),
    (1, 1, 1, 4, 2, 2), (1, 2, 1, 1, 2, 4), (1, 2, 1, 4, 2, 1), (1, 4, 1, 1, 2, 2),
    (1, 4, 1, 2, 2, 1), (1, 1, 2, 2, 1, 4), (1, 1, 2, 4, 1, 2), (1, 2, 2, 1, 1, 4),
    (1, 2, 2, 4, 1, 1), (1, 4, 2, 1, 1, 2), (1, 4, 2, 2, 1, 1), (2, 4, 1, 2, 1, 1),
    (2, 2, 1, 1, 1, 4), (4, 1, 3, 1, 1, 1), (2, 4, 1, 1, 1, 2), (1, 3, 4, 1, 1, 1),
    (1, 1, 1, 2, 4, 2), (1, 2, 1, 1, 4, 2), (1, 2, 1, 2, 4, 1), (1, 1, 4, 2, 1, 2),
    (1, 2, 4, 1, 1, 2), (1, 2, 4, 2, 1, 1), (4, 1, 1, 2, 1, 2), (4, 2, 1, 1, 1, 2),
    (4, 2, 1, 2, 1, 1), (2, 1, 2, 1, 4, 1), (2, 1, 4, 1, 2, 1), (4, 1, 2, 1, 2, 1),
    (1, 1, 1, 1, 4, 3), (1, 1, 1, 3, 4, 1), (1, 3, 1, 1, 4, 1), (1, 1, 4, 1, 1, 3),
    (1, 1, 4, 3, 1, 1), (4, 1, 1, 1, 1, 3), (4, 1, 1, 3, 1, 1), (1, 1, 3, 1, 4, 1),
    (1, 1, 4, 1, 3, 1), (3, 1, 1, 1, 4, 1), (4, 1, 1, 1, 3, 1),
    (2, 1, 1, 4, 1, 2),  # 103: START_A
    (2, 1, 1, 2, 1, 4),  # 104: START_B
    (2, 1, 1, 2, 3, 2),  # 105: START_C
    (2, 3, 3, 1, 1, 1, 2),  # 106: STOP
]

_PATTERN_TO_CODE: dict[tuple[int, ...], int] = {pat: idx for idx, pat in enumerate(_CODE128_PATTERNS)}
_CODE128_CODE_C = 99
_CODE128_CODE_B = 100
_CODE128_START_B = 104
_CODE128_START_C = 105
_CODE128_STOP = 106


def _count_digit_run(text: str, idx: int) -> int:
    end = idx
    n = len(text)
    while end < n and "0" <= text[end] <= "9":
        end += 1
    return end - idx


def encode_code128_codes(data: str) -> list[int]:
    """Encode printable ASCII string into optimal Code 128B/C symbol values (incl. start/check/stop)."""
    text = str(data or "")
    if not text:
        raise ValueError("Code 128 payload must not be empty.")
    for ch in text:
        code = ord(ch)
        if code < 32 or code > 126:
            raise ValueError(f"Unsupported Code 128B character: {ch!r} (0x{code:02X})")

    codes: list[int] = []
    idx = 0
    n = len(text)

    # Start in Code C if the entire string starts with >= 4 digits (or is exactly 2 digits).
    run = _count_digit_run(text, 0)
    if (run >= 4) or (n == 2 and run == 2):
        mode = "C"
        codes.append(_CODE128_START_C)
    else:
        mode = "B"
        codes.append(_CODE128_START_B)

    while idx < n:
        if mode == "C":
            run = _count_digit_run(text, idx)
            if run >= 2:
                codes.append(int(text[idx : idx + 2]))
                idx += 2
            else:
                mode = "B"
                codes.append(_CODE128_CODE_B)
        else:
            run = _count_digit_run(text, idx)
            # Switch to Code C when there are >= 4 consecutive digits (even pairs)
            if run >= 4:
                # If run length is odd, emit one digit in Code B so remaining is even
                if run % 2 == 1:
                    codes.append(ord(text[idx]) - 32)
                    idx += 1
                mode = "C"
                codes.append(_CODE128_CODE_C)
            else:
                codes.append(ord(text[idx]) - 32)
                idx += 1

    checksum = codes[0]
    for pos, val in enumerate(codes[1:], start=1):
        checksum += pos * val
    codes.append(checksum % 103)
    codes.append(_CODE128_STOP)
    return codes


def encode_code128(data: str) -> list[int]:
    """Return alternating bar/space module widths for a Code 128B/C barcode."""
    codes = encode_code128_codes(data)
    widths: list[int] = []
    for code in codes:
        widths.extend(_CODE128_PATTERNS[code])
    return widths


def code128_modules_to_bars(widths: list[int]) -> tuple[list[tuple[int, int]], int]:
    """Convert alternating bar/space widths into (x_module, width_module) bars and total width."""
    bars: list[tuple[int, int]] = []
    cursor = 0
    for idx, w in enumerate(widths):
        if idx % 2 == 0:
            bars.append((cursor, w))
        cursor += w
    return bars, cursor


def decode_code128(widths: list[int]) -> str:
    """Decode alternating Code 128 bar/space widths back to text (checksum-verified)."""
    if len(widths) < 19:
        raise ValueError("Code 128 module sequence too short.")
    stop_pat = tuple(widths[-7:])
    if stop_pat != _CODE128_PATTERNS[_CODE128_STOP]:
        raise ValueError("Invalid Code 128 stop pattern.")
    body = widths[:-7]
    if len(body) % 6 != 0:
        raise ValueError("Code 128 symbol widths must be multiples of 6.")
    codes: list[int] = []
    for i in range(0, len(body), 6):
        pat = tuple(body[i : i + 6])
        if pat not in _PATTERN_TO_CODE:
            raise ValueError(f"Unknown Code 128 pattern at index {i // 6}: {pat}")
        codes.append(_PATTERN_TO_CODE[pat])
    if len(codes) < 2:
        raise ValueError("Missing Code 128 start/checksum symbols.")

    start = codes[0]
    checksum_got = codes[-1]
    payload_codes = codes[1:-1]
    checksum_exp = start
    for pos, val in enumerate(payload_codes, start=1):
        checksum_exp += pos * val
    if (checksum_exp % 103) != checksum_got:
        raise ValueError(f"Code 128 checksum mismatch: got {checksum_got}, expected {checksum_exp % 103}")

    if start == _CODE128_START_B:
        mode = "B"
    elif start == _CODE128_START_C:
        mode = "C"
    else:
        raise ValueError(f"Unsupported Code 128 start code: {start}")

    out: list[str] = []
    for val in payload_codes:
        if mode == "C":
            if val == _CODE128_CODE_B:
                mode = "B"
            elif 0 <= val <= 99:
                out.append(f"{val:02d}")
            else:
                raise ValueError(f"Invalid Code C value: {val}")
        else:
            if val == _CODE128_CODE_C:
                mode = "C"
            elif 0 <= val <= 95:
                out.append(chr(val + 32))
            else:
                raise ValueError(f"Invalid Code B value: {val}")
    return "".join(out)


# ---------------------------------------------------------------------------
# QR Code (ISO/IEC 18004) — Byte Mode, Versions 1..6, ECC L/M/Q/H
# ---------------------------------------------------------------------------
# (data_codewords, ec_codewords_per_block, num_blocks, alignment_centers)
_QR_SPECS: dict[tuple[int, str], tuple[int, int, int, tuple[int, ...]]] = {
    (1, "L"): (19, 7, 1, ()),
    (1, "M"): (16, 10, 1, ()),
    (1, "Q"): (13, 13, 1, ()),
    (1, "H"): (9, 17, 1, ()),
    (2, "L"): (34, 10, 1, (6, 18)),
    (2, "M"): (28, 16, 1, (6, 18)),
    (2, "Q"): (22, 22, 1, (6, 18)),
    (2, "H"): (16, 28, 1, (6, 18)),
    (3, "L"): (55, 15, 1, (6, 22)),
    (3, "M"): (44, 26, 1, (6, 22)),
    (3, "Q"): (34, 18, 2, (6, 22)),
    (3, "H"): (26, 22, 2, (6, 22)),
    (4, "L"): (80, 20, 1, (6, 26)),
    (4, "M"): (64, 18, 2, (6, 26)),
    (4, "Q"): (48, 26, 2, (6, 26)),
    (4, "H"): (36, 16, 4, (6, 26)),
    (5, "L"): (108, 26, 1, (6, 30)),
    (5, "M"): (86, 24, 2, (6, 30)),
    (5, "Q"): (62, 18, 4, (6, 30)),  # Note: V5-Q is 2g1+2g2; handled by fallback below
    (5, "H"): (46, 22, 4, (6, 30)),  # Note: V5-H is 2g1+2g2
    (6, "L"): (136, 18, 2, (6, 34)),
    (6, "M"): (108, 16, 4, (6, 34)),
    (6, "Q"): (76, 24, 4, (6, 34)),
    (6, "H"): (60, 28, 4, (6, 34)),
}

# Exact block group layouts when blocks are not equal-sized:
# List of (num_blocks, data_codewords_per_block)
_QR_BLOCK_GROUPS: dict[tuple[int, str], list[tuple[int, int]]] = {
    (5, "Q"): [(2, 15), (2, 16)],
    (5, "H"): [(2, 11), (2, 12)],
}

_ECC_FORMAT_BITS = {"L": 0b01, "M": 0b00, "Q": 0b11, "H": 0b10}

# Build GF(256) exp/log tables with primitive polynomial x^8 + x^4 + x^3 + x^2 + 1 (0x11D)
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


def _rs_generator_poly(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        next_poly = [0] * (len(poly) + 1)
        root = _GF_EXP[i]
        for j, coef in enumerate(poly):
            next_poly[j] ^= coef
            next_poly[j + 1] ^= _gf_mul(coef, root)
        poly = next_poly
    return poly


def _rs_compute_ec(data: list[int], ec_len: int) -> list[int]:
    gen = _rs_generator_poly(ec_len)
    buf = list(data) + [0] * ec_len
    for i in range(len(data)):
        factor = buf[i]
        if factor != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], factor)
    return buf[len(data) :]


def _qr_choose_version(byte_len: int, ecc: str) -> int:
    for ver in range(1, 7):
        total_data, _, _, _ = _QR_SPECS[(ver, ecc)]
        # Byte mode indicator (4 bits) + char count (8 bits for V1-V9) + payload + terminator (up to 4)
        if 4 + 8 + byte_len * 8 <= total_data * 8:
            return ver
    raise ValueError(f"QR payload ({byte_len} bytes) exceeds Version 6 capacity at ECC-{ecc}.")


def _qr_encode_codewords(payload: bytes, ver: int, ecc: str) -> list[int]:
    total_data, ec_len, num_blocks, _ = _QR_SPECS[(ver, ecc)]
    bits: list[int] = []

    def push(val: int, nbits: int) -> None:
        for shift in range(nbits - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push(0b0100, 4)          # Byte mode indicator
    push(len(payload), 8)    # Character count (V1..V9)
    for b in payload:
        push(b, 8)
    # Terminator (up to 4 zero bits)
    max_bits = total_data * 8
    term = min(4, max_bits - len(bits))
    push(0, term)
    # Pad to byte boundary
    while len(bits) % 8 != 0:
        bits.append(0)
    data_cw = [0] * (len(bits) // 8)
    for i in range(len(data_cw)):
        val = 0
        for j in range(8):
            val = (val << 1) | bits[i * 8 + j]
        data_cw[i] = val
    # Pad alternating 0xEC / 0x11
    pad_bytes = (0xEC, 0x11)
    p_idx = 0
    while len(data_cw) < total_data:
        data_cw.append(pad_bytes[p_idx & 1])
        p_idx += 1

    groups = _QR_BLOCK_GROUPS.get((ver, ecc))
    if groups is None:
        per_block = total_data // num_blocks
        groups = [(num_blocks, per_block)]

    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    pos = 0
    for count, size in groups:
        for _ in range(count):
            blk = data_cw[pos : pos + size]
            pos += size
            data_blocks.append(blk)
            ec_blocks.append(_rs_compute_ec(blk, ec_len))

    # Interleave data then EC codewords
    interleaved: list[int] = []
    max_data = max(len(b) for b in data_blocks)
    for i in range(max_data):
        for blk in data_blocks:
            if i < len(blk):
                interleaved.append(blk[i])
    for i in range(ec_len):
        for blk in ec_blocks:
            interleaved.append(blk[i])
    return interleaved


def _qr_format_bits(ecc: str, mask: int) -> int:
    data = (_ECC_FORMAT_BITS[ecc] << 3) | (mask & 0x7)
    rem = data << 10
    gen = 0b10100110111
    for i in range(14, 9, -1):
        if (rem >> i) & 1:
            rem ^= gen << (i - 10)
    return ((data << 10) | rem) ^ 0b101010000010010


def _qr_init_matrix(ver: int, align_centers: tuple[int, ...]) -> tuple[list[list[bool]], list[list[bool]]]:
    dim = 17 + 4 * ver
    grid = [[False] * dim for _ in range(dim)]
    reserved = [[False] * dim for _ in range(dim)]

    def set_fn(r: int, c: int, val: bool) -> None:
        if 0 <= r < dim and 0 <= c < dim:
            grid[r][c] = val
            reserved[r][c] = True

    # Finder patterns + separators
    for fr, fc in ((0, 0), (0, dim - 7), (dim - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = fr + dr, fc + dc
                if 0 <= r < dim and 0 <= c < dim:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    if not in_outer:
                        set_fn(r, c, False)
                    else:
                        dark = dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                        set_fn(r, c, dark)

    # Timing patterns
    for i in range(8, dim - 8):
        set_fn(6, i, i % 2 == 0)
        set_fn(i, 6, i % 2 == 0)

    # Alignment patterns
    for ar in align_centers:
        for ac in align_centers:
            if (ar == 6 and ac == 6) or (ar == 6 and ac == align_centers[-1]) or (ar == align_centers[-1] and ac == 6):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dark = max(abs(dr), abs(dc)) in (0, 2)
                    set_fn(ar + dr, ac + dc, dark)

    # Dark module
    set_fn(4 * ver + 9, 8, True)

    # Reserve format info areas
    for i in range(9):
        reserved[8][i] = True
        reserved[i][8] = True
    for i in range(8):
        reserved[8][dim - 1 - i] = True
    for i in range(7):
        reserved[dim - 1 - i][8] = True

    return grid, reserved


def _qr_place_data(grid: list[list[bool]], reserved: list[list[bool]], codewords: list[int]) -> None:
    dim = len(grid)
    bit_stream: list[bool] = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            bit_stream.append(bool((cw >> shift) & 1))
    b_idx = 0
    col = dim - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        row_iter = range(dim - 1, -1, -1) if upward else range(dim)
        for row in row_iter:
            for c in (col, col - 1):
                if not reserved[row][c]:
                    grid[row][c] = bit_stream[b_idx] if b_idx < len(bit_stream) else False
                    b_idx += 1
        upward = not upward
        col -= 2


def _qr_mask_bit(mask: int, r: int, c: int) -> bool:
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
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _qr_write_format(grid: list[list[bool]], ecc: str, mask: int) -> None:
    dim = len(grid)
    fmt = _qr_format_bits(ecc, mask)
    bits = [(fmt >> i) & 1 for i in range(15)]
    # Top-left copy (MSB = bit 14 at (8,0) .. bit 0 at (0,8))
    tl_coords = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    for i, (r, c) in enumerate(tl_coords):
        grid[r][c] = bool(bits[14 - i])
    # Split copy (bottom-left vertical + top-right horizontal)
    for i in range(7):
        grid[dim - 1 - i][8] = bool(bits[14 - i])
    for i in range(8):
        grid[8][dim - 8 + i] = bool(bits[7 - i])


def _qr_penalty(grid: list[list[bool]]) -> int:
    dim = len(grid)
    score = 0

    # Rule 1: Runs of >= 5 identical modules in rows & columns
    for r in range(dim):
        run = 1
        prev = grid[r][0]
        for c in range(1, dim):
            if grid[r][c] == prev:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                prev = grid[r][c]
                run = 1
        if run >= 5:
            score += 3 + (run - 5)

    for c in range(dim):
        run = 1
        prev = grid[0][c]
        for r in range(1, dim):
            if grid[r][c] == prev:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                prev = grid[r][c]
                run = 1
        if run >= 5:
            score += 3 + (run - 5)

    # Rule 2: 2x2 solid blocks
    for r in range(dim - 1):
        for c in range(dim - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3

    # Rule 3: Finder-like 1:1:3:1:1 patterns with 4 light modules on either side
    p1 = (True, False, True, True, True, False, True, False, False, False, False)
    p2 = (False, False, False, False, True, False, True, True, True, False, True)
    for r in range(dim):
        row = grid[r]
        for c in range(dim - 10):
            seg = tuple(row[c : c + 11])
            if seg == p1 or seg == p2:
                score += 40
    for c in range(dim):
        for r in range(dim - 10):
            seg = tuple(grid[r + k][c] for k in range(11))
            if seg == p1 or seg == p2:
                score += 40

    # Rule 4: Balance of dark modules
    dark = sum(1 for r in range(dim) for c in range(dim) if grid[r][c])
    pct = (dark * 100) / (dim * dim)
    score += int(abs(pct - 50) // 5) * 10
    return score


def encode_qr_matrix(data: str, ecc: str = "M") -> list[list[bool]]:
    """Encode UTF-8 text into a QR Code boolean matrix (True = dark module)."""
    text = str(data or "")
    if not text:
        raise ValueError("QR payload must not be empty.")
    level = str(ecc or "M").strip().upper()
    if level not in _ECC_FORMAT_BITS:
        level = "M"
    payload = text.encode("utf-8")
    ver = _qr_choose_version(len(payload), level)
    _, _, _, align = _QR_SPECS[(ver, level)]
    codewords = _qr_encode_codewords(payload, ver, level)
    base_grid, reserved = _qr_init_matrix(ver, align)
    _qr_place_data(base_grid, reserved, codewords)

    best_grid: list[list[bool]] | None = None
    best_score = 10**9
    dim = len(base_grid)
    for mask in range(8):
        cand = [row[:] for row in base_grid]
        for r in range(dim):
            for c in range(dim):
                if not reserved[r][c] and _qr_mask_bit(mask, r, c):
                    cand[r][c] = not cand[r][c]
        _qr_write_format(cand, level, mask)
        pen = _qr_penalty(cand)
        if pen < best_score:
            best_score = pen
            best_grid = cand

    assert best_grid is not None
    return best_grid
