# NOTES

セッションを跨いで保持する実験の文脈。新しい記録は各節の先頭に追記する。

## 競技の事実（2026-10-01 時点）

出典の詳細は `docs/DESIGN.md` と、競技データの `HARNESS_README.md`（data/ に展開、commit しない）。D<id> は https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/<id> 。

- 評価: 1 タスクごとに、パッチを当てて検証テスト（FAIL_TO_PASS と PASS_TO_PASS）を pytest で走らせ、全部通れば解決。スコアは解決率。LB は小数 2 桁で切り捨て
- テストセット: 約 120 タスク、非公開リポジトリ由来。public は 58 タスクと推定され、1 タスクで約 0.017 動く。採点側の依存パッケージは公開版と違う（ホスト、D742882）
- 時間: 全タスクで 12 時間（サンドボックスの準備を含み、パッチ検証を除く）。タスクは逐次に処理し、並列の LLM 呼び出しはない。12 時間を超えると提出全体がエラーになる（未完了を 0 点にする修正は 09-28 時点で未対応、D743063）
- 採点環境: 4×L4、vLLM 0.19.1（ホストのパッチ入り）、`max_model_len` 32768、`gpu_memory_utilization` 0.80、gemma4 の tool / reasoning parser、thinking は既定で on
- 提出: Kaggle ノートブックが `/kaggle/working/submission.zip` を出力する code competition。1 日 1 回、最終選択は 2 つ。失敗した提出も枠を消費するという報告がある（D744807）
- eval_config: 採点側は `evaluation.{timeout_seconds, max_tool_calls, max_time_minutes, max_turns}` だけを読む。既定値はホストの発言・README・ライブラリで食い違うため、4 つとも必ず書く。`timeout_seconds` は採点時の pytest の制限時間にも使われる（`verification.py:502`）
- 既知の不具合（未確認を含む）:
  - 採点時に、エージェントが触ったテストファイルを戻す処理が、追跡外のパスが 1 つでも混ざると何も戻さない（git pathspec の挙動、手元で再現済み）
  - LoRA を同梱すると KV キャッシュが 46k から 7.6k tokens に縮み、長いプロンプトが止まるという報告（D744331）。adk-submission 0.2.12 で対策が入ったが、採点側で効いているかは未確認
  - `max_output_tokens: 16384` だと、プロンプトが 16k tokens を超えたときに vLLM が要求を拒否する（prompt + max_tokens ≤ 32768 の制約）
- 手元の評価: 公開 wheel に一部のテスト依存（typing_inspection、inline_snapshot、dirty_equals、pytest-httpbin）がなく、Docker でも gold パッチが通らないタスクがある。gold と empty の対照を取り、正しく採点できるタスクだけで評価セットを作る
- 外部データとモデル: 公開されていて誰でも使えるものは可。蒸留は各モデルのライセンスに従う限り可（ホスト、D742807）
- LB（10-01）: 首位 0.17、0.15 が数チーム、0.13 が多数

## 目標と評価の方針（2026-10-03、人間の判断）

- 当面の目標は LB 0.13（public 58 問中 約 8 問）。exp001 は LB 0.10
- dev30 の目安は 7/30 以上を安定して出すこと（exp001 の dev30 5/30 ↔ LB 0.10 の 1 点から、LB ≒ dev30 × 0.6 と見た粗い換算。提出のたびに点を足して見直す）
- 評価セットは増やさない。dev30 は悪い案を落とす篩、LB は 1 日 1 回その日の最良候補を出して本命の判断に使う、holdout の 17 問は最終提出 2 本を選ぶ前の確認だけに使う

## 環境の事実（2026-10-02 時点）

- Colab: Pay As You Go の CU で G4（RTX PRO 6000 Blackwell、96GB）を確保できる。H100 は拒否された。G4 は約 9 CU/時。vLLM 0.19.1 は Blackwell で動き、起動 90〜130 秒、生成 約 50 tok/s（採点機の推定 25〜35 tok/s）
- smoke3_v1 の 3 タスクを G4 で回すと、セットアップ込みで約 3 CU だった
- 評価セット: 公式画像のままでは sound が 39 件（rich 38、fastapi 1）。欠けたテスト依存を足した overlay 画像で 47 件（rich 38、fastapi 9）。requests は pytest-httpbin を足すと gold は通るが空パッチでも通るものがあり、sound は 0。fastapi の大半は、公開 wheel の starlette の最新版（1.6.0）が古い fastapi と合わずに落ちる
- dev30_v1 = fastapi 6 + rich 24、holdout_v1 = fastapi 3 + rich 14（seed 0）。dev30 のうち 9 件は 2025-01 より前の issue で、モデルが答えを覚えている可能性がある
- Colab の subprocess 採点はテスト依存を入れず、Colab の venv のパッケージでテストを走らせる。採否には Mac の Docker（overlay）での再採点を使う

## 仮説

- expA003〜expA005（claude, 2026-10-03、親は expA002）: 時間切れを減らすと解決数が増える。expA003 は analyzer を外す、expA004 はツール 60 回、expA005 は残りを見て早めに提出させるプロンプト
- expA002（claude, 2026-10-03）: thinking_budget を 4096 から 1024 に下げると、時間切れが減って解決数が増える（親は expA001）
- expA001（claude, 2026-10-02）: max_output_tokens を 16384 から 8192 に下げると、文脈長超過で空パッチになる失敗が減って解決数が増える
- exp001（human, 2026-10-01）: 公式 sample_submission の構成を、採点の 12 時間に収まる予算（1 タスク 4.5 分・40 回・50 ターン・コマンド 180 秒）で動かすと、以後の比較基準になる

## 結論

- expA001・expA002（2026-10-03、並列 3、G4 2 台で同時）: exp001 5/30、expA001 5/30（同じタスク）、expA002 6/30。解けるのは毎回ほぼ同じ rich の 5〜6 件で、施策の差はノイズの範囲。失敗は時間切れ・ツール回数・文脈長の間で移るだけで、総数は変わらない。手元の 30 件では、1〜2 件の差を検出できない
- exp001 を並列 3 で回し直した（2026-10-03）: Docker 再採点 5/30（16.7%）。1 ストリームあたり約 38 tok/s で採点機の推定に近い。評価は約 40 分、セットアップ込みで約 50 分。以後の基準はこの run（run_scheme の c3）
- expA001（2026-10-02）: max_output_tokens 8192 で Docker 再採点 6/30（exp001 は 4/30）、2 勝 0 敗（p=0.50）。文脈長超過 9→1 件、代わりに時間切れ 5→12 件。方向は仮説どおりだがノイズと区別できない。採否は未判断
- Colab の運用（2026-10-02）: 待機処理の停止で約 18 CU、colab exec の WebSocket 切断による回収の停止で約 2 CU を無駄にした。make colab-run（切り離して実行し、最後に必ず停止）と、colab コマンドへの制限時間・再試行で対策した
- exp001 の dev30_v1（2026-10-02、G4）: Docker 再採点 4/30（13.3%、95% 区間 5〜30%）。解けたのは rich 4 件、fastapi 0/6。Colab の subprocess 採点は 0/30 で再採点と 4 件食い違い、subprocess 採点を採否に使わない方針が裏付けられた。失敗は文脈長超過 10 件（パッチが空のまま終わる）、時間切れ 5 件、ツール 40 回の使い切り 6 件。1 タスク平均 175 秒、生成 48.8 tok/s
- smoke3_v1（2026-10-02、配線の確認）: exp001 を Colab（G4）で回し、Mac の Docker で採点し直すまでの流れがつながった。0/3 で、Colab と Docker の採点は一致。rich_3061 はツール呼び出しの上限 40 回を使い切った。比較には使わない

## 次の一手

- 文脈長超過が 30 件中 10 件で最大の失敗要因。max_output_tokens を 16384 から下げる実験（提案の 1 つ目）が最有力
- 提出前に Kaggle の 4×L4 で 1 タスクあたりの実時間を測り、`time_scale` と 12 時間に収まるかを確かめる

## 提案


Claude Code の改善案。採否は人間が判断する。

- `max_output_tokens` を 16384 から 8192 に下げる。プロンプトが 16k tokens を超えると vLLM が要求を拒否するため。thinking_budget との兼ね合いがあるので、単独の実験で確かめる
- LoRA は、Kaggle の 4×L4 で「わざと重みを乱した adapter で出力が変わること」と「20k tokens のプロンプトが通ること」を確かめてから着手する
- 最初の提出は、09-30 以降の採点失敗（D744807）がホストに解消されたのを確かめてから行う
- exp001 の予算（1 タスク 4.5 分）は、セットアップを 1 分と見ると 120 タスクで約 11.1 時間になり、12 時間の 92% を超える。Kaggle の 4×L4 で実時間を測るまでは 4.0 分にする案も残す
- 評価セットは rich に偏り（47 件中 38 件）、LB は非公開リポジトリ由来なので、手元の差は LB の差の弱い代理にしかならない。タスクを増やすなら、SWE-Gym や SWE-rebench から、Docker で採点できる Python リポジトリのタスクを足す（評価セットの version を上げる）
- dev30 と holdout に分けず、47 件すべてを毎回回す案もある。1 回の費用は約 1.5 倍になるが、1 タスクで動く率が 3.3% から 2.1% に下がる
