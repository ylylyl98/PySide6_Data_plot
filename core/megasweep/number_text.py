"""Rows of numbers as text, many at once.

The text of each number is that of ``numpy.float32``: the shortest one that gives back the same single-precision
number. NumPy writes them one by one. Here whole arrays are written with integer arithmetic, and only the numbers
that this cannot decide for certain are left to NumPy.
"""
from __future__ import annotations

import numpy as np

_TENS = 10. ** np.arange(0, 17)
_TENS_FROM_LEAST = np.array([1e-3, 1e-2, 1e-1, 1., 1e1, 1e2, 1e3, 1e4, 1e5])
_WHOLE_TENS = 10 ** np.arange(0, 17, dtype=np.int64)
_LEAST, _MOST = 1e-3, 1e6   # Outside of this NumPy writes the number.
_BLOCK = 1 << 15   # Numbers written together. Their arrays stay in the cache of the processor.


def _rounded(size, half, exponent, count):
    """These numbers with so many digits: (digits, decimals, whether it is the same number, whether that is certain)."""
    places = count - 1 - exponent
    scale = _TENS[places]
    exact = size * scale
    digits = np.rint(exact)
    off = np.abs(digits / scale - size) / half
    # Too close to a tie, or to the middle between two numbers, for this arithmetic.
    certain = (np.abs(np.abs(exact - digits) - .5) > 1e-5) & (np.abs(off - 1) > 1e-5)
    return digits, places, off < 1, certain


def _shortest(size):
    """(digits, number of decimals, whether they are certain) of positive single-precision numbers in the range above."""
    single = size.astype(np.float32)
    exponent = np.searchsorted(_TENS_FROM_LEAST, size, side='right') - 4   # -3 for 0.001 to 0.01
    half = np.spacing(single).astype(float) / 2   # Half of the way to the next number.
    digits, decimals, same, certain = _rounded(size, half, exponent, 8)
    # Nine digits are always enough. Fewer than eight are tried where eight are.
    more, fewer = np.flatnonzero(~same), np.flatnonzero(same)
    if more.size:
        digits[more], decimals[more], _, sure = _rounded(size[more], half[more], exponent[more], 9)
        certain[more] &= sure
    for count in (7, 6):
        if not fewer.size: break
        some, places, same, sure = _rounded(size[fewer], half[fewer], exponent[fewer], count)
        certain[fewer] &= sure
        fewer = fewer[same]
        digits[fewer], decimals[fewer] = some[same], places[same]
    # Below a power of two the numbers are closer.
    certain &= np.frexp(single)[0] != .5
    return digits.astype(np.int64), decimals, certain, fewer


def _write(values, ends):
    """The bytes of these numbers, each with its own end, a comma or a line feed."""
    size = np.abs(values.astype(float))
    whole = np.floor(size)
    plain = (size < _MOST) & (whole == size)
    fit = plain | (size >= _LEAST) & (size < _MOST)   # False for NaN.
    front, behind, decimals = np.where(fit, whole, 0).astype(np.int64), np.zeros(size.shape, np.int64), np.ones(size.shape, np.int64)
    rest = np.flatnonzero(fit & ~plain)
    if rest.size:
        digits, places, certain, short = _shortest(size[rest])
        # Six digits can end with zeros, more cannot.
        while (short := short[(places[short] > 1) & (digits[short] % 10 == 0)]).size:
            digits[short] //= 10
            places[short] -= 1
        certain &= places > 0
        fit[rest] = certain
        rest, digits, places = rest[certain], digits[certain], places[certain]
        front[rest] = digits // _WHOLE_TENS[places]
        behind[rest], decimals[rest] = digits - front[rest] * _WHOLE_TENS[places], places
    left = max(1, len(str(int(front.max(initial=0)))))
    right = int(decimals.max(initial=1))
    others = np.flatnonzero(~fit)
    if others.size > values.size // 20: return _by_numpy(values, ends)
    written = [str(value).encode() for value in values[others]]
    right = max(right, *(len(text) - left - 2 for text in written)) if written else right
    # Sign, front, point, decimals, end. What a number does not need stays zero and is dropped at last.
    cells = np.zeros((left + right + 3, values.size), np.uint8)
    cells[0] = np.where(np.signbit(values), 45, 0)
    more = front.astype(np.uint32)
    for column in range(left, 0, -1):
        digit = more
        more = more // 10
        cells[column] = digit - 10 * more + 48
        if column < left: cells[column][digit == 0] = 0
    cells[left + 1] = 46
    # All numbers get the same number of decimals. Those behind the last one of each are taken away.
    behind *= _WHOLE_TENS[right - decimals]
    if right <= 9: behind = behind.astype(np.uint32)
    for column in range(right, 0, -1):
        digit = behind
        behind = behind // 10
        cells[left + 1 + column] = digit - 10 * behind + 48
        if column > 1: cells[left + 1 + column][decimals < column] = 0
    cells[-1] = ends
    for index, text in zip(others, written):
        cells[:-1, index] = 0
        cells[:len(text), index] = np.frombuffer(text, np.uint8)
    return cells.T.tobytes().translate(None, b'\0')


def _by_numpy(values, ends):
    return ''.join(text + chr(end) for text, end in zip(values.astype('U').tolist(), ends.tolist())).encode('ascii')


def text_rows(values):
    """``[','.join(row) for row in numpy.asarray(values, numpy.float32).astype('U')]``, only faster."""
    values = np.asarray(values, np.float32)
    rows, columns = values.shape
    if not values.size: return [''] * rows
    step = max(1, _BLOCK // columns)
    parts = []
    ends = np.full(columns, 44, np.uint8)
    ends[-1] = 10
    for start in range(0, rows, step):
        part = values[start:start + step]
        parts.append(_write(part.ravel(), np.tile(ends, len(part))))
    return b''.join(parts).decode('ascii').split('\n')[:-1]
