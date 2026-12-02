from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from blastmap.analysis import Comparison, token_count, tokenizer
from blastmap.graph import Graph
from blastmap.repository import MAX_BYTES, Repository
from blastmap.viewer import render

FIXTURE = {
    "src/rates.ts": "export function getRate() {\n  return 20\n}\n",
    "src/rates-index.ts": "export { getRate as rate } from './rates'\n",
    "src/order.ts": """import { rate as currentRate } from './rates-index'
export function middleware() {
  return currentRate()
}
export function createOrder() {
  return 42
}
router.post('/order', middleware, createOrder)
""",
    "app/model.py": "def value():\n    return 1\n",
    "app/cli.py": "import app.model\n\ndef show():\n    return app.model.value()\n",
    "api.py": "from app.cli import show\n\n@app.route('/values')\ndef values():\n    return show()\n",
    "lib.js": "exports.format = function(input) { return input.trim() }\n",
    "main.js": "const fmt = require('./lib').format\nconst label = () => fmt('test')\n",
    "go.mod": "module example.org/demo\n",
    "shared/values.go": "package shared\nfunc Rate() int { return 42 }\n",
    "api/main.go": """package api
import "example.org/demo/shared"
func response() int { return shared.Rate() }
func register() {
  router.Get("/rate", response)
}
""",
}


class BlastMapTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.git("init", "-q")
        self.git("config", "user.name", "BlastMap")
        self.git("config", "user.email", "io@localhost")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.autocrlf", "false")
        for path, source in FIXTURE.items():
            self.write(path, source)
        self.git("add", ".")
        self.git("commit", "-qm", "Base")

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.root), *args], check=True, capture_output=True
        ).stdout

    def write(self, path, source):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8", newline="\n")

    def test_languages_and_incremental_hash_index(self):
        repo = Repository(self.root)
        first = repo.snapshot()
        self.assertEqual(first.stats["parsed"], len(first.files))
        self.assertEqual(repo.snapshot().stats["parsed"], 0)
        edges = Graph(first).edges
        self.assertIn(("src/order.ts::middleware", "src/rates.ts::getRate", "calls"), edges)
        self.assertIn(("app/cli.py::show", "app/model.py::value", "calls"), edges)
        self.assertIn(("main.js::label", "lib.js::exports.format", "calls"), edges)
        self.assertIn(("api/main.go::response", "shared/values.go::Rate", "calls"), edges)
        self.write("app/model.py", FIXTURE["app/model.py"].replace("return 1", "return 2"))
        second = repo.snapshot()
        self.assertEqual(second.stats["parsed"], 1)
        self.assertEqual(second.stats["reused"], len(second.files) - 1)

    def test_impact_tracks_routes_depth_and_budget(self):
        self.write("src/rates.ts", FIXTURE["src/rates.ts"].replace("20", "25"))
        self.write("app/model.py", FIXTURE["app/model.py"].replace("return 1", "return 2"))
        self.write("shared/values.go", FIXTURE["shared/values.go"].replace("42", "43"))
        repo = Repository(self.root)
        comparison = Comparison(*repo.compare("HEAD"))
        report = comparison.impact()
        self.assertEqual(
            {route["pattern"] for route in report["routes"]}, {"/values", "/rate", "/order"}
        )
        self.assertEqual(comparison.impact(0)["routes"], [])
        self.assertIn("src/rates.ts::getRate", comparison.seeds)
        self.assertNotIn("src/rates.ts", comparison.seeds)
        for budget in (128, 1000):
            result = comparison.context(budget)
            self.assertLessEqual(token_count(result), budget)
            self.assertTrue(result["included"])
        self.assertIn("application/json", render(report))

    def test_removed_definition_keeps_callers_from_base(self):
        self.write("lib.js", "")
        self.git("add", ".")
        self.git("commit", "-qm", "Remove formatter")
        repo = Repository(self.root)
        comparison = Comparison(*repo.compare("HEAD~1", "HEAD"))
        report = comparison.impact()
        self.assertTrue(
            next(node for node in report["nodes"] if node["id"] == "lib.js::exports.format")[
                "deleted"
            ]
        )
        self.assertTrue(
            any(
                edge["revision"] == "base" and edge["source"] == "main.js::label"
                for edge in report["edges"]
            )
        )
        self.assertTrue(any(row.get("deleted") for row in comparison.context()["included"]))

    def test_route_edit_does_not_mark_other_routes_in_module(self):
        original = FIXTURE["src/order.ts"] + "router.get('/status', createOrder)\n"
        self.write("src/order.ts", original)
        self.git("add", ".")
        self.git("commit", "-qm", "Add status route")
        self.write("src/order.ts", original.replace("'/order'", "'/orders'"))
        report = Comparison(*Repository(self.root).compare("HEAD")).impact()
        self.assertEqual({route["pattern"] for route in report["routes"]}, {"/order", "/orders"})

    def test_reports_syntax_errors_and_indexes_valid_sibling_definitions(self):
        self.write("broken.py", "def intact():\n    return 7\n\nbroken = (\n")
        comparison = Comparison(*Repository(self.root).compare("HEAD"))
        report = comparison.impact()
        self.assertEqual(report["index"]["head"]["parse_errors"], ["broken.py"])
        self.assertIn("broken.py::intact", comparison.new.nodes)
        self.assertEqual(report["summary"]["changed_files"], 1)

    def test_binary_source_is_skipped_in_worktree_and_commit(self):
        (self.root / "binary.js").write_bytes(b"const value = 1;\x00\xff\n")
        repo = Repository(self.root)
        self.assertEqual(repo.snapshot().stats["skipped"], ["binary.js"])
        self.git("add", "binary.js")
        self.git("commit", "-qm", "Add binary source")
        committed = repo.snapshot(repo.revision("HEAD"))
        self.assertEqual(committed.stats["skipped"], ["binary.js"])
        self.assertNotIn("binary.js", committed.files)

    def test_source_size_limit_includes_exact_boundary(self):
        (self.root / "at_limit.py").write_bytes(b"#" + b"x" * (MAX_BYTES - 1))
        (self.root / "oversize.py").write_bytes(b"#" + b"x" * MAX_BYTES)
        self.git("add", "at_limit.py", "oversize.py")
        self.git("commit", "-qm", "Add size-limit fixtures")
        repo = Repository(self.root)
        for revision in (None, repo.revision("HEAD")):
            with self.subTest(revision=revision):
                snapshot = repo.snapshot(revision)
                self.assertIn("at_limit.py", snapshot.files)
                self.assertNotIn("oversize.py", snapshot.sources)
                self.assertEqual(snapshot.stats["skipped"], ["oversize.py"])

    def test_skipped_head_file_does_not_look_deleted(self):
        (self.root / "lib.js").write_bytes(b"\x00")
        report = Comparison(*Repository(self.root).compare("HEAD")).impact()
        self.assertEqual(report["skipped_paths"], ["lib.js"])
        self.assertEqual(report["changed_files"], [])
        self.assertEqual(report["summary"]["changed_symbols"], 0)

    def test_reverse_traversal_visits_dependency_cycle_once(self):
        self.write("a.py", "from b import step_b\n\ndef step_a():\n    return step_b() + 1\n")
        self.write("b.py", "from a import step_a\n\ndef step_b():\n    return step_a()\n")
        self.git("add", "a.py", "b.py")
        self.git("commit", "-qm", "Add circular imports and calls")
        self.write("a.py", "from b import step_b\n\ndef step_a():\n    return step_b() + 2\n")
        comparison = Comparison(*Repository(self.root).compare("HEAD"))
        self.assertEqual(comparison.distances(0), {"a.py::step_a": 0})
        self.assertEqual(comparison.distances(None), {"a.py::step_a": 0, "b.py::step_b": 1})
        self.assertIn(("a.py", "b.py", "imports"), comparison.edges)
        self.assertIn(("b.py", "a.py", "imports"), comparison.edges)

    def test_minimum_budget_retains_hunk_when_definition_does_not_fit(self):
        body = "    # Pricing logic with enough words to exceed a small token budget.\n" * 40
        self.write("fat.py", f"def rate():\n{body}    return 10\n")
        self.git("add", "fat.py")
        self.git("commit", "-qm", "Add long definition")
        self.write("fat.py", f"def rate():\n{body}    return 12\n")
        result = Comparison(*Repository(self.root).compare("HEAD")).context(128)
        (entry,) = result["included"]
        self.assertTrue(entry["partial"])
        self.assertEqual(entry["changes"][0]["added"], "    return 12")
        self.assertNotIn("source", entry)
        self.assertLessEqual(token_count(result), 128)

    def test_minimum_budget_falls_back_to_metadata_for_oversized_hunk(self):
        self.write("fat.py", 'def rate():\n    return "short"\n')
        self.git("add", "fat.py")
        self.git("commit", "-qm", "Add rates")
        self.write("fat.py", 'def rate():\n    return "' + "large entry " * 600 + '"\n')
        result = Comparison(*Repository(self.root).compare("HEAD")).context(128)
        (entry,) = result["included"]
        self.assertEqual(entry["id"], "fat.py::rate")
        self.assertTrue(entry["partial"])
        self.assertNotIn("source", entry)
        self.assertNotIn("changes", entry)
        self.assertLessEqual(token_count(result), 128)

    def test_slice_rejects_out_of_range_budgets(self):
        comparison = Comparison(*Repository(self.root).compare("HEAD"))
        for budget in (127, 100_001):
            with self.subTest(budget=budget), self.assertRaisesRegex(ValueError, "between"):
                comparison.context(budget)

    def test_js_star_exports_resolve_through_cycle_and_exclude_default(self):
        self.write(
            "origin.mjs", "export function named() {}\nexport default function hidden() {}\n"
        )
        self.write("barrel.mjs", "export * from './cycle.mjs'\nexport * from './origin.mjs'\n")
        self.write("cycle.mjs", "export * from './barrel.mjs'\n")
        self.write(
            "consumer.mjs",
            "import hidden, { named as local } from './cycle.mjs'\n"
            "export function run() { local(); hidden(); }\n",
        )
        graph = Graph(Repository(self.root).snapshot())
        self.assertIn(("consumer.mjs::run", "origin.mjs::named", "calls"), graph.edges)
        self.assertNotIn(("consumer.mjs::run", "origin.mjs::hidden", "calls"), graph.edges)

    def test_ts_named_reexport_chain_resolves_js_import_extension(self):
        self.write("src/chain.ts", "export { rate as publicRate } from './rates-index.js'\n")
        self.write(
            "src/consumer.ts",
            "import { publicRate as rate } from './chain.js'\n"
            "export function run() { return rate() }\n",
        )
        graph = Graph(Repository(self.root).snapshot())
        self.assertIn(("src/consumer.ts::run", "src/rates.ts::getRate", "calls"), graph.edges)

    def test_go_receiver_disambiguates_pointer_and_value_methods(self):
        self.write(
            "receiver.go",
            "package example\n"
            "type Primary struct{}\n"
            "type Backup struct{}\n"
            "func (p *Primary) run() int { return p.read() }\n"
            "func (p *Primary) read() int { return 1 }\n"
            "func (b Backup) run() int { return b.read() }\n"
            "func (b Backup) read() int { return 2 }\n",
        )
        graph = Graph(Repository(self.root).snapshot())
        receiver_calls = {edge for edge in graph.edges if edge[0].startswith("receiver.go::")}
        self.assertEqual(
            receiver_calls,
            {
                ("receiver.go::Primary.run", "receiver.go::Primary.read", "calls"),
                ("receiver.go::Backup.run", "receiver.go::Backup.read", "calls"),
            },
        )

    def test_renamed_function_keeps_old_and_new_call_edges(self):
        self.write("app/model.py", FIXTURE["app/model.py"].replace("value", "renamed"))
        self.write("app/cli.py", FIXTURE["app/cli.py"].replace(".value()", ".renamed()"))
        repo = Repository(self.root)
        comparison = Comparison(*repo.compare("HEAD"))
        report = comparison.impact()
        caller = "app/cli.py::show"
        old, new = "app/model.py::value", "app/model.py::renamed"
        nodes = {row["id"]: row for row in report["nodes"]}
        self.assertTrue(nodes[old]["deleted"])
        self.assertFalse(nodes[new]["deleted"])
        self.assertEqual(nodes[old]["state"], "changed")
        self.assertEqual(nodes[new]["state"], "changed")
        provenance = {
            row["target"]: row["revision"]
            for row in report["edges"]
            if row["source"] == caller and row["kind"] == "calls"
        }
        self.assertEqual(provenance, {old: "base", new: "head"})

    def test_unchanged_repository_returns_empty_impact_and_context(self):
        repo = Repository(self.root)
        for head in (None, "HEAD"):
            with self.subTest(head=head):
                comparison = Comparison(*repo.compare("HEAD", head))
                report = comparison.impact()
                for key in ("changed_files", "nodes", "edges", "routes"):
                    self.assertEqual(report[key], [])
                self.assertEqual(report["summary"]["impacted_modules"], 0)
                result = comparison.context(128)
                self.assertEqual(result["included"], [])
                self.assertEqual(result["omitted"], 0)
                self.assertLessEqual(token_count(result), 128)

    def test_mcp_through_real_stdio_transport(self):
        self.write("src/rates.ts", FIXTURE["src/rates.ts"].replace("20", "21"))

        async def exercise():
            params = StdioServerParameters(
                command=sys.executable, args=["-m", "blastmap.cli", "--repo", str(self.root), "mcp"]
            )
            with anyio.fail_after(25):
                async with stdio_client(params) as (read, write):
                    async with ClientSession(read, write) as client:
                        await client.initialize()
                        listed = await client.list_tools()
                        self.assertEqual(
                            {item.name for item in listed.tools},
                            {
                                "index_repository",
                                "dependency_graph",
                                "pr_blast_radius",
                                "slice_pr_context",
                            },
                        )
                        indexed = await client.call_tool("index_repository", {})
                        self.assertEqual(
                            json.loads(indexed.content[0].text)["files"], len(FIXTURE) - 1
                        )
                        graph = await client.call_tool("dependency_graph", {"path": "src/rates.ts"})
                        self.assertTrue(json.loads(graph.content[0].text)["edges"])
                        report = await client.call_tool("pr_blast_radius", {"base": "HEAD"})
                        self.assertFalse(report.isError, report.content)
                        self.assertIn(
                            "/order",
                            {
                                route["pattern"]
                                for route in json.loads(report.content[0].text)["routes"]
                            },
                        )
                        result = await client.call_tool(
                            "slice_pr_context", {"base": "HEAD", "budget": 400}
                        )
                        self.assertFalse(result.isError, result.content)
                        self.assertIsNone(result.structuredContent)
                        self.assertEqual(len(result.content), 1)
                        self.assertLessEqual(
                            len(tokenizer().encode_ordinary(result.content[0].text)), 400
                        )

        anyio.run(exercise)


if __name__ == "__main__":
    unittest.main()
