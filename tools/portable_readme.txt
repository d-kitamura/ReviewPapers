{APP_TITLE}　Windows 64ビット版

起動画面の下部と、添削中のタイトルバーでバージョンを確認できます。
起動前は ReviewPapers.exe を右クリックし「プロパティ」の「詳細」を開いてください。

1. ZIPを右クリックし「すべて展開」を選んでください。
2. 展開した ReviewPapers フォルダの ReviewPapers.exe をダブルクリックします。
   _internal フォルダも必要です。exeだけを別の場所に移さないでください。
3. 「PDFを開く」で原稿を選びます。文字をドラッグして「コメントをつける」を選ぶか、
   原稿の任意の位置をクリックします。付けたコメントは丸数字または色付き範囲の
   どちらかを1回クリックすると編集できます。
4. 「途中保存」で原稿とコメントを .rps に保存します。次回は「途中から再開」で開けます。
   v0.1.0、v0.1.1 の .rps も同じ方法で開けます。別名保存は Ctrl + Shift + S です。
5. 「コメント付きPDFを発行」で返却用のPDFを保存します。途中保存は別に行ってください。

数式は初回からオフラインで使用できます。Python、Pixi、TeX Liveのインストールは不要です。
最初の数式を表示するときだけ、このPCで組版用のデータを作るため少し時間がかかります。
例　ここで，$\bm{x}_{ij}=\bm{A}_i\bm{s}_{ij}$ とする。
複数行の式には「align*挿入」が使えます。amsmath、amssymb、bmを読み込み済みです。
独自のパッケージの追加には対応していません。

アプリと原稿は別々に保管してください。.rps は原稿全文を含みます。
数式の処理結果は %LOCALAPPDATA%\ReviewPapers\tex-cache\offline-v1 に保存されます。
アプリを閉じてこのキャッシュを削除しても、次回、同梱データから再生成できます。

ReviewPapers は Yusaku Maeda 氏の ReviewPDF を基に開発しました。
本体は GNU AGPLv3（AGPL-3.0-only）で配布しています。適用法令の許す限り無保証です。
ライセンス全文は LICENSE.txt、原作・改変内容と同梱物の入手先は NOTICE.md を参照してください。
この版のソースコードとビルド手順は次のZIPに含まれます。
https://github.com/d-kitamura/ReviewPapers/archive/refs/tags/v{VERSION}.zip
同梱ライブラリ、TeX、フォントのライセンス資料は licenses フォルダを参照してください。
