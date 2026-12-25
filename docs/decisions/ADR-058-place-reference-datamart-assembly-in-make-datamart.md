# ADR-058: 参考datamartの組立てをmake_datamartに置く

- Status: Accepted
- Date: 2026-12-24
- Decision Owners: Repository maintainers
- Related Issues/PRs: Closes #64, Refs #63, Refs #57
- Supersedes: ADR-029の閉じた数値列一覧と計算契約の所有者（models/dataset）、ADR-034の組立ての置き場所（models/serialization）の部分のみ
- Superseded by: N/A

---

## Context

参考datamart（[ADR-034](ADR-034-build-full-period-reference-feature-datamart.md)、[ADR-036](ADR-036-build-label-free-reference-features-for-unfinished-races.md)）の純粋な組立ては`models/serialization/reference_datamart.py`にあった。組立てが使う閉じた数値列の一覧と計算契約を、[ADR-029](ADR-029-project-calculated-features-into-strict-model-inputs.md)が`models/dataset/calculated.py`に置き、`make_datamart`は`models`をimportできないためである。その結果、datamartを作る処理の主要部分が、datamartを使う側の`models`にあった。

一方、`models/dataset/calculated.py`がimportするのは`make_features`だけである。列の一覧は、21群の計算器の出力のうち、datamartとprepared JSONへ数値として公開するものの名前・意味・単位を定める。計算契約は、その計算の設定・版・列の順序を固定する。モデルが実際に使う列は、この一覧の中から設定の`selected_columns`とvariantの`excluded_columns`で選ぶ。

---

## Decision

1. 閉じた数値列の一覧（`NumericColumn`・`closed_numeric_columns`・`resolve_numeric_column`）と計算契約（`CalculationContract`）は、`make_features/calculation_contract.py`が所有する。
2. 参考規則の保証区分（`REFERENCE_LABEL_ASSURANCE`・`reference_assurance`）は、規則そのものを持つ`make_features/reference_rules.py`が所有する。
3. 参考datamartの組立て（`ReferenceDatamartBuilder`、`PreparedTargets`、対象日の行・予定・出馬表のまとめ）は、`make_datamart/reference_builder.py`が所有する。I/Oは持たない。ファイル契約は、これまでどおり`make_datamart/tables/reference.py`が所有する。
4. 一覧に承認する列とその決め方（ADR-029の文字列・真偽値・当該結果の拒否、[ADR-051](ADR-051-add-calculated-card-and-history-columns-as-the-default-inputs.md)の44列と、一覧の全列を使う`all_columns`）は変えない。変わるのは所有するパッケージだけである。
5. 旧モジュールに別名や再公開は残さない。
6. 計算、保存形式、`manifest.json`の内容（`provenance`を除く）、CLIの振る舞いは変えない。

[ADR-057](ADR-057-enforce-import-directions-between-packages.md)が許可するimportの向きは変えない。同ADRのConsequencesは#64で表の改訂が要ると見込んでいたが、契約を`make_features`へ移すので要らない。過去のADRの本文にある旧パスは、当時の記録として残す。

---

## Rationale

契約を、それが記述する計算の側に置けば、`make_datamart`は今許可されている`make_features`への依存だけで組立てを持てる。新しい向きを許可せずに、名前と責務が一致する。

---

## Consequences

- 参考datamartの組立ては`make_features`と`make_datamart`で閉じ、`models`に依存しない。prepared JSONの作成と再検証は、これまでどおり`models/serialization/reference.py`に残る。
- 閉じた数値列を加える変更は、`models`ではなく`make_features`の変更になる。一覧の全列が`all_columns`の入力になるので、列を加える変更がモデルの既定の入力を変えることは、これまでと同じである。
- `source_sha256`が変わるが、計算の結果は変わらない。

---

## Alternatives Considered

- `make_datamart`から`models`へのimportを許可する: 移すファイルは少ないが、datamartが、それを使うモデルに依存する。以後`models`から`make_datamart`をimportすると循環する。
- 列と計算契約を`models/dataset`に残し、検証済みの1つの組として組立てへ渡す: 組立ては計算の設定も受け取るので、契約と設定の一致を確かめる必要がある。そのための設定の正規化は計算契約の側にあり、`make_datamart`からは使えない。組立てを作るCLIの3つのコマンドと、組立ての公開の引数も変わり、移動だけの変更ではなくなる。
- 組立てを`make_features`に置く: 保留・ラベル・manifestというdatamartの内容を、特徴量の計算のパッケージが持つことになる。
- 移さない: 当日予測の拡張のたびに、名前の合わない場所の処理が増える。

---

## Validation

- 移動の前後で、import以外の構文木が同じであることを確かめる。
- 固定snapshotからの構築で、ラベルあり・なしの両方の出力が、移動の前後で`provenance`を除いて一致することを確かめる。
- importの向きは`src/tests/integration/test_import_directions.py`が検査する。

---

## Security / Privacy Impact

セキュリティやプライバシーへの重大な影響はない。

---

## Operational Impact

CLI、設定、成果物の形式は変わらず、既存の成果物はそのまま読める。

---

## Migration / Rollback

### Migration

不要。

### Rollback

移動を取り消すPRを作る。成果物の作り直しは要らない。

---

## Decision History

| Date | Status | Notes |
| --- | --- | --- |
| 2026-12-24 | Accepted | 計算契約をmake_featuresへ、参考datamartの組立てをmake_datamartへ移すことを決定 |
