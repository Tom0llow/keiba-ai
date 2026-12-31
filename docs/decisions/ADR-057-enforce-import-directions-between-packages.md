# ADR-057: パッケージ間のimportの向きをテストで強制する

- Status: Accepted
- Date: 2026-12-24
- Decision Owners: Repository maintainers
- Related Issues/PRs: Closes #63, Refs #64, Refs #57
- Supersedes: N/A
- Superseded by: N/A

---

## Context

パッケージ間のimportの向きは文章だけで定め、検査はレビューに頼っている。エージェントの実装が規則から外れても機械的には止まらない。2026-12-24時点の本体コードに例外はなく、費用なしで固定できる。

---

## Decision

次の表を、`src/`直下のパッケージ間で許可するimportの向きとする。

| パッケージ | importしてよいパッケージ |
| --- | --- |
| `domain` | なし |
| `configuration` | なし |
| `data` | `configuration`、`domain` |
| `jra_van_retriever` | `configuration`、`domain` |
| `make_features` | `configuration`、`data` |
| `make_datamart` | `data`、`make_features` |
| `models` | `configuration`、`data`、`make_features` |
| `cli` | `configuration`、`data`、`domain`、`jra_van_retriever`、`make_datamart`、`make_features`、`models` |
| `main` | `cli` |

- 同じパッケージの中のimportは対象外とする。
- `tests`はどのパッケージからもimportしてはならない。`src/tests/`自身は検査の対象外とする。
- `typer`をimportしてよいのは`cli`と`main`だけとする。
- 関数の中と`TYPE_CHECKING`の中のimportにも、同じ一覧を適用する。

`src/tests/integration/test_import_directions.py`がこの規則を強制する。向きまたは`src/`直下のパッケージを加える変更では、このADRのAmendment、`ARCHITECTURE.md`の表、テストの一覧を同じPRで更新する。許可を加えても循環させない。パッケージの内側の境界は`docs/rules/architecture.md`に残す。

---

## Amendment 1: 購入のパッケージを加える（2026-12-29）

[ADR-065](ADR-065-buy-decided-bets-on-soku-pat-from-this-pc.md)により、`src/`直下に`purchasing`を加える。

| パッケージ | importしてよいパッケージ |
| --- | --- |
| `purchasing` | `data`、`models` |

`purchasing`をimportしてよいのは`cli`だけとする。`models`は`purchasing`をimportしない。購入は、台帳の形式と上限の値を`models`から使い、確率や購入案の計算を行わない。

---

## Rationale

今ある向きだけを許可し、必要になった時点で人のレビューを通して広げる。関数の中と`TYPE_CHECKING`の中のimportも設計上の依存なので、同じ扱いにする。

---

## Consequences

逸脱はCIの`Test`で止まる。正当な新しい向きにも、ADR・文書・テストの3か所の変更が要る。文字列による動的なimportは検出しない。#64で組立てを移すときは、表の改訂が要る。

---

## Alternatives Considered

- import-linter: 依存の追加に見合わない。
- 層の番号による規則: `make_datamart`と`models`のような、互いにimportしない同じ高さの組を表しにくい。
- レビューだけの継続: 逸脱を機械的に止められない。
- Hexagonal Architectureへの全面的な再編: `docs/rules/architecture.md` 2節により、現在の要件がない。

---

## Validation

本体の走査、合成したソースでの検出のテスト、一覧の循環の検査を行う。

---

## Security / Privacy Impact

セキュリティやプライバシーへの重大な影響はない。

---

## Operational Impact

運用への重大な影響はない。

---

## Migration / Rollback

### Migration

不要。

### Rollback

テストとADRを取り消すPRを作る。

---

## Decision History

| Date | Status | Notes |
| --- | --- | --- |
| 2026-12-24 | Accepted | パッケージ間のimportの向きを定め、テストで強制することを決定 |
| 2026-12-24 | Accepted | #64の移動は、[ADR-058](ADR-058-place-reference-datamart-assembly-in-make-datamart.md)で計算契約を`make_features`へ移して行い、許可する向きの表は変えなかった |
| 2026-12-29 | Accepted | Amendment 1: [ADR-065](ADR-065-buy-decided-bets-on-soku-pat-from-this-pc.md)の`purchasing`を加え、`cli`からのimportを許可した |
