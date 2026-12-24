# ArcInfo AML・Perl版のソース

QGISプラグイン導入前の処理を確認するための資料。保管元は `712c_HMG/data`。元の相対パスを `source/` の下に保ち、テキストの文字コードと改行をUTF-8・LFに統一した。原本のSHA-256とバイト数は [収録一覧](source/source-inventory.json) に記録している。

## 主な処理と入口

| 処理 | ソース |
| --- | --- |
| 地域メッシュ索引と広域データ整備 | [lay_all](source/lay_all/)、[hzd_2024](source/hzd_2024/) |
| 案件の用紙枠作成から地図用出力まで | [amls/all_kobetu.aml](source/amls/all_kobetu.aml) |
| 用紙枠に重なる災害データの抽出 | [amls/get_hzd.aml](source/amls/get_hzd.aml) |
| 枠IDの付与、DATの作成、Perlでの採点 | [amls/hzd_score.aml](source/amls/hzd_score.aml)、[amls/hzd_score.pl](source/amls/hzd_score.pl) |
| 災害別得点の合算、総合点の3段階化 | [amls/hzd_score_join.pl](source/amls/hzd_score_join.pl)、[amls/hzd_score_lank.pl](source/amls/hzd_score_lank.pl) |
| 案件別の洪水追加処理と採点方式の旧版 | [tuika_a31](source/tuika_a31/)、[amls_bak](source/amls_bak/) |

2024年の広域洪水処理は、約20m相当の格子を作り、各中心点で最大の浸水値を採用する。その値は面にも引き継ぎ、2次メッシュごとに点と面を別レイヤとして保存する。案件の採点は点を使用する。案件別の追加処理には、別途約10m相当の格子を作る経路がある。[広域処理の格子生成](source/hzd_2024/a31/amls/hzd_a31_m20.pl)・[最大値の採用と保存](source/hzd_2024/a31/amls/hzd_a31_mesh2.aml)・[追加処理の格子生成](source/tuika_a31/c22213-1/amls/hzd_a31_mesh3.pl)

## 処理に付随する設定

| 付属ファイル | 用途 |
| --- | --- |
| [洪水のランク対応表](source/hzd_2024/a31/amls/a31_lank.csv)、[津波の対応表](source/hzd_2024/a40/amls/lank.csv)、[高潮の対応表](source/hzd_2024/a49/amls/lank.csv) | 元の浸水ランク・深さ区分を、旧処理が使う数値に対応させる |
| [洪水画像の配色](source/hzd_2024/a31/amls_img/color.txt) | 洪水画像を出力するときの色を指定 |
| [座標系定義](source/amls/jgd2000.prj) | 出力シェープファイルの座標系を定義。バックアップに付属する定義も同じ相対パスに保管 |
| [採点CSVの列名](source/amls/hzd_hed.csv)、[地図シートのタイトル](source/amls/MXDタイトル.txt)、[MXDの出力設定メモ](source/amls/readme_HMG_MXD.txt) | 採点結果の列と、地図の出力・表示設定を確認 |

AMLが参照するArcInfo INFO形式の `lank.tbl` は、洪水・津波・高潮の実テーブルから値と列定義を抽出して保存した。津波では当時の入力用CSVと保存済みINFOに差がある。[INFOテーブルの実値・列定義と差分](info/)・[旧ツールの実行環境と再利用手順](reproduction.md)

## 当時の完成図面

| 完成PDF | 作成年 | 対象地域 | 収録図面 |
| --- | --- | --- | --- |
| [相模原市立青和学園のハザードマップゲーム](example-outputs/HMG_seiwa_20220307.pdf) | 2022年（3月7日） | 神奈川県相模原市緑区の青根・青野原周辺 | 答え（得点表示）、タイル番号、タイル、標高、谷の5枚 |

出力の見え方を確認するための履歴資料。保管元は `712c_HMG/data/cents/c14151-1/HMG_seiwa_20220307.pdf`。作成日は元PDFのメタデータで確認した。対象地域と授業内容は、[相模原市の発表資料](https://www.city.sagamihara.kanagawa.jp/_res/projects/default_project/_page_/001/024/944/0303/02.pdf)に記載されている。

教材の図面制作・加工は東京カートグラフィック株式会社。公開用PDFでは元の図面を保ち、各ページの外側に背景地図の出典と資料名を追記した。[国土地理院・地理院タイル](https://maps.gsi.go.jp/development/ichiran.html)

## サンプルと収録範囲

[架空の洪水採点サンプル](sample/)は、4マスでAMLとPerlの間の入出力、陸域補正、ランク付けを確認できる。実地の座標や災害データは含まない。

収録対象は、指定フォルダの共通処理、災害別処理、追加処理、バックアップにあるテキスト形式の処理ソース、汎用設定、上記の完成PDF。元データ、元データの一覧、案件固有の入力、作業途中の成果物、ArcInfo Coverage、MXD本体、外部実行ファイルは対象外。ArcInfoでの全工程には、当時の実行環境とソースが参照する入力類が必要になる。共通の `get_hzd.aml` は既定で `hzd_2021` を参照する。2024年の広域整備コードは `hzd_2024` に収録しているため、特定案件の実行版を確認する際はデータ年次も確認する。

履歴資料はQGISプラグインのリリースZIPから除外される。
