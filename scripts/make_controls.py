"""全タスクの gold パッチと空パッチを採点し、評価セットの材料（対照）にする。

empty は agent_patch="" のまま verify_task に渡す。swegemma eval --skip-agent-patch と同じ経路で、
パッチの適用だけを飛ばし、test_patch を当てて pytest を走らせる。
採点側は空の予測を verify_task に回さず未解決にする（HARNESS_README §8.2）が、それでは修正なしで
テストが落ちるかを確かめられない。何もしないパッチを作って当てる案も、空と同じ状態を回り道で作るだけなので採らない。

結果は evalsets/controls/<backend>-<HARNESS_VERSION>.jsonl に 1 行ずつ追記する。
途中で止めても、記録済みの (instance_id, kind) を飛ばして続きから採点できる。
"""

import argparse
import json
import platform
import sys
import warnings
from pathlib import Path

from src.grading import (
    BACKENDS,
    CONTROL_KINDS,
    DEFAULT_TIMEOUT_SECONDS,
    controls_path,
    docker_image_id,
    grade,
    image_ref,
    load_controls,
)
from src.paths import DATA_DIR
from src.results import now_iso
from src.stack import HARNESS_VERSION, SANDBOX_PROFILES
from src.tasks import load_tasks

# pytest のログ。テストの中身を含み競技データの再配布に当たるため、gitignore 済みの data/ の下に置く
LOGS_DIR = DATA_DIR / "controls_logs"
# pytest まで進まなかった行（-1）。--retry-errors で採点し直す
HARNESS_ERROR_EXIT_CODE = -1


def control_patch(task, kind):
    return task.patch if kind == "gold" else ""


def pending(tasks, kind, recorded, retry_errors):
    """kind について、まだ採点していないタスク。retry_errors なら pytest まで進まなかった組も含める。"""
    todo = []
    for task in tasks:
        row = recorded.get((task.instance_id, kind))
        if row is None or (retry_errors and row["test_exit_code"] == HARNESS_ERROR_EXIT_CODE):
            todo.append(task)
    return todo


def check_recorded(recorded, setting):
    """制限時間の違う行が混ざると gold の可否の意味が揃わないため止める。画像や Python の違いは各行に残るので警告にとどめる。"""
    timeouts = {row["timeout_seconds"] for row in recorded.values()}
    if timeouts - {setting["timeout_seconds"]}:
        raise ValueError(
            f"記録済みの行の timeout_seconds {sorted(timeouts)} が指定の {setting['timeout_seconds']} と違う。"
            "同じ値で続けるか、--output で別のファイルに書く"
        )
    for key in ("image", "python"):
        others = {str(row[key]) for row in recorded.values()} - {str(setting[key])}
        if others:
            warnings.warn(f"記録済みの行は別の {key} で採点されている: {sorted(others)}")


def control_row(result, kind, setting):
    """setting は全行に共通の採点条件（image、python、timeout_seconds）。"""
    return {
        "instance_id": result["instance_id"],
        "kind": kind,
        "resolved": result["resolved"],
        "test_exit_code": result["test_exit_code"],
        "seconds": result["seconds"],
        "error": result["error"],
        "summary": result["summary"],
        **setting,
        "graded_at": now_iso(),
    }


def main():
    parser = argparse.ArgumentParser(description="全タスクの gold と empty を採点し、evalsets/controls/ に追記する")
    parser.add_argument("--backend", required=True, choices=BACKENDS)
    parser.add_argument(
        "--profile",
        choices=list(SANDBOX_PROFILES),
        default="public",
        help="採点の画像。overlay は公開 wheel に欠けたテスト依存を足したもの",
    )
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--task-ids", nargs="+", help="採点するタスク（既定は tasks.jsonl の全件）")
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="採点時の pytest の制限時間（既定は exp001 と同じ）",
    )
    parser.add_argument("--retry-errors", action="store_true", help="pytest まで進まなかった組を採点し直す")
    parser.add_argument("--output", type=Path, help="書き出す先（既定は evalsets/controls/<backend>-<版>.jsonl）")
    args = parser.parse_args()

    # macOS の subprocess は Colab（Linux）と依存の解決が違い、Colab の対照の代わりにならない
    if args.backend == "subprocess" and platform.system() != "Linux" and args.output is None:
        sys.exit("subprocess の対照は Colab（Linux）で取る。ほかの環境で試すときは --output で別のファイルに書く")
    output = args.output or controls_path(args.backend, args.profile)

    tasks = sorted(load_tasks(), key=lambda t: t.instance_id)
    if args.task_ids:
        unknown = set(args.task_ids) - {t.instance_id for t in tasks}
        if unknown:
            sys.exit(f"tasks.jsonl にないタスク: {sorted(unknown)}")
        tasks = [t for t in tasks if t.instance_id in set(args.task_ids)]

    image = SANDBOX_PROFILES[args.profile]
    image_id = docker_image_id(image) if args.backend == "docker" else None
    # subprocess はホストの Python で pytest を走らせるため、画像の代わりに Python の版を残す
    setting = {
        "image": image_ref(image_id, image) if image_id else None,
        "python": None if image_id else platform.python_version(),
        "timeout_seconds": args.timeout_seconds,
        "profile": args.profile,
    }
    recorded = load_controls(output)
    check_recorded(recorded, setting)
    todo = {kind: pending(tasks, kind, recorded, args.retry_errors) for kind in CONTROL_KINDS}
    total = sum(len(v) for v in todo.values())
    print(f"[controls] {output.name}: {len(tasks)} タスク x {len(CONTROL_KINDS)} のうち {total} 組を採点する")

    done, crashed = 0, []
    for kind, kind_tasks in todo.items():
        if not kind_tasks:
            continue

        def record(result, kind=kind):
            nonlocal done
            done += 1
            label = f"[controls] {done}/{total} {kind} {result['instance_id']}"
            # 例外は採点環境の故障なので記録せず、次の実行で採点し直す
            if result["crashed"]:
                crashed.append((kind, result["instance_id"]))
                print(f"{label} 採点が例外で落ちた: {result['error']}", flush=True)
                return
            row = control_row(result, kind, setting)
            with output.open("a") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(
                f"{label} resolved={row['resolved']} exit={row['test_exit_code']} {row['seconds']}s {row['summary'] or ''}",
                flush=True,
            )

        grade(
            [(task, control_patch(task, kind)) for task in kind_tasks],
            backend=args.backend,
            concurrency=args.concurrency,
            timeout_seconds=args.timeout_seconds,
            results_dir=LOGS_DIR / f"{args.backend}-{args.profile}-{HARNESS_VERSION}" / kind,
            profile=args.profile,
            image_id=image_id,
            on_result=record,
        )

    rows = load_controls(output)
    for kind in CONTROL_KINDS:
        kind_rows = [rows[(t.instance_id, kind)] for t in tasks if (t.instance_id, kind) in rows]
        print(
            f"[controls] {kind}: 記録 {len(kind_rows)}/{len(tasks)}、resolved {sum(r['resolved'] for r in kind_rows)}"
        )
    if crashed:
        sys.exit(f"採点が例外で落ちた {len(crashed)} 組は記録していない。もう一度実行すると採点し直す: {crashed}")


if __name__ == "__main__":
    main()
