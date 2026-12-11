"""v4 の台本（v4/scripts/ep_XX.json）からリールを作る。

使い方（C:\\sns-auto で）:
  python v4/make_reel_v4.py 1          … 第1話を声ありで作る
  python v4/make_reel_v4.py 1 --dry    … 声なしの試し（料金はかからない）

場面の絵: v4/scenes/ep_01/s01.png, s02.png …（場面の順番。law の場面は絵がいらない）
  絵がない場面は、仮の背景に「visual」の文を出す（試しのため）。
出力: v4/out/ep_01.mp4 と ep_01_script.txt

声と読み方の辞書は、今の make_reel.py と同じもの（secrets/openai_key.txt, readings.json）を使う。
BGMは入れない（USE_BGM を True にすると BGM/ の最初の mp3 を小さく流す）。
"""
import json
import math
import subprocess
import sys
import wave
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

W, H, FPS = 1080, 1920, 30
SR = 24000
GAP = 0.25          # 場面と場面のあいだの間（秒）
LAW_MIN = 1.4       # 黒背景の場面の最短の長さ（秒）
END_HOLD = 1.2      # 最後の場面の余韻（秒）
TEMPO = 1.1         # 声の速さ（今のリールと同じ）
USE_BGM = False     # BGMは入れない（声だけ）。入れるときは True にする（BGM/ の最初の mp3 を使う）
BRAND = "@mind.set.jp"
BOTTOM = 1480       # 字幕の下端（これより下はインスタの表示やアカウント名に使う）
WHITE = (255, 255, 255, 255)
ACCENT = (255, 214, 64, 255)

FONT_CANDIDATES = [
    "C:/Windows/Fonts/YuGothB.ttc", "C:/Windows/Fonts/meiryob.ttc", "C:/Windows/Fonts/msgothic.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Black.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
]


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
def sprite(text, fnt, color, stroke=10):
    pad = stroke + 6
    l, t, r, b = ImageDraw.Draw(Image.new("RGBA", (1, 1))).textbbox((0, 0), text, font=fnt, stroke_width=stroke)
    im = Image.new("RGBA", (r - l + pad * 2, b - t + pad * 2), (0, 0, 0, 0))
    ImageDraw.Draw(im).text((pad - l, pad - t), text, font=fnt, fill=color, stroke_width=stroke,
                            stroke_fill=(20, 20, 20, 255))
    return cv2.cvtColor(np.array(im), cv2.COLOR_RGBA2BGRA)


def layout(sub, size, center_y, max_w=W - 120):
    """「|」で区切ったかたまりを行に並べる。*…* は黄色。"""
    fnt = font(size)
    parts = []
    for raw in sub.split("|"):
        hl = raw.startswith("*") and raw.endswith("*")
        text = raw.strip("*")
        spr = sprite(text, fnt, ACCENT if hl else WHITE)
        if spr.shape[1] > max_w:                      # 1つのかたまりが横に収まらないときは字を小さくする
            spr = sprite(text, font(int(size * max_w / spr.shape[1])), ACCENT if hl else WHITE)
        parts.append((spr, len(text)))
    lines, cur, cur_w = [], [], 0
    for spr, n in parts:
        if cur and cur_w + spr.shape[1] > max_w:
            lines.append(cur)
            cur, cur_w = [], 0
        cur.append((spr, n))
        cur_w += spr.shape[1]
    lines.append(cur)
    line_h = max(s.shape[0] for s, _ in parts) - 8
    top = center_y - line_h * len(lines) // 2
    top = min(top, BOTTOM - line_h * len(lines))      # 下の操作ボタンやアカウント名と重ねない
    placed = []
    for i, line in enumerate(lines):
        x = (W - sum(s.shape[1] for s, _ in line)) // 2
        for s, n in line:
            placed.append((s, x + s.shape[1] // 2, top + i * line_h + s.shape[0] // 2, n))
            x += s.shape[1]
    return placed


def paste(frame, spr, cx, cy, scale=1.0, alpha=1.0):
    if alpha <= 0:
        return
    if abs(scale - 1) > 0.01:
        spr = cv2.resize(spr, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
    h, w = spr.shape[:2]
    x0, y0 = int(cx - w / 2), int(cy - h / 2)
    x1, y1, x2, y2 = max(x0, 0), max(y0, 0), min(x0 + w, W), min(y0 + h, H)
    if x2 <= x1 or y2 <= y1:
        return
    s = spr[y1 - y0:y2 - y0, x1 - x0:x2 - x0]
    a = (s[:, :, 3:4].astype(np.float32) / 255.0) * alpha
    roi = frame[y1:y2, x1:x2].astype(np.float32)
    frame[y1:y2, x1:x2] = (s[:, :, :3] * a + roi * (1 - a)).astype(np.uint8)


def draw_caption(frame, placed, t, speak):
    """ナレーションの進み具合に合わせて、かたまりを順にポンと出す。"""
    total = sum(n for *_, n in placed) or 1
    start = 0.0
    for spr, cx, cy, n in placed:
        k = (t - start) / 0.14
        start += speak * 0.85 * n / total
        if k < 0:
            continue
        k = min(k, 1.0)
        paste(frame, spr, cx, cy, 1.0 + 0.25 * (1 - k) ** 2, k)


# ---------------------------------------------------------------- 絵
def cover(img):
    s = max(W / img.shape[1], H / img.shape[0])
    img = cv2.resize(img, (math.ceil(img.shape[1] * s), math.ceil(img.shape[0] * s)), interpolation=cv2.INTER_AREA)
    y, x = (img.shape[0] - H) // 2, (img.shape[1] - W) // 2
    return img[y:y + H, x:x + W]


def placeholder(text):
    im = Image.new("RGB", (W, H), (236, 232, 224))
    d = ImageDraw.Draw(im)
    f = font(40)
    lines, line = [], ""
    for ch in text:
        if d.textlength(line + ch, font=f) > W - 200:
            lines.append(line)
            line = ""
        line += ch
    lines.append(line)
    for i, ln in enumerate(lines):
        d.text((100, 520 + i * 60), ln, font=f, fill=(120, 110, 100))
    return cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)


def scene_image(ep, idx, scene):
    if scene["type"] == "law":
        return np.zeros((H, W, 3), np.uint8)
    p = ROOT / "v4" / "scenes" / f"ep_{ep:02d}" / f"s{idx:02d}.png"
    if p.exists():
        return cover(cv2.imread(str(p)))
    return placeholder("（絵：" + scene["visual"] + "）")


_shade = None


def shade(frame):
    """字幕の下（画面の下半分）だけを少し暗くして、文字を読みやすくする。"""
    global _shade
    if _shade is None:
        y = np.linspace(0, 1, H, dtype=np.float32)[:, None, None]
        _shade = 1 - 0.55 * np.clip((y - 0.55) / 0.2, 0, 1) * np.clip((0.95 - y) / 0.1, 0, 1)
    return (frame.astype(np.float32) * _shade).astype(np.uint8)


# ---------------------------------------------------------------- 声
def readings(text):
    p = ROOT / "readings.json"
    if p.exists():
        r = json.loads(p.read_text(encoding="utf-8"))
        for w in sorted(r, key=len, reverse=True):
            text = text.replace(w, r[w])
    return text


def voice_clip(text, workdir, idx, dry, key):
    """1場面分の声を作り、速さを TEMPO にそろえて、numpy の配列（24kHz）で返す。"""
    if dry:
        return np.zeros(int(SR * max(1.0, len(text) / 7.5)), np.int16)
    import make_reel
    raw = workdir / f"v{idx:02d}_raw.wav"
    fast = workdir / f"v{idx:02d}.wav"
    pcm = make_reel.tts_pcm(readings(text), key, "male")
    make_reel.write_wav(raw, pcm)
    subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(raw), "-filter:a", f"atempo={TEMPO}",
                    "-ar", str(SR), "-ac", "1", str(fast)], check=True)
    with wave.open(str(fast)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16)


# ---------------------------------------------------------------- 本体
def main(ep, dry):
    spec = json.loads((ROOT / "v4" / "scripts" / f"ep_{ep:02d}.json").read_text(encoding="utf-8"))
    out_dir = ROOT / "v4" / "out"
    work = out_dir / f"_work_{ep:02d}"
    work.mkdir(parents=True, exist_ok=True)
    key = None
    if not dry:
        kf = ROOT / "secrets" / "openai_key.txt"
        if not kf.exists():
            sys.exit("secrets/openai_key.txt がありません")
        key = kf.read_text(encoding="utf-8").strip()

    scenes = spec["scenes"]
    (out_dir / f"ep_{ep:02d}_script.txt").write_text("\n".join(s["say"] for s in scenes), encoding="utf-8")

    # 声を作って、場面ごとの長さを決める
    clips, durs = [], []
    for i, s in enumerate(scenes, 1):
        c = voice_clip(s["say"], work, i, dry, key)
        speak = len(c) / SR
        d = speak + GAP
        if s["type"] == "law":
            d = max(d, LAW_MIN)
        if i == len(scenes):
            d += END_HOLD
        clips.append((c, speak))
        durs.append(d)
    total = sum(durs)

    # ナレーションを1本の音にする
    track = np.zeros(int(SR * total) + SR, np.int16)
    t0 = 0.0
    for (c, _), d in zip(clips, durs):
        a = int(t0 * SR)
        track[a:a + len(c)] = c
        t0 += d
    voice_wav = work / "voice.wav"
    with wave.open(str(voice_wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(track.tobytes())

    # 映像
    silent = work / "video.mp4"
    p = subprocess.Popen([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
                          "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast",
                          "-crf", "20", "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.1", str(silent)],
                         stdin=subprocess.PIPE)
    brand = sprite(BRAND, font(32), (240, 240, 240, 255), stroke=6)
    for i, (s, (_, speak), d) in enumerate(zip(scenes, clips, durs), 1):
        base = scene_image(ep, i, s)
        big = cv2.resize(base, (int(W * 1.06), int(H * 1.06)), interpolation=cv2.INTER_LINEAR)
        if s["type"] == "law":
            placed = layout(s["sub"], 130, H // 2)
        elif s["type"] == "title":
            placed = layout(s["sub"], 96, int(H * 0.70))
        else:
            placed = layout(s["sub"], 80, int(H * 0.70))
        n = round(d * FPS)
        for f in range(n):
            if s["type"] == "law":
                frame = base.copy()
            else:
                u = f / max(n - 1, 1)
                e = u * u * (3 - 2 * u)
                sc = (1.0 + 0.04 * e) / 1.06            # ゆっくり寄る（なめらかに動かしてガタつかせない）
                M = np.float32([[sc, 0, W / 2 - sc * big.shape[1] / 2],
                                [0, sc, H / 2 - sc * big.shape[0] / 2]])
                frame = shade(cv2.warpAffine(big, M, (W, H), flags=cv2.INTER_LINEAR,
                                             borderMode=cv2.BORDER_REPLICATE))
            draw_caption(frame, placed, f / FPS, speak)
            paste(frame, brand, W // 2, BOTTOM + 50, 1.0, 0.85)
            p.stdin.write(frame.tobytes())
    p.stdin.close()
    p.wait()

    # 声とBGMを重ねて仕上げる
    out = out_dir / f"ep_{ep:02d}.mp4"
    bgm = sorted((ROOT / "BGM").glob("*.mp3")) if USE_BGM and (ROOT / "BGM").exists() else []
    cmd = [ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(silent), "-i", str(voice_wav)]
    if bgm:
        cmd += ["-stream_loop", "-1", "-i", str(bgm[0]), "-filter_complex",
                f"[1:a]aresample=48000,pan=stereo|c0=c0|c1=c0[v];"
                f"[2:a]aresample=48000,volume=0.26,afade=t=in:d=1,afade=t=out:st={total - 2:.2f}:d=2[b];"
                f"[v][b]amix=inputs=2:duration=first:normalize=0[a]", "-map", "0:v", "-map", "[a]"]
    else:
        cmd += ["-map", "0:v", "-map", "1:a"]
    cmd += ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-t", f"{total:.2f}", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True)
    print(f"作成: {out}（{total:.1f}秒）{'※声なしの試し' if dry else ''}")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--dry"]
    if not args:
        sys.exit("使い方: python v4/make_reel_v4.py 1 [--dry]")
    main(int(args[0]), "--dry" in sys.argv)
