"""Colab で作ったパッチを Mac の Docker で採点し直し、records と run の regrade に書く。

Colab の subprocess 採点は依存の解決が Docker と違い、採点側と食い違うことがあるため、採否はこちらの値で決める。
"""

import argparse
import json
import sys
import time

from src.bundle import load_eval_config
from src.evalsets import load_evalset
from src.experiment import _validation_errors
from src.grading import controls_path, docker_image_id, grade, image_ref
from src.paths import AGENT_DIR, DATA_DIR, EXPERIMENTS_DIR
from src.results import load_records, load_results, now_iso, write_records, write_results
from src.stack import HARNESS_VERSION, SANDBOX_PROFILES
from src.tasks import tasks_by_id

# pytest のログ。テストの中身を含み競技データの再配布に当たるため、gitignore 済みの data/ の下に置く
LOGS_DIR = DATA_DIR / "regrade_logs"
# make colab-status が Colab の評価と並べて Docker の採点の進み具合を出すための記録
STATUS_DIR = DATA_DIR / "colab"


def write_progress(path, **fields):
    st = json.loads(path.read_text()) if path.exists() else {}
    st.update(fields, updated_at=time.time())
    path.write_text(json.dumps(st, ensure_ascii=False, indent=2))


def evalset_profile(evalset_name):
    """評価セットを選んだ対照の画像。sound かどうかをその画像で確かめたタスクなので、再採点も同じ画像で行う。"""
    for name in load_evalset(evalset_name)["controls"]:
        backend, _, profile = name.partition("-")
        if backend == "docker" and profile in SANDBOX_PROFILES:
            return profile
    return "public"


def task_profiles(evalset_name, instance_ids):
    """対照の画像が複数ある評価セット（学習用の train51 など）で、タスクごとに gold が通り空パッチが落ちた画像を返す。

    fastapi は starlette の版でスナップショットごとに通る画像が違うため、1 つの画像では全件を正しく採点できない。
    """
    profiles = [p for b, _, p in (n.partition("-") for n in load_evalset(evalset_name)["controls"]) if b == "docker"]
    if len(profiles) <= 1:
        return dict.fromkeys(instance_ids, evalset_profile(evalset_name))
    chosen = {}
    for profile in profiles:
        rows = [json.loads(line) for line in controls_path("docker", profile).read_text().splitlines()]
        by = {}
        for r in rows:
            by.setdefault(r["instance_id"], {})[r["kind"]] = r
        for iid, k in by.items():
            gold, empty = k.get("gold", {}), k.get("empty", {})
            if iid not in chosen and gold.get("resolved") and not empty.get("resolved"):
                chosen[iid] = profile
    return {iid: chosen.get(iid, profiles[0]) for iid in instance_ids}


def main():
    parser = argparse.ArgumentParser(description="run のパッチを Docker で採点し直す")
    parser.add_argument("--exp", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument(
        "--profile",
        choices=list(SANDBOX_PROFILES),
        help="採点の画像。既定は評価セットを作った対照（controls）の画像に合わせる",
    )
    args = parser.parse_args()

    exp_dir = EXPERIMENTS_DIR / args.exp
    results = load_results(exp_dir)
    run = next((r for r in results["runs"] if r["run_id"] == args.run_id), None)
    if run is None:
        sys.exit(f"{args.exp} に run {args.run_id} がない")
    if run["status"] != "done":
        sys.exit(f"run {args.run_id} の status が {run['status']}。done の run だけを採点し直す")

    records = load_records(exp_dir, args.run_id)
    by_id = tasks_by_id()
    # 採点側は提出物の eval_config の timeout_seconds を pytest の制限時間に使うため、同じ値で採点する
    timeout_seconds = load_eval_config(exp_dir / AGENT_DIR)["timeout_seconds"]
    evalset_name = f"{run['evalset']['id']}_v{run['evalset']['version']}"
    # 空のパッチは採点側でも Phase 2 に回らず未解決になるため、採点せずに False とする
    patched = [r for r in records if r["patch"].strip()]
    if args.profile:
        per_task = dict.fromkeys((r["instance_id"] for r in patched), args.profile)
    else:
        per_task = task_profiles(evalset_name, [r["instance_id"] for r in patched])
    graded, images = [], []
    progress = STATUS_DIR / f"regrade-{args.exp}.json"
    progress.unlink(missing_ok=True)
    write_progress(
        progress, exp=args.exp, run_id=args.run_id, started_at=time.time(), done=0, total=len(patched), resolved=0
    )

    def on_result(result):
        st = json.loads(progress.read_text())
        write_progress(progress, done=st["done"] + 1, resolved=st["resolved"] + bool(result["resolved"]))

    for profile in sorted(set(per_task.values())):
        image = SANDBOX_PROFILES[profile]
        image_id = docker_image_id(image)
        images.append(image_ref(image_id, image))
        items = [(by_id[r["instance_id"]], r["patch"]) for r in patched if per_task[r["instance_id"]] == profile]
        print(f"[regrade] {args.exp} {args.run_id}: {profile} で {len(items)}/{len(records)} 件のパッチを採点する")
        graded += grade(
            items,
            backend="docker",
            concurrency=args.concurrency,
            timeout_seconds=timeout_seconds,
            results_dir=LOGS_DIR / f"{HARNESS_VERSION}" / args.exp / args.run_id,
            profile=profile,
            image_id=image_id,
            on_result=on_result,
        )
    crashed = [g["instance_id"] for g in graded if g["crashed"]]
    if crashed:
        sys.exit(f"採点が例外で落ちたため記録しない: {crashed}")
    outcome = {g["instance_id"]: g["resolved"] for g in graded}
    for r in records:
        r["regrade_resolved"] = outcome.get(r["instance_id"], False)
    write_records(exp_dir, args.run_id, records)

    resolved = sum(r["regrade_resolved"] for r in records)
    run["regrade"] = {
        "backend": "docker",
        "image": " + ".join(images),
        "resolved": resolved,
        "n": len(records),
        "rate": resolved / len(records),
        "graded_at": now_iso(),
        "mismatches": sorted(r["instance_id"] for r in records if r["regrade_resolved"] != r["resolved"]),
    }
    errors = _validation_errors(results, exp_dir)
    if errors:
        sys.exit("記録の検証に失敗したため書き込まない:\n" + "\n".join(f"  - {e}" for e in errors))
    write_results(exp_dir, results)
    write_progress(progress, finished_at=time.time(), result=f"{resolved}/{len(records)}")
    print(
        f"[regrade] Colab {run['score']['resolved']}/{run['score']['n']} → Docker {resolved}/{len(records)}、"
        f"食い違い {run['regrade']['mismatches']}"
    )


if __name__ == "__main__":
    main()
