# 001 · Use Tree-sitter and SQLite instead of LSP

**Status:** Accepted

## Context

A Git comparison can span two immutable revisions and an uncommitted working tree. Each snapshot may include several languages and may be missing build dependencies or contain incomplete source.

## Decision

Use Tree-sitter grammars to extract syntax-level definitions, calls, imports, and route registrations. Persist the extracted facts in a local SQLite database keyed by schema version, grammar extension, and SHA-256 of file contents. Resolve cross-file relationships separately for each snapshot so a cached file can still resolve differently when its dependencies change.

## Trade-offs

Parsing needs no language server, project build, or package install in the target repository. Identical bytes can reuse an extraction across files and revisions. Tree-sitter can still return partial trees for invalid source, and the report flags those files. An LSP-backed approach could provide richer name and type resolution but would add server lifecycle, project configuration, and language-specific setup for each revision. BlastMap reports unresolved or ambiguous calls and treats its graph as a static estimate.
