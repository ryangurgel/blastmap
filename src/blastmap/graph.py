from __future__ import annotations

import posixpath
from collections import defaultdict
from pathlib import PurePosixPath

from .syntax import GRAMMARS


def symbol_id(path, name=""):
    return f"{path}::{name}" if name else path


class Graph:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.nodes = {}
        self.edges = set()
        self.routes = {}
        self.unresolved = 0
        self.ambiguous = 0
        self.names = defaultdict(lambda: defaultdict(set))
        self.bindings = defaultdict(lambda: defaultdict(list))
        self.reexports = defaultdict(lambda: defaultdict(list))
        self.go_packages = defaultdict(list)
        self.python_packages = defaultdict(list)
        go_modules = {}
        for path, source in snapshot.sources.items():
            if PurePosixPath(path).name == "go.mod":
                for line in source.decode("utf-8", errors="replace").splitlines():
                    if line.lstrip().startswith("module "):
                        go_modules[posixpath.dirname(path)] = line.split()[1]
                        break
        for path, ir in snapshot.files.items():
            self.nodes[path] = dict(
                id=path,
                path=path,
                name=path,
                kind="module",
                language=ir["language"],
                start=1,
                end=len(snapshot.sources[path].splitlines()),
            )
            if ir["language"] == "Python":
                stem = path.removesuffix(".py").removesuffix("/__init__")
                self.python_packages[stem.replace("/", ".")].append(path)
                if stem.startswith("src/"):
                    self.python_packages[stem[4:].replace("/", ".")].append(path)
            if ir["package"]:
                folder = posixpath.dirname(path)
                chain = [
                    folder,
                    *(
                        "" if str(parent) == "." else str(parent)
                        for parent in PurePosixPath(folder).parents
                    ),
                ]
                for ancestor in chain:
                    if ancestor in go_modules:
                        tail = posixpath.relpath(folder or ".", ancestor or ".")
                        package_id = go_modules[ancestor] + ("/" + tail if tail != "." else "")
                        if not ir["package"].endswith("_test"):
                            self.go_packages[package_id].append(path)
                        break
                self.go_packages[(folder, ir["package"])].append(path)
            for symbol in ir["symbols"]:
                key = symbol_id(path, symbol["key"])
                self.nodes[key] = dict(symbol, id=key, path=path, language=ir["language"])
                self.names[path][symbol["key"]].add(key)
                for alias in symbol["aliases"]:
                    self.names[path][alias].add(key)

        for path, ir in snapshot.files.items():
            for alias, spec, name in ir["imports"]:
                modules, imported_name = self.import_targets(path, spec, name)
                for target in modules:
                    self.add(path, target, "imports")
                if alias:
                    self.bindings[path][alias].append((modules, imported_name))
            for alias, spec, name in ir["exports"]:
                modules, imported_name = self.import_targets(path, spec, name)
                self.reexports[path][alias].append((modules, imported_name))
        for path, ir in snapshot.files.items():
            route_names = defaultdict(int)
            for owner, callback in ir["callbacks"]:
                self.add(symbol_id(path, owner), symbol_id(path, callback), "passes_callback")
            for owner, callee, _, receiver in ir["calls"]:
                targets = self.resolve(path, owner, callee, receiver)
                if len(targets) == 1:
                    self.add(symbol_id(path, owner), next(iter(targets)), "calls")
                elif targets:
                    self.ambiguous += 1
                else:
                    self.unresolved += 1
            for route in ir["routes"]:
                name = f"route:{route['method']}:{route['pattern']}"
                route_names[name] += 1
                if route_names[name] > 1:
                    name += f"#{route_names[name]}"
                key = symbol_id(path, name)
                self.routes[key] = dict(
                    route,
                    id=key,
                    path=path,
                    kind="route",
                    key=name,
                    name=f"{route['method']} {route['pattern']}",
                    start=route["line"],
                    language=ir["language"],
                )
                self.nodes[key] = self.routes[key]
                self.add(key, symbol_id(path, route["owner"]), "registered_by")
                owner = self.nodes.get(symbol_id(path, route["owner"]), {})
                for reference, line, column in route["handlers"]:
                    candidates = self.resolve(
                        path, route["owner"], reference, owner.get("receiver", "")
                    )
                    if not candidates:
                        prefix = route["owner"] + "." if route["owner"] else ""
                        callback = f"{prefix}<callback@{line}:{column}>"
                        candidates = self.named([path], callback)
                    if len(candidates) == 1:
                        self.add(key, next(iter(candidates)), "handles")

    def add(self, source, target, kind):
        if source != target:
            self.edges.add((source, target, kind))

    def import_targets(self, path, spec, name):
        language = self.snapshot.files[path]["language"]
        if language == "Go":
            return self.go_packages.get(spec, []), name
        if language == "Python":
            if spec.startswith("."):
                levels = len(spec) - len(spec.lstrip("."))
                package = posixpath.dirname(path)
                for _ in range(levels - 1):
                    package = posixpath.dirname(package)
                module = ".".join(
                    part for part in (package.replace("/", "."), spec.lstrip(".")) if part
                )
            else:
                module = spec
            child = ".".join(filter(None, (module, name)))
            if name and self.python_packages.get(child):
                return self.python_packages[child], ""
            return self.python_packages.get(module, []), name
        if not spec.startswith("."):
            return [], name
        module = posixpath.normpath(posixpath.join(posixpath.dirname(path), spec))
        choices = [module]
        stem, suffix = posixpath.splitext(module)
        if suffix in {".js", ".jsx", ".mjs", ".cjs"}:
            variants = {
                ".js": [".ts", ".tsx"],
                ".jsx": [".tsx"],
                ".mjs": [".mts"],
                ".cjs": [".cts"],
            }
            choices.extend(stem + ext for ext in variants[suffix])
        choices.extend(module + ext for ext in GRAMMARS if ext not in {".py", ".go"})
        choices.extend(module + "/index" + ext for ext in GRAMMARS if ext not in {".py", ".go"})
        target = next((item for item in choices if item in self.snapshot.files), None)
        return ([target] if target else []), name

    def named(self, paths, name):
        return {node for path in paths for node in self.names[path].get(name, ())}

    def exported(self, paths, name, visited=frozenset()):
        found = set()
        for path in paths:
            pair = (path, name)
            if pair in visited:
                continue
            local = self.named([path], name)
            found.update(local)
            if local:
                continue
            first, dot, tail = name.partition(".")
            for modules, ref in self.reexports[path].get(first, ()):
                found.update(self.exported(modules, ref + dot + tail, visited | {pair}))
            if first != "default" and first not in self.reexports[path]:
                for modules, _ in self.reexports[path].get("*", ()):
                    found.update(self.exported(modules, name, visited | {pair}))
        return found

    def resolve(self, path, owner, ref, receiver="", parents=True):
        head, _, rest = ref.partition(".")
        scope = owner
        while scope:
            candidates = self.named([path], f"{scope}.{ref}")
            if candidates:
                return candidates
            scope = self.nodes.get(symbol_id(path, scope), {}).get("parent", "")
        if head in {"self", "cls", "this"} or (receiver and head == receiver):
            scope = owner
            while scope:
                node = self.nodes.get(symbol_id(path, scope), {})
                parent = node.get("parent", "")
                klass = scope if node.get("kind") == "class" else parent
                match = self.named([path], f"{klass}.{rest}") if rest else set()
                if match:
                    return match
                klass_node = self.nodes.get(symbol_id(path, klass), {})
                if parents and rest:
                    inherited = set()
                    for base in klass_node.get("bases", ()):
                        for target in self.resolve(
                            path, klass_node.get("parent", ""), base, parents=False
                        ):
                            base_node = self.nodes[target]
                            inherited.update(
                                self.named([base_node["path"]], f"{base_node['key']}.{rest}")
                            )
                    if inherited:
                        return inherited
                scope = parent
            return set()
        local = self.named([path], ref)
        if local:
            return local
        alias = ref
        while alias:
            if alias in self.bindings[path]:
                imported = set()
                remainder = ref[len(alias) :].lstrip(".")
                for modules, name in self.bindings[path][alias]:
                    symbol = ".".join(filter(None, (name, remainder))) or "default"
                    imported.update(self.exported(modules, symbol))
                return imported
            alias = alias.rpartition(".")[0]
        go_package = self.snapshot.files[path]["package"]
        if go_package and not rest:
            candidates = self.go_packages[(posixpath.dirname(path), go_package)]
            return self.named(candidates, head)
        return set()
