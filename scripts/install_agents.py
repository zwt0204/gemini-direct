#!/usr/bin/env python3
"""Safely sync the two Gemini Direct manifests (stdlib only)."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

OLD_PROJECT = "4c85d79c83f93daf3bf8e6d734214221e9289bda4c4ebd33fe83b44cd1087ce4"
MANIFESTS = {"gemini-web-project": "gemini-project-agent.md", "gemini-web-plan": "gemini-plan-agent.md"}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def reject_symlinks(path):
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError(f"Refusing symlink path: {part}")


def atomic_write(target, data):
    fd, temporary = tempfile.mkstemp(prefix=".agent-", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def sync_agents(source_dir, agents_dir, *, dry_run=False, force=False):
    results, prepared, changed = [], [], []
    source_dir, agents_dir = Path(source_dir), Path(agents_dir)
    for name, filename in MANIFESTS.items():
        source = source_dir / filename
        target = agents_dir / name / "agent.md"
        reject_symlinks(source)
        reject_symlinks(target)
        existing = target.read_bytes() if target.exists() else None
        data = source.read_bytes()
        if existing == data:
            action = "unchanged"
        elif existing is not None and not force and not (name == "gemini-web-project" and digest(existing) == OLD_PROJECT):
            action = "preserved-custom"
        else:
            action = "update" if existing is not None else "create"
        prepared.append((target, data, existing, action))
        results.append({"name": name, "action": action, "path": str(target), "dry_run": dry_run})
    if dry_run:
        return results
    try:
        for target, data, existing, action in prepared:
            if action not in ("update", "create"):
                continue
            reject_symlinks(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            if existing is not None:
                backup = target.with_name(f"agent.md.backup-{time.time_ns()}")
                with backup.open("xb") as stream:
                    stream.write(existing)
            atomic_write(target, data)
            changed.append((target, existing))
    except Exception:
        for target, existing in reversed(changed):
            if existing is None:
                target.unlink()
            else:
                atomic_write(target, existing)
        raise
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, default=Path(__file__).resolve().parents[1] / "app")
    parser.add_argument("--agents-dir", type=Path, default=Path.home() / ".gemini/config/agents")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    print(json.dumps(sync_agents(args.source_dir, args.agents_dir, dry_run=args.dry_run, force=args.force), indent=2))


if __name__ == "__main__":
    main()
