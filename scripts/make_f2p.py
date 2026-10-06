"""公式の判定ではテストが通らないタスクを、テスト単位で判定できるようにする（STaR の学習データ集めだけに使う）。

評価にも train51 にも使っていない 31 件の多くは、修正と関係ないテストが依存の版の違いやネットワークで落ち、
正解のパッチでもテストファイル全体は通らない。そこで gold と empty をテスト単位で採点し、
「gold で通り empty で通らないテスト（f2p）」が 1 つ以上あるタスクを使えるものとする。
エージェントのパッチは、gold で通るテストがすべて通れば成功（src/grading.py の resolved_by_spec）。

プロファイルは上から順に試し、f2p が取れた最初のものを使う。fastapi は starlette の版の違いを吸収した画像を先に試す。
テストの名前は競技データ（test_patch）から来るため、結果は gitignore 済みの data/f2p/ に置く。
"""

import argparse
import json

from src.grading import DEFAULT_TIMEOUT_SECONDS, docker_image_id, grade
from src.paths import DATA_DIR
from src.results import now_iso
from src.stack import HARNESS_VERSION, SANDBOX_PROFILES
from src.tasks import load_tasks

OUT_DIR = DATA_DIR / "f2p"
LOGS_DIR = DATA_DIR / "controls_logs"
PROFILES = {
    "fastapi/fastapi": ["overlay-fastapi-s047", "overlay-fastapi", "overlay"],
}
DEFAULT_PROFILES = ["overlay"]


def spec_from(gold, empty):
    gold_pass = sorted(n for n, v in gold.items() if v == "pass")
    f2p = sorted(n for n in gold_pass if empty.get(n) != "pass")
    return {"f2p": f2p, "gold_pass": gold_pass, "gold_fail": sorted(n for n, v in gold.items() if v == "fail")}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--task-ids", nargs="+", required=True)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--timeout-seconds", type=int, default=DEFAULT_TIMEOUT_SECONDS)
    args = parser.parse_args()

    tasks = {t.instance_id: t for t in load_tasks() if t.instance_id in set(args.task_ids)}
    missing = set(args.task_ids) - set(tasks)
    if missing:
        raise SystemExit(f"tasks.jsonl にないタスク: {sorted(missing)}")
    out = OUT_DIR / f"f2p-{HARNESS_VERSION}.json"
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    specs = json.loads(out.read_text()) if out.exists() else {}

    todo = {
        i: list(PROFILES.get(t.repo, DEFAULT_PROFILES)) for i, t in tasks.items() if not specs.get(i, {}).get("f2p")
    }
    while todo:
        by_profile = {}
        for i, profiles in todo.items():
            by_profile.setdefault(profiles[0], []).append(i)
        for profile, ids in by_profile.items():
            image_id = docker_image_id(SANDBOX_PROFILES[profile])
            results = {}
            for kind in ("gold", "empty"):
                rows = grade(
                    [(tasks[i], tasks[i].patch if kind == "gold" else "") for i in ids],
                    backend="docker",
                    concurrency=args.concurrency,
                    timeout_seconds=args.timeout_seconds,
                    results_dir=LOGS_DIR / f"f2p-{profile}-{HARNESS_VERSION}" / kind,
                    profile=profile,
                    image_id=image_id,
                    per_test=True,
                )
                results[kind] = {r["instance_id"]: r.get("tests", {}) for r in rows}
            for i in ids:
                spec = spec_from(results["gold"][i], results["empty"][i])
                specs[i] = {**spec, "profile": profile, "graded_at": now_iso()}
                print(
                    f"{i} {profile}: f2p {len(spec['f2p'])}、gold で通る {len(spec['gold_pass'])}、gold で落ちる {len(spec['gold_fail'])}",
                    flush=True,
                )
                todo[i].pop(0)
                if spec["f2p"] or not todo[i]:
                    del todo[i]
            out.write_text(json.dumps(specs, ensure_ascii=False, indent=1))
    usable = sorted(i for i, s in specs.items() if s["f2p"])
    print(f"使える {len(usable)} 件: {usable}")
    print(f"→ {out}")


if __name__ == "__main__":
    main()
