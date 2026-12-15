#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
かさね窓（KasaneMado）
複数のMP4などの動画を、ffmpegで音声をAC3に変換し、
tsMuxeRでBlu-ray（BDMV）フォルダまたはISOにまとめるフロントエンド。
メニューは作りません（再生すると本編から始まります）。

License: MIT
"""

import json
import re
import os
import shutil
import subprocess
import sys
import stat
import tarfile
import time
import zipfile
from pathlib import Path

from PySide6.QtCore import Qt, QProcess, QSettings, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
    QTreeWidget, QTreeWidgetItem, QFileDialog, QLabel, QLineEdit,
    QComboBox, QCheckBox, QPlainTextEdit, QProgressBar, QMessageBox,
    QGroupBox, QFormLayout, QAbstractItemView, QDialog, QListWidget,
    QListWidgetItem, QDialogButtonBox,
)

APP_NAME = "かさね窓"
APP_ID = "KasaneMado"
VERSION = "0.4.1"

VIDEO_EXTS = {".mp4", ".m4v", ".mov", ".mkv", ".ts", ".m2ts", ".mts", ".avi", ".webm"}
BD25_LIMIT = 23.3 * 1024**3   # BD-R 25GBに実際に入るおよその量
BD50_LIMIT = 46.6 * 1024**3


# ---------------------------------------------------------------- 調べる道具
def rate(txt):
    """'30000/1001' のような文字を数にする。"""
    try:
        num, den = (str(txt) + "/1").split("/")[:2]
        return float(num) / float(den) if float(den) else 0.0
    except ValueError:
        return 0.0


BD_RATES = [(24000 / 1001, "24000/1001"), (24.0, "24"), (25.0, "25"), (30000 / 1001, "30000/1001")]


def bd_fps(fps):
    """Blu-rayで使えるフレームレートのうち、いちばん近いものを返す（文字, 数）。
    50や60のような速いものは半分にして考える（1080pで使えるのは30まで）。"""
    if fps > 31:
        fps /= 2
    if fps <= 0:
        fps = 30000 / 1001
    val, txt = min(BD_RATES, key=lambda r: abs(r[0] - fps))
    return txt, val


def probe(path):
    """ffprobeで動画の情報を調べる。失敗したらNone。"""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json",
             "-show_streams", "-show_format", str(path)],
            capture_output=True, text=True, timeout=60)
        data = json.loads(out.stdout)
    except Exception:
        return None
    info = {"path": str(path), "duration": 0.0, "v": None, "a": None}
    try:
        info["duration"] = float(data.get("format", {}).get("duration", 0) or 0)
    except ValueError:
        pass
    for s in data.get("streams", []):
        if s.get("codec_type") == "video" and info["v"] is None:
            if s.get("disposition", {}).get("attached_pic"):
                continue  # カバー画像は飛ばす
            rfps = rate(s.get("r_frame_rate", "0/1"))
            afps = rate(s.get("avg_frame_rate", "0/1"))
            # フレームの間隔が一定でない動画（可変フレームレート）か
            vfr = afps > 0 and rfps > 0 and abs(rfps - afps) / max(rfps, afps) > 0.01
            fps = afps if (vfr or not rfps) else rfps
            info["v"] = {
                "codec": s.get("codec_name", "?"),
                "w": s.get("width", 0), "h": s.get("height", 0),
                "fps": fps, "fps_str": s.get("r_frame_rate", "0/1"), "vfr": vfr,
                "profile": s.get("profile", ""),
                "level": s.get("level", 0),
                "pix_fmt": s.get("pix_fmt", ""),
            }
        elif s.get("codec_type") == "audio" and info["a"] is None:
            info["a"] = {
                "codec": s.get("codec_name", "?"),
                "ch": s.get("channels", 2),
                "rate": s.get("sample_rate", "?"),
            }
    return info


def fmt_time(sec):
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int(sec % 3600 // 60)
    s = sec % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def fmt_size(n):
    return f"{n / 1024**3:.2f} GB"


TS_HOME = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "kasanemado" / "tsmuxer"
TS_NAMES = ("tsMuxeR", "tsmuxer", "tsMuxer")
TS_PAGE = "https://github.com/justdan96/tsMuxer/releases"
SHUTDOWN_CMD = ["systemctl", "poweroff"]
SHUTDOWN_WAIT = 60   # シャットダウン前に待つ秒数（この間なら取り消せる）
LOG_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "kasanemado"


def find_tsmuxer():
    for name in TS_NAMES:
        p = shutil.which(name)
        if p:
            return p
    for d in (TS_HOME, Path.home() / "bin", Path("/opt/tsMuxeR")):
        for name in TS_NAMES:
            p = d / name
            if p.is_file():
                return str(p)
    return ""


def test_tsmuxer(path):
    """tsMuxeRを引数なしで動かして、版を調べる。動かなければNone。"""
    try:
        r = subprocess.run([str(path)], capture_output=True, text=True, timeout=15)
    except Exception:
        return None
    for line in (r.stdout + r.stderr).splitlines():
        if "tsMuxeR version" in line or "tsMuxer version" in line:
            return line.strip()
    return None


def download_dirs():
    dirs = []
    try:
        d = subprocess.run(["xdg-user-dir", "DOWNLOAD"], capture_output=True,
                           text=True, timeout=5).stdout.strip()
        if d:
            dirs.append(Path(d))
    except Exception:
        pass
    for name in ("Downloads", "ダウンロード"):
        dirs.append(Path.home() / name)
    seen, out = set(), []
    for d in dirs:
        if d.is_dir() and d.resolve() not in seen:
            seen.add(d.resolve())
            out.append(d)
    return out


def find_downloaded():
    """ダウンロードフォルダからtsMuxeRらしいファイルを探す（新しい順）。"""
    found = []
    for d in download_dirs():
        for f in d.iterdir():
            n = f.name.lower()
            if f.is_file() and "tsmuxer" in n and not n.endswith(".appimage") and (
                    n.endswith((".zip", ".tar.gz", ".tgz", ".tar.xz")) or f.name in TS_NAMES):
                found.append(f)
    return sorted(found, key=lambda f: f.stat().st_mtime, reverse=True)


def install_tsmuxer(src):
    """zip・tar・本体ファイルからtsMuxeRを取り出して TS_HOME に置く。
    戻り値: (置いた場所 or None, 説明)"""
    src = Path(src)
    TS_HOME.mkdir(parents=True, exist_ok=True)
    dst = TS_HOME / "tsMuxeR"
    n = src.name.lower()
    try:
        if n.endswith(".zip"):
            with zipfile.ZipFile(src) as z:
                members = [m for m in z.namelist() if Path(m).name in TS_NAMES]
                if not members:
                    return None, "このzipの中にtsMuxeR本体が見つかりませんでした。Linux版かどうか確かめてください。"
                with z.open(members[0]) as fi, open(dst, "wb") as fo:
                    shutil.copyfileobj(fi, fo)
        elif n.endswith((".tar.gz", ".tgz", ".tar.xz")):
            with tarfile.open(src) as t:
                members = [m for m in t.getmembers() if m.isfile() and Path(m.name).name in TS_NAMES]
                if not members:
                    return None, "このファイルの中にtsMuxeR本体が見つかりませんでした。"
                with t.extractfile(members[0]) as fi, open(dst, "wb") as fo:
                    shutil.copyfileobj(fi, fo)
        elif src.name in TS_NAMES:
            if src.resolve() != dst.resolve():
                shutil.copyfile(src, dst)
        elif n.endswith(".appimage"):
            return None, ("これは画面つきの tsMuxerGUI（AppImage）です。\n"
                          "かさね窓では、同じページにある「linux」のzipを使ってください。")
        else:
            return None, "このファイルは使えません。tsMuxeRのLinux版のzipを選んでください。"
    except Exception as e:
        return None, f"取り出しに失敗しました：{e}"
    dst.chmod(dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    ver = test_tsmuxer(dst)
    if not ver:
        return None, ("取り出しましたが、動きませんでした。\n"
                      "Windows版やMac版のzipではないか確かめてください。")
    return str(dst), ver


class ShutdownDialog(QDialog):
    """作業が終わったあと、数えてからシャットダウンする画面（取り消しできる）。"""

    def __init__(self, parent, result_text):
        super().__init__(parent)
        self.setWindowTitle("まもなくシャットダウンします")
        self.setModal(False)
        self.left = SHUTDOWN_WAIT
        lay = QVBoxLayout(self)
        r = QLabel(result_text)
        r.setWordWrap(True)
        lay.addWidget(r)
        self.label = QLabel()
        f = self.label.font()
        f.setPointSize(f.pointSize() + 4)
        self.label.setFont(f)
        lay.addWidget(self.label)
        b = QPushButton("シャットダウンをやめる")
        b.setMinimumHeight(40)
        b.clicked.connect(self.stop)
        lay.addWidget(b)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)
        self.update_label()

    def update_label(self):
        self.label.setText(f"あと {self.left} 秒でパソコンの電源を切ります。")

    def tick(self):
        self.left -= 1
        if self.left <= 0:
            self.timer.stop()
            self.label.setText("電源を切っています…")
            if not QProcess.startDetached(SHUTDOWN_CMD[0], SHUTDOWN_CMD[1:]):
                self.label.setText("シャットダウンできませんでした。手で電源を切ってください。")
            return
        self.update_label()

    def stop(self):
        self.timer.stop()
        self.parent().say("■ シャットダウンをやめました。")
        self.close()


PROFILE_JA = {
    "BD-RE": "BD-RE（書き換え型Blu-ray）", "BD-R sequential recording": "BD-R（1回だけ書けるBlu-ray）",
    "BD-R random recording": "BD-R（ランダム記録）", "BD-ROM": "BD-ROM（市販のBlu-ray）",
    "DVD+RW": "DVD+RW", "DVD-RW sequential recording": "DVD-RW", "DVD-RW restricted overwrite": "DVD-RW",
    "DVD+R": "DVD+R", "DVD+R/DL": "DVD+R 2層", "DVD-R sequential recording": "DVD-R",
    "DVD-R/DL sequential recording": "DVD-R 2層", "DVD-RAM": "DVD-RAM", "DVD-ROM": "DVD-ROM",
    "CD-R": "CD-R", "CD-RW": "CD-RW", "CD-ROM": "CD-ROM",
}


def parse_xorriso(out):
    """xorrisoの出力から、必要なところを拾い出す。"""
    d = {"vendor": "", "product": "", "revision": "", "profiles": [], "current_profile": "",
         "write_speeds": [], "read_speed": "", "media": "", "status": "", "summary": "",
         "space": 0, "format_status": "", "formats": [], "regions": []}
    for line in out.splitlines():
        m = re.match(r"Drive type\s*:\s*vendor '(.*?)' product '(.*?)' revision '(.*?)'", line)
        if m:
            d["vendor"], d["product"], d["revision"] = (x.strip() for x in m.groups())
        m = re.match(r"Profile\s*:\s*0x[0-9A-Fa-f]+ \((.*?)\)(.*)", line)
        if m:
            name = m.group(1).strip()
            if name not in d["profiles"]:
                d["profiles"].append(name)
            if "current" in m.group(2):
                d["current_profile"] = name
        m = re.match(r"Write speed\s*:.*?([\d.]+)x([BD]?)", line)
        if m and m.group(1) + "x" not in d["write_speeds"]:
            d["write_speeds"].append(m.group(1) + "x")
        m = re.match(r"Read speed\s*:.*?([\d.]+)x", line)
        if m:
            d["read_speed"] = m.group(1) + "x"
        if line.startswith("Media current:"):
            d["media"] = line.split(":", 1)[1].strip()
        elif line.startswith("Media status :"):
            d["status"] = line.split(":", 1)[1].strip()
        elif line.startswith("Media summary:"):
            d["summary"] = line.split(":", 1)[1].strip()
        elif line.startswith("Media space  :"):
            m = re.search(r"(\d+)s", line)
            if m:
                d["space"] = int(m.group(1)) * 2048
        elif line.startswith("Format status:"):
            d["format_status"] = line.split(":", 1)[1].strip()
        m = re.match(r"Media region\s*:\s*(\d+)\s*,\s*(\d+)\s*,\s*(.*)", line)
        if m:
            d["regions"].append((int(m.group(1)), int(m.group(2)), m.group(3).strip()))
    return d


def status_ja(status):
    if not status:
        return ""
    t = []
    if "blank" in status:
        t.append("空")
    if "written" in status:
        t.append("書き込み済み")
    if "appendable" in status:
        t.append("追記できる")
    if "closed" in status:
        t.append("閉じている（追記できない）")
    if "not present" in status:
        t.append("ディスクが入っていません")
    return "・".join(t) or status


class DriveToolDialog(QDialog):
    """ドライブとディスクの道具：調べる・確かめる・消す・初期化する。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("ドライブとディスクの道具 － かさね窓")
        self.resize(760, 680)
        self.proc = None
        self.out = ""
        lay = QVBoxLayout(self)

        top = QHBoxLayout()
        top.addWidget(QLabel("ドライブ"))
        self.dev = QComboBox()
        self.dev.setMinimumWidth(140)
        top.addWidget(self.dev)
        rb = QPushButton("探し直す")
        rb.clicked.connect(self.refresh)
        top.addWidget(rb)
        top.addStretch()
        lay.addLayout(top)

        self.buttons = []

        def group(title, items):
            box = QGroupBox(title)
            h = QHBoxLayout(box)
            for text, tip, fn in items:
                b = QPushButton(text)
                b.setToolTip(tip)
                b.clicked.connect(fn)
                h.addWidget(b)
                self.buttons.append(b)
            lay.addWidget(box)

        group("ドライブ", [
            ("ドライブの情報", "メーカー・型番・ファームウェア・使えるディスク・書き込み速度", self.drive_info),
            ("トレイを開く", "ディスクを取り出します", lambda: self.run_simple("eject", ["{dev}"], "トレイを開きました")),
            ("トレイを閉じる", "トレイを閉じます（閉じられないドライブもあります）",
             lambda: self.run_simple("eject", ["-t", "{dev}"], "トレイを閉じました")),
        ])
        group("ディスク", [
            ("ディスクの状態", "種類・空か書き込み済みか・使っている量・空き・フォーマットの状態", self.disc_info),
            ("読み取りテスト", "ディスク全体を読んで、読めないところがないか確かめます（時間がかかります）",
             self.read_test),
        ])
        group("BD-RE・DVD-RWなど書き換え型（中身はすべて消えます）", [
            ("すばやく消す", "数秒〜数分で、空のディスクとして使えるようにします", self.quick_erase),
            ("初期化（標準）", "フォーマットし直します。傷んだところを避ける予備領域つき（BD-REで1時間前後かかることがあります）",
             lambda: self.format_disc("full")),
            ("初期化（容量優先）", "予備領域なしでフォーマットします。書ける量が少し増え、書き込みも速くなります",
             lambda: self.format_disc("without_spare")),
        ])

        self.summary = QLabel("ドライブを選んで、ボタンを押してください。")
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.RichText)
        self.summary.setMinimumHeight(110)
        self.summary.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.summary.setStyleSheet("QLabel{background:palette(base);border:1px solid palette(mid);padding:8px;}")
        lay.addWidget(self.summary)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        lay.addWidget(self.bar)
        row = QHBoxLayout()
        row.addWidget(QLabel("くわしい出力（xorriso）"))
        row.addStretch()
        self.stop_btn = QPushButton("止める")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop)
        row.addWidget(self.stop_btn)
        lay.addLayout(row)
        self.raw = QPlainTextEdit()
        self.raw.setReadOnly(True)
        self.raw.setMaximumBlockCount(5000)
        lay.addWidget(self.raw, 1)
        self.refresh()

    # ---------------------------------------- 共通
    def refresh(self):
        cur = self.dev.currentText()
        self.dev.clear()
        drives = list_drives()
        self.dev.addItems(drives)
        if cur in drives:
            self.dev.setCurrentText(cur)
        if not drives:
            self.summary.setText("<b>光学ドライブが見つかりません。</b><br>USBのドライブなら、つないでから「探し直す」を押してください。")

    def device(self):
        d = self.dev.currentText()
        if not d:
            QMessageBox.warning(self, APP_NAME, "ドライブが見つかりません。")
        elif not shutil.which("xorriso"):
            QMessageBox.warning(self, APP_NAME, "xorriso が入っていません。\n端末で  sudo apt install xorriso  を実行してください。")
            return ""
        return d

    def busy(self, on, text=""):
        for b in self.buttons:
            b.setEnabled(not on)
        self.stop_btn.setEnabled(on)
        if on:
            self.summary.setText(text)
            self.bar.setRange(0, 0)

    def run(self, program, args, on_done, progress=None, busy_text="調べています…"):
        self.out = ""
        self.raw.clear()
        if program == "xorriso":
            mp = release_drive(self.dev.currentText())
            if mp:
                self.raw.appendPlainText(f"（自動でマウントされていたディスクを外しました: {mp}）")
        self.raw.appendPlainText("$ " + program + " " + " ".join(args))
        self.busy(True, busy_text)
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)

        def read():
            txt = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
            self.out += txt
            for line in txt.splitlines():
                if progress:
                    pct = progress(line)
                    if pct is not None:
                        self.bar.setRange(0, 100)
                        self.bar.setValue(int(pct))
                if line.strip():
                    self.raw.appendPlainText(line)

        def done(code, status):
            self.busy(False)
            self.bar.setRange(0, 100)
            self.bar.setValue(100 if code == 0 else 0)
            if is_busy(self.out):
                self.summary.setText("<b style='color:#c0392b'>" + BUSY_TEXT.replace("\n", "<br>") + "</b>")
                return
            on_done(code == 0 and status == QProcess.NormalExit, self.out)

        self.proc.readyReadStandardOutput.connect(read)
        self.proc.finished.connect(done)
        self.proc.errorOccurred.connect(
            lambda e: e == QProcess.FailedToStart and (self.busy(False),
                                                     self.summary.setText(f"{program} を起動できませんでした。")))
        self.proc.start(program, args)

    def stop(self):
        if self.proc and self.proc.state() != QProcess.NotRunning:
            self.proc.kill()
            self.summary.setText("止めました。")

    def run_simple(self, program, args, ok_text):
        d = self.device()
        if not d:
            return
        args = [a.replace("{dev}", d) for a in args]
        self.run(program, args, lambda ok, out: self.summary.setText(
            ok_text if ok else "うまくいきませんでした。くわしい出力を見てください。"), busy_text="動かしています…")

    # ---------------------------------------- ドライブの情報
    def drive_info(self):
        d = self.device()
        if d:
            self.run("xorriso", ["-outdev", d, "-list_profiles", "all", "-list_speeds"], self.show_drive)

    def show_drive(self, ok, out):
        p = parse_xorriso(out)
        if not p["vendor"] and not p["profiles"]:
            self.summary.setText("<b>ドライブの情報を読めませんでした。</b> くわしい出力を見てください。")
            return
        names = [PROFILE_JA.get(x, x) for x in p["profiles"]]
        writable = [PROFILE_JA.get(x, x) for x in p["profiles"] if "ROM" not in x]
        bd_write = any(x.startswith("BD-R") for x in p["profiles"])
        html = (f"<b>{p['vendor']} {p['product']}</b>　ファームウェア {p['revision']}<br>"
                f"Blu-rayへの書き込み：<b>{'できます' if bd_write else 'できません'}</b><br>"
                f"書けるディスク：{'、'.join(writable) or '（不明）'}<br>"
                f"読めるディスク：{'、'.join(names) or '（不明）'}<br>")
        if p["write_speeds"]:
            html += f"今のディスクでの書き込み速度：{'・'.join(p['write_speeds'])}<br>"
        elif p["media"] and "not present" not in p["status"]:
            html += "書き込み速度：このディスクでは取得できませんでした<br>"
        else:
            html += "書き込み速度：ディスクを入れると表示されます<br>"
        self.summary.setText(html)

    # ---------------------------------------- ディスクの状態
    def disc_info(self):
        d = self.device()
        if d:
            self.run("xorriso", ["-outdev", d, "-toc", "-tell_media_space", "-list_formats"], self.show_disc)

    def show_disc(self, ok, out):
        p = parse_xorriso(out)
        if not p["media"] or "not present" in p["status"] or p["media"] in ("none", "is not present"):
            self.summary.setText("<b>ディスクが入っていません。</b>")
            return
        kind = PROFILE_JA.get(p["media"], p["media"])
        html = f"<b>{kind}</b>　状態：<b>{status_ja(p['status'])}</b><br>"
        m = re.search(r"(\d+) sessions?, (\d+) data blocks,\s*([\d.]+\w?) data,\s*([\d.]+\w?) free", p["summary"])
        if m:
            def unit(x):
                return re.sub(r"([\d.]+)([kmg]?)$", lambda q: q.group(1) + " " + {"k": "KB", "m": "MB", "g": "GB", "": "B"}[q.group(2)], x)
            html += f"セッション数 {m.group(1)}　使っている量 {unit(m.group(3))}　空き {unit(m.group(4))}<br>"
        if p["space"]:
            html += f"これから書ける量：<b>{fmt_size(p['space'])}</b><br>"
        if p["format_status"]:
            f = p["format_status"]
            fj = ("フォーマット済み" if f.startswith("formatted") else
                  "未フォーマット（書く前に自動でフォーマットされます）" if f.startswith("unformatted") else f)
            html += f"フォーマット：{fj}<br>"
        if "RE" in p["media"] or "RW" in p["media"]:
            html += "<small>書き換え型なので、「すばやく消す」「初期化」が使えます。</small>"
        elif "BD-R" in p["media"] and "blank" not in p["status"]:
            html += "<small>BD-Rは1回しか書けません。このディスクにはもう書けません。</small>"
        self.summary.setText(html)

    # ---------------------------------------- 読み取りテスト
    def read_test(self):
        d = self.device()
        if not d:
            return
        r = QMessageBox.question(self, APP_NAME, "ディスク全体を読んで確かめます。\n"
                                 "書き込み済みの量によっては、数十分〜1時間以上かかります。始めますか？")
        if r != QMessageBox.Yes:
            return

        def prog(line):
            m = re.search(r"(\d+) of\s+(\d+) blocks read", line)
            return int(m.group(1)) * 100 / int(m.group(2)) if m and int(m.group(2)) else None

        self.run("xorriso", ["-indev", d, "-check_media", "--"], self.show_read_test, prog,
                 "ディスクを読んでいます…（途中で「止める」を押せます）")

    def show_read_test(self, ok, out):
        p = parse_xorriso(out)
        if not p["regions"]:
            self.summary.setText("<b>読み取りテストができませんでした。</b>ディスクが空か、読めないディスクかもしれません。")
            return
        good = sum(sz for _, sz, q in p["regions"] if q.startswith("+"))
        bad = [(lba, sz, q) for lba, sz, q in p["regions"] if q.startswith("-")]
        total = sum(sz for _, sz, _ in p["regions"])
        if not bad:
            self.summary.setText(f"<b style='color:#1a7f37'>✓ 全部読めました。</b><br>"
                                 f"読んだ量 {fmt_size(total * 2048)}。読めないところはありません。")
        else:
            badsz = sum(sz for _, sz, _ in bad)
            self.summary.setText(f"<b style='color:#c0392b'>✗ 読めない・読みにくいところがあります。</b><br>"
                                 f"読んだ量 {fmt_size(total * 2048)}のうち、{fmt_size(badsz * 2048)}（{len(bad)}か所）。<br>"
                                 "大事なものなら、別のディスクにも保存しておくと安心です。")

    # ---------------------------------------- 消す・初期化
    def confirm_erase(self, what):
        r = QMessageBox.warning(self, APP_NAME,
                                f"{what}\n\nディスクの中身はすべて消え、元に戻せません。\n本当によろしいですか？",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        return r == QMessageBox.Yes

    @staticmethod
    def pct_progress(line):
        m = re.search(r"([\d.]+)\s*%\s*done", line)
        return float(m.group(1)) if m else None

    def quick_erase(self):
        d = self.device()
        if d and self.confirm_erase("ディスクをすばやく消します。"):
            self.run("xorriso", ["-outdev", d, "-blank", "as_needed"], self.after_erase,
                     self.pct_progress, "消しています…")

    def format_disc(self, how):
        d = self.device()
        label = "初期化（標準）" if how == "full" else "初期化（容量優先）"
        if d and self.confirm_erase(f"ディスクを{label}します。BD-REでは1時間前後かかることがあります。"):
            self.run("xorriso", ["-outdev", d, "-format", how], self.after_erase,
                     self.pct_progress, f"{label}しています…（途中で止めないでください）")

    def after_erase(self, ok, out):
        if ok:
            self.summary.setText("<b style='color:#1a7f37'>✓ 終わりました。</b> 空のディスクとして使えます。")
        elif "Unsuitable media" in out or "not applicable" in out.lower() or "does not apply" in out:
            self.summary.setText("<b>このディスクは消したり初期化したりできません。</b><br>"
                                 "BD-R・DVD-Rなど1回だけ書けるディスクや、市販のディスクは対象外です。")
        else:
            self.summary.setText("<b style='color:#c0392b'>うまくいきませんでした。</b> くわしい出力を見てください。")

    def closeEvent(self, e):
        if self.proc and self.proc.state() != QProcess.NotRunning:
            r = QMessageBox.question(self, APP_NAME, "まだ動いています。止めて閉じますか？\n"
                                     "（初期化の途中で止めると、もう一度初期化が必要になります）")
            if r != QMessageBox.Yes:
                e.ignore()
                return
            self.proc.kill()
            self.proc.waitForFinished(3000)
        e.accept()


class TsSetupDialog(QDialog):
    """tsMuxeRの準備を手伝う画面。"""

    def __init__(self, parent, current=""):
        super().__init__(parent)
        self.setWindowTitle("tsMuxeRの準備")
        self.resize(620, 480)
        self.path = current
        lay = QVBoxLayout(self)

        self.state = QLabel()
        self.state.setWordWrap(True)
        lay.addWidget(self.state)

        b1 = QGroupBox("手順1　tsMuxeRをダウンロードする")
        l1 = QVBoxLayout(b1)
        t = QLabel("下のボタンで配布ページを開き、いちばん上の版の「Assets」から、名前に "
                   "<b>linux</b> が入っている <b>.zip</b> をダウンロードしてください。"
                   "（AppImageや、win・macの入ったものではありません）")
        t.setWordWrap(True)
        l1.addWidget(t)
        ob = QPushButton("配布ページを開く（GitHub）")
        ob.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(TS_PAGE)))
        l1.addWidget(ob)
        lay.addWidget(b1)

        b2 = QGroupBox("手順2　ダウンロードしたファイルを選ぶ（展開しなくて大丈夫です）")
        l2 = QVBoxLayout(b2)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda it: self.install(it.data(Qt.UserRole)))
        l2.addWidget(self.list)
        r = QHBoxLayout()
        rb = QPushButton("ダウンロードフォルダを探し直す")
        rb.clicked.connect(self.refresh)
        ub = QPushButton("選んだものを使う")
        ub.clicked.connect(self.use_selected)
        fb = QPushButton("ほかのファイルを選ぶ…")
        fb.clicked.connect(self.pick_file)
        r.addWidget(rb)
        r.addWidget(ub)
        r.addWidget(fb)
        l2.addLayout(r)
        lay.addWidget(b2)

        self.msg = QLabel()
        self.msg.setWordWrap(True)
        lay.addWidget(self.msg)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("この設定で使う")
        bb.button(QDialogButtonBox.Cancel).setText("閉じる")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        self.ok_btn = bb.button(QDialogButtonBox.Ok)
        lay.addWidget(bb)

        self.show_state()
        self.refresh()

    def show_state(self):
        ver = test_tsmuxer(self.path) if self.path else None
        if ver:
            self.state.setText(f"<b style='color:#1a7f37'>✓ 使えます</b>　{ver}<br><small>{self.path}</small>")
        else:
            self.state.setText("<b style='color:#c0392b'>✗ tsMuxeRがまだ使えません。</b>"
                               "　下の手順で準備しましょう（1回だけで大丈夫です）。")
        self.ok_btn.setEnabled(bool(ver))

    def refresh(self):
        self.list.clear()
        files = find_downloaded()
        for f in files:
            it = QListWidgetItem(f"{f.name}　（{f.parent}）")
            it.setData(Qt.UserRole, str(f))
            self.list.addItem(it)
        if files:
            self.list.setCurrentRow(0)
            self.msg.setText("ダウンロードフォルダで見つかりました。いちばん上が新しいものです。")
        else:
            self.msg.setText("ダウンロードフォルダにはまだありません。手順1でダウンロードしたら"
                             "「探し直す」を押してください。")

    def use_selected(self):
        it = self.list.currentItem()
        if it:
            self.install(it.data(Qt.UserRole))

    def pick_file(self):
        f, _ = QFileDialog.getOpenFileName(self, "tsMuxeRのファイルを選ぶ", str(Path.home()),
                                           "tsMuxeR (*.zip *.tar.gz *.tgz *.tar.xz tsMuxeR tsmuxer);;すべて (*)")
        if f:
            self.install(f)

    def install(self, f):
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            path, text = install_tsmuxer(f)
        finally:
            QApplication.restoreOverrideCursor()
        if path:
            self.path = path
            self.msg.setText(f"<b>準備できました！</b> {path} に置きました。"
                             "「この設定で使う」を押してください。")
        else:
            self.msg.setText("<b style='color:#c0392b'>うまくいきませんでした。</b> " + text.replace("\n", "<br>"))
        self.show_state()


def can_copy_video(info):
    """映像を作り直さずにそのまま使えそうか。"""
    v = info.get("v")
    if not v:
        return False
    if v["codec"] != "h264":
        return False
    if v["pix_fmt"] not in ("yuv420p", "yuvj420p"):
        return False
    if v.get("vfr"):
        return False
    if v["level"] and v["level"] > 41:
        return False
    return True


def detect_vaapi():
    """GPU（VAAPI）でH.264を作れるか試し、使える装置の場所を返す。使えなければ空文字。
    GeForceとRadeonが両方ある場合などに備えて、装置を順番に試す。"""
    if not shutil.which("ffmpeg"):
        return ""
    for dev in sorted(Path("/dev/dri").glob("renderD*")) if Path("/dev/dri").is_dir() else []:
        try:
            r = subprocess.run(
                ["ffmpeg", "-v", "error", "-init_hw_device", f"vaapi=va:{dev}",
                 "-filter_hw_device", "va", "-f", "lavfi",
                 "-i", "testsrc2=s=1920x1080:r=30", "-t", "0.5",
                 "-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi",
                 "-profile:v", "high", "-f", "null", "-"],
                capture_output=True, text=True, timeout=30)
        except Exception:
            continue
        if r.returncode == 0:
            return str(dev)
    return ""


def list_drives():
    """光学ドライブ（/dev/sr0 など）の一覧。"""
    return [str(p) for p in sorted(Path("/dev").glob("sr[0-9]*"))]


BUSY_TEXT = ("ドライブがほかで使われています。\n"
             "ディスクをファイルマネージャーやK3bなどで開いていたら、閉じてからもう一度試してください。")


def release_drive(dev):
    """Ubuntuが自動でマウントしたディスクを外す（xorrisoがドライブを使えるように）。
    外したらその場所を、外す必要がなければ空文字を返す。sudoはいらない。"""
    if not dev or dev.startswith("stdio:"):
        return ""
    try:
        mp = subprocess.run(["findmnt", "-n", "-o", "TARGET", "-S", dev],
                            capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:
        return ""
    if not mp:
        return ""
    for cmd in (["udisksctl", "unmount", "-b", dev], ["umount", dev]):
        if shutil.which(cmd[0]):
            try:
                if subprocess.run(cmd, capture_output=True, timeout=30).returncode == 0:
                    return mp
            except Exception:
                pass
    return ""


def is_busy(out):
    return "busy" in out.lower() and ("Cannot acquire drive" in out or "Cannot open busy" in out)


def media_info(dev):
    """xorrisoでドライブに入っているディスクを調べる。
    戻り値: {"ok":bool, "kind":str, "blank":bool, "rewritable":bool, "space":バイト数, "text":説明}"""
    info = {"ok": False, "kind": "", "blank": False, "rewritable": False, "space": 0, "text": ""}
    if not shutil.which("xorriso"):
        info["text"] = "xorrisoが入っていません（sudo apt install xorriso）"
        return info
    release_drive(dev)
    try:
        r = subprocess.run(["xorriso", "-outdev", dev, "-toc", "-tell_media_space"],
                           capture_output=True, text=True, timeout=120)
    except Exception as e:
        info["text"] = f"ドライブを調べられませんでした：{e}"
        return info
    out = r.stdout + r.stderr
    if is_busy(out):
        info["text"] = BUSY_TEXT.replace("\n", " ")
        return info
    status = ""
    for line in out.splitlines():
        if line.startswith("Media current:"):
            info["kind"] = line.split(":", 1)[1].strip()
        elif line.startswith("Media status :"):
            status = line.split(":", 1)[1].strip()
        elif line.startswith("Media space  :"):
            m = re.search(r"(\d+)s", line)
            if m:
                info["space"] = int(m.group(1)) * 2048
    k = info["kind"].lower()
    if not info["kind"] or "not present" in status or k in ("none", "is not present", ""):
        info["text"] = "ディスクが入っていません"
        return info
    info["blank"] = "blank" in status
    info["rewritable"] = ("-re" in k or "rw" in k or "overwrite" in k)
    info["ok"] = True
    state = "空" if info["blank"] else "書き込み済み"
    info["text"] = f"{info['kind']}（{state}）　書ける量 {fmt_size(info['space'])}"
    return info


def copy_problem(infos):
    """映像をそのまま使えない理由を返す。使えるなら空文字。"""
    bad = [Path(i["path"]).name for i in infos if not can_copy_video(i)]
    if bad:
        return ("H.264以外や、フレームの間隔が一定でない（可変fps）など、"
                "そのまま使えない動画があります：\n" + "\n".join(bad))
    first = infos[0]["v"]
    diff = []
    for i in infos[1:]:
        v = i["v"]
        if (v["w"], v["h"], v["fps_str"]) != (first["w"], first["h"], first["fps_str"]):
            diff.append(f'{Path(i["path"]).name}（{v["w"]}x{v["h"]} {v["fps"]:.3f}fps）')
    if diff:
        return (f'1本目（{first["w"]}x{first["h"]} {first["fps"]:.3f}fps）と、画面サイズか'
                "フレームレートが違う動画があります：\n" + "\n".join(diff))
    return ""


def dir_size(p):
    p = Path(p)
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


# ---------------------------------------------------------------- 画面
class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {VERSION} － 動画をBlu-ray（BDMV）にまとめる")
        self.resize(920, 800)
        self.setAcceptDrops(True)
        self.settings = QSettings(APP_ID, APP_ID)

        self.proc = None
        self.burning = False
        self.burn_dev = ""
        self.steps = []
        self.step_index = 0
        self.work_dir = None
        self.converted = []
        self.cancelled = False

        lay = QVBoxLayout(self)

        # --- ファイル一覧
        box = QGroupBox("1. 動画を並べる（この順番で1本につながります。ドラッグ＆ドロップでも追加できます）")
        bl = QVBoxLayout(box)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["ファイル", "長さ", "映像", "音声", "判定"])
        self.tree.setRootIsDecorated(False)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setColumnWidth(0, 300)
        self.tree.setColumnWidth(1, 100)
        self.tree.setColumnWidth(2, 190)
        self.tree.setColumnWidth(3, 110)
        bl.addWidget(self.tree)
        row = QHBoxLayout()
        for text, fn in (("追加…", self.add_dialog), ("削除", self.remove_sel),
                         ("▲ 上へ", lambda: self.move_sel(-1)),
                         ("▼ 下へ", lambda: self.move_sel(1)),
                         ("全部消す", lambda: (self.tree.clear(), self.update_total()))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch()
        self.total_label = QLabel("合計 0本")
        row.addWidget(self.total_label)
        bl.addLayout(row)
        lay.addWidget(box, 3)

        # --- 設定
        box2 = QGroupBox("2. 作り方")
        fl = QFormLayout(box2)

        self.mode = QComboBox()
        self.mode.addItem("おまかせ：そろっていれば速く、混ざっていれば作り直す（おすすめ）", "auto")
        self.mode.addItem("速い：映像はそのまま（H.264のみ・全部同じ画面サイズの時）", "copy")
        self.mode.addItem("確実：映像もBlu-ray向けに作り直す（時間がかかります）", "encode")
        fl.addRow("映像", self.mode)

        self.abitrate = QComboBox()
        for b in ("640k", "448k", "384k", "256k"):
            self.abitrate.addItem(f"AC3 {b}", b)
        fl.addRow("音声", self.abitrate)

        self.out_type = QComboBox()
        self.out_type.addItem("BDMVフォルダ（K3bなどで焼く）", "folder")
        self.out_type.addItem("ISOファイル（1つのファイル）", "iso")
        self.out_type.addItem("ディスクに書き込む（ISOを作ってそのまま焼く）", "burn")
        fl.addRow("出力の形", self.out_type)

        drow = QHBoxLayout()
        self.drive_box = QComboBox()
        self.drive_box.setMinimumWidth(110)
        db = QPushButton("ディスクを調べる")
        db.clicked.connect(self.check_media)
        self.media_label = QLabel("")
        drow.addWidget(self.drive_box)
        drow.addWidget(db)
        tb2 = QPushButton("ドライブとディスクの道具…")
        tb2.clicked.connect(self.open_drive_tool)
        self.drive_tool_btn = tb2
        drow.addWidget(tb2)
        drow.addWidget(self.media_label, 1)
        fl.addRow("書き込むドライブ", drow)
        brow = QHBoxLayout()
        self.verify_box = QCheckBox("書いたあと読み比べて確かめる（時間が倍くらいかかります）")
        self.verify_box.setChecked(self.settings.value("verify", "true") == "true")
        self.del_iso_box = QCheckBox("焼けたらISOを消す")
        brow.addWidget(self.verify_box)
        brow.addWidget(self.del_iso_box)
        brow.addStretch()
        fl.addRow("", brow)
        self.refresh_drives()

        orow = QHBoxLayout()
        self.out_edit = QLineEdit(self.settings.value("out_dir", str(Path.home() / "Videos")))
        ob = QPushButton("選ぶ…")
        ob.clicked.connect(self.choose_out)
        orow.addWidget(self.out_edit)
        orow.addWidget(ob)
        fl.addRow("保存先フォルダ", orow)

        self.name_edit = QLineEdit(self.settings.value("disc_name", "MY_BLURAY"))
        fl.addRow("ディスク名", self.name_edit)

        self.chapters = QCheckBox("動画のつなぎ目にチャプターを入れる")
        self.chapters.setChecked(True)
        self.use_gpu_box = QCheckBox("作り直しにGPUを使って速くする（使えないときは自動でCPU）")
        self.use_gpu_box.setChecked(self.settings.value("use_gpu", "true") == "true")
        self.keep_work = QCheckBox("途中のファイルを残す（調べ物用）")
        crow = QHBoxLayout()
        crow.addWidget(self.chapters)
        crow.addWidget(self.keep_work)
        crow2 = QHBoxLayout()
        crow2.addWidget(self.use_gpu_box)
        crow2.addStretch()
        self.shutdown_box = QCheckBox("終わったらパソコンの電源を切る（寝ている間に作るとき）")
        crow3 = QHBoxLayout()
        crow3.addWidget(self.shutdown_box)
        crow3.addStretch()
        crow.addStretch()
        fl.addRow("", crow)
        fl.addRow("", crow2)
        fl.addRow("", crow3)

        trow = QHBoxLayout()
        saved = self.settings.value("tsmuxer", "") or ""
        if not (saved and os.access(saved, os.X_OK)):
            saved = find_tsmuxer()
        self.ts_edit = QLineEdit(saved)
        self.ts_edit.setPlaceholderText("tsMuxeRが見つかりません。場所を指定してください")
        tb = QPushButton("選ぶ…")
        tb.clicked.connect(self.choose_ts)
        hb = QPushButton("準備を手伝う…")
        hb.clicked.connect(self.open_ts_setup)
        trow.addWidget(self.ts_edit)
        trow.addWidget(tb)
        trow.addWidget(hb)
        fl.addRow("tsMuxeRの場所", trow)
        lay.addWidget(box2)

        # --- 実行
        rrow = QHBoxLayout()
        self.run_btn = QPushButton("3. Blu-rayを作る")
        self.run_btn.setMinimumHeight(40)
        self.run_btn.clicked.connect(self.start)
        self.stop_btn = QPushButton("中止")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.cancel)
        self.burn_btn = QPushButton("ISOを焼く…")
        self.burn_btn.setMinimumHeight(40)
        self.burn_btn.setToolTip("前に作ったISOファイルを、ディスクに書き込むだけ")
        self.burn_btn.clicked.connect(self.burn_existing)
        rrow.addWidget(self.run_btn, 3)
        rrow.addWidget(self.burn_btn, 1)
        rrow.addWidget(self.stop_btn, 1)
        lay.addLayout(rrow)

        self.status = QLabel("動画を追加してください。")
        lay.addWidget(self.status)
        self.bar = QProgressBar()
        lay.addWidget(self.bar)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(20000)
        lay.addWidget(self.log, 2)

        if not shutil.which("ffmpeg"):
            self.say("⚠ ffmpegが見つかりません。端末で  sudo apt install ffmpeg  を実行してください。")
        if not self.ts_edit.text():
            self.say("⚠ tsMuxeRがまだ準備できていません。「準備を手伝う…」から案内します。")
            QTimer.singleShot(300, self.open_ts_setup)

    # ---------------------------------------------------- ファイル操作
    def say(self, text):
        self.log.appendPlainText(text)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls()]
        self.add_files(sorted(paths))

    def add_dialog(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "動画を選ぶ", self.settings.value("in_dir", str(Path.home())),
            "動画 (*.mp4 *.m4v *.mov *.mkv *.ts *.m2ts *.mts *.avi *.webm);;すべて (*)")
        if files:
            self.settings.setValue("in_dir", str(Path(files[0]).parent))
            self.add_files(files)

    def add_files(self, paths):
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            for p in paths:
                p = Path(p)
                if p.is_dir() or p.suffix.lower() not in VIDEO_EXTS:
                    continue
                info = probe(p)
                if not info or not info["v"]:
                    self.say(f"✗ 読めませんでした: {p.name}")
                    continue
                v, a = info["v"], info["a"]
                it = QTreeWidgetItem([
                    p.name, fmt_time(info["duration"])[:8],
                    f'{v["codec"]} {v["w"]}x{v["h"]} {v["fps"]:.3f}fps',
                    f'{a["codec"]} {a["ch"]}ch' if a else "なし（無音を入れます）",
                    "",
                ])
                it.setData(0, Qt.UserRole, info)
                it.setToolTip(0, str(p))
                self.tree.addTopLevelItem(it)
        finally:
            QApplication.restoreOverrideCursor()
        self.update_total()

    def remove_sel(self):
        for it in self.tree.selectedItems():
            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(it))
        self.update_total()

    def move_sel(self, d):
        it = self.tree.currentItem()
        if not it:
            return
        i = self.tree.indexOfTopLevelItem(it)
        j = i + d
        if 0 <= j < self.tree.topLevelItemCount():
            self.tree.takeTopLevelItem(i)
            self.tree.insertTopLevelItem(j, it)
            self.tree.setCurrentItem(it)
            self.update_total()

    def infos(self):
        return [self.tree.topLevelItem(i).data(0, Qt.UserRole)
                for i in range(self.tree.topLevelItemCount())]

    def update_total(self):
        inf = self.infos()
        total = sum(i["duration"] for i in inf)
        self.total_label.setText(f"合計 {len(inf)}本・{fmt_time(total)[:8]}")
        if inf:
            first = inf[0]["v"]
            for n in range(self.tree.topLevelItemCount()):
                it = self.tree.topLevelItem(n)
                i = it.data(0, Qt.UserRole)
                v = i["v"]
                if v.get("vfr"):
                    txt = "作り直し（可変fps）"
                elif not can_copy_video(i):
                    txt = "作り直し（形式）"
                elif (v["w"], v["h"]) != (first["w"], first["h"]):
                    txt = "作り直し（サイズ違い）"
                elif v["fps_str"] != first["fps_str"]:
                    txt = "作り直し（fps違い）"
                else:
                    txt = "そのまま可"
                it.setText(4, txt)
        self.status.setText("準備ができたら「3. Blu-rayを作る」を押してください。" if inf
                            else "動画を追加してください。")

    def choose_out(self):
        d = QFileDialog.getExistingDirectory(self, "保存先フォルダ", self.out_edit.text())
        if d:
            self.out_edit.setText(d)

    def open_drive_tool(self):
        dlg = DriveToolDialog(self)
        if self.drive_box.currentText():
            dlg.dev.setCurrentText(self.drive_box.currentText())
        dlg.exec()
        self.refresh_drives()

    def refresh_drives(self):
        cur = self.drive_box.currentText()
        self.drive_box.clear()
        drives = list_drives()
        self.drive_box.addItems(drives)
        if cur in drives:
            self.drive_box.setCurrentText(cur)
        if not drives:
            self.media_label.setText("光学ドライブが見つかりません")

    def check_media(self):
        self.refresh_drives()
        dev = self.drive_box.currentText()
        if not dev:
            return None
        QApplication.setOverrideCursor(Qt.WaitCursor)
        self.media_label.setText("調べています…")
        QApplication.processEvents()
        try:
            info = media_info(dev)
        finally:
            QApplication.restoreOverrideCursor()
        self.media_label.setText(info["text"])
        return info

    def confirm_media(self, iso_size=0):
        """書き込む前のディスク確認。よければTrue。"""
        if not shutil.which("xorriso"):
            QMessageBox.warning(self, APP_NAME, "書き込みに使う xorriso が入っていません。\n"
                                "端末で  sudo apt install xorriso  を実行してください。")
            return False
        info = self.check_media()
        if info is None:
            QMessageBox.warning(self, APP_NAME, "光学ドライブが見つかりません。")
            return False
        if not info["ok"]:
            QMessageBox.warning(self, APP_NAME, info["text"] + "\nディスクを入れてから、もう一度押してください。")
            return False
        if not info["blank"]:
            if not info["rewritable"]:
                QMessageBox.warning(self, APP_NAME, "このディスクはもう書き込み済みです（BD-Rなどは1回しか書けません）。\n"
                                    "新しいディスクを入れてください。")
                return False
            r = QMessageBox.question(self, APP_NAME,
                                     f"{info['kind']} に入っている中身は、すべて消えて上書きされます。\n"
                                     "よろしいですか？")
            if r != QMessageBox.Yes:
                return False
        if iso_size and info["space"] and iso_size > info["space"]:
            QMessageBox.warning(self, APP_NAME, f"ISO（{fmt_size(iso_size)}）がディスク"
                                f"（{fmt_size(info['space'])}）に入りません。")
            return False
        self.burn_dev = self.drive_box.currentText()
        self.burn_space = info["space"]
        return True

    def open_ts_setup(self):
        dlg = TsSetupDialog(self, self.ts_edit.text().strip())
        if dlg.exec() == QDialog.Accepted and dlg.path:
            self.ts_edit.setText(dlg.path)
            self.settings.setValue("tsmuxer", dlg.path)
            self.say(f"✓ tsMuxeRの準備ができました: {dlg.path}")
            return True
        return False

    def choose_ts(self):
        f, _ = QFileDialog.getOpenFileName(self, "tsMuxeRを選ぶ", str(Path.home()))
        if f:
            self.ts_edit.setText(f)

    # ---------------------------------------------------- 実行前の確認
    def check_before(self, infos, mode):
        if not infos:
            return "動画を追加してください。"
        if not shutil.which("ffmpeg"):
            return "ffmpegが見つかりません。sudo apt install ffmpeg で入れてください。"
        ts = self.ts_edit.text().strip()
        if not ts or not os.access(ts, os.X_OK) or not test_tsmuxer(ts):
            return "TSMUXER"
        out = Path(self.out_edit.text()).expanduser()
        if not out.is_dir():
            return "保存先フォルダがありません。"
        return ""

    # ---------------------------------------------------- 実行
    def start(self):
        infos = self.infos()
        mode = self.mode.currentData()
        err = self.check_before(infos, mode)
        if err == "TSMUXER":
            if not self.open_ts_setup():
                return
            err = self.check_before(infos, mode)
            if err == "TSMUXER":
                return
        if err:
            QMessageBox.warning(self, APP_NAME, err)
            return

        problem = copy_problem(infos)
        if mode == "auto":
            mode = "encode" if problem else "copy"
        elif mode == "copy" and problem:
            r = QMessageBox.question(
                self, APP_NAME,
                problem + "\n\nこのままでは速いモードで作れません。\n"
                "「確実」モード（映像を作り直す）で作りますか？")
            if r != QMessageBox.Yes:
                return
            mode = "encode"

        name = "".join(c for c in self.name_edit.text().strip() if c.isalnum() or c in "_-") or "MY_BLURAY"
        out_dir = Path(self.out_edit.text()).expanduser()
        self.burning = self.out_type.currentData() == "burn"
        self.iso_made_here = self.burning
        if self.burning and not self.confirm_media():
            return
        if self.out_type.currentData() in ("iso", "burn"):
            self.target = out_dir / f"{name}.iso"
        else:
            self.target = out_dir / name
        if self.target.exists():
            r = QMessageBox.question(self, APP_NAME, f"{self.target.name} はもうあります。上書きしますか？")
            if r != QMessageBox.Yes:
                return
            if self.target.is_dir():
                shutil.rmtree(self.target)
            else:
                self.target.unlink()

        self.settings.setValue("out_dir", str(out_dir))
        self.settings.setValue("disc_name", name)
        self.settings.setValue("tsmuxer", self.ts_edit.text().strip())

        cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "kasanemado"
        self.work_dir = cache / time.strftime("work-%Y%m%d-%H%M%S")
        self.work_dir.mkdir(parents=True, exist_ok=True)

        self.infos_run = infos
        self.mode_run = mode
        self.total_dur = sum(i["duration"] for i in infos) or 1.0
        self.done_dur = 0.0
        self.settings.setValue("use_gpu", "true" if self.use_gpu_box.isChecked() else "false")
        self.gpu_dev = ""
        if mode == "encode" and self.use_gpu_box.isChecked():
            self.status.setText("GPUが使えるか調べています…")
            QApplication.processEvents()
            self.gpu_dev = detect_vaapi()
        self.converted = []
        self.cancelled = False
        self.step_index = 0
        self.steps = [("ffmpeg", i) for i in range(len(infos))] + [("tsmuxer", None)]
        if self.burning:
            self.steps.append(("burn", None))
            if self.verify_box.isChecked():
                self.steps.append(("verify", None))
        self.settings.setValue("verify", "true" if self.verify_box.isChecked() else "false")

        self.log.clear()
        self.say(f"■ {APP_NAME} {VERSION}　{len(infos)}本 → {self.target}")
        self.say(f"  作業フォルダ: {self.work_dir}")
        if mode == "copy":
            self.say("  映像：そのまま使います（速い）")
        else:
            self.say(f"  映像：1920x1080・{bd_fps(infos[0]['v']['fps'])[1]:.3f}fps に作り直します（確実）")
            if problem:
                self.say("  理由：" + problem.splitlines()[0])
            if self.gpu_dev:
                self.say(f"  作り直しはGPUで行います（{self.gpu_dev}）")
            else:
                self.say("  作り直しはCPUで行います" +
                         ("（GPUは使えませんでした）" if self.use_gpu_box.isChecked() else ""))
        self.set_running(True)
        self.next_step()

    def set_running(self, on):
        self.run_btn.setEnabled(not on)
        self.burn_btn.setEnabled(not on)
        self.drive_tool_btn.setEnabled(not on)
        self.stop_btn.setEnabled(on)
        self.tree.setEnabled(not on)
        self.keep_awake(on)

    def keep_awake(self, on):
        """作っている間はスリープしないようにする（systemd-inhibit）。"""
        if on:
            if shutil.which("systemd-inhibit") and not getattr(self, "inhibit", None):
                self.inhibit = QProcess(self)
                self.inhibit.start("systemd-inhibit", [
                    "--what=idle:sleep", f"--who={APP_NAME}",
                    "--why=Blu-rayを作っています", "--mode=block", "sleep", "infinity"])
        else:
            inh = getattr(self, "inhibit", None)
            if inh:
                inh.kill()
                inh.waitForFinished(2000)
                self.inhibit = None

    def save_log(self):
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            p = LOG_DIR / "last-log.txt"
            self.say(f"  ログを保存しました: {p}")
            p.write_text(self.log.toPlainText(), encoding="utf-8")
            return p
        except Exception:
            return None

    def maybe_shutdown(self, text):
        """電源を切る設定なら、数えてから切る。切るならTrue。"""
        if not self.shutdown_box.isChecked():
            return False
        self.shutdown_dlg = ShutdownDialog(self, text)
        self.shutdown_dlg.show()
        return True

    def next_step(self):
        if self.cancelled:
            return
        if self.step_index >= len(self.steps):
            self.finish_ok()
            return
        kind, idx = self.steps[self.step_index]
        if kind == "ffmpeg":
            self.run_ffmpeg(idx)
        elif kind == "tsmuxer":
            self.run_tsmuxer()
        elif kind == "burn":
            self.run_burn()
        elif kind == "verify":
            self.run_verify()

    def run_ffmpeg(self, idx):
        info = self.infos_run[idx]
        src = info["path"]
        dst = self.work_dir / f"{idx + 1:03d}.mkv"
        self.cur_dst = dst
        self.cur_dur = info["duration"] or 1.0
        n = len(self.infos_run)
        self.status.setText(f"変換中 {idx + 1}/{n}: {Path(src).name}")
        self.say(f"\n▶ [{idx + 1}/{n}] {Path(src).name}")

        args = ["-hide_banner", "-y", "-nostats", "-progress", "pipe:1"]
        if self.mode_run != "copy" and self.gpu_dev:
            args += ["-init_hw_device", f"vaapi=va:{self.gpu_dev}", "-filter_hw_device", "va"]
        args += ["-i", src]
        has_audio = info["a"] is not None
        if not has_audio:
            args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
        args += ["-map", "0:v:0", "-map", "0:a:0" if has_audio else "1:a:0",
                 "-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn"]

        if self.mode_run == "copy":
            args += ["-c:v", "copy"]
        else:
            first = self.infos_run[0]["v"]
            fps, fps_val = bd_fps(first["fps"])
            g = max(1, round(fps_val))
            vf = ("scale=1920:1080:force_original_aspect_ratio=decrease,"
                  "pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=" + fps)
            if self.gpu_dev:
                args += [
                    "-vf", vf + ",format=nv12,hwupload",
                    "-c:v", "h264_vaapi", "-profile:v", "high", "-level", "41",
                    "-rc_mode", "VBR", "-b:v", "20M", "-maxrate", "35M", "-bufsize", "30M",
                    "-g", str(g), "-aud", "1",
                ]
            else:
                args += [
                    "-vf", vf + ",format=yuv420p",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "18",
                    "-profile:v", "high", "-level:v", "4.1",
                    "-x264-params", f"bluray-compat=1:vbv-maxrate=35000:vbv-bufsize=30000:"
                                    f"keyint={g}:min-keyint=1:bframes=3:b-pyramid=strict:"
                                    f"slices=4:aud=1:nal-hrd=vbr",
                ]

        # つなぎ目で困らないよう、全部の動画のチャンネル数をそろえる（最低2ch・最大5.1ch）
        ch = max([2] + [min(i["a"]["ch"] or 2, 6) for i in self.infos_run if i["a"]])
        # 音声の時刻の乱れ（重なり・すき間）を直し、長さを映像にぴったり合わせる
        args += ["-af", "aresample=async=1:first_pts=0,apad",
                 "-c:a", "ac3", "-b:a", self.abitrate.currentData(),
                 "-ar", "48000", "-ac", str(ch), "-shortest"]
        args += [str(dst)]

        self.start_proc("ffmpeg", args, self.on_ffmpeg_out, self.on_ffmpeg_done)

    def on_ffmpeg_out(self, text):
        for line in text.splitlines():
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    t = int(line.split("=", 1)[1]) / 1_000_000
                except ValueError:
                    continue
                t = min(t, self.cur_dur)
                # 全体の9割を変換、1割をtsMuxeRに割り当てる
                self.bar.setValue(int((self.done_dur + t) / self.total_dur * 90))

    def on_ffmpeg_done(self, ok):
        if not ok:
            if self.mode_run != "copy" and self.gpu_dev:
                # GPUでうまくいかなかったら、最初からCPUでやり直す（つなぎ目をそろえるため）
                self.say("\n⚠ GPUでの作り直しがうまくいきませんでした。最初からCPUでやり直します。")
                self.gpu_dev = ""
                self.converted = []
                self.done_dur = 0.0
                self.step_index = 0
                self.bar.setValue(0)
                return self.next_step()
            return self.fail("ffmpegの変換に失敗しました。下のログを見てください。")
        info = probe(self.cur_dst)
        dur = info["duration"] if info else self.cur_dur
        self.converted.append((self.cur_dst, dur))
        self.done_dur += self.cur_dur
        self.say(f"  ✓ できました（{fmt_time(dur)[:8]}）")
        self.step_index += 1
        self.next_step()

    def run_tsmuxer(self):
        self.status.setText("Blu-rayの形にまとめています（tsMuxeR）…")
        self.say("\n▶ tsMuxeRでまとめます")
        files = "+".join(f'"{p}"' for p, _ in self.converted)

        opts = ["--no-pcr-on-video-pid", "--new-audio-pes", "--blu-ray", "--vbr",
                "--vbv-len=500", f'--label="{self.name_edit.text().strip() or "MY_BLURAY"}"']
        if self.chapters.isChecked():
            marks, t = [], 0.0
            for _, d in self.converted:
                marks.append(fmt_time(t))
                t += d
            opts.append("--custom-chapters=" + ";".join(marks))
        else:
            opts.append("--auto-chapters=0")

        meta = (
            "MUXOPT " + " ".join(opts) + "\n"
            f"V_MPEG4/ISO/AVC, {files}, track=1\n"
            f"A_AC3, {files}, track=2\n"
        )
        meta_path = self.work_dir / "kasanemado.meta"
        meta_path.write_text(meta, encoding="utf-8")
        self.say("  （設定ファイル）\n" + meta.strip())

        self.start_proc(self.ts_edit.text().strip(), [str(meta_path), str(self.target)],
                        self.on_ts_out, self.on_ts_done)

    def on_ts_out(self, text):
        for line in text.splitlines():
            line = line.strip()
            if "% complete" in line:
                try:
                    pct = float(line.split("%")[0])
                    self.bar.setValue(90 + int(pct / 10))
                except ValueError:
                    pass
            elif line:
                self.say("  " + line)

    def on_ts_done(self, ok):
        if not ok:
            return self.fail("tsMuxeRでの作成に失敗しました。下のログを見てください。")
        self.step_index += 1
        self.next_step()

    # ---------------------------------------------------- 書き込み
    def burn_existing(self):
        f, _ = QFileDialog.getOpenFileName(self, "焼くISOファイルを選ぶ", self.out_edit.text(),
                                           "ISO (*.iso);;すべて (*)")
        if not f:
            return
        iso = Path(f)
        if not self.confirm_media(iso.stat().st_size):
            return
        self.target = iso
        self.burning = True
        self.iso_made_here = False
        self.work_dir = None
        self.cancelled = False
        self.step_index = 0
        self.steps = [("burn", None)] + ([("verify", None)] if self.verify_box.isChecked() else [])
        self.log.clear()
        self.say(f"■ {APP_NAME} {VERSION}　ISOを焼きます: {iso} → {self.burn_dev}")
        self.set_running(True)
        self.next_step()

    def run_burn(self):
        iso = self.target
        mp = release_drive(self.burn_dev)
        if mp:
            self.say(f"  自動でマウントされていたディスクを外しました: {mp}")
        size = iso.stat().st_size
        if self.burn_space and size > self.burn_space:
            return self.fail(f"ISO（{fmt_size(size)}）がディスク（{fmt_size(self.burn_space)}）に入りません。"
                             f"\nISOは残してあります: {iso}")
        self.status.setText(f"ディスクに書き込んでいます（{fmt_size(size)}）… 途中で止めないでください")
        self.say(f"\n▶ 書き込みます: {iso.name} → {self.burn_dev}")
        self.burn_out = ""
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.start_proc("xorriso", ["-as", "cdrecord", "-v", f"dev={self.burn_dev}",
                                    "blank=as_needed", "stream_recording=on", str(iso)],
                        self.on_burn_out, self.on_burn_done)

    def on_burn_out(self, text):
        self.burn_out = getattr(self, "burn_out", "") + text + "\n"
        for line in text.splitlines():
            m = re.search(r"(\d+)\s+of\s+(\d+)\s+MB written", line)
            if m:
                done, total = int(m.group(1)), int(m.group(2))
                if total:
                    self.bar.setValue(int(done * 100 / total))
                    self.status.setText(f"書き込み中… {done:,} / {total:,} MB")
            elif line.strip() and "UPDATE" not in line:
                self.say("  " + line.strip())

    def on_burn_done(self, ok):
        if not ok and is_busy(getattr(self, "burn_out", "")):
            return self.fail(BUSY_TEXT + f"\nISOは残してあります: {self.target}")
        if not ok:
            return self.fail("ディスクへの書き込みに失敗しました。下のログを見てください。"
                             f"\nISOは残してあります: {self.target}")
        self.say("  ✓ 書き込みが終わりました")
        self.bar.setValue(100)
        self.step_index += 1
        self.next_step()

    def run_verify(self):
        size = self.target.stat().st_size
        self.status.setText("書いた中身をISOと読み比べています…（しばらくかかります）")
        self.say("\n▶ 読み比べて確かめます")
        self.bar.setRange(0, 0)
        dev = self.burn_dev[6:] if self.burn_dev.startswith("stdio:") else self.burn_dev
        self.start_proc("cmp", ["-n", str(size), str(self.target), dev],
                        lambda t: [self.say("  " + l) for l in t.splitlines() if l.strip()],
                        self.on_verify_done)

    def on_verify_done(self, ok):
        self.bar.setRange(0, 100)
        if not ok:
            return self.fail("読み比べたら、ISOと違うところがありました。ディスクに問題があるかもしれません。"
                             f"\nISOは残してあります: {self.target}")
        self.say("  ✓ ISOとまったく同じに書けています")
        self.step_index += 1
        self.next_step()

    # ---------------------------------------------------- プロセスの共通処理
    def start_proc(self, program, args, on_out, on_done):
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.SeparateChannels)

        def read_out():
            on_out(bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace"))

        self.repeats = {}

        def read_err():
            txt = bytes(self.proc.readAllStandardError()).decode("utf-8", "replace")
            for line in txt.splitlines():
                if line.strip():
                    if program == "ffmpeg":
                        # 同じ警告が何千回も出てログが埋まらないよう、4回目からは数えるだけにする
                        key = re.sub(r"0x[0-9a-f]+|\d+", "#", line)
                        n = self.repeats.get(key, 0) + 1
                        self.repeats[key] = n
                        if n <= 3:
                            self.say("  " + line)
                        elif n == 4:
                            self.say("  （同じ警告がまだ出ています。数だけ数えます）")
                    else:
                        on_out(line)

        def done(code, status):
            many = [(k, n) for k, n in self.repeats.items() if n > 3]
            for k, n in many:
                self.say(f"  （警告 {n} 回：{k.strip()[:90]}）")
            if self.cancelled:
                return
            on_done(status == QProcess.NormalExit and code == 0)

        def error(err):
            if err == QProcess.FailedToStart and not self.cancelled:
                self.fail(f"{program} を起動できませんでした。")

        self.proc.readyReadStandardOutput.connect(read_out)
        self.proc.readyReadStandardError.connect(read_err)
        self.proc.finished.connect(done)
        self.proc.errorOccurred.connect(error)
        self.proc.start(program, args)

    def cancel(self):
        kind = self.steps[self.step_index][0] if self.steps and self.step_index < len(self.steps) else ""
        if kind == "burn":
            r = QMessageBox.question(self, APP_NAME,
                                     "書き込みの途中です。止めると、このディスクは読めなくなります。\n"
                                     "（BD-REなら、もう一度書き込めば使えます）\n止めますか？")
            if r != QMessageBox.Yes:
                return
        self.cancelled = True
        self.bar.setRange(0, 100)
        if self.proc and self.proc.state() != QProcess.NotRunning:
            self.proc.kill()
            self.proc.waitForFinished(3000)
        self.say("\n■ 中止しました。")
        self.status.setText("中止しました。")
        self.cleanup(force=True)
        self.set_running(False)

    def fail(self, msg):
        self.say("\n✗ " + msg)
        self.status.setText("失敗しました。")
        self.set_running(False)
        self.bar.setRange(0, 100)
        if self.work_dir:
            self.say(f"  作業フォルダは残しています: {self.work_dir}")
        self.save_log()
        if self.maybe_shutdown("✗ 作成に失敗しました。\n" + msg + "\n（ログは ~/.cache/kasanemado/last-log.txt に残します）"):
            return
        QMessageBox.critical(self, APP_NAME, msg)

    def cleanup(self, force=False):
        if self.work_dir and self.work_dir.exists() and (force or not self.keep_work.isChecked()):
            shutil.rmtree(self.work_dir, ignore_errors=True)

    def finish_ok(self):
        self.bar.setRange(0, 100)
        self.bar.setValue(100)
        if getattr(self, "burning", False):
            return self.finish_burn()
        size = dir_size(self.target) if self.target.exists() else 0
        if size <= BD25_LIMIT:
            disc = "BD-R 25GB に入ります。"
        elif size <= BD50_LIMIT:
            disc = "25GBには入りません。BD-R 50GB（2層）が必要です。"
        else:
            disc = "⚠ 50GBにも入りません。動画を分けてください。"
        self.say(f"\n■ 完成しました: {self.target}\n  大きさ: {fmt_size(size)}　{disc}")
        if self.out_type.currentData() == "folder":
            self.say("  焼くとき：K3bで「データプロジェクト」を作り、BDMVフォルダとCERTIFICATEフォルダを"
                     "ディスクのいちばん上に置いてください（フォルダ名ごと入れないこと）。")
        self.status.setText(f"完成：{self.target.name}（{fmt_size(size)}）")
        self.cleanup()
        self.set_running(False)
        self.save_log()
        if self.maybe_shutdown(f"✓ 完成しました！\n{self.target}\n{fmt_size(size)}　{disc}"):
            return
        QMessageBox.information(self, APP_NAME, f"完成しました！\n{self.target}\n\n{fmt_size(size)}　{disc}")

    def finish_burn(self):
        QProcess.startDetached("eject", [self.burn_dev])
        msg = f"ディスクに書き込みました（{self.burn_dev}）。"
        self.say(f"\n■ {msg}")
        if self.iso_made_here and self.del_iso_box.isChecked() and self.target.exists():
            self.target.unlink()
            self.say(f"  ISOを消しました: {self.target}")
        else:
            self.say(f"  ISOは残しています: {self.target}")
        self.status.setText("書き込み完了：ディスクを取り出しました")
        if self.work_dir:
            self.cleanup()
        self.set_running(False)
        self.save_log()
        if self.maybe_shutdown("✓ " + msg):
            return
        QMessageBox.information(self, APP_NAME, "✓ " + msg + "\nディスクを取り出しました。")

    def closeEvent(self, e):
        if self.proc and self.proc.state() != QProcess.NotRunning:
            r = QMessageBox.question(self, APP_NAME, "作成中です。中止して閉じますか？")
            if r != QMessageBox.Yes:
                e.ignore()
                return
            self.cancel()
        e.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_ID)
    if "--drive" in sys.argv[1:]:
        dlg = DriveToolDialog()
        dlg.show()
        sys.exit(app.exec())
    w = MainWindow()
    w.show()
    if len(sys.argv) > 1:
        w.add_files(sys.argv[1:])
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
