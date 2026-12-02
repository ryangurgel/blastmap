# BlastMap

[![CI](https://github.com/ryangurgel/blastmap/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab)](pyproject.toml)
[![License MIT](https://img.shields.io/badge/license-MIT-64748b)](LICENSE)

BlastMap maps the impact of a Git change across functions, modules, and HTTP routes. It builds a Tree-sitter dependency graph for Python, JavaScript, TypeScript, and Go, then uses it to produce review context within a token budget through MCP.

**[Open the interactive demo](docs/demo.html)** · [Benchmark results](#benchmark) · [Architecture decisions](#architecture)

![BlastMap showing one changed definition, seven modules in scope, four impacted routes, and the benchmark results](docs/blastmap-cover.png)

When browsing the source on GitHub, download `docs/demo.html` and open it in a browser. For GitHub Pages, serve `/docs` from the default branch and open `demo.html` on the resulting site.

## Quick start

Install [Git](https://git-scm.com/install/) and [uv](https://docs.astral.sh/uv/getting-started/installation/). BlastMap requires Python 3.11 or later.

```sh
uv sync --locked
uv run --locked blastmap --repo /absolute/path/to/repo index
uv run --locked blastmap --repo /absolute/path/to/repo impact --base origin/main --head HEAD
uv run --locked blastmap --repo /absolute/path/to/repo slice --base origin/main --head HEAD --budget 2500
uv run --locked blastmap --repo /absolute/path/to/repo view --base origin/main --head HEAD
```

- Omit `--head` to compare against the working tree, including untracked files that Git does not ignore.
- The comparison starts at the merge base by default. Use `--two-dot` to compare directly with the supplied base.
- Use `--depth 2` to limit the reverse traversal to two hops. Run `index --output graph.json` to export the full graph.
- The viewer prints a loopback URL. Add `--output impact.html` to export a self-contained report with module and symbol views, route inspection, and JSON export.

## MCP

The stdio server is scoped to the repository passed at startup.

```sh
uv --directory /absolute/path/to/blastmap run --locked blastmap --repo /absolute/path/to/repo mcp
```

For clients that accept an `mcpServers` object, use this configuration. Use absolute paths appropriate to your operating system.

```json
{
  "mcpServers": {
    "blastmap": {
      "command": "uv",
      "args": [
        "--directory", "/absolute/path/to/blastmap",
        "run", "--locked", "blastmap",
        "--repo", "/absolute/path/to/repo",
        "mcp"
      ]
    }
  }
}
```

| Tool | Result |
| --- | --- |
| `index_repository` | Index and call-resolution statistics for a revision or the working tree |
| `dependency_graph` | Call and import edges around one repository-relative file |
| `pr_blast_radius` | Changed units, transitive dependents, impacted routes, and edge provenance |
| `slice_pr_context` | Token-bounded code excerpts and diff hunks with the number of omitted candidates |

The context budget applies to the compact JSON returned by `slice_pr_context`, measured with `o200k_base`. The client adds any surrounding messages and instructions. The tokenizer may download its vocabulary on first use.

## Benchmark

| Repository | Full-file tokens | Slice tokens | Reduction | Evidence retained |
| --- | ---: | ---: | ---: | ---: |
| Flask 3.1.0 | 23,725 | 2,785 | 88.3% | 4/4 |
| Express 4.21.2 | 6,378 | 543 | 91.5% | 2/2 |
| Redux Toolkit v2.6.1 | 10,967 | 2,431 | 77.8% | 2/2 |
| chi v5.2.1 | 4,923 | 2,161 | 56.1% | 14/14 |
| **Total** | **45,993** | **7,920** | **82.8%** | **22/22** |

The [benchmark script](scripts/benchmark.py) clones pinned public revisions and adds trailing whitespace to the first line of one definition per repository in memory. Each reference set contains the edited definition and manually identified direct callers. The baseline sends the complete files containing these definitions. The slice gets up to 4,500 tokens per case. Evidence retention measures whether the response includes the source of each reference definition in these four controlled edits.

```sh
uv run --locked python scripts/benchmark.py --repos .blastmap/public-repos --output docs/benchmark.json
uv run --locked python scripts/demo.py .blastmap/checkout-demo --output docs/demo.html --benchmark docs/benchmark.json
```

[Machine-readable results and pinned revisions](docs/benchmark.json)

## Architecture

- Tree-sitter parses syntax. SQLite caches extraction by file extension, SHA-256 content digest, and schema version.
- Separate base and head graphs preserve callers of removed symbols. A reverse walk through their combined edges produces the static impact radius.
- The resolver covers common local imports, ESM re-exports, CommonJS, and Go receivers and packages. Route detection recognizes static registration patterns with literal paths and resolvable handlers.

Dynamic dispatch, reflection, dependency injection, bundler-only aliases, and runtime route registration can leave gaps. Reports expose unresolved and ambiguous call counts, parser errors, and skipped files. The index skips symlinks, source files containing a NUL byte, and source files over 2,000,000 bytes.

- [001 · Tree-sitter and SQLite instead of LSP](docs/adr/001-static-tree-sitter-over-lsp.md)
- [002 · Separate graphs for base and head](docs/adr/002-dual-revision-base-head-graph.md)
- [003 · Token-budgeted context slicing](docs/adr/003-token-budget-slicing.md)

## Development

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
uv build
```

CI runs these checks on Ubuntu and Windows with Python 3.11 and 3.13. See [MIT License](LICENSE).
