import shutil

import pytest

from src.paths import AGENT_DIR, CONFIG_FILE, EXPERIMENTS_DIR

SMOKE = "smoke3_v1"
SMOKE_IDS = ["fastapi_14077", "requests_6592", "rich_3061"]


@pytest.fixture
def exp_dir(tmp_path):
    """exp001 の agent/ と config.yaml を写した、親のない一時的な実験。"""
    d = tmp_path / "exp901"
    d.mkdir()
    shutil.copytree(EXPERIMENTS_DIR / "exp001" / AGENT_DIR, d / AGENT_DIR)
    shutil.copy(EXPERIMENTS_DIR / "exp001" / CONFIG_FILE, d / CONFIG_FILE)
    return d


def make_env(time_scale=1.0):
    return {
        "platform": "mac",
        "gpu": None,
        "sandbox": "docker",
        "concurrency": 1,
        "time_scale": time_scale,
        "effective_eval_config": {
            "timeout_seconds": 180,
            "max_tool_calls": 40,
            "max_time_minutes": 4.5 * time_scale,
            "max_turns": 50,
        },
        "vllm": None,
    }


def make_record(instance_id, resolved=False, patch=""):
    return {
        "instance_id": instance_id,
        "repo": instance_id.rsplit("_", 1)[0],
        "resolved": resolved,
        "patch": patch,
        "patch_bytes": len(patch.encode()),
        "test_exit_code": 0 if resolved else 1,
        "tool_calls": 3,
        "llm_calls": 4,
        "total_tokens": 100,
        "duration_seconds": 10.0,
        "error": None,
        "failure_tag": None,
        "regrade_resolved": None,
    }


USAGE = {"tool_calls": 9, "llm_calls": 12, "total_tokens": 300, "agent_seconds_mean": 10.0, "decode_tok_s": None}
