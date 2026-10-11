"""Mac から Colab CLI（google-colab-cli）で GPU ランタイムを動かし、評価して結果を持ち帰る。

  up     GPU ランタイムを確保し、リポジトリ（git bundle）を送る
  setup  依存の導入、評価セットの競技データ、モデルの取得（VM 上でバックグラウンド実行し、終わるまで待つ）
  eval   評価を回し、results.json と records/ を手元に持ち帰る
  down   ランタイムを止める（つないでいるだけで CU を消費するため）
  run    up、setup、eval を続けて行い、最後に必ず down する。進捗を data/colab/status.json に書き、終わると通知する
  status run の進捗（段階、タスク数、残り時間の目安、CU）を表示する

Kaggle のトークンは、setup がトークンを待っている間に人が
`colab upload -s <session> ~/.kaggle/access_token /root/.kaggle/access_token` で送る。
認証情報を外部に送る操作なので、このスクリプトでは行わない。
"""

import argparse
import gzip
import json
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unicodedata
from pathlib import Path

from src.evalsets import load_evalset
from src.paths import DATA_DIR, EXPERIMENTS_DIR, PROJECT_ROOT, RECORDS_DIR, RESULTS_FILE, RUNS_DIR

SESSION = "g4da"
REMOTE_REPO = "/content/g4da"
REMOTE_BUNDLE = "/content/repo.bundle"
TOKEN_PATH = "/root/.kaggle/access_token"
# 32k の文脈を bf16 の KV キャッシュで収めるには 80GB 級が要る。H100 は Pay As You Go では使えなかった
GPU_PREFERENCE = ["G4", "H100", "A100"]
POLL_SECONDS = 30
STATUS_DIR = DATA_DIR / "colab"
# セッションごとに分ける。G4 を複数台で同時に回すと、1 つのファイルでは進捗が混ざるため
STATUS_PATH = STATUS_DIR / f"status-{SESSION}.json"
# 進捗の確認のような短い呼び出しの制限時間。WebSocket が切れて返らないとき、長く待たずに取り直すため
POLL_CALL_TIMEOUT_SECONDS = 90


def write_status(**updates):
    """run の進捗を手元のファイルに残す。make colab-status は VM に問い合わせずにこれを読む。"""
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    status = json.loads(STATUS_PATH.read_text()) if STATUS_PATH.exists() else {}
    status.update(updates, updated_at=time.time())
    STATUS_PATH.write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n")
    return status


def cu_balance():
    out = colab("usage", check=False).stdout
    for line in out.splitlines():
        if line.startswith("Current balance:"):
            return float(line.split()[2])
    return None


def notify(title, message):
    """macOS の通知センターに出す。終わりを人が Claude Code に聞かなくても分かるように。"""
    script = f"display notification {json.dumps(message)} with title {json.dumps(title)}"
    subprocess.run(["osascript", "-e", script], check=False, capture_output=True)


def minutes(seconds):
    return f"{seconds / 60:.0f} 分"


# colab コマンド 1 回の制限時間と再試行の回数。WebSocket が切れたまま戻らず、評価の後の回収で止まったことがあるため
CALL_TIMEOUT_SECONDS = 600
POLL_FAILURE_LIMIT = 5
CALL_RETRIES = 3


def _call(cmd, input=None, check=True, capture=True, timeout=CALL_TIMEOUT_SECONDS):
    for attempt in range(1, CALL_RETRIES + 1):
        try:
            return subprocess.run(cmd, input=input, check=check, capture_output=capture, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            print(f"{' '.join(cmd[:3])} が {timeout} 秒で返らない（{attempt}/{CALL_RETRIES}）", flush=True)
    raise TimeoutError(f"{' '.join(cmd[:3])} が {CALL_RETRIES} 回とも返らない")


def colab(*args, check=True, capture=True):
    # upload と download は何度やり直しても同じ結果になる。確保した直後の upload が 1 回だけ失敗して run 全体が止まったことがあるため、やり直す
    retries = CALL_RETRIES if args and args[0] in ("upload", "download") else 1
    for attempt in range(1, retries + 1):
        try:
            return _call(["colab", *args], check=check, capture=capture)
        except subprocess.CalledProcessError as e:
            if attempt == retries:
                raise
            print(f"colab {args[0]} が失敗した（{attempt}/{retries}）: {(e.stderr or '').strip()[-200:]}", flush=True)
            time.sleep(POLL_SECONDS)


def remote_python(code, session, timeout=CALL_TIMEOUT_SECONDS):
    """VM の Jupyter カーネルで Python を実行し、標準出力を返す。"""
    out = _call(["colab", "exec", "-s", session], input=code, timeout=timeout).stdout
    return "\n".join(line for line in out.splitlines() if not line.startswith("[colab]"))


def remote_shell(cmd, session):
    code = f"import subprocess\nr = subprocess.run({cmd!r}, shell=True, capture_output=True, text=True)\nprint(r.stdout + r.stderr)\nprint('EXIT', r.returncode)\n"
    out = remote_python(code, session)
    if "EXIT 0" not in out:
        raise RuntimeError(f"VM でのコマンドが失敗した: {cmd}\n{out}")
    return out


def start_background(cmd, log, session):
    """長い処理は colab exec の接続に載せず、VM の上で切り離して走らせる。終わると log の末尾に DONE <終了コード> を書く。"""
    wrapped = f"({cmd}) > {log} 2>&1; echo DONE $? >> {log}"
    code = (
        "import subprocess\n"
        f"subprocess.Popen(['nohup', 'bash', '-c', {wrapped!r}], start_new_session=True)\n"
        "print('started')\n"
    )
    remote_python(code, session)


def wait_log(log, session, timeout_minutes, progress=None):
    """log の末尾に DONE が出るまで待つ。progress を渡すと、待つ間に定期的に呼んで進捗を書く。"""
    started = time.monotonic()
    tail = f"import re\nt = open({log!r}, errors='replace').read().replace('\\r', '\\n')\nm = re.search(r'^DONE (\\d+)$', t, re.M)\nprint('STATUS', m.group(1) if m else 'RUNNING')\nprint('\\n'.join(t.splitlines()[-8:]))\n"
    failures = 0
    while True:
        try:
            out = remote_python(tail, session, timeout=POLL_CALL_TIMEOUT_SECONDS)
            failures = 0
        except subprocess.CalledProcessError as e:
            # 見に行くだけの呼び出しは一時的に失敗することがある。VM の処理は切り離して走っているので、続けて失敗したときだけ諦める
            failures += 1
            print(
                f"進捗の確認に失敗した（{failures}/{POLL_FAILURE_LIMIT}）: {(e.stderr or '').strip()[-200:]}",
                flush=True,
            )
            if failures >= POLL_FAILURE_LIMIT:
                raise
            time.sleep(POLL_SECONDS)
            continue
        status = out.split("STATUS ", 1)[1].split()[0] if "STATUS " in out else "RUNNING"
        if status != "RUNNING":
            print(out)
            return int(status)
        if time.monotonic() - started > timeout_minutes * 60:
            print(out)
            raise TimeoutError(f"{timeout_minutes} 分たっても {log} が終わらない")
        if progress is not None:
            progress(out, time.monotonic() - started)
        time.sleep(POLL_SECONDS)


def setup_progress(out, elapsed):
    last = next((line.strip() for line in reversed(out.splitlines()) if line.strip()), "")
    line = f"セットアップ中（{minutes(elapsed)}）: {last[:100]}"
    write_status(phase="setup", progress=line)
    print(f"[progress] {line}", flush=True)


def eval_progress(exp, total, session):
    count_code = (
        "import glob, os\n"
        f"files = glob.glob({REMOTE_REPO!r} + '/experiments/{exp}/runs/*/task_results.jsonl')\n"
        "latest = max(files, key=os.path.getmtime) if files else None\n"
        "print('COUNT', sum(1 for _ in open(latest)) if latest else 0)\n"
    )

    def progress(_, elapsed):
        out = remote_python(count_code, session, timeout=POLL_CALL_TIMEOUT_SECONDS)
        done = int(out.split("COUNT ", 1)[1].split()[0]) if "COUNT " in out else 0
        eta = f"、残り約 {minutes(elapsed / done * (total - done))}" if done else ""
        line = f"[{exp}] 評価中 {done}/{total}、経過 {minutes(elapsed)}{eta}"
        eta_sec = elapsed / done * (total - done) if done else None
        status = write_status(
            phase="eval", current=exp, progress=line, done=done, total=total, eval_elapsed=elapsed, eta=eta_sec
        )
        status["exps"][exp] = f"評価中 {done}/{total}"
        write_status(exps=status["exps"])
        print(f"[progress] {line}", flush=True)

    return progress


def bundle_repo():
    path = Path(tempfile.mkdtemp()) / "repo.bundle"
    subprocess.run(["git", "bundle", "create", str(path), "main"], cwd=PROJECT_ROOT, check=True, capture_output=True)
    return path


def up(args):
    for gpu in [args.gpu] if args.gpu else GPU_PREFERENCE:
        result = colab("new", "-s", args.session, "--gpu", gpu, check=False)
        if "READY" in result.stdout + result.stderr:
            print(f"{gpu} のランタイムを確保した")
            break
        print(f"{gpu} は確保できなかった: {(result.stdout + result.stderr).strip().splitlines()[-1:]}")
    else:
        sys.exit("どの GPU も確保できなかった")
    push(args)
    remote_shell("mkdir -p /root/.kaggle", args.session)
    # トークンを待つ間に GPU ランタイムを回収されないよう、続けて setup を呼んで VM を動かし続ける
    print("続けて make colab-setup を実行する（トークンが届くまで VM を動かしながら待つ）")


def push(args):
    """手元の main を VM に送る。VM 側に GitHub のトークンを置かずに済むよう、git bundle で渡す。"""
    colab("upload", "-s", args.session, str(bundle_repo()), REMOTE_BUNDLE)
    remote_shell(
        f"if [ -d {REMOTE_REPO}/.git ]; then cd {REMOTE_REPO} && git pull -q {REMOTE_BUNDLE} main; "
        f"else git clone -q -b main {REMOTE_BUNDLE} {REMOTE_REPO}; fi && cd {REMOTE_REPO} && git log --oneline -1",
        args.session,
    )


def wait_token(session, timeout_minutes=20):
    """人が Kaggle のトークンを送るまで待つ。

    待つ間も VM でコードを走らせ続ける。カーネルの実行が途絶えると、バックエンドが数分で GPU ランタイムを回収するため。
    """
    check = f"import os\nprint('TOKEN', os.path.getsize({TOKEN_PATH!r}) if os.path.exists({TOKEN_PATH!r}) else 0)\n"
    started = time.monotonic()
    print(f"Kaggle のトークンを待っている: colab upload -s {session} ~/.kaggle/access_token {TOKEN_PATH}", flush=True)
    while "TOKEN 0" in remote_python(check, session, timeout=POLL_CALL_TIMEOUT_SECONDS):
        if time.monotonic() - started > timeout_minutes * 60:
            sys.exit(f"{timeout_minutes} 分待ってもトークンが届かない。make colab-down で止める")
        time.sleep(POLL_SECONDS)
    print("トークンが届いた", flush=True)


def setup(args):
    wait_token(args.session)
    cmd = (
        f"cd {REMOTE_REPO} && {'EXTRA_TEST_DEPS=1 ' if getattr(args, 'extra_test_deps', False) else ''}bash scripts/setup_gpu.sh"
        f" && uv run --no-sync python scripts/fetch_data.py --evalset {shlex.quote(args.evalset)}"
        " && (test -s models/MODEL_PATH || uv run --no-sync python scripts/fetch_model.py)"
    )
    start_background(cmd, "/content/setup.log", args.session)
    if wait_log("/content/setup.log", args.session, timeout_minutes=60, progress=setup_progress) != 0:
        sys.exit("セットアップが失敗した")


def fetch(exp, session):
    """VM の results.json と records/ を手元の実験ディレクトリに写す。"""
    remote_tgz = f"/content/{exp}_records.tgz"
    remote_shell(
        # trace と vLLM のログは失敗の分析に使う。runs/ は gitignore なので手元にだけ置く
        f"cd {REMOTE_REPO} && tar czf {remote_tgz} experiments/{exp}/{RESULTS_FILE} experiments/{exp}/{RECORDS_DIR}"
        f" $(ls -d experiments/{exp}/{RUNS_DIR}/*/traces experiments/{exp}/{RUNS_DIR}/*/vllm.log.gz 2>/dev/null)",
        session,
    )
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / "records.tgz"
        colab("download", "-s", session, remote_tgz, str(local))
        with tarfile.open(local) as tf:
            tf.extractall(PROJECT_ROOT, filter="data")
    run = json.loads((EXPERIMENTS_DIR / exp / RESULTS_FILE).read_text())["runs"][-1]
    print(f"{exp} {run['run_id']}: status={run['status']} score={run['score']} error={run['error']}")


def evaluate(args):
    push(args)
    # アダプタは gitignore で git bundle に入らないので、評価の前に VM へ直接送る
    adapters = EXPERIMENTS_DIR / args.exp / "agent" / "adapters"
    for f in sorted(adapters.rglob("*")) if adapters.exists() else []:
        if f.is_file():
            rel = f.relative_to(PROJECT_ROOT)
            upload_large(f, f"{REMOTE_REPO}/{rel}", args.session)
    flags = (
        f"--exp {shlex.quote(args.exp)} --evalset {shlex.quote(args.evalset)} --time-scale {args.time_scale}"
        f" --concurrency {args.concurrency}"
    )
    if args.kv_cache_dtype:
        flags += f" --kv-cache-dtype {shlex.quote(args.kv_cache_dtype)}"
    # 手元の results.json を VM に揃えてから回す。VM 側だけに古い run が残っていると run_id が食い違うため
    local_results = EXPERIMENTS_DIR / args.exp / RESULTS_FILE
    if local_results.exists():
        colab("upload", "-s", args.session, str(local_results), f"{REMOTE_REPO}/experiments/{args.exp}/{RESULTS_FILE}")
    # adapters/ は gitignore で git bundle に入らないため、別に送る
    adapters_dir = EXPERIMENTS_DIR / args.exp / "agent" / "adapters"
    for f in sorted(p for p in adapters_dir.rglob("*") if p.is_file()) if adapters_dir.is_dir() else []:
        rel = f.relative_to(PROJECT_ROOT)
        upload_large(f, f"{REMOTE_REPO}/{rel}", args.session)
    env = ""
    if getattr(args, "tasks_file", None):
        # 問題文を差し替えたファイルは競技データ由来で gitignore にあるため、git bundle と別に送る
        upload_large(PROJECT_ROOT / args.tasks_file, f"{REMOTE_REPO}/{args.tasks_file}", args.session)
        env = f"G4DA_TASKS_PATH={shlex.quote(f'{REMOTE_REPO}/{args.tasks_file}')} "
    start_background(
        f"cd {REMOTE_REPO} && {env}uv run --no-sync python scripts/eval.py {flags}", "/content/eval.log", args.session
    )
    total = len(load_evalset(args.evalset)["instance_ids"])
    progress = eval_progress(args.exp, total, args.session)
    code = wait_log("/content/eval.log", args.session, timeout_minutes=args.timeout_minutes, progress=progress)
    fetch(args.exp, args.session)
    if code != 0:
        sys.exit(f"評価が終了コード {code} で終わった")


def down(args):
    colab("stop", "-s", args.session, check=False, capture=False)
    colab("usage", capture=False)


def run(args):
    """確保から停止までを 1 回で行う。途中で何が起きても最後に止める。G4 は待っているだけで約 9 CU/時を使うため。

    --exp を複数渡すと、セットアップ 1 回で続けて評価する。セットアップ（依存、データ、モデル、vLLM の起動）の時間を実験ごとに払わないため。
    """
    exps = args.exp
    STATUS_PATH.unlink(missing_ok=True)
    write_status(
        started_at=time.time(),
        phase="up",
        evalset=args.evalset,
        exps=dict.fromkeys(exps, "待機"),
        balance_start=cu_balance(),
    )
    results = {}
    try:
        up(args)
        write_status(phase="token", progress="Kaggle のトークンを待っている")
        notify(
            f"Colab {args.session}",
            f"G4 を確保した。トークンを送る: colab upload -s {args.session} ~/.kaggle/access_token {TOKEN_PATH}",
        )
        setup(args)
        for i, exp in enumerate(exps):
            args.exp = exp
            # 同じ実験を続けて回すと exps の辞書では区別できないため、何回目かを別に残す
            write_status(round=i + 1, rounds=len(exps), round_started_at=time.time(), done=0)
            try:
                evaluate(args)
                run_record = json.loads((EXPERIMENTS_DIR / exp / RESULTS_FILE).read_text())["runs"][-1]
                score = run_record["score"]
                results[exp] = f"完了 Colab {score['resolved']}/{score['n']}（要 regrade）" if score else "失敗"
            # 1 つの実験の失敗で残りの実験と停止を止めないよう、記録して次へ進む
            except (SystemExit, Exception) as e:  # noqa: BLE001
                results[exp] = f"失敗: {e}"
                print(f"{exp} の評価が失敗した: {e}", flush=True)
            status = write_status()
            write_status(exps={**status["exps"], exp: results[exp]})
    finally:
        down(args)
        status = write_status(phase="stopped", progress="G4 を止めた", balance_end=cu_balance())
        summary = "、".join(f"{e}: {results.get(e, '未実行')}" for e in exps)
        notify(f"Colab {args.session} の評価が終わった", summary)


# colab upload は大きなファイル（130MB の学習データ）で失敗したため、圧縮して小分けに送り、VM で組み立てる
UPLOAD_PART_BYTES = 8 * 2**20


def upload_large(local, remote, session):
    remote_dir = str(Path(remote).parent)
    remote_shell(f"mkdir -p {shlex.quote(remote_dir)}", session)
    if local.stat().st_size <= UPLOAD_PART_BYTES:
        colab("upload", "-s", session, str(local), remote)
        return
    with tempfile.TemporaryDirectory() as td:
        packed = Path(td) / (local.name + ".gz")
        with local.open("rb") as src, gzip.open(packed, "wb") as dst:
            shutil.copyfileobj(src, dst)
        data = packed.read_bytes()
        parts = []
        for i in range(0, len(data), UPLOAD_PART_BYTES):
            part = Path(td) / f"part{i // UPLOAD_PART_BYTES:04d}"
            part.write_bytes(data[i : i + UPLOAD_PART_BYTES])
            colab("upload", "-s", session, str(part), f"{remote_dir}/.{local.name}.{part.name}")
            parts.append(f"{remote_dir}/.{local.name}.{part.name}")
    remote_shell(
        f"cat {' '.join(shlex.quote(x) for x in parts)} | gunzip > {shlex.quote(remote)} && rm -f {' '.join(shlex.quote(x) for x in parts)}",
        session,
    )
    print(f"{local.name} を {len(parts)} 個に分けて送った", flush=True)


def download_large(remote, local, session):
    """VM のファイルを持ち帰る。大きいもの（LoRA のアダプタは 1 個 250MB ほど）は VM で gzip して 8MB ずつに分け、手元で組み立てる。
    見つからないファイルは飛ばす（失敗した学習でも、残ったものは持ち帰るため）。"""
    local.parent.mkdir(parents=True, exist_ok=True)
    q = shlex.quote(remote)
    out = remote_python(
        f"import os\nprint('SIZE', os.path.getsize({remote!r}) if os.path.exists({remote!r}) else -1)\n", session
    )
    size = int(out.split("SIZE", 1)[1].split()[0]) if "SIZE" in out else -1
    if size < 0:
        print(f"{remote} がない", flush=True)
        return
    if size <= UPLOAD_PART_BYTES:
        colab("download", "-s", session, remote, str(local))
        return
    remote_shell(f"gzip -c {q} | split -b {UPLOAD_PART_BYTES} -d -a 4 - {q}.gz.part", session)
    listing = remote_shell(f"ls {q}.gz.part*", session)
    parts = sorted(line.strip() for line in listing.splitlines() if ".gz.part" in line)
    with tempfile.TemporaryDirectory() as td:
        blob = Path(td) / "blob.gz"
        with blob.open("wb") as dst:
            for i, part in enumerate(parts):
                piece = Path(td) / f"p{i}"
                colab("download", "-s", session, part, str(piece))
                dst.write(piece.read_bytes())
        with gzip.open(blob, "rb") as src, local.open("wb") as dst:
            shutil.copyfileobj(src, dst)
    remote_shell(f"rm -f {q}.gz.part*", session)
    print(f"{local.name} を {len(parts)} 個に分けて持ち帰った", flush=True)


def script(args):
    """確保 → セットアップ → VM で scripts/ のスクリプトを 1 本走らせる → 出力を持ち帰る → 必ず停止。評価以外の確認（LoRA の配線など）に使う。"""
    STATUS_PATH.unlink(missing_ok=True)
    write_status(started_at=time.time(), phase="up", evalset=args.evalset, exps={}, balance_start=cu_balance())
    try:
        up(args)
        write_status(phase="token", progress="Kaggle のトークンを待っている")
        setup(args)
        for rel in args.upload:
            upload_large(PROJECT_ROOT / rel, f"{REMOTE_REPO}/{rel}", args.session)
        write_status(phase="script", progress=args.script)
        start_background(
            f"cd {REMOTE_REPO} && uv run --no-sync python {shlex.quote(args.script)} {args.args}",
            "/content/script.log",
            args.session,
        )
        code = wait_log("/content/script.log", args.session, timeout_minutes=args.timeout_minutes)
        for rel in args.fetch:
            download_large(f"{REMOTE_REPO}/{rel}", PROJECT_ROOT / rel, args.session)
        print(f"終了コード {code}", flush=True)
    finally:
        down(args)
        write_status(phase="stopped", progress="G4 を止めた", balance_end=cu_balance())


# G4 は確保しているだけで約 9 CU/時を消費する（Colab の usage の実測）。残高があと何時間もつかの見積もりに使う
G4_CU_PER_HOUR = 9
# 進捗の記録がこれより長く更新されていなければ、接続が切れたか止まった疑いがある
STALE_MINUTES = 10
PROGRESS_RE = re.compile(r"評価中 (\d+)/(\d+)、経過 (\d+) 分(?:、残り約 (\d+) 分)?")


def _progress(st):
    """(done, total, 経過秒, 残り秒)。構造化した値がない古い記録は、進捗の文から読む。"""
    if "done" in st:
        return st["done"], st["total"], st["eval_elapsed"], st.get("eta")
    m = PROGRESS_RE.search(st.get("progress", ""))
    if not m:
        return None
    done, total, elapsed, eta = m.groups()
    return int(done), int(total), int(elapsed) * 60, int(eta) * 60 if eta else None


def _pad(text, width, right=False):
    """全角を 2 桁と数えて揃える。端末では和文が 2 桁を占め、str の幅指定では列がずれるため。"""
    w = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)
    fill = " " * max(0, width - w)
    return fill + text if right else text + fill


def _past_wall_seconds(evalset):
    """同じ評価セットを並列 3 で回した過去の run の所要時間の中央値。なければ None。

    進捗の速さから残りを割り出すと、重いタスクが前の方にあるときに毎回遅めに外れる。
    評価セットが同じなら全体の所要時間は run ごとにほぼ揃うため（dev30 で 37〜45 分）、過去の実績から引く。
    """
    walls = sorted(
        r["wall_time_sec"]
        for path in EXPERIMENTS_DIR.glob(f"*/{RESULTS_FILE}")
        for r in json.loads(path.read_text())["runs"]
        if r["status"] == "done"
        and r.get("wall_time_sec")
        and f"{r['evalset']['id']}_v{r['evalset']['version']}" == evalset
        and r["env"]["concurrency"] == 3
    )
    return walls[len(walls) // 2] if walls else None


# Mac の Docker での採点し直しは 1 run あたり約 3 分（cv19、2026-10-09〜11 の実測）
REGRADE_MINUTES_PER_RUN = 3


def _rounds(st):
    """(何回目, 全部で何回)。run を複数回続けて回すときだけ意味がある。

    round を書く前の版で始めた run は、実行中のコマンドの --exp の数と、results.json に増えた run の数から割り出す。
    """
    if "rounds" in st:
        return st["round"], st["rounds"]
    ps = subprocess.run(["ps", "-ax", "-o", "command="], capture_output=True, text=True, check=False).stdout
    line = next((x for x in ps.splitlines() if f"--session {st['session']} run" in x), "")
    m = re.search(r"--exp ((?:\S+ )+?)--", line)
    if not m:
        return None
    exps = m.group(1).split()
    if len(exps) < 2:
        return None
    path = EXPERIMENTS_DIR / exps[0] / RESULTS_FILE
    started = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(st["started_at"]))
    finished = sum(
        1
        for r in (json.loads(path.read_text())["runs"] if path.exists() else [])
        if r["started_at"][:19] >= started and r["status"] in ("done", "failed")
    )
    return min(finished + 1, len(exps)), len(exps)


def _overall(st, prog, now):
    """続けて回す run 全体の (済んだタスク, 全タスク, 経過秒, 残り秒)。残りには Mac での採点し直しを含める。"""
    rounds = _rounds(st)
    if not rounds or not prog:
        return None
    k, n = rounds
    done, total, elapsed, eta = prog
    per_round = _past_wall_seconds(st["evalset"]) or (elapsed / done * total if done else None)
    if per_round is None:
        return None
    left_now = max(per_round - elapsed, 0) if eta is None or _past_wall_seconds(st["evalset"]) else eta
    left = left_now + (n - k) * per_round + n * REGRADE_MINUTES_PER_RUN * 60
    return (k - 1) * total + done, n * total, now - st["started_at"], left, k, n


def _needs_regrade(exp):
    path = EXPERIMENTS_DIR / exp / RECORDS_DIR
    files = sorted(path.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
    if not files:
        return False
    rows = [json.loads(line) for line in files[-1].read_text().splitlines() if line.strip()]
    return any(r.get("regrade_resolved") is None for r in rows)


# Docker の採点が終わってから、結果を表に残しておく時間
REGRADE_SHOW_MINUTES = 30
BAR_WIDTH = 12


def _bar(done, total):
    if not total:
        return " " * BAR_WIDTH
    filled = round(BAR_WIDTH * done / total)
    return "█" * filled + "░" * (BAR_WIDTH - filled)


def _regrades(now):
    """scripts/regrade.py が書く進み具合のうち、採点中か、終わって間もないもの。"""
    out = []
    for path in sorted(STATUS_DIR.glob("regrade-*.json")):
        st = json.loads(path.read_text())
        ended = st.get("finished_at")
        if ended is not None and now - ended > REGRADE_SHOW_MINUTES * 60:
            continue
        # 途中で止まった採点（例外や中断）は、更新が止まってから同じ時間で表から外す
        if ended is None and now - st["updated_at"] > REGRADE_SHOW_MINUTES * 60:
            continue
        out.append(st)
    return out


def status_cmd(args):
    paths = sorted(STATUS_DIR.glob("status*.json"))
    if not paths:
        sys.exit("run の記録がない")
    now = time.time()
    active, stopped = [], []
    for path in paths:
        st = json.loads(path.read_text())
        st["session"] = path.stem.removeprefix("status-") if path.stem != "status" else SESSION
        (stopped if st["phase"] == "stopped" else active).append(st)

    balance = cu_balance()
    head = f"評価中 {len(active)} 台"
    if balance is not None:
        rate = len(active) * G4_CU_PER_HOUR
        head += f" ・ CU 残高 {balance:.1f}"
        if rate:
            head += f"（{len(active)} 台で約 {rate} CU/時 → 約 {balance / rate:.1f} 時間）"
    print(head)

    regrades = _regrades(now)
    cols = [
        ("実験", 10, False),
        ("状態", 18, False),
        ("", BAR_WIDTH + 2, False),
        ("進捗", 7, True),
        ("経過", 8, True),
        ("残り", 10, True),
    ]
    if active or regrades:
        print("\n" + "".join(_pad(t, w, r) for t, w, r in cols))
        for st in sorted(active, key=lambda x: x["started_at"]):
            # script（LoRA の確認など）は実験を持たないので、セッション名を出す
            exp = st.get("current") or next(iter(st["exps"]), None) or st.get("session", "script")
            prog = _progress(st) if st["phase"] == "eval" else None
            state = {
                "up": "確保中",
                "token": "トークン待ち",
                "setup": "セットアップ",
                "eval": "評価中",
                "script": "スクリプト",
            }.get(st["phase"], st["phase"])
            rounds = _rounds(st) if st["phase"] == "eval" else None
            if rounds:
                state += f" {rounds[0]}/{rounds[1]}回目"
            done = f"{prog[0]}/{prog[1]}" if prog else "-"
            elapsed = minutes(prog[2]) if prog else minutes(now - st["started_at"])
            past = _past_wall_seconds(st["evalset"]) if prog else None
            if past is not None:
                left = past - prog[2]
                eta = f"約{minutes(left)}" if left > 0 else f"超過{minutes(-left)}"
            else:
                eta = f"約{minutes(prog[3])}" if prog and prog[3] is not None else "-"
            bar = _bar(prog[0], prog[1]) if prog else _bar(0, 0)
            row = [exp, state, bar, done, elapsed, eta]
            print("".join(_pad(v, w, r) for v, (_, w, r) in zip(row, cols, strict=True)))
            overall = _overall(st, prog, now)
            if overall:
                d, t, spent, left, k, n = overall
                end = time.strftime("%H:%M", time.localtime(now + left))
                print(
                    f"  全体 {_bar(d, t)} {k}/{n} 回目、{d}/{t} タスク、経過 {minutes(spent)}、"
                    f"残り約 {minutes(left)}（採点し直しを含む）、終わる見込み {end}"
                )
            stale = (now - st["updated_at"]) / 60
            if stale > STALE_MINUTES:
                print(f"  ⚠ {st['session']} の記録が {stale:.0f} 分更新されていない。colab sessions で確かめる")

    for st in sorted(regrades, key=lambda x: x["started_at"]):
        done, total = st["done"], st["total"]
        if st.get("finished_at") is not None:
            state, elapsed, eta = f"Docker 完了 {st['result']}", minutes(st["finished_at"] - st["started_at"]), "-"
            done = total
        else:
            spent = now - st["started_at"]
            state, elapsed = "Docker 採点", minutes(spent)
            eta = f"約{minutes(spent / done * (total - done))}" if done else "-"
        row = [st["exp"], state, _bar(done, total), f"{done}/{total}", elapsed, eta]
        print("".join(_pad(v, w, r) for v, (_, w, r) in zip(row, cols, strict=True)))

    if stopped:
        exps = [e for st in stopped for e in st["exps"]]
        grading = {st["exp"] for st in regrades if st.get("finished_at") is None}
        pending = [e for e in exps if _needs_regrade(e) and e not in grading]
        line = f"\n停止済み {len(stopped)} 台"
        print(line + (f"（要 regrade: {' '.join(pending)}）" if pending else ""))
        failed = [f"{e}: {v}" for st in stopped for e, v in st["exps"].items() if not v.startswith("完了")]
        for f in failed:
            print(f"  ⚠ {f}")
        if args.all:
            for st in sorted(stopped, key=lambda x: x["started_at"]):
                used = st.get("balance_start", 0) - st["balance_end"] if st.get("balance_end") is not None else None
                for exp, v in st["exps"].items():
                    cu = f"CU {used:.1f}" if used is not None else ""
                    # 状態の文は評価の直後に書いたもので、regrade の有無は今の records で判断する
                    v = v.replace("（要 regrade）", "")
                    print(f"  {_pad(exp, 10)}{v}{'（要 regrade）' if _needs_regrade(exp) else ''}  {cu}")


def main():
    parser = argparse.ArgumentParser(description="Colab CLI で GPU ランタイムを動かして評価する")
    parser.add_argument("--session", default=SESSION)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("up")
    p.add_argument("--gpu", choices=GPU_PREFERENCE, help="既定は G4、H100、A100 の順に試す")
    sub.add_parser("push")
    p = sub.add_parser("setup")
    p.add_argument("--evalset", required=True)
    p.add_argument(
        "--extra-test-deps",
        action="store_true",
        help="fastapi のテスト用の依存を VM に足す（学習用の記録を集めるときだけ）",
    )
    p = sub.add_parser("eval")
    p.add_argument("--exp", required=True)
    p.add_argument("--evalset", required=True)
    p.add_argument("--time-scale", type=float, default=1.0)
    p.add_argument("--kv-cache-dtype")
    p.add_argument("--timeout-minutes", type=int, default=240)
    p.add_argument("--concurrency", type=int, default=1)
    p.add_argument("--tasks-file", help="問題文を差し替えた tasks.jsonl（リポジトリの根からのパス）。診断の評価だけで使う")
    sub.add_parser("down")
    p = sub.add_parser("run", help="up、setup、eval を続けて行い、最後に必ず down する")
    p.add_argument("--gpu", choices=GPU_PREFERENCE)
    p.add_argument("--exp", required=True, nargs="+", help="複数渡すとセットアップ 1 回で続けて評価する")
    p.add_argument(
        "--extra-test-deps",
        action="store_true",
        help="fastapi のテスト用の依存を VM に足す（学習用の記録を集めるときだけ）",
    )
    p.add_argument("--concurrency", type=int, default=1)
    p.add_argument("--evalset", required=True)
    p.add_argument("--time-scale", type=float, default=1.0)
    p.add_argument("--kv-cache-dtype")
    p.add_argument("--timeout-minutes", type=int, default=240)
    p.add_argument("--tasks-file", help="問題文を差し替えた tasks.jsonl（リポジトリの根からのパス）。診断の評価だけで使う")
    p = sub.add_parser("script", help="up、setup、スクリプト 1 本、出力の回収を行い、最後に必ず down する")
    p.add_argument("--gpu", choices=GPU_PREFERENCE)
    p.add_argument("--script", required=True, help="リポジトリの根からのパス。例: scripts/lora_probe.py")
    p.add_argument("--fetch", nargs="*", default=[], help="持ち帰るファイル（リポジトリの根からのパス）")
    p.add_argument(
        "--upload",
        nargs="*",
        default=[],
        help="VM に送るファイル（リポジトリの根からのパス。gitignore の学習データなど）",
    )
    p.add_argument("--args", default="", help="スクリプトに渡す引数（1 つの文字列）")
    p.add_argument("--evalset", default="smoke3_v1", help="セットアップで揃える競技データ")
    p.add_argument("--timeout-minutes", type=int, default=60)
    p = sub.add_parser("status")
    p.add_argument("--all", action="store_true", help="停止済みの実験ごとの結果と CU も出す")
    args = parser.parse_args()
    global STATUS_PATH
    STATUS_PATH = STATUS_DIR / f"status-{args.session}.json"
    {
        "up": up,
        "push": push,
        "setup": setup,
        "eval": evaluate,
        "down": down,
        "run": run,
        "script": script,
        "status": status_cmd,
    }[args.command](args)


if __name__ == "__main__":
    main()
