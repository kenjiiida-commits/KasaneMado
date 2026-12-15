# かさね窓（KasaneMado）

複数の動画（MP4など）を、家庭用プレーヤーで再生できる **Blu-ray（BDMV）フォルダ** または **ISOファイル** にまとめる、Ubuntu用のソフトです。

中では **ffmpeg** で音声をBlu-ray向けのAC3に変換し、**tsMuxeR** でBlu-rayの形に組み立てています。難しい設定はなるべく隠して、「並べる → 作る」だけで済むようにしました。

窓シリーズのひとつです。

![かさね窓の画面](docs/screenshot.png)

## できること

- 動画を並べた順に **1本につなげる**（ドラッグ＆ドロップで追加できます）
- つなぎ目に **チャプター** を入れる
- 音声を **AC3** に変換（Blu-rayはAACに対応していないため）
- 音声のない動画には **無音** を入れ、チャンネル数もそろえる
- 音声の時刻が乱れた動画や、フレームの間隔が一定でない動画（可変fps）も、ずれないように整える
- 映像の作り方を3つから選べる
  - **おまかせ**（おすすめ）：そろっていれば速く、混ざっていれば自動で作り直す
  - **速い**：映像はそのまま（H.264で、全部同じ画面サイズ・フレームレートのとき）
  - **確実**：1920×1080のBlu-ray向けH.264に作り直す（時間がかかります）
- 作り直しに **GPU（VAAPI）** を使って速くできる（使えないときは自動でCPU）
- 出力は **BDMVフォルダ** か **ISOファイル**
- 作っている間は **スリープしない**。**終わったら電源を切る** こともできる（寝ている間に作るとき）
- 完成後に大きさを表示し、**BD-R 25GB / 50GB に入るか** を教えます
- **tsMuxeRの準備を案内**（ダウンロードしたzipを選ぶだけで使えるようになります）

## できないこと

- **メニュー画面は作りません。** 再生すると本編から始まります。
- ディスクへの書き込みはできません。K3bなどで焼いてください。
- Windows版・Mac版はありません（ソースはMITなので、作っていただくのは歓迎です）。

## 動作環境

- Ubuntu 24.04 LTS（ほかのUbuntu系でも動くと思います）
- Python 3、PySide6、ffmpeg
- （GPUで作り直す場合）AMDやIntelのGPUと、VAAPIのドライバ（AMDなら `mesa-va-drivers`）
- tsMuxeR（Linux版。別に入手します。下を見てください）

## インストール

[Releases](../../releases) から `kasanemado_0.2.4_all.deb` をダウンロードして、ダブルクリックで入れてください。

端末からなら：

```bash
sudo apt install ./kasanemado_0.2.4_all.deb
```

PySide6が入らない場合は、次も実行してください。

```bash
sudo apt install python3-pyside6.qtwidgets python3-pyside6.qtgui python3-pyside6.qtcore
```

## tsMuxeRの準備（最初の1回だけ）

tsMuxeRはUbuntuの公式の置き場（apt）にないので、別にダウンロードします。かさね窓が案内します。

1. かさね窓を起動すると「tsMuxeRの準備」画面が開きます（あとから「準備を手伝う…」ボタンでも開けます）。
2. 「配布ページを開く」を押し、いちばん上の版の **Assets** から、名前に **linux** が入っている **.zip** をダウンロードします。
3. 画面に戻って「ダウンロードフォルダを探し直す」→「選んだものを使う」。zipは展開しなくて大丈夫です。
4. 「✓ 使えます」と出たら「この設定で使う」を押します。

tsMuxeRは `~/.local/share/kasanemado/tsmuxer/` に置かれます（sudoは不要です）。

![tsMuxeRの準備画面](docs/tsmuxer-setup.png)

## 使い方

1. 動画を「追加…」かドラッグ＆ドロップで並べます。▲▼で順番を変えられます。
2. 映像の作り方（ふだんは「おまかせ」のままで大丈夫です）、出力の形（フォルダ／ISO）、保存先、ディスク名を選びます。
3. 「Blu-rayを作る」を押します。

### BDMVフォルダを焼くとき（K3b）

K3bで「データプロジェクト」を作り、できたフォルダの **中にある** `BDMV` と `CERTIFICATE` を、ディスクのいちばん上に置いて焼きます（フォルダごと入れないでください）。

## ご注意

- 1080pの30fps・60fpsの動画は、Blu-rayの規格からは少し外れます。多くのプレーヤーでは再生できますが、古い機種では再生できないことがあります。
- 作り直すときは、1本目の動画のフレームレートにそろえます。いちばん多い種類の動画を1本目に置くのがおすすめです。
- 途中のファイルは `~/.cache/kasanemado/` に作られ、完成後に消えます。
- 最後のログは `~/.cache/kasanemado/last-log.txt` に保存されます。うまくいかないときはこれを見てください。

## 使っているもの

- [ffmpeg](https://ffmpeg.org/)
- [tsMuxeR](https://github.com/justdan96/tsMuxer)（Apache License 2.0。かさね窓には含まれていません）
- [PySide6](https://doc.qt.io/qtforpython-6/)（Qt for Python）

## ライセンス

MIT License（[LICENSE](LICENSE)）

作者：飯田顕治（[GitHub](https://github.com/kenjiiida-commits) / [YouTube「いいだけんじ」](https://www.youtube.com/@いいだけんじ)）
