import shutil

from src.bundle import build_zip, bundle_sha256, compile_check, describe_agent, static_check
from src.paths import AGENT_DIR, EXPERIMENTS_DIR


def copy_agent(tmp_path):
    d = tmp_path / "agent"
    shutil.copytree(EXPERIMENTS_DIR / "exp001" / AGENT_DIR, d)
    return d


def test_同じ中身の_agent_からは同じバイト列の_zip_ができる(tmp_path):
    agent = copy_agent(tmp_path)
    first = build_zip(agent, tmp_path / "a.zip")
    (agent / "agent.yaml").touch()
    assert build_zip(agent, tmp_path / "b.zip") == first


def test_OS_が作るファイルは_bundle_の同一性に影響しない(tmp_path):
    agent = copy_agent(tmp_path)
    before = bundle_sha256(agent)
    (agent / ".DS_Store").write_bytes(b"x")
    assert bundle_sha256(agent) == before


def test_exp001_は採点側と同じ手順で_compile_できる():
    agent = compile_check(EXPERIMENTS_DIR / "exp001" / AGENT_DIR)
    assert agent.name == "swe_baseline_agent"


def test_採点側が受け付けない拡張子と別のモデルはエラーにする(tmp_path):
    agent = copy_agent(tmp_path)
    (agent / "notes.ipynb").write_text("{}")
    yaml_path = agent / "agent.yaml"
    yaml_path.write_text(yaml_path.read_text().replace("gemma-4-31b-it-qat-w4a16-ct", "gemma-4-31b-it", 1))

    errors, _ = static_check(agent)

    assert any("拡張子" in e for e in errors)
    assert any("model" in e for e in errors)


def test_予算が_12_時間を超える見積もりはエラーにする(tmp_path):
    agent = copy_agent(tmp_path)
    config = agent / "eval_config.yaml"
    config.write_text(config.read_text().replace("max_time_minutes: 4.5", "max_time_minutes: 6"))

    errors, _ = static_check(agent)

    assert any("12 時間を超える" in e for e in errors)


def test_要約には採点側が読む予算の_4_キーが入る():
    desc = describe_agent(EXPERIMENTS_DIR / "exp001" / AGENT_DIR)
    assert desc["eval_config"] == {
        "timeout_seconds": 180,
        "max_tool_calls": 40,
        "max_time_minutes": 4.5,
        "max_turns": 50,
    }
    assert desc["n_agents"] == 2
