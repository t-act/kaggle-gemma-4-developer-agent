import argparse
import sys

from src.bundle import (
    build_zip,
    bundle_files,
    bundle_sha256,
    compile_check,
    load_eval_config,
    projected_scorer_hours,
    static_check,
)
from src.paths import AGENT_DIR, BUNDLE_FILE, EXPERIMENTS_DIR
from src.results import load_results, results_path


def main():
    parser = argparse.ArgumentParser(
        description="agent/ を検査し、採点側と同じ手順で compile し、submission.zip を作る"
    )
    parser.add_argument("--exp", required=True)
    parser.add_argument(
        "--allow-over-12h",
        action="store_true",
        help="全タスクが上限まで使う見積もりが 12 時間を超えても止めない（人間が承知のうえで出すときだけ）",
    )
    args = parser.parse_args()

    exp_dir = EXPERIMENTS_DIR / args.exp
    agent_dir = exp_dir / AGENT_DIR
    if not agent_dir.is_dir():
        sys.exit(f"{agent_dir} がない")

    errors, warnings = static_check(agent_dir, allow_over_12h=args.allow_over_12h)
    for w in warnings:
        print(f"[WARN]  {w}")
    if errors:
        sys.exit("\n".join(f"[ERROR] {e}" for e in errors))

    sha = bundle_sha256(agent_dir)
    # 評価した中身と違う zip を提出すると、LB と手元の記録が対応しなくなるため止める
    if results_path(exp_dir).exists():
        results = load_results(exp_dir)
        if results["runs"] and results["agent"]["bundle_sha256"] != sha:
            sys.exit(f"[ERROR] agent/ が評価の後に書き換えられている。make new FROM={args.exp} で複製してから変える")

    compile_check(agent_dir)
    zip_path = exp_dir / BUNDLE_FILE
    zip_sha = build_zip(agent_dir, zip_path)
    hours = projected_scorer_hours(load_eval_config(agent_dir))
    print(f"{zip_path}: {zip_path.stat().st_size / 1024:.1f} KiB、{len(bundle_files(agent_dir))} ファイル")
    print(f"bundle_sha256 {sha}")
    print(f"zip sha256    {zip_sha}")
    print(f"予算を使い切ったときの採点の見積もり: {hours:.1f} 時間（上限 12 時間）")


if __name__ == "__main__":
    main()
