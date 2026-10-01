"""手元の評価に使うタスク集合。参照元の CV 分割に当たる。

評価セットは evalsets/<id>_v<version>.json に固定し、実験ごとに変えない。
中身を変えるときは version を上げる。id・version・sha256 が違う実行どうしは比較しない。
"""

import hashlib
import json

from src.paths import EVALSETS_DIR

EVALSET_KEYS = {"id", "version", "harness_version", "controls", "seed", "instance_ids", "sha256", "notes"}


def ids_sha256(instance_ids):
    return hashlib.sha256("\n".join(sorted(instance_ids)).encode()).hexdigest()


def evalset_name(evalset_id, version):
    return f"{evalset_id}_v{version}"


def evalset_path(name):
    return EVALSETS_DIR / f"{name}.json"


def load_evalset(name):
    """name は 'dev30_v1' の形。ファイルの中身が改変されていないことを sha256 で確かめてから返す。"""
    data = json.loads(evalset_path(name).read_text())
    errors = validate_evalset(data, name)
    if errors:
        raise ValueError(f"評価セット {name} が不正:\n" + "\n".join(f"  - {e}" for e in errors))
    return data


def validate_evalset(data, name=None):
    errors = []
    missing = EVALSET_KEYS - set(data)
    if missing:
        return [f"キーがない: {sorted(missing)}"]
    ids = data["instance_ids"]
    if ids != sorted(set(ids)):
        errors.append("instance_ids が重複なしの昇順でない")
    if ids_sha256(ids) != data["sha256"]:
        errors.append("sha256 が instance_ids と一致しない")
    if name is not None and evalset_name(data["id"], data["version"]) != name:
        errors.append(f"ファイル名 {name} が id と version に一致しない")
    return errors


def evalset_record(data):
    """results.json の run に残す識別子。"""
    return {"id": data["id"], "version": data["version"], "sha256": data["sha256"], "n": len(data["instance_ids"])}


def write_evalset(evalset_id, version, instance_ids, harness_version, controls, seed, notes):
    data = {
        "id": evalset_id,
        "version": version,
        "harness_version": harness_version,
        "controls": controls,
        "seed": seed,
        "instance_ids": sorted(set(instance_ids)),
        "sha256": ids_sha256(instance_ids),
        "notes": notes,
    }
    path = evalset_path(evalset_name(evalset_id, version))
    if path.exists():
        raise FileExistsError(f"{path} は既にある。中身を変えるときは version を上げる")
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return path
