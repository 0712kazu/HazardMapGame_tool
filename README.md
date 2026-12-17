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

## 区画キャッシュの保存先

画面上部の「キャッシュ保存先」で既存のフォルダーを選ぶと、その中の `HMG_cache` に洪水・津波・高潮・土砂災害・土地利用の処理用区画を保存します。設定はQGISのプロファイルごとに記憶します。外付けドライブを使う場合は、処理中も接続を維持してください。

空欄ではシームレスデータフォルダー内の `HMG_cache` を使います。既存の土砂災害・土地利用の `*_tiles_v1` は空欄時に引き続き利用できます。保存先の変更で過去のキャッシュを移動・削除することはありません。変更先にない区画は必要になった時に作成します。

マスター、取り込み履歴、ZIP展開用の一時ファイル、洪水の旧マスターのバックアップはシームレスデータ側に残ります。

## 開発用パッケージ作成

```bash
python3 scripts/build_plugin.py
```

`dist/HazardMapGame_tool.zip`が作成されます。ZIPにはQGIS実行時に必要なファイルだけが
含まれ、テスト、仕様書、開発設定は含まれません。

### Authors
- MIERUNE Inc.
- ディレクティングマップ　Directing a Map / product of Tokyo Cartographic Co., Ltd
