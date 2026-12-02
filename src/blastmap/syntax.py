from __future__ import annotations

import ast
import re
from functools import lru_cache
from pathlib import PurePosixPath

import tree_sitter_go
import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_typescript
from tree_sitter import Language, Parser

GRAMMARS = {
    ".py": ("Python", tree_sitter_python.language),
    ".js": ("JavaScript", tree_sitter_javascript.language),
    ".jsx": ("JavaScript", tree_sitter_javascript.language),
    ".mjs": ("JavaScript", tree_sitter_javascript.language),
    ".cjs": ("JavaScript", tree_sitter_javascript.language),
    ".ts": ("TypeScript", tree_sitter_typescript.language_typescript),
    ".mts": ("TypeScript", tree_sitter_typescript.language_typescript),
    ".cts": ("TypeScript", tree_sitter_typescript.language_typescript),
    ".tsx": ("TypeScript", tree_sitter_typescript.language_tsx),
    ".go": ("Go", tree_sitter_go.language),
}
FUNCTIONS = {
    "function_definition",
    "function_declaration",
    "generator_function_declaration",
    "method_definition",
    "method_declaration",
    "function_expression",
    "arrow_function",
    "generator_function",
    "func_literal",
}
CLASSES = {"class_definition", "class_declaration", "abstract_class_declaration"}
CALLS = {"call", "call_expression", "new_expression"}
HTTP = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE", "CONNECT", "ALL"}
REFERENCE = re.compile(r"^[\w$]+(?:\.[\w$]+)*$")


@lru_cache
def grammar(suffix):
    return Language(GRAMMARS[suffix][1]())


def extract(path, source):
    suffix = PurePosixPath(path).suffix
    language = GRAMMARS[suffix][0]
    root = Parser(grammar(suffix)).parse(source).root_node
    symbols, calls, imports, routes, callbacks, exports = [], [], [], [], [], []
    package = ""
    names = {}

    def read(node):
        return (
            source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")
            if node
            else ""
        )

    def field(node, *keys):
        for key in keys:
            match = node.child_by_field_name(key)
            if match is not None:
                return match
        return None

    def lines(node):
        return node.start_point.row + 1, node.end_point.row + (1 if node.end_point.column else 0)

    def literal(node):
        raw = read(node)
        return (
            raw[1:-1]
            if node
            and node.type
            in {"string", "interpreted_string_literal", "raw_string_literal", "template_string"}
            and raw[:1] in {"'", '"', chr(96)}
            and "${" not in raw
            else ""
        )

    def add_import(alias, spec, name=""):
        imports.append([alias, spec, name])

    def python_import(node):
        try:
            statement = ast.parse(read(node)).body[0]
        except (SyntaxError, IndexError):
            return
        if isinstance(statement, ast.ImportFrom):
            for item in statement.names:
                add_import(
                    item.asname or item.name,
                    "." * statement.level + (statement.module or ""),
                    item.name,
                )
        elif isinstance(statement, ast.Import):
            for item in statement.names:
                add_import(item.asname or item.name, item.name)

    def js_import(node):
        spec = literal(field(node, "source"))
        if not spec:
            return
        add_import("", spec)
        clause = next(
            (child for child in node.named_children if child.type == "import_clause"), None
        )
        if clause is None:
            return
        for child in clause.named_children:
            if child.type == "identifier":
                add_import(read(child), spec, "default")
            elif child.type == "namespace_import" and child.named_children:
                add_import(read(child.named_children[-1]), spec)
            elif child.type == "named_imports":
                for binding in child.named_children:
                    name = read(field(binding, "name"))
                    add_import(read(field(binding, "alias")) or name, spec, name)

    def require(node):
        value = field(node, "value")
        prop = ""
        if value is not None and value.type == "member_expression":
            prop = read(field(value, "property"))
            value = field(value, "object")
        if (
            value is None
            or value.type != "call_expression"
            or read(field(value, "function")) != "require"
        ):
            return
        args = field(value, "arguments")
        spec = literal(args.named_children[0]) if args and args.named_children else ""
        if not spec:
            return
        target = field(node, "name")
        if target is None:
            return
        if target.type == "identifier":
            add_import(read(target), spec, prop)
        elif target.type == "object_pattern":
            for item in target.named_children:
                key = field(item, "key")
                add_import(read(field(item, "value") or item), spec, read(key or item))

    def note_route(callee, args, owner, node, decorated=False):
        tail = callee.rsplit(".", 1)[-1]
        method = tail.upper()
        if not decorated and "." not in callee:
            return
        if not args:
            return
        if tail.lower() in {"route", "handlefunc", "handle", "api_route"}:
            path = literal(args[0])
            if not path or (not path.startswith("/") and " /" not in path):
                return
            if not decorated and len(args) < 2:
                return
            methods = [path.split(" ", 1)[0]] if " /" in path else ["GET" if decorated else "ANY"]
            if " /" in path:
                path = path.split(" ", 1)[1]
            for arg in args:
                if arg.type == "keyword_argument" and read(field(arg, "name")) == "methods":
                    value = field(arg, "value")
                    methods = [
                        literal(child).upper() for child in value.named_children if literal(child)
                    ] or methods
        elif method in HTTP:
            path = literal(args[0])
            if not path.startswith("/") or (not decorated and len(args) < 2):
                return
            methods = [method]
        elif tail == "Method" and len(args) >= 3:
            path = literal(args[1])
            if not path.startswith("/"):
                return
            methods = [literal(args[0]).upper() or "ANY"]
        else:
            return
        handlers = [] if decorated else args[2:] if tail == "Method" else args[1:]
        routes.extend(
            {
                "method": item,
                "pattern": path,
                "owner": owner,
                "handlers": [
                    [read(arg), arg.start_point.row + 1, arg.start_point.column + 1]
                    for arg in handlers
                ],
                "line": lines(node)[0],
                "end": lines(node)[1],
            }
            for item in methods
        )

    def walk(node, owner="", receiver="", decorators=()):
        nonlocal package
        kind = node.type
        if kind == "package_clause" and node.named_children:
            package = read(node.named_children[0])
        elif kind == "import_spec":
            spec = literal(field(node, "path"))
            if spec:
                add_import(read(field(node, "name")) or spec.rsplit("/", 1)[-1], spec)
        elif kind in {"import_statement", "import_from_statement", "future_import_statement"}:
            python_import(node) if language == "Python" else js_import(node)
        elif kind == "export_statement" and field(node, "source") is not None:
            spec = literal(field(node, "source"))
            if spec:
                add_import("", spec)
                clause = next(
                    (child for child in node.named_children if child.type == "export_clause"), None
                )
                if clause:
                    for binding in clause.named_children:
                        name = read(field(binding, "name"))
                        if name:
                            exports.append([read(field(binding, "alias")) or name, spec, name])
                elif any(child.type == "*" for child in node.children):
                    exports.append(["*", spec, "*"])
        elif kind == "variable_declarator":
            require(node)
        if kind == "decorated_definition":
            definition = field(node, "definition") or node.named_children[-1]
            walk(
                definition,
                owner,
                receiver,
                tuple(c for c in node.named_children if c.type == "decorator"),
            )
            return

        if kind in FUNCTIONS or kind in CLASSES:
            parent = node.parent
            name = read(field(node, "name"))
            if kind in {"function_expression", "arrow_function", "generator_function"}:
                if parent.type in {"variable_declarator", "assignment_expression", "pair"}:
                    name = read(field(parent, "name", "left", "key")) or name
            if not name and parent.type in {"arguments", "argument_list"}:
                name = f"<callback@{node.start_point.row + 1}:{node.start_point.column + 1}>"
            if name:
                go_receiver = field(node, "receiver")
                declared_receiver = receiver
                if go_receiver and go_receiver.named_children:
                    param = go_receiver.named_children[0]
                    declared_receiver = read(field(param, "name"))
                    owner = read(field(param, "type")).lstrip("*").split("[", 1)[0]
                qualified = f"{owner}.{name}" if owner else name
                counter = names.get(qualified, 0)
                names[qualified] = counter + 1
                key = f"{qualified}#{counter + 1}" if counter else qualified
                if name.startswith("<callback@"):
                    callbacks.append([owner, key])
                span = (
                    parent
                    if parent
                    and parent.type
                    in {"export_statement", "variable_declarator", "assignment_expression"}
                    else node
                )
                start = lines(decorators[0] if decorators else span)[0]
                bases = field(node, "superclasses")
                if bases is None:
                    bases = next(
                        (child for child in node.named_children if child.type == "class_heritage"),
                        None,
                    )
                base_names = []
                if bases:
                    for base in bases.named_children:
                        reference = (
                            read(field(base, "value") or base).removeprefix("extends ").strip()
                        )
                        if REFERENCE.fullmatch(reference):
                            base_names.append(reference)
                aliases = []
                if (
                    parent
                    and parent.type == "export_statement"
                    and read(parent).lstrip().startswith("export default")
                ):
                    aliases.append("default")
                if name.startswith(("exports.", "module.exports.")):
                    aliases.append(name.rsplit(".", 1)[-1])
                if name == "module.exports":
                    aliases.append("default")
                symbols.append(
                    dict(
                        key=key,
                        name=name,
                        start=start,
                        end=lines(span)[1],
                        kind="class" if kind in CLASSES else "function",
                        parent=owner,
                        receiver=declared_receiver,
                        bases=base_names,
                        aliases=aliases,
                    )
                )
                owner, receiver = key, declared_receiver
                for decorator in decorators:
                    for child in decorator.named_children:
                        if child.type in CALLS:
                            fn, args = field(child, "function"), field(child, "arguments")
                            note_route(
                                read(fn), args.named_children if args else [], owner, child, True
                            )
                            walk(child, owner, receiver)
        if kind in CALLS:
            callee = read(field(node, "function", "constructor", "name"))
            args = field(node, "arguments")
            if REFERENCE.fullmatch(callee):
                calls.append([owner, callee, lines(node)[0], receiver])
                note_route(callee, args.named_children if args else [], owner, node)
        elif kind == "assignment_expression":
            lhs, rhs = read(field(node, "left")), read(field(node, "right"))
            if REFERENCE.fullmatch(rhs) and lhs.startswith(("exports.", "module.exports")):
                local = next((symbol for symbol in symbols if symbol["key"] == rhs), None)
                if local is not None:
                    local["aliases"].append(
                        "default" if lhs == "module.exports" else lhs.rsplit(".", 1)[-1]
                    )
        for child in node.named_children:
            walk(child, owner, receiver)

    walk(root)
    return dict(
        language=language,
        symbols=symbols,
        calls=calls,
        imports=imports,
        routes=routes,
        callbacks=callbacks,
        exports=exports,
        package=package,
        errors=root.has_error,
    )
