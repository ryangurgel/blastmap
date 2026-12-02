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
from blastmap.repository import Repository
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
