"""Mac から Colab CLI（google-colab-cli）で GPU ランタイムを動かし、評価して結果を持ち帰る。

  up     GPU ランタイムを確保し、リポジトリ（git bundle）を送る
  setup  依存の導入、評価セットの競技データ、モデルの取得（VM 上でバックグラウンド実行し、終わるまで待つ）
  eval   評価を回し、results.json と records/ を手元に持ち帰る
  down   ランタイムを止める（つないでいるだけで CU を消費するため）

Kaggle のトークンは、setup がトークンを待っている間に人が
`colab upload -s <session> ~/.kaggle/access_token /root/.kaggle/access_token` で送る。
認証情報を外部に送る操作なので、このスクリプトでは行わない。
"""

import argparse
import json
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from src.paths import EXPERIMENTS_DIR, PROJECT_ROOT, RECORDS_DIR, RESULTS_FILE

SESSION = "g4da"
REMOTE_REPO = "/content/g4da"
REMOTE_BUNDLE = "/content/repo.bundle"
TOKEN_PATH = "/root/.kaggle/access_token"
# 32k の文脈を bf16 の KV キャッシュで収めるには 80GB 級が要る。H100 は Pay As You Go では使えなかった
GPU_PREFERENCE = ["G4", "H100", "A100"]
POLL_SECONDS = 30


# colab コマンド 1 回の制限時間と再試行の回数。WebSocket が切れたまま戻らず、評価の後の回収で止まったことがあるため
CALL_TIMEOUT_SECONDS = 600
CALL_RETRIES = 3


def _call(cmd, input=None, check=True, capture=True):
    for attempt in range(1, CALL_RETRIES + 1):
        try:
            return subprocess.run(
                cmd, input=input, check=check, capture_output=capture, text=True, timeout=CALL_TIMEOUT_SECONDS
            )
        except subprocess.TimeoutExpired:
            print(f"{' '.join(cmd[:3])} が {CALL_TIMEOUT_SECONDS} 秒で返らない（{attempt}/{CALL_RETRIES}）", flush=True)
    raise TimeoutError(f"{' '.join(cmd[:3])} が {CALL_RETRIES} 回とも返らない")


def colab(*args, check=True, capture=True):
    return _call(["colab", *args], check=check, capture=capture)


def remote_python(code, session):
    """VM の Jupyter カーネルで Python を実行し、標準出力を返す。"""
    out = _call(["colab", "exec", "-s", session], input=code).stdout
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


def wait_log(log, session, timeout_minutes):
    started = time.monotonic()
    tail = f"import re\nt = open({log!r}, errors='replace').read().replace('\\r', '\\n')\nm = re.search(r'^DONE (\\d+)$', t, re.M)\nprint('STATUS', m.group(1) if m else 'RUNNING')\nprint('\\n'.join(t.splitlines()[-8:]))\n"
    while True:
        out = remote_python(tail, session)
        status = out.split("STATUS ", 1)[1].split()[0] if "STATUS " in out else "RUNNING"
        if status != "RUNNING":
            print(out)
            return int(status)
        if time.monotonic() - started > timeout_minutes * 60:
            print(out)
            raise TimeoutError(f"{timeout_minutes} 分たっても {log} が終わらない")
        time.sleep(POLL_SECONDS)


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
    while "TOKEN 0" in remote_python(check, session):
        if time.monotonic() - started > timeout_minutes * 60:
            sys.exit(f"{timeout_minutes} 分待ってもトークンが届かない。make colab-down で止める")
        time.sleep(POLL_SECONDS)
    print("トークンが届いた", flush=True)


def setup(args):
    wait_token(args.session)
    cmd = (
        f"cd {REMOTE_REPO} && bash scripts/setup_gpu.sh"
        f" && uv run --no-sync python scripts/fetch_data.py --evalset {shlex.quote(args.evalset)}"
        " && (test -s models/MODEL_PATH || uv run --no-sync python scripts/fetch_model.py)"
    )
    start_background(cmd, "/content/setup.log", args.session)
    if wait_log("/content/setup.log", args.session, timeout_minutes=60) != 0:
        sys.exit("セットアップが失敗した")


def fetch(exp, session):
    """VM の results.json と records/ を手元の実験ディレクトリに写す。"""
    remote_tgz = f"/content/{exp}_records.tgz"
    remote_shell(
        f"cd {REMOTE_REPO} && tar czf {remote_tgz} experiments/{exp}/{RESULTS_FILE} experiments/{exp}/{RECORDS_DIR}",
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
    start_background(
        f"cd {REMOTE_REPO} && uv run --no-sync python scripts/eval.py {flags}", "/content/eval.log", args.session
    )
    code = wait_log("/content/eval.log", args.session, timeout_minutes=args.timeout_minutes)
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
    try:
        up(args)
        setup(args)
        for exp in exps:
            args.exp = exp
            try:
                evaluate(args)
            # 1 つの実験の失敗で残りの実験と停止を止めないよう、記録して次へ進む
            except (SystemExit, Exception) as e:  # noqa: BLE001
                print(f"{exp} の評価が失敗した: {e}", flush=True)
    finally:
        down(args)


def main():
    parser = argparse.ArgumentParser(description="Colab CLI で GPU ランタイムを動かして評価する")
    parser.add_argument("--session", default=SESSION)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("up")
    p.add_argument("--gpu", choices=GPU_PREFERENCE, help="既定は G4、H100、A100 の順に試す")
    sub.add_parser("push")
    p = sub.add_parser("setup")
    p.add_argument("--evalset", required=True)
    p = sub.add_parser("eval")
    p.add_argument("--exp", required=True)
    p.add_argument("--evalset", required=True)
    p.add_argument("--time-scale", type=float, default=1.0)
    p.add_argument("--kv-cache-dtype")
    p.add_argument("--timeout-minutes", type=int, default=240)
    p.add_argument("--concurrency", type=int, default=1)
    sub.add_parser("down")
    p = sub.add_parser("run", help="up、setup、eval を続けて行い、最後に必ず down する")
    p.add_argument("--gpu", choices=GPU_PREFERENCE)
    p.add_argument("--exp", required=True, nargs="+", help="複数渡すとセットアップ 1 回で続けて評価する")
    p.add_argument("--concurrency", type=int, default=1)
    p.add_argument("--evalset", required=True)
    p.add_argument("--time-scale", type=float, default=1.0)
    p.add_argument("--kv-cache-dtype")
    p.add_argument("--timeout-minutes", type=int, default=240)
    args = parser.parse_args()
    {"up": up, "push": push, "setup": setup, "eval": evaluate, "down": down, "run": run}[args.command](args)


if __name__ == "__main__":
    main()
