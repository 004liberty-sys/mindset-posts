"""動きのあるリールの見本を2本つくる（同じ台本・15秒・声なし・BGMあり）。

  A: 実写の無料動画素材（Pexels）＋ 1語ずつ飛び出す字幕
  B: 今の劇画風イラスト（008の背景）をなめらかに動かす ＋ 光の粒 ＋ 同じ字幕

使い方（C:\\sns-auto で）:
  python samples/make_samples.py          … A と B の両方
  python samples/make_samples.py A        … A だけ
  python samples/make_samples.py B        … B だけ

必要なもの:
  A: secrets/pexels_key.txt に Pexels の API キーを1行で保存しておく
  B: backgrounds/008_a.png など（008の背景）
  BGM: BGM フォルダの最初の mp3（なければ無音）

出力: samples/out/sample_A_stock.mp4, samples/out/sample_B_illust.mp4
"""
import json
import math
import random
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

W, H, FPS = 1080, 1920, 30
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "samples" / "out"
CACHE = ROOT / "samples" / "cache"
BRAND = "@mind.set.jp"

# 字幕：「|」で区切ったかたまりが順番に飛び出す。*で囲んだかたまりは色つき。
# (字幕, 秒数, A の検索語, B の画像)
SCRIPT = [
    ("否定された人ほど、|*最後に勝つ。*", 2.4, "storm clouds city night", "008_a"),
    ("本田宗一郎は|部品が50本中|*3本しか*|合格しなかった。", 2.4, "factory worker hands metal", "008_a2"),
    ("ビートルズは|レコード会社に|*落とされた。*", 2.0, "rain window night", "008_b"),
    ("ディズニーは|21歳で|*会社を潰した。*", 2.0, "empty office night", "008_b2"),
    ("ジョブズは|自分の会社を|*追い出された。*", 2.0, "man walking alone city night", "008_c"),
    ("彼らは|否定されても|*やめなかった。*", 2.0, "man climbing mountain sunrise", "008_c2"),
    ("笑われているなら、|それは|*挑戦している証拠だ。*", 2.6, "running sunrise", "008_d"),
]

FONT_CANDIDATES = [
    "C:/Windows/Fonts/YuGothB.ttc", "C:/Windows/Fonts/meiryob.ttc", "C:/Windows/Fonts/msgothic.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Black.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
]
WHITE = (255, 255, 255, 255)
ACCENT = (255, 214, 64, 255)   # 色つきのかたまり（黄色）


def font(size):
    for p in FONT_CANDIDATES:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    sys.exit("太字の日本語フォントが見つかりません")


def ffmpeg_exe():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        return "ffmpeg"


# ---------------------------------------------------------------- 字幕
def sprite(text, fnt, color):
    """ふち取りつきの文字を透明画像（BGRA）にする。"""
    pad = 14
    d = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    l, t, r, b = d.textbbox((0, 0), text, font=fnt, stroke_width=9)
    im = Image.new("RGBA", (r - l + pad * 2, b - t + pad * 2), (0, 0, 0, 0))
    ImageDraw.Draw(im).text((pad - l, pad - t), text, font=fnt, fill=color,
                            stroke_width=9, stroke_fill=(0, 0, 0, 255))
    a = np.array(im)
    return cv2.cvtColor(a, cv2.COLOR_RGBA2BGRA)


def layout(caption):
    """かたまりを行に並べ、それぞれの画像と置き場所を決める。"""
    fnt = font(92)
    chunks = []
    for part in caption.split("|"):
        hl = part.startswith("*") and part.endswith("*")
        chunks.append(sprite(part.strip("*"), fnt, ACCENT if hl else WHITE))
    max_w = W - 120
    lines, cur, cur_w = [], [], 0
    for s in chunks:
        w = s.shape[1]
        if cur and cur_w + w > max_w:
            lines.append(cur)
            cur, cur_w = [], 0
        cur.append(s)
        cur_w += w
    lines.append(cur)
    line_h = max(s.shape[0] for s in chunks) - 6
    top = int(H * 0.56) - line_h * len(lines) // 2
    placed = []
    for i, line in enumerate(lines):
        x = (W - sum(s.shape[1] for s in line)) // 2
        for s in line:
            placed.append((s, x + s.shape[1] // 2, top + i * line_h + s.shape[0] // 2))
            x += s.shape[1]
    return placed


def paste(frame, spr, cx, cy, scale, alpha):
    if alpha <= 0:
        return
    if abs(scale - 1) > 0.01:
        spr = cv2.resize(spr, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
    h, w = spr.shape[:2]
    x0, y0 = int(cx - w / 2), int(cy - h / 2)
    x1, y1 = max(x0, 0), max(y0, 0)
    x2, y2 = min(x0 + w, W), min(y0 + h, H)
    if x2 <= x1 or y2 <= y1:
        return
    s = spr[y1 - y0:y2 - y0, x1 - x0:x2 - x0]
    a = (s[:, :, 3:4].astype(np.float32) / 255.0) * alpha
    roi = frame[y1:y2, x1:x2].astype(np.float32)
    frame[y1:y2, x1:x2] = (s[:, :, :3] * a + roi * (1 - a)).astype(np.uint8)


def draw_caption(frame, placed, t, dur):
    """かたまりを順番に、少し大きく出てから元の大きさに戻す（ポンと飛び出す）。"""
    n = len(placed)
    step = min(0.45, (dur * 0.6) / max(n, 1))
    for i, (spr, cx, cy) in enumerate(placed):
        k = (t - i * step) / 0.16
        if k < 0:
            continue
        k = min(k, 1.0)
        scale = 1.0 + 0.28 * (1 - k) ** 2
        paste(frame, spr, cx, cy, scale, k)


_brand = None


def draw_brand(frame):
    global _brand
    if _brand is None:
        _brand = sprite(BRAND, font(34), (235, 235, 235, 255))
    paste(frame, _brand, W // 2, H - 420, 1.0, 0.85)


# ---------------------------------------------------------------- 画面の仕上げ
_vig = None


def grade(frame, darken=0.62):
    """暗くして周りを落とし、文字を読みやすくする。"""
    global _vig
    if _vig is None:
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        r = np.sqrt(((xx - W / 2) / (W / 2)) ** 2 + ((yy - H * 0.55) / (H / 2)) ** 2)
        _vig = np.clip(1.05 - 0.55 * r ** 2, 0.25, 1.0)[:, :, None] * darken
    return (frame.astype(np.float32) * _vig).astype(np.uint8)


def cover_resize(img, w=W, h=H):
    s = max(w / img.shape[1], h / img.shape[0])
    img = cv2.resize(img, (math.ceil(img.shape[1] * s), math.ceil(img.shape[0] * s)), interpolation=cv2.INTER_AREA)
    y, x = (img.shape[0] - h) // 2, (img.shape[1] - w) // 2
    return img[y:y + h, x:x + w]


# ---------------------------------------------------------------- 書き出し
class Writer:
    def __init__(self, path):
        self.path = path
        self.tmp = path.with_suffix(".noaudio.mp4")
        self.p = subprocess.Popen(
            [ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
             "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
             "-profile:v", "high", "-level", "4.1", str(self.tmp)], stdin=subprocess.PIPE)

    def write(self, frame):
        self.p.stdin.write(frame.tobytes())

    def close(self, total):
        self.p.stdin.close()
        self.p.wait()
        bgm = sorted((ROOT / "BGM").glob("*.mp3")) if (ROOT / "BGM").exists() else []
        cmd = [ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(self.tmp)]
        if bgm:
            cmd += ["-i", str(bgm[0]), "-filter_complex",
                    f"[1:a]volume=0.5,afade=t=in:d=0.5,afade=t=out:st={total - 1.5:.2f}:d=1.5[a]",
                    "-map", "0:v", "-map", "[a]", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
        else:
            cmd += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-map", "0:v", "-map", "1:a",
                    "-c:a", "aac"]
        cmd += ["-c:v", "copy", "-t", f"{total:.2f}", "-movflags", "+faststart", str(self.path)]
        subprocess.run(cmd, check=True)
        self.tmp.unlink(missing_ok=True)
        print("作成:", self.path)


# ---------------------------------------------------------------- A: 実写素材
def pexels_clip(query, key, idx):
    """縦長の動画を1本探して、1080x1920・30fpsにそろえた短いファイルにする。"""
    norm = CACHE / f"A_{idx:02d}.mp4"
    if norm.exists():
        return norm
    CACHE.mkdir(parents=True, exist_ok=True)
    url = "https://api.pexels.com/videos/search?" + urllib.parse.urlencode(
        {"query": query, "orientation": "portrait", "per_page": 10})
    req = urllib.request.Request(url, headers={"Authorization": key, "User-Agent": "mindset-sample"})
    vids = json.load(urllib.request.urlopen(req, timeout=30))["videos"]
    best = None
    for v in vids:
        if v.get("duration", 0) < 4:
            continue
        for f in v["video_files"]:
            if f.get("width") and f["height"] > f["width"] and f["height"] >= 1280 and f.get("file_type") == "video/mp4":
                score = abs(f["height"] - 1920)
                if best is None or score < best[0]:
                    best = (score, f["link"], v["url"])
        if best:
            break
    if not best:
        sys.exit(f"縦長の動画が見つかりません: {query}")
    raw = CACHE / f"A_{idx:02d}_raw.mp4"
    urllib.request.urlretrieve(best[1], raw)
    subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-ss", "1", "-i", str(raw), "-t", "4",
                    "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS}",
                    "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", str(norm)], check=True)
    raw.unlink(missing_ok=True)
    (CACHE / "credits.txt").open("a", encoding="utf-8").write(f"{idx:02d} {query}: {best[2]}\n")
    return norm


def make_A():
    keyf = ROOT / "secrets" / "pexels_key.txt"
    if not keyf.exists():
        sys.exit("secrets/pexels_key.txt がありません。Pexels の API キーを1行で保存してください。")
    key = keyf.read_text(encoding="utf-8").strip()
    OUT.mkdir(parents=True, exist_ok=True)
    w = Writer(OUT / "sample_A_stock.mp4")
    total = 0.0
    for i, (cap, dur, query, _) in enumerate(SCRIPT):
        clip = cv2.VideoCapture(str(pexels_clip(query, key, i)))
        placed = layout(cap)
        last = None
        for f in range(round(dur * FPS)):
            ok, frame = clip.read()
            frame = frame if ok else last
            last = frame
            frame = grade(frame)
            draw_caption(frame, placed, f / FPS, dur)
            draw_brand(frame)
            w.write(frame)
        total += dur
    w.close(total)


# ---------------------------------------------------------------- B: イラストを動かす
def particles(n, seed):
    rnd = random.Random(seed)
    return [(rnd.uniform(0, W), rnd.uniform(0, H), rnd.uniform(1.2, 3.6), rnd.uniform(-12, 12),
             rnd.uniform(-38, -12), rnd.uniform(0, 6.28)) for _ in range(n)]


def make_B():
    bgdir = ROOT / "backgrounds"
    OUT.mkdir(parents=True, exist_ok=True)
    w = Writer(OUT / "sample_B_illust.mp4")
    dust = particles(70, 7)
    total = 0.0
    for i, (cap, dur, _, img) in enumerate(SCRIPT):
        p = bgdir / f"{img}.png"
        if not p.exists():
            sys.exit(f"背景がありません: {p}")
        src = cv2.imread(str(p))
        big = cover_resize(src, int(W * 1.2), int(H * 1.2))   # 少し大きくしてから、ゆっくり寄る
        placed = layout(cap)
        n = round(dur * FPS)
        pan = 1 if i % 2 == 0 else -1
        for f in range(n):
            u = f / max(n - 1, 1)
            e = u * u * (3 - 2 * u)                           # なめらかに動き始めて、なめらかに止まる
            s = 1 / 1.2 * (1.0 + 0.07 * e)
            dx = pan * 30 * (e - 0.5)
            M = np.float32([[s, 0, W / 2 - s * big.shape[1] / 2 + dx],
                            [0, s, H / 2 - s * big.shape[0] / 2]])
            frame = cv2.warpAffine(big, M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
            frame = grade(frame, 0.7)
            # 光の粒：小さな点がゆっくり上へ漂う
            glow = np.zeros_like(frame)
            tt = total + f / FPS
            for (x, y, r, vx, vy, ph) in dust:
                px = (x + vx * tt + 8 * math.sin(tt * 0.8 + ph)) % W
                py = (y + vy * tt) % H
                a = 0.5 + 0.5 * math.sin(tt * 2 + ph)
                c = int(150 + 100 * a)
                cv2.circle(glow, (int(px * 4), int(py * 4)), int(r * 4), (c * 0.55, c * 0.8, c), -1,
                           cv2.LINE_AA, shift=2)
            small = cv2.resize(glow, (W // 4, H // 4), interpolation=cv2.INTER_AREA)
            small = cv2.GaussianBlur(small, (0, 0), 2.5)
            frame = cv2.add(frame, cv2.add(glow, cv2.resize(small, (W, H))))
            draw_caption(frame, placed, f / FPS, dur)
            draw_brand(frame)
            w.write(frame)
        total += dur
    w.close(total)


if __name__ == "__main__":
    which = sys.argv[1:] or ["A", "B"]
    if "B" in which:
        make_B()
    if "A" in which:
        make_A()
