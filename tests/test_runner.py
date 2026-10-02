import os

import pytest
from conftest import SMOKE, SMOKE_IDS
from fake_llm import FakeLLM

from src.results import load_records
from src.runner import effective_eval_config, run_eval, to_record


def test_手元の予算は時間だけを_time_scale_で縮める():
    base = {"timeout_seconds": 180, "max_tool_calls": 40, "max_time_minutes": 4.0, "max_turns": 50}
    assert effective_eval_config(base, 0.5) == {**base, "max_time_minutes": 2.0}


def test_swegemma_の結果を_records_の形に写す():
    class Result:
        resolved = True
        agent_patch = "diff --git a/x b/x\n"
        test_exit_code = 0
        tool_calls = 5
        total_llm_calls = 7
        total_tokens = 1234
        duration_seconds = 42.0
        error_message = ""

    class Task:
        instance_id = "rich_3061"
        repo = "Textualize/rich"

    record = to_record(Result(), Task())

    assert record["resolved"] is True
    assert record["patch_bytes"] == len(Result.agent_patch)
    assert record["error"] is None
    assert record["regrade_resolved"] is None


# Docker のサンドボックスでタスクを 3 つ回すため数分かかる。RUN_SLOW=1 のときだけ走らせる
@pytest.mark.skipif(os.environ.get("RUN_SLOW") != "1", reason="RUN_SLOW=1 のときだけ走らせる")
def test_偽の_LLM_で評価セットを最後まで回せる(exp_dir):
    with FakeLLM() as llm:
        run = run_eval(exp_dir, SMOKE, platform="mac", sandbox="docker", api_base=llm.api_base)

    assert run["status"] == "done"
    assert run["score"]["resolved"] == 0
    assert [r["instance_id"] for r in load_records(exp_dir, run["run_id"])] == SMOKE_IDS
    assert llm.requests
