from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .syntax import GRAMMARS, extract

SCHEMA = 3
MAX_BYTES = 2_000_000


@dataclass
class Snapshot:
    revision: str
    sources: dict[str, bytes]
    files: dict
    stats: dict


class Repository:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.root = Path(self.git("rev-parse", "--show-toplevel").decode("utf-8").strip()).resolve()
        self.cache = self.root / ".blastmap" / "index.sqlite3"

    def git(self, *args):
        command = ["git", "-C", str(self.root), *args]
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        if result.returncode:
            raise ValueError(result.stderr.decode("utf-8", errors="replace").strip())
        return result.stdout

    def revision(self, ref):
        return (
            self.git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
            .decode()
            .strip()
        )

    def compare(self, base, head=None, merge_base=True):
        base_ref = self.revision(base)
        head_ref = self.revision(head or "HEAD")
        if merge_base:
            base_ref = self.git("merge-base", base_ref, head_ref).decode().strip()
        return self.snapshot(base_ref), self.snapshot(head_ref if head else None)

    @staticmethod
    def relevant(path):
        parsed = PurePosixPath(path)
        return parsed.suffix in GRAMMARS or parsed.name == "go.mod"

    def sources(self, revision=None):
        return self.commit_sources(revision) if revision else self.worktree_sources()

    def worktree_sources(self):
        paths = self.git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
        sources, skipped = {}, []
        for path in sorted(set(os.fsdecode(item) for item in paths.split(b"\0") if item)):
            if not self.relevant(path) or ".blastmap" in PurePosixPath(path).parts:
                continue
            target = self.root / path
            try:
                if (
                    target.is_symlink()
                    or any(parent.is_symlink() for parent in target.parents if parent != self.root)
                    or not target.resolve().is_relative_to(self.root)
                ):
                    skipped.append(path)
                    continue
                if not target.is_file():
                    continue
                with target.open("rb") as stream:
                    source = stream.read(MAX_BYTES + 1)
                if len(source) > MAX_BYTES or b"\0" in source:
                    skipped.append(path)
                else:
                    sources[path] = source
            except OSError:
                skipped.append(path)
        return sources, sorted(skipped)

    def commit_sources(self, revision):
        items = self.git("ls-tree", "-r", "-z", "--full-tree", revision)
        by_oid, skipped, sources = {}, [], {}
        for item in filter(None, items.split(b"\0")):
            metadata, raw_path = item.split(b"\t", 1)
            mode, kind, oid = metadata.split()
            path = os.fsdecode(raw_path)
            if not self.relevant(path) or ".blastmap" in PurePosixPath(path).parts:
                continue
            if kind != b"blob" or mode == b"120000":
                skipped.append(path)
                continue
            by_oid.setdefault(oid, []).append(path)

        if not by_oid:
            return sources, skipped

        command = ["git", "-C", str(self.root), "cat-file"]
        sizes = subprocess.run(
            command + ["--batch-check"],
            input=b"\n".join(by_oid) + b"\n",
            check=True,
            capture_output=True,
            timeout=120,
        )
        selected = []
        for row in sizes.stdout.splitlines():
            oid, _, length = row.split()
            if int(length) <= MAX_BYTES:
                selected.append(oid)
            else:
                skipped.extend(by_oid[oid])
        if not selected:
            return sources, sorted(skipped)
        data = subprocess.run(
            command + ["--batch"],
            input=b"\n".join(selected) + b"\n",
            check=True,
            capture_output=True,
            timeout=120,
        ).stdout
        offset = 0
        for expected in selected:
            end = data.index(b"\n", offset)
            oid, _, length = data[offset:end].split()
            if oid != expected:
                raise ValueError("Unexpected response from git cat-file")
            offset = end + 1
            source = data[offset : offset + int(length)]
            offset += len(source) + 1
            if b"\0" in source:
                skipped.extend(by_oid[oid])
                continue
            for path in by_oid[oid]:
                sources[path] = source
        return sources, sorted(skipped)

    def snapshot(self, revision=None, *, overlay=None):
        sources, skipped = self.sources(revision)
        if overlay:
            sources.update(overlay)
        self.cache.parent.mkdir(exist_ok=True)
        files, pending = {}, {}
        reused = 0
        with closing(sqlite3.connect(self.cache, timeout=30, isolation_level=None)) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS parse_cache (
                  schema INTEGER, suffix TEXT, hash TEXT, payload TEXT NOT NULL,
                  PRIMARY KEY (schema, suffix, hash)
                )
            """)
            for path, source in sorted(sources.items()):
                suffix = PurePosixPath(path).suffix
                if suffix not in GRAMMARS:
                    continue
                key = (SCHEMA, suffix, hashlib.sha256(source).hexdigest())
                hit = connection.execute(
                    "SELECT payload FROM parse_cache WHERE schema=? AND suffix=? AND hash=?", key
                ).fetchone()
                if hit:
                    files[path] = json.loads(hit[0])
                    reused += 1
                elif key in pending:
                    files[path] = pending[key]
                    reused += 1
                else:
                    files[path] = pending[key] = extract(path, source)
            connection.execute("BEGIN")
            try:
                connection.executemany(
                    "INSERT OR IGNORE INTO parse_cache VALUES (?, ?, ?, ?)",
                    ((*key, json.dumps(value)) for key, value in pending.items()),
                )
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
        stats = dict(
            files=len(files),
            parsed=len(pending),
            reused=reused,
            skipped=skipped,
            parse_errors=[path for path, ir in files.items() if ir["errors"]],
        )
        return Snapshot(revision or "WORKTREE", sources, files, stats)
