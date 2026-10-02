"""対照（gold・empty）の記録から、正しく採点できるタスクを選び、比較用と採用判断用の評価セットに分ける。

sound なタスク = 指定したすべての対照で、gold パッチが通り、空パッチが通らないもの。
repo ごとの比率で層別して dev に割り当て、残りを holdout にする。
"""

import argparse
import random
import sys
from collections import Counter

from src.evalsets import evalset_name, evalset_path, write_evalset
from src.grading import controls_path, load_controls
from src.stack import HARNESS_VERSION
from src.tasks import load_tasks

# Gemma 4 の事前学習データの区切り（2025-01）。これより前の issue は答えを覚えている可能性がある
PRETRAINING_CUTOFF = "2025-01"


def sound_ids(control_sets, task_ids):
    """すべての対照で gold が通り empty が通らないタスクと、それ以外の除外理由を返す。"""
    sound, excluded = [], {}
    for iid in task_ids:
        reasons = []
        for name, rows in control_sets.items():
            gold, empty = rows.get((iid, "gold")), rows.get((iid, "empty"))
            if gold is None or empty is None:
                reasons.append(f"{name}: 対照なし")
            elif not gold["resolved"]:
                reasons.append(f"{name}: gold が通らない")
            elif empty["resolved"]:
                reasons.append(f"{name}: 空パッチでも通る")
        if reasons:
            excluded[iid] = reasons
        else:
            sound.append(iid)
    return sorted(sound), excluded


def stratified_split(ids, dev_size, seed):
    """repo の比率を保って dev_size 件を選び、(dev, holdout) を返す。割り当ては最大剰余法で決める。"""
    if dev_size > len(ids):
        raise ValueError(f"sound なタスクが {len(ids)} 件しかなく、dev に {dev_size} 件を割り当てられない")
    by_repo = {}
    for iid in sorted(ids):
        by_repo.setdefault(iid.rsplit("_", 1)[0], []).append(iid)
    quotas = {repo: dev_size * len(v) / len(ids) for repo, v in by_repo.items()}
    counts = {repo: int(q) for repo, q in quotas.items()}
    for repo in sorted(quotas, key=lambda r: (counts[r] - quotas[r], r))[: dev_size - sum(counts.values())]:
        counts[repo] += 1
    rng = random.Random(seed)
    dev = []
    for repo in sorted(by_repo):
        dev += rng.sample(by_repo[repo], counts[repo])
    return sorted(dev), sorted(set(ids) - set(dev))


def describe(ids, created_at):
    by_repo = Counter(iid.rsplit("_", 1)[0] for iid in ids)
    early = sorted(iid for iid in ids if created_at[iid] < PRETRAINING_CUTOFF)
    return f"{len(ids)} 件（{dict(sorted(by_repo.items()))}）、{PRETRAINING_CUTOFF} より前の issue: {early}"


def main():
    parser = argparse.ArgumentParser(description="対照の記録から dev と holdout の評価セットを作る")
    parser.add_argument(
        "--controls",
        nargs="+",
        default=["docker-overlay"],
        help="<backend>-<profile> の形。指定したすべての対照で sound なタスクだけを使う",
    )
    parser.add_argument("--dev-size", type=int, default=30)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--version", type=int, default=1)
    parser.add_argument("--dry-run", action="store_true", help="書き出さずに内訳だけを表示する")
    args = parser.parse_args()

    tasks = load_tasks()
    created_at = {t.instance_id: t.created_at for t in tasks}
    control_sets = {}
    for name in args.controls:
        backend, _, profile = name.partition("-")
        path = controls_path(backend, profile)
        if not path.exists():
            sys.exit(f"{path} がない。make controls BACKEND={backend} PROFILE={profile} で作る")
        control_sets[name] = load_controls(path)

    sound, excluded = sound_ids(control_sets, created_at)
    dev, holdout = stratified_split(sound, args.dev_size, args.seed)
    reasons = Counter(r for rs in excluded.values() for r in rs)
    print(f"sound: {describe(sound, created_at)}")
    print(f"除外: {len(excluded)} 件 {dict(reasons)}")
    print(f"dev: {describe(dev, created_at)}")
    print(f"holdout: {describe(holdout, created_at)}")
    if args.dry_run:
        return

    common = f"対照 {args.controls} で gold が通り空パッチが通らない {len(sound)} 件から、repo の比率で層別して分けた（seed {args.seed}）。"
    sets = [(f"dev{args.dev_size}", dev, "毎回の比較用"), ("holdout", holdout, "採用判断と提出前だけに使う")]
    # 片方だけ書いて止まると dev と holdout の組が崩れるため、書く前に両方を確かめる
    existing = [
        evalset_name(i, args.version) for i, _, _ in sets if evalset_path(evalset_name(i, args.version)).exists()
    ]
    if existing:
        sys.exit(f"{existing} は既にある。中身を変えるときは --version を上げる")
    for evalset_id, ids, role in sets:
        notes = f"{role}。{common}{describe(ids, created_at)}"
        print(
            f"{write_evalset(evalset_id, args.version, ids, HARNESS_VERSION, args.controls, args.seed, notes)} を作った"
        )


if __name__ == "__main__":
    main()
