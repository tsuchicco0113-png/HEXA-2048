#!/usr/bin/env python3
"""HEXA 2048 — CardputerZero 用の 2048 (数字を足していくパズル)。本体を傾けて動かす (v0.1)

本体の IMU (BMI270, I2C 0x68) の加速度で傾きを見て、
「下げた側」へタイルが滑る。いったん水平に戻すと次の1手を受け付ける。
初回は傾きの校正 (3回 ENTER) をしてから始まる。どんな持ち方・向きでも合う。
合体でゲージが貯まり、満タンで WIPE / BOMB / SWAP と打つとお助けスキル。
右にキャラ (assets/mascot/ か HEXA CLIP の絵があればゴマエビちゃん、無ければ六角ロボ)。

キー:
  F X Z C / 矢印  上下左右 (キーでも遊べる)
  SPACE           今の角度を水平にする (持ち方を変えた時)
  G               傾きの校正をやり直す
  T               傾き操作 ON/OFF
  S               感度 (敏感 / 普通 / 鈍め)
  ENTER / TAB     設定 (音 / 音量 / キャラ / お助けスキル / 傾き操作 / 感度 / 校正)
  V               音 ON/OFF (合体した数が大きいほど高い音)
  K               キャラ切替 (ゴマエビちゃん / ドット絵ロボ / なし)
  U               1手戻す
  N               新しいゲーム
  ESC             終了 (盤面は保存され、次に続きから)
usage:
  hexa2048                 # 通常起動 (ランチャーのアイコンと同じ)
  hexa2048 --probe         # IMU の見つけ方と今の値を表示して終了
  hexa2048 --sim OUTDIR    # PC 用: 偽の画面/キー/IMU で動かし、画面を PNG に保存
"""
import argparse
import fcntl
import glob
import json
import math
import os
import random
import select
import signal
import struct
import sys
import time

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

VERSION = "0.3.0"
LCD_W, LCD_H = 320, 170
TOP_H, BOT_H = 18, 16
BG, FG, SUB = (14, 16, 22), (235, 238, 245), (150, 158, 175)
ACC = (255, 176, 64)                      # HEXA 2048 の強調色 (CLIP=緑 / POWER=青 / PROBE=紫)
ACC_DIM = (70, 46, 16)
CONF = os.path.expanduser("~/.config/hexa2048.json")

N = 4
TILE, GAP = 30, 3
BX, BY = 6, TOP_H + 1                      # 盤の左上
BOARD_PX = N * TILE + (N + 1) * GAP        # 135

SENS = [("敏感", 14), ("普通", 20), ("鈍め", 28)]   # 何度傾けたら動くか
REARM = 0.45                              # しきい値の 45% まで戻したら次を受け付ける

# 2048 の色 (暗い背景向けに少し濃く)
TILE_COL = {
    2: ((238, 228, 218), (60, 58, 50)), 4: ((237, 224, 200), (60, 58, 50)),
    8: ((242, 177, 121), (255, 255, 255)), 16: ((245, 149, 99), (255, 255, 255)),
    32: ((246, 124, 95), (255, 255, 255)), 64: ((246, 94, 59), (255, 255, 255)),
    128: ((237, 207, 114), (255, 255, 255)), 256: ((237, 204, 97), (255, 255, 255)),
    512: ((237, 200, 80), (255, 255, 255)), 1024: ((237, 197, 63), (255, 255, 255)),
    2048: ((237, 194, 46), (255, 255, 255)),
}
BIG_COL = ((150, 90, 255), (255, 255, 255))   # 4096 以上は HEXA の紫


# ================================================================ keys (HEXA POWER と同じ方式)
EVIOCGRAB = 0x40044590
EV_FMT = "llHHi"
EV_SIZE = struct.calcsize(EV_FMT)
K_ESC, K_BS, K_TAB, K_ENTER, K_SPACE = 1, 14, 15, 28, 57
K_UP, K_LEFT, K_RIGHT, K_DOWN = 103, 105, 106, 108
DIGITS = {2: "1", 3: "2", 4: "3", 5: "4", 6: "5", 7: "6", 8: "7", 9: "8", 10: "9", 11: "0"}
LETTERS = {16: "q", 17: "w", 18: "e", 19: "r", 20: "t", 21: "y", 22: "u", 23: "i", 24: "o", 25: "p",
           30: "a", 31: "s", 32: "d", 33: "f", 34: "g", 35: "h", 36: "j", 37: "k", 38: "l",
           44: "z", 45: "x", 46: "c", 47: "v", 48: "b", 49: "n", 50: "m"}
ACTIONS = {K_UP: "UP", K_DOWN: "DOWN", K_LEFT: "LEFT", K_RIGHT: "RIGHT", K_TAB: "TAB",
           K_ENTER: "ENTER", K_ESC: "ESC", K_BS: "BS", K_SPACE: "SPACE"}
LETTER_NAV = {"f": "UP", "x": "DOWN", "z": "LEFT", "c": "RIGHT"}


class Keys:
    def __init__(self, dev):
        self.fd = os.open(dev, os.O_RDONLY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(self.fd, EVIOCGRAB, 1)
        except OSError as e:
            os.close(self.fd)
            if e.errno == 16:
                raise SystemExit("キーボードが使用中です (ほかのアプリが起動中)")
            raise

    def _raw(self, timeout):
        r, _, _ = select.select([self.fd], [], [], timeout)
        if not r:
            return []
        try:
            data = os.read(self.fd, EV_SIZE * 64)
        except BlockingIOError:
            return []
        out = []
        for i in range(0, len(data) - EV_SIZE + 1, EV_SIZE):
            _, _, etype, code, value = struct.unpack(EV_FMT, data[i:i + EV_SIZE])
            if etype == 1 and value == 1:
                out.append(code)
        return out

    def poll(self, timeout=0.0):
        ev = []
        for code in self._raw(timeout):
            if code in ACTIONS:
                ev.append(("ACT", ACTIONS[code]))
            elif code in DIGITS:
                ev.append(("CHAR", DIGITS[code]))
            elif code in LETTERS:
                ch = LETTERS[code]
                ev.append(("ACT", LETTER_NAV[ch]) if ch in LETTER_NAV else ("CHAR", ch))
        return ev

    def flush(self, sec=0.4):
        end = time.time() + sec
        while time.time() < end:
            self._raw(0.05)

    def close(self):
        try:
            fcntl.ioctl(self.fd, EVIOCGRAB, 0)
        finally:
            os.close(self.fd)


def find_keyboard():
    name = None
    for line in open("/proc/bus/input/devices"):
        if line.startswith("N: Name="):
            name = line.strip().split("=", 1)[1].strip('"')
        elif line.startswith("H: Handlers=") and name and "tca8418" in name:
            for h in line.split("=", 1)[1].split():
                if h.startswith("event"):
                    return "/dev/input/" + h
    raise RuntimeError("keyboard (tca8418) not found")


# ================================================================ display (HEXA POWER と同じ)
class FrameBuffer:
    def __init__(self, dev="/dev/fb0"):
        import numpy as np
        self.np = np
        base = f"/sys/class/graphics/{os.path.basename(dev)}"
        self.bpp = int(open(f"{base}/bits_per_pixel").read())
        try:
            self.stride = int(open(f"{base}/stride").read())
        except OSError:
            self.stride = LCD_W * self.bpp // 8
        self.f = open(dev, "r+b", buffering=0)

    def show(self, img):
        np = self.np
        a = np.asarray(img.convert("RGB"), dtype=np.uint16)
        if self.bpp == 16:
            buf = (((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)).astype("<u2")
        else:
            buf = np.zeros((LCD_H, LCD_W, 4), np.uint8)
            buf[..., 0], buf[..., 1], buf[..., 2], buf[..., 3] = a[..., 2], a[..., 1], a[..., 0], 255
        row = LCD_W * self.bpp // 8
        raw = buf.tobytes()
        if self.stride == row:
            self.f.seek(0)
            self.f.write(raw)
        else:
            for y in range(LCD_H):
                self.f.seek(y * self.stride)
                self.f.write(raw[y * row:(y + 1) * row])

    def clear(self):
        self.show(Image.new("RGB", (LCD_W, LCD_H)))


# ---------------------------------------------------------------- fonts
UI_TEXT = [
    "HEXA 2048", "スコア", "ベスト", "傾き", "キー", "感度", "敏感", "普通", "鈍め",
    "水平にしました", "1手戻しました", "戻せません", "新しいゲーム", "2048 達成! そのまま続けられます",
    "もう動かせません", "N: 新しいゲーム  U: 1手戻す  ESC: 終了",
    "傾きの校正", "持ちやすい角度で止めて ENTER", "画面の右側を下げて ENTER", "画面の上側を下げて ENTER",
    "校正しました", "傾きが小さすぎます。もう少し大きく傾けて", "IMU が見つかりません (キーで遊べます)",
    "傾き操作 ON", "傾き操作 OFF", "ESC: やめる", "終了しますか? 盤面は保存されます", "ENTER: 終了    ESC: 戻る",
    "SPC:水平 U:戻す N:新規 G:校正 S:感度 V:音 ESC:終了", "戻して", "音",
    "スキル準備OK! 単語を打つ", "ゲージ満タン! WIPE/BOMB/SWAP を打て", "一番小さい数を全部消す",
    "選んだ1枚を消す", "2枚を入れ替える", "選んで ENTER (傾き/FXZC で移動)  ESC:やめる", "ミス! 最初から",
    "スキルをやめました (ゲージはそのまま)", "BOMB! 1枚消しました", "タイルを選んでください",
    "入れ替える相手を選んで ENTER", "SWAP! 入れ替えました", "ピンチ!", "スキルで逆転", "単語を打つ", "N:新規  U:戻す",
    "…", "一番小さい数を消しました",
    "設定", "音量", "キャラ", "ゴマエビちゃん", "ドット絵ロボ", "なし", "お助けスキル", "有り", "無し",
    "傾き操作", "傾き感度", "傾きの校正", "ENTER で開始", "合体・スキル・詰みの効果音", "←→ で変える。変えると試しに鳴る",
    "右に出るキャラ。ゴマエビちゃんは絵 (assets/mascot) を置くと選べる",
    "無しにするとゲージとスキルが出ない。ふつうの 2048", "OFF にするとキーだけで動かす",
    "何度傾けたら1手動くか", "持ち方を変えた時や、向きがずれる時に", "キャラなし", "お助けスキル なし",
    "↑↓:選ぶ ←→/ENTER:変える 1-7:直接 ESC:戻る", "ENTER:設定 SPC:水平 U:戻す N:新規 ESC:終了",
]
JP_TEST = "".join(sorted({ch for s in UI_TEXT for ch in s if ord(ch) > 0x7F}))
_FONT_FILE = {}


def font_covers(font, text=JP_TEST):
    try:
        nd = font.getmask("\U0010FFFD")
        nd_key = (nd.size, bytes(nd))
        for ch in text:
            m = font.getmask(ch)
            if m.getbbox() is None or (m.size, bytes(m)) == nd_key:
                return False
        return True
    except Exception:
        return False


def font_candidates():
    cands = []
    for p in ["/usr/share/APPLaunch/**/*.tt[fc]", "/usr/share/APPLaunch/**/*.otf",
              "/usr/share/fonts/**/*CJK*", "/usr/share/fonts/**/*[Ii][Pp][Aa]*",
              "/usr/share/fonts/**/*[Jj][Pp]*", "/usr/share/fonts/**/*wqy*",
              "/usr/share/fonts/**/*Droid*Fallback*"]:
        cands += glob.glob(p, recursive=True)
    return sorted(set(cands))


def find_font(size, bold=False):
    f = _FONT_FILE.get(bold)
    if f:
        return ImageFont.truetype(f, size)

    def rank(f):
        n = os.path.basename(f).lower()
        if "serif" in n or "mono" in n:
            return 50
        order = (["bold", "85", "heavy", "75", "black", "medium", "65", "regular", "55", "light", "thin"]
                 if bold else ["medium", "65", "regular", "55", "bold", "75", "black", "light", "thin"])
        for i, w in enumerate(order):
            if w in n:
                return i
        return 5
    for f in sorted(font_candidates(), key=rank):
        try:
            font = ImageFont.truetype(f, size)
        except Exception:
            continue
        if font_covers(font):
            _FONT_FILE[bold] = f
            return font
    return ImageFont.load_default()


_NUM_FONT = {}


def num_font(size):
    """タイルの数字用 (太い欧文フォント。無ければ日本語フォントの太字)"""
    if size in _NUM_FONT:
        return _NUM_FONT[size]
    f = None
    for p in ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/**/DejaVuSans-Bold.ttf", "/usr/share/fonts/**/LiberationSans-Bold.ttf",
              "/usr/share/fonts/**/*Sans*Bold*.ttf"]:
        hits = glob.glob(p, recursive=True)
        if hits:
            try:
                f = ImageFont.truetype(hits[0], size)
                break
            except Exception:
                pass
    if f is None:
        f = find_font(size, bold=True)
    _NUM_FONT[size] = f
    return f


def hexpts(cx, cy, r, rot=30):
    return [(cx + r * math.cos(math.radians(60 * i + rot)),
             cy + r * math.sin(math.radians(60 * i + rot))) for i in range(6)]


def honeycomb_bg():
    img = Image.new("RGB", (LCD_W, LCD_H), BG)
    d = ImageDraw.Draw(img)
    for row in range(-1, 8):
        for col in range(-1, 12):
            d.polygon(hexpts(col * 30 + (15 if row % 2 else 0), 20 + row * 26, 17), outline=(20, 24, 34))
    return img


def glow_hex(img, cx, cy, r, col):
    """六角形の発光。ぼかしは周りの小さい範囲だけ (1コアの CM0 でも軽く)"""
    m = int(r + 8)
    box = (int(cx) - m, int(cy) - m, int(cx) + m, int(cy) + m)
    g = Image.new("RGB", (2 * m, 2 * m), (0, 0, 0))
    pts = hexpts(m + cx - int(cx), m + cy - int(cy), r)
    ImageDraw.Draw(g).line(pts + [pts[0]], fill=col, width=6)
    g = g.filter(ImageFilter.GaussianBlur(3))
    img.paste(ImageChops.lighter(img.crop(box), g), box[:2])
    pts = hexpts(cx, cy, r)
    ImageDraw.Draw(img).line(pts + [pts[0]], fill=col, width=2)


# ================================================================ IMU
I2C_SLAVE_FORCE = 0x0706


class IMU:
    """加速度 (向きだけ使うので単位は問わない)。
    1) IIO (カーネルの bmi270 ドライバ) の in_accel_[xyz]_raw  2) I2C 0x68 を読むだけ (書き込まない)
    read() → (ax, ay, az) か None"""

    def __init__(self):
        self.mode, self.fds, self.i2c, self.info = None, None, None, "なし"
        for d in sorted(glob.glob("/sys/bus/iio/devices/iio:device*")):
            paths = [f"{d}/in_accel_{a}_raw" for a in "xyz"]
            if all(os.path.exists(p) for p in paths):
                try:
                    self.fds = [os.open(p, os.O_RDONLY) for p in paths]
                except OSError:
                    continue
                name = (open_text(d + "/name") or "?").strip()
                self.mode, self.info = "iio", f"IIO {os.path.basename(d)} ({name})"
                if self.read() is None:
                    self.mode = None
                    continue
                return
        for bus in ("/dev/i2c-1", "/dev/i2c-0"):
            try:
                fd = os.open(bus, os.O_RDWR)
                fcntl.ioctl(fd, I2C_SLAVE_FORCE, 0x68)
                os.write(fd, b"\x00")
                cid = os.read(fd, 1)[0]
                if cid != 0x24:                # BMI270 の CHIP_ID
                    os.close(fd)
                    continue
                self.i2c, self.mode = fd, "i2c"
                v = self.read()
                if v is None or v == (0, 0, 0):
                    os.close(fd)
                    self.i2c, self.mode = None, None
                    self.info = f"BMI270 は {bus} にいるが加速度が止まっている (ドライバ無し?)"
                    continue
                self.info = f"I2C {bus} 0x68 (BMI270、読むだけ)"
                return
            except OSError:
                continue

    @property
    def ok(self):
        return self.mode is not None

    def read(self):
        try:
            if self.mode == "iio":
                return tuple(int(os.pread(fd, 32, 0).strip() or 0) for fd in self.fds)
            if self.mode == "i2c":
                os.write(self.i2c, b"\x0C")
                b = os.read(self.i2c, 6)
                v = struct.unpack("<hhh", b)
                return v
        except (OSError, ValueError):
            return None
        return None


def vnorm(v):
    m = math.sqrt(sum(x * x for x in v)) or 1.0
    return tuple(x / m for x in v)


def vdot(a, b):
    return sum(x * y for x, y in zip(a, b))


def vsub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def vscale(a, k):
    return tuple(x * k for x in a)


def vreject(v, n):
    """v から n 方向の成分を取り除く"""
    return vsub(v, vscale(n, vdot(v, n)))


class Tilt:
    """重力の向き g と、校正した「水平 n / 右 R / 上 U」から傾きを出し、1手ずつ方向を返す。
    右を下げる = 右へ滑る (タイルは下がった側へ転がる)"""

    def __init__(self, cal=None, sens=1):
        self.g = None
        self.sens = sens
        self.armed = True
        self.tx = self.ty = 0.0
        self.set_cal(cal)

    def set_cal(self, cal):
        self.cal = cal
        if cal:
            self.n = vnorm(cal["n"])
            self.R = vnorm(cal["R"])
            self.U = vnorm(cal["U"])

    @property
    def th(self):
        return math.sin(math.radians(SENS[self.sens][1]))

    def feed(self, raw):
        if raw is None:
            return
        v = vnorm(raw)
        self.g = v if self.g is None else vnorm(tuple(0.55 * a + 0.45 * b for a, b in zip(self.g, v)))
        if self.cal:
            dlt = vsub(self.g, self.n)
            self.tx, self.ty = vdot(dlt, self.R), vdot(dlt, self.U)

    def level_here(self):
        """今の向きを水平にする (R と U は新しい n に直交させ直す)"""
        if not (self.cal and self.g):
            return False
        n = self.g
        R = vnorm(vreject(self.R, n))
        U = vnorm(vreject(vreject(self.U, n), R))
        self.cal = {"n": list(n), "R": list(R), "U": list(U)}
        self.set_cal(self.cal)
        self.armed = False
        return True

    def gesture(self):
        if not self.cal:
            return None
        ax, ay = abs(self.tx), abs(self.ty)
        m = max(ax, ay)
        if not self.armed:
            if m < self.th * REARM:
                self.armed = True
            return None
        if m < self.th:
            return None
        if min(ax, ay) > m * 0.75:              # 斜めすぎる時は待つ
            return None
        self.armed = False
        if ax >= ay:
            return "RIGHT" if self.tx > 0 else "LEFT"
        return "UP" if self.ty > 0 else "DOWN"


def make_cal(g_level, g_right, g_up):
    """3つの向きから校正値を作る。小さすぎる時は None"""
    n = vnorm(g_level)
    r = vreject(vsub(vnorm(g_right), n), n)
    u = vreject(vsub(vnorm(g_up), n), n)
    lim = math.sin(math.radians(8))
    if math.sqrt(vdot(r, r)) < lim or math.sqrt(vdot(u, u)) < lim:
        return None
    R = vnorm(r)
    U = vnorm(vreject(u, R))
    return {"n": list(n), "R": list(R), "U": list(U)}


# ================================================================ game
class Game:
    """4x4 の 2048。move() は動いたら True と、アニメ用の情報を self.anim に残す"""

    def __init__(self, rng=None):
        self.rng = rng or random.Random()
        self.new()

    def new(self):
        self.b = [[0] * N for _ in range(N)]
        self.score = 0
        self.won = False
        self.prev = None
        self.anim = None
        self.spawn()
        self.spawn()
        self.anim = {"moves": [], "merged": [], "new": [p for p in self._all() if self.b[p[0]][p[1]]]}

    def _all(self):
        return [(r, c) for r in range(N) for c in range(N)]

    def spawn(self):
        empty = [(r, c) for r, c in self._all() if not self.b[r][c]]
        if not empty:
            return None
        r, c = self.rng.choice(empty)
        self.b[r][c] = 4 if self.rng.random() < 0.1 else 2
        return (r, c)

    def to_dict(self):
        return {"b": self.b, "score": self.score, "won": self.won}

    def load(self, d):
        try:
            b = d["b"]
            if len(b) == N and all(len(row) == N for row in b):
                self.b = [[int(x) for x in row] for row in b]
                self.score = int(d.get("score", 0))
                self.won = bool(d.get("won", False))
                self.prev = None
                self.anim = None
                return True
        except (KeyError, TypeError, ValueError):
            pass
        return False

    def move(self, direction):
        """direction: LEFT/RIGHT/UP/DOWN"""
        dr, dc = {"LEFT": (0, -1), "RIGHT": (0, 1), "UP": (-1, 0), "DOWN": (1, 0)}[direction]
        snap = ([row[:] for row in self.b], self.score, self.won)
        moves, merged, gained = [], [], 0
        newb = [[0] * N for _ in range(N)]
        for line in range(N):
            # 進む方向の先頭から順に並べる
            if dc:
                cells = [(line, c) for c in (range(N - 1, -1, -1) if dc > 0 else range(N))]
            else:
                cells = [(r, line) for r in (range(N - 1, -1, -1) if dr > 0 else range(N))]
            tiles = [(p, self.b[p[0]][p[1]]) for p in cells if self.b[p[0]][p[1]]]
            out = 0
            i = 0
            while i < len(tiles):
                p, v = tiles[i]
                dst = cells[out]
                if i + 1 < len(tiles) and tiles[i + 1][1] == v:
                    p2 = tiles[i + 1][0]
                    newb[dst[0]][dst[1]] = v * 2
                    gained += v * 2
                    moves += [(p, dst, v), (p2, dst, v)]
                    merged.append(dst)
                    i += 2
                else:
                    newb[dst[0]][dst[1]] = v
                    moves.append((p, dst, v))
                    i += 1
                out += 1
        if newb == self.b:
            self.anim = None
            return False
        self.prev = snap
        self.b = newb
        self.score += gained
        new = self.spawn()
        just_won = False
        if not self.won and any(v >= 2048 for row in self.b for v in row):
            self.won = just_won = True
        self.anim = {"moves": moves, "merged": merged, "new": [new] if new else [],
                     "gained": gained, "just_won": just_won}
        return True

    def undo(self):
        if not self.prev:
            return False
        b, self.score, self.won = self.prev
        self.b = [row[:] for row in b]
        self.prev = None
        self.anim = None
        return True

    # ---- お助けスキル (戻す対象にしない)
    def _after_skill(self):
        if not any(v for row in self.b for v in row):
            self.spawn()
        self.prev = None
        self.anim = None

    def skill_wipe(self):
        """一番小さい数を全部消す"""
        vals = [v for row in self.b for v in row if v]
        if not vals:
            return False
        m = min(vals)
        self.b = [[0 if v == m else v for v in row] for row in self.b]
        self._after_skill()
        return True

    def skill_bomb(self, r, c):
        if not self.b[r][c]:
            return False
        self.b[r][c] = 0
        self._after_skill()
        return True

    def skill_swap(self, a, b):
        (r1, c1), (r2, c2) = a, b
        if a == b or not (self.b[r1][c1] or self.b[r2][c2]):
            return False
        self.b[r1][c1], self.b[r2][c2] = self.b[r2][c2], self.b[r1][c1]
        self._after_skill()
        return True

    def can_move(self):
        for r, c in self._all():
            v = self.b[r][c]
            if not v:
                return True
            if c + 1 < N and self.b[r][c + 1] == v:
                return True
            if r + 1 < N and self.b[r + 1][c] == v:
                return True
        return False

    def max_tile(self):
        return max(v for row in self.b for v in row)


# ================================================================ sound (aplay で鳴らす)
class Sound:
    """合体した数が大きいほど高い音 (ドレミファソラシ…)。aplay に WAV を流すだけ"""
    RATE = 22050
    MAJOR = [0, 2, 4, 5, 7, 9, 11]

    def __init__(self, on=True, vol=70):
        import shutil
        self.on = on
        self.vol = vol                          # 10〜100 (%)
        self.ok = shutil.which("aplay") is not None
        self.proc = None
        self._cache = {}

    def freq(self, step):                       # step 0 = ド (C5)
        octv, deg = divmod(max(0, step), 7)
        return 523.25 * 2 ** ((self.MAJOR[deg] + 12 * octv) / 12)

    def tone(self, f, ms, vol=0.30):
        key = (round(f, 1), ms, vol)
        if key in self._cache:
            return self._cache[key]
        n = int(self.RATE * ms / 1000)
        out = []
        for i in range(n):
            t = i / self.RATE
            env = math.exp(-5.0 * i / n) * min(1.0, i / 40)
            s = math.sin(2 * math.pi * f * t) + 0.25 * math.sin(4 * math.pi * f * t)
            out.append(int(32767 * vol * env * s / 1.25))
        self._cache[key] = out
        return out

    def _wav(self, samples):
        import io
        import wave
        bio = io.BytesIO()
        w = wave.open(bio, "wb")
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(self.RATE)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))
        w.close()
        return bio.getvalue()

    def play(self, samples):
        if not (self.on and self.ok and samples):
            return
        import subprocess
        import threading
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except OSError:
                pass
        try:
            self.proc = subprocess.Popen(["aplay", "-q", "-t", "wav", "-"], stdin=subprocess.PIPE,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            self.ok = False
            return
        k = (self.vol / 100) ** 1.5             # 耳に合わせて小さい側を細かく
        data, p = self._wav([int(x * k) for x in samples]), self.proc

        def feed():
            try:
                p.stdin.write(data)
                p.stdin.close()
            except (OSError, ValueError):
                pass
        threading.Thread(target=feed, daemon=True).start()

    def merge(self, values):
        """合体した値の一覧 → 小さい順にアルペジオ (最大4音)"""
        steps = sorted({int(math.log2(v)) - 2 for v in values})[-4:]
        if not steps:
            return
        s = []
        for i, st in enumerate(steps):
            s += self.tone(self.freq(st), 150 if i == len(steps) - 1 else 65)
        self.play(s)

    def skill(self):
        s = []
        for st in (0, 2, 4, 7):
            s += self.tone(self.freq(st + 7), 55)
        self.play(s + self.tone(self.freq(14), 200))

    def key(self):
        self.play(self.tone(1760, 25, 0.18))

    def miss(self):
        self.play(self.tone(140, 160, 0.35))

    def over(self):
        s = []
        for st in (4, 2, 0):
            s += self.tone(self.freq(st) / 2, 160)
        self.play(s)


# ================================================================ mascot (ドット絵のキャラ)
MASC = 60                                     # キャラの枠 (60x60)


def mascot_dirs():
    here = os.path.dirname(os.path.abspath(__file__))
    return [os.path.join(here, "assets", "mascot"), os.path.expanduser("~/hexaclip/assets/mascot")]


def load_mascot_png():
    """assets/mascot/ か HEXA CLIP の assets/mascot/ の立ち絵 (ゴマエビちゃん)。
    idle.png (必須) / happy.png / sweat.png / sad.png。無い表情は idle で代用し、汗やキラキラを上に描く"""
    for d in mascot_dirs():
        out = {}
        for key in ("idle", "happy", "sweat", "sad"):
            try:
                im = Image.open(os.path.join(d, key + ".png")).convert("RGBA")
            except (OSError, ValueError):
                continue
            bb = im.getbbox()
            if bb:
                im = im.crop(bb)
            k = min((MASC - 2) / im.height, (MASC - 6) / im.width)
            out[key] = im.resize((max(1, int(im.width * k)), max(1, int(im.height * k))), Image.LANCZOS)
        if "idle" in out:
            for key in ("happy", "sweat", "sad"):
                out.setdefault(key, out["idle"])
            return out, d
    return None, None


MASCOT_MODES = [("png", "ゴマエビちゃん"), ("bot", "ドット絵ロボ"), ("none", "なし")]


class Mascot:
    """表情: idle / happy / sweat / sad。mode = png (ゴマエビちゃんの絵) / bot (内蔵の六角ロボ) / none"""

    def __init__(self, mode="png"):
        self.png, self.png_dir = load_mascot_png()
        self.mode = mode if mode in dict(MASCOT_MODES) else "png"

    @property
    def use_png(self):
        return self.mode == "png" and self.png is not None

    @property
    def visible(self):
        return self.mode != "none"

    def modes(self):
        """選べるモード (絵が無ければ png は出さない)"""
        return [m for m, _ in MASCOT_MODES if m != "png" or self.png]

    def label(self):
        if self.mode == "png" and not self.png:
            return "ドット絵ロボ"
        return dict(MASCOT_MODES)[self.mode]

    def _bot(self, state, t):
        g = Image.new("RGBA", (20, 20), (0, 0, 0, 0))
        d = ImageDraw.Draw(g)
        body, eye, line = (40, 46, 64, 255), (240, 244, 250, 255), ACC + (255,)
        pts = [(round(x), round(y)) for x, y in hexpts(10, 11, 7.6, rot=0)]
        d.polygon(pts, fill=body, outline=line)
        d.line((10, 3, 10, 3), fill=(150, 156, 170, 255))
        tip = ACC if (state != "happy" or int(t * 6) % 2) else (255, 240, 160)
        d.point((10, 2), fill=tip + (255,))
        for x in (7, 13):                       # 足
            d.point((x, 19), fill=line)
        pink = (255, 130, 150, 255)
        if state == "happy":
            for ex in (7, 12):
                d.point([(ex - 1, 10), (ex, 9), (ex + 1, 10)], fill=eye)
            d.point([(8, 12), (12, 12), (9, 13), (10, 13), (11, 13)], fill=pink)
        elif state == "sad":
            for ex in (7, 12):
                d.line((ex - 1, 10, ex + 1, 10), fill=eye)
            d.point([(9, 13), (10, 12), (11, 13)], fill=eye)
            d.point([(6, 11), (6, 12)], fill=(120, 190, 255, 255))
        else:
            blink = (t % 3.2) < 0.12
            for ex in (7, 12):
                if blink:
                    d.line((ex - 1, 10, ex, 10), fill=eye)
                else:
                    d.rectangle((ex - 1, 9, ex, 10), fill=eye)
            if state == "sweat":
                d.point([(8, 13), (9, 12), (10, 13), (11, 12), (12, 13)], fill=eye)
            else:
                d.line((9, 13, 11, 13), fill=eye)
        return g.resize((60, 60), Image.NEAREST)

    def render(self, state, t):
        """MASC x MASC の RGBA。跳ねる/揺れるアニメと、汗・キラキラを重ねる"""
        out = Image.new("RGBA", (MASC, MASC), (0, 0, 0, 0))
        if self.use_png:
            im = self.png[state]
            base = (MASC - im.width) // 2, MASC - im.height
        else:
            im = self._bot(state, t)
            base = 0, 0
        dy = 0
        if state == "happy":
            dy = -int(abs(math.sin(t * 9)) * 6)
        elif state == "idle":
            dy = -1 if int(t * 1.6) % 2 else 0
        elif state == "sweat":
            dx = int(math.sin(t * 20) * 1.5)
            base = (base[0] + dx, base[1])
        out.alpha_composite(im, (base[0], max(0, base[1] + dy)))
        d = ImageDraw.Draw(out)
        if state == "happy":                    # キラキラ
            for i, (sx, sy) in enumerate([(6, 8), (52, 14), (48, 44), (4, 40)]):
                if int(t * 5 + i) % 2:
                    c = (255, 236, 140, 255)
                    d.line((sx - 3, sy, sx + 3, sy), fill=c)
                    d.line((sx, sy - 3, sx, sy + 3), fill=c)
        elif state == "sweat":                  # 汗
            k = (t * 1.5) % 1.0
            for sx, sy in [(50, 8 + int(k * 10)), (8, 14 + int(((k + 0.5) % 1) * 10))]:
                d.polygon([(sx, sy - 4), (sx - 3, sy + 2), (sx + 3, sy + 2)], fill=(130, 200, 255, 255))
                d.ellipse((sx - 3, sy - 1, sx + 3, sy + 4), fill=(130, 200, 255, 255))
        elif state == "sad":
            d.text((44, 2), "…", fill=(160, 166, 180, 255))
        return out


# ================================================================ app
def open_text(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def load_conf():
    try:
        with open(CONF) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_conf(c):
    try:
        os.makedirs(os.path.dirname(CONF), exist_ok=True)
        tmp = CONF + ".tmp"
        with open(tmp, "w") as f:
            json.dump(c, f)
        os.replace(tmp, CONF)
    except OSError:
        pass


def cell_xy(r, c):
    return BX + GAP + c * (TILE + GAP), BY + GAP + r * (TILE + GAP)


SKILLS = [("WIPE", "一番小さい数を全部消す"), ("BOMB", "選んだ1枚を消す"), ("SWAP", "2枚を入れ替える")]
GAUGE_MAX = 100                               # 合体した数の log2 ずつ貯まる (8 を作ると +3)
PX0 = BX + BOARD_PX + 8                       # 右パネルの左端
PX1 = LCD_W - 5


class App:
    ANIM_FRAMES = 4

    def __init__(self, fb, keys, imu):
        self.fb, self.keys, self.imu = fb, keys, imu
        self.conf = load_conf()
        self.best = int(self.conf.get("best", 0))
        self.tilt_on = bool(self.conf.get("tilt_on", True))
        self.tilt = Tilt(self.conf.get("cal"), int(self.conf.get("sens", 1)) % len(SENS))
        self.sound = Sound(bool(self.conf.get("sound", True)), int(self.conf.get("volume", 70)))
        mode = self.conf.get("mascot", "png" if self.conf.get("mascot_png", True) else "bot")
        self.mascot = Mascot(mode)
        self.assist = bool(self.conf.get("assist", True))
        self.gauge = int(self.conf.get("gauge", 0))
        self.game = Game()
        if not (self.conf.get("game") and self.game.load(self.conf["game"])):
            self.game.new()
        self.toast = ("", 0)
        self.font = find_font(13)
        self.font_t = find_font(11)
        self.font_s = find_font(10)
        self.font_b = num_font(20)
        self.font_bs = num_font(13)
        self.font_w = num_font(12)
        self.bg = self._make_bg()
        self._tile_cache = {}
        self._move_t = 0.0
        self.happy_until = 0.0
        self.typed, self.typed_t = "", 0.0
        self.pick = None                        # BOMB/SWAP の選択中: {"skill", "cur", "first"}
        self.t0 = time.time()
        self.was_over = not self.game.can_move()

    # ---- 保存
    def save(self):
        self.conf.update({"best": self.best, "tilt_on": self.tilt_on, "sens": self.tilt.sens,
                          "cal": self.tilt.cal, "game": self.game.to_dict(), "gauge": self.gauge,
                          "sound": self.sound.on, "volume": self.sound.vol, "mascot": self.mascot.mode,
                          "assist": self.assist})
        save_conf(self.conf)

    @property
    def skill_ready(self):
        return self.assist and self.gauge >= GAUGE_MAX

    def say(self, msg, sec=1.8):
        self.toast = (msg, time.time() + sec)

    # ---- 描画の部品
    def _make_bg(self):
        img = honeycomb_bg()
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((BX, BY, BX + BOARD_PX - 1, BY + BOARD_PX - 1), 6, fill=(34, 32, 30),
                            outline=(60, 54, 44))
        for r in range(N):
            for c in range(N):
                x, y = cell_xy(r, c)
                d.rounded_rectangle((x, y, x + TILE - 1, y + TILE - 1), 4, fill=(52, 48, 44))
        return img

    def tile_img(self, v, size=TILE):
        key = (v, size)
        if key in self._tile_cache:
            return self._tile_cache[key]
        bgc, fgc = TILE_COL.get(v, BIG_COL)
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((0, 0, size - 1, size - 1), max(2, size // 7), fill=bgc + (255,))
        s = str(v)
        fs = {1: 17, 2: 16, 3: 13, 4: 10}.get(len(s), 8)
        fs = max(6, int(fs * size / TILE))
        f = num_font(fs)
        bb = d.textbbox((0, 0), s, font=f)
        d.text(((size - (bb[2] - bb[0])) / 2 - bb[0], (size - (bb[3] - bb[1])) / 2 - bb[1]), s,
               fill=fgc, font=f)
        self._tile_cache[key] = img
        return img

    def paste_tile(self, img, v, x, y, scale=1.0):
        size = max(4, int(round(TILE * scale)))
        t = self.tile_img(v, size)
        off = (TILE - size) / 2
        img.paste(t, (int(round(x + off)), int(round(y + off))), t)

    def draw_board(self, img, anim=None, t=1.0):
        """anim があれば t (0→1) の途中の絵。t>=1 なら完成形 (合体は少し膨らむ)"""
        g = self.game
        if anim is None or t >= 1.0:
            pop = {}
            if anim is not None:
                for p in anim["merged"]:
                    pop[p] = 1.0 + 0.18 * max(0.0, 1.0 - (t - 1.0) * 3)
                for p in anim["new"]:
                    pop[p] = min(1.0, 0.3 + (t - 1.0) * 2.1)
            for r in range(N):
                for c in range(N):
                    v = g.b[r][c]
                    if v:
                        x, y = cell_xy(r, c)
                        self.paste_tile(img, v, x, y, pop.get((r, c), 1.0))
            return
        e = 1 - (1 - t) ** 2                     # ease-out
        for (sr, sc), (dr, dc), v in anim["moves"]:
            x0, y0 = cell_xy(sr, sc)
            x1, y1 = cell_xy(dr, dc)
            self.paste_tile(img, v, x0 + (x1 - x0) * e, y0 + (y1 - y0) * e)

    def draw_pick(self, img):
        if not self.pick:
            return
        d = ImageDraw.Draw(img)
        pulse = int(time.time() * 6) % 2
        if self.pick.get("first"):
            x, y = cell_xy(*self.pick["first"])
            d.rounded_rectangle((x - 2, y - 2, x + TILE + 1, y + TILE + 1), 5, outline=(255, 255, 255), width=2)
        x, y = cell_xy(*self.pick["cur"])
        col = ACC if pulse else (255, 230, 170)
        d.rounded_rectangle((x - 2, y - 2, x + TILE + 1, y + TILE + 1), 5, outline=col, width=3)

    def mascot_state(self):
        now = time.time()
        g = self.game
        if not g.can_move() and not self.skill_ready:
            return "sad"
        if now < self.happy_until:
            return "happy"
        empty = sum(1 for row in g.b for v in row if not v)
        if empty <= 2:
            return "sweat"
        return "idle"

    def draw_side(self, img):
        d = ImageDraw.Draw(img)
        x0, x1 = PX0, PX1
        # スコアとベスト
        d.text((x0, BY), "スコア", fill=SUB, font=self.font_s)
        sc = str(self.game.score)
        d.text((x0, BY + 11), sc, fill=FG, font=self.font_b)
        gained = (self.game.anim or {}).get("gained")
        if gained and time.time() - self._move_t < 0.8:
            d.text((x0 + self.font_b.getlength(sc) + 3, BY + 17), f"+{gained}", fill=ACC, font=self.font_s)
        bx = x1 - 50
        d.text((bx, BY), "ベスト", fill=SUB, font=self.font_s)
        d.text((bx, BY + 13), str(max(self.best, self.game.score)), fill=ACC, font=self.font_bs)
        # キャラ
        my = BY + 37
        if self.mascot.visible:
            img.paste(m := self.mascot.render(self.mascot_state(), time.time() - self.t0), (x0, my), m)
        # 傾きメーター (小さい六角形)
        cx, cy, rr = x0 + 85, my + 20, 17
        on = self.tilt_on and self.imu.ok and self.tilt.cal
        col = ACC if on else (90, 96, 110)
        if on:
            glow_hex(img, cx, cy, rr, col)
        d = ImageDraw.Draw(img)
        if not on:
            d.line(hexpts(cx, cy, rr) + [hexpts(cx, cy, rr)[0]], fill=col, width=2)
        rin = rr * 0.62
        d.ellipse((cx - rin, cy - rin, cx + rin, cy + rin), outline=ACC_DIM if on else (50, 54, 64))
        if on:
            k = rin / self.tilt.th
            bx_ = max(-rr + 4, min(rr - 4, self.tilt.tx * k))
            by_ = max(-rr + 4, min(rr - 4, -self.tilt.ty * k))
            bc = ACC if self.tilt.armed else (200, 120, 60)
            d.ellipse((cx + bx_ - 3, cy + by_ - 3, cx + bx_ + 3, cy + by_ + 3), fill=bc)
        tx = cx + rr + 5
        if not self.imu.ok:
            t1, t2 = "傾き", "なし"
        elif not self.tilt_on:
            t1, t2 = "傾き", "OFF"
        else:
            t1, t2 = "感度", SENS[self.tilt.sens][0]
        d.text((tx, cy - 14), t1, fill=SUB, font=self.font_s)
        d.text((tx, cy - 2), t2, fill=FG if on else (110, 116, 130), font=self.font_t)
        d.text((cx - rr, my + 44), "音 " + ("ON" if self.sound.on else "OFF"),
               fill=SUB if self.sound.on else (90, 96, 110), font=self.font_s)
        if on and not self.tilt.armed:
            d.text((cx + 8, my + 44), "戻して", fill=(200, 120, 60), font=self.font_s)
        # スキル: ゲージ + 単語
        gy = BY + 101
        if not self.assist:
            d.text((x0, gy + 8), "お助けスキル なし", fill=(80, 84, 96), font=self.font_s)
            return d
        full = self.gauge >= GAUGE_MAX
        d.rounded_rectangle((x0, gy, x1, gy + 5), 2, fill=(40, 40, 46))
        w = int((x1 - x0) * min(1.0, self.gauge / GAUGE_MAX))
        if w > 2:
            gc = ACC if not full or int(time.time() * 4) % 2 else (255, 230, 170)
            d.rounded_rectangle((x0, gy, x0 + w, gy + 5), 2, fill=gc)
        cw = (x1 - x0 - 8) // 3
        for i, (word, _) in enumerate(SKILLS):
            cx0 = x0 + i * (cw + 4)
            active = full and not self.pick
            typing = active and self.typed and word.startswith(self.typed)
            picking = self.pick and self.pick["skill"] == word
            oc = ACC if (typing or picking) else (ACC_DIM if active else (44, 46, 54))
            d.rounded_rectangle((cx0, gy + 10, cx0 + cw, gy + 27), 4, fill=(24, 24, 30), outline=oc,
                                width=2 if (typing or picking) else 1)
            tw = self.font_w.getlength(word)
            lx = cx0 + (cw - tw) / 2
            for j, ch in enumerate(word):
                if picking or (typing and j < len(self.typed)):
                    c = (255, 255, 255)
                elif active:
                    c = ACC
                else:
                    c = (80, 84, 96)
                d.text((lx, gy + 12), ch, fill=c, font=self.font_w)
                lx += self.font_w.getlength(ch)
        return d

    def chrome(self, img):
        d = ImageDraw.Draw(img)
        d.rectangle((0, 0, LCD_W, TOP_H - 1), fill=(0, 0, 0))
        d.text((5, 1), "HEXA 2048", fill=ACC, font=self.font_bs)
        if not self.draw_toast(d):
            st = f"MAX {self.game.max_tile()}"
            d.text((LCD_W - 4 - self.font_t.getlength(st), 3), st, fill=SUB, font=self.font_t)
            if self.skill_ready and not self.pick:
                s = "スキル準備OK! 単語を打つ"
                d.text((14 + int(self.font_bs.getlength("HEXA 2048")), 3), s, fill=ACC if int(time.time() * 3) % 2 else (255, 230, 170), font=self.font_t)
        d.rectangle((0, LCD_H - BOT_H, LCD_W, LCD_H), fill=(0, 0, 0))
        if self.pick:
            hint = "選んで ENTER (傾き/FXZC で移動)  ESC:やめる"
        else:
            hint = "ENTER:設定 SPC:水平 U:戻す N:新規 ESC:終了"
        d.text((4, LCD_H - BOT_H + 2), hint, fill=(210, 210, 210), font=self.font_s)
        return img

    def draw_toast(self, d):
        """お知らせは上のバー (タイトルの右) に出す。盤やスキル欄を隠さない"""
        msg, until = self.toast
        if not (msg and time.time() < until):
            return False
        x0, x1 = 10 + int(self.font_bs.getlength("HEXA 2048")), LCD_W - 3
        f = self.font_t if self.font_t.getlength(msg) <= x1 - x0 - 12 else self.font_s
        d.rounded_rectangle((x0, 1, x1, TOP_H - 2), 6, fill=(70, 44, 10), outline=ACC)
        d.text((x0 + 6, 3 if f is self.font_t else 4), msg, fill=(255, 255, 255), font=f)
        return True

    def frame(self, anim=None, t=1.0):
        img = self.bg.copy()
        self.draw_board(img, anim, t)
        self.draw_pick(img)
        self.draw_side(img)
        if not self.game.can_move() and anim is None and not self.pick:
            self.draw_over(img)
        return self.chrome(img)

    def draw_over(self, img):
        ov = Image.new("RGB", (BOARD_PX, BOARD_PX), (0, 0, 0))
        reg = img.crop((BX, BY, BX + BOARD_PX, BY + BOARD_PX))
        img.paste(Image.blend(reg, ov, 0.78), (BX, BY))
        d = ImageDraw.Draw(img)
        cx = BX + BOARD_PX / 2
        if self.skill_ready:
            rows = [("ピンチ!", self.font, ACC), ("スキルで逆転", self.font, FG)]
            sub = "単語を打つ"
        else:
            rows = [("もう動かせません", self.font, FG), (f"{self.game.score}", self.font_b, ACC)]
            sub = "N:新規  U:戻す"
        for i, (txt, f, c) in enumerate(rows):
            d.text((cx - f.getlength(txt) / 2, BY + 38 + i * 22), txt, fill=c, font=f)
        d.text((cx - self.font_t.getlength(sub) / 2, BY + 92), sub, fill=SUB, font=self.font_t)

    # ---- 動き
    def animate(self, anim):
        for i in range(1, self.ANIM_FRAMES + 1):
            self.fb.show(self.frame(anim, i / self.ANIM_FRAMES))
            self.sleep(0.012)
        for t in (1.15, 1.35, 1.6):
            self.fb.show(self.frame(anim, t))
            self.sleep(0.012)

    def do_move(self, direction):
        if not self.game.move(direction):
            return False
        self._move_t = time.time()
        anim = self.game.anim
        vals = [self.game.b[r][c] for r, c in anim["merged"]]
        if vals:
            self.sound.merge(vals)
        if vals and self.assist:
            before = self.gauge
            self.gauge = min(GAUGE_MAX, self.gauge + sum(int(math.log2(v)) for v in vals))
            if before < GAUGE_MAX <= self.gauge:
                self.say("ゲージ満タン! WIPE/BOMB/SWAP を打て", 3)
        if vals:
            self.happy_until = time.time() + (2.0 if max(vals) >= 128 else 0.9)
        self.animate(anim)
        self.best = max(self.best, self.game.score)
        if anim.get("just_won"):
            self.say("2048 達成! そのまま続けられます", 3.5)
            self.happy_until = time.time() + 4
        self.check_over()
        self.save()
        return True

    def check_over(self):
        over = not self.game.can_move()
        if over and not self.was_over and not self.skill_ready:
            self.sound.over()
        self.was_over = over

    # ---- スキル
    def type_letter(self, ch):
        """スキルの単語入力。使ったら True (ほかの機能のキーとしては使わない)"""
        if self.pick or not self.skill_ready:
            return False
        if self.typed and time.time() - self.typed_t > 3.0:
            self.typed = ""
        cand = self.typed + ch.upper()
        if any(w.startswith(cand) for w, _ in SKILLS):
            self.typed, self.typed_t = cand, time.time()
            if cand in [w for w, _ in SKILLS]:
                self.typed = ""
                self.start_skill(cand)
            else:
                self.sound.key()
            return True
        if self.typed:
            self.typed = ""
            self.sound.miss()
            self.say("ミス! 最初から")
            return True
        return False

    def start_skill(self, word):
        desc = dict(SKILLS)[word]
        if word == "WIPE":
            if self.game.skill_wipe():
                self.finish_skill("WIPE! 一番小さい数を消しました")
            return
        # BOMB / SWAP は盤を選ぶ。最初は一番小さいタイルの上
        tiles = [(self.game.b[r][c], r, c) for r in range(N) for c in range(N) if self.game.b[r][c]]
        cur = min(tiles)[1:] if tiles else (0, 0)
        self.pick = {"skill": word, "cur": cur, "first": None}
        self.sound.key()
        self.say(f"{word}: {desc}", 2.5)

    def finish_skill(self, msg):
        self.gauge = 0
        self.pick = None
        self.sound.skill()
        self.happy_until = time.time() + 2.0
        self.say(msg, 2.2)
        self.was_over = not self.game.can_move()
        self.save()

    def pick_move(self, act):
        r, c = self.pick["cur"]
        dr, dc = {"LEFT": (0, -1), "RIGHT": (0, 1), "UP": (-1, 0), "DOWN": (1, 0)}[act]
        self.pick["cur"] = ((r + dr) % N, (c + dc) % N)

    def pick_enter(self):
        p = self.pick
        r, c = p["cur"]
        if p["skill"] == "BOMB":
            if self.game.skill_bomb(r, c):
                self.finish_skill("BOMB! 1枚消しました")
            else:
                self.sound.miss()
                self.say("タイルを選んでください")
        else:
            if p["first"] is None:
                p["first"] = (r, c)
                self.sound.key()
                self.say("入れ替える相手を選んで ENTER")
            elif p["first"] == (r, c):
                p["first"] = None
            elif self.game.skill_swap(p["first"], (r, c)):
                self.finish_skill("SWAP! 入れ替えました")
            else:
                self.sound.miss()

    # ---- 校正
    def sleep(self, s):
        time.sleep(s)

    def calibrate(self):
        """3段階: 水平 → 右を下げる → 上を下げる。ESC でやめる"""
        if not self.imu.ok:
            self.say("IMU が見つかりません (キーで遊べます)", 3)
            return False
        steps = ["持ちやすい角度で止めて ENTER", "画面の右側を下げて ENTER", "画面の上側を下げて ENTER"]
        got = []
        self.keys.flush(0.2)
        i = 0
        while i < len(steps):
            self.tilt.feed(self.imu.read())
            img = Image.blend(self.bg, Image.new("RGB", self.bg.size), 0.5)
            d = ImageDraw.Draw(img)
            d.rounded_rectangle((20, 30, LCD_W - 20, LCD_H - 30), 8, fill=(26, 30, 38), outline=ACC, width=2)
            d.text((32, 38), f"傾きの校正  {i + 1}/3", fill=ACC, font=self.font)
            d.text((32, 62), steps[i], fill=FG, font=self.font)
            ax, ay = LCD_W - 70, 100
            glow_hex(img, ax, ay, 22, ACC if i == 0 else ACC_DIM)
            d = ImageDraw.Draw(img)
            if i == 1:
                d.polygon([(ax + 6, ay - 8), (ax + 18, ay), (ax + 6, ay + 8)], fill=ACC)
            elif i == 2:
                d.polygon([(ax - 8, ay - 6), (ax, ay - 18), (ax + 8, ay - 6)], fill=ACC)
            else:
                d.ellipse((ax - 4, ay - 4, ax + 4, ay + 4), fill=ACC)
            if self.tilt.g:
                d.text((32, 90), "g = " + " ".join(f"{x:+.2f}" for x in self.tilt.g), fill=SUB, font=self.font_s)
            d.text((32, LCD_H - 48), "ESC: やめる", fill=SUB, font=self.font_t)
            d.rectangle((0, 0, LCD_W, TOP_H - 1), fill=(0, 0, 0))
            d.text((5, 1), "HEXA 2048", fill=ACC, font=self.font_bs)
            self.draw_toast(d)
            self.fb.show(img)
            for kind, val in self.keys.poll(0.03):
                if kind == "ACT" and val == "ESC":
                    self.keys.flush(0.1)
                    return False
                if kind == "ACT" and val in ("ENTER", "SPACE") and self.tilt.g:
                    acc, n = [0.0, 0.0, 0.0], 0
                    end = time.time() + 0.3
                    while time.time() < end:
                        v = self.imu.read()
                        if v:
                            acc = [a + b for a, b in zip(acc, vnorm(v))]
                            n += 1
                        self.sleep(0.01)
                    got.append(vnorm(acc) if n else self.tilt.g)
                    i += 1
                    if i == len(steps):
                        cal = make_cal(*got)
                        if cal is None:
                            self.say("傾きが小さすぎます。もう少し大きく傾けて", 3)
                            got, i = [], 0
                            continue
                        self.tilt.set_cal(cal)
                        self.tilt.g = None
                        self.tilt.armed = False
                        self.save()
                        self.say("校正しました")
                        self.keys.flush(0.1)
                        return True
        return False

    def confirm_quit(self):
        base = self.frame()
        img = Image.blend(base, Image.new("RGB", base.size), 0.65)
        d = ImageDraw.Draw(img)
        x0, y0, x1, y1 = 30, 46, LCD_W - 30, LCD_H - 42
        d.rounded_rectangle((x0, y0, x1, y1), 8, fill=(26, 30, 38), outline=ACC, width=2)
        for i, (txt, font, col) in enumerate([("終了しますか? 盤面は保存されます", self.font, FG),
                                              ("ENTER: 終了    ESC: 戻る", self.font_s, ACC)]):
            d.text(((LCD_W - font.getlength(txt)) / 2, y0 + 14 + i * 26), txt, fill=col, font=font)
        self.fb.show(img)
        self.keys.flush(0.2)
        while True:
            for kind, val in self.keys.poll(0.5):
                self.keys.flush(0.1)
                return kind == "ACT" and val == "ENTER"

    # ---- 設定
    def cycle_mascot(self, step):
        ms = self.mascot.modes()
        cur = self.mascot.mode if self.mascot.mode in ms else "bot"
        self.mascot.mode = ms[(ms.index(cur) + step) % len(ms)]

    def setting_rows(self):
        """(キー, 名前, 今の値, 説明)"""
        imu_ok = self.imu.ok
        return [
            ("sound", "音", "ON" if self.sound.on else "OFF", "合体・スキル・詰みの効果音"),
            ("vol", "音量", f"{self.sound.vol}%", "←→ で変える。変えると試しに鳴る"),
            ("mascot", "キャラ", self.mascot.label(),
             "右に出るキャラ" if self.mascot.png else
             "右に出るキャラ。ゴマエビちゃんは絵 (assets/mascot) を置くと選べる"),
            ("assist", "お助けスキル", "有り" if self.assist else "無し",
             "無しにするとゲージとスキルが出ない。ふつうの 2048"),
            ("tilt", "傾き操作", ("ON" if self.tilt_on else "OFF") if imu_ok else "IMU なし",
             "OFF にするとキーだけで動かす"),
            ("sens", "傾き感度", f"{SENS[self.tilt.sens][0]} {SENS[self.tilt.sens][1]}°", "何度傾けたら1手動くか"),
            ("cal", "傾きの校正", "ENTER で開始", "持ち方を変えた時や、向きがずれる時に"),
        ]

    def change_setting(self, key, step):
        if key == "sound":
            self.sound.on = not self.sound.on
            if self.sound.on:
                self.sound.merge([8])
        elif key == "vol":
            self.sound.vol = max(10, min(100, self.sound.vol + 10 * step))
            was, self.sound.on = self.sound.on, True
            self.sound.merge([16])
            self.sound.on = was
        elif key == "mascot":
            self.cycle_mascot(step)
            self.happy_until = time.time() + 1.2
        elif key == "assist":
            self.assist = not self.assist
            self.pick, self.typed = None, ""
        elif key == "tilt" and self.imu.ok:
            self.tilt_on = not self.tilt_on
            self.tilt.armed = False
            if self.tilt_on and not self.tilt.cal:
                self.calibrate()
        elif key == "sens":
            self.tilt.sens = (self.tilt.sens + step) % len(SENS)
        elif key == "cal":
            self.calibrate()
        self.save()

    def wrap(self, text, font, width):
        lines, cur = [], ""
        for ch in text:
            if font.getlength(cur + ch) > width:
                lines.append(cur)
                cur = ch.lstrip()
            else:
                cur += ch
        return lines + ([cur] if cur else [])

    def draw_settings(self, sel):
        img = Image.blend(self.bg, Image.new("RGB", self.bg.size), 0.55)
        d = ImageDraw.Draw(img)
        rows = self.setting_rows()
        lx0, lx1, rh = 6, 204, 18
        for i, (key, name, val, _) in enumerate(rows):
            y = BY + 2 + i * rh
            on = i == sel
            if on:
                d.rounded_rectangle((lx0, y, lx1, y + rh - 2), 5, fill=(60, 40, 12), outline=ACC)
            d.text((lx0 + 6, y + 2), f"{i + 1} {name}", fill=FG if on else SUB, font=self.font_t)
            vx = lx0 + 92
            if key == "vol":
                bw = 60
                d.rectangle((vx, y + 6, vx + bw, y + 10), fill=(44, 46, 54))
                d.rectangle((vx, y + 6, vx + int(bw * self.sound.vol / 100), y + 10),
                            fill=ACC if self.sound.on else (110, 116, 130))
                d.text((vx + bw + 5, y + 2), val, fill=FG if on else SUB, font=self.font_s)
            else:
                vc = ACC if on else FG
                if key == "cal":
                    vc = ACC if on else (110, 116, 130)
                d.text((vx, y + 2), f"< {val} >" if on and key != "cal" else val, fill=vc, font=self.font_t)
        # 右: キャラのプレビューと説明
        rx = lx1 + 8
        if self.mascot.visible:
            st = "happy" if time.time() < self.happy_until else "idle"
            m = self.mascot.render(st, time.time() - self.t0)
            img.paste(m, (rx + (LCD_W - 4 - rx - MASC) // 2, BY + 2), m)
        else:
            d.text((rx + 22, BY + 26), "キャラなし", fill=(90, 96, 110), font=self.font_s)
        desc = rows[sel][3]
        for i, line in enumerate(self.wrap(desc, self.font_s, LCD_W - 6 - rx)[:5]):
            d.text((rx, BY + 66 + i * 13), line, fill=SUB, font=self.font_s)
        d.rectangle((0, 0, LCD_W, TOP_H - 1), fill=(0, 0, 0))
        d.text((5, 1), "HEXA 2048", fill=ACC, font=self.font_bs)
        if not self.draw_toast(d):
            d.text((14 + int(self.font_bs.getlength("HEXA 2048")), 3), "設定", fill=FG, font=self.font_t)
        d.rectangle((0, LCD_H - BOT_H, LCD_W, LCD_H), fill=(0, 0, 0))
        d.text((4, LCD_H - BOT_H + 2), "↑↓:選ぶ ←→/ENTER:変える 1-7:直接 ESC:戻る",
               fill=(210, 210, 210), font=self.font_s)
        return img

    def settings(self):
        sel = getattr(self, "_set_sel", 0)
        self.keys.flush(0.15)
        while True:
            n = len(self.setting_rows())
            self.fb.show(self.draw_settings(sel))
            for kind, val in self.keys.poll(0.05):
                key = self.setting_rows()[sel][0]
                if kind == "ACT" and val in ("ESC", "BS", "TAB"):
                    self._set_sel = sel
                    self.keys.flush(0.1)
                    return
                if kind == "ACT" and val == "UP":
                    sel = (sel - 1) % n
                elif kind == "ACT" and val == "DOWN":
                    sel = (sel + 1) % n
                elif kind == "ACT" and val in ("LEFT", "RIGHT"):
                    if key != "cal":
                        self.change_setting(key, -1 if val == "LEFT" else 1)
                elif kind == "ACT" and val in ("ENTER", "SPACE"):
                    self.change_setting(key, 1)
                elif kind == "CHAR" and val in "1234567"[:n]:
                    sel = int(val) - 1
                elif kind == "CHAR" and val == "q":
                    self._set_sel = sel
                    return

    # ---- ループ
    def handle(self, kind, val):
        """キー1つ。終了なら理由の文字列を返す"""
        if kind == "CHAR" and self.type_letter(val):
            return None
        if self.pick:
            if kind == "ACT" and val in ("UP", "DOWN", "LEFT", "RIGHT"):
                self.pick_move(val)
            elif kind == "ACT" and val in ("ENTER", "SPACE"):
                self.pick_enter()
            elif kind == "ACT" and val in ("ESC", "BS"):
                self.pick = None
                self.say("スキルをやめました (ゲージはそのまま)")
            return None
        if kind == "ACT" and val == "ESC":
            if self.confirm_quit():
                self.save()
                return "ESC"
        elif kind == "ACT" and val in ("UP", "DOWN", "LEFT", "RIGHT"):
            self.do_move(val)
        elif kind == "ACT" and val in ("ENTER", "TAB"):
            self.settings()
        elif kind == "ACT" and val == "BS":
            self.typed = ""
        elif (kind == "ACT" and val == "SPACE") or (kind == "CHAR" and val == "0"):
            if self.tilt.level_here():
                self.save()
                self.say("水平にしました")
        elif kind == "CHAR" and val == "u":
            self.say("1手戻しました" if self.game.undo() else "戻せません")
            self.was_over = not self.game.can_move()
            self.save()
        elif kind == "CHAR" and val == "n":
            self.game.new()
            self.gauge = 0
            self.was_over = False
            self.save()
            self.say("新しいゲーム")
            self._move_t = 0
        elif kind == "CHAR" and val == "g":
            self.calibrate()
        elif kind == "CHAR" and val == "t":
            self.tilt_on = not self.tilt_on
            self.tilt.armed = False
            self.say("傾き操作 ON" if self.tilt_on else "傾き操作 OFF")
            self.save()
            if self.tilt_on and self.imu.ok and not self.tilt.cal:
                self.calibrate()
        elif kind == "CHAR" and val == "s":
            self.tilt.sens = (self.tilt.sens + 1) % len(SENS)
            self.say(f"感度 {SENS[self.tilt.sens][0]} ({SENS[self.tilt.sens][1]}°)")
            self.save()
        elif kind == "CHAR" and val == "v":
            self.sound.on = not self.sound.on
            self.say("音 ON" if self.sound.on else "音 OFF")
            if self.sound.on:
                self.sound.merge([8])
            self.save()
        elif kind == "CHAR" and val == "k":
            self.cycle_mascot(1)
            self.save()
        elif kind == "CHAR" and val == "q":
            self.save()
            return "q"
        return None

    def run(self):
        self.keys.flush(0.3)
        if self.imu.ok and self.tilt_on and not self.tilt.cal:
            self.calibrate()
        elif not self.imu.ok:
            self.say("IMU が見つかりません (キーで遊べます)", 3)
        if self.game.anim:
            self.animate(self.game.anim)
        last_draw = 0
        while True:
            if self.tilt_on and self.imu.ok and self.tilt.cal:
                self.tilt.feed(self.imu.read())
                g = self.tilt.gesture()
                if g and self.pick:
                    self.pick_move(g)
                elif g and self.game.can_move():
                    self.do_move(g)
            for kind, val in self.keys.poll(0.02):
                r = self.handle(kind, val)
                if r:
                    return r
            now = time.time()
            if now - last_draw > 0.05:            # キャラと傾きメーターのため 20fps で描き直す
                self.fb.show(self.frame())
                last_draw = now


# ================================================================ launcher (HEXA POWER と同じ)
def launcher_pids():
    pids = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            cmd = open(f"/proc/{d}/cmdline", "rb").read()
        except OSError:
            continue
        if b"M5CardputerZero-APPLaunch" in cmd:
            pids.append(int(d))
    return pids


def signal_launcher(sig):
    for pid in launcher_pids():
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass


# ================================================================ PC 用シミュレーション
class SimFB:
    def __init__(self, outdir):
        self.outdir, self.img = outdir, None
        os.makedirs(outdir, exist_ok=True)

    def show(self, img):
        self.img = img.copy()

    def snap(self, name):
        self.img.resize((LCD_W * 2, LCD_H * 2), Image.NEAREST).save(os.path.join(self.outdir, name))

    def clear(self):
        pass


class SimKeys:
    """台本: [(待つ秒, ev)]。ev = ('ACT','ENTER') / ('CHAR','b') / ('SNAP','x.png') /
    ('TILT',(x,y,z)) / ('CALL', 関数) / ('NOP',)"""

    def __init__(self, script, fb, imu):
        self.script, self.fb, self.imu, self.t = list(script), fb, imu, time.time()

    def poll(self, timeout=0.0):
        time.sleep(min(timeout, 0.02))
        out = []
        while self.script and time.time() - self.t >= self.script[0][0]:
            _, ev = self.script.pop(0)
            self.t = time.time()
            if ev[0] == "SNAP":
                if self.fb.img is not None:
                    self.fb.snap(ev[1])
            elif ev[0] == "TILT":
                self.imu.v = ev[1]
            elif ev[0] == "CALL":
                ev[1]()
            elif ev[0] != "NOP":
                out.append(ev)
                break
        if not self.script and not out:
            out.append(("CHAR", "q"))
        return out

    def flush(self, sec=0):
        pass


SIM_HOLD = vnorm((0.0, -0.5, 0.86))           # 少し手前に起こして持っている


class SimIMU:
    ok = True
    info = "sim"

    def __init__(self):
        self.v = SIM_HOLD

    def read(self):
        return tuple(x * 16384 + random.uniform(-80, 80) for x in self.v)


def tilt_vec(right_deg, up_deg):
    """sim 用: 持ち方 SIM_HOLD から右/上の側を下げた時の重力 (この sim では本体 X が右)"""
    R = (1.0, 0.0, 0.0)
    U = vnorm(vreject((0.0, 1.0, 0.0), SIM_HOLD))
    sr, su = math.sin(math.radians(right_deg)), math.sin(math.radians(up_deg))
    return vnorm(tuple(b + sr * r + su * u for b, r, u in zip(SIM_HOLD, R, U)))


def run_sim(outdir):
    global CONF
    CONF = os.path.join(outdir, "hexa2048.json")
    if os.path.exists(CONF):
        os.remove(CONF)
    fb = SimFB(outdir)
    imu = SimIMU()
    ref = []
    A, C = (lambda v: ("ACT", v)), (lambda v: ("CHAR", v))
    T = lambda r, u: ("TILT", tilt_vec(r, u))          # noqa: E731

    def fill():
        ref[0].gauge = GAUGE_MAX

    def pinch():
        ref[0].game.b = [[2, 4, 8, 16], [32, 64, 2, 4], [8, 16, 32, 128], [4, 2, 0, 0]]

    def word(w):
        return [(0.05, C(ch.lower())) for ch in w]
    script = [(0.5, ("SNAP", "01_cal1.png")), (0.1, A("ENTER")),
              (0.1, T(30, 0)), (0.5, ("SNAP", "02_cal2.png")), (0.1, A("ENTER")),
              (0.1, T(0, 30)), (0.5, ("SNAP", "03_cal3.png")), (0.1, A("ENTER")),
              (0.1, T(0, 0)), (0.6, ("SNAP", "04_start.png"))]
    for r, u in [(25, 0), (0, 0), (0, -25), (0, 0), (-25, 0), (0, 0), (0, 25), (0, 0)] * 3:
        script += [(0.05, T(r, u)), (0.35, ("NOP",))]
    script += [(0.05, T(12, 8)), (0.15, ("SNAP", "05_tilting.png")), (0.05, T(0, 0)), (0.3, ("NOP",))]
    for d in ["LEFT", "DOWN", "RIGHT", "DOWN"] * 10:
        script += [(0.02, A(d))]
    script += [(0.05, ("SNAP", "06_happy.png")), (1.5, ("NOP",)),
               (0.1, ("CALL", pinch)), (0.3, ("SNAP", "07_sweat.png")),
               (0.1, ("CALL", fill)), (0.3, ("SNAP", "08_ready.png"))]
    script += word("BO") + [(0.2, ("SNAP", "09_typing.png"))] + word("MB")
    script += [(0.3, ("SNAP", "10_bomb_pick.png")), (0.1, A("RIGHT")), (0.1, A("ENTER")),
               (0.3, ("SNAP", "11_bomb_done.png")),
               (0.1, ("CALL", fill))] + word("SWAP") + [
               (0.1, A("ENTER")), (0.1, A("DOWN")), (0.2, ("SNAP", "12_swap_pick.png")), (0.1, A("ENTER")),
               (0.3, ("SNAP", "13_swap_done.png")),
               (0.1, ("CALL", fill))] + word("WIX") + [(0.2, ("SNAP", "14_miss.png"))] + word("WIPE") + [
               (0.3, ("SNAP", "15_wipe.png")),
               (0.1, A("ENTER")), (0.3, ("SNAP", "18_settings.png")),
               (0.1, A("DOWN")), (0.1, A("RIGHT")), (0.1, A("RIGHT")), (0.3, ("SNAP", "19_volume.png")),
               (0.1, A("DOWN")), (0.1, A("RIGHT")), (0.3, ("SNAP", "20_mascot_none.png")),
               (0.1, A("DOWN")), (0.1, A("ENTER")), (0.3, ("SNAP", "21_assist_off.png")),
               (0.1, A("ESC")), (0.3, ("SNAP", "22_main_plain.png"))]
    keys = SimKeys(script, fb, imu)
    app = App(fb, keys, imu)
    ref.append(app)
    app.sleep = lambda s: None
    app.run()
    g = app.game
    print("sim ok, score", g.score, "max", g.max_tile(), "vol", app.sound.vol, "mascot", app.mascot.mode,
          "assist", app.assist)
    g.b = [[2, 4, 2, 4], [4, 2, 4, 2], [2, 4, 2, 4], [4, 2, 4, 1024]]
    g.anim = None
    app.gauge = 40
    fb.show(app.frame())
    fb.snap("16_over.png")
    app.gauge = GAUGE_MAX
    fb.show(app.frame())
    fb.snap("17_over_skill.png")
    print("sim done:", outdir)


# ================================================================ main
def probe():
    imu = IMU()
    print("IMU:", imu.info)
    for d in sorted(glob.glob("/sys/bus/iio/devices/iio:device*")):
        print("  ", d, open_text(d + "/name"), sorted(os.path.basename(p) for p in glob.glob(d + "/in_accel*"))[:8])
    if imu.ok:
        for _ in range(5):
            v = imu.read()
            print("  accel", v, "g =", " ".join(f"{x:+.2f}" for x in vnorm(v)) if v else "")
            time.sleep(0.2)
    c = load_conf()
    print("校正:", "済み" if c.get("cal") else "まだ", " ベスト:", c.get("best", 0))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--sim", metavar="OUTDIR")
    ap.add_argument("--no-pause", action="store_true", help="ランチャーを一時停止しない")
    ap.add_argument("--check-font", action="store_true", help="使う日本語フォントを表示 (無ければ終了コード1)")
    a = ap.parse_args()
    if a.check_font:
        find_font(12)
        print("font:", _FONT_FILE.get(False) or "見つかりません")
        raise SystemExit(0 if _FONT_FILE.get(False) else 1)
    if a.probe:
        return probe()
    if a.sim:
        return run_sim(a.sim)
    fb = FrameBuffer()
    keys = Keys(find_keyboard())
    paused = False
    if not a.no_pause and launcher_pids():
        signal_launcher(signal.SIGSTOP)
        paused = True
        for sg in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(sg, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    reason = "unknown"
    app = None
    try:
        print(f"HEXA 2048 {VERSION}", flush=True)
        imu = IMU()
        print("IMU:", imu.info, flush=True)
        app = App(fb, keys, imu)
        reason = app.run()
    except KeyboardInterrupt:
        reason = "Ctrl+C"
    except Exception:
        import traceback
        traceback.print_exc()
        reason = "error"
    finally:
        print("exit:", reason, flush=True)
        if app:
            app.save()
        keys.close()
        fb.clear()
        if paused:
            signal_launcher(signal.SIGCONT)


if __name__ == "__main__":
    main()
