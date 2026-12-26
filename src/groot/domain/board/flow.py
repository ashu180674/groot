"""Where the boxes of a flow stand: in layers, each after everything that leads to it."""

from collections.abc import Mapping, Sequence

# How often the order inside the layers is improved. More changes next to nothing.
SWEEPS = 4


def placed(count: int, edges: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """A layer and a slot in it for each of `count` boxes."""
    onward = _without_loops(count, edges)
    before: dict[int, list[int]] = {node: [] for node in range(count)}
    after: dict[int, list[int]] = {node: [] for node in range(count)}
    for start, end in onward:
        after[start].append(end)
        before[end].append(start)
    layer = _layers(count, before, after)
    rows: list[list[int]] = [[] for _ in range(max(layer, default=0) + 1)]
    for node in range(count):
        rows[layer[node]].append(node)
    for sweep in range(SWEEPS):
        down = sweep % 2 == 0
        for row in rows if down else reversed(rows):
            _untangle(row, before if down else after, rows, layer)
    slot = {node: index for row in rows for index, node in enumerate(row)}
    return [(layer[node], slot[node]) for node in range(count)]


def _without_loops(count: int, edges: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """The arrows but for those that lead back, so that every box has a place."""
    out: dict[int, list[int]] = {node: [] for node in range(count)}
    for start, end in edges:
        if start != end and end not in out[start]:
            out[start].append(end)
    kept: list[tuple[int, int]] = []
    done: set[int] = set()
    for root in range(count):
        if root in done:
            continue
        path, open_ = [(root, iter(out[root]))], {root}
        while path:
            node, ahead = path[-1]
            following = next(ahead, None)
            if following is None:
                path.pop()
                open_.discard(node)
                done.add(node)
            elif following not in open_:
                kept.append((node, following))
                if following not in done:
                    path.append((following, iter(out[following])))
                    open_.add(following)
    return kept


def _layers(
    count: int, before: Mapping[int, list[int]], after: Mapping[int, list[int]]
) -> list[int]:
    layer, waits = [0] * count, [len(before[node]) for node in range(count)]
    ready = [node for node in range(count) if not waits[node]]
    for node in ready:  # grows as it goes
        for following in after[node]:
            layer[following] = max(layer[following], layer[node] + 1)
            waits[following] -= 1
            if not waits[following]:
                ready.append(following)
    return layer


def _untangle(
    row: list[int],
    beside: Mapping[int, list[int]],
    rows: Sequence[Sequence[int]],
    layer: Sequence[int],
) -> None:
    """Puts each box of a layer near those it is joined to, so fewer arrows cross."""
    place = {
        node: index / max(1, len(other) - 1) if len(other) > 1 else 0.5
        for other in rows
        for index, node in enumerate(other)
    }

    def middle(node: int) -> float:
        near = [place[other] for other in beside[node]]
        return sum(near) / len(near) if near else place[node]

    row.sort(key=middle)
