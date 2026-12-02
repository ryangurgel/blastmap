# 002 · Build separate graphs for base and head

**Status:** Accepted

## Context

A head-only graph loses the edges that pointed to a removed or renamed definition. Those prior callers are often where a reviewer needs to check for regressions.

## Decision

Index and resolve each snapshot independently. Map changed lines to the smallest overlapping units in each revision. Walk reverse edges from these change seeds using the union of both graphs, with each reported edge marked `base`, `head`, or `both`. A rename is represented as an old and a new identity. The slicer can return the deleted definition's source from the base.

## Trade-offs

Either snapshot can contribute dependents, and the hash cache reuses parse results for unchanged files. A transitive path may combine edges from both revisions and therefore describe potential review scope without existing end-to-end in either snapshot. Inspect edge provenance to distinguish those cases.
