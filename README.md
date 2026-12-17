# Hazard Map Game QGIS plugin

[ハザードマップゲーム](https://directing-a-map.com/saigai-boueitai/)のデータを作成するためのQGISプラグインです。

- [Manual](https://github.com/0712kazu/HazardMapGame_tool/blob/main/doc/manual/maunal.md)
- [Spec](https://github.com/0712kazu/HazardMapGame_tool/blob/main/doc/spec/spec.md)

このプラグインは<a href="https://creativecommons.org/licenses/by-nc-sa/4.0/deed.ja">CC BY-NC-SA</a>のライセンスの下、自由に利用できます。

## 動作環境

- QGIS 3.44.15 LTR
- Windows 11 / macOS

QGIS 4.xへの対応は検証中です。

## インストール

1. GitHub Releasesから`HazardMapGame_tool.zip`をダウンロードする
2. QGISの「プラグイン」→「プラグインの管理とインストール」を開く
3. 「ZIPからインストール」でダウンロードしたZIPを選択する

ZIPを手動で展開する必要はありません。

## マスターと処理用データ

1. 「マスター保存先」にシームレスデータのフォルダーを指定し、「マスターに取り込む」を押します。既存のマスター名を引き続き使用できます。取り込み履歴やZIPの展開先もマスター側です。
2. 「処理用データ保存先」に別の空のフォルダー、または作成済みの処理用フォルダーを指定します。
3. 「処理用データを作成・更新」を押し、一覧で対象を確認して実行します。取り込み後や保存先変更時に自動作成は行いません。従来の `HMG_cache` は残ります。新しい形式への初回作成が必要です。
4. 通常作業には `index.json` のある処理用フォルダーを指定します。マスターは接続不要です。移動時は `index.json` とサブフォルダーをまとめてコピーしてください。標準地図などのオンライン背景には通信が必要です。

洪水・津波・高潮・土砂災害・土地利用・傾斜度・地震は種類別に20km区画のGeoPackageで保存します（例 `a31/a31_769_213_c.gpkg`）。地すべり・災害危険区域・市区町村はファイル単位で保存します。任意のカスタムGeoPackageは処理用フォルダー直下に別途配置してください。

更新候補は元ファイル名、サイズ、更新日時などから判定します。手動更新時には選択したマスターの全範囲を確認し、変更のない区画を再利用します。更新を行うまで通常作業には前回作成した内容が使われます。処理用データは種類ごとに確定し、中止時は完了した種類までが残ります。作業中は同じ保存先の移動や他の端末からの更新を避けてください。

一覧に記録された必要なファイルが欠けている場合は処理を停止します。再コピーするか、マスターを指定して手動で更新してください。元データが存在しない範囲には区画を作りません。未取得地域と浸水域のない地域は区画の有無だけでは区別できないため、事前にマスターの収録範囲を確認してください。

## 開発用パッケージ作成

```bash
python3 scripts/build_plugin.py
```

`dist/HazardMapGame_tool.zip`が作成されます。ZIPにはQGIS実行時に必要なファイルだけが
含まれ、テスト、仕様書、開発設定は含まれません。

### Authors
- MIERUNE Inc.
- ディレクティングマップ　Directing a Map / product of Tokyo Cartographic Co., Ltd
