set windows-shell := ["powershell.exe", "-NoLogo", "-Command"]

default: harness

harness:
    python harness/runner.py

ai-score:
    python -m apps.ops.ai_guideline_scorecard --record

test:
    pytest tests -v

verify: harness test

e2e:
    pytest tests/test_e2e_browser_playwright.py -v

audit-vault:
    python -m apps.ops.auto_qa --vault-only

qa:
    python -m apps.ops.auto_qa --full

install-hooks:
    python -m apps.ops.auto_qa --install-git-hook

dev:
    python -m apps.web.server

ingest-demo:
    python -c "from pathlib import Path; from apps.core.paths import AppPaths; from apps.db.seed import seed_demo_workspace; from apps.db.store import DatabaseStore; p = AppPaths.from_env(); s = DatabaseStore(p.storage_dir / 'moa_mini.db'); print(seed_demo_workspace(s, p, Path('contracts')))"

evolve-demo:
    python -c "from pathlib import Path; from apps.connectors.figma import build_synthetic_figma_files, sync_figma_designs; from apps.core.paths import AppPaths; from apps.db.seed import DEFAULT_DEMO_SALT; from apps.db.store import DatabaseStore; p = AppPaths.from_env(); s = DatabaseStore(p.storage_dir / 'moa_mini.db'); print(sync_figma_designs(s, p, build_synthetic_figma_files(), salt=DEFAULT_DEMO_SALT))"

nightly-evolve:
    python -m apps.evolve.worker

backup-verify:
    python -m apps.ops.backup

dd-package:
    python -m apps.ops.dd_package

export-seed:
    python -m apps.ops.seed_bundle export ./data/moa-seed-bundle.json
