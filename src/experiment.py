"""評価の 1 回（run）を results.json と records/ に記録する。

runner はこれを with 文で使う。例外で抜けたときも status=failed を書き残し、失敗した試行も一覧に残す。
"""

import re
import subprocess
import time
import warnings
from pathlib import Path

import yaml

from src.bundle import bundle_sha256, describe_agent
from src.evalsets import evalset_record, load_evalset
from src.paths import AGENT_DIR, CONFIG_FILE, EXPERIMENTS_DIR, PROJECT_ROOT, RECORDS_DIR
from src.results import (
    RUN_SCHEMA,
    load_results,
    now_iso,
    results_path,
    schema_errors,
    validate,
    write_records,
    write_results,
)
from src.stack import stack_record

CONFIG_KEYS = {"origin", "parent", "hypothesis", "changes", "tags"}
# 実験の記録はコードではないため dirty 判定から外す。外さないと run を続けて回すたびに、
# 直前の run の results.json やダッシュボードだけで -dirty が付いてしまう
RECORD_PATHSPECS = [
    ":!experiments/*/results.json",
    f":!experiments/*/{RECORDS_DIR}",
    ":!dashboard",
    ":!NOTES.md",
    ":!evalsets/controls",
]


def git_hash():
    """HEAD の短縮ハッシュ。コードに未コミットの変更があれば -dirty を付ける。

    実行を止めずに記録だけ残す。止めると小さな確認実験のたびにコミットが必要になるため。
    """
    head = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=PROJECT_ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    status = subprocess.run(
        ["git", "status", "--porcelain", "--", ".", *RECORD_PATHSPECS],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    if not status:
        return head
    warnings.warn("未コミットの変更があるため git_hash に -dirty を付ける。再現性のためコミットしてから実行する")
    return f"{head}-dirty"


def load_config(exp_dir):
    config = yaml.safe_load((Path(exp_dir) / CONFIG_FILE).read_text())
    missing = CONFIG_KEYS - set(config)
    if missing:
        raise ValueError(f"{CONFIG_FILE} にキーがない: {sorted(missing)}")
    # 空のまま走らせると、何を確かめた run なのか後から分からなくなるため、学習前に止める
    for key in ("hypothesis", "changes"):
        if not str(config[key] or "").strip():
            raise ValueError(f"{CONFIG_FILE} の {key} が空。記入してから実行する")
    return config


def init_results(exp_dir):
    """results.json がなければ config.yaml と agent/ から作る。あれば agent/ が書き換えられていないか確かめて返す。"""
    exp_dir = Path(exp_dir)
    config = load_config(exp_dir)
    agent = describe_agent(exp_dir / AGENT_DIR)
    if results_path(exp_dir).exists():
        results = load_results(exp_dir)
        if results["runs"] and results["agent"]["bundle_sha256"] != agent["bundle_sha256"]:
            raise RuntimeError(
                f"{exp_dir.name} の agent/ が run の後に書き換えられている。"
                f"変更は make new FROM={exp_dir.name} で新しい実験に複製してから行う"
            )
        # run がまだなければ、config.yaml と agent/ の最新を写し直す
        if not results["runs"]:
            results.update({k: config[k] for k in ("hypothesis", "changes", "tags")}, agent=agent)
    else:
        results = {
            "exp_id": exp_dir.name,
            "origin": config["origin"],
            "parent": config["parent"],
            "created_at": now_iso(),
            "hypothesis": config["hypothesis"],
            "changes": config["changes"],
            "tags": config.get("tags") or [],
            "agent": agent,
            "runs": [],
            "lb": {"public": None, "private": None, "submitted_at": None},
            "conclusion": "",
        }
    _check(results, exp_dir)
    write_results(exp_dir, results)
    return results


def next_run_id(results, evalset_name, platform):
    prefix = f"{evalset_name}-{platform}-r"
    numbers = [int(m[1]) for r in results["runs"] if (m := re.fullmatch(rf"{re.escape(prefix)}(\d+)", r["run_id"]))]
    return f"{prefix}{max(numbers, default=0) + 1}"


def _check(results, exp_dir):
    known_ids = {p.name for p in EXPERIMENTS_DIR.iterdir() if p.is_dir()}
    errors, _ = validate(results, exp_dir, known_ids)
    if errors:
        raise ValueError(f"{Path(exp_dir).name} の results が不正:\n" + "\n".join(f"  - {e}" for e in errors))


class EvalRun:
    """評価の 1 回を記録する。

    with EvalRun(exp_dir, "dev30_v1", env) as run:
        ...評価...
        run.finish(records, usage)

    env は RUN_SCHEMA の env。records は RECORD_SCHEMA の dict のリストで、評価セットの全タスクを含む。
    """

    def __init__(self, exp_dir, evalset_name, env):
        self.exp_dir = Path(exp_dir)
        self.evalset = load_evalset(evalset_name)
        self.evalset_name = evalset_name
        self.env = env

    @property
    def instance_ids(self):
        return list(self.evalset["instance_ids"])

    def __enter__(self):
        self.results = init_results(self.exp_dir)
        self.run_id = next_run_id(self.results, self.evalset_name, self.env["platform"])
        self.run = {
            "run_id": self.run_id,
            "status": "running",
            "started_at": now_iso(),
            "finished_at": None,
            "wall_time_sec": None,
            "git_hash": git_hash(),
            "bundle_sha256": bundle_sha256(self.exp_dir / AGENT_DIR),
            "evalset": evalset_record(self.evalset),
            "env": self.env,
            "stack": stack_record(),
            "score": None,
            "usage": None,
            "regrade": None,
            "error": None,
        }
        errors = schema_errors(self.run, RUN_SCHEMA)
        if errors:
            raise ValueError("run の記録が不正:\n" + "\n".join(f"  - {e}" for e in errors))
        self.results["runs"].append(self.run)
        write_results(self.exp_dir, self.results)
        self._started = time.perf_counter()
        self._finished = False
        print(f"[run] {self.exp_dir.name} {self.run_id} を開始")
        return self

    def finish(self, records, usage):
        expected = set(self.instance_ids)
        got = [r["instance_id"] for r in records]
        if set(got) != expected or len(got) != len(expected):
            raise ValueError(f"records が評価セットと一致しない: 不足 {sorted(expected - set(got))}")
        records = sorted(records, key=lambda r: r["instance_id"])
        write_records(self.exp_dir, self.run_id, records)
        resolved = sum(r["resolved"] for r in records)
        self.run["score"] = {"resolved": resolved, "n": len(records), "rate": resolved / len(records)}
        self.run["usage"] = usage
        self._finished = True
        print(f"[run] {self.run_id}: {resolved}/{len(records)} resolved ({resolved / len(records):.1%})")

    def __exit__(self, exc_type, exc, tb):
        self.run["finished_at"] = now_iso()
        self.run["wall_time_sec"] = round(time.perf_counter() - self._started, 1)
        if exc_type is not None:
            self.run["status"] = "failed"
            self.run["error"] = f"{exc_type.__name__}: {exc}"
        elif not self._finished:
            self.run["status"] = "failed"
            self.run["error"] = "finish() を呼ばずに終了した"
        else:
            self.run["status"] = "done"
        write_results(self.exp_dir, self.results)
        if self.run["status"] == "done":
            _check(self.results, self.exp_dir)
        elif exc_type is None:
            raise RuntimeError(self.run["error"])
        return False
