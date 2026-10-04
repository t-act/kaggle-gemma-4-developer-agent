import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import yaml

from src.bundle import agent_knobs, bundle_files, bundle_sha256, file_sha256
from src.experiment import CATEGORIES
from src.metric import paired_comparison, scheme_summaries
from src.paths import AGENT_DIR, COMPETITION, CONFIG_FILE, DASHBOARD_PATH, EXPERIMENTS_DIR
from src.results import load_all, load_records
from src.tasks import tasks_by_id
from src.trajectory import CAUSES, end_reason, failure_causes, run_traces

TEMPLATE = Path(__file__).with_name("dashboard_template.html")
PLACEHOLDER = "__PAYLOAD__"


def experiment_rows(report):
    rows = []
    for path, results, _, _ in report:
        exp_dir = path.parent
        knobs = agent_knobs(exp_dir / AGENT_DIR)
        config = yaml.safe_load((exp_dir / CONFIG_FILE).read_text()) or {}
        rows.append(
            {
                "exp_id": results["exp_id"],
                "origin": results["origin"],
                "parent": results["parent"],
                "title": config.get("title") or "",
                "category": config.get("category") or "",
                "created_at": results["created_at"],
                "hypothesis": results["hypothesis"],
                "changes": results["changes"],
                "conclusion": results["conclusion"],
                "tags": results["tags"],
                "lb": results["lb"],
                "eval_config": results["agent"]["eval_config"],
                "schemes": scheme_summaries(exp_dir, results),
                "knobs": knobs["knobs"],
                "prompts": knobs["prompts"],
                "files": {rel: file_sha256(exp_dir / AGENT_DIR / rel) for rel in bundle_files(exp_dir / AGENT_DIR)},
                "failed_runs": [r["run_id"] for r in results["runs"] if r["status"] == "failed"],
            }
        )
    # 推移のグラフは評価条件ごとに、その条件で最初に回した日時の順に並べる
    for row, (_, results, _, _) in zip(rows, report, strict=True):
        started = {r["run_id"]: r["started_at"] for r in results["runs"]}
        for summary in row["schemes"].values():
            summary["ran_at"] = min(started[i] for i in summary["run_ids"])
    by_id = {r["exp_id"]: r for r in rows}
    # 親と同じ評価条件（run_scheme）で回した run があるときだけ比べる。条件が違うと差が施策の効果を表さないため
    for row in rows:
        parent = by_id.get(row["parent"])
        row["vs_parent"] = {
            scheme: paired_comparison(s["per_instance"], parent["schemes"][scheme]["per_instance"])
            for scheme, s in row["schemes"].items()
            if parent is not None and scheme in parent["schemes"]
        }
    return rows


def failure_analysis(report):
    """trace が手元にある run ごとに、タスクの終わり方と失敗の原因を並べる。trace は Colab から持ち帰った run にだけある。"""
    tasks = tasks_by_id()
    runs = []
    for path, results, _, _ in report:
        exp_dir = path.parent
        for run in results["runs"]:
            traces = run_traces(exp_dir, run["run_id"]) if run["status"] == "done" else {}
            if not traces:
                continue
            rows = []
            for rec in load_records(exp_dir, run["run_id"]):
                trace = traces.get(rec["instance_id"])
                resolved = rec["regrade_resolved"] if rec["regrade_resolved"] is not None else rec["resolved"]
                rows.append(
                    {
                        "id": rec["instance_id"],
                        "resolved": bool(resolved),
                        "end": end_reason(rec),
                        "secs": round(rec["duration_seconds"] or 0),
                        "causes": failure_causes(trace, rec, tasks[rec["instance_id"]]) if trace else None,
                    }
                )
            runs.append({"exp_id": results["exp_id"], "run_id": run["run_id"], "rows": rows})
    return {"causes": {k: {"name": n, "desc": d} for k, (n, d) in CAUSES.items()}, "runs": runs}


def main():
    parser = argparse.ArgumentParser(description="experiments/*/results.json を集約して静的 HTML を生成する")
    parser.add_argument("--experiments-dir", type=Path, default=EXPERIMENTS_DIR)
    parser.add_argument("--output", type=Path, default=DASHBOARD_PATH)
    args = parser.parse_args()

    report = load_all(args.experiments_dir, bundle_sha256_fn=bundle_sha256)
    # 不正な results.json を混ぜて描くと誤った比較を招くため、1 件でもエラーがあれば生成しない
    invalid = [path.parent.name for path, _, errors, _ in report if errors]
    if invalid:
        sys.exit(f"検証エラーのある実験: {', '.join(invalid)}。make validate で詳細を確認する")

    payload = {
        "competition": COMPETITION,
        "generated_at": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M"),
        "categories": CATEGORIES,
        "experiments": experiment_rows(report),
        "analysis": failure_analysis(report),
    }
    # </script> を含む文字列で埋め込み先のタグが閉じないよう、</ をエスケープする
    data = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(TEMPLATE.read_text().replace(PLACEHOLDER, data))
    print(f"{args.output} を生成した（{len(report)} 件）")


if __name__ == "__main__":
    main()
