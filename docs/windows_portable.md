# Windows x64 オフライン版

## 使い方

1. `dist/ReviewPapers-Windows-x64.zip` を使うPCへコピーし、Windowsの「すべて展開」を選ぶ。
2. 展開した `ReviewPapers` フォルダで `ReviewPapers.exe` をダブルクリックする。フォルダ内の `_internal` はそのまま残す。
3. 「PDFを開く」または「途中から再開」で開始する。作業の保存先と発行先は利用者が選ぶ。操作方法は [README](../README.md) を参照。

Python、Pixi、TeX Liveのセットアップやインターネット接続は不要。アプリは署名していない。
起動ショートカットを作る場合は展開後のexeを指定する。更新時は別フォルダに新しいZIPを展開する。
原稿と `.rps` はアプリの外に保存し、更新の際に失わないようにする。

## 配布フォルダとオフライン処理

| 項目 | 役割 |
| --- | --- |
| `ReviewPapers.exe` | PyInstallerのフォルダ形式、コンソールなしの起動ファイル |
| `_internal/` | Python、Tcl/Tk、Pillow、PyMuPDF、Tectonic、依存DLLと下記の組版用ファイル |
| `_internal/review-math.zip` | 数式専用のローカルバンドル。展開せずに使用する |
| `_internal/fonts.conf` | Tectonicでホストのフォント探索に依存しないための設定 |
| `_internal/HaranoAjiGothic-Regular.otf` | PDFの日本語コメントに埋め込むフォント |
| `はじめに.txt`、`licenses/` | 利用手順、同梱ライブラリのバージョン、ライセンス資料、TeX関連ソース |

- `packages/review/texrender.py` の `_compiler` はexe版でPyInstallerの `sys._MEIPASS` にある `tectonic.exe` を絶対パスで実行する。`-X compile --untrusted --only-cached --bundle` にローカルZIPの `file:///` URIを渡す。ドライブ名、日本語、空白を含む展開先にも対応する。欠損時は再展開を案内し、外部の実行ファイルやオンライン取得へ切り替えない。
- `%LOCALAPPDATA%\ReviewPapers\tex-cache\offline-v1` に組版済みの式を保存する。配下の `tectonic\formats` は初回に同梱資材から生成する。初期化前の通信は不要。配布物には利用者のキャッシュ・作業ファイル・原稿を含めない。アプリ終了後にこのキャッシュを取り除いても再生成される。
- 数式は従来の固定プリアンブル（`amsmath`、`amssymb`、`bm`）とインライン式、`align`、`align*` が対象。任意のTeX文書やパッケージ追加は対象外。日本語の説明は数式の外に書く。
- `tools/math_bundle.py` で指定したTeX Liveのファイル群を平坦なZIPにする。ファイル名と内容のハッシュを `SHA256SUM` に収め、Tectonicがバンドルごとにフォーマットを分けられるようにする。描画結果の変更を伴う更新では `texrender._RENDERER_VERSION` も更新する。
- Pixiで起動した場合は既存の開発用Tectonicと従来のキャッシュを使い、初回にネットワークが必要な場合がある。

## 開発者が作り直す手順

検証した環境はWindows x64、リポジトリのPixi環境、TeX Live 2020（フル構成）、PyInstaller 6.22.3。
ビルドするPCにはパッケージのダウンロード環境と、Pixiのパッケージキャッシュ内のライセンスファイルが必要。
TeX Liveのバージョンによりファイル名や構成が違うため、異なる版を使う場合は `tools/math_bundle.py` の対象と検証用数式を見直す。

ReviewPapersのルートでPowerShellから実行する。

```powershell
pixi install
pixi run --as-is test
.\.pixi\envs\default\python.exe -m venv --system-site-packages build\builder
.\build\builder\Scripts\python.exe -m pip install "pyinstaller==6.22.3" "pyinstaller-hooks-contrib==2026.11"
.\build\builder\Scripts\python.exe -B -X utf8 tools\build_windows.py --texlive C:\texlive\2020
Get-FileHash -LiteralPath .\dist\ReviewPapers-Windows-x64.zip -Algorithm SHA256
```

`tools/build_windows.py` はビルド専用の一時フォルダを作る。Tectonicをバイナリとして指定し、PyInstallerがそのDLLを収集する。
同梱元に対応するライセンスとフォントの資料を加え、ZIP化して日本語と空白を含む別フォルダへ展開する。
検証に成功したら `dist/ReviewPapers-Windows-x64.zip` を更新し、隣に `.zip.sha256` を保存する。
`build/` と `dist/` はGit管理外。GitHubのソースZIPには実行ファイルが入らない。外部配布の前には元のReviewPDFと依存ライブラリの再配布条件も確認する。

## 検証手順と今回の結果

- `pixi run --as-is test` で全40件成功。配布版のローカル指定、同梱ファイル欠損時の動作、日本語フォント、Pixi版の動作を `tests/test_portable.py` に追加した。
- `tools/verify_windows.py` はビルド用Pythonから展開済みTectonicを使い、空のキャッシュで4式を組版する。プレビュー、途中保存・再開、未プレビュー式の発行、4ページの結果、8件のリンクとTeX文字列を検査した。この検査とexeの手動試験は別に行う。
- 実行ファイルの手動試験では、展開済みのexeを新規のテスト用プロファイルで起動。子プロセスのPATHをWindowsのシステムディレクトリだけに絞り、Pixi、Python、TeX Live、TectonicがPATH上に存在しないことを確認した。HTTP、HTTPS、ALLのプロキシには接続不能なローカルアドレスを指定。Windowsのネットワーク設定は変更していない。
- 1回目は架空の原稿の `.rps` を開いて `align*` の総和・分数をプレビューし、途中保存して未プレビューのインライン式を含むPDFを発行した。2回目は別の空のプロファイルで保存済み `.rps` を開き、プレビューを一度も開かずに発行した。2件の出力を全ページ描画して一致を確認し、組版済み数式、コピー用TeXソースと双方向リンクを確認した。
- 2026-12-26の検証は同一のWindows PC上で実施。Pixi未導入で物理的にネットワークを切断した別PCでの試験は未実施。次回の配布検証でも、空のプロファイルには通常の `Desktop`、`Documents`、`AppData/Local`、`AppData/Roaming` を作ってから試す。
