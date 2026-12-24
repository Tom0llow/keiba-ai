# ADR-051: 計算済みの出走表・過去成績の列を閉じた数値列の末尾に加え、既定の入力にする

- Status: Accepted
- Date: 2026-11-26
- Decision Owners: Repository maintainers
- Related Issues/PRs: Refs #83・#57・#130
- Supersedes: N/A（[ADR-043](ADR-043-fix-an-expected-value-win-and-place-policy-and-backtest-graded-races.md)の決定1と[ADR-038](ADR-038-train-and-persist-the-final-top3-pl-model.md)の決定2のvariant`all_columns`を44列の既定として改める。両ADRの36列の計測と最終学習の入力は、同じ列・同じ順の`without_added_columns`である。決定4。[ADR-054](ADR-054-select-stage-3-improvements-on-2021-2025-and-confirm-on-2026.md)の決定6（Stage A・Bを経た候補だけを運用に反映する）を、#83の8列には適用しない。決定5）
- Superseded by: N/A

---

## Context

2026-11-15に、運用中のtop-3 PL（`all_columns`、36列）のtest 2016〜2025年の予測と固定snapshotを結合したところ、馬単位の偏りが見つかった（#83）。ダートの短距離で内枠の勝ちが少なく外枠が多い、6歳以上の勝ちが少ない、前走を大差で勝った馬の勝ちが多い、などである。

これらを説明しうる値は、全21群の計算（[ADR-028](ADR-028-calculate-all-feature-groups-from-timestamped-observations.md)）で既に計算している。基本条件の群の枠番（`gate_number`）・頭数（`frozen_field_size`）・馬齢（`horse_age_years`）、近走成績の群の3着内率（`past_top3_rate`）、過去の走力の群の符号付き着差（`past_signed_gap_sec_lag{k}`）である。しかし、モデルへ渡す列は`models/dataset/calculated.py`の閉じた数値列（[ADR-029](ADR-029-project-calculated-features-into-strict-model-inputs.md)）に限られ、これらは入っていなかった。

閉じた数値列は計算契約の`selected_columns`とそのSHA-256になり、学習用datamart（[ADR-034](ADR-034-build-full-period-reference-feature-datamart.md)）の列、PLモデルの入力列の候補、当日の特徴量の列を決める。読込は、計算契約の列がコードの閉じた数値列と一致しなければ拒否する。したがって、列を変えると、それまでの学習用datamartは新しいコードの特徴量の常駐CLI・`model evaluate-pl`・`model train-pl`・`model compare-pl-variants`で読めない（[ADR-048](ADR-048-rebuild-and-retrain-once-a-year-after-the-last-race-day.md)の決定9が想定した変更）。

偏りの検証では、test 2016〜2025年を仮説の選定に使った。2026年の結果は、年末の作り直し（ADR-048、2006〜2026年のdatamartとtest 2016〜2026年の評価）で初めて得られる。段階3の改善案は[ADR-054](ADR-054-select-stage-3-improvements-on-2021-2025-and-confirm-on-2026.md)の手順（test 2021〜2025年のStage Aと2026年のStage B）で採否を決め、#83もその対象だった（2026-12-05の人間の決定）。人間は2026-12-20に、この8列にはその手順を適用せず、2026年の評価も待たずに、44列を運用の既定にすると決めた。

馬番（`horse_number`）も偏りの区分に使ったが、計算器は0埋めの文字列（例`"05"`）として出しており、閉じた数値列には文字列を承認しない（ADR-029）。

---

## Decision

1. **加える列と順序**: 閉じた数値列の既存の36列（名前・順序・意味・単位）を変えず、その後に次の8列をこの順で加える（運用の`lag_count`=4で36列から44列）。
   - `basic_conditions_and_weight__gate_number`（freeze時点の枠番、単位`ordinal`）
   - `basic_conditions_and_weight__frozen_field_size`（freeze時点の出馬表の頭数、単位`count`）
   - `basic_conditions_and_weight__horse_age_years`（freeze時点の馬齢、単位`years`）
   - `recent_performance__past_top3_rate`（`past_win_rate`と同じ直近の出走の3着内率、単位`fraction`）
   - `past_racing_ability__past_signed_gap_sec_lag1`〜`lag{lag_count}`（k走前の符号付き着差。勝ち馬は2着との差を負で持つ。単位`seconds`）

   計算器・計算式・計算実装版・`configs/features.toml`・datamartとmanifestの形式・投影のコードは変えない。lagの範囲は既存のlagの系列と同じく`lag_count`以下とする。
2. **馬番は加えない**: 計算器の出力が文字列であり、閉じた数値列は文字列の承認・符号化をしない（ADR-029）。内外の位置は枠番と頭数で表す。
3. **評価のvariant**: `configs/pl_evaluation/measure.yaml`のvariantを次の7つにする。`all_columns`（44列）、`without_market`（市場の単勝オッズ列を除く）、`without_added_columns`（加えた8列を除く。元の36列と同じ列・同じ順）、加えた列の群を1つずつ除く`without_post_position`（枠番・頭数）・`without_horse_age`・`without_signed_gap`（着差の4列）・`without_top3_rate`。除外は列の順を変えないので、`without_added_columns`の入力は変更前の`all_columns`と同じである。
4. **運用の既定は44列の`all_columns`**: `configs/betting_backtest/measure.yaml`の`pl_variant`と`configs/pl_training/final.yaml`の`variant`を、除外なしの`all_columns`にする。ADR-043決定1とADR-038決定2の`all_columns`は44列を指す。両ADRの36列の計測と最終学習の入力は、同じ列・同じ順の`without_added_columns`である。`configs/betting_backtest/measure.yaml`の「計測の後に値を変えない」という注記は、方策・補正・推定の値に限る。
5. **年次の作り直しで採否を決めない**: 2027年向けの作り直し（ADR-048）は、44列の`all_columns`のまま進める。test年2026を含む`all_columns`と`without_added_columns`の比較で採否を決めず、freeze時点のO1に出ていない取消・除外により頭数の意味が学習と当日でずれるレースの件数も数えない。このずれは受け入れる。[ADR-054](ADR-054-select-stage-3-improvements-on-2021-2025-and-confirm-on-2026.md)のStage A・Bによる採否も行わない（ADR-054決定6の例外）。36列へ戻すのは、切り戻しの手順だけとする。
6. **variantの一致を購入案の起動時に確かめる**: `model propose-bets-live`は、推定器を計測したPLの評価のvariant（`sources.pl_evaluation.variant`）とPLモデルのvariant（`features.variant`）の名前が違えば、出力を作らずに起動を拒否する。推定器は列を記録していないので、名前だけを比べる。
7. **マージと切替の時期**: この変更のコードは36列の学習用datamartを拒否するので、変更のPRは2027年向けの切替の夜にマージする。2027年向けの作り直しは、ADR-048決定9の別checkoutの手順（このブランチのworktreeで、運用のcheckoutの`data/processed`と`output/`を絶対パスで指定する）で行う。このブランチのコードは切替の夜まで当日の運用のcheckoutに入れない（PRのマージ前に、運用のcheckoutでmainを`git pull`するのは差し支えない）。作り直しの前にこのブランチへmainを取り込み、マージの前にmainが進んでいたらもう一度取り込む（rulesetが最新のブランチと最後のpushへの承認を求める）。進んだ変更が特徴量・datamart・学習・予測のコードに関わるなら、作り直す（読込は記録された計算契約を照合するが、動いているコードとの違いは検出しない）。
8. **段階3のStage Bの列**: この変更の後、`configs/pl_evaluation/stage_temperatures.yaml`・`stage_offsets.yaml`の基準`all_columns`と候補のvariantは44列になる。2027年向けの作り直しで行う2026年のStage B（[ADR-056](ADR-056-compare-pl-stage-offset-scores.md)の`first_stage_offset`など）は、この44列で行う。[ADR-055](ADR-055-compare-per-stage-pl-temperatures-in-evaluation.md)・ADR-056のStage Aは、当時の運用と同じ36列で行った。

### Amendment 1: 切替の夜より前のマージと、年内の臨時の切替（2026-12-23）

- 2026-12-23に人間の承認を受けてこのADRへ追加した（ADRのStatusはAcceptedのまま）。Issue #130。
- この変更のPR（#119）は、決定7の「2027年向けの切替の夜」より前の2026-12-21に、mainへマージされた（`ffc3954`）。mainのコードは、当時運用していた36列の学習用datamartを拒否する。人間は同じ日に、コードを36列の成果物に合わせず、[ADR-048](ADR-048-rebuild-and-retrain-once-a-year-after-the-last-race-day.md)決定9の臨時の作り直しとして、今の年の範囲の3成果物を44列で作り直し、年内に切り替えると決めた。
- 運用のcheckoutは2026-12-21に`ffc3954`へ更新し、3成果物は2026-12-23に44列の版へ切り替えた。版は[年次の再学習手順](../retraining-operation.md)の「版の履歴」に、計測は[計算済みの列の追加の試行](../experiments/pl-added-columns.md)の「運用の成果物の作り直し」に記録した。
- このため、この本文を次のように読み替える。
  - 決定7・Risks・Operational Impact・Migrationと、Consequencesの「年末までマージできず」: 切替の夜のマージ、ブランチのworktreeでの作り直し、ブランチへのmainの取り込みは、もう要らない。2027年向けの作り直しは、運用のcheckoutで、ADR-048の通常の手順で行う。作り直しから切替までに取り込んだ変更が特徴量・datamart・学習・予測のコードに関わるなら作り直す、という規則は残す。
  - Rollback: 36列の版へ戻すときは、コードを`83fb809`へ、3成果物を36列の版へ、一緒に戻す。2026年の開催日では、その版の2026年の推定器を使えるので、購入案の常駐CLIも動かせる（ADR-048決定9）。2027年向けの切替からの切り戻しは44列の版へ戻すので、この変更の前のコードへは戻さない。
  - Consequencesの「前年の記録と並べた差には、36列から44列への変更が含まれる」: 2027年向けの作り直しは44列の版の記録と並べるので、当てはまらない。
- 決定5は変えない。臨時の作り直しの評価とバックテストは、加えた列の採否に使わない。
- 決定4の`configs/betting_backtest/measure.yaml`の注記の対象には、[ADR-043](ADR-043-fix-an-expected-value-win-and-place-policy-and-backtest-graded-races.md)が計測の前に固定した券種（`bet_types`）と、回収率の区間のbootstrap（`bootstrap`）も含める。`test_years`と`pl_variant`は含めない。

---

## Rationale

- 列を末尾に加えることで、加えた列を除くvariantが、既存のモデルと同じ列・同じ順の入力になる。既存の36列の計測との比較を新しいdatamartの中で行え、ADR-043〜045の記録も変わらない。
- 列群ごとのleave-one-outで、どの群が効くかを同じ評価で見られる。ただし、枠番と頭数、3着内率と勝率・着順のlagは互いに似た情報を持つため、1群を除いた差は寄与を小さく見せうる。
- 44列を既定にする人間の決定により、バックテストと最終学習の入力を同じ`all_columns`へ固定できる。
- 枠番・頭数・馬齢は学習で欠損がなかったため、当日に欠けたレースは`features_rejected`として保留になる。freeze時点のO1に出ていない取消・除外で頭数の意味がずれる可能性は、件数を数えずに受け入れる。
- 文字列の馬番を数値へ変える仕組みを足すより、既に数値の枠番と頭数で位置を表す方が、閉じた数値列の規則（ADR-029）を保てる。

---

## Consequences

### Positive

- Issue #83の偏りに関わる計算済みの値を、評価と最終学習の既定で使える。
- 1回の評価で、加えた列の有無と群ごとの寄与を比べられる。
- 推定器とPLモデルのvariantの取り違えを、購入案の起動時に検出できる。

### Negative

- 評価のvariantが2つから7つになり、評価の時間とピークメモリが増え、年末の作り直しの短い期間を圧迫する。
- 変更のPRを年末までマージできず、その間のmainの変更との衝突を解く必要がある。
- variant名`all_columns`の列が、2026年までの記録（36列）と以後（44列）で違う。前年の記録と並べた差には、36列から44列への変更が含まれる。
- 2026年までの36列の評価（運用の評価、ADR-055・ADR-056のStage A）は、この変更のコードの`model compare-pl-variants`で比べられない。
- variantの一致の確認は名前だけで、同じ名前で列の違う組み合わせは検出しない。
- freeze時点のO1に出ていない取消・除外がある当日は、頭数の意味が学習とずれる可能性がある。この件数は数えない。
- ADR-056の`first_stage_offset`の探索的Stage Aの合格は、加えた8列のない36列で測った。2026年のStage B（決定8）は、Stage Aで確かめていない44列との組み合わせを確かめることになる。

### Neutral / Follow-on effects

- 群ごとのvariantを翌年以降の評価に残すかは、作り直し後のPRで決める。
- 馬番を数値で使うには、計算器の出力を変える別の判断が要る。

---

## Alternatives Considered

### Option A: 36列のdatamartも読めるように、計算契約に版を持たせる

Summary: 読込が「元の36列」と「44列」の両方の契約を受け入れ、当日の特徴量は固定したdatamartの列で作る。

Advantages: すぐにマージでき、切り戻しも同じコードでできる。

Disadvantages: 閉じた数値列の契約に版の概念が増え、構築・読込・当日の特徴量の各経路とテストが大きくなる。

Reason not selected: 年1回の作り直しに合わせてマージすれば、ADR-048決定9の手順で足りるため（人間の決定、2026-11-26）。

### Option B: 馬番を投影で整数へ変える、または計算器に数値の馬番を足す

Summary: 偏りを測った変数そのものをモデルに入れる。

Advantages: 内外の位置を直接表す。

Disadvantages: 前者は閉じた数値列に文字列の変換を持ち込み（ADR-029の例外）、後者は21群の計算の出力を変える。

Reason not selected: 枠番と頭数で位置を表せ、変更が小さいため（人間の決定、2026-11-26）。

### Option C: 既定をすぐ44列にする

Summary: 加えた列を既定で使い、効かなければ36列へ戻す。

Advantages: 作り直しの手順で`--override`が要らない。

Disadvantages: 仮説を選んだ期間と独立した比較を待たずに、運用のモデルが変わる。頭数の意味がずれるレースもありうる。

Reason selected: 人間が44列を運用の既定にすると決定したため（人間の決定、2026-12-20）。

### Option D: 採否まで元の36列を既定にする

Summary: `without_added_columns`を運用の既定にし、2026年を含む比較の後に人間が44列を採るか決める。

Advantages: 仮説の選定に使った期間とは別の結果を見てから、運用の入力を変えられる。

Disadvantages: バックテストと最終学習の既定が、評価の`all_columns`と異なるままになる。頭数を含む追加列の当日上の影響も、切替まで確かめられない。

Reason not selected: 人間が44列をすぐ運用の既定にすると決定したため（人間の決定、2026-12-20）。

---

## Implementation Notes

閉じた数値列は`src/models/dataset/calculated.py`の既存の列の後に連結する。運用の設定と閉じた数値列の対応は`src/tests/integration/test_pl_variant_configs.py`が、元の36列の名前と定義は`src/tests/closed_column_fixtures.py`が固定する。variantの一致の確認は`src/cli/pl_prediction.py`にある。

---

## Validation

- 閉じた数値列の先頭36列が変更前と同じで、末尾が上の8列であることをテストで確かめる。
- 固定データのdatamartで、加えた列が出馬表の値・符号付き着差と一致し、初出走の馬で過去成績の列が欠損することを確かめる。
- 事前の試行として、運用と同じ固定snapshotから2006〜2025年のdatamartを構築し、test 2016〜2025年の評価と最終学習を行う（[計算済みの列の追加の試行](../experiments/pl-added-columns.md)）。`without_added_columns`が運用の評価と一致するか、加えた列の欠損と欠損の枝の照合、区分ごとの残差を記録する。これは既定を決める比較には使わない。
- 2027年向けの作り直しは44列の`all_columns`で行い、datamart構築の所要時間を記録する。CPU時間とピークcommitはできる範囲で測り、測れなければ「未計測」と記録する（[年次の再学習手順](../retraining-operation.md)の手順2）。

---

## Risks

| Risk | Impact | Mitigation |
| --- | --- | --- |
| PRのマージ前に運用のcheckoutを更新する | 特徴量の常駐CLIが今のdatamartを拒否し、予測できない | 切替の夜にマージし、それまでこのブランチのコードを運用のcheckoutに入れない |
| 評価の時間が延びる | 年末の作り直しが最初の開催日に間に合わない | 試行で時間を測り、作り直し後に群ごとのvariantを残すかを決める |
| 加えた出走表の列がvalid年や当日にまれに欠損する | 最終学習の書込み、または当日のそのレースの予測が`features_rejected`になる | 試行で年ごとの欠損と欠損の枝の照合を確かめ、枠番・頭数・馬齢が欠けたレースは保留する |
| freeze時点のO1に出ていない取消・除外がある | 学習時と当日の`frozen_field_size`の意味がずれる | 通常結果ではないレースは学習から除かれる。ずれと件数の未確認を受け入れ、既定を44列のままとする |
| マージの後に36列の評価を`model compare-pl-variants`で比べる | 学習用datamartの列がコードの閉じた数値列と違うため拒否される | 36列の評価は、この変更の前のcommitで比べる |
| `--override`で片方のvariantだけを切り替える | 推定器のα・βと運用のモデルの入力が違う | 購入案の常駐CLIが名前の違いで起動を拒否し、切替前の確認で列も照合する |

---

## Security / Privacy Impact

セキュリティやプライバシーへの影響はない。既存のローカルデータと成果物だけを扱い、認証情報・個人データ・外部への送信を新たに扱わない。

---

## Operational Impact

2027年向けの作り直しは、このブランチのworktreeで44列の`all_columns`を使って行う。切替前の確認に、バックテストとPLモデルのvariantの一致を加える（[年次の再学習手順](../retraining-operation.md)）。切替前に前年の記録と並べる値は、36列から44列への変更を含み、採否の判断には使わない。

---

## Migration / Rollback

### Migration

作り直しの前に、このブランチへmainを取り込む。2027年向けの切替の夜に、このPRのマージ、運用のcheckoutの更新、3成果物の切替を一緒に行う。運用のcheckoutは、更新の前にそのコミット（`git rev-parse HEAD`）を記録する。マージの前にmainが進んでいたら取り込み、CIと承認をやり直す。進んだ変更が特徴量・datamart・学習・予測のコードに関わるなら、作り直してからマージする。

### Rollback

切り戻しでは、切替の夜にマージの前に記録した運用のcheckoutのコミットを`git checkout`して変更前のコードに戻し、前年のdatamartとPLモデルで特徴量と予測の常駐CLIを動かす（ADR-048決定6）。変更前のコードは36列のdatamartを読める。その後に当日の修正をmainから取り込むには、先にこの変更を取り消すPRが要る。そのPR（または直した版）がマージされたら、運用のcheckoutを`git switch main`と`git pull`でブランチへ戻す（記録したコミットの`git checkout`ではブランチから外れ、`git pull`できない）。

---

## Documentation Changes

- [x] `README.md`
- [x] `ARCHITECTURE.md`（購入案の常駐CLIの起動の検査）
- [x] `docs/race-day-operation.md`
- [x] `docs/retraining-operation.md`
- [x] `docs/experiments/pl-added-columns.md`
- [x] `docs/experiments/reference-feature-datamart.md`（当時の列数の注記）
- [x] `docs/table-definition/NL_SE_RACE_UMA.md`（`TimeDiff`の符号）
- [x] ADR-035・ADR-038・ADR-045・ADR-048・ADR-052・ADR-054・ADR-055・ADR-056のDecision History、ADR-038・ADR-043・ADR-054のヘッダ
- [x] ADR-054のFollow-up Actions（#83の項目の取り下げ）
- [x] `docs/experiments/pl-stage-temperatures.md`・`docs/experiments/pl-stage-offsets.md`・`docs/experiments/pl-probability-model.md`・`docs/experiments/pl-final-model.md`・`docs/experiments/ev-betting-backtest.md`（当時の列数の注記）

---

## Follow-up Actions

- [x] 今の年の範囲の3成果物を44列で作り直し、年内に切り替える（#130、Amendment 1）。
- [ ] 2027年向けの作り直しで、44列の`all_columns`を使う成果物を構築して切り替える（#57）。
- [ ] 作り直し後のPRで、群ごとのvariantを翌年以降の評価に残すかを決める（ADR-048決定7）。

---

## Decision History

| Date | Status | Notes |
| --- | --- | --- |
| 2026-11-26 | Accepted | GATE 1で人間が、8列の追加（馬番は加えない）、採否まで既定を元の36列、事前の試行、年末の切替の夜のマージ、variantの一致の確認を決定した |
| 2026-12-20 | Accepted | mainの取り込みの際に人間が、`all_columns`（44列）を運用の既定にし、2027年向けの作り直しでの採否比較と頭数の意味がずれるレースの件数確認を行わないと決定した。#83の8列にはADR-054の手順を適用せず、2026年のStage Bは44列で行う（決定4・5・8を改めた・加えた） |
| 2026-12-23 | Accepted | Amendment 1を追加した。PR #119は切替の夜より前の2026-12-21にマージされ、人間は同じ日に、ADR-048決定9の臨時の作り直しで44列の3成果物を作り、年内に切り替えると決めた。運用のcheckoutは2026-12-21に更新し、3成果物は2026-12-23に切り替えた（#130） |
