from __future__ import annotations

import difflib
import json
from collections import defaultdict, deque
from functools import lru_cache

import tiktoken

from .graph import Graph, symbol_id

ENCODING = "o200k_base"


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@lru_cache
def tokenizer():
    return tiktoken.get_encoding(ENCODING)


def token_count(value):
    return len(tokenizer().encode_ordinary(compact(value)))


def source_lines(source):
    return source.decode("utf-8", errors="replace").splitlines()


class Comparison:
    def __init__(self, before, after):
        self.before, self.after = before, after
        self.old, self.new = Graph(before), Graph(after)
        self.nodes = self.old.nodes | self.new.nodes
        self.edges = self.old.edges | self.new.edges
        self.forward, self.reverse = defaultdict(set), defaultdict(set)
        for caller, target, _ in self.edges:
            self.forward[caller].add(target)
            self.reverse[target].add(caller)
        self.changes = []
        self.seeds = set()
        self.changed_symbols = defaultdict(list)
        self.skipped_changes = sorted(set(before.stats["skipped"]) | set(after.stats["skipped"]))
        for path in sorted(before.files.keys() | after.files.keys()):
            previous = source_lines(before.sources.get(path, b""))
            current = source_lines(after.sources.get(path, b""))
            if previous == current and (path in before.files) == (path in after.files):
                continue
            if path in self.skipped_changes:
                continue
            spans = []
            old_symbols = self.units(self.old, path)
            new_symbols = self.units(self.new, path)
            matcher = difflib.SequenceMatcher(None, previous, current)
            for opcode, i, j, k, end in matcher.get_opcodes():
                if opcode == "equal":
                    continue
                span = {"old": [i + 1, j - i], "new": [k + 1, end - k]}
                spans.append(span)
                touched = self.touched(path, old_symbols, i + 1, j) | self.touched(
                    path, new_symbols, k + 1, end
                )
                self.seeds.update(touched)
                for key in sorted(touched):
                    self.changed_symbols[key].append(span)
            status = (
                "added"
                if path not in before.files
                else "deleted"
                if path not in after.files
                else "modified"
            )
            if status != "modified":
                self.seeds.add(path)
            self.changes.append(dict(path=path, status=status, hunks=spans))

    @staticmethod
    def units(graph, path):
        return [
            *graph.snapshot.files.get(path, {}).get("symbols", []),
            *(route for route in graph.routes.values() if route["path"] == path),
        ]

    @staticmethod
    def touched(path, symbols, start, end):
        touched = set()
        if end < start:
            return touched
        overlaps = [
            (s["start"], s["end"], s["key"])
            for s in symbols
            if s["start"] <= end and s["end"] >= start
        ]
        if not overlaps:
            return {path}
        boundaries = {start, end + 1}
        for first, last, _ in overlaps:
            boundaries.update((max(start, first), min(end, last) + 1))
        for line in sorted(boundaries)[:-1]:
            covering = [
                (last - first, -first, key)
                for first, last, key in overlaps
                if first <= line <= last
            ]
            if covering:
                shortest = min(covering)[:2]
                touched.update(
                    symbol_id(path, key)
                    for size, first, key in covering
                    if (size, first) == shortest
                )
            else:
                touched.add(path)
        return touched

    def distances(self, depth):
        pending = deque(sorted(self.seeds))
        distance = dict.fromkeys(self.seeds, 0)
        while pending:
            target = pending.popleft()
            if depth is not None and distance[target] >= depth:
                continue
            for caller in sorted(self.reverse[target]):
                if caller not in distance:
                    distance[caller] = distance[target] + 1
                    pending.append(caller)
        return distance

    def impact(self, depth=None, *, title="Working tree"):
        distance = self.distances(depth)
        visible = set(distance)
        for key in tuple(distance):
            visible.update(self.forward[key])
        for key in tuple(visible):
            visible.add(self.nodes[key]["path"])
        paths = {self.nodes[key]["path"] for key in distance}
        nodes = []
        for key in sorted(visible):
            node = self.nodes[key]
            state = "changed" if key in self.seeds else "impacted" if key in distance else "context"
            if node["kind"] == "module" and key in paths and state == "context":
                state = "impacted"
            nodes.append(
                {
                    **node,
                    "state": state,
                    "distance": distance.get(key),
                    "deleted": key not in self.new.nodes,
                }
            )
        edges = [
            dict(
                source=caller,
                target=target,
                kind=kind,
                revision="both"
                if edge in self.old.edges and edge in self.new.edges
                else "head"
                if edge in self.new.edges
                else "base",
            )
            for edge in sorted(self.edges)
            for caller, target, kind in [edge]
            if caller in visible and target in visible
        ]
        routes = sorted(
            (node for node in nodes if node["kind"] == "route" and node["id"] in distance),
            key=lambda node: (node["distance"], node["id"]),
        )
        metadata_changes = sorted(
            path
            for path in self.before.sources.keys() | self.after.sources.keys()
            if path.endswith("/go.mod") or path == "go.mod"
            if self.before.sources.get(path) != self.after.sources.get(path)
        )
        return dict(
            schema="blastmap.impact.v1",
            title=title,
            base=self.before.revision,
            head=self.after.revision,
            summary=dict(
                changed_files=len(self.changes),
                changed_symbols=len(self.seeds),
                impacted_symbols=len(distance) - len(self.seeds),
                impacted_modules=len(paths),
                impacted_routes=len(routes),
                unresolved_calls=self.new.unresolved,
                ambiguous_calls=self.new.ambiguous,
            ),
            changed_files=self.changes,
            nodes=nodes,
            edges=edges,
            routes=routes,
            index=dict(base=self.before.stats, head=self.after.stats),
            skipped_paths=self.skipped_changes,
            metadata_changes=metadata_changes,
        )

    def entry(self, key):
        node = self.nodes[key]
        row = {name: node[name] for name in ("id", "path", "kind", "start", "end")}
        if node["kind"] != "module":
            files = self.after.sources if key in self.new.nodes else self.before.sources
            row["source"] = "\n".join(
                source_lines(files[node["path"]])[node["start"] - 1 : node["end"]]
            )
            if key not in self.new.nodes:
                row["deleted"] = True
        return row

    def patches(self, key):
        path = self.nodes[key]["path"]
        before = source_lines(self.before.sources.get(path, b""))
        after = source_lines(self.after.sources.get(path, b""))
        for span in self.changed_symbols.get(key, ()):
            old, old_count = span["old"]
            new, new_count = span["new"]
            yield dict(
                old_line=old,
                new_line=new,
                removed="\n".join(before[old - 1 : old - 1 + old_count]),
                added="\n".join(after[new - 1 : new - 1 + new_count]),
            )

    def context(self, budget=2500, depth=None):
        if not 128 <= budget <= 100_000:
            raise ValueError("Token budget must be between 128 and 100000")
        distance = self.distances(depth)
        neighbors = set()
        for seed in self.seeds:
            neighbors.update(self.forward[seed])
        candidates = sorted(
            distance.keys() | neighbors,
            key=lambda key: (
                key not in self.seeds,
                distance.get(key, 2),
                self.nodes[key]["kind"] == "module",
                key,
            ),
        )
        result = dict(
            schema="blastmap.context.v1",
            encoding=ENCODING,
            budget=budget,
            included=[],
            omitted=len(candidates),
        )
        counted = set()
        # Every changed symbol gets first access to the budget. Context from callers and
        # callees uses the remainder, with metadata-only entries for large definitions.
        for key in candidates:
            entry = self.entry(key)
            if key in self.seeds:
                entry["changes"] = list(self.patches(key))
            entry["distance"] = distance.get(key)
            entry["role"] = (
                "changed" if key in self.seeds else "dependent" if key in distance else "dependency"
            )
            options = [entry]
            if entry.get("changes") and "source" in entry:
                options.append(
                    {k: v for k, v in entry.items() if k != "source"} | {"partial": True}
                )
            if "source" in entry or "changes" in entry:
                options.append(
                    {k: v for k, v in entry.items() if k not in {"source", "changes"}}
                    | {"partial": True}
                )
            for option in options:
                result["included"].append(option)
                result["omitted"] -= 1
                if token_count(result) <= budget:
                    counted.add(key)
                    break
                result["included"].pop()
                result["omitted"] += 1
            if key not in counted and token_count(result) + 24 >= budget:
                break
        return result


def graph_document(graph):
    return dict(
        schema="blastmap.graph.v1",
        revision=graph.snapshot.revision,
        nodes=[graph.nodes[key] for key in sorted(graph.nodes)],
        edges=[
            dict(source=source, target=target, kind=kind)
            for source, target, kind in sorted(graph.edges)
        ],
        stats=graph.snapshot.stats,
        unresolved_calls=graph.unresolved,
        ambiguous_calls=graph.ambiguous,
    )
