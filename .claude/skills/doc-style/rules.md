# 資料の統一ルール（個人用）

自分が作る資料のためのルール。課や会社の決まりではない。

資料の種類ごとに、従う出典を 1 つに決める。読む人によって変えない。

| 種類 | 従う出典 |
|---|---|
| Web（縦に読むページ） | [WCAG 2.2](https://www.w3.org/TR/WCAG22/) のレベル A と AA（標準規格。[日本語訳](https://waic.jp/translations/WCAG22/)） |
| スライド（1 枚ずつめくるもの。HTML も） | [中小機構「伝わるプレゼン資料作成のポイント」][s] p.9（手引き） |
| 紙（A4 の PDF、印刷物） | [東京都「ユニバーサルデザインガイドライン 視覚情報版」][t] p.11〜21、p.34（手引き） |

「自分」と書いた行は、出典に無く、自分で決めたこと。p. は PDF の先頭から数えたページ。

## どの種類にも共通

| 決まり | 出典 |
|---|---|
| 文字と背景の濃さの差は 4.5:1 以上。大きい字も同じ | WCAG 1.4.3（大きい字も同じにするのは自分） |
| 色だけで区別しない。文字、形、線の種類を添える | WCAG 1.4.1 |
| 入りきらない時は、字や余白を詰めず、文を減らすか、枚数を分ける。手順と警告は減らさず、分ける | 自分 |
| 今ある資料は、元のバランスを守る。このルールに合わせるために要る所だけを変える | 自分 |
| 字を大きくする時は、見出し、余白、図も同じ比率で大きくする | 自分 |
| 実物を指す色（ランプの赤や黄など）は変えない。読みにくい時は、文字の色か、文字の背景を変える | 自分 |
| 数値、手順、警告の内容は、見た目の都合で変えない | 自分 |
| 書体は Noto Sans JP（PC に無ければ Noto Sans CJK JP） | 自分 |

## 体感できる所

読みやすいだけの資料は、単調で飽きる。スライドと、紙や Web の見せたい所に使う。全部、自分で決めたこと。

| 伝えること | 見せ方 | 目安（スライド 3 枚と紙 2 ページを AI が作った時） |
|---|---|---|
| 仕組み、変化（ふだんはこれ） | A 動く図。物や人が動いて、意味を見せる | 19 分、約 810 円 |
| 数の多さ、時間の長さ | B 数字を体感する。省略せず、全部の数を描く | 29 分、約 940 円 |
| 現場の感じ、距離 | C その場にいる。本物の写真か動画を先に使い、無ければ 3D | 50 分、約 1,610 円（3D） |

- 3〜4 枚に 1 枚。どれにも当てはまらない枚は、シンプルなままにする。必要の無い所に足さない
- 動きには意味を持たせる。止められるようにし、止めた形だけでも内容が分かるようにする。紙では、止めた形を使う
- 手順と警告には使わない
- 数値は元の資料のまま。見込みや架空のものは、そう書く
- 笑いは、基本使わない

## Web

| 決まり | 出典 |
|---|---|
| 字を 200% に拡大しても、内容と機能が欠けない | WCAG 1.4.4 |
| 幅 320px で、横にスクロールせずに読める。表、図、地図は、その中だけスクロールしてよい | WCAG 1.4.10（「その中だけ」は自分） |
| 図を読み取るのに要る線と塗り、ボタンや入力欄を見分けるのに要る部分は、隣の色との差が 3:1 以上 | WCAG 1.4.11 |
| キーボードだけで操作でき、今いる所が見える | WCAG 2.1.1、2.4.7 |
| 5 秒より長く動き続けるものは、止められる。自動で更新される表示は、止めるか、間隔を変えられる | WCAG 2.2.2 |
| 引きずる操作には、押すだけの方法も用意する | WCAG 2.5.7 |
| 押す所は、縦も横も 24px 以上。文中のリンクは除く | WCAG 2.5.8（ほかの例外を使わないのは自分） |
| 本文 16px、最小 13px（ふりがなは除く）。WCAG に字の大きさの決まりは無い | 自分 |
| 暗い表示を作るなら、暗い表示でも全部の決まりを守る | 自分 |

## スライド

| 決まり | 出典 |
|---|---|
| 1 枚に伝えることは 1 つ。題名の所に書く | [p.9][s] |
| タイトル 32〜44pt、見出し 24〜36pt、本文 24pt 以上、補足（注釈、出典など）12pt 以上。24pt は、1280×720 の HTML なら 32px、1600×900 なら 40px | [p.9][s] |
| グラフの数字と名前は本文、軸の題と出典は補足とみなす | 自分 |
| 報告は結論を先に出し、詳しい数字は最後の補足に分ける | 自分 |
| 長い文ではなく、キーワード、図、写真、グラフで見せる | [p.9][s] |
| 3 色が基本。重要な言葉だけ色を変える | [p.9][s] |
| 流れと時間は左から右、階層は上下 | [p.9][s] |
| 題名と本文の位置、書体、色調を全ページでそろえる | [p.9][s] |
| 15 ページ程度 | [p.2][s2] |

## 紙

| 決まり | 出典 |
|---|---|
| 図の中も含めて 12pt 以上（ふりがなは除く） | [p.19][t19]（図の中とふりがなの扱いは自分） |
| ゴシック体。斜体は使わない | [p.19][t19]、[p.21][t21] |
| 行の高さは、1 行が 20 字なら 1.33〜1.5、40 字なら 1.75〜2。余白を詰め込まない | [p.20][t20] |
| 見出しは、本文との大きさの差をはっきり付ける | [p.20][t20] |
| 赤はオレンジ寄り、緑は青み寄り（例: #c73600、#00785a） | [p.11][t11]、[p.12][t12]（値は自分） |
| 塗り分けに、模様と輪郭線を足す。線は種類も変える | [p.16][t16]、[p.17][t17] |
| 細い線と小さい字に、黄や水色を使わない | [p.34][t34] |
| 難しい漢字は使わない。名前などで要る時は、最初の 1 回にふりがなを付ける | [p.34][t34]（最初の 1 回は自分） |

[s]: https://www.smrj.go.jp/regional_hq/kanto/sme/hands-on/fbrion0000005mab-att/hanrotsushinpresentation.pdf#page=9
[s2]: https://www.smrj.go.jp/regional_hq/kanto/sme/hands-on/fbrion0000005mab-att/hanrotsushinpresentation.pdf#page=2
[t]: https://www.fukushi.metro.tokyo.lg.jp/documents/d/fukushi/tokyouniversaldesignguideline-pdf
[t11]: https://www.fukushi.metro.tokyo.lg.jp/documents/d/fukushi/tokyouniversaldesignguideline-pdf#page=11
[t12]: https://www.fukushi.metro.tokyo.lg.jp/documents/d/fukushi/tokyouniversaldesignguideline-pdf#page=12
[t16]: https://www.fukushi.metro.tokyo.lg.jp/documents/d/fukushi/tokyouniversaldesignguideline-pdf#page=16
[t17]: https://www.fukushi.metro.tokyo.lg.jp/documents/d/fukushi/tokyouniversaldesignguideline-pdf#page=17
[t19]: https://www.fukushi.metro.tokyo.lg.jp/documents/d/fukushi/tokyouniversaldesignguideline-pdf#page=19
[t20]: https://www.fukushi.metro.tokyo.lg.jp/documents/d/fukushi/tokyouniversaldesignguideline-pdf#page=20
[t21]: https://www.fukushi.metro.tokyo.lg.jp/documents/d/fukushi/tokyouniversaldesignguideline-pdf#page=21
[t34]: https://www.fukushi.metro.tokyo.lg.jp/documents/d/fukushi/tokyouniversaldesignguideline-pdf#page=34
