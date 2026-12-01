# ADR-053: バックテストの金額配分に同時ケリーを加える

- Status: Accepted
- Date: 2026-12-01
- Decision Owners: Repository maintainers
- Related Issues/PRs: Closes #123、Refs #57
- Supersedes: N/A
- Superseded by: N/A

---

## Context

ADR-043の購入方策は、同じレースの単勝・複勝の候補を1点ずつ独立にケリーで張る。候補の集合と確率・オッズの推定、
1レースと暦年の上限、精算は固定されているが、同じレースの結果で複数の買い目が同時に的中し得る関係は金額の計算に入れていない。
特に同じ馬の単勝と複勝は同じ結果で同時に的中し、同じレースの別の馬の単勝は同時には的中しないが、独立の計算はこの重なりを
考えずにそれぞれの割合を決める。

同じレースの着順の同時分布を使って期待対数資産を最大にする金額配分を、現在の独立の方策と比較する選択肢としてバックテストに加える。
これは計測のための選択肢であり、当日の購入案や実際の購入方策を変更する決定ではない。`model fit-betting-estimator`は、
当日の購入案が独立の方策を使うため、同時ケリーのreportを入力にしてはならない。

## Decision

### `sizing`の設定

バックテスト設定とreportの`config`に、任意の最上位キー`sizing`を加える。値は`independent`または`joint`とする。
キーがない場合は`independent`とみなし、既存の設定・reportと既定の出力を受け付ける。`configs/betting_backtest/measure.yaml`には
キーを加えず、同時ケリーの計測は`--override +sizing=joint`で指定する。
`ev_betting_backtest`の`format_version`は2のままとし、reportの`config`には指定した設定の写しを記録する。

`joint`を指定したバックテストでは、方法の選択、候補の選び方、確率とオッズの補正、1/4ケリーの係数、資金、上限、100円単位、
精算を変更しない。方法を年ごとに選んだ後、各レースの候補の金額だけを同時ケリーで配分する。

### 同時ケリーの定義

1レースの候補集合を`E`とする。`E`には、`R = P × Ô ≥ 1.10`かつ`Ô > 1`の候補をすべて含める。独立の計算で要求額が0円になる
候補も含め、`E`が空なら`no_eligible_bet`とする。

結果を`o = (a, b, c)`（1〜3着の馬番、すべて異なる）とし、確率を`π(o)`とする。`π`はレースの最終的な勝率
（`method_probabilities`の勝率）の対数を強さとして`top3_order_probabilities`で求める。勝率0の馬は3着以内に入らないものとして
除外する。出走馬が3頭未満、または勝率が0でない馬が3頭未満なら例外とする。

`π`は`RaceOutcomeDistribution`で渡す。この型は馬番の並び、`trifecta`、複勝の上位数2または3を持つ。馬番の重複・不正、
配列の形の不一致、NaN・負の値、確率の和が1から`1e-9`を超えて外れること、同じ馬を含む順序への正の確率、上位数が2・3以外で
あることを拒否する。

買い目`x`の結果`o`での受取倍率を`X_x(o)`とする。的中時は`Ô_x`、外れ時は0であり、単勝は`a`が馬番なら的中する。
複勝は頭数8以上なら`{a, b, c}`、5〜7なら`{a, b}`に馬番があれば的中する。

現金も資産に含め、現金の重みを`w_0`、買い目の重みを`f_x`として、すべての重みを0以上、`w_0 + Σ f_x = 1`とする。
結果`o`での資産を

`W(o) = w_0 + Σ_x f_x X_x(o)`

とし、次を最大化する。

`G = Σ_o π(o) · log W(o)`

最適性はKKT条件で検査する。資産`i`の勾配を

`g_i = Σ_o π(o) X_i(o) / W(o)`

とする（現金はすべての結果で`X = 1`）。重みが正の資産は`|g_i − 1| ≤ 1e-9`、重みが0の資産は`g_i ≤ 1 + 1e-9`を満たす。
現金の重みが0になる解もこの条件で扱う。

解法は依存を増やさず、全資産に等しい重みからCoverの乗法更新`w_i ← w_i · g_i`を行う。最大100,000回でKKTを満たすまで
反復し、重みが`1e-12`未満の資産（現金を含む）を0とみなして残りを正規化する。収束せずKKTを満たさない場合は例外とする。

`π`から求めた各馬の勝率・2着以内・3着以内の確率（勝率0で除外した馬は0）は、候補の`probability`（単勝は勝率、複勝は頭数の
規則で選んだ確率）と`1e-6`以内で一致しなければ例外とする。これにより、候補と同時分布の入力が異なる確率体系で作られていないことを検査する。

### 金額と永続化

買い目`x`の同時ケリーの割合を`f_x`とし、要求額を

`floor100(kelly_fraction × f_x × bankroll)`

で求める。0円の買い目は除く。レースと年の上限、比例縮小、`purchased`・`no_eligible_bet`・`budget_exhausted`の判定は
`decide_races`の独立の方策と同じにする。

`Bet.kelly_fraction`と`expected_return`は`sizing`によらず意味を変えない。前者は従来の独立のケリーの比
`f = (R − 1) / (Ô − 1)`、後者は`R = P × Ô`を保持する。同時ケリーの割合は`bets.parquet`に保存せず、要求額にだけ反映する。

運用の`model propose-bets-live`は独立の方策を使い続ける。`model fit-betting-estimator`は、reportの`config.sizing`が
`joint`なら出力を作らず拒否し、`sizing`がない既存のreportまたは`independent`のreportは従来どおり受け付ける。

## Rationale

- 現金を含む資産全体の期待対数資産を最大化することで、同じレースの買い目間の結果の関係を金額配分に反映できる。
- `RaceOutcomeDistribution`と周辺確率の一致を検査するため、単勝・複勝の候補と着順分布の不整合を計測前に検出できる。
- `sizing`を省略可能にし、既定値と`bets.parquet`の列の意味を変えないことで、ADR-043・ADR-044の既存の計測と成果物を保つ。
- 当日の購入案を独立のままにし、`fit-betting-estimator`で`joint`を拒否することで、計測段階の比較を運用へ暗黙に持ち込まない。

## Consequences

### Positive

- 同じ候補を独立に張る場合と、同時分布を考慮して配分する場合を同じバックテストで比較できる。
- 同じ馬の単勝・複勝や、同じレースの相互排他的な単勝の関係を、要求額の配分に反映できる。
- 既定のバックテスト、当日の推定器、購入案、永続化された買い目の列の意味を維持できる。

### Negative

- レースごとの最適化とKKT検査が加わるため、`joint`の計測は独立より時間がかかる。
- 同時ケリーは確率とオッズの推定が正しいことを前提とし、推定誤差がある場合は独立より金額が集中することがある。
- 複勝の`Ô`はADR-042の補正による確定オッズの推定値で、同着・返還・払戻の分布を新たに扱うものではない。

### Neutral / Follow-on effects

- 2016〜2025年の結果は方策の設計と方法の選択に使った期間の測定であり、同時ケリーの当日の採用判断は別途行う。
- 同時ケリーの実測結果と実行時間は、`docs/experiments/ev-betting-backtest.md`に記録する。

## Alternatives Considered

### Option A: 独立ケリーだけを使い続ける

Summary: ADR-043の各買い目を独立に計算する。

Advantages: 現行の計算が単純で、同じ結果をそのまま再現できる。

Disadvantages: 同じレースの結果の関係を金額配分に反映できない。

Reason not selected: 独立を既定の運用方策として残したうえで、比較用の計測を可能にする必要がある。

### Option B: 当日の購入案にも同時ケリーを使う

Summary: バックテストだけでなく`model fit-betting-estimator`と当日の購入案にも同時ケリーを適用する。

Advantages: 計測した金額配分をそのまま当日に利用できる。

Disadvantages: 回収率の改善を示していない計測の選択肢を、別の人間の判断なしに運用へ広げる。

Reason not selected: 今回は測定だけを対象とし、当日の運用は独立のままとする。

## Implementation Notes

- `models/betting/joint_kelly.py`は、I/Oなしで1レースの結果分布・確率・買い目の受取から割合を求め、KKTを検査する。NumPyだけを使う。
- `models/betting/policy.py`は`sizing`とレースごとの`RaceOutcomeDistribution`を受け、既定の`independent`と`joint`を分ける。
- `models/experiments/betting_backtest.py`は`joint`のとき方法ごとの最終的な勝率から分布を作り、方策へ渡す。
- `configuration/betting_backtest.py`とCLIは`sizing`を検査・記録し、`fit-betting-estimator`は`joint`を拒否する。

## Validation

実データの比較では、`output/ev-betting-backtest-2016-2025-sizing-independent`と
`output/ev-betting-backtest-2016-2025-sizing-joint`を、`output/pl-evaluation-2016-2025-graded-final3`に基づいて評価した。
省略時のreportは`output/ev-betting-estimates-2016-2025-r6`と、`all_test_years`・`years`・`methods`・`selection`・`counts`・
`policy`、`bets.parquet`、`races.parquet`が一致した。

| `sizing` | 回収率 [95%区間] | 購入額 | 受取額 | 収支 | 購入レース | 的中レース | 最大ドローダウン | 最大連敗 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `independent` | 0.8539 [0.688, 1.036] | 475,200 | 405,760 | -69,440 | 331 | 73 | 34,310 | 16 |
| `joint` | 0.8482 [0.685, 1.016] | 489,000 | 414,760 | -74,240 | 333 | 74 | 33,750 | 16 |

単勝の買い目数・的中数・購入額・回収率は`independent`が601 / 21 / 111,700 / 1.0174、`joint`が624 / 21 / 122,500 / 0.9541、
複勝は`independent`が220 / 64 / 363,500 / 0.8036、`joint`が223 / 64 / 366,500 / 0.8128だった。比較の全結果は実験記録に置く。

## Risks

| Risk | Impact | Mitigation |
| --- | --- | --- |
| 推定された確率・オッズの誤差 | 同時ケリーが誤った買い目へ金額を集中する | 候補と`π`の周辺確率の一致を`1e-6`で検査し、結果を独立と比較する |
| 乗法更新の収束遅延 | 計測が長時間化する、または結果を得られない | 最大100,000回、`1e-12`の除外閾値、KKT検査、未収束時の例外を固定する |
| 計測結果の運用への誤適用 | 改善を確かめていない配分で購入案を作る | 運用は独立のままとし、`fit-betting-estimator`が`joint`を拒否する |

## Security / Privacy Impact

外部への送信、認証情報、個人情報は扱わない。新しい依存関係は加えない。

## Operational Impact

既定のバックテストと当日の購入案の動作は変わらない。`joint`を指定したバックテストだけ、同時分布の構築と最適化のために所要時間が増える。

## Migration / Rollback

### Migration

なし。既存の設定では`sizing`を省略でき、既存のreportと出力形式をそのまま使える。

### Rollback

`joint`を指定したバックテストを実行せず、`sizing`の処理と`joint_kelly.py`を削除すれば、既定の独立の計測へ戻る。

## Documentation Changes

- [x] `README.md`
- [x] `ARCHITECTURE.md`
- [x] `docs/experiments/ev-betting-backtest.md`
- [x] ADR-043・ADR-044・ADR-045のDecision History

## Follow-up Actions

なし。2016〜2025年の比較で回収率の改善は見られなかった。当日の購入案への採用を検討するときは、新しいIssueとADRで扱う。

## Decision History

| Date | Status | Notes |
| --- | --- | --- |
| 2026-12-01 | Accepted | GATE 1で人間が、同時ケリーをバックテストの任意の金額配分として加え、運用は独立のままとすることを決めた。実データで比較し、全test年の回収率0.848（独立0.854）を記録した |
