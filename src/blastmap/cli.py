from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from .analysis import Comparison, graph_document
from .graph import Graph
from .repository import Repository


def emit(data, filename=None):
    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if filename:
        Path(filename).write_text(payload, encoding="utf-8")
    else:
        sys.stdout.buffer.write(payload.encode("utf-8"))


def nonnegative(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("expected a nonnegative integer")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="blastmap", description="AST dependency graph and PR blast-radius analyzer"
    )
    parser.add_argument("--repo", default=".", help="local Git repository")
    commands = parser.add_subparsers(dest="command", required=True)
    index = commands.add_parser("index", help="build or reuse the AST index")
    index.add_argument("--ref")
    index.add_argument("--output", help="write the full dependency graph as JSON")
    for name, help_text in [
        ("impact", "report PR impact"),
        ("slice", "export token-bounded PR context"),
        ("view", "open an interactive report"),
    ]:
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--base", required=True)
        command.add_argument("--head", help="commit, branch or tag (defaults to the working tree)")
        command.add_argument(
            "--two-dot",
            action="store_true",
            help="compare the requested base directly instead of its merge base",
        )
        command.add_argument("--depth", type=nonnegative, help="max distance from a changed symbol")
        command.add_argument("--output", help="output file")
        if name == "slice":
            command.add_argument("--budget", type=int, default=2500)
        if name == "view":
            command.add_argument("--port", type=int, default=7860)
    commands.add_parser("mcp", help="serve graph and slicing tools over MCP stdio")
    args = parser.parse_args(argv)
    try:
        repo = Repository(args.repo)
        if args.command == "mcp":
            from .mcp_server import run

            run(repo)
        elif args.command == "index":
            graph = Graph(repo.snapshot(repo.revision(args.ref) if args.ref else None))
            if args.output:
                emit(graph_document(graph), args.output)
            else:
                emit(
                    dict(
                        graph.snapshot.stats,
                        nodes=len(graph.nodes),
                        edges=len(graph.edges),
                        unresolved_calls=graph.unresolved,
                        ambiguous_calls=graph.ambiguous,
                    )
                )
        else:
            comparison = Comparison(*repo.compare(args.base, args.head, not args.two_dot))
            if args.command == "slice":
                emit(comparison.context(args.budget, args.depth), args.output)
            else:
                report = comparison.impact(args.depth, title=repo.root.name)
                if args.command == "impact":
                    emit(report, args.output)
                else:
                    from .viewer import render, serve

                    document = render(report)
                    if args.output:
                        Path(args.output).write_text(document, encoding="utf-8")
                    else:
                        serve(document, args.port)
    except (ValueError, OSError, sqlite3.Error, subprocess.SubprocessError) as error:
        parser.exit(2, f"blastmap: {error}\n")


if __name__ == "__main__":
    main()
