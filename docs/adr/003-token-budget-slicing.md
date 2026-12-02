# 003 · Enforce a token budget on the context slice

**Status:** Accepted

## Context

Whole files can consume a review agent's context window even when a change touches a handful of definitions. The consumer needs a measurable bound on the returned source and metadata.

## Decision

Order candidates by change-seed status, distance from the diff, unit kind, and stable identifier. The candidate set contains changed units, their transitive dependents within the requested depth, and direct dependencies of changed units. For each candidate, try its source and any applicable hunks together. If they exceed the budget, try hunks without source, then location and role metadata. Mark partially included entries and count omitted candidates.

Measure the entire compact JSON payload, including field names and metadata, using the `o200k_base` tokenizer. MCP sends that payload in a single text block.

## Trade-offs

The deterministic, greedy order makes repeated runs comparable and favors evidence nearest the change. Some large definitions may appear only as metadata. Rankings use graph distance as a relevance signal, and different model tokenizers or client-added context can produce different totals.
