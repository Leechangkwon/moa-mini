"""Online SQLite backup + automated integrity_check & SHA-256 audit chain verification."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from apps.core.paths import AppPaths
from apps.db.store import DatabaseStore, utc_iso


def create_verified_sqlite_backup(
    store: DatabaseStore,
    backup_dir: Path,
) -> dict[str, Any]:
    """Perform online SQLite backup, then independently verify PRAGMA integrity_check and audit chain."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_path = backup_dir / f"moa_mini_{stamp}.db"

    with store.connection() as src_conn:
        dst_conn = sqlite3.connect(str(backup_path), timeout=30.0)
        try:
            src_conn.backup(dst_conn)
            dst_conn.commit()
        finally:
            dst_conn.close()

    sha256_hex = hashlib.sha256(backup_path.read_bytes()).hexdigest()

    verify_store = DatabaseStore(backup_path)
    with verify_store.connection() as v_conn:
        integrity_row = v_conn.execute("PRAGMA integrity_check").fetchone()
        integrity_result = str(integrity_row[0]) if integrity_row else "unknown"
    chain_result = verify_store.verify_audit_chain()

    manifest = {
        "created_at": utc_iso(),
        "backup_file": backup_path.name,
        "sha256": sha256_hex,
        "integrity_check": integrity_result,
        "audit_chain_valid": bool(chain_result["valid"]),
        "audit_count": int(chain_result["count"]),
    }
    manifest_path = backup_dir / "backup-manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    ok = integrity_result.lower() == "ok" and bool(chain_result["valid"])
    store.log_audit(
        "system_ops",
        "backup_verify",
        "sqlite_backup",
        backup_path.name,
        "allow:backup_verified" if ok else "deny:backup_corrupted",
        manifest,
    )
    return {
        "backup_path": str(backup_path),
        "manifest_path": str(manifest_path),
        "sha256": sha256_hex,
        "integrity_check": integrity_result,
        "audit_chain_valid": bool(chain_result["valid"]),
        "audit_count": int(chain_result["count"]),
        "verified": ok,
    }


if __name__ == "__main__":
    app_paths = AppPaths.from_env(os.environ)
    db_store = DatabaseStore(app_paths.storage_dir / "moa_mini.db")
    db_store.init_schema()
    res = create_verified_sqlite_backup(db_store, app_paths.storage_dir / "backups")
    print(json.dumps(res, ensure_ascii=False, indent=2))
