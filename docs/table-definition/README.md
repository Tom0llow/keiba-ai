# `data/processed` テーブル定義書

2026-10-20時点の`data/raw/race.db`と`data/processed/CURRENT`が指すsnapshotの実体を照合した物理定義。
snapshot IDは`098ce3f4b5d7480282269218d80cef05`。39表、7,979列、251,654,382行、Parquet合計12,721,941,245 byte。
論理名、業務上の項目意味、品質基準は未承認のため、物理名から推測していない。

設定の現在の配置は`configs/data.toml`である（[ADR-026](../decisions/ADR-026-rename-configs-and-classify-tests.md)）。
以下は今回の現物再照合結果。過去の日付付きアセスメント・処理記録は履歴として保持する。

## データ経路と変換規則

| 段階 | 実体・状態 |
| --- | --- |
| source | To confirm（取得元、原本の版、取得条件）。 |
| raw | `data/raw/race.db`。39表の取得・アーカイブ・staging表を含む。 |
| processed | `data/processed/snapshots/098ce3f4b5d7480282269218d80cef05/`。rawの全ユーザー表を同名で1対1に保存。`CURRENT`が公開対象を選ぶ。 |
| realtime processed | `data/processed/realtime/<race-id>/`。今回の評価対象外。 |
| datamart | `src/make_datamart/`とCLIは実装済み。`datamart build`の入力は正規化済み特徴量中間Parquet。ADR-034の`datamart build-reference`は、固定snapshotのRA/SE/O1/O2/HC/WC/UMから参考特徴量datamartを作る（[構築と計測](../experiments/reference-feature-datamart.md)）。ADR-036の`datamart build-reference-prediction`は、学習用datamartに固定して、結果のない対象日1日のラベルなしの特徴量を作る（[構築と計測](../experiments/reference-prediction-features.md)）。ADR-037で予測の形式はformat_version 2になり、manifestに市場の出典`market_source`を持つ。`datamart build-reference-prediction-live`は、同じ形式の1レース分の出力をレースごとに作る。ADR-060の`datamart build-asof`は、同じ7表から着順別モデルの入力を、確定オッズの4表と`NL_HR_PAY`から組合せの結果を作る（形式`asof_history_datamart`、format_version 3。[列と保存形式](../asof-history-features.md)）。 |

`configs/data.toml`が入力と出力のルートを定める。`src/main.py preprocess rebuild`は、rawの全ユーザー表を一貫したread-only snapshotからバッチ出力し、全表の検証後に`CURRENT`を切り替える。
列名・列順を維持し、SQLiteの文字列値と`NULL`をParquetの`string`/`NULL`として保存する。空白・日付風の値を置換せず、行の除外、結合、重複除去、集計、日時解析、欠損補完は行わない。

## 表一覧

行数・列数・サイズは2026-10-20のsnapshot Parquetメタデータとファイルから取得した。raw側の主キーは参考情報であり、Parquet側の制約ではない。

| 表 | 行数 | 列数 | サイズ (byte) | raw側の宣言主キー |
| --- | ---: | ---: | ---: | --- |
| [ARCHIVE_O1_ODDS_TANFUKUWAKU](ARCHIVE_O1_ODDS_TANFUKUWAKU.md) | 10,577,423 | 323 | 2,552,696,952 | 宣言なし |
| [ARCHIVE_O2_ODDS_UMAREN](ARCHIVE_O2_ODDS_UMAREN.md) | 10,552,822 | 473 | 6,545,473,569 | 宣言なし |
| [NL_BN_BANUSI](NL_BN_BANUSI.md) | 8,762 | 27 | 732,599 | `BanusiCode` |
| [NL_BR_BREEDER](NL_BR_BREEDER.md) | 10,769 | 27 | 790,831 | `BreederCode` |
| [NL_BT_KEITO](NL_BT_KEITO.md) | 92 | 7 | 119,282 | `HansyokuNum` |
| [NL_CH_CHOKYOSI](NL_CH_CHOKYOSI.md) | 1,477 | 576 | 673,948 | `ChokyosiCode` |
| [NL_CK_BanusiChaku](NL_CK_BanusiChaku.md) | 1,120,403 | 29 | 34,825,896 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum`, `UmaChakuKettoNum`, `BanusiChakuIdx` |
| [NL_CK_BreederChaku](NL_CK_BreederChaku.md) | 1,120,403 | 29 | 33,803,014 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum`, `UmaChakuKettoNum`, `BreederChakuIdx` |
| [NL_CK_CHAKU](NL_CK_CHAKU.md) | 1,120,403 | 436 | 129,879,221 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum`, `UmaChakuKettoNum` |
| [NL_CK_ChokyoChaku](NL_CK_ChokyoChaku.md) | 1,120,403 | 632 | 477,948,602 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum`, `UmaChakuKettoNum`, `ChokyoChakuIdx` |
| [NL_CK_KisyuChaku](NL_CK_KisyuChaku.md) | 1,120,403 | 632 | 461,241,833 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum`, `UmaChakuKettoNum`, `KisyuChakuIdx` |
| [NL_CS_COURSE](NL_CS_COURSE.md) | 119 | 8 | 107,693 | `JyoCD`, `Kyori`, `TrackCD`, `KaishuDate` |
| [NL_DM_INFO](NL_DM_INFO.md) | 85,378 | 82 | 7,876,113 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum` |
| [NL_HC_HANRO](NL_HC_HANRO.md) | 11,957,829 | 14 | 120,177,292 | `TresenKubun`, `ChokyoDate`, `ChokyoTime`, `KettoNum` |
| [NL_HN_HANSYOKU](NL_HN_HANSYOKU.md) | 161,995 | 19 | 8,371,929 | `HansyokuNum` |
| [NL_HR_PAY](NL_HR_PAY.md) | 139,833 | 199 | 6,823,421 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum` |
| [NL_HS_SALE](NL_HS_SALE.md) | 55,360 | 14 | 958,451 | `KettoNum`, `SaleCode`, `FromDate` |
| [NL_HY_BAMEIORIGIN](NL_HY_BAMEIORIGIN.md) | 179,278 | 6 | 7,004,394 | `KettoNum` |
| [NL_JG_JOGAIBA](NL_JG_JOGAIBA.md) | 839,602 | 14 | 6,424,086 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum`, `KettoNum`, `ShutsubaTohyoJun` |
| [NL_KS_KISYU](NL_KS_KISYU.md) | 1,566 | 621 | 818,581 | `KisyuCode` |
| [NL_O1_ODDS_TANFUKUWAKU](NL_O1_ODDS_TANFUKUWAKU.md) | 115,228 | 323 | 38,800,698 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum` |
| [NL_O2_ODDS_UMAREN](NL_O2_ODDS_UMAREN.md) | 112,565 | 473 | 92,639,430 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum` |
| [NL_O3_ODDS_WIDE](NL_O3_ODDS_WIDE.md) | 92,326 | 626 | 118,827,308 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum` |
| [NL_O4_ODDS_UMATAN](NL_O4_ODDS_UMATAN.md) | 83,985 | 932 | 170,662,322 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum` |
| [NL_O5_ODDS_SANREN](NL_O5_ODDS_SANREN.md) | 84,009 | 14 | 842,629 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum` |
| [NL_O5_OddsSanrenInfo](NL_O5_OddsSanrenInfo.md) | 35,311,083 | 10 | 243,222,473 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum`, `OddsSanrenInfoIdx` |
| [NL_O6_ODDS_SANRENTAN](NL_O6_ODDS_SANRENTAN.md) | 67,533 | 14 | 690,974 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum` |
| [NL_O6_OddsSanrentanInfo](NL_O6_OddsSanrentanInfo.md) | 170,970,762 | 10 | 1,419,781,599 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum`, `OddsSanrentanInfoIdx` |
| [NL_RA_RACE](NL_RA_RACE.md) | 242,535 | 110 | 20,710,667 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum` |
| [NL_RC_RECORD](NL_RC_RECORD.md) | 2,151 | 48 | 116,799 | `RecInfoKubun`, `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum`, `TokuNum`, `SyubetuCD`, `Kyori`, `TrackCD` |
| [NL_SE_RACE_UMA](NL_SE_RACE_UMA.md) | 2,899,729 | 73 | 138,327,742 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum`, `KettoNum` |
| [NL_SK_SANKU](NL_SK_SANKU.md) | 427,328 | 26 | 15,344,298 | `KettoNum` |
| [NL_TM_INFO](NL_TM_INFO.md) | 54,909 | 46 | 1,489,688 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum` |
| [NL_UM_UMA](NL_UM_UMA.md) | 215,202 | 227 | 46,252,132 | `KettoNum` |
| [NL_WC_WOOD](NL_WC_WOOD.md) | 784,552 | 29 | 16,956,890 | `TresenKubun`, `ChokyoDate`, `ChokyoTime`, `KettoNum` |
| [NL_YS_SCHEDULE](NL_YS_SCHEDULE.md) | 7,526 | 45 | 93,864 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji` |
| [RT_O1_ODDS_TANFUKUWAKU](RT_O1_ODDS_TANFUKUWAKU.md) | 0 | 323 | 37,960 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum`, `HappyoTime` |
| [RT_O2_ODDS_UMAREN](RT_O2_ODDS_UMAREN.md) | 0 | 473 | 54,893 | `idYear`, `idMonthDay`, `idJyoCD`, `idKaiji`, `idNichiji`, `idRaceNum`, `HappyoTime` |
| [SY_PROC_FILES](SY_PROC_FILES.md) | 8,639 | 9 | 341,172 | `FileName` |
| **合計** | **251,654,382** | **7,979** | **12,721,941,245** | — |

## 計画（未生成）の表

[ADR-032](../decisions/ADR-032-capture-race-day-odds-for-all-bet-types.md)の`race-day-odds`が最初の取得でraw DBに作成する表である。
2026-11-08時点のraw/CURRENTには存在しない。生成後に実際のschemaと照合する。

| 表 | 内容 |
| --- | --- |
| `ARCHIVE_CAPTURE_O1_ODDS_TANFUKUWAKU` | `RT_O1_ODDS_TANFUKUWAKU`と同じ列（`0B31`） |
| `ARCHIVE_CAPTURE_O2_ODDS_UMAREN` | `RT_O2_ODDS_UMAREN`と同じ列（`0B32`） |
| `ARCHIVE_CAPTURE_O3_ODDS_WIDE` | `RT_O3_ODDS_WIDE`と同じ列（`0B33`） |
| `ARCHIVE_CAPTURE_O4_ODDS_UMATAN` | `RT_O4_ODDS_UMATAN`と同じ列（`0B34`） |
| `ARCHIVE_CAPTURE_O5_ODDS_SANREN` | `RT_O5_ODDS_SANREN`と同じ列（`0B35`の親表） |
| [ARCHIVE_CAPTURE_O5_OddsSanrenInfo](ARCHIVE_CAPTURE_O5_OddsSanrenInfo.md) | `0B35`の子表＋親の`headDataKubun`/`HappyoTime` |
| `ARCHIVE_CAPTURE_O6_ODDS_SANRENTAN` | `RT_O6_ODDS_SANRENTAN`と同じ列（`0B36`の親表） |
| [ARCHIVE_CAPTURE_O6_OddsSanrentanInfo](ARCHIVE_CAPTURE_O6_OddsSanrentanInfo.md) | `0B36`の子表＋親の`headDataKubun`/`HappyoTime` |
| [ARCHIVE_CAPTURE_LOG](ARCHIVE_CAPTURE_LOG.md) | 取得×DataSpecごとの取得記録。ADR-032 Amendment 2の予測用の取得（0B41/0B42）の行も含む |
| [ARCHIVE_TC_INFO](ARCHIVE_TC_INFO.md) | `0B14`の発走時刻変更（`RT_TC_INFO`）の行を、TC確認のたびに重複なく蓄積する表（ADR-049） |
| [ARCHIVE_TC_CHECK_LOG](ARCHIVE_TC_CHECK_LOG.md) | `race-day-odds`のTC確認（`0B14`）ごとの結果の記録（ADR-049） |

`RT_O3_ODDS_WIDE`〜`RT_O6_OddsSanrentanInfo`のstaging表は、2026-11-08の事前確認でraw DBに作成された。
上の表一覧の39表は2026-10-20時点の照合であり、これらのstaging表を含まない。
単一表・親表のarchiveの列の意味は、対応する`NL_O1_ODDS_TANFUKUWAKU`〜`NL_O6_ODDS_SANRENTAN`の定義を参照する。

予測用の取得（0B41/0B42）の時系列は、`ARCHIVE_CAPTURE_*`ではなく既存の`ARCHIVE_O1_ODDS_TANFUKUWAKU`/`ARCHIVE_O2_ODDS_UMAREN`へ保存する。その取得記録では、`HappyoTime`は保存したstagingの行のうち`headDataKubun="1"`の`HappyoTime`の最大値、`headDataKubun`はその行があれば`"1"`である。
レース別のParquet（`data/processed/realtime/<race-id>/versions/<id>/`）は、`ARCHIVE_O1_ODDS_TANFUKUWAKU`・`ARCHIVE_O2_ODDS_UMAREN`と、raw DBに取得記録があれば同じレースの`ARCHIVE_CAPTURE_LOG`の行を持つ（全列nullable string）。

## 物理スキーマの照合

| 確認項目 | 結果 |
| --- | --- |
| 表・ファイル | SQLiteの通常表39件とsnapshot Parquet39件が同名で対応し、過不足なし。 |
| 列 | 7,979列すべてで名前・順序が一致。 |
| 型 | SQLite宣言は`TEXT`7,976列、`DATETIME`3列。Parquetは全列`string`。 |
| NULL許容 | Parquetは全7,979列がNULL許容。rawの明示NOT NULL182列もParquetでは強制しない。 |
| キー | SQLiteの主キー列は183列。ParquetファイルはPK/FK/CHECK/既定値を強制しない。 |
| 行数 | raw-to-Parquet処理の表別行数検証とsnapshotメタデータが一致し、合計251,654,382行。 |
| 値 | 文字列/NULL以外の実値は変換境界で停止する。先頭最大1,000行/表、計35,211行でraw・現行版・試行保存値が一致。全セルの独立比較は未実施。 |

## 未確定事項

`To confirm`は確認済み事実ではない。以下は業務責任者・データ提供元・運用責任者・セキュリティ責任者への確認事項である。

| 対象 | 確認する質問 |
| --- | --- |
| 取得元・利用条件・所有者 | 正式な提供元、原本の版、利用権限、各表の管理責任者は誰か。 |
| 表の論理名・目的・粒度・利用先 | 各表は何を1行として表し、何に使用し、どこへ提供するか。 |
| 各列の論理名・意味・単位・コード値・長さ | 各物理列の正式名称、意味、許容値、長さ、空白/ゼロ日付の扱いは何か。 |
| 更新・保持 | 取得と再変換の頻度、提供期限、snapshotとrawの保持・更新方法は何か。 |
| キー・関係・品質規則 | 宣言主キーが業務キーか、表間関係が必須か、欠損・重複・妥当性の合格基準は何か。 |
| 機微区分・アクセス権 | 各表・列の機微区分と必要なアクセス制御は何か。 |

## 根拠と制限

- 実物: `data/raw/race.db`の`sqlite_schema`/`PRAGMA table_info`、`data/processed/CURRENT`、snapshot Parquetのメタデータ。データの値は定義書に掲載しない。
- 実装・設定: `configs/data.toml`、`src/main.py`、`src/data/loader/read_sqlite.py`、`src/data/preprocessor/sqlite_to_arrow.py`、`src/data/storage/snapshot_builder.py`。
- 再作成日: 2026-10-20。既存の平置き`data/processed/*.parquet`はレガシー成果物として上書きせず、今回の定義書はCURRENTのsnapshotを対象とした。
- 業務仕様書、提供元の仕様、所有者への確認は得られていない。業務上の型・意味・必須性・品質合否は定義していない。

## 今回の独立再生成

[アセスメント](../data-assessment/race-db-2026-10-20.md)と[前処理記録](../data-preprocessing/race-parquet-2026-10-20.md)を参照する。新規出力は`output/data-assessment-2026-10-20/full-processed/snapshots/cb9f958f118944a9bf4809791b5e37a8/`、251,654,382行、12,721,941,245 byte。全39表の件数・全列スキーマがrawと一致した。上記39表の個別定義は既存CURRENTの公開版を対象としており、再生成によって既存公開先は切り替わっていない。
