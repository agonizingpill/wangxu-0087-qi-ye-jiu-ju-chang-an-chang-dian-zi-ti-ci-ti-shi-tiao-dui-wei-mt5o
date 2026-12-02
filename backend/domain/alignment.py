"""Minimum-cost monotonic mappings between cue and screen mark sequences.

A tie can leave several monotonic paths with the same minimum cost. The stage
manager only signs when *every* minimum-cost path satisfies the original
tolerances, so all of them are enumerated instead of keeping a single parent.
When a technician calibrates a cue point against an observed point, the search
is restricted to paths that pass through that exact pair; the tolerances
themselves never change.
"""
from statistics import median

DIAGONAL = (-1, -1)
OFF_DIAGONAL_PENALTY = .12
# Ties fan out exponentially; stop enumerating once this many minimum paths
# exist. A path family that large is ambiguous and must be calibrated on site.
PATH_LIMIT = 512
# Costs are sums of the same terms, so a small relative epsilon is enough to
# treat mathematically equal floats as a tie.
EPSILON = 1e-12


def _sample_cost(reference, replay, i, j):
    span_a = reference[i]["ms"] - reference[0]["ms"]
    span_b = replay[j]["ms"] - replay[0]["ms"]
    return (abs(reference[i]["intensity"] - replay[j]["intensity"])
            + min(abs(span_a - span_b) / 1200, 1) * .35)


def _dynamic_program(reference, replay, *, i_lo=0, i_hi=None, j_lo=0, j_hi=None,
                     start=(0, 0), base=None):
    """Cost table and predecessor fan-out over an inclusive cell rectangle.

    ``base`` seeds the cost of ``start`` (used for the suffix after a pinned
    pair). Cells outside the rectangle stay infinite.
    """
    n, m = len(reference), len(replay)
    i_hi = n - 1 if i_hi is None else i_hi
    j_hi = m - 1 if j_hi is None else j_hi
    table = [[float("inf")] * m for _ in range(n)]
    parents = {}
    table[start[0]][start[1]] = 0.0 if base is None else base
    for i in range(i_lo, i_hi + 1):
        for j in range(j_lo, j_hi + 1):
            if (i, j) == start:
                continue
            candidates = []
            for step in (DIAGONAL, (-1, 0), (0, -1)):
                prev = (i + step[0], j + step[1])
                if prev[0] < i_lo or prev[1] < j_lo:
                    continue
                penalty = 0 if step == DIAGONAL else OFF_DIAGONAL_PENALTY
                candidates.append((prev, table[prev[0]][prev[1]] + penalty))
            cheapest = min(cost for _prev, cost in candidates)
            parents[i, j] = [prev for prev, cost in candidates
                             if cost <= cheapest + EPSILON]
            table[i][j] = cheapest + _sample_cost(reference, replay, i, j)
    return table, parents


def _walk_back(parents, start, stop=(0, 0), limit=None):
    """Enumerate every minimum-cost path from ``start`` back to ``stop``."""
    if limit is None:
        limit = PATH_LIMIT
    paths = []
    stack = [(start, [start])]
    while stack:
        cell, trail = stack.pop()
        if cell == stop:
            paths.append(trail)
            if len(paths) >= limit:
                return paths, True
            continue
        for earlier in parents.get(cell, []):
            stack.append((earlier, trail + [earlier]))
    return paths, False


def _path_metrics(reference, replay, forward_cells, table):
    ordered = list(forward_cells)
    mapping = [[i, j, replay[j]["ms"] - reference[i]["ms"]] for i, j in ordered]
    lags = [item[2] for item in mapping]
    estimated = median(lags)
    return {
        "average_cost": table[ordered[-1][0]][ordered[-1][1]] / len(mapping),
        "median_lag_ms": estimated,
        "maximum_jitter_ms": max(abs(actual - estimated) for actual in lags),
        "mapping": mapping,
    }


def warp(reference, replay, pin=None):
    """Return every minimum-cost monotonic path, optionally pinned to one pair.

    ``pin`` is a zero-based ``(reference_index, replay_index)`` pair. When set,
    only paths passing through that pair are considered and the minimum cost is
    taken among those paths.
    """
    n, m = len(reference), len(replay)
    if not reference or not replay:
        raise ValueError("Both mark sequences need at least one mark")
    if pin is not None:
        ref_index, replay_index = pin
        if not 0 <= ref_index < n or not 0 <= replay_index < m:
            raise ValueError("Calibration point is outside the mark sequences")
        prefix_table, prefix_parents = _dynamic_program(
            reference, replay, i_hi=ref_index, j_hi=replay_index)
        pin_cost = prefix_table[ref_index][replay_index]
        if not pin_cost < float("inf"):
            raise ValueError("Calibration point cannot be reached")
        suffix_table, suffix_parents = _dynamic_program(
            reference, replay, i_lo=ref_index, j_lo=replay_index,
            start=(ref_index, replay_index), base=pin_cost)
        table = suffix_table
        end = (n - 1, m - 1)
        prefix_paths, prefix_full = _walk_back(
            prefix_parents, (ref_index, replay_index))
        suffix_paths, suffix_full = _walk_back(
            suffix_parents, end, stop=(ref_index, replay_index))
        # Truncation flags are the primary guard; the product check catches a
        # combinatorial explosion whose halves each stay under their own cap.
        if prefix_full or suffix_full or len(prefix_paths) * len(suffix_paths) > PATH_LIMIT:
            raise RuntimeError("Too many tied minimum paths; recalibrate on site")
        combinations = []
        for head in prefix_paths:  # reversed: pin first, start cell last
            for tail in suffix_paths:  # reversed: end first, pin last
                # Each piece contains the pinned cell; keep exactly one copy.
                combinations.append(list(reversed(head)) + list(reversed(tail))[1:])
        cells_by_path = combinations
        minimum_cost = table[n - 1][m - 1]
    else:
        table, parents = _dynamic_program(reference, replay)
        minimum_cost = table[n - 1][m - 1]
        cells_by_path, truncated = _walk_back(parents, (n - 1, m - 1))
        if truncated:
            raise RuntimeError("Too many tied minimum paths; recalibrate on site")
        cells_by_path = [list(reversed(cells)) for cells in cells_by_path]

    paths = [_path_metrics(reference, replay, cells, table) for cells in cells_by_path]
    return {
        "minimum_cost": minimum_cost,
        "tied_path_count": len(paths),
        "has_tie": len(paths) > 1,
        "pin": list(pin) if pin is not None else None,
        "paths": paths,
    }
