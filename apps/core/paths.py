"""Cross-platform path utilities with macOS APFS NFD->NFC normalization and traversal guards."""

from __future__ import annotations

import os
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


def nfc_name(name: str) -> str:
    """Normalize filenames to Unicode NFC so macOS NFD and Windows/Linux match identically."""
    return unicodedata.normalize("NFC", name)


def safe_join(root: Path, rel: str) -> Path:
    """Resolve a relative path safely inside root, rejecting traversal and symlink escapes."""
    if not rel or "\x00" in rel:
        raise ValueError("Invalid empty or null-byte relative path")

    normalized_rel = nfc_name(rel).replace("\\", "/")
    if normalized_rel.startswith("/") or (len(normalized_rel) >= 2 and normalized_rel[1] == ":"):
        raise ValueError(f"Absolute or drive-prefixed path is forbidden: {rel}")

    posix_rel = PurePosixPath(normalized_rel)
    clean_parts: list[str] = []
    for part in posix_rel.parts:
        if part in ("", "."):
            continue
        if part == ".." or ":" in part:
            raise ValueError(f"Path traversal or illegal segment rejected: {rel}")
        clean_parts.append(nfc_name(part))

    if not clean_parts:
        raise ValueError("Relative path resolves to root itself")

    resolved_root = root.resolve()
    candidate = resolved_root
    for segment in clean_parts:
        candidate = candidate / segment
        if candidate.exists() and candidate.is_symlink():
            target = candidate.resolve()
            if not target.is_relative_to(resolved_root):
                raise ValueError(f"Symlink escapes root directory: {candidate}")

    resolved_candidate = candidate.resolve()
    if not resolved_candidate.is_relative_to(resolved_root):
        raise ValueError(f"Resolved path escapes root directory: {resolved_candidate}")
    return resolved_candidate


@dataclass(frozen=True)
class AppPaths:
    data_root: Path
    config_dir: Path
    storage_dir: Path
    bronze_dir: Path
    phi_vault_dir: Path
    silver_dir: Path
    gold_dir: Path
    vault_dir: Path
    snapshots_dir: Path
    backups_dir: Path
    logs_dir: Path

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "AppPaths":
        source = env if env is not None else os.environ
        raw_root = source.get("MOA_DATA_ROOT") or "./data"
        data_root = Path(nfc_name(raw_root)).expanduser().resolve()
        raw_cfg = source.get("MOA_CONFIG_DIR")
        config_dir = (
            Path(nfc_name(raw_cfg)).expanduser().resolve()
            if raw_cfg
            else data_root / "config"
        )
        archive_root = data_root / "archive"
        return cls(
            data_root=data_root,
            config_dir=config_dir,
            storage_dir=data_root / "storage",
            bronze_dir=archive_root / "bronze",
            phi_vault_dir=archive_root / "phi-vault",
            silver_dir=archive_root / "silver",
            gold_dir=archive_root / "gold",
            vault_dir=archive_root / "vault",
            snapshots_dir=archive_root / "snapshots",
            backups_dir=data_root / "backups",
            logs_dir=data_root / "logs",
        )
