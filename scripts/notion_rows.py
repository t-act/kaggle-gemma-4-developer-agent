"""Notion の実験のデータベースへ写す行を、results.json と config.yaml から JSON で出す。

正本は repo にあり、Notion はその写し。Claude Code がこの出力を Notion MCP で書き込む。
"""

import argparse
import json
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.metric import scheme_summaries
from src.paths import CONFIG_FILE, EXPERIMENTS_DIR


def scheme_label(scheme):
    evalset, _, _, concurrency = scheme.split("|")
    return f"{evalset.split(':')[0]}・{concurrency}"


def result_text(summaries):
    parts = []
    for scheme, s in sorted(summaries.items(), key=lambda kv: kv[1]["run_ids"][0]):
        per_run = [sum(v[i] for v in s["per_run"].values()) for i in range(s["n_runs"])]
        mean = s["resolved"] / s["n_runs"]
        runs = "・".join(map(str, per_run))
        parts.append(f"{scheme_label(scheme)}: 平均 {mean:.2f}/{s['n'] // s['n_runs']}（{runs}）")
    return " / ".join(parts)


def rates_by_evalset(summaries):
    # 比較に使う並列 3 の run だけを評価セットごとの解決率にする。smoke3 は配線の確認用なので除く
    rates = {}
    for scheme, s in summaries.items():
        evalset = scheme.split("|")[0].split(":")[0].removesuffix("_v1")
        if scheme.endswith("|c3") and evalset != "smoke3":
            rates[evalset] = round(s["rate"], 4)
    return rates


def vs_parent_text(summaries, parent_summaries):
    parts = []
    for scheme, s in summaries.items():
        if scheme in parent_summaries:
            # NOTES.md の「タスクごとに n 勝 m 敗」と同じく、複数 run の解決の割合をタスクごとに比べる
            child, parent = s["per_instance"], parent_summaries[scheme]["per_instance"]
            common = set(child) & set(parent)
            wins = sum(child[i] > parent[i] for i in common)
            losses = sum(child[i] < parent[i] for i in common)
            parts.append(f"{scheme_label(scheme)}: {wins} 勝 {losses} 敗")
    return " / ".join(parts)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("exp_ids", nargs="*", help="省略すると全実験")
    args = parser.parse_args()
    loaded = {}
    for d in sorted(p.parent for p in EXPERIMENTS_DIR.glob(f"*/{CONFIG_FILE}")):
        config = yaml.safe_load((d / CONFIG_FILE).read_text()) or {}
        if (d / "results.json").exists():
            results = json.loads((d / "results.json").read_text())
            # Colab の subprocess 採点は単独では使わない（CLAUDE.md の実験のルール 5）ので、Docker の再採点だけを写す
            summaries = {k: v for k, v in scheme_summaries(d, results).items() if v["graded_by"] == "regrade"}
        else:
            # まだ一度も回していない実験は config.yaml だけを持つ
            results = {**config, "exp_id": d.name, "created_at": "", "conclusion": "", "lb": {"public": None}}
            summaries = {}
        loaded[results["exp_id"]] = (results, config, summaries)
    rows = []
    for exp_id, (results, config, summaries) in loaded.items():
        if args.exp_ids and exp_id not in args.exp_ids:
            continue
        parent = loaded.get(results["parent"])
        lb = results["lb"]["public"]
        rows.append(
            {
                "実験": exp_id,
                "title": config.get("title") or "",
                "カテゴリ": config.get("category") or "",
                "起案": results["origin"],
                "親": results["parent"] or "",
                "作成日": results["created_at"][:10],
                "状態": "評価済み" if summaries else "未評価",
                "仮説の文": results["hypothesis"],
                "変更点": results["changes"],
                "所見": results["conclusion"] or "",
                "結果": result_text(summaries),
                **rates_by_evalset(summaries),
                "親との比較": vs_parent_text(summaries, parent[2]) if parent else "",
                "LB": lb,
            }
        )
    json.dump(rows, sys.stdout, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
