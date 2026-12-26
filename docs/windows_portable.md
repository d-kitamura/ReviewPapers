# Windows x64 オフライン版

## 使い方

1. [GitHub Releases](https://github.com/d-kitamura/ReviewPapers/releases/tag/v0.1.9) から `ReviewPapers-v0.1.9-Windows-x64.zip` をダウンロードし、Windowsの「すべて展開」を選ぶ。
2. 展開した `ReviewPapers` フォルダで `ReviewPapers.exe` をダブルクリックする。フォルダ内の `_internal` はそのまま残す。
3. 「PDFを開く」または「途中から再開」で開始する。作業の保存先と発行先は利用者が選ぶ。操作方法は [README](../README.md) を参照。

Python、Pixi、TeX Liveのセットアップやインターネット接続は不要。アプリは署名していない。
起動ショートカットを作る場合は展開後のexeを指定する。更新時は別フォルダに新しいZIPを展開する。
原稿と `.rps` はアプリの外に保存し、更新の際に失わないようにする。

## 配布フォルダとオフライン処理

| 項目 | 役割 |
| --- | --- |
| `ReviewPapers.exe` | PyInstallerのフォルダ形式、コンソールなしの起動ファイル。アイコンと日本語の製品情報を埋め込む |
| `LICENSE.txt`、`NOTICE.md` | ReviewPapers本体のAGPLv3全文、原作と改変の表示、対応するソースの入手先 |
| `_internal/packages/review/ReviewPapers.ico` | 起動画面と各ウィンドウに使う、exeと同じ10サイズのアイコン |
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
Get-FileHash -LiteralPath .\dist\ReviewPapers-v0.1.9-Windows-x64.zip -Algorithm SHA256
```

`tools/build_windows.py` はビルド専用の一時フォルダを作る。Tectonicをバイナリとして指定し、PyInstallerがそのDLLを収集する。
同梱元に対応するライセンスとフォントの資料を加え、ZIP化して日本語と空白を含む別フォルダへ展開する。
検証に成功したら `dist/ReviewPapers-v<版番号>-Windows-x64.zip` を更新し、隣に `.zip.sha256` を保存する。
`build/` と `dist/` はGit管理外。GitHubのソースZIPには実行ファイルが入らない。

## GitHub Releasesの準備と公開

1. ビルドしたコミットのID、アプリの版番号、ZIP名を照合する。ZIPの中に原稿や作業記録、キャッシュ、開発用設定が入っていないことを確認する。
2. [Releases](https://github.com/d-kitamura/ReviewPapers/releases) で該当する版の下書きを確認する。同じ版の下書きがあればそのまま使う。下書きのタグ候補は `v0.1.9` のように設定し、対象は検証したコミットに固定する。
3. Windows x64用ZIPと同名の `.sha256` を添付する。説明には展開方法、対応環境、署名の有無、ソースコード、同梱ライブラリの入手先、ビルド手順を記載する。両ファイルを別のフォルダへ再ダウンロードして配布元とSHA-256を照合する。
4. 一般公開の前に、原作 [ReviewPDF](https://github.com/yusaku-m/ReviewPDF/tree/b200d3d4560b76292c0bc863bc72de27771467f9) の改変・再配布の許諾範囲と、[PyMuPDF・MuPDFの配布条件](https://artifex.com/licensing) に合う本体のライセンスを確認する。必要な帰属表示と対応するソースを用意する。コードや同梱物が変わったら、再ビルドと再検証を行い、下書きの対象コミット、添付物、ハッシュを揃え直す。
5. 公開する各版の変更点、操作方法、互換性に関する注意点を [Update notes](../UPDATE_NOTES.md) の先頭に追記する。READMEからのリンクとリリース情報へのリンクを確認する。
6. リリースを公開したら、タグの指すコミットと公開状態を確認する。未ログインで配布ファイルを再取得し、ハッシュを照合した上で、READMEのダウンロード先と公開履歴を確認する。

### v0.1.8 の公開記録

- 2026-12-26 に [v0.1.8](https://github.com/d-kitamura/ReviewPapers/releases/tag/v0.1.8) を最新版として一般公開。[対象コミット](https://github.com/d-kitamura/ReviewPapers/commit/88da5d5c6496ea7957d92f65f618b3a305c0199a) は `88da5d5`。
- Windows x64版は93,884,213バイト。SHA-256 は `e2901b8c762e45ab175e1abc7eca7cb6a0eb0914c993524a0fe140541bd191c0`。下書きと公開後にZIPと検証ファイルを取得し、両方のハッシュが配布元と一致。未ログインで最新版の表示、READMEのリンク、タグのソースZIP内の主要な実装・テスト・ライセンス・配布文書も照合した。
- Windowsで `pixi run test` の115件に成功。PixiのGUIを起動し、合成PDFとv0.1.7の作業ファイルで両形式の選択、数式表示、保存、発行を自動検証。v0.1.0〜v0.1.7 の各タグで作った作業ファイルに新版で変更を加え、各旧版で再保存する64通りで、原稿PDFとコメントの内容が一致した。
- 展開した実行ファイルの起動・タイトル・終了、アイコン10サイズ、バージョン表示を検査。同梱資材で数式4件、2アップ2ページと従来形式4ページ、合計16件のリンクを検証した。exe内のアプリコードをビルド用Pythonからロードした試験で75件が成功。原稿ごとに別のプロセスと空のプロファイルを使い、新規PDFと旧8版の全9件から両形式を発行した。物理的にオフラインの別PCや実マウスでの手動試験は行っていない。
- Popplerで原稿内のフォント名との競合により丸数字の中が空になる事例を発見し、原稿の配置前にフォントを登録するよう修正した。同梱フォントと数式を使ったサンプルで2アップ3ページ・従来形式4ページを描画し、丸数字、区切り線、続きのページ、コメントなしのページを確認した。

### v0.1.7 の公開記録

- 2026-12-26 に [v0.1.7](https://github.com/d-kitamura/ReviewPapers/releases/tag/v0.1.7) を最新版として一般公開。[対象コミット](https://github.com/d-kitamura/ReviewPapers/commit/704785b9d3da320f4f689c1b47cd80279d549fb7) は `704785b`。
- Windows x64版は93,881,559バイト。SHA-256 は `e6ebb4f8b0d86cc7d1dcb773266042687d6bc15ff5771e2aeffdba9037ba8e4e`。下書きと公開後にZIPと検証ファイルを取得し、両方のハッシュが配布元と一致。未ログインで最新版の表示、READMEのリンク、タグのソースZIP内の主要な実装・テスト・ライセンス・配布文書も照合した。
- Windowsで `pixi run test` の108件に成功。PixiのGUIを起動し、合成PDFとv0.1.6の作業ファイルで新操作、数式表示、保存、発行を自動検証。2組の出力を全ページ描画して確認した。v0.1.0〜v0.1.6 の各タグで作った作業ファイルに新版で変更を加え、各旧版で再保存する49通りで、原稿PDFとコメントの内容が一致した。
- 展開した実行ファイルの起動・タイトル・終了、アイコン10サイズ、バージョン表示を検査。同梱資材で4式、4ページ、リンク8件を検証した。exe内のアプリコードをビルド用Pythonからロードした試験で61件が成功した。続けて同一プロセスでGUIを繰り返し生成する試験ではTk変数の破棄時にエラーが発生し、発行がタイムアウトした。通常起動に合わせて原稿ごとに個別のプロセス・空のプロファイル・Tkメインループで再試験し、新規PDFと旧7版の全8件で添削、保存、数式を含むPDF発行に成功。物理的にオフラインの別PCや実マウスでの手動試験は行っていない。

### v0.1.6 の公開記録

- 2026-12-26 に [v0.1.6](https://github.com/d-kitamura/ReviewPapers/releases/tag/v0.1.6) を最新版として一般公開。[対象コミット](https://github.com/d-kitamura/ReviewPapers/commit/29e0a06d68816e19eb90bcd7c6514eb1e76fbb32) は `29e0a06`。
- Windows x64版は93,867,606バイト。SHA-256 は `9f78c1f176623ba44bd843ec21bb0c78344b06c947e9ccde2fb1cb3ff0879b65`。下書きと公開後の両方で配布物を再ダウンロードし、ZIPと検証ファイルを照合した。未ログインでタグのソースも取得し、テスト、検索機能、ライセンス、更新履歴とビルド手順を確認した。
- Windowsで全97件のテストに成功。PixiのGUIをテスト用プロファイルで起動し、本文・TeX原文・半角ピリオドを含むコメントの検索、結果からの編集、途中保存、PDF発行をアプリ内の自動操作で検証した。合成した100ページの原稿では4,200件の一致を確認した。
- 旧6版（v0.1.0〜v0.1.5）で作ったファイルをv0.1.6で編集して旧6版で再保存する36通りを検証。配布exe内のアプリコードでも各版のファイルを読み込み、本文とコメントの検索、移動・再編集、TeX、途中保存と発行を確認した。配布コードでの回帰テストは49件成功。オフラインのビルド検証は4式、4ページ、リンク8件。Windowsのロック中のため、実際のマウスやキーボードによる手動試験は行っていない。

### v0.1.5 の公開記録

- 2026-12-26 に [v0.1.5](https://github.com/d-kitamura/ReviewPapers/releases/tag/v0.1.5) を最新版として一般公開。[対象コミット](https://github.com/d-kitamura/ReviewPapers/commit/3ef1175c392d57a94667babdbebeb4042c81ad86) は `3ef1175`。
- Windows x64版は93,850,755バイト。SHA-256 は `415a6c0883553d13b1bc74c2c71f8aa110e8c691df29f94e1035830e3fdec6d7`。公開前に添付ファイルを照合し、公開後は未ログインでZIP、検証ファイル、タグのソースを再取得して確認した。
- v0.1.4 のコメント入力欄で Windows の WM_UNICHAR を使い、`Fig. 2.3` が `Fig 23` に変わる現象を再現。v0.1.5 では全83件のテストに成功。Pixiから起動したGUIでも入力、プレビュー、バックアップ、途中保存、再読込、PDF発行の各段階で両方のピリオドが保持された。Windowsのロック中だったため、日本語IMEで変換候補を選んでEnterを押す手動試験は未実施。
- v0.1.0〜v0.1.4 で作ったファイルをv0.1.5で編集し、旧5版で再保存する25通りを検証した。配布exe内のモジュールをビルド用Pythonに読み込み、旧5版の位置・範囲コメントへの追記と数式プレビュー、発行PDFの文字列を確認し、35件のテストに成功。オフラインのビルド検証は4式、4ページ、リンク8件。

### v0.1.4 の公開記録

- 2026-12-26 に [v0.1.4](https://github.com/d-kitamura/ReviewPapers/releases/tag/v0.1.4) を最新版として一般公開。[対象コミット](https://github.com/d-kitamura/ReviewPapers/commit/14791957bf5926dc6c9b46b0f1060d126bba0c0b) は `1479195`。
- Windows x64版のZIPは93,849,853バイト。SHA-256 は `10094adf5c734beb19010fad55b872bcc2afc93622d9c6a5248d4bf1a73223b8`。下書きの添付ファイルを再取得し、一般公開後にも未ログインでZIP、検証ファイル、タグのソースを再取得して照合した。
- Windowsで `pixi install --locked`、`pixi run --as-is test` を実行し全77件成功。v0.1.0〜v0.1.3 それぞれで作成した作業ファイルをv0.1.4で編集・取り消し・やり直し・保存し、旧4版で再保存する16通りで原稿とコメントの一致を確認。v0.1.0〜v0.1.2で再保存すると閲覧位置と倍率の任意情報は消える。
- 一時プロファイルで1分に設定し、実際のタイマーによる記録後に試験プロセスを異常終了させた。別プロセスで確定済み2件と新規の下書きを復元し、確定・途中保存と復元データの削除を確認した。自動試験では既存コメントの編集中の復元や書き込み失敗、同時起動時の排他も検証した。
- `pixi run --as-is gui` をテスト用プロファイルで起動。プロセス内のテストコードから原稿を開き、位置・範囲、色、TeXプレビュー、Ctrl + Z / Y に登録した処理、途中保存、再読込、PDF発行を検証。ビルド時にオフラインで4式、4ページ、リンク8件を確認した。配布exe内のモジュールをビルド用Pythonに読み込み、旧4版の原稿での結合試験と29件のテストに成功。Windowsのロック中のため、配布exeの画面をマウスで操作する手動試験は行っていない。

### v0.1.3 の公開記録

- 2026-12-26 に [v0.1.3](https://github.com/d-kitamura/ReviewPapers/releases/tag/v0.1.3) を一般公開した。[対象コミット](https://github.com/d-kitamura/ReviewPapers/commit/781ba649d105794a00842664a381c6469a449da2) は `781ba64`。
- Windows版ZIPは 93,777,851 バイト。SHA-256 は `b2909402699f8babc5d6232b98229df8393848665d3cf2360a253856e7c4893d`。下書きと一般公開後の両方で再取得し、ZIPと検証ファイルを照合した。公開後は未ログインでタグのソースを取得し、アプリ、テスト、README、更新履歴、ビルドスクリプト、ライセンス類を照合した。
- Windowsで全62件成功。v0.1.0〜v0.1.2 各版で作ったテスト用ファイルを新版で編集して閲覧位置とともに保存し、3つの旧版で開いて再保存した。全9通りで原稿とコメントが保たれ、旧版で再保存したファイルを新版で読み直せた。旧版で再保存すると任意項目の `view` は消える。
- exe内のモジュールをビルド用Pythonに読み込み、実際のTk部品で丸数字・ハイライトの吹き出し、数式、直接編集、倍率175%での途中保存、再読込、PDF発行を旧3版のファイルで確認した。表示幅を変更した再開、同じPCでの終了時の位置と、キャッシュのない環境での途中保存時の位置を検証した。Windowsがロック中のためデスクトップ上のマウス操作は未確認。

### v0.1.2 の公開記録

- 2026-12-26 に [v0.1.2](https://github.com/d-kitamura/ReviewPapers/releases/tag/v0.1.2) を一般公開した。[対象コミット](https://github.com/d-kitamura/ReviewPapers/commit/3f917f516d9fcd73f29873a2ac4520df8d97260c) は `3f917f5`。
- Windows版ZIPは 93,765,095 バイト。SHA-256 は `5af8779e4d4448378ec4b8dbc1f3ee5146f35abfa36844669d30fe57e9abe16e`。下書きと一般公開後の両方で配布物を再取得して照合した。公開後は未ログインでタグのソースも取得し、変更箇所、依存関係、配布文書を照合した。
- Windows上で全52件のテストに成功。v0.1.0 と v0.1.1 のタグのコードで作ったテスト用 `.rps` を v0.1.2 で編集・保存し、それぞれを旧2版で開いた。原稿PDFと、編集した本文・色以外の全項目の一致を確認した。
- 配布exe内のアプリモジュールをビルド用Pythonに読み込み、実際のTk Canvasと編集欄で、ハイライト2行目と位置の丸数字からの編集、数式プレビュー、保存、再読込、PDF発行を自動検証した。配布版コードで編集した結果も旧版で読み込めた。Windowsのロック中だったため、起動したアプリの画面をマウスで操作する確認は行っていない。

### v0.1.1 の公開記録

- 2026-12-26 に [v0.1.1](https://github.com/d-kitamura/ReviewPapers/releases/tag/v0.1.1) を一般公開した。[対象コミット](https://github.com/d-kitamura/ReviewPapers/commit/edb09a01ef16894b651ee846e0c87d4b5e8b7201) は `edb09a0`。
- Windows版ZIPは 93,764,874 バイト。SHA-256 は `be7db13e46acb3fd8e495ab1da744ff4d904f2466647b1a73a4890c5d2e04fb4`。
- 下書きと公開後の両方でZIPと検証ファイルを再取得して照合した。公開後は未ログインでタグのソースも取得し、修正した画面のコード、復元テスト、ビルド手順、ライセンス、原作表示を確認した。
- Windows 11で検証用ウィンドウを最小化し、Windowsの復元要求を送って、v0.1.0 では復元できず、v0.1.1 では未確定の編集を続けられることを確認した。Win + D キーの操作自体は行っていない。

### v0.1.0 の公開記録

- 2026-12-26 に [v0.1.0](https://github.com/d-kitamura/ReviewPapers/releases/tag/v0.1.0) を一般公開した。[対象コミット](https://github.com/d-kitamura/ReviewPapers/commit/24e03d29f38bb3bcbf77f2b883d1a2bd1be6d92b) は `24e03d2`。
- Windows版ZIPは 93,763,626 バイト。SHA-256 は `efcc676e7fef36e65e63948e8a8bf1bd95306e595af0426e2be36d749d715457`。
- 未ログインでZIPと検証ファイルを再取得し、両方のハッシュを照合した。タグのソースZIPでも、本体ライセンス、原作表示、ビルドスクリプト、依存関係、アイコンを確認した。

## 版番号とアイコンの更新

配布版の更新時には [NOTICE.md](../NOTICE.md) の改変日、タグ、依存ライブラリの版とソース入手先も確認する。
`tools/verify_windows.py` はZIPから取り出したライセンスと原作表示をリポジトリのファイルと照合し、同梱文書のソースURLに対象の版番号が入っているか検証する。

- `packages/review/__init__.py` の `__version__` と `pixi.toml` の `[workspace]` の `version` を揃え、上記のファイル名とREADMEの例を更新する。各桁は0～65535の整数で、例は `0.1.9`。アプリの版番号を変更しても、作業ファイルの `FORMAT_VERSION` と数式キャッシュの版を連動させない。
- 画面、配布名、同梱の「はじめに.txt」、exeの「プロパティ → 詳細」は共通の `__version__` を使う。Windows内部の数値表現には末尾に0を加える。タスクバー用アプリIDは版をまたいで固定する。
- 原画は `packages/review/ReviewPapers.svg`。図柄を変更したときだけ下記のコマンドでICOを再生成し、SVGとICOを一緒にコミットする。通常のビルドとアプリの実行にはSVG変換用のライブラリは不要。

```powershell
.\build\builder\Scripts\python.exe -m pip install "resvg-py==0.6.0"
.\build\builder\Scripts\python.exe tools\build_icon.py
```

## 検証手順と今回の結果

- v0.1.9 では `test_two_up.py` で強調の切り替え、表示前と解除後の一致、回転と切り抜き、複数ページに続く指摘、TeX欄とクリック領域の分離を検査する。配布版は `tools/verify_windows.py` で2アップの強調8か所と従来形式の往復リンク8か所を確認する。対応ビューアーで左右を交互に押し、切り替えと解除、続きのページへの移動も確認する。
- v0.1.8 では `test_two_up.py` で左右配置、続きのページと原稿再利用、コメント間の黒線、原稿の回転と切り抜き、リンクと発行メニューを検証する。`tools/verify_windows.py` で空のキャッシュから4式を含む2アップと従来形式を発行し、合計6ページ、16件のリンクを検査する。
- v0.1.7 では `test_manipulation.py` で選択ボタンのキー操作、ズーム・スクロール後の移動、両端の調整、取り消し、旧形式の座標照合、保存と発行PDFの位置を確認する。旧版の試験には各タグから合成PDFを使って新規作成した `.rps` を使う。
- v0.1.6 では `test_search.py` で本文とコメントの同時検索、絞り込み、ズーム時の位置、編集・取り消し後の結果、キー入力と競合を検証する。検索欄のIME記号入力は `test_editor_ime.py` も参照。
- v0.1.5 では `test_editor_ime.py` で半角記号の入力・確定、選択の置き換え、Delete、Undo・Redo、途中保存とPDF発行を試験する。手動では日本語IMEで `Fig. 2.3` を入力し、Enterで変換を確定したときにピリオドと後続文字が残ることを確認する。
- v0.1.4 の検証は実際の復元データに触れないよう一時プロファイルで行う。新旧コメントの入力中に記録してから試験プロセスを終了し、別プロセスで下書き・確定済みコメントの区別と保存を確認する。起動中の他の原稿を復元しないこと、取り消し・やり直しと保存状態も検査する。
- v0.1.1 の復元確認では、Windows上で新規・既存のコメント入力中に各2回、テスト用の原稿ウィンドウを最小化してWindowsの復元要求を送る。入力中の本文、カーソル、色、確定動作と、元の画面への操作制限を検査する。手動でも Win + D の後、タスクバーから復元して入力と途中保存を続けられるか確認できる。

- `pixi run --as-is test` で直接編集、アイコンの各サイズと背景の透過、Pixiとの版番号の一致、保存前後のタイトルバーも検査する。v0.1.2 では旧版のテスト用 `.rps` を再開し、範囲と位置のコメントを編集して保存し、旧版からも再度開けることを確認する。
- `tools/verify_windows.py` は展開済みexeのアイコン10サイズと製品名・ファイルバージョン・製品バージョン、Tk用ICO、同梱手順書を照合する。v0.1.0ではWindowsから取得した製品バージョンとファイルバージョンがともに `0.1.0` であることを確認した。
- Pixiからテスト原稿を開き、展開したexeでは作業ファイルから再開した。両方で起動画面と添削中のタイトルを確認。exeではコメント編集画面のアイコン、数式の初回プレビュー、未保存マークの表示と途中保存後の消去、PDF発行を確認した。出力した2ページに2式のTeXソースと往復4件のリンクがあった。
- `tools/verify_windows.py` はビルド用Pythonから展開済みTectonicを使い、空のキャッシュで4式を組版する。プレビュー、途中保存・再開、未プレビュー式の発行、4ページの結果、8件のリンクとTeX文字列を検査した。この検査とexeの手動試験は別に行う。
- 実行ファイルの手動試験では、展開済みのexeを新規のテスト用プロファイルで起動。子プロセスのPATHをWindowsのシステムディレクトリだけに絞り、Pixi、Python、TeX Live、TectonicがPATH上に存在しないことを確認した。HTTP、HTTPS、ALLのプロキシには接続不能なローカルアドレスを指定。Windowsのネットワーク設定は変更していない。
- 前回のオフライン対応時には、架空の原稿の `.rps` からプレビューを経由して発行した場合と、別の空のプロファイルでプレビューを一度も開かずに発行した場合の出力を全ページ描画して一致を確認した。
- 2026-12-26の検証は同一のWindows PC上で実施。Pixi未導入で物理的にネットワークを切断した別PCでの試験は未実施。次回の配布検証でも、空のプロファイルには通常の `Desktop`、`Documents`、`AppData/Local`、`AppData/Roaming` を作ってから試す。
