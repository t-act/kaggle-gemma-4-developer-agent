# 引き継ぎ

セッションをまたいで消えては困る、決定・待ち・次の一手だけを書く。実験の結果と解釈は NOTES.md、実験の事実は results.json が正本で、ここには写さない。
セッションごとに見出しを 1 つ持ち、自分の見出しだけを書き直す。片づいた見出しは消す。

## 実験管理・調査（2026-10-12 更新）

決まったこと
- 実験の写しは Notion に置く（hypothesis・experiments・configs・reports・notes）。正本は repo で、Claude Code が `scripts/notion_rows.py`・`scripts/notion_configs.py` の出力を書く
- 前段（SequentialAgent の setup）を止める手段は、道具の面では「前段に skill だけを持たせる」しかない。callback・exit_loop・回数の上限は使えない。swegemma 0.2.11 の ToolErrorPlugin が前提なので、HARNESS_VERSION を上げないと使えない
- 評価セットは作り直さなくてよい。0.2.11 の除去処理で変わる正解パッチは 129 件中 0 件だった。上げるなら HARNESS_VERSION の変更と、親実験（exp028）の cv19 での測り直し（3 回、約 12〜14 CU）が要る
- 議論は公式 CLI（`kaggle competitions topic-messages`）で取る。nvidia-kaggle は議論の取得に非公開の API（/api/i/）を使うので使わない

人間の判断を待っているもの
- HARNESS_VERSION を wheelhouse-2026-10-09 に上げるか。運営が 10/12 に告知と README の更新を予定している
- hypothesis への仮説 19 件の登録（案は提示済み、「ok」待ち）
- プロンプト以外の手段（1. 必ず通る調べ物の段、2. git の履歴を読む skill、3. 症状を掴むまで編集させない、4. LoopAgent で確かめと直し）のどれを NOTES.md の「提案」に載せるか。Claude Code の勧めは 1。2 は、タイトルだけの 9 タスクで正解パッチの行を git blame して、価値を先に測れる

始めたこと
- 議論は `uv run python scripts/fetch_discussions.py` で `data/discussions/` に全件取り込む（2026-10-12 に 182 件）。差分だけ取り直す
- 所見を書いたら `result-reviewer`（Opus、`.claude/agents/`）に点検させる（CLAUDE.md の規則 8）。まだ一度も使っていない

人間に任せたもの
- Notion の memo DB と試しのページ tmp-format-test の削除

## 評価の実行（exp034〜052、2026-11-28 更新）

決まったこと
- HARNESS_VERSION を wheelhouse-2026-10-09 に上げた（人間の判断）。CV は cv19_v2（cv19_v1 と同じ 19 タスク）で回す。VM はハーネスの 3 つの wheel だけを公式から 1 つずつ取って差し替える（丸ごとの取得は 404）
- 採点機の速さに近いのは並列 4（exp040 で 970 秒/100 万トークン、採点機は約 901）。exp040 以後は並列 4 で回している
- 前段に skill だけを持たせると暴走は止まる（exp036）。足りないのは場所ではなく症状
- 実験は単純な形で作る（CLAUDE.md のルール 13、人間の指示）
- 評価は 1 回だけ回して止める。続けるかは人間が決める

人間の判断を待っているもの
- exp039（8 分・28 回）の LB は 0.08（完走）。exp024・028 の 0.12 を下回った
- exp042 の LB は 0.15（最良）。公開の値 0.22 は再現しなかった。改造して終えるか、何を改造するか（人間の方針: 再現が取れればこのノートを少し改造して終える、LoRA はしない）
- exp043（exp042 + Python のコマンドに timeout 60）の LB は 0.13（完走）。exp042 の 0.15 とはぶれの中
- exp042 を同じ中身のまま出し直すと 0.20（1 回目は 0.15）。最終の提出に何を選ぶか、続けるか終えるか
- exp044（exp042 + 道具の出力を小さく + 最初の編集を 8 回目まで）の LB は 0.20。exp042 の再提出と同点の最高値だが、同じ exp042 が 0.15 でもあり、1 回だけでは改善と断定できない。exp045（編集期限を 10 回へ緩和）は 0.13。exp044 の 2 回目は 0.17（1 回目 0.20、平均 0.185）。最終提出の 2 枠を exp044 と exp042 にする案（人間が Kaggle で選ぶ）。exp046（exp044 + 読む段では短く考える 1 行）は 0.15。exp047（exp044 から FastAPI の 1 行を消す）は 0.17。exp048（exp044 + edit_file の拒否で heredoc に切り替え + graph の道具を外す）は 0.15。exp049（exp044 + Python のコマンドに timeout 60 + git grep -c で候補を一覧）は 0.17。同じ中身の 2 回目を 2026-11-12 14:48 UTC に提出した（採点中、提出 58276378）
- 次の方向: LoRA の調べ物（exp017 が下がった原因、git の履歴から学習の例が何件作れるか）、CV の作り直し（cv19 が LB の差を拾えていない疑い）
- CLAUDE.md に「持ち時間 4.9 分以下、超えるなら人に確かめる」を足すか
- 手元の並列の評価では、1 タスクのコマンドが上限まで止まると並んだタスクも止まる（NOTES.md「解析でわかったこと」）。評価を直列にするか、止まった回を除いて比べるか
- 公開ノートの中身は読めていない（kaggle kernels pull が Claude Code の権限の判定で拒否される）。読むなら人が pull するか、Chrome の拡張をつなぐ

- exp052（exp044 + 直しが 20 行超か 2 ファイル以上なら推測の編集 1 つで提出、予算 10 分・35 回・100 ターン。人間の案「見込みの低いタスクを飛ばして思考を長く」）は未評価。2026-11-28 に Colab は G4・H100・A100 とも Service Unavailable で 2 回とも確保できず、Kaggle の較正は kernels push が 400。出すなら bundle に --allow-over-12h が要る（最悪の場合の見積もり 22.1 時間、exp044 は 18.1 時間で完走）。人間の判断で評価せずに 2026-11-28 に提出し、12 時間を超えて点なし（errorDescription: exceeded the allowed runtime）。exp044 の 8 分・28 回からの予算増（10 分・35 回）が原因と推定する（実時間は Kaggle から得られず未確認）。exp055（15 分・50 回）はさらに長く、出し直しは人間の判断待ち（zip は作成済み、bundle 1013a0c0）

- 2026-11-29: exp054 は cv19_v2 で 10/19（exp042 8/19、見切りは 2 条件とも 0 回発動、平均 364 秒）。exp055（exp044 + 温度 1.0・50 回・15 分）は Colab の G4 で評価中（セッション g4da-exp055、ログ data/colab/exp055-cv19_v2.log）。終わったら make regrade EXP=exp055 RUN_ID=cv19_v2-colab-r1（Docker Desktop を起動してから）、平均時間を exp042 の 319 秒と比べる。次の提出（exp052〜055 のどれか）と、見切りを外して予算だけ広げる案は人間の判断待ち
- 2026-11-29: exp052 は 12 時間超過で点なし。exp055 は提出せず保留（人間の判断待ち）。exp056（exp054 の見切りを step 0 と HARD LIMITS へ移して強める、人間の案）を G4 で cv19_v2・並列 4 で評価中（セッション g4da-exp056、ログ data/colab/exp056-cv19_v2.log）。終わったら regrade し、見切りの発動回数と平均時間を exp054（10/19、平均 364 秒、発動 0 回）と比べる。exp057（exp056 + 見切りがハーネスの「確かめてから提出」より優先すると明記ほか 4 か所、人間の案）も G4 待ちで並列に評価中（セッション g4da-exp057、ログ data/colab/exp057-cv19_v2.log）

まだしていないこと
- exp034〜041 の所見を result-reviewer に点検させていない（ルール 8。exp042 は点検済み）
- Notion に exp039〜042 を書いていない
