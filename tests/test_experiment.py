import re

import pytest
from conftest import SMOKE, SMOKE_IDS, USAGE, make_env, make_record

from src.experiment import EvalRun
from src.paths import AGENT_DIR
from src.results import load_records, load_results, validate, write_records, write_results


def run_once(exp_dir, resolved_ids=(), env=None):
    with EvalRun(exp_dir, SMOKE, env or make_env()) as run:
        run.finish([make_record(i, i in resolved_ids) for i in SMOKE_IDS], USAGE)
    return run


def test_完了した_run_は_score_と_records_が揃って記録される(exp_dir):
    run = run_once(exp_dir, resolved_ids={"rich_3061"})

    results = load_results(exp_dir)
    assert run.run_id == "smoke3_v1-mac-r1"
    assert results["runs"][0]["status"] == "done"
    assert results["runs"][0]["score"] == {"resolved": 1, "n": 3, "rate": 1 / 3}
    assert [r["instance_id"] for r in load_records(exp_dir, run.run_id)] == SMOKE_IDS
    assert validate(results, exp_dir, set())[0] == []


def test_同じ評価セットを回し直すと_run_id_の番号が進む(exp_dir):
    run_once(exp_dir)
    assert run_once(exp_dir).run_id == "smoke3_v1-mac-r2"


def test_評価中の例外は_failed_として残り_例外はそのまま上がる(exp_dir):
    with pytest.raises(RuntimeError, match="vLLM"), EvalRun(exp_dir, SMOKE, make_env()):
        raise RuntimeError("vLLM が起動しない")

    run = load_results(exp_dir)["runs"][0]
    assert run["status"] == "failed"
    assert "vLLM が起動しない" in run["error"]


def test_finish_を呼ばずに抜けると_failed_になる(exp_dir):
    with pytest.raises(RuntimeError, match="finish"), EvalRun(exp_dir, SMOKE, make_env()):
        pass
    assert load_results(exp_dir)["runs"][0]["status"] == "failed"


def test_評価セットと食い違う_records_は受け付けない(exp_dir):
    with pytest.raises(ValueError, match="一致しない"), EvalRun(exp_dir, SMOKE, make_env()) as run:
        run.finish([make_record("rich_3061")], USAGE)


def test_time_scale_を掛け忘れた予算の_run_は始めない(exp_dir):
    env = make_env(time_scale=0.5)
    env["effective_eval_config"]["max_time_minutes"] = 4.5
    with pytest.raises(ValueError, match="time_scale"):
        EvalRun(exp_dir, SMOKE, env).__enter__()


def test_run_の後に_agent_を書き換えると_次の_run_を拒む(exp_dir):
    run_once(exp_dir)
    (exp_dir / AGENT_DIR / "prompts" / "system.md").write_text("書き換えた")

    with pytest.raises(RuntimeError, match="書き換えられている"):
        run_once(exp_dir)


def test_records_の_resolved_を改ざんすると検証で見つかる(exp_dir):
    run = run_once(exp_dir)
    records = load_records(exp_dir, run.run_id)
    records[0]["resolved"] = True
    write_records(exp_dir, run.run_id, records)

    errors, _ = validate(load_results(exp_dir), exp_dir, set())
    assert any("resolved の合計" in e for e in errors)


def test_regrade_の集計が_records_と食い違うと検証で見つかる(exp_dir):
    run = run_once(exp_dir)
    results = load_results(exp_dir)
    results["runs"][0]["regrade"] = {
        "backend": "docker",
        "image": "img@sha",
        "resolved": 1,
        "n": 3,
        "rate": 1 / 3,
        "graded_at": "2026-10-02T00:00:00+09:00",
        "mismatches": [],
    }
    write_results(exp_dir, results)

    errors, _ = validate(results, exp_dir, set())
    assert any("regrade" in e for e in errors)
    assert run.run_id in errors[0]


def test_仮説が空の実験は評価を始めない(exp_dir):
    config = exp_dir / "config.yaml"
    config.write_text(re.sub(r"^hypothesis:.*$", 'hypothesis: ""', config.read_text(), flags=re.MULTILINE))

    with pytest.raises(ValueError, match="hypothesis"):
        run_once(exp_dir)
