from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent

from .analysis import Comparison, compact, graph_document
from .graph import Graph


def run(repo):
    server = FastMCP(
        "BlastMap",
        instructions="Inspect static dependencies and slice review context for the configured Git repository.",
    )

    @server.tool()
    def index_repository(revision: str | None = None) -> dict:
        """Index a Git revision or the worktree and return cache and resolution statistics."""
        graph = Graph(repo.snapshot(repo.revision(revision) if revision else None))
        return dict(
            graph.snapshot.stats,
            nodes=len(graph.nodes),
            edges=len(graph.edges),
            ambiguous_calls=graph.ambiguous,
            unresolved_calls=graph.unresolved,
        )

    @server.tool()
    def dependency_graph(path: str, revision: str | None = None) -> dict:
        """Return the direct call and import graph around one exact repository-relative source path."""
        graph = Graph(repo.snapshot(repo.revision(revision) if revision else None))
        if path not in graph.snapshot.files:
            raise ValueError(f"Unknown source file: {path}")
        doc = graph_document(graph)
        endpoints = {node["id"] for node in doc["nodes"] if node["path"] == path}
        edges = [
            edge
            for edge in doc["edges"]
            if edge["source"] in endpoints or edge["target"] in endpoints
        ]
        endpoints.update(edge[direction] for edge in edges for direction in ("source", "target"))
        return dict(nodes=[node for node in doc["nodes"] if node["id"] in endpoints], edges=edges)

    @server.tool()
    def pr_blast_radius(
        base: str, head: str | None = None, depth: int | None = None, merge_base: bool = True
    ) -> dict:
        """Return changed symbols, transitive dependents, and statically identified routes for a Git comparison."""
        if depth is not None and depth < 0:
            raise ValueError("Depth must be nonnegative")
        return Comparison(*repo.compare(base, head, merge_base)).impact(depth)

    @server.tool()
    def slice_pr_context(
        base: str,
        head: str | None = None,
        budget: int = 2500,
        depth: int | None = None,
        merge_base: bool = True,
    ) -> CallToolResult:
        """Return a token-bounded source slice and changed hunks, prioritized by graph distance."""
        if depth is not None and depth < 0:
            raise ValueError("Depth must be nonnegative")
        context = Comparison(*repo.compare(base, head, merge_base)).context(budget, depth)
        return CallToolResult(content=[TextContent(type="text", text=compact(context))])

    server.run(transport="stdio")
