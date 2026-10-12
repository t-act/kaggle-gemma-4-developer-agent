# kaggle-gemma-4-developer-agent

Kaggle「Google - The Gemma 4 Developer Agent Competition」（main track）の実験リポジトリ。Gemma 4 31B（`gemma-4-31b-it-qat-w4a16-ct`）を使う SWE エージェントを ADK の宣言的な設定で作り、Python リポジトリの issue を直させる。設計の全体は `docs/DESIGN.md`、競技の事実は `NOTES.md` の「競技の事実」にある。

## 役割分担

- 人間: 仮説の立案、実験方針の決定、採否の判断、提出の指示
- Claude Code: 実装、評価の実行、結果の記録、ダッシュボードの更新

仮説や方針を独断で変えない。改善案は NOTES.md の「提案」に書き、人間の判断を待つ。

## 計算資源

- Mac（Apple M5、24GB）: コード、記録、Docker（linux/amd64）での採点、提出用 zip の作成。31B は動かない
- Colab（G4 = RTX PRO 6000 96GB が主。Pay As You Go では H100 は使えない）: vLLM でパッチを作る評価。Mac から Colab CLI で動かす。通常は `make colab-run EXP=<id> SET=<評価セット>`（確保 → セットアップ → 評価 → 回収 → 必ず停止を、切り離して 1 回で行う）。途中でトークン送付を求められたら Claude Code が送る。ブラウザ用の入口は `notebooks/colab_eval.ipynb`
- Kaggle ノートブック（4×L4）: 提出前の時間の較正

Colab の G4 は確保しているだけで約 9 CU/時を消費する。評価が終わったら必ず `make colab-down` で止める。残高は `colab usage` で確かめる。

## 実験のルール

1. 1 実験 = `experiments/<exp_id>/agent/` の 1 つの版。変更するときは `make new FROM=<親> ORIGIN=<起案者>` で新しい番号に複製する。run がある実験の `agent/` を書き換えると `make validate` と `EvalRun` が止める
2. 人間の起案は `exp001` 形式、Claude Code の起案は `expA001` 形式。人間が指示した内容をそのまま実装する場合は human、Claude Code が自分で考えた施策は claude
3. 1 実験で変えるのは 1 点だけにする。プロンプト、予算、サンプリング、agent の構成、skill、adapter を同時に変えると、どれが効いたか分からなくなるため
4. 評価は `evalsets/` の固定の評価セットだけを使い、実験ごとに変えない。Colab の評価は並列 3（`make colab-run` の既定）で回す。比較してよいのは `run_scheme`（評価セット、サンドボックスの種類、HARNESS_VERSION、並列数）が同じ run どうしだけ。`smoke3_v1` は配線の確認用で比較に使わない
5. 採否は Mac の Docker で採点し直した値（`make regrade`）と、親実験とのタスク対応つきの比較で判断する。Colab の subprocess 採点はテスト依存を入れず、Colab の venv のパッケージでテストを走らせるため、単独では使わない。再採点の画像は評価セットを作った対照の画像（overlay）に自動で合わせる
6. 公開タスクは fastapi・rich・requests・httpx だが、LB のタスクは非公開リポジトリ由来。特定のリポジトリやタスクに合わせ込む施策（ファイル名やタスク固有の知識をプロンプトに書くなど）はしない
7. `src/stack.py`（採点側の版と設定）は実験の中で変えない。wheelhouse が更新されたら人間の判断で HARNESS_VERSION を上げ、評価セットを作り直す
8. 実行後、`results.json` の `conclusion` に所見を書き、NOTES.md に仮説、結果の解釈、次の一手を追記する。書いたら直後に、サブエージェント `result-reviewer`（Opus）に実験 id を渡して点検させ、指摘とそれへの対応を人間に報告する。採否は人間が追記する
9. 実行前にコミットする。未コミットの変更があると `git_hash` に `-dirty` が付く
10. `lb` は `make sync-lb` で提出履歴から書き写す。手では書き換えない
11. 作業が一段落したら、確認を取らずに論理的な単位ごとにコミットしてよい（人間が 2026-10-03 に許可）。push は人間の指示があるときだけ行う
12. 作業を始めるときに `HANDOFF.md` を読む。決定・人間の判断待ち・次の一手が変わったら、自分のセッションの見出しを書き直してコミットする。会話の要約や別のセッションに移ると、会話の中の決定と待ちが消えるため
13. 実験の中身は、いちばん単純な形で作る。調整が要るときも、まず既存の値（上限、件数、予算など）を変えることを考え、並べ替えや条件分岐などの新しい仕組みを足さない。仕組みを足すと、効いたのが施策そのものか足した仕組みかを比べられなくなるため（2026-10-12、人間の指示。exp037 で、件数の上限を上げれば済むところに、交互に並べる処理を足した）。単純な形で足りない理由があるときは、作る前に人間に示して判断を待つ

## 規約上の注意

- 競技データ（tasks.jsonl、snapshots、wheels、HARNESS_README.md、公式 wheel）は commit しない。規約が、同意していない人への再配布を禁じているため。`data/`、`vendor/`、`models/` は gitignore 済み
- 認証情報を Claude Code から外部へ送らない。例外は Kaggle のトークン（`~/.kaggle/access_token`）を、自分で確保した Colab の VM の `/root/.kaggle/access_token` へ `colab upload` で送ることだけで、人間が 2026-10-03 に許可した。それ以外の認証情報や送り先は、人がコマンドを実行する
- このリポジトリは private のまま保つ。チーム外への非公開のコード共有は禁止で、公開するなら Kaggle のフォーラムかノートに限られる
- 提出は 1 日 1 回で外部に記録が残るため、人間の指示があるときだけ行う

## コマンド

- `make setup`: Mac の開発環境（公式 wheel のうちハーネスの 3 つを取得して `uv sync`）
- `make data`: 競技データ全体（約 22GB）を取得して展開する
- `make image` / `make overlay`: 採点用のサンドボックス画像（公式、linux/amd64）と、欠けたテスト依存を足した overlay 画像を作る
- `make new FROM=exp001 ORIGIN=claude`: 実験を複製する
- `make bundle EXP=exp001`: `agent/` を検査し、compile を通し、`submission.zip` を作る
- `make colab-run EXP=exp001 SET=dev30_v1`: Colab CLI で GPU を確保し、評価して結果を持ち帰り、必ず止める（ログは data/colab/）。個別の手順は `make colab-up` / `colab-setup` / `colab-eval` / `colab-down`
- `make eval EXP=exp001 SET=dev30_v1`: GPU 環境の中で評価する（Colab の VM 上では `RUN="uv run --no-sync"`。colab-eval は VM 上で同じ scripts/eval.py を呼ぶ）
- `make regrade EXP=exp001 RUN_ID=dev30_v1-colab-r1`: Colab のパッチを Mac の Docker で採点し直す
- `make controls BACKEND=docker PROFILE=overlay` / `make evalset`: 評価セットの材料（gold・empty の対照）と評価セットを作る
- `make validate` / `make dashboard` / `make test`: 検証、ダッシュボード生成、テスト（`RUN_SLOW=1 make test` で偽の LLM を使った通し試験も走らせる）
- `make submit EXP=exp001`: 提出する（人間の指示があるときだけ）
- `make sync-lb` / `make submissions`: LB の記入、提出履歴の表示
