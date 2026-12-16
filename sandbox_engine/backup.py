"""Backups of the graph: one graph file per backup, with its checksum.

A backup is read out of HydraDB (or a graph file) and can be restored into
either, so it does not depend on the node's on-disk format.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import hydra_graph
from . import memory_graph

__all__ = ["BackupError", "DEFAULT_BACKUP_ROOT", "DEFAULT_RETENTION", "create_backup",
           "list_backups", "restore_backup", "verify_backup"]

DEFAULT_BACKUP_ROOT = "data/backups"
DEFAULT_RETENTION = 5
_PAYLOAD = "graph.db"
_MANIFEST = "manifest.json"

Target = Path | hydra_graph.HydraTarget


class BackupError(RuntimeError):
    """The backup or restore did not happen."""


def _digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _rows(target: Target) -> Any:
    if isinstance(target, hydra_graph.HydraTarget):
        with hydra_graph.connect(target) as connection:
            if not hydra_graph.version(connection):
                raise BackupError(f"there is no graph in {target} to back up")
            return hydra_graph.dump(connection)
    if not Path(target).is_file():
        raise BackupError(f"there is no graph at {target} to back up")
    return memory_graph.read_file(Path(target))


def create_backup(target: Target, root: Path, *, retention: int = DEFAULT_RETENTION) -> dict[str, Any]:
    rows = _rows(target)
    backup_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    folder = Path(root) / backup_id
    folder.mkdir(parents=True)
    memory_graph.write_file(folder / _PAYLOAD, rows)
    total = sum(len(v) for v in rows.values())
    # Written last: a folder without a manifest is an interrupted backup.
    (folder / _MANIFEST).write_text(
        json.dumps({"rows": total, "sha256": _digest(folder / _PAYLOAD)}), encoding="utf-8")
    if retention > 0:
        for old in [b for b in list_backups(root) if b["complete"]][retention:]:
            shutil.rmtree(Path(root) / old["backup_id"])
    return {"backup_id": backup_id, "path": folder, "rows": total}


def list_backups(root: Path) -> list[dict[str, Any]]:
    """Newest first."""
    found = []
    for folder in sorted(Path(root).glob("*Z"), reverse=True):
        manifest = folder / _MANIFEST
        entry = {"backup_id": folder.name, "complete": manifest.is_file()}
        if entry["complete"]:
            entry |= json.loads(manifest.read_text(encoding="utf-8"))
        found.append(entry)
    return found


def verify_backup(root: Path, backup_id: str) -> dict[str, Any]:
    if Path(backup_id).name != backup_id:
        raise BackupError(f"not a backup id: {backup_id!r}")
    folder = Path(root) / backup_id
    if not (folder / _MANIFEST).is_file() or not (folder / _PAYLOAD).is_file():
        raise BackupError(f"no complete backup {backup_id} in {root}")
    manifest = json.loads((folder / _MANIFEST).read_text(encoding="utf-8"))
    if _digest(folder / _PAYLOAD) != manifest["sha256"]:
        raise BackupError(f"backup {backup_id} does not match its checksum")
    return {"backup_id": backup_id, "path": folder, **manifest}


def restore_backup(target: Target, root: Path, backup_id: str, *, confirm: bool = False) -> None:
    """Replace the graph at *target* with a verified backup. Stop the server first."""
    if not confirm:
        raise BackupError("restore replaces the graph; re-run with --confirm")
    checked = verify_backup(root, backup_id)
    rows = memory_graph.read_file(checked["path"] / _PAYLOAD)
    if isinstance(target, hydra_graph.HydraTarget):
        # If the load is interrupted, run the restore again: the backup is untouched.
        with hydra_graph.connect(target) as connection:
            hydra_graph.drop(connection)
        hydra_graph.load(rows, target)
    else:
        memory_graph.write_file(Path(target), rows)
