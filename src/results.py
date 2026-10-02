"""results.json と records/<run_id>.jsonl のスキーマ、読み書き、整合検査。

1 実験 = experiments/<exp_id>/agent/（提出物そのもの）。同じ agent を何度でも評価でき、評価の 1 回を run と呼ぶ。
results.json は実験の説明と run の集計を持ち、タスクごとの結果とパッチは records/<run_id>.jsonl に分ける。
"""

import json
import math
import re
from datetime import datetime
from pathlib import Path

import jsonschema

from src.evalsets import evalset_path, ids_sha256, validate_evalset
from src.paths import RECORDS_DIR, RESULTS_FILE

# 人間の起案は exp001、Claude Code の起案は expA001。アイデアの出所を ID だけで区別するため
ORIGIN_PATTERNS = {"human": r"^exp\d{3}$", "claude": r"^expA\d{3}$"}
EVAL_CONFIG_KEYS = ["timeout_seconds", "max_tool_calls", "max_time_minutes", "max_turns"]
RUN_ID_PATTERN = r"^[a-z0-9]+_v\d+-[a-z0-9]+-r\d+$"
FAILURE_TAGS = [
    "no_patch",
    "wrong_location",
    "edit_mismatch",
    "truncated",
    "broke_tests",
    "apply_failed",
    "budget",
    "scratch_leak",
    "ctx_overflow",
    "env_error",
    "other",
]

_NON_EMPTY = {"type": "string", "minLength": 1}
_NULLABLE_NUMBER = {"type": ["number", "null"]}
_NULLABLE_INT = {"type": ["integer", "null"], "minimum": 0}
_TIMESTAMP = {"type": "string", "minLength": 1}

_EVAL_CONFIG = {
    "type": "object",
    "required": EVAL_CONFIG_KEYS,
    "additionalProperties": False,
    "properties": {
        "timeout_seconds": {"type": "integer", "minimum": 1},
        "max_tool_calls": {"type": "integer", "minimum": 1},
        "max_time_minutes": {"type": "number", "exclusiveMinimum": 0},
        "max_turns": {"type": "integer", "minimum": 1},
    },
}

AGENT_SCHEMA = {
    "type": "object",
    "required": ["bundle_sha256", "eval_config", "sampling", "models", "adapters", "n_agents", "files"],
    "additionalProperties": False,
    "properties": {
        "bundle_sha256": {"type": "string", "pattern": r"^[0-9a-f]{64}$"},
        "eval_config": _EVAL_CONFIG,
        # ルート agent の generate_content_config（!include を展開したもの）
        "sampling": {"type": "object"},
        "models": {"type": "array", "items": _NON_EMPTY},
        "adapters": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "r", "target_modules", "bytes", "sha256"],
                "additionalProperties": False,
                "properties": {
                    "name": _NON_EMPTY,
                    "r": {"type": "integer", "minimum": 1},
                    "target_modules": {"type": "array", "items": _NON_EMPTY},
                    "bytes": {"type": "integer", "minimum": 0},
                    "sha256": {"type": "string", "pattern": r"^[0-9a-f]{64}$"},
                },
            },
        },
        "n_agents": {"type": "integer", "minimum": 1},
        "files": {"type": "array", "items": _NON_EMPTY},
    },
}

RUN_SCHEMA = {
    "type": "object",
    "required": [
        "run_id",
        "status",
        "started_at",
        "finished_at",
        "wall_time_sec",
        "git_hash",
        "bundle_sha256",
        "evalset",
        "env",
        "stack",
        "score",
        "usage",
        "regrade",
        "error",
    ],
    "additionalProperties": False,
    "properties": {
        "run_id": {"type": "string", "pattern": RUN_ID_PATTERN},
        "status": {"enum": ["running", "done", "failed"]},
        "started_at": _TIMESTAMP,
        "finished_at": {"type": ["string", "null"]},
        "wall_time_sec": _NULLABLE_NUMBER,
        "git_hash": {"type": "string", "pattern": r"^[0-9a-f]{7,40}(-dirty)?$"},
        # run を始めた時点の agent/ の sha256。results.json の agent.bundle_sha256 と一致しなければならない
        "bundle_sha256": {"type": "string", "pattern": r"^[0-9a-f]{64}$"},
        "evalset": {
            "type": "object",
            "required": ["id", "version", "sha256", "n"],
            "additionalProperties": False,
            "properties": {
                "id": _NON_EMPTY,
                "version": {"type": "integer", "minimum": 1},
                "sha256": {"type": "string", "pattern": r"^[0-9a-f]{64}$"},
                "n": {"type": "integer", "minimum": 1},
            },
        },
        "env": {
            "type": "object",
            "required": [
                "platform",
                "gpu",
                "sandbox",
                "concurrency",
                "time_scale",
                "effective_eval_config",
                "vllm",
            ],
            "additionalProperties": False,
            "properties": {
                "platform": {"enum": ["colab", "kaggle", "mac", "linux"]},
                "gpu": {"type": ["string", "null"]},
                "sandbox": {"enum": ["subprocess", "docker"]},
                "concurrency": {"type": "integer", "minimum": 1},
                # 手元 GPU と採点機の速度差の補正。effective の max_time_minutes = eval_config の値 × time_scale
                "time_scale": {"type": "number", "exclusiveMinimum": 0},
                "effective_eval_config": _EVAL_CONFIG,
                # 手元で起動した vLLM の設定。採点側の値（src/stack.py）と違えば比較時に注意する
                "vllm": {"type": ["object", "null"]},
            },
        },
        "stack": {
            "type": "object",
            "required": ["harness_version", "model", "packages"],
            "additionalProperties": False,
            "properties": {
                "harness_version": _NON_EMPTY,
                "model": _NON_EMPTY,
                "packages": {"type": "object"},
            },
        },
        "score": {
            "type": ["object", "null"],
            "required": ["resolved", "n", "rate"],
            "additionalProperties": False,
            "properties": {
                "resolved": {"type": "integer", "minimum": 0},
                "n": {"type": "integer", "minimum": 1},
                "rate": {"type": "number", "minimum": 0, "maximum": 1},
            },
        },
        "usage": {
            "type": ["object", "null"],
            "required": ["tool_calls", "llm_calls", "total_tokens", "agent_seconds_mean", "decode_tok_s"],
            "additionalProperties": False,
            "properties": {
                "tool_calls": _NULLABLE_INT,
                "llm_calls": _NULLABLE_INT,
                "total_tokens": _NULLABLE_INT,
                "agent_seconds_mean": _NULLABLE_NUMBER,
                "decode_tok_s": _NULLABLE_NUMBER,
            },
        },
        # Mac の Docker でパッチを採点し直した結果。Colab の subprocess 採点は依存解決が Docker と違うため
        "regrade": {
            "type": ["object", "null"],
            "required": ["backend", "image", "resolved", "n", "rate", "graded_at", "mismatches"],
            "additionalProperties": False,
            "properties": {
                "backend": _NON_EMPTY,
                "image": _NON_EMPTY,
                "resolved": {"type": "integer", "minimum": 0},
                "n": {"type": "integer", "minimum": 1},
                "rate": {"type": "number", "minimum": 0, "maximum": 1},
                "graded_at": _TIMESTAMP,
                "mismatches": {"type": "array", "items": _NON_EMPTY},
            },
        },
        "error": {"type": ["string", "null"]},
    },
}

RESULTS_SCHEMA = {
    "type": "object",
    "required": [
        "exp_id",
        "origin",
        "parent",
        "created_at",
        "hypothesis",
        "changes",
        "tags",
        "agent",
        "runs",
        "lb",
        "conclusion",
    ],
    # フィールド名の打ち間違いを見逃さないため、未定義のキーを拒否する
    "additionalProperties": False,
    "properties": {
        "exp_id": {"type": "string", "pattern": r"^expA?\d{3}$"},
        "origin": {"enum": list(ORIGIN_PATTERNS)},
        "parent": {"type": ["string", "null"]},
        "created_at": _TIMESTAMP,
        "hypothesis": _NON_EMPTY,
        "changes": _NON_EMPTY,
        "tags": {"type": "array", "items": _NON_EMPTY},
        "agent": AGENT_SCHEMA,
        "runs": {"type": "array", "items": RUN_SCHEMA},
        "lb": {
            "type": "object",
            "required": ["public", "private", "submitted_at"],
            "additionalProperties": False,
            "properties": {
                "public": _NULLABLE_NUMBER,
                "private": _NULLABLE_NUMBER,
                "submitted_at": {"type": ["string", "null"]},
            },
        },
        "conclusion": {"type": "string"},
    },
}

RECORD_SCHEMA = {
    "type": "object",
    "required": [
        "instance_id",
        "repo",
        "resolved",
        "patch",
        "patch_bytes",
        "test_exit_code",
        "tool_calls",
        "llm_calls",
        "total_tokens",
        "duration_seconds",
        "error",
        "failure_tag",
        "regrade_resolved",
    ],
    "additionalProperties": False,
    "properties": {
        "instance_id": _NON_EMPTY,
        "repo": _NON_EMPTY,
        "resolved": {"type": "boolean"},
        "patch": {"type": "string"},
        "patch_bytes": {"type": "integer", "minimum": 0},
        "test_exit_code": {"type": ["integer", "null"]},
        "tool_calls": _NULLABLE_INT,
        "llm_calls": _NULLABLE_INT,
        "total_tokens": _NULLABLE_INT,
        "duration_seconds": _NULLABLE_NUMBER,
        "error": {"type": ["string", "null"]},
        # 失敗の分類は後から人か Claude Code が付ける。付けるまでは null
        "failure_tag": {"enum": [*FAILURE_TAGS, None]},
        "regrade_resolved": {"type": ["boolean", "null"]},
    },
}


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def results_path(exp_dir):
    return Path(exp_dir) / RESULTS_FILE


def records_path(exp_dir, run_id):
    return Path(exp_dir) / RECORDS_DIR / f"{run_id}.jsonl"


def load_results(exp_dir):
    return json.loads(results_path(exp_dir).read_text())


def write_results(exp_dir, results):
    results_path(exp_dir).write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n")


def load_records(exp_dir, run_id):
    path = records_path(exp_dir, run_id)
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def write_records(exp_dir, run_id, records):
    path = records_path(exp_dir, run_id)
    path.parent.mkdir(exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))


def run_scheme(run):
    """比較してよい run の組を決める鍵。評価セット、採点バックエンド、採点側スタックの版が揃っている run どうしだけを比べる。"""
    ev = run["evalset"]
    # 並列数が違うと 1 ストリームの生成速度が変わり、同じ時間予算でできる作業量が変わるため、鍵に入れる
    return (
        f"{ev['id']}_v{ev['version']}:{ev['sha256'][:8]}|{run['env']['sandbox']}|{run['stack']['harness_version']}"
        f"|c{run['env']['concurrency']}"
    )


def schema_errors(instance, schema):
    return [
        f"{'.'.join(map(str, e.absolute_path)) or '(root)'}: {e.message}"
        for e in jsonschema.Draft202012Validator(schema).iter_errors(instance)
    ]


def effective_eval_config_errors(eval_config, env):
    """env.effective_eval_config が agent の eval_config に time_scale を掛けたものになっているか。

    time_scale で伸び縮みさせるのは max_time_minutes だけ。回数と pytest の制限時間は GPU の速さに依らないため。
    """
    effective = env["effective_eval_config"]
    errors = [
        f"env.effective_eval_config.{key} {effective[key]} が agent.eval_config の {eval_config[key]} と一致しない"
        for key in ("timeout_seconds", "max_tool_calls", "max_turns")
        if effective[key] != eval_config[key]
    ]
    expected = eval_config["max_time_minutes"] * env["time_scale"]
    if not math.isclose(effective["max_time_minutes"], expected, rel_tol=1e-6):
        errors.append(
            f"env.effective_eval_config.max_time_minutes {effective['max_time_minutes']} が "
            f"agent.eval_config.max_time_minutes × time_scale（{expected:g}）と一致しない"
        )
    return errors


def validate(results, exp_dir, known_ids, current_bundle_sha256=None):
    """スキーマに加えて、スキーマでは表せないフィールド間の整合と records との一致を検査する。

    current_bundle_sha256 を渡すと、agent/ が run の後に書き換えられていないかも確かめる。
    """
    errors = schema_errors(results, RESULTS_SCHEMA)
    if errors:
        return errors, []

    warnings = []
    exp_dir = Path(exp_dir)
    exp_id = results["exp_id"]
    if exp_id != exp_dir.name:
        errors.append(f"exp_id {exp_id} がディレクトリ名 {exp_dir.name} と一致しない")
    if not re.match(ORIGIN_PATTERNS[results["origin"]], exp_id):
        errors.append(f"origin {results['origin']} の実験は {ORIGIN_PATTERNS[results['origin']]} で命名する")
    parent = results["parent"]
    if parent == exp_id:
        errors.append("parent に自分自身を指定している")
    elif parent is not None and parent not in known_ids:
        errors.append(f"parent {parent} が experiments/ に存在しない")
    try:
        if datetime.fromisoformat(results["created_at"]).tzinfo is None:
            errors.append("created_at にタイムゾーンがない")
    except ValueError:
        errors.append(f"created_at {results['created_at']} が ISO 8601 形式でない")

    agent_sha = results["agent"]["bundle_sha256"]
    if current_bundle_sha256 is not None and results["runs"] and current_bundle_sha256 != agent_sha:
        errors.append("agent/ が run の後に書き換えられている。変更は make new で新しい実験に複製してから行う")

    seen = set()
    for run in results["runs"]:
        rid = run["run_id"]
        label = f"run {rid}"
        if rid in seen:
            errors.append(f"{label}: run_id が重複している")
        seen.add(rid)
        if run["bundle_sha256"] != agent_sha:
            errors.append(f"{label}: 実行時の agent/ の sha256 が results.json の agent と一致しない")
        ev = run["evalset"]
        ev_name = f"{ev['id']}_v{ev['version']}"
        if not rid.startswith(f"{ev_name}-"):
            errors.append(f"{label}: run_id の接頭辞が評価セット {ev_name} と一致しない")
        errors += [f"{label}: {e}" for e in effective_eval_config_errors(results["agent"]["eval_config"], run["env"])]
        ev_path = evalset_path(ev_name)
        ev_ids = None
        if not ev_path.exists():
            errors.append(f"{label}: 評価セットのファイル {ev_path.name} がない")
        elif validate_evalset(ev_data := json.loads(ev_path.read_text()), ev_name):
            errors.append(f"{label}: 評価セットのファイル {ev_path.name} が不正")
        else:
            ev_ids = set(ev_data["instance_ids"])
            if ev_data["sha256"] != ev["sha256"]:
                errors.append(f"{label}: 評価セットの sha256 が evalsets/ のファイルと一致しない")
            if len(ev_ids) != ev["n"]:
                errors.append(f"{label}: evalset.n {ev['n']} が評価セットの件数 {len(ev_ids)} と一致しない")

        if run["status"] != "done":
            if run["status"] == "running":
                warnings.append(f"{label}: status が running のまま")
            continue
        score = run["score"]
        if score is None:
            errors.append(f"{label}: status が done なのに score が null")
            continue
        if score["n"] != ev["n"]:
            errors.append(f"{label}: score.n {score['n']} が評価セットの件数 {ev['n']} と一致しない")
        if not math.isclose(score["rate"], score["resolved"] / score["n"], abs_tol=1e-9):
            errors.append(f"{label}: score.rate が resolved / n と一致しない")
        if run["finished_at"] is None or run["wall_time_sec"] is None:
            errors.append(f"{label}: status が done なのに finished_at か wall_time_sec が null")

        rpath = records_path(exp_dir, rid)
        if not rpath.exists():
            errors.append(f"{label}: {RECORDS_DIR}/{rid}.jsonl がない")
            continue
        try:
            records = load_records(exp_dir, rid)
        except json.JSONDecodeError as e:
            errors.append(f"{label}: records を JSON Lines として読めない: {e}")
            continue
        record_errors = [
            f"{label}: records の {rec.get('instance_id', '?') if isinstance(rec, dict) else '?'}: {e}"
            for rec in records
            for e in schema_errors(rec, RECORD_SCHEMA)
        ]
        # 以降の突き合わせはキーが揃っている前提のため、スキーマ違反があればこの run の検査をここで打ち切る
        if record_errors:
            errors += record_errors
            continue
        rec_ids = [r["instance_id"] for r in records]
        if len(rec_ids) != len(set(rec_ids)):
            errors.append(f"{label}: records に instance_id の重複がある")
        if ev_ids is not None and set(rec_ids) != ev_ids:
            errors.append(f"{label}: records の instance_id が評価セットと一致しない")
        if ids_sha256(rec_ids) != ev["sha256"]:
            errors.append(f"{label}: records の instance_id の sha256 が evalset.sha256 と一致しない")
        if sum(r["resolved"] for r in records) != score["resolved"]:
            errors.append(f"{label}: records の resolved の合計が score.resolved と一致しない")
        regrade = run["regrade"]
        graded = [r for r in records if r["regrade_resolved"] is not None]
        if regrade is None:
            if graded:
                errors.append(f"{label}: regrade が null なのに records に regrade_resolved がある")
        else:
            if len(graded) != regrade["n"]:
                errors.append(f"{label}: regrade.n が records の regrade_resolved の件数と一致しない")
            if sum(r["regrade_resolved"] for r in graded) != regrade["resolved"]:
                errors.append(f"{label}: regrade.resolved が records の regrade_resolved の合計と一致しない")
            if not math.isclose(regrade["rate"], regrade["resolved"] / regrade["n"], abs_tol=1e-9):
                errors.append(f"{label}: regrade.rate が resolved / n と一致しない")

    if results["runs"] and all(r["status"] == "done" for r in results["runs"]) and not results["conclusion"]:
        warnings.append("conclusion が未記入")
    return errors, warnings


def load_all(experiments_dir, bundle_sha256_fn=None):
    """experiments/*/results.json を読み、実験ごとに (path, results, errors, warnings) を返す。

    bundle_sha256_fn に agent ディレクトリから sha256 を返す関数を渡すと、agent/ の改変も検査する。
    """
    experiments_dir = Path(experiments_dir)
    paths = sorted(experiments_dir.glob(f"*/{RESULTS_FILE}"))
    known_ids = {p.name for p in experiments_dir.iterdir() if p.is_dir()}
    report = []
    for path in paths:
        try:
            results = json.loads(path.read_text())
        except json.JSONDecodeError as e:
            report.append((path, None, [f"JSON として読めない: {e}"], []))
            continue
        current = None
        if bundle_sha256_fn is not None and (path.parent / "agent").is_dir():
            current = bundle_sha256_fn(path.parent / "agent")
        errors, warnings = validate(results, path.parent, known_ids, current)
        report.append((path, results, errors, warnings))
    return report
