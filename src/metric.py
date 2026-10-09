"""実験の比較に使う指標。解決率、Wilson 区間、親実験とのタスク対応つき比較。

タスク数が少なく（dev は 30 件、LB の public は 58 件）1 件で率が 2〜3% 動くため、率の差だけでなく、
同じタスクでの勝ち負けと符号検定の p 値で判断する。
"""

import math

from src.results import load_records, run_scheme


def wilson_interval(k, n, z=1.96):
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    denom = 1 + z**2 / n
    center = (p + z**2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def run_outcomes(exp_dir, run):
    """run のタスクごとの解決。Docker で採点し直した値があればそちらを使い、どちらを使ったかも返す。"""
    records = load_records(exp_dir, run["run_id"])
    if run["regrade"] is not None:
        return {r["instance_id"]: bool(r["regrade_resolved"]) for r in records}, "regrade"
    return {r["instance_id"]: bool(r["resolved"]) for r in records}, "colab"


def scheme_summaries(exp_dir, results):
    """完了した run を run_scheme ごとにまとめる。採点の出所が混ざらないよう、regrade と colab は別に数える。"""
    groups = {}
    for run in results["runs"]:
        if run["status"] != "done":
            continue
        outcomes, source = run_outcomes(exp_dir, run)
        g = groups.setdefault(run_scheme(run), {"run_ids": [], "outcomes": [], "sources": set()})
        g["run_ids"].append(run["run_id"])
        g["outcomes"].append(outcomes)
        g["sources"].add(source)
    summaries = {}
    for scheme, g in groups.items():
        ids = sorted(g["outcomes"][0])
        resolved = sum(sum(o.values()) for o in g["outcomes"])
        n = sum(len(o) for o in g["outcomes"])
        low, high = wilson_interval(resolved, n)
        summaries[scheme] = {
            "run_ids": g["run_ids"],
            "n_runs": len(g["run_ids"]),
            "graded_by": "+".join(sorted(g["sources"])),
            "resolved": resolved,
            "n": n,
            "rate": resolved / n,
            "ci": [low, high],
            "per_instance": {iid: sum(o.get(iid, False) for o in g["outcomes"]) / len(g["outcomes"]) for iid in ids},
            # run_ids と同じ順。ダッシュボードでどの回に解けたかを見せる
            "per_run": {iid: [bool(o.get(iid, False)) for o in g["outcomes"]] for iid in ids},
        }
    return summaries


def sign_test_p(wins, losses):
    """勝ち負けが同数という帰無仮説の両側の正確な p 値。引き分けは数えない。"""
    n = wins + losses
    if n == 0:
        return 1.0
    k = min(wins, losses)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2**n
    return min(1.0, 2 * tail)


def paired_comparison(child, parent):
    """タスクごとの解決の割合（per_instance）を比べる。複数 run の平均は 0.5 を境に解決とみなす。"""
    common = sorted(set(child) & set(parent))
    wins = sum(child[i] >= 0.5 > parent[i] for i in common)
    losses = sum(parent[i] >= 0.5 > child[i] for i in common)
    return {
        "n": len(common),
        "wins": wins,
        "losses": losses,
        "ties": len(common) - wins - losses,
        "delta": (sum(child[i] for i in common) - sum(parent[i] for i in common)) / len(common) if common else 0.0,
        "p": sign_test_p(wins, losses),
    }
