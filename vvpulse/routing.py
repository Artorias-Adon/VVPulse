"""Orthogonal device links. Geometry is derived from card centres and never saved."""

from bisect import bisect_left
from collections import Counter, defaultdict
from math import copysign, floor

# The Designer and Studio both use 170 x 80 cards. Reserve clearance for bends.
HALF_W, HALF_H = 85, 40
PAD = 9


class _Index:
    """Two sets of sorted strips avoid scanning every card for every segment."""

    def __init__(self, nodes):
        self.rows, self.cols = defaultdict(list), defaultdict(list)
        for node in nodes:
            self.rows[floor(node.y / 100)].append((node.x, node.y, node.id))
            self.cols[floor(node.x / 200)].append((node.y, node.x, node.id))
        for strip in (self.rows, self.cols):
            for values in strip.values():
                values.sort()

    def blocked(self, a, b, skip):
        if a[0] == b[0]:
            u, v, c = a[1], b[1], a[0]
            bins, step, radius, depth = self.cols, 200, HALF_W + PAD, HALF_H + PAD
        else:
            u, v, c = a[0], b[0], a[1]
            bins, step, radius, depth = self.rows, 100, HALF_H + PAD, HALF_W + PAD
        left, right = min(u, v) - depth, max(u, v) + depth
        for bucket in range(floor((c-radius)/step), floor((c+radius)/step) + 1):
            strip = bins.get(bucket, ())
            i = bisect_left(strip, (left,))
            while i < len(strip) and strip[i][0] <= right:
                _, center, key = strip[i]
                if key not in skip and abs(center - c) < radius:
                    return True
                i += 1
        return False


def _paths(a, b, lane, loop):
    x, y = a
    u, v = b
    dx, dy = u - x, v - y
    if loop:
        gap = 32 + lane * 27
        for side in (-1, 1):
            edge = y + side * HALF_H
            turn = edge + side * gap
            yield ((x-35, edge), (x-35, turn), (x+35, turn), (x+35, edge))
        return

    # Parallel and reverse edges share an unordered pair and occupy distinct lanes.
    offset = lane * 24
    sx, sy = copysign(1, dx), copysign(1, dy)
    ox, oy = max(-60, min(60, offset)), max(-26, min(26, offset))
    left, right = x + sx*HALF_W, u - sx*HALF_W
    top, bottom = y + sy*HALF_H, v - sy*HALF_H
    wide, tall = abs(dx) > 2*HALF_W + 16, abs(dy) > 2*HALF_H + 16
    if wide and abs(offset) <= 26:
        if dy == 0:
            yield ((left, y+oy), (right, y+oy))
        else:
            mid = x/2 + u/2
            yield ((left, y+oy), (mid, y+oy), (mid, v+oy), (right, v+oy))
    if tall and abs(offset) <= 60:
        if dx == 0:
            yield ((x+ox, top), (u+ox, bottom))
        else:
            mid = y/2 + v/2
            yield ((x+ox, top), (x+ox, mid), (u+ox, mid), (u+ox, bottom))
    if abs(dx) >= HALF_W+18+abs(ox) and abs(dy) >= HALF_H+18+abs(oy):
        yield ((left, y+oy), (u+ox, y+oy), (u+ox, bottom))
        yield ((x+ox, top), (x+ox, v+oy), (right, v+oy))

    # Route long returns and bypasses around intermediate cards.
    gap = 30 + abs(offset)
    for side in ((-1, 1) if lane <= 0 else (1, -1)):
        if abs(dx) >= 18:
            row = (min(y, v) if side < 0 else max(y, v)) + side * (HALF_H + gap)
            yield ((x+ox, y+side*HALF_H), (x+ox, row), (u+ox, row), (u+ox, v+side*HALF_H))
        if abs(dy) >= 18:
            col = (min(x, u) if side < 0 else max(x, u)) + side * (HALF_W + gap)
            yield ((x+side*HALF_W, y+oy), (col, y+oy), (col, v+oy), (u+side*HALF_W, v+oy))
    if wide and tall:
        # A bend close to each endpoint can bypass obstacles in both axes.
        for exit_x in (left + sx*32, right - sx*32):
            for exit_y in (top + sy*30, bottom - sy*30):
                yield ((left, y+oy), (exit_x, y+oy), (exit_x, exit_y), (u+ox, exit_y), (u+ox, bottom))
    if abs(dx) < 18 and abs(dy) < 18:
        yield ((x-35, y-40), (x-35, y-40-gap), (u+35, y-40-gap), (u+35, v-40))


def _length(a, b):
    return abs(a[0]-b[0]) + abs(a[1]-b[1])


def _lane_key(a, b):
    # Penalize shared stems and arrowheads without quadratic wire comparisons.
    return (a, 0 if a[1] == b[1] else 1)


def _best(index, tracks, pair, candidates):
    best, chosen = None, None
    for route in candidates:
        cost = 18 * (len(route) - 2)
        for a, b in zip(route, route[1:]):
            cost += _length(a, b)
            cost += 70 * (tracks[_lane_key(a, b)] + tracks[_lane_key(b, a)])
        score = (any(index.blocked(a, b, pair) for a, b in zip(route, route[1:])), cost)
        if best is None or score < best:
            best, chosen = score, route
            if len(route) == 2 and not score[0] and cost == _length(*route):
                break
    return chosen


def routes(project):
    """Select among a bounded set of alternatives per wire, in document order."""
    index = _Index(project.nodes)
    centers = {node.id: (node.x, node.y) for node in project.nodes}
    pairs = [tuple(sorted((edge.source, edge.target))) for edge in project.links]
    counts, order, tracks = Counter(pairs), Counter(), Counter()
    for edge, pair in zip(project.links, pairs):
        loop = edge.source == edge.target
        lane = order[pair] if loop else order[pair] - (counts[pair]-1) / 2
        order[pair] += 1
        options = _paths(centers[edge.source], centers[edge.target], lane, loop)
        points = _best(index, tracks, pair, options)
        for a, b in zip(points, points[1:]):
            tracks[_lane_key(a, b)] += 1
            tracks[_lane_key(b, a)] += 1
        yield points


def label_position(points):
    """Centre labels on one straight section, with room for the arrow and corners."""
    a, b = max(zip(points, points[1:]), key=lambda pair: _length(*pair))
    width = _length(a, b) - 32 if a[1] == b[1] else 120
    return (a[0]/2+b[0]/2, a[1]/2+b[1]/2), max(0, min(128, width))
