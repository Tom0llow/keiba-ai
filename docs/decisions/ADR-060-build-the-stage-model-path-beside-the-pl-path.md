# ADR-060: 着順別の確率モデルの経路を、PLの経路と並べて作る

- Status: Accepted
- Date: 2026-12-25
- Decision Owners: Repository maintainers
- Related Issues/PRs: Refs #142、Refs #57、Refs #46、Refs #78、Refs #127、Refs #129、Refs #139、Refs #141、Refs #143
- Supersedes: N/A
- Superseded by: N/A

---

## Context

2026-12-25の探索的な実験で、過去成績などから作り直した説明変数、1着・2着・3着を順に予測する条件付きのモデル、確定オッズの
予測モデルを組み合わせると、今のPLの経路（44列、1頭1スコア）より良い結果が出た（#142）。実験のコードはGitの対象外にあり、
当日の予測では使えない。

設計で実験を調べると、本番に持ち込めない点があった。

- 実際に走った馬だけで相対値を作っていた。5分前には発売中で後から除外された馬が、2005〜2025年に延べ1,558頭いる。
- 地方の成績は、その馬が中央へ出るときに遡って届く。過去のデータには「後で中央へ来る馬」の成績だけが入る。
- 結果を開催日の翌日から使っていた。本番の参考規則は8日後からである（ADR-030）。
- 中止のレースを負けとして数えるなど、計算の誤りがあった。

今の経路は、参考datamart（ADR-034）の21群を1レースずつ計算し、閉じた数値列の全列をPLの入力にする（ADR-051、ADR-058）。新しい列を
そこへ加えると運用中のモデルの入力が変わり、全期間の構築に約3時間かかる。

---

## Decision

1. **並べて作る。** 着順別のモデルの経路を、参考datamart・PL・補正・合成・推定器（ADR-034〜045）と並べて作る。このADRは
   運用の経路を変えない。既存の経路を置き換える条件と時期、買い方、2026年の確認の手順と合格の基準は、
   [ADR-061](ADR-061-choose-bet-types-per-race-with-joint-kelly-on-corrected-expected-value.md)に従う。
   ADR-061は、確認の結果によらず、確認の状態を添えて提示すると定める。
2. **5つに分ける。** 説明変数、確率、確定オッズ、最終学習の成果物と2026年の確認、当日の予測の順に、別々のPRで作る。このADRは1つ目の
   説明変数の契約を定める。
3. **規則は固定する。** 450列とその規則を`asof_history_v1`とし、`make_features/asof_history/contract.py`だけが持つ。設定では変えられない。
   値か意味が変わる変更では規則の版を上げる。読込は、知らない版と、列・定数のSHA-256が違うものを拒否する。後の成果物は、
   manifestのSHA-256に結び付ける。
4. **時点の規則。**
   - 結果は、開催日の8日後の日付から使う（`result_boundary`、`result_delay_days` 7と同じ）。
   - 履歴は、1998年以後の中央10場の、確定したレース（`headDataKubun` 7）だけとする。取消・除外の馬は過去走に数えない。
     異常区分や同着のあるレースも履歴に入れる（参考規則の見直しは#46で扱う）。
   - オッズは中間の発表（`headDataKubun` 1）だけを使う。
   - 出走馬は、発走5分前（freeze）以前の最後の発表に単勝オッズがある馬とする。後で除外された馬も残す。
   - 騎手・斤量・見習・賞金は、変更前の値を使う。履歴には実際に乗った騎手を積む。
   - 当日にそろわない列（マイニング予想、馬体重、馬場・天候、当日の先行レースの結果）は作らない。
5. **2段で計算する。** 開催日より前に決まる251列（`calculate_base`）と、freezeのオッズで決まる199列（`calculate_race`）に分ける。
   前者はオッズの発表を受け取らない。学習も当日も同じ関数を通す。
6. **CLIと保存形式。** `datamart build-asof`が、固定snapshotから年ごとの特徴量・レース・ラベルと、保留・manifestを公開する
   （形式`asof_history_datamart`、format_version 1）。ラベルは別のファイルに置き、特徴量の読込口は開かない。調整する値がないので、
   設定ファイルは持たない。
7. **置き場所。** 計算は`make_features/asof_history/`、組立ては`make_datamart/asof_builder.py`、ファイルの契約は
   `make_datamart/tables/asof.py`が持つ。ADR-057のimportの向きは変えない。計算はnumpyで書き、依存は加えない。

今の経路にある守りの扱いは、次のとおりとする。

| 守り | 扱い |
| --- | --- |
| 群ごとの`available_at` | 持たない。段階の分離と、分からない値を壊しても変わらないことの検査で守る |
| 発表の古さの上限（600秒） | 保留にしない。古さを`m5_lead`の列で持つ |
| 同じ時刻の発表の食い違い | 使う時点の発表だけを調べ、レースを保留にする |
| 出馬表の行も確定していることの確認 | 1着馬がいることで確かめる。いなければ保留にし、履歴にも入れない |
| 馬番の重複 | レースを保留にする（今と同じ） |
| freezeより後に取得したことの確認 | 当日の経路のPRで確かめる（ADR-037と同じ） |

### Amendment 1: 評価のためのオッズの締切とformat_version 2（2026-12-26）

- 2026-12-26に人間の承認を受けてこのADRへ追加した（ADRのStatusはAcceptedのまま）。Issue #142、#78、
  [ADR-062](ADR-062-evaluate-the-stage-probability-models-on-yearly-walk-forward-predictions.md)。
- `datamart build-asof`に`--quote-cutoff-minutes`（既定5、5〜240）を加える。発走のその分数前より新しい発表を、なかったものとして扱う。
  当日に古い発表しか届かなかった場合を、過去のデータで再現するためだけに使う。
- これは**規則ではなく、評価の入力の条件**である。決定3の「設定では変えられない」と決定4の出走馬の規則は、学習と当日の入力（5分）についてそのまま残る。
  450列の計算、`freeze_at`、規則の版は変えない。5分以外で作った表は、学習にも当日の予測にも使わない。
- 締切はmanifestの`quote_cutoff_minutes`に記録し、`format_version`を2に上げる。読込は期待する締切を引数で受け取り（既定5）、違えば拒否する。
  version 1は読まない。version 1を読む運用はなく、同じsnapshotから作り直した各年のファイルはversion 1と同じになる。
- 1着馬に血統登録番号がないレースも、1着馬がいるレースとして履歴に入れる。はじめの実装は、番号のない行を除いた後に1着馬を探していたので、
  上の表の規則と違っていた。1998〜2025年の中央に該当はなく、値は変わらない。

### Amendment 2: 組合せのオッズと結果、format_version 3（2026-12-29）

- 2026-12-29に人間の承認を受けてこのADRへ追加した（ADRのStatusはAcceptedのまま）。Issue #142、
  [ADR-064](ADR-064-predict-combination-final-odds-yearly-and-correct-them-by-paid-returns.md)。
- 年ごとに2つのファイルを加える。`quinella.parquet`はfreezeの発表の、出走馬の組ごとの馬連のオッズで、入力の側に置く。`combinations.parquet`は、馬連・ワイド・3連複の
  確定オッズと、単勝・馬連・ワイド・3連複の払戻で、ラベルの側に置く。読込口も分け、入力の読込口はラベルのファイルを開かない。
- `quinella.parquet`は、`m5_l2`と同じ発表から、同じ`calculate_race`が作る。当日も同じ値を使うためである。
- 450列の値、規則の版、既存の3つのファイルは変えない。`format_version`を3に上げ、version 2は読まない。
- 読む生の表に、確定オッズの4表（`NL_O2_ODDS_UMAREN`・`NL_O3_ODDS_WIDE`・`NL_O5_ODDS_SANREN`・`NL_O5_OddsSanrenInfo`）と`NL_HR_PAY`を加える。
- Rollbackの「ほかの成果物はこの形式を読まない」は、ADR-062とADR-064の予測と採点には当てはまらない。運用の経路が読まないことは変わらない。

### Amendment 3: 出馬表の馬番のない行（2026-12-30）

- 2026-12-30に人間の承認を受けてこのADRへ追加した（ADRのStatusはAcceptedのまま）。Issue #142、[ADR-068](ADR-068-fix-betting-values-before-the-2026-results-and-save-them-with-the-final-models.md)。
- 木曜の出走予定にだけ載った馬の行（馬番`00`）が、確定した出馬表と並んで残ることがある。はじめの実装は、この行も出馬表の1頭として扱い、レース全体を`card_number_missing`で保留にし、
  頭数も1頭多く数えた。
- 同じレースに馬番の付いた行があれば、馬番のない行を、基礎列を計算する前に除く。どの馬にも馬番がなければ除かない。除いた件数を、manifestの`history.entries_without_number`に残す。
- 学習でも当日でも、同じ`decode_entries`が行う。450列の計算、規則の版、`format_version`は変えない。1998〜2025年の中央に該当はなく、値は変わらない。

---

## Rationale

- 並べて作れば、運用中のモデルの入力と、固定済みの2026年の確認（#129）を変えずに、新しい経路を評価できる。
- 規則を1つの版に固定すると、学習と当日で設定が食い違わない。探索で選んだ定数を、また動かすこともない。
- 出走馬と履歴を当日に分かるものだけに限ると、学習のときだけ良く見えることを防げる。本番の規則に直した後も、市場に対する勝者の
  Log Lossの改善の約92%が残った（[定義と照合の記録](../asof-history-features.md)）。
- 前もって決まる列を分けておけば、freezeの後に計算するのは1レース数ミリ秒で済む。

---

## Consequences

### Positive

- 全期間の構築が約4分で終わる。モデルの作り直しと比較を短い時間で繰り返せる。
- 学習と当日の計算が1つの関数なので、当日の値を過去のデータで検査できる。

### Negative

- 特徴量の経路が2つになり、当日の予測が既存の経路を置き換えるまで両方を保守する。
- 列の名前は実験の名前を引き継いだので短い。意味は契約とドキュメントで補う。

### Neutral / Follow-on effects

- #127（2・3着の条件付きモデル）は、この経路が採られれば閉じる候補になる。#129の2026年のStage Bは、決めたとおりに行う。
- #139（市場との合成による3着以内の過大評価）は、1つの同時確率から各券種を計算するこの経路では起きない見込みである。確率のPRで確かめる。

受け入れる仮定は次のとおりである。

- 境界の後に訂正された結果も、訂正後の値で使う。該当する履歴のレースの件数を、レースの行の作成日で数えてmanifestに残す。
- 出馬表の後に変わったコースと距離は、変更後の値を使う。2005〜2025年の中央72,880レースのうち、コースは12件、距離は10件である。
- 発走時刻は、学習では確定後の値を使う。2014〜2025年は、年に約7〜9%のレースで変更があり、多くは1分の繰下げだった
  （[調査の記録](../experiments/race-day-start-time-change.md)、ADR-049）。それより前の年の割合は確かめていない。
- 前日の調教は、当日の朝にそろっているとする（ADR-040）。

---

## Alternatives Considered

### Option A: 今の閉じた数値列に加える

Summary:

450列を21群の計算器と`all_columns`へ加える。

Advantages:

- 特徴量の経路が1つで済む。

Disadvantages:

- 運用中のPLの入力が変わり、固定済みの2026年の確認が成り立たなくなる。
- 逐次の評価や窓の集計は、1レースずつの計算器の形に合わず、構築がさらに長くなる。

Reason not selected:

運用を変えずに評価することを優先したため。

### Option B: 実験のコードをそのまま使う

Summary:

探索のスクリプトを`src/`へ移す。

Advantages:

- 書き直しが要らない。

Disadvantages:

- 時点の誤りが残る。直接の依存ではない`pandas`が要り、当日の1レースの計算に分けられない。

Reason not selected:

誤りを直し、当日と同じ関数で学習するため。値の一致は全列の照合で確かめた。

### Option C: 当日の先行レースの結果や地方の成績も使う

Summary:

実験の列をすべて残す。

Advantages:

- 実験の値に近い。

Disadvantages:

- 今の取得では当日にそろわない（#88、#141）。地方の成績は、過去と当日で中身が違う。

Reason not selected:

当日に使えない値で学習しないため。使えるようになれば、規則の版を上げて加える。

---

## Implementation Notes

- 列の並びは、基礎列251・相対値142・市場57である。`~`は出走馬の平均との差、`^`は最も良い出走馬との差を表す。
- 出馬表の全頭で計算する列（`fn`・`ug`・`early_rel`・`gt_c*`・`st_c_*`）と、出走馬だけで計算する列を混ぜない。

---

## Validation

- 固定snapshot `098ce3f4b5d7480282269218d80cef05`から作った2005〜2025年の全列が、別に書いた基準のスクリプトの値と一致した。
- 実データの3日で、その日に分からない値を壊し、後のレースとfreezeより後の発表を除いても、当日の経路の値が変わらなかった。
- 小さなデータの全列の期待値と契約のSHA-256をテストに固定した。計算や選択の規則を41通り、1つずつ壊し、
  どれもテストが失敗することを確かめた（すべての規則を網羅したことの証明ではない）。

---

## Risks

| Risk | Impact | Mitigation |
| --- | --- | --- |
| 5分前の発表が当日の取得に載らない（#78） | 学習にほとんどない古いオッズで予測する | 確率と確定オッズのPRで、10分前のオッズを使った場合を必ず評価する |
| 2つの経路の規則が別々に変わる | 比較の条件がずれる | 規則の版とmanifestのSHA-256で入力を固定する |
| 訂正の反映で過去の値が変わる | 作り直しで値が少し変わる | snapshotの識別と表のSHA-256をmanifestに残す |

---

## Security / Privacy Impact

外部への送信、認証情報、個人情報は扱わない。

---

## Operational Impact

運用の成果物と常駐CLIは変わらない。`src/`の変更で`source_sha256`が変わるため、作り直しの途中のcheckoutにはこの変更を取り込まない。

---

## Migration / Rollback

### Migration

不要。

### Rollback

`datamart build-asof`と`asof_history`を削除する。ほかの成果物はこの形式を読まない。

---

## Documentation Changes

- `ARCHITECTURE.md`、`README.md`、`docs/rules/architecture.md`、`docs/table-definition/README.md`、
  `docs/asof-history-features.md`

---

## Follow-up Actions

- #142の2〜5のPR。

---

## Decision History

| Date | Status | Notes |
| --- | --- | --- |
| 2026-12-25 | Accepted | 着順別の経路を並べて作ることと、説明変数の契約を決定 |
| 2026-12-26 | Accepted | Amendment 1: 古いオッズでの評価のための締切`--quote-cutoff-minutes`とformat_version 2、番号のない1着馬の扱いの修正（#142、#78、[ADR-062](ADR-062-evaluate-the-stage-probability-models-on-yearly-walk-forward-predictions.md)） |
| 2026-12-29 | Accepted | Amendment 2: 組合せごとの馬連のオッズ・確定オッズ・払戻の2ファイルとformat_version 3（#142、[ADR-064](ADR-064-predict-combination-final-odds-yearly-and-correct-them-by-paid-returns.md)） |
| 2026-12-30 | Accepted | Amendment 3: 出走予定にだけ載った馬番のない行を、出馬表から除く（#142、[ADR-068](ADR-068-fix-betting-values-before-the-2026-results-and-save-them-with-the-final-models.md)） |
