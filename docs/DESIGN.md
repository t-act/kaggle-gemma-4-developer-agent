# 実験環境の設計

Gemma 4 Developer Agent（Kaggle、main track）の実験リポジトリの設計。t-act/kaggle-spaceship-titanic の実験管理を、LLM エージェントの評価に合わせて作り直した。

## 前提

- 提出物は `submission.zip`。中身は ADK の宣言的な設定（agent.yaml、プロンプト、skill、任意の LoRA）で、Python のエントリポイントは持てない。
- 採点は 4×L4 の vLLM 0.19.1（`max_model_len` 32768）で、約 120 タスク（非公開リポジトリ由来、public 58・private 約 60）を逐次に処理する。全体で 12 時間を超えると提出全体がエラーになる。
- 提出は Kaggle ノートブックの出力として出す（code competition）。1 日 1 回。
- 公開された 129 タスク（fastapi、rich、requests、httpx）は手元の評価用。LB のタスクとはリポジトリが違う。
- 評価ハーネス `swegemma`（`adk-submission`、`adk-eval-core` を含む）は PyPI になく、Kaggle データセット `metric/gemma-4-developer-agent-wheelhouse` にある。pure Python なので Mac にも入る。

## 役割の分担（計算資源）

| 場所 | 担当 |
|---|---|
| Mac（Apple M5、24GB） | コード、実験記録、ダッシュボード。Docker（linux/amd64）による採点（gold・empty の対照、Colab のパッチの再採点）。提出用 zip の作成と検証、提出。Colab CLI の操作 |
| Colab（G4 = RTX PRO 6000 96GB が主） | vLLM 0.19.1 でモデルを動かし、エージェントにパッチを作らせる（Phase 1）。サンドボックスは `subprocess` |
| Kaggle ノートブック（4×L4） | 提出候補の 1 タスクあたりの時間と、12 時間に収まるかの較正 |

Mac で 31B は動かない（ユニファイドメモリの作業セットの上限が約 19GB）。Colab では Docker が動かないため、Colab の採点は `subprocess` で行い、採用の判断には Mac の Docker で採点し直した値（regrade）を使う。

### Colab の動かし方

公式の Colab CLI（`uv tool install google-colab-cli`）で、Mac から GPU ランタイムを確保して評価する（`scripts/colab.py`）。

1. `make colab-up`: G4、H100、A100 の順に確保を試し、リポジトリを git bundle で送る。VM に GitHub のトークンは置かない
2. 人が Kaggle のトークンを送る: `colab upload -s g4da ~/.kaggle/access_token /root/.kaggle/access_token`
3. `make colab-setup SET=<評価セット>`: `scripts/setup_gpu.sh`（依存の導入）、評価セット分の競技データ、モデル（Kaggle の v2）を取得する。VM の上で切り離して走らせ、ログを見て待つ
4. `make colab-eval EXP=<実験> SET=<評価セット>`: 評価し、`results.json` と `records/` を手元に持ち帰る
5. `make colab-down`: ランタイムを止める（G4 は約 9 CU/時）

実測（2026-10-02、G4）: セットアップ 10〜15 分（2 回目以降は数分）、vLLM の起動 90〜130 秒、生成 約 50 tok/s。採点機（4×L4）の生成速度の推定は 25〜35 tok/s なので、時間の比べ方は `time_scale` で補正する。

### GPU 環境の依存

`scripts/setup_gpu.sh` は wheelhouse の 41 個の wheel と torch 2.10.0+cu128 を Python 3.12 の `.venv` に入れる。

- wheelhouse は依存の宣言が互いに矛盾している（google-adk 1.36.1 は starlette<1、prometheus-fastapi-instrumentator 8.1.0 は starlette>=1、xgrammar 0.2.5 は transformers<5）。公式ノートは Kaggle のイメージに `--no-deps` で重ねて矛盾を無視している。Colab には土台がないので依存を解決し、矛盾は override で採点側の版に寄せる。計測用の 3 つ（OpenTelemetry の exporter、prometheus 連携）は推論に関わらないので、両立する版を PyPI から選ばせる
- `.venv` の Python は uv が配るものを使う。Colab の python3.12 は ensurepip を持たず、swegemma の subprocess サンドボックスが `venv.create` で落ちる
- GPU 環境では `uv run --no-sync` で呼ぶ。`uv run` が lock に合わせ直すと vLLM が消えるため

## ディレクトリ

```
src/
  paths.py        パスと決まったファイル名
  stack.py        採点側のソフトウェアの版と設定（HARNESS_VERSION、vLLM、コンパクション）。実験側では変えない
  tasks.py        tasks.jsonl の読み込み、評価セットに要る競技データのパス
  evalsets.py     評価セット（参照元の CV 分割に当たる）の読み書きと検査
  results.py      results.json と records/<run_id>.jsonl のスキーマ、整合検査
  experiment.py   評価の 1 回（run）の記録。EvalRun を with 文で使う
  bundle.py       agent/ の検査、compile、決定的な zip、sha256、describe_agent
  metric.py       resolved rate、Wilson 区間、親実験とのタスク対応つき比較
  runner.py       GPU 環境で vLLM を起動し、swegemma の Evaluator で評価セットを回す
  grading.py      swegemma の verify_task を直接呼び、パッチを採点する（gold・empty・regrade）
scripts/          各処理の CLI（Makefile から呼ぶ）
experiments/<exp_id>/
  config.yaml     origin、parent、hypothesis、changes、tags
  agent/          提出物そのもの（agent.yaml、eval_config.yaml、prompts/ など）。run の後は変えない
  results.json    実験の説明と run の集計
  records/        run ごとのタスク別の結果とパッチ（<run_id>.jsonl）
  runs/           swegemma の生の出力（gitignore。Colab では Drive にも写す）
evalsets/
  <id>_v<n>.json  固定の評価セット
  controls/       gold・empty の対照の結果（バックエンドと HARNESS_VERSION ごと）
notebooks/        Colab の入口
kaggle/           提出用ノートと較正用ノートのひな形
data/ vendor/ models/   競技データ、公式 wheel、モデル（gitignore）
```

## 実験と run

- 1 実験は `agent/` の 1 つの版。`agent/` を変えるときは `make new FROM=<親> ORIGIN=human|claude` で新しい番号に複製する。
- 同じ実験を何度でも評価できる。評価の 1 回を run と呼び、`run_id` は `<評価セット名>-<platform>-r<k>`（例 `dev30_v1-colab-r1`）。
- run を始めるとき、`agent/` の sha256（`bundle_sha256`）を記録する。run がある実験の `agent/` が書き換えられていたら、`EvalRun` と `make validate` がエラーにする。
- 比較してよいのは `run_scheme`（評価セットの id・version・sha256、サンドボックスの種類、HARNESS_VERSION）が同じ run どうしだけ。

### bundle_sha256 の定義

`agent/` 以下の通常ファイル（`.DS_Store`、`__pycache__/`、`*.pyc` を除く）を相対パスの昇順に並べ、各行 `<相対パス>\0<ファイルの sha256>\n` を連結した文字列の sha256。zip のバイト列ではなく中身で識別する。zip の作り方を変えても実験の同一性が変わらないようにするため。

### describe_agent(agent_dir) の戻り値

`src/results.py` の `AGENT_SCHEMA` に従う dict。

- `bundle_sha256`: 上の定義
- `eval_config`: `eval_config.yaml` の `evaluation` の 4 キー。どれか欠けていたら例外にする（採点側の既定値が資料ごとに違い、当てにできないため）
- `sampling`: ルート agent の `generate_content_config`（`!include` を展開したもの）。なければ `{}`
- `models`: 全 agent の `model` の集合（昇順）
- `adapters`: `agent/adapters/<name>/` ごとの `{name, r, target_modules, bytes, sha256}`
- `n_agents`: ルートと、`sub_agents` と `agent_tool` で参照される agent の総数
- `files`: bundle に入るファイルの相対パス（昇順）

## 評価セット

1. Mac の Docker で、129 タスクそれぞれの gold パッチと空パッチを採点する（`make controls BACKEND=docker PROFILE=overlay`）。
2. 「gold で解決し、空で解決しない」タスクを sound とする。
3. sound なタスクを repo ごとの比率で層別し、seed を固定して `dev30`（毎回の比較用、約 30 タスク）と `holdout`（採用判断と提出前だけ）に分ける（`make evalset`）。
4. 評価セットのファイルは `version` を上げない限り書き換えない。wheelhouse が更新されたら controls から作り直す。

### 採点の画像（profile）

| profile | 中身 | 用途 |
|---|---|---|
| `public` | 競技データの `docker/Dockerfile.public` と公開 wheel のまま | 採点側の公開環境の再現 |
| `overlay` | `public` に、公開 wheel に欠けていたテスト依存（`evalsets/overlay_wheels.txt`）を pip で足したもの | 評価セットの対照と再採点 |

公式画像のままでは、129 タスクのうち sound なのは 39（rich 38、fastapi 1）だった。fastapi は typing_inspection などの欠け、requests は pytest-httpbin の欠けで gold も落ちる。

- 依存は wheels ディレクトリではなく画像に入れる。swegemma は展開済み wheel の tar を一時ディレクトリに名前だけでキャッシュし、`pytest_httpbin` は展開の対象から外しているため
- inline-snapshot は入れない。pytest のプラグインとして起動時に rich を読み込み、rich のタスクで修正前のワークスペースではなく公開版の rich がテストされる（空パッチでも通る）
- fastapi は overlay でもほとんど採点できない。公開 wheel に starlette が 55 版あり、ハーネスは最新（1.6.0）を選ぶため、古いコミットの fastapi が `Router.__init__()` で落ちる

`smoke3_v1` は配線の確認用で、対照を取っていない。スコアの比較には使わない。

## results.json と records

スキーマは `src/results.py`。要点:

- results.json: `exp_id`、`origin`、`parent`、`created_at`、`hypothesis`、`changes`、`tags`、`agent`（describe_agent）、`runs`、`lb`、`conclusion`
- run: `run_id`、`status`、`started_at`、`finished_at`、`wall_time_sec`、`git_hash`、`bundle_sha256`、`evalset`、`env`、`stack`、`score`、`usage`、`regrade`、`error`
- `env.time_scale`: 手元 GPU と採点機の速度差の補正。`env.effective_eval_config.max_time_minutes` = `agent.eval_config.max_time_minutes` × `time_scale`。手元が採点機より速いと同じ時間でより多く作業でき、スコアが楽観側にずれるため
- records/<run_id>.jsonl: タスクごとに `instance_id`、`repo`、`resolved`、`patch`、`patch_bytes`、`test_exit_code`、`tool_calls`、`llm_calls`、`total_tokens`、`duration_seconds`、`error`、`failure_tag`、`regrade_resolved`

## 提出

`make submit EXP=<id>` は、人間の指示があるときだけ実行する。

1. `make bundle EXP=<id>` で `agent/` を検査し、`compile_submission` を通し、決定的な zip を作る。
2. zip を base64 で埋め込んだ CPU 用の private ノートブックを `kaggle kernels push` で上げる。ノートは `/kaggle/working/submission.zip` を書き出すだけ。
3. 完了を待ち、`kaggle competitions submit -c gemma-4-developer-agent -k <ノート> -v <版> -f submission.zip -m "<exp_id> <sha8>"` で提出する。
4. 採点後に `make sync-lb` で LB を results.json の `lb` に写す。説明文の先頭の実験 ID で突き合わせる。

LoRA を同梱して zip が大きくなったら、ノートへの埋め込みではなく private データセット経由に切り替える（未実装）。
