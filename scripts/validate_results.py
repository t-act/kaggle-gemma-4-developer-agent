import argparse
import json
import sys
from pathlib import Path

from src.bundle import bundle_sha256
from src.evalsets import validate_evalset
from src.experiment import check_config
from src.paths import EVALSETS_DIR, EXPERIMENTS_DIR, RESULTS_FILE
from src.results import load_all


def main():
    parser = argparse.ArgumentParser(description="実験の config.yaml・agent/・results.json と、評価セットを検証する")
    parser.add_argument("--experiments-dir", type=Path, default=EXPERIMENTS_DIR)
    args = parser.parse_args()

    n_errors = 0

    def report(label, errors, warnings):
        nonlocal n_errors
        for e in errors:
            print(f"[ERROR] {label}: {e}")
        for w in warnings:
            print(f"[WARN]  {label}: {w}")
        n_errors += len(errors)

    for path in sorted(EVALSETS_DIR.glob("*.json")):
        report(path.name, validate_evalset(json.loads(path.read_text()), path.stem), [])

    exp_dirs = sorted(p for p in args.experiments_dir.iterdir() if p.is_dir())
    known_ids = {p.name for p in exp_dirs}
    # results.json は最初の run で作られるため、まだない実験は config.yaml と agent/ だけを検査する
    for exp_dir in exp_dirs:
        if not (exp_dir / RESULTS_FILE).exists():
            report(exp_dir.name, *check_config(exp_dir, known_ids))

    results = load_all(args.experiments_dir, bundle_sha256_fn=bundle_sha256)
    for path, _, errors, warnings in results:
        report(path.parent.name, errors, warnings)

    print(f"実験 {len(exp_dirs)} 件（results.json あり {len(results)} 件）を検証: エラー {n_errors} 件")
    sys.exit(1 if n_errors else 0)


if __name__ == "__main__":
    main()
