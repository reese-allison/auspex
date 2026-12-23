#!/usr/bin/env python3
"""Render a small graph (DAG, dependency graph, state machine, protocol topology) as a
self-contained inline <figure><svg>, with counterexample nodes/edges highlighted.

Input JSON (file path or "-" for stdin):
{
  "title": "Graph 1 -> 3 with 2 workers",          # figcaption + aria-label (one claim)
  "direction": "LR",                                # "LR" (default) or "TB"
  "nodes": [{"id": "1", "label": "step 1", "note": "Running"}, ...],   # label/note optional
  "edges": [{"from": "1", "to": "3", "label": "depends on"}, ...],     # label optional
  "highlight": {"nodes": ["3"], "edges": [["1", "3"]]},                # the counterexample
  "steps": {"1": 1, "3": 2}                          # optional: badge = trace step number
}

Layout: layered (longest path from sources, cycles broken by DFS back edges, one
barycenter pass to reduce crossings). Back edges are drawn as curves. Colors use
currentColor plus CSS variables --fv-bad / --fv-muted with safe fallbacks, so the
figure works in light and dark themes. Output: HTML fragment on stdout.

Usage: graph_svg.py graph.json > graph.html

Exit code: 0, or 2 when the input can't be read or doesn't describe a graph.
"""
from __future__ import annotations

import html
import json
import sys
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

NODE_W, NODE_H, GAP_MAJOR, GAP_MINOR, PAD, MARGIN = 132, 46, 84, 26, 24, 40
FOOTER = 30          # room under a top-to-bottom graph
SELF_LOOP = 34       # how far a self loop rises above its node
SHORT_BOW = 46       # how far an edge inside one layer bends
MIN_WIDTH = 560      # the widest minimum width, in px
BAD = "var(--fv-bad, #c0392b)"
BAD_SOFT = "var(--fv-bad-soft, rgba(192,57,43,.12))"
MUTED = "var(--fv-muted, currentColor)"
UNPLACED = 1e9       # sorts nodes with no earlier neighbour last

PAIR = 2
Pair = tuple[str, str]
Point = tuple[float, float]


class GraphError(Exception):
    """The input doesn't describe a graph: exit 2 with this message."""


@dataclass(frozen=True)
class Node:
    id: str
    label: str
    note: str = ""


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    label: str = ""

    @property
    def pair(self) -> Pair:
        return self.source, self.target


@dataclass(frozen=True)
class Graph:
    nodes: Sequence[Node]
    edges: Sequence[Edge] = ()
    title: str = "Graph"
    left_to_right: bool = True
    bad_nodes: frozenset[str] = frozenset()
    bad_edges: frozenset[Pair] = frozenset()
    steps: dict[str, str] = field(default_factory=dict)


# --------------------------------------------------------------------------- reading the input
def objects(value: object, what: str) -> list[dict[str, object]]:
    if isinstance(value, list) and all(isinstance(x, dict) for x in value):
        return value
    raise GraphError(f"{what} must be a list of JSON objects")


def section(doc: dict[str, object], key: str) -> dict[str, object]:
    value = doc.get(key, {})
    if isinstance(value, dict):
        return value
    raise GraphError(f"\"{key}\" must be a JSON object")


def items(value: object, what: str) -> list[object]:
    if isinstance(value, list):
        return value
    raise GraphError(f"{what} must be a list")


def required(entry: dict[str, object], key: str, what: str) -> str:
    if key not in entry:
        raise GraphError(f"each {what} needs \"{key}\"")
    return str(entry[key])


def as_pair(value: object) -> Pair:
    if isinstance(value, list) and len(value) == PAIR:
        return str(value[0]), str(value[1])
    raise GraphError("each highlighted edge must be a [from, to] pair")


def read_graph(doc: object) -> Graph:
    if not isinstance(doc, dict):
        raise GraphError("the input must be a JSON object")
    nodes = [Node(required(n, "id", "node"), str(n.get("label", n.get("id"))), str(n.get("note", "")))
             for n in objects(doc.get("nodes"), "\"nodes\"")]
    edges = [Edge(required(e, "from", "edge"), required(e, "to", "edge"), str(e.get("label", "")))
             for e in objects(doc.get("edges", []), "\"edges\"")]
    if not nodes:
        raise GraphError("the graph has no nodes")
    known = {n.id for n in nodes}
    unknown = sorted({end for e in edges for end in e.pair if end not in known})
    if unknown:
        raise GraphError(f"an edge names {', '.join(unknown)}, which \"nodes\" doesn't list")
    highlight = section(doc, "highlight")
    return Graph(
        nodes, edges, str(doc.get("title", "Graph")), str(doc.get("direction", "LR")).upper() != "TB",
        frozenset(map(str, items(highlight.get("nodes", []), "highlighted nodes"))),
        frozenset(map(as_pair, items(highlight.get("edges", []), "highlighted edges"))),
        {str(k): str(v) for k, v in section(doc, "steps").items()},
    )


# --------------------------------------------------------------------------- layout
def back_edges(ids: Sequence[str], edges: Sequence[Pair]) -> set[Pair]:
    """The edges that close a cycle, found by a depth-first walk."""
    successors = defaultdict(list)
    for a, b in edges:
        successors[a].append(b)
    open_, done, back = set(), set(), set()

    def visit(node: str) -> None:
        open_.add(node)
        for following in successors[node]:
            if following in open_:
                back.add((node, following))
            elif following not in done:
                visit(following)
        open_.discard(node)
        done.add(node)

    for node in ids:
        if node not in done:
            visit(node)
    return back


def layers_of(ids: Sequence[str], edges: Sequence[Pair]) -> tuple[dict[str, int], set[Pair]]:
    """Each node's layer (its longest path from a source) and the edges that close a cycle."""
    back = back_edges(ids, edges)
    forward = [(a, b) for a, b in edges if (a, b) not in back and a != b]
    layer = dict.fromkeys(ids, 0)
    for _ in ids:  # longest path relaxation on the DAG part
        for a, b in forward:
            layer[b] = max(layer[b], layer[a] + 1)
    return layer, back


def order_layers(layer: dict[str, int], edges: Sequence[Pair]) -> tuple[dict[int, int], dict[str, int]]:
    """How many nodes each layer has, and each node's place in its layer.

    One pass that puts a node near the average place of the nodes before it, to cut crossings.
    """
    rows = defaultdict(list)
    for node, depth in layer.items():
        rows[depth].append(node)
    place: dict[str, int] = {}

    def average(node: str) -> float:
        before = [place[a] for a, b in edges if b == node and a in place]
        return sum(before) / len(before) if before else UNPLACED

    for depth in sorted(rows):
        ordered = sorted(rows[depth], key=average) if depth else rows[depth]
        place.update({node: i for i, node in enumerate(ordered)})
    return {depth: len(row) for depth, row in rows.items()}, place


class Layout:
    """Where every node goes and how every edge runs. "Major" is the direction the graph reads in."""

    def __init__(self, graph: Graph) -> None:
        self.lr = graph.left_to_right
        pairs = [e.pair for e in graph.edges]
        self.layer, self.back = layers_of([n.id for n in graph.nodes], pairs)
        self.counts, self.place = order_layers(self.layer, pairs)
        self.widest = max(self.counts.values())
        layers = max(self.counts) + 1
        across, along = (NODE_H, NODE_W) if self.lr else (NODE_W, NODE_H)
        major = PAD * 2 + layers * along + (layers - 1) * GAP_MAJOR
        minor = PAD * 2 + 2 * MARGIN + self.widest * across + (self.widest - 1) * GAP_MINOR
        self.minor_size = minor
        self.width, self.height = (major, minor) if self.lr else (minor, major + FOOTER)

    def corner(self, node: str) -> Point:
        """The top left corner of a node."""
        depth = self.layer[node]
        across, along = (NODE_H, NODE_W) if self.lr else (NODE_W, NODE_H)
        offset = (self.widest - self.counts[depth]) / 2
        major = PAD + depth * (along + GAP_MAJOR)
        minor = PAD + MARGIN + (self.place[node] + offset) * (across + GAP_MINOR)
        return (major, minor) if self.lr else (minor, major)

    def anchor(self, node: str, toward: str) -> Point:
        """Where an edge to `toward` leaves the node: the side that faces it."""
        x, y = self.corner(node)
        tx, ty = self.corner(toward)
        side = x + NODE_W if tx > x else x
        end = y + NODE_H if ty > y else y
        if (tx != x) if self.lr else (ty == y):
            return side, y + NODE_H / 2
        return x + NODE_W / 2, end

    def edge(self, a: str, b: str) -> tuple[str, Point]:
        """The SVG path of an edge and the place for its label."""
        if a == b:
            return self.self_loop(a)
        (x1, y1), (x2, y2) = self.anchor(a, b), self.anchor(b, a)
        if (a, b) not in self.back and abs(self.layer[b] - self.layer[a]) == 1:
            return f"M{x1},{y1} L{x2},{y2}", ((x1 + x2) / 2, (y1 + y2) / 2 - 6)
        middle = (y1 + y2) / 2 if self.lr else (x1 + x2) / 2
        bow = self.bow(a, b, middle)
        if self.lr:
            control, label = ((x1 + x2) / 2, 2 * bow - middle), ((x1 + x2) / 2, bow - 4)
        else:
            control, label = (2 * bow - middle, (y1 + y2) / 2), (bow, (y1 + y2) / 2)
        return f"M{x1},{y1} Q{control[0]},{control[1]} {x2},{y2}", label

    def bow(self, a: str, b: str, middle: float) -> float:
        """How far out to bend an edge, on the minor axis, so it goes around the layers between."""
        back = (a, b) in self.back
        if not back and abs(self.layer[b] - self.layer[a]) <= 1:
            return middle + SHORT_BOW
        first, last = PAD + MARGIN, self.minor_size - PAD - MARGIN
        near_top = (middle < (first + last) / 2) != back  # back edges use the other side
        return first - MARGIN * 0.7 if near_top else last + MARGIN * 0.7

    def self_loop(self, node: str) -> tuple[str, Point]:
        x, y = self.corner(node)
        right, left, top = x + NODE_W * 0.65, x + NODE_W * 0.35, y - SELF_LOOP
        return f"M{right},{y} C{right},{top} {left},{top} {left},{y}", (x + NODE_W / 2, y - 30)


# --------------------------------------------------------------------------- drawing
def arrow(name: str, fill: str) -> str:
    return (f'<marker id="{name}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
            f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{fill}"/></marker>')


def draw_edge(edge: Edge, layout: Layout, *, bad: bool) -> list[str]:
    path, (lx, ly) = layout.edge(*edge.pair)
    dash = ' stroke-dasharray="5 4"' if edge.pair in layout.back else ""
    marker = "fv-arrow-bad" if bad else "fv-arrow"
    out = [(f'<path d="{path}" fill="none" stroke="{BAD if bad else "currentColor"}" '
           f'stroke-width="{2.4 if bad else 1.4}"{dash} marker-end="url(#{marker})"/>')]
    if edge.label:
        out.append(f'<text x="{lx:.0f}" y="{ly:.0f}" text-anchor="middle" font-size="11" '
                   f'fill="{BAD if bad else MUTED}" paint-order="stroke" stroke="var(--fv-bg, Canvas)" '
                   f'stroke-width="5" stroke-linejoin="round">{html.escape(edge.label)}</text>')
    return out


def draw_node(node: Node, corner: Point, step: str | None, *, bad: bool) -> list[str]:
    x, y = corner
    middle = x + NODE_W / 2
    out = [(f'<rect x="{x}" y="{y}" width="{NODE_W}" height="{NODE_H}" rx="6" '
           f'fill="{BAD_SOFT if bad else "none"}" stroke="{BAD if bad else "currentColor"}" '
           f'stroke-width="{2.2 if bad else 1.3}"/>'),
           (f'<text x="{middle}" y="{y + NODE_H / 2 + (-3 if node.note else 4)}" text-anchor="middle" '
           f'font-size="13" font-weight="600" fill="currentColor">{html.escape(node.label)}</text>')]
    if node.note:
        out.append(f'<text x="{middle}" y="{y + NODE_H / 2 + 13}" text-anchor="middle" font-size="11" '
                   f'fill="{BAD if bad else MUTED}">{html.escape(node.note)}</text>')
    if step is not None:
        out += [f'<circle cx="{x + NODE_W - 2}" cy="{y + 2}" r="10" fill="{BAD}"/>',
                (f'<text x="{x + NODE_W - 2}" y="{y + 6}" text-anchor="middle" font-size="11" '
                f'font-weight="700" fill="#fff">{html.escape(step)}</text>')]
    return out


def render(graph: Graph) -> str:
    layout = Layout(graph)
    title = html.escape(graph.title)
    out = [
        '<figure class="fv-graph" style="margin:0;overflow-x:auto">',
        (f'<svg viewBox="0 0 {layout.width} {layout.height}" role="img" aria-label="{title}" '
        f'style="max-width:100%;height:auto;min-width:{min(layout.width, MIN_WIDTH)}px;color:inherit;'
        'font-family:inherit">'),
        f'<defs>{arrow("fv-arrow", "currentColor")}{arrow("fv-arrow-bad", BAD)}</defs>',
    ]
    for edge in graph.edges:
        out += draw_edge(edge, layout, bad=edge.pair in graph.bad_edges)
    for node in graph.nodes:
        out += draw_node(node, layout.corner(node.id), graph.steps.get(node.id),
                         bad=node.id in graph.bad_nodes)
    return "\n".join([*out, "</svg>", f"<figcaption>{title}</figcaption></figure>"])


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        text = sys.stdin.read() if argv[0] == "-" else Path(argv[0]).read_text(encoding="utf-8")
        figure = render(read_graph(json.loads(text)))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, GraphError) as e:
        print(f"error: {argv[0]}: {e}", file=sys.stderr)
        return 2
    # Character references keep the output plain ASCII, so no console code page can spoil it.
    print(figure.encode("ascii", "xmlcharrefreplace").decode("ascii"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
