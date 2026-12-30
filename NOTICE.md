# ReviewPapers のライセンスと原作

ReviewPapers は原稿PDFへのコメント、途中保存、添削結果の発行を行うアプリです。

- 原作 [ReviewPDF](https://github.com/yusaku-m/ReviewPDF/tree/b200d3d4560b76292c0bc863bc72de27771467f9) は Yusaku Maeda（[yusaku-m](https://github.com/yusaku-m)）によるものです。
- ReviewPapers の改変を [d-kitamura](https://github.com/d-kitamura) が行いました。2026年12月26日版では、原稿を1件ずつ扱う画面、文字範囲の指定と色分け、TeX数式の表示、作業ファイル、原稿の各ページに続くコメント一覧、Windows向けの配布機能を追加しました。v0.1.1 ではWindowsでコメント編集中に最小化した後の復元を修正しました。
- v0.1.2 では原稿上の丸数字と色付き範囲から既存コメントを直接編集できるようにしました。
- v0.1.3 ではコメントの吹き出しと、閲覧位置・拡大率の復元を追加しました。
- v0.1.4 では自動バックアップと下書きの復元、コメントの取り消し・やり直しを追加し、起動画面を簡略化しました。
- v0.1.5 ではWindowsの日本語入力で確定時に半角ピリオドなどの記号が消える不具合を修正しました。
- v0.1.6 ではPDF本文と確定済みの添削コメントの文字列検索、該当箇所への移動、検索結果からの編集に対応しました。
- v0.1.7 では選択直後の終点のキー操作、位置コメントの移動、文字範囲の両端の調整を追加しました。
- v0.1.8 では原稿とコメント一覧を左右に並べた2アップ出力を標準とし、従来形式の選択と両形式でのコメント間の区切り線を追加しました。
- v0.1.9 では2アップPDFで原稿とコメントの丸数字を同時に強調できるようにしました。
- v0.1.10 では発行PDFの見出しと文字サイズを調整し、続きの案内、別の一覧にある指摘のグレー表示、しおりを追加しました。
- v0.1.11 では発行PDFの各コメントに、学生が修正状況を保存できるチェック欄を追加しました。
- v0.1.12 では前後の指摘ページへのリンクを追加し、自動バックアップの間隔設定を添削画面にまとめました。
- v0.1.13 では作業ファイルの上書き競合を検出し、TeXソースの折り返しとPDF発行前の数式確認を改善しました。
- v0.1.14 では発行完了後にPDFと保存先を開くボタン、ページ番号による移動、PDF発行中の進捗表示を追加しました。
- v0.1.15 では数式の文字欠け対策、修正済みのチェックがあるPDFへの上書き確認、保存エラー時の再試行と別名保存を追加しました。
- v0.1.16 ではWindows起動画面へのPDF・.rpsのドロップ、PDF発行中のキャンセルを追加しました。
- v1.0.0 では作業ファイルの形式を保って正式版とし、実際の操作画面と添削結果の例を使った利用案内を整備しました。
- v1.0.1 ではページ端の文字選択と途中保存を修正し、競合時の上書きや特殊な原稿からの誤発行を防ぐ処理を追加しました。
- v1.0.2 ではレイヤーの表示と印刷設定を引き継ぎ、回転・切り出し・特殊な座標単位での指摘位置、行またぎ選択、通常文の数学記号を修正しました。
- v1.0.3 では自動バックアップの中断時の復元、作業ファイルの検証、修正済みチェックの上書き保護とエラー表示を改善しました。
- v1.0.4 では発行中のキャンセル、長い原稿での描画と編集、数式プレビューの更新、Windowsの文字入力を改善しました。
- v1.0.5 ではPDF発行・数式プレビュー・バックアップのPDF検証を別プロセスに分離し、処理中断時の保護を改善しました。
- v1.0.6 では編集・バックアップ・保存・検索とPDF組版の内部構成を整理し、互換性の確認を強化しました。
- v1.0.7 では表示用の描画命令とページ画像を再利用し、複雑な図を含む原稿のスクロールを高速化しました。
- v1.0.8 では文字座標の再利用、連続ズームの再描画とコメント一覧の更新を改善しました。
- v1.0.9 ではドラッグ開始時に表示済みの番号を再利用し、PDFと数式の処理を整理して旧フォルダ管理と単独JSONの取り込みを廃止しました。
- v1.0.10 では同期フォルダでの途中保存に備え、一時ファイルの扱い、再試行と保存エラーの案内を改善しました。
- v1.0.11 ではコメントの吹き出し、入力時の選択範囲と色の表示、Escの扱い、添削画面の操作ボタンを変更しました。
- v1.0.12 ではプレビューの更新、入力中の位置コメントの表示、インライン数式の大きさを変更しました。
- v1.0.13 ではコメント入力時のプレビューのスクロール、欄の高さの復元、数式をクリックしたときの原文選択を改善しました。
- v1.0.14 では原稿で選択した文章をコメントの入力欄に挿入する機能を追加しました。
- v1.0.15 では原文挿入で折り返しをつなぎ、Shift＋クリックで改行を残せるようにしました。ボタンにポインタを合わせると操作方法を表示します。
- v1.0.16 ではプレビューと発行PDFでインライン数式の縦位置をTeXの数式軸に合わせました。
- v1.0.17 では本文とインライン数式の基準線をそろえ、プレビューと発行PDFで数式の上下の余白を調整しました。
- v1.1.0 では起動画面でライトとダークを選べるようにし、発行メニュー、スクロールバー、文字選択時のボタン、上下の操作欄、検索範囲の表示を見直しました。
- v1.1.1 では選択した原稿本文の検索、閲覧位置の戻る・進む操作、コメント一覧での原稿位置と全文・数式のプレビューを追加しました。
- v1.1.2 では一覧から編集した後に元の行へ戻る操作、原文の表示と展開、色見本と色による絞り込みを追加しました。
- v1.1.3 では画面と発行PDFの丸数字に縁と陰影、太字を使い、100番以降の直径と配置を調整しました。
- v1.1.4 ではコメントごとの作成日時を記録し、コメント一覧と発行PDFの両形式に表示する機能を追加しました。
- v1.1.5 ではコメントの入力欄とプレビューの折り返しを文字単位と単語単位で切り替えられるようにしました。
- v1.1.6 では原稿上の指摘の一時非表示、選択本文のコピー、操作ガイドを追加し、折り返しの選択欄を整理しました。
- v1.1.7 では短縮名・復元・保存先の競合による上書きを防ぎ、非表示の注釈と修正済み欄の保護、長い数式の組版を改善しました。
- 原作者の許諾を得て、ReviewPapers 本体を GNU Affero General Public License version 3（SPDX `AGPL-3.0-only`）で配布します。この表示は原作リポジトリのライセンスを変更するものではありません。

ReviewPapers はこのライセンスの条件の下で改変・再配布できます。適用法令の許す限り無保証です。
全文はリポジトリの `LICENSE`、Windows版では `ReviewPapers.exe` と同じフォルダの `LICENSE.txt` を参照してください。

## v1.1.7 のソースコード

[ReviewPapers v1.1.7 のソース一式](https://github.com/d-kitamura/ReviewPapers/archive/refs/tags/v1.1.7.zip)と
[ビルド手順](https://github.com/d-kitamura/ReviewPapers/blob/v1.1.7/docs/windows_portable.md)を公開しています。
`pixi.lock` に開発環境の依存関係、`tools/` にビルドと検証用のスクリプトがあります。

## 同梱ソフトウェア

各ライブラリ、フォント、TeX関連ファイルにはそれぞれのライセンスが適用されます。
Windows版の `licenses/` にライセンス文書、`licenses/versions.txt` に各パッケージの版、
`licenses/TeX-Live.zip` にTeX関連の資料とソースを収録しています。

| ライブラリ | 上流のソース | ビルド手順・パッチ |
| --- | --- | --- |
| MuPDF | [1.28.0](https://www.mupdf.com/downloads/archive/mupdf-1.28.0-source.tar.gz) | [mupdf-feedstock](https://github.com/conda-forge/mupdf-feedstock/tree/34936f2298dfbf81f6b76451db55a662456638fc/recipe) |
| PyMuPDF | [1.28.0](https://github.com/pymupdf/PyMuPDF/archive/1.28.0.tar.gz) | [pymupdf-feedstock](https://github.com/conda-forge/pymupdf-feedstock/tree/a6cc1edf683f7540f72db7d94af1765afe20eadd/recipe) |
| GLib | [2.88.3](https://download.gnome.org/sources/glib/2.88/glib-2.88.3.tar.xz) | [glib-feedstock](https://github.com/conda-forge/glib-feedstock/tree/bfc54bf0d1de954c3fffee2ba3d7b1163fa9fdfe/recipe) |
| libiconv | [1.18](https://ftp.gnu.org/pub/gnu/libiconv/libiconv-1.18.tar.gz) | [libiconv-feedstock](https://github.com/conda-forge/libiconv-feedstock/tree/c7fdcb1b68d6579a08d0c5dc5f34cbbf38780538/recipe) |
| gettext (libintl) | [0.22.5](https://ftp.gnu.org/pub/gnu/gettext/gettext-0.22.5.tar.xz) | [gettext-feedstock](https://github.com/conda-forge/gettext-feedstock/tree/1487679bc84082e2dcb723afd61fe7da3a3a6e2d/recipe) |
| Graphite2 | [1.3.15](https://github.com/silnrsi/graphite/releases/download/1.3.15/graphite2-1.3.15.tgz) | [graphite2-feedstock](https://github.com/conda-forge/graphite2-feedstock/tree/ba0a8e0362b411f2fa172e105d805270ac086509/recipe) |
