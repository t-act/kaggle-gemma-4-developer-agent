import importlib.util

from src.evalsets import ids_sha256, load_evalset, validate_evalset
from src.paths import PROJECT_ROOT

spec = importlib.util.spec_from_file_location("make_evalset", PROJECT_ROOT / "scripts" / "make_evalset.py")
make_evalset = importlib.util.module_from_spec(spec)
spec.loader.exec_module(make_evalset)


def evalset(ids, **overrides):
    return {
        "id": "dev3",
        "version": 1,
        "harness_version": "h",
        "controls": [],
        "seed": 0,
        "instance_ids": sorted(ids),
        "sha256": ids_sha256(ids),
        "notes": "",
        **overrides,
    }


def test_リポジトリに置いた評価セットは改ざんされていない():
    assert load_evalset("smoke3_v1")["instance_ids"] == ["fastapi_14077", "requests_6592", "rich_3061"]


def test_instance_ids_を書き換えると_sha256_の不一致で見つかる():
    data = evalset(["a_1", "b_2"])
    data["instance_ids"] = ["a_1", "c_3"]
    assert any("sha256" in e for e in validate_evalset(data))


def test_run_id_に使えない文字の_id_は拒む():
    assert validate_evalset(evalset(["a_1"], id="dev-30"))


def control_rows(gold, empty):
    return {(iid, "gold"): {"resolved": ok} for iid, ok in gold.items()} | {
        (iid, "empty"): {"resolved": ok} for iid, ok in empty.items()
    }


def test_gold_が通り空パッチが通らないタスクだけを_sound_とする():
    rows = control_rows(
        gold={"a_1": True, "a_2": False, "a_3": True, "a_4": True},
        empty={"a_1": False, "a_2": False, "a_3": True},
    )

    sound, excluded = make_evalset.sound_ids({"docker-overlay": rows}, ["a_1", "a_2", "a_3", "a_4"])

    assert sound == ["a_1"]
    assert set(excluded) == {"a_2", "a_3", "a_4"}


def test_層別の分割は_repo_の比率を保ち_seed_で再現する():
    ids = [f"rich_{i}" for i in range(20)] + [f"fastapi_{i}" for i in range(10)]

    dev, holdout = make_evalset.stratified_split(ids, 9, seed=0)

    assert len(dev) == 9 and len(holdout) == 21
    assert sum(i.startswith("rich") for i in dev) == 6
    assert make_evalset.stratified_split(ids, 9, seed=0) == (dev, holdout)
    assert not set(dev) & set(holdout)
