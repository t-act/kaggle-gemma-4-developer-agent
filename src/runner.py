"""GPU 環境で vLLM を起動し、swegemma の Evaluator で評価セットを回して run を記録する。

EvalConfig と vLLM の設定は、公式の Getting Started ノートと HARNESS_README の採点側の記述に揃える。
両者が食い違う値は採点側（src/stack.py）に合わせる。
"""

import asyncio
import platform
import re
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

from src import stack
from src.bundle import load_eval_config
from src.experiment import EvalRun
from src.paths import (
    AGENT_DIR,
    EMBEDDINGS_DIR,
    GRAPHS_DIR,
    MODELS_DIR,
    RUNS_DIR,
    SNAPSHOTS_DIR,
    TASKS_PATH,
    TEST_WHEELS_DIR,
)
from src.tasks import tasks_by_id

MODEL_PATH_FILE = MODELS_DIR / "MODEL_PATH"
VLLM_HOST = "127.0.0.1"
VLLM_PORT = 8000
# 採点側の vLLM の設定（HARNESS_README §3.1）。手元の GPU に合わせて変えるのは gpu_memory_utilization と kv_cache_dtype だけ
VLLM_MAX_LORAS = 8
VLLM_MAX_LORA_RANK = 128
VLLM_STARTUP_TIMEOUT_SECONDS = 1200
_GENERATION_TOKENS = re.compile(r"^vllm:generation_tokens_total(?:\{[^}]*\})?\s+([0-9.eE+]+)$", re.MULTILINE)


def platform_name():
    if Path("/content").is_dir() and Path("/opt/google").exists():
        return "colab"
    if Path("/kaggle").is_dir():
        return "kaggle"
    return "mac" if platform.system() == "Darwin" else "linux"


def gpu_names():
    if shutil.which("nvidia-smi") is None:
        return []
    out = subprocess.run(
        ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return [line.strip() for line in out.splitlines() if line.strip()]


def gpu_label():
    names = gpu_names()
    if not names:
        return None
    return f"{len(names)}x {names[0]}" if len(set(names)) == 1 else " + ".join(names)


def tensor_parallel_size():
    """公式ノートと同じく、GPU が 4 枚なら 4、2〜3 枚なら 2、それ以外は 1。"""
    n = len(gpu_names())
    return 4 if n >= 4 else 2 if n >= 2 else 1


def effective_eval_config(eval_config, time_scale):
    """手元で使う予算。time_scale で伸び縮みさせるのは時間だけで、回数と pytest の制限時間は GPU の速さに依らない。"""
    return {**eval_config, "max_time_minutes": eval_config["max_time_minutes"] * time_scale}


def default_model_path():
    if not MODEL_PATH_FILE.exists():
        raise FileNotFoundError(f"{MODEL_PATH_FILE} がない。make model でモデルを取得する")
    return MODEL_PATH_FILE.read_text().strip()


def generation_tokens(base_url):
    """vLLM の Prometheus 指標から、起動以来の生成トークン数を読む。読めなければ None。"""
    try:
        with urllib.request.urlopen(f"{base_url.removesuffix('/v1')}/metrics", timeout=10) as res:
            text = res.read().decode()
    # 指標が取れないのは計測の欠けで、評価そのものは続けられるため、例外を記録の None に変える
    except OSError:
        return None
    values = [float(v) for v in _GENERATION_TOKENS.findall(text)]
    return sum(values) if values else None


def start_vllm(agent_dir, model_path, gpu_memory_utilization, kv_cache_dtype, max_model_len):
    """vLLM を起動し、(server, adapter_manifest, 記録用の設定) を返す。vllm は GPU 環境にしかないため、ここで読み込む。"""
    from adk_submission import VllmConfig, VllmServer, discover_adapters
    from swegemma.config import ALLOWED_ADAPTER_EXTENSIONS

    adapters = discover_adapters(str(agent_dir), adapter_extensions=ALLOWED_ADAPTER_EXTENSIONS)
    config = VllmConfig(
        model=str(model_path),
        port=VLLM_PORT,
        host=VLLM_HOST,
        tool_call_parser=stack.VLLM_TOOL_CALL_PARSER,
        reasoning_parser=stack.VLLM_REASONING_PARSER,
        # 公式ノートは渡していないが、採点側の inference.py は渡している（HARNESS_README §3.1）
        default_chat_template_kwargs={"enable_thinking": True},
        kv_cache_dtype=None if kv_cache_dtype == "auto" else kv_cache_dtype,
        max_model_len=max_model_len,
        dtype="bfloat16",
        gpu_memory_utilization=gpu_memory_utilization,
        enable_auto_tool_choice=True,
        # adapter がないのに LoRA を有効にすると、LoRA 用の領域の分だけ KV キャッシュが縮むため、同梱したときだけ有効にする
        enable_lora=bool(adapters.adapters),
        max_loras=VLLM_MAX_LORAS,
        max_lora_rank=VLLM_MAX_LORA_RANK,
        tensor_parallel_size=tensor_parallel_size(),
        startup_timeout=VLLM_STARTUP_TIMEOUT_SECONDS,
    )
    server = VllmServer(config, adapter_manifest=adapters)
    started = time.perf_counter()
    server.start()
    record = {
        "model": str(model_path),
        "max_model_len": max_model_len,
        "gpu_memory_utilization": gpu_memory_utilization,
        "kv_cache_dtype": kv_cache_dtype,
        "tensor_parallel_size": config.tensor_parallel_size,
        "enable_lora": config.enable_lora,
        "adapters": sorted(adapters.adapters),
        "startup_seconds": round(time.perf_counter() - started, 1),
    }
    print(f"[vllm] {server.base_url} で起動した（{record['startup_seconds']} 秒、tp={config.tensor_parallel_size}）")
    return server, adapters, record


def save_vllm_log(server, run_dir):
    """vLLM のサーバーログを runs/<run_id>/vllm.log.gz に残す。trace に出ない待ち時間（再試行や記録されない生成）を後から確かめるため。"""
    import gzip

    src = Path(server.log_path)
    if not src.exists():
        return
    run_dir.mkdir(parents=True, exist_ok=True)
    with src.open("rb") as f, gzip.open(run_dir / "vllm.log.gz", "wb") as out:
        shutil.copyfileobj(f, out)


def declared_model(agent_dir):
    """agent/ が宣言するモデルの名前。1 つの提出の中ではモデルを 1 つにそろえる決まり（運営の告知 748287）を確かめる。"""
    from adk_submission.discovery import discover_declared_models

    names = sorted({m.strip() for m in discover_declared_models(agent_dir)})
    if len(names) != 1:
        raise ValueError(f"agent/ が宣言するモデルは 1 つにする: {names}")
    return names[0]


def model_registry(agent_dir, server=None, api_base=None, adapters=None):
    """宣言したモデルとアダプタを、OpenAI 互換の口に向けて登録する。

    swegemma 0.2.11 で決まった名前の一覧（setup_gemma_model_registry）がなくなり、採点側は宣言されたモデルを
    そのまま登録するようになった（swegemma.cli._build_cli_model_registry）。手元も同じ作り方にそろえる。
    """
    from adk_submission import ModelRegistry
    from google.adk.models.lite_llm import LiteLlm

    declared = declared_model(agent_dir)
    if server is not None:
        return server.create_model_registry(
            aliases=[declared, stack.MODEL_NAME], model_prefix="openai/", api_key="EMPTY"
        )

    def lite(name):
        return LiteLlm(model=f"openai/{name}", api_base=api_base, api_key="EMPTY", num_retries=5)

    models = ModelRegistry()
    models.register(declared, lite(declared))
    for name in getattr(adapters, "adapters", None) or {}:
        models.register(name, lite(name))
    return models


def eval_config(exp_dir, run_id, effective, sandbox, models, adapters, task_ids, concurrency):
    from google.adk.agents.context_cache_config import ContextCacheConfig
    from google.adk.apps._configs import EventsCompactionConfig
    from swegemma.config import EvalConfig, build_submission_limits

    limits, generation_constraints = build_submission_limits()
    return EvalConfig(
        tasks_path=TASKS_PATH,
        snapshots_dir=SNAPSHOTS_DIR,
        results_dir=Path(exp_dir) / RUNS_DIR / run_id,
        submission_dir=Path(exp_dir) / AGENT_DIR,
        models=models,
        sandbox=sandbox,
        image=stack.SANDBOX_IMAGE,
        timeout_seconds=effective["timeout_seconds"],
        max_time_minutes=effective["max_time_minutes"],
        max_tool_calls=effective["max_tool_calls"],
        max_turns=effective["max_turns"],
        limits=limits,
        generation_constraints=generation_constraints,
        adapter_manifest=adapters,
        context_cache_config=ContextCacheConfig(**stack.CONTEXT_CACHE),
        events_compaction_config=EventsCompactionConfig(**stack.COMPACTION),
        graph_dir=str(GRAPHS_DIR),
        embeddings_dir=str(EMBEDDINGS_DIR),
        wheels_dir=TEST_WHEELS_DIR,
        task_ids=task_ids,
        concurrency=concurrency,
        display_mode="auto" if concurrency > 1 else "single",
        verbose=False,
    )


def to_record(result, task):
    """swegemma の TaskResult を records/<run_id>.jsonl の 1 行（src/results.py の RECORD_SCHEMA）にする。"""
    patch = getattr(result, "agent_patch", "") or ""
    error = getattr(result, "error_message", None)
    return {
        "instance_id": task.instance_id,
        "repo": task.repo,
        "resolved": bool(result.resolved),
        "patch": patch,
        "patch_bytes": len(patch.encode()),
        "test_exit_code": getattr(result, "test_exit_code", None),
        "tool_calls": getattr(result, "tool_calls", None),
        "llm_calls": getattr(result, "total_llm_calls", None),
        "total_tokens": getattr(result, "total_tokens", None),
        "duration_seconds": getattr(result, "duration_seconds", None),
        "error": error or None,
        "failure_tag": None,
        "regrade_resolved": None,
    }


def missing_record(task, reason):
    return {
        "instance_id": task.instance_id,
        "repo": task.repo,
        "resolved": False,
        "patch": "",
        "patch_bytes": 0,
        "test_exit_code": None,
        "tool_calls": None,
        "llm_calls": None,
        "total_tokens": None,
        "duration_seconds": None,
        "error": reason,
        "failure_tag": None,
        "regrade_resolved": None,
    }


def summarize_usage(records, decode_tok_s):
    def total(key):
        values = [r[key] for r in records if r[key] is not None]
        return int(sum(values)) if values else None

    seconds = [r["duration_seconds"] for r in records if r["duration_seconds"] is not None]
    return {
        "tool_calls": total("tool_calls"),
        "llm_calls": total("llm_calls"),
        "total_tokens": total("total_tokens"),
        "agent_seconds_mean": round(sum(seconds) / len(seconds), 1) if seconds else None,
        "decode_tok_s": decode_tok_s,
    }


def check_data(task_ids):
    by_id = tasks_by_id()
    missing = [iid for iid in task_ids if iid not in by_id or not (SNAPSHOTS_DIR / f"{iid}.tgz").exists()]
    if missing:
        raise FileNotFoundError(f"競技データが足りない: {missing}。make data-subset SET=<評価セット> で展開する")
    return by_id


def run_eval(
    exp_dir,
    evalset_name,
    platform,
    time_scale=1.0,
    concurrency=1,
    sandbox="subprocess",
    api_base=None,
    model_path=None,
    gpu_memory_utilization=0.90,
    kv_cache_dtype="auto",
    max_model_len=stack.VLLM_MAX_MODEL_LEN,
):
    """評価セットを回して run を 1 つ記録し、run の dict を返す。

    api_base を渡すと、vLLM を起動せずにその OpenAI 互換の口を使う（起動済みのサーバや、テスト用の偽物）。
    """
    from swegemma.evaluate import Evaluator

    exp_dir = Path(exp_dir)
    agent_dir = exp_dir / AGENT_DIR
    effective = effective_eval_config(load_eval_config(agent_dir), time_scale)
    env = {
        "platform": platform,
        "gpu": gpu_label(),
        "sandbox": sandbox,
        "concurrency": concurrency,
        "time_scale": time_scale,
        "effective_eval_config": effective,
        "vllm": {"api_base": api_base} if api_base else None,
    }
    server = None
    with EvalRun(exp_dir, evalset_name, env) as run:
        by_id = check_data(run.instance_ids)
        try:
            if api_base is None:
                server, adapters, vllm_record = start_vllm(
                    agent_dir, model_path or default_model_path(), gpu_memory_utilization, kv_cache_dtype, max_model_len
                )
                env["vllm"] = vllm_record
                base_url = server.base_url
            else:
                from adk_submission import discover_adapters
                from swegemma.config import ALLOWED_ADAPTER_EXTENSIONS

                adapters = discover_adapters(str(agent_dir), adapter_extensions=ALLOWED_ADAPTER_EXTENSIONS)
                base_url = api_base
            models = model_registry(agent_dir, server=server, api_base=api_base, adapters=adapters)
            config = eval_config(
                exp_dir, run.run_id, effective, sandbox, models, adapters, run.instance_ids, concurrency
            )
            tokens_before = generation_tokens(base_url) if server is not None else None
            started = time.perf_counter()
            result = asyncio.run(Evaluator(config).run())
            elapsed = time.perf_counter() - started
            tokens_after = generation_tokens(base_url) if server is not None else None
        finally:
            if server is not None:
                # stop() がログのファイルを消すため、止める前に写す
                save_vllm_log(server, Path(exp_dir) / RUNS_DIR / run.run_id)
                server.stop()

        decode_tok_s = None
        if tokens_before is not None and tokens_after is not None and elapsed > 0:
            decode_tok_s = round((tokens_after - tokens_before) / elapsed, 1)
        got = {r.instance_id: r for r in result.task_results}
        records = [
            to_record(got[iid], by_id[iid])
            if iid in got
            else missing_record(by_id[iid], "Evaluator が結果を返さなかった")
            for iid in run.instance_ids
        ]
        run.finish(records, summarize_usage(records, decode_tok_s))
    return run.run
