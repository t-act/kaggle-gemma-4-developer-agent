"""手元の評価に使うタスク集合。参照元の CV 分割に当たる。

評価セットは evalsets/<id>_v<version>.json に固定し、実験ごとに変えない。
中身を変えるときは version を上げる。id・version・sha256 が違う実行どうしは比較しない。
"""

import hashlib
import json

import jsonschema

from src.paths import EVALSETS_DIR

EVALSET_KEYS = {"id", "version", "harness_version", "controls", "seed", "instance_ids", "sha256", "notes"}
# run_id（<id>_v<n>-<platform>-r<k>）の一部になるため、src/results.py の RUN_ID_PATTERN が受け付ける文字に限る
EVALSET_ID_PATTERN = r"^[a-z0-9]+$"

EVALSET_SCHEMA = {
    "type": "object",
    "required": sorted(EVALSET_KEYS),
    "additionalProperties": False,
    "properties": {
        "id": {"type": "string", "pattern": EVALSET_ID_PATTERN},
        "version": {"type": "integer", "minimum": 1},
        "harness_version": {"type": "string", "minLength": 1},
        "controls": {"type": "array"},
        # 手で選んだ配線確認用のセットには seed がない
        "seed": {"type": ["integer", "null"]},
        "instance_ids": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}},
        "sha256": {"type": "string", "pattern": r"^[0-9a-f]{64}$"},
        "notes": {"type": "string"},
    },
}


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
    if not isinstance(data, dict):
        return ["JSON のオブジェクトでない"]
    missing = EVALSET_KEYS - set(data)
    if missing:
        return [f"キーがない: {sorted(missing)}"]
    errors = [
        f"{'.'.join(map(str, e.absolute_path)) or '(root)'}: {e.message}"
        for e in jsonschema.Draft202012Validator(EVALSET_SCHEMA).iter_errors(data)
    ]
    if errors:
        return errors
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
    ids = sorted(set(instance_ids))
    data = {
        "id": evalset_id,
        "version": version,
        "harness_version": harness_version,
        "controls": controls,
        "seed": seed,
        "instance_ids": ids,
        # 重複を除いた後の並びから求める。入力のままだと重複があったときに、読み込み時の検査と食い違うため
        "sha256": ids_sha256(ids),
        "notes": notes,
    }
    name = evalset_name(evalset_id, version)
    errors = validate_evalset(data, name)
    if errors:
        raise ValueError(f"評価セット {name} が不正:\n" + "\n".join(f"  - {e}" for e in errors))
    path = evalset_path(name)
    if path.exists():
        raise FileExistsError(f"{path} は既にある。中身を変えるときは version を上げる")
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return path
