from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from blastmap.analysis import ENCODING, Comparison, source_lines, token_count
from blastmap.repository import Repository

CASES = [
    dict(
        name="Flask",
        directory="flask",
        language="Python",
        tag="3.1.0",
        url="https://github.com/pallets/flask.git",
        commit="ab8149664182b662453a563161aa89013c806dc9",
        path="src/flask/sansio/app.py",
        symbol="App._find_error_handler",
        callers=[
            f"src/flask/app.py::Flask.{name}"
            for name in ("handle_exception", "handle_http_exception", "handle_user_exception")
        ],
    ),
    dict(
        name="Express",
        directory="express",
        language="JavaScript",
        tag="4.21.2",
        url="https://github.com/expressjs/express.git",
        commit="1faf228935aa0a13111f92c28ee795be64ce3f0f",
        path="lib/utils.js",
        symbol="exports.compileETag",
        callers=["lib/application.js::app.set"],
    ),
    dict(
        name="Redux Toolkit",
        directory="toolkit",
        language="TypeScript",
        tag="v2.6.1",
        url="https://github.com/reduxjs/redux-toolkit.git",
        commit="ac26766267f663d7d8251008a2e5f8b3166396ff",
        path="packages/toolkit/src/createReducer.ts",
        symbol="createReducer",
        callers=["packages/toolkit/src/createSlice.ts::buildCreateSlice.createSlice.buildReducer"],
    ),
    dict(
        name="chi",
        directory="chi",
        language="Go",
        tag="v5.2.1",
        url="https://github.com/go-chi/chi.git",
        commit="71307f9b7e4e9527638bc951c42b782cd1560331",
        path="mux.go",
        symbol="Mux.handle",
        callers=[
            f"mux.go::Mux.{name}"
            for name in (
                "Connect",
                "Delete",
                "Get",
                "Handle",
                "HandleFunc",
                "Head",
                "Method",
                "Mount",
                "Options",
                "Patch",
                "Post",
                "Put",
                "Trace",
            )
        ],
    ),
]


def run_case(root, cache, case, budget):
    checkout = root / case["directory"]
    if not checkout.exists():
        subprocess.run(
            [
                "git",
                "-c",
                "advice.detachedHead=false",
                "clone",
                "--quiet",
                "--depth",
                "1",
                "--branch",
                case["tag"],
                case["url"],
                str(checkout),
            ],
            check=True,
        )
    repo = Repository(checkout)
    repo.cache = cache / f"{case['directory']}.sqlite3"
    revision = repo.revision("HEAD")
    if revision != case["commit"]:
        raise ValueError(f"{checkout}: expected {case['commit']}, got {revision}")
    before = repo.snapshot(revision)
    path = case["path"]
    symbol = next(item for item in before.files[path]["symbols"] if item["key"] == case["symbol"])
    original = before.sources[path]
    lines = original.splitlines(keepends=True)
    index = symbol["start"] - 1
    line = lines[index]
    # A controlled whitespace-only edit changes one definition's first line in memory.
    # The dependency oracle is the manually inspected set of direct caller definitions.
    lines[index] = line.rstrip(b"\r\n") + b" " + line[len(line.rstrip(b"\r\n")) :]
    after = repo.snapshot(revision, overlay={path: b"".join(lines)})
    comparison = Comparison(before, after)
    result = comparison.context(budget)
    truth = {f"{path}::{case['symbol']}", *case["callers"]}
    full_paths = {key.split("::", 1)[0] for key in truth}
    baseline = dict(
        files=[
            dict(path=file, source="\n".join(source_lines(after.sources[file])))
            for file in sorted(full_paths)
        ]
    )
    found = {entry["id"] for entry in result["included"] if entry.get("source")}
    baseline_tokens = token_count(baseline)
    tokens = token_count(result)
    return dict(
        repository=case["name"],
        url=case["url"].removesuffix(".git"),
        tag=case["tag"],
        commit=revision,
        language=case["language"],
        indexed_files=len(after.files),
        baseline_files=sorted(full_paths),
        baseline_tokens=baseline_tokens,
        slice_tokens=tokens,
        reduction_pct=round(100 * (1 - tokens / baseline_tokens), 1),
        evidence_found=len(truth & found),
        evidence_total=len(truth),
        missing_evidence=sorted(truth - found),
        warm_parsed=after.stats["parsed"],
        warm_reused=after.stats["reused"],
    )


def main():
    parser = argparse.ArgumentParser(
        description="Measure context tokens and known caller retention"
    )
    parser.add_argument(
        "--repos", type=Path, required=True, help="directory for pinned public Git clones"
    )
    parser.add_argument("--budget", type=int, default=4500)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    args.repos.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="blastmap-benchmark-") as directory:
        rows = [
            run_case(args.repos.resolve(), Path(directory), case, args.budget) for case in CASES
        ]
    base, sliced = (
        sum(row["baseline_tokens"] for row in rows),
        sum(row["slice_tokens"] for row in rows),
    )
    results = dict(
        encoding=ENCODING,
        budget=args.budget,
        cases=rows,
        total=dict(
            baseline_tokens=base,
            slice_tokens=sliced,
            reduction_pct=round(100 * (1 - sliced / base), 1),
            evidence_found=sum(row["evidence_found"] for row in rows),
            evidence_total=sum(row["evidence_total"] for row in rows),
        ),
    )
    output = json.dumps(results, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    print(output, end="")


if __name__ == "__main__":
    main()
