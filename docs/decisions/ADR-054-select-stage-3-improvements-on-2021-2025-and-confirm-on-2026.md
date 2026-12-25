# ADR-054: 段階3の精度改善はtest 2021〜2025年で選び、2026年で確かめる

- Status: Accepted
- Date: 2026-12-06
- Decision Owners: Repository maintainers
- Related Issues/PRs: Refs #49、#57、#83、#86
- Supersedes: N/A
- Superseded by: N/A（決定6は、#83の8列について[ADR-051](ADR-051-add-calculated-card-and-history-columns-as-the-default-inputs.md)が例外とした。[ADR-061](ADR-061-choose-bet-types-per-race-with-joint-kelly-on-corrected-expected-value.md)の経路には、決定2・3・6を適用しない）

---

## Context

段階3（精度改善）では、PLモデルが単勝の勝者のLog Lossで市場に及ばない差を縮める改善案を比べる。
対象は、#83（列の追加）、#86（学習の時間の重み）、#49（2・3着の偏りの補正）などである。

運用の評価（`configs/pl_evaluation/measure.yaml`）は、test 2016〜2025年の年単位fold（ADR-035）である。
この評価では、`all_columns`の勝者のLog Lossの市場との差が、2016〜2020年は+0.004〜0.007、2021〜2024年は+0.013〜0.019だった。
2021年以降に差が広がっており、最近の年での性能を重視する必要がある。

改善案の比較には、次の問題もある。

- 年末の作り直し（ADR-048）までは、2026年の結果を一度も使っていない。この年を候補の選択に使うと、確認に使える期間がなくなる。
- #83の試行（PR #119）では、LightGBMのseedだけを変えた勝者のLog Lossの差が+0.00043（95%区間[−0.00027, +0.00116]）だった。
  これは列の追加による差と同じ大きさである。レース単位のbootstrapの区間は、学習の乱数による揺らぎを含まない。

人間は2026-12-05に、評価期間と採否の手順を次のように決めた。

## Decision

1. **選ぶ期間（Stage A）。** 段階3の改善案は、test 2021〜2025年の年単位foldで比べて選ぶ。
   foldの形はADR-035と同じで、`train_start_year`は2006年、validはtest年の前年とする。
   運用の評価・バックテスト・推定器（ADR-043〜045）のtest 2016〜2025年は変えない。2027年向けの作り直しからは2016〜2026年とする。
2. **確かめる期間（Stage B）。** 2026年は、Stage Aで選んだ候補の最終確認にだけ使う。
   確認は年末の作り直し（ADR-048）で行う。2026年の結果を見てから、候補や基準を変えない。
3. **学習の乱数。** 評価はLightGBMの`seed` 0と1の2回行い、それ以外の設定は同じにする。
   基準は、両方のseedで満たすことを求める。
4. **Stage Aの基準。** 候補と基準のvariantを、同じseedどうしで比べる（候補−基準）。
   値は`model compare-pl-variants`（ADR-052）の、全testレース・校正後・pooledの値を使う。
   - 合格の条件: seed 0と1のどちらでも、次の2つを満たす。
     - 勝者のLog Lossの差の95%区間の上限が0未満である。
     - ADR-052の9指標のどれも、95%区間の下限が0を超えない（有意に悪化しない）。
       9指標は、勝者のLog Loss・多クラスBrier・馬単・馬連・3連単・3連複のLog Loss・1〜3着の段のNLLである。
   - 合格した候補が複数あるときは、勝者のLog Lossの差の点推定を2つのseedで平均し、最も小さい1つを選ぶ。
     合格がなければ、運用は変えない。
   - 平地重賞の部分集合（`jra_flat_graded_stakes_v1`）の値は記録するが、判定には使わない。
5. **Stage Bの基準。** 2026年のtest年だけで、seed 0と1の2回比べる。次の2つを満たせば、選んだ候補を運用に採る。
   - 勝者のLog Lossの差の点推定が、どちらのseedでも0未満である。
   - 9指標のどれも、95%区間の下限が0を超えない。
6. **運用への反映。** Stage Bと運用への反映は、Stage Aに合格した候補があるときだけ、改善案ごとの後続のタスクで行う。
   反映の対象は、最終学習・当日の予測・バックテスト・推定器の設定である。

### Amendment 1: 探索的Stage A（2026-12-09）

- 2026-12-09に人間の承認を受けてこのADRへ追加した（ADRのStatusはAcceptedのまま）。Issue #84、#49、#127。
- 候補の方式・候補の集合・組み合わせる温度の決め方を、test 2021〜2025年の結果（試作や事後の分析を含む）を見て決めた場合、その候補の比較を「探索的Stage A」と呼ぶ。
- 探索的Stage Aの手順・合格の条件・複数の候補からの選び方は、Stage A（Decision 1・3・4）と同じである。
- 探索的Stage Aの95%区間は、方式を選んだことを考慮していない。合格は「Stage Bへ進めてよい」ことだけを意味し、候補の効果の独立した確認にはならない。採否は、2026年のStage B（Decision 5、基準は変えない）だけで決める。
- 探索的Stage Aでは、方式を決めるために見た結果（試した方式、seed、期間、指標）を、そのADRと実験の記録に書く。
- 実装した後の比較は、試作の結果の再現を確かめる役目も持つ。同じseedの試作の値と大きく違えば、判定の前に原因を調べる。

今回の候補（ADR-056 D6）の比較は探索的Stage Aである。

## Rationale

- 2021年以降に市場との差が広がった。最近の5年で選ぶと、運用で使う年に近い条件で改善を比べられる。
  学習は2006年からのままなので、学習の量は運用と同じである。
- 2026年を選択に使わないことで、選んだ後に一度だけ、まだ見ていない期間で確かめられる。
- 学習の乱数の揺らぎは、列の追加の効果と同じ大きさだった。2つのseedの両方で満たすことを求めると、揺らぎだけで合格することが減る。
- 9指標で悪化しないことを求めるのは、単勝だけが良くなり、連勝式や2・3着の段が悪くなる改善を採らないためである。
- 平地重賞はdatamartに入るものが1年あたり約110レースで、5年でも約550レースしかない。区間が広く不安定なので、判定には使わない。
- Stage Bは1年分（datamartのtest年は約3,000レース）で検出力が低いので、人間は「向きと悪化なし」を基準に選んだ。
  点推定の向きは揃えることを求め、有意な改善までは求めない。

## Consequences

### Positive

- 段階3の候補を、同じ期間・同じ基準・同じseedで比べられる。
- 2026年が、選択に使われていない確認の期間として残る。

### Negative

- 評価を2回（seed 0と1）行うので、計測の時間が2倍になる。
- 2021〜2025年は、市場との差が広がったことを見つけた期間である。この期間で選ぶ結果は楽観的になりうる。
- Stage Bは1年分で検出力が低い。小さな悪化を見逃す可能性がある。

### Neutral / Follow-on effects

- 運用の評価・バックテスト・推定器の期間と設定は変わらない。
- 改善案ごとの評価の設定（profile）は、各改善案のADRとタスクで加える。

## Alternatives Considered

### Option A: 運用の評価の期間ごと2021年からに変える

Summary:

運用の評価・バックテスト・推定器のtest期間も2021年からにする。

Advantages:

- 改善案と運用の評価の期間が同じになる。

Disadvantages:

- 推定器（ADR-044・ADR-045）は前の年の結果で年ごとに方法を選ぶので、期間を短くすると選択に使える年が減る。
- 運用の成果物と記録を作り直す必要がある。

Reason not selected:

人間が、期間の変更は精度改善の実験だけとし、運用は2016年からのままにすることを選んだため（2026-12-05）。

### Option B: 2026年も候補の選択に使う

Summary:

2021〜2026年で比べて選ぶ。

Advantages:

- 比べる期間が1年長くなる。

Disadvantages:

- 確認に使える未使用の期間がなくなる。

Reason not selected:

選んだ候補を、選択に使っていない期間で確かめるため。

### Option C: seedを1つだけ使う

Summary:

seed 0の評価だけで判定する。

Advantages:

- 計測の時間が半分になる。

Disadvantages:

- 学習の乱数の揺らぎによる差を、改善と区別できない。

Reason not selected:

seedだけの差が改善案の差と同じ大きさだったため（#83の試行）。

## Implementation Notes

- この手順は、評価の設定とCLIの使い方で実現する。コードの変更はない。
- seed 1は`--override lightgbm.seed=1`で指定する。
- 比較は`model compare-pl-variants`で行う。改善案ごとの比較の設定は、`configs/pl_comparison/`に置く。

## Validation

- 最初の適用は、ADR-055（着順の段ごとの温度）である。結果は[段ごとの温度の比較](../experiments/pl-stage-temperatures.md)に記録した。
  - seed 0とseed 1の差は、どの指標でも小さかった（勝者のLog Lossの差の違いは0.00001）。
  - 3連複のLog Lossが両seedで有意に悪化したため、不合格だった。

## Risks

| Risk | Impact | Mitigation |
| --- | --- | --- |
| 2021〜2025年で選んだ結果が楽観的になる | 運用で効果が出ない候補を採る | 候補はStage Aの前に固定し、2026年のStage Bで確かめる |
| Stage Bの検出力が低い | 小さな悪化を見逃す | 9指標で有意な悪化がないことも求める。運用への反映の後も、翌年の評価で確かめる |
| seedが2つでは揺らぎを十分に測れない | 揺らぎによる合格が残る | 両方のseedで満たすことを求める |

## Security / Privacy Impact

外部への送信、認証情報、個人情報は扱わない。

## Operational Impact

運用の評価・バックテスト・推定器・当日の常駐CLIは変わらない。改善案の計測は、運用の出力とは別の出力名に書く。

## Migration / Rollback

### Migration

なし。

### Rollback

このADRをSupersededにし、新しい手順のADRを作る。

## Documentation Changes

- [x] `docs/experiments/pl-probability-model.md`（段階3の比較の使い方）
- [x] ADR-055

## Follow-up Actions

- [x] ~~#83（PR #119、ADR-051）の採否の基準を、この手順にそろえる（PR #119の中で行う。人間の決定、2026-12-05）。~~
  取り下げ（2026-12-20、人間）。[ADR-051](ADR-051-add-calculated-card-and-history-columns-as-the-default-inputs.md)が、#83の8列をこの手順を経ずに運用の既定にした（Decision History）。
- [ ] #86の計画を、この手順を参照する形に直す。

## Decision History

| Date | Status | Notes |
| --- | --- | --- |
| 2026-12-06 | Accepted | 人間が2026-12-05に決めた段階3の評価期間（test 2021〜2025年）、2026年での確認、seed 0と1、Stage A・Bの基準を記録した |
| 2026-12-09 | Accepted | Amendment 1: 同じtest 2021〜2025年の結果を見て候補を決めた比較を「探索的Stage A」とし、2026年のStage Bだけで採否を決める規則を追加（#84、#49、#127） |
| 2026-12-20 | Accepted | 人間が、#83の8列をこの手順（Stage A・B）を経ずに運用の既定（44列の`all_columns`）にすると決めた（[ADR-051](ADR-051-add-calculated-card-and-history-columns-as-the-default-inputs.md)の決定4・5。このADRの決定6の例外）。ADR-051の後、2027年向けの作り直しで行う2026年のStage Bは、基準も候補も44列で行う（ADR-051の決定8。Stage Aは36列で行った） |
| 2026-12-25 | Accepted | 人が、[ADR-061](ADR-061-choose-bet-types-per-race-with-joint-kelly-on-corrected-expected-value.md)の経路（着順別の確率モデルと確定オッズの予測）を、この手順の例外にすると決めた。Stage A・Bへの合格を買い目の提示の条件にせず、2026年の確認はADR-061の決定3で行う。ほかの改善案の手順は変えない（#142、#143） |
