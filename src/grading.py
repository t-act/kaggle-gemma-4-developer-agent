"""swegemma の Phase 2（verify_task）でパッチを採点する。gold・empty の対照と、Colab で作ったパッチの再採点に使う。

Evaluator は Phase 1（エージェントの実行）と組みになっていて、外から渡したパッチだけを採点する入口がない。
そのため verify_task を直接呼び、EvalConfig とサンドボックスの組み立ては swegemma/evaluate.py の Evaluator.__init__ に揃える。
"""

import asyncio
import contextvars
import json
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import docker
from adk_submission import ModelRegistry
from swegemma.config import EvalConfig
from swegemma.deduplication import resolve_task_snapshot_paths
from swegemma.harness import verification
from swegemma.harness.verification import verify_task
from swegemma.sandbox import ContainerConfig, ContainerManager, SubprocessManager
from swegemma.warnings import _suppress_warnings

from src.paths import CONTROLS_DIR, SNAPSHOTS_DIR, TASKS_PATH, TEST_WHEELS_DIR
from src.stack import HARNESS_VERSION, SANDBOX_IMAGE, SANDBOX_PROFILES

BACKENDS = ("docker", "subprocess")
CONTROL_KINDS = ("gold", "empty")
# 対照の既定の制限時間。exp001 の eval_config.timeout_seconds と同じ値にする
DEFAULT_TIMEOUT_SECONDS = 180
SUMMARY_MAX_CHARS = 300

_PYTEST_SUMMARY = re.compile(r"\b(passed|failed|errors?|skipped|no tests ran)\b.*\bin \d+(\.\d+)?s\b")
_MISSING_MODULE = re.compile(r"No module named '([\w.]+)'")
_MISSING_FIXTURE = re.compile(r"fixture '(\w+)' (?:not found|detected)")


def docker_image_id(image=SANDBOX_IMAGE):
    # images.get(名前) ではなく一覧から探す。Docker Desktop の containerd の画像ストアは、名前での問い合わせを
    # Mac 本体の arm64 で解決するため、linux/amd64 で作った画像に 404 を返すことがある
    found = docker.from_env().images.list(name=image)
    if not found:
        raise RuntimeError(f"サンドボックス画像 {image} がない。make image（overlay は make overlay）で作る")
    return found[0].id


def image_ref(image_id, image=SANDBOX_IMAGE):
    """記録に残す画像の識別子。タグは作り直すと別の中身を指すため、ID を添える。"""
    return f"{image}@{image_id}"


def controls_path(backend, profile, controls_dir=CONTROLS_DIR):
    """profile は src/stack.py の SANDBOX_PROFILES の鍵。subprocess では画像を使わないが、名前の形を揃える。"""
    return Path(controls_dir) / f"{backend}-{profile}-{HARNESS_VERSION}.jsonl"


def load_controls(path):
    """対照の記録を (instance_id, kind) ごとの最後の行にまとめる。

    記録は追記だけで書き換えない。採点し直した組は後ろの行が優先する。
    """
    latest = {}
    path = Path(path)
    if not path.exists():
        return latest
    for line in path.read_text().splitlines():
        if line.strip():
            row = json.loads(line)
            latest[(row["instance_id"], row["kind"])] = row
    return latest


def pytest_summary(test_output):
    """pytest の最終行と、足りないモジュールや fixture の名前。対照で gold が通らない理由を、ログを開かずに見分けるため。"""
    parts = []
    stdout = test_output.split("\nSTDERR:\n", 1)[0]
    lines = [line.strip(" =") for line in stdout.splitlines() if _PYTEST_SUMMARY.search(line)]
    if lines:
        parts.append(lines[-1])
    for label, pattern in (("No module named", _MISSING_MODULE), ("fixture", _MISSING_FIXTURE)):
        names = sorted(set(pattern.findall(test_output)))
        if names:
            parts.append(f"{label} " + ", ".join(names))
    return "; ".join(parts)[:SUMMARY_MAX_CHARS] or None


# テスト単位の結果を取るときだけ、採点の pytest が書く JUnit XML を読み出す。verify_task は終了コードが 0 のときしか
# XML を読まず、落ちたテストの名前を返さないため、sandbox_exec を包んで pytest の直後に XML を写す。
# 箱（dict）を渡していない採点では何もしないので、gold・empty の対照や再採点の判定は変わらない
_JUNIT_BOX = contextvars.ContextVar("junit_box", default=None)
_JUNIT_PATH = re.compile(r"--junitxml=(\S+)")
_original_sandbox_exec = verification.sandbox_exec


async def _capturing_sandbox_exec(docker, eval_id, cmd, *args, **kwargs):
    res = await _original_sandbox_exec(docker, eval_id, cmd, *args, **kwargs)
    box = _JUNIT_BOX.get()
    m = _JUNIT_PATH.search(cmd) if box is not None and "-m pytest" in cmd else None
    if m:
        xml = await _original_sandbox_exec(docker, eval_id, f"cat {m.group(1)} 2>/dev/null || true")
        box["xml"] = xml.stdout or ""
    return res


verification.sandbox_exec = _capturing_sandbox_exec


def junit_outcomes(xml_content):
    """{テストの識別子: "pass" | "fail" | "skip"}。識別子は classname::name（パラメータ付きは name に [..] が残る）。"""
    if not xml_content or not xml_content.strip():
        return {}
    try:
        root = ET.fromstring(xml_content)
    except ET.ParseError:
        return {}
    out = {}
    for tc in root.iter("testcase"):
        node = f"{tc.attrib.get('classname', '')}::{tc.attrib.get('name', '')}"
        if tc.find("failure") is not None or tc.find("error") is not None:
            out[node] = "fail"
        elif tc.find("skipped") is not None:
            out[node] = "skip"
        else:
            out[node] = "pass"
    return out


def _sandbox(backend, timeout_seconds, image_id):
    if backend == "docker":
        return ContainerManager(ContainerConfig(image=image_id, timeout_seconds=timeout_seconds))
    return SubprocessManager(timeout_seconds=timeout_seconds)


def _eval_config(backend, timeout_seconds, results_dir, image_id):
    # Phase 2 は submission_dir を読まないが、EvalConfig の必須引数のため結果の置き場を渡しておく
    return EvalConfig(
        tasks_path=TASKS_PATH,
        snapshots_dir=SNAPSHOTS_DIR,
        results_dir=results_dir,
        submission_dir=results_dir,
        models=ModelRegistry(),
        image=image_id or SANDBOX_IMAGE,
        sandbox=backend,
        wheels_dir=TEST_WHEELS_DIR,
        timeout_seconds=timeout_seconds,
        display_mode="quiet",
    )


async def _grade_one(sandbox, config, task, patch, log_path, per_test=False):
    box = {} if per_test else None
    _JUNIT_BOX.set(box)
    snapshot, base_snapshot, snapshot_patch = resolve_task_snapshot_paths(
        config.snapshots_dir, task.instance_id, task.repo
    )
    started = time.perf_counter()
    try:
        res = await verify_task(
            sandbox,
            config,
            task,
            snapshot,
            base_snapshot_path=base_snapshot,
            patch_path=snapshot_patch,
            agent_patch=patch,
            start_time=started,
        )
    # 例外は採点環境の故障で、パッチの良し悪しではない。他のタスクを止めず、crashed として呼び出し側に任せる
    except Exception as e:  # noqa: BLE001
        error = f"{type(e).__name__}: {e}"
        log_path.write_text(error + "\n")
        return {
            "instance_id": task.instance_id,
            "resolved": False,
            "test_exit_code": None,
            "error": error,
            "summary": None,
            "seconds": round(time.perf_counter() - started, 1),
            "crashed": True,
        }
    log_path.write_text(res.test_output)
    extra = {"tests": junit_outcomes(box.get("xml", ""))} if per_test else {}
    return {
        **extra,
        "instance_id": task.instance_id,
        "resolved": bool(res.resolved),
        "test_exit_code": res.test_exit_code,
        "error": res.error,
        "summary": pytest_summary(res.test_output),
        "seconds": round(time.perf_counter() - started, 1),
        "crashed": False,
    }


async def _grade_all(items, backend, concurrency, timeout_seconds, results_dir, image_id, on_result, per_test=False):
    sandbox = _sandbox(backend, timeout_seconds, image_id)
    config = _eval_config(backend, timeout_seconds, results_dir, image_id)
    semaphore = asyncio.Semaphore(concurrency)

    async def worker(task, patch):
        async with semaphore:
            result = await _grade_one(
                sandbox, config, task, patch, results_dir / f"{task.instance_id}.log", per_test=per_test
            )
        if on_result is not None:
            on_result(result)
        return result

    try:
        return await asyncio.gather(*(worker(task, patch) for task, patch in items))
    finally:
        sandbox.cleanup_all()


def grade(
    items,
    backend,
    concurrency,
    timeout_seconds,
    results_dir,
    profile="public",
    image_id=None,
    on_result=None,
    per_test=False,
):
    """(Task, パッチ) の組を採点し、入力と同じ順に結果の dict を返す。

    timeout_seconds は採点時の pytest の制限時間になる。採点側は提出物の eval_config の timeout_seconds を
    そのまま使うため（verification.py の pytest 呼び出し）、再採点では実験の値を渡す。
    結果は instance_id、resolved、test_exit_code、error、summary（pytest の最終行）、seconds、crashed。
    pytest の出力は results_dir/<instance_id>.log に残す。on_result を渡すと 1 件終わるごとに結果を渡して呼ぶ。
    per_test=True のときは、結果に tests（junit_outcomes の形のテストごとの結果）を足す。
    """
    if backend not in BACKENDS:
        raise ValueError(f"backend は {BACKENDS} のどれか: {backend}")
    ids = [task.instance_id for task, _ in items]
    if len(ids) != len(set(ids)):
        raise ValueError("同じ instance_id が複数ある。ログが上書きされるため、1 回の grade には 1 件ずつ渡す")
    missing = [
        task.instance_id
        for task, _ in items
        if not resolve_task_snapshot_paths(SNAPSHOTS_DIR, task.instance_id, task.repo)[0].exists()
    ]
    if missing:
        raise FileNotFoundError(f"snapshot がない: {missing}。make data（Colab では make data-subset）で展開する")
    if backend == "docker" and image_id is None:
        image_id = docker_image_id(SANDBOX_PROFILES[profile])
    results_dir = Path(results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    _suppress_warnings()
    return asyncio.run(
        _grade_all(items, backend, max(1, concurrency), timeout_seconds, results_dir, image_id, on_result, per_test)
    )


def resolved_by_spec(outcomes, spec):
    """テスト単位の判定（scripts/make_f2p.py の spec）。gold で通るテスト（f2p を含む）がすべて通れば成功。

    gold でも落ちるテストは、修正と関係ない環境の差なので見ない。spec は学習データ集めの判定だけに使い、
    評価（dev30・holdout）と train51 の判定は verify_task の resolved のまま変えない。
    """
    if not spec.get("f2p"):
        return False
    return all(outcomes.get(n) == "pass" for n in spec["gold_pass"])
