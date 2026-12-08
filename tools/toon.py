# -*- coding: utf-8 -*-
"""썰 만화(컷툰) 쇼츠 만들기 — 크레딧 없이 무료.
data/toon/epXX.json 의 컷마다: AI 웹툰 그림(Cloudflare 무료) + 인물별 목소리(구글 Chirp 무료 한도, 없으면 edge-tts)
+ 이름표·말풍선 자막 → 세로 영상(out/toon.mp4). 업로드는 하지 않고 텔레그램으로 미리보기만 보낸다.
TOON_EP=data/toon/ep01.json"""
import base64
import json
import os
import subprocess
import sys
import textwrap

import requests
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "shorts"))
import make_short as ms  # noqa: E402

W, H = 1080, 1920
EP = json.load(open(os.path.join(ROOT, os.environ.get("TOON_EP", "data/toon/ep01.json")), encoding="utf-8"))
GKEY = os.environ.get("GOOGLE_TTS_API_KEY", "").strip()
EDGE = {"narrator": ("ko-KR-InJoonNeural", "-2Hz"), "default_f": ("ko-KR-SunHiNeural", "+2Hz"),
        "default_m": ("ko-KR-HyunsuMultilingualNeural", "+0Hz")}
OUT = os.path.join(ROOT, "out")
os.makedirs(OUT, exist_ok=True)


def run(cmd):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def voice(text, who, path):
    c = EP["cast"].get(who, {})
    if GKEY:
        body = {"input": {"text": text}, "voice": {"languageCode": "ko-KR", "name": f"ko-KR-Chirp3-HD-{c.get('voice', 'Orus')}"},
                "audioConfig": {"audioEncoding": "MP3", "speakingRate": c.get("rate", 1.1)}}
        try:
            r = requests.post("https://texttospeech.googleapis.com/v1/text:synthesize", params={"key": GKEY}, json=body, timeout=60)
            if r.ok:
                with open(path, "wb") as f:
                    f.write(base64.b64decode(r.json()["audioContent"]))
                return
            print("[음성] 구글 실패", r.status_code, r.text[:150])
        except Exception as e:  # noqa: BLE001
            print("[음성] 구글 오류", e)
    import asyncio
    import edge_tts
    female = c.get("voice") in ("Kore", "Aoede", "Leda", "Zephyr", "Sulafat", "Gacrux", "Vindemiatrix")
    v, pitch = EDGE["narrator"] if who == "narrator" else EDGE["default_f" if female else "default_m"]
    asyncio.run(edge_tts.Communicate(text, v, pitch=pitch).save(path))


def picture(p, i, path):
    look = "; ".join(f"{k} is {c['look']}" for k, c in EP["cast"].items() if c.get("look") and k in (p["img"] + " " + p["who"]))
    prompt = f"{EP['style']}. Characters (keep exact same clothes): {look}. Scene: {p['img']}"
    if not ms.cloudflare_image(prompt, path, 1000 + i):
        ms.gradient_bg(path, i)


def frame(p, img_path, dst):
    c = EP["cast"].get(p["who"], {})
    canvas = Image.new("RGB", (W, H), (250, 247, 240))
    d = ImageDraw.Draw(canvas)
    # 상단 제목
    d.rectangle([0, 0, W, 230], fill=(25, 25, 30))
    d.text((W // 2, 70), EP["series"], font=ms.font(44), fill=(255, 210, 0), anchor="mm")
    t = EP["title"]
    d.text((W // 2, 160), t, font=ms.font(56 if len(t) <= 16 else 46), fill="white", anchor="mm")
    # 그림 컷(테두리)
    img = Image.open(img_path).convert("RGB")
    s = max(1000 / img.width, 1000 / img.height)
    img = img.resize((int(img.width * s) + 1, int(img.height * s) + 1))
    l, tp = (img.width - 1000) // 2, (img.height - 1000) // 2
    img = img.crop((l, tp, l + 1000, tp + 1000))
    canvas.paste(img, (40, 280))
    d.rectangle([36, 276, 1044, 1284], outline=(20, 20, 20), width=8)
    # 말풍선 / 해설 상자
    lines = textwrap.wrap(p["line"], 15)
    y0 = 1340
    if p["who"] == "narrator":
        d.rounded_rectangle([50, y0, W - 50, y0 + 70 + 92 * len(lines)], 20, fill=(255, 236, 150), outline=(20, 20, 20), width=5)
    elif c.get("box") == "screen":
        d.rounded_rectangle([50, y0, W - 50, y0 + 150 + 92 * len(lines)], 24, fill=(30, 60, 120), outline=(20, 20, 20), width=5)
        d.text((W // 2, y0 + 50), "[ " + c.get("name", "") + " ]", font=ms.font(42), fill=(140, 200, 255), anchor="mm")
        for k, ln in enumerate(lines):
            d.text((W // 2, y0 + 140 + 92 * k), ln, font=ms.font(66), fill="white", anchor="mm")
        canvas.save(dst, quality=93)
        return
    else:
        d.rounded_rectangle([50, y0 + 40, W - 50, y0 + 110 + 92 * len(lines)], 50, fill="white", outline=(20, 20, 20), width=6)
        d.polygon([(200, y0 + 44), (240, y0 - 10), (280, y0 + 44)], fill="white", outline=(20, 20, 20))
        d.line([(200, y0 + 44), (240, y0 - 10), (280, y0 + 44)], fill=(20, 20, 20), width=6)
        d.rounded_rectangle([70, y0 + 10, 70 + 50 * len(c.get("name", "")) + 50, y0 + 80], 16, fill=(230, 60, 60))
        d.text((95, y0 + 45), c.get("name", ""), font=ms.font(42), fill="white", anchor="lm")
        y0 += 70
    for k, ln in enumerate(lines):
        d.text((W // 2, y0 + 70 + 92 * k), ln, font=ms.font(68), fill=(20, 20, 20), anchor="mm")
    canvas.save(dst, quality=93)


parts = []
for i, p in enumerate(EP["panels"]):
    raw, fr, au, mp = (os.path.join(OUT, f"{n}{i}.{e}") for n, e in (("raw", "png"), ("f", "jpg"), ("a", "mp3"), ("p", "mp4")))
    picture(p, i, raw)
    frame(p, raw, fr)
    voice(p["line"], p["who"], au)
    if p.get("sfx") == "ding":  # 띵동 효과음을 앞에 붙임
        ding = os.path.join(OUT, f"ding{i}.mp3")
        run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=f=1318:d=0.18", "-f", "lavfi", "-i", "sine=f=988:d=0.35",
             "-filter_complex", "[0][1]concat=n=2:v=0:a=1,volume=0.5,apad=pad_dur=0.25", "-ar", "24000", "-ac", "1", ding])
        both = os.path.join(OUT, f"b{i}.mp3")
        run(["ffmpeg", "-y", "-i", ding, "-i", au, "-filter_complex", "[0]aresample=24000,aformat=channel_layouts=mono[x];[1]aresample=24000,aformat=channel_layouts=mono[y];[x][y]concat=n=2:v=0:a=1", "-ar", "24000", both])
        au = both
    dur = ms.duration(au) + 0.35 + float(p.get("pause", 0))
    run(["ffmpeg", "-y", "-loop", "1", "-i", fr, "-i", au, "-filter_complex",
         f"[0:v]scale={W}:{H},zoompan=z='{"min(zoom+0.004,1.12)" if p.get("punch") else "min(zoom+0.0006,1.04)"}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={int(dur * 30)}:s={W}x{H}:fps=30[v];[1:a]apad[a]",
         "-map", "[v]", "-map", "[a]", "-t", f"{dur:.2f}", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-ar", "44100", "-ac", "2", mp])
    parts.append(mp)
    print(f"[컷 {i + 1}] {p['who']} {dur:.1f}초")

with open(os.path.join(OUT, "list.txt"), "w") as f:
    f.writelines(f"file '{os.path.basename(x)}'\n" for x in parts)
final = os.path.join(OUT, "toon.mp4")
run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", os.path.join(OUT, "list.txt"), "-c", "copy", "-movflags", "+faststart", final])
secs = ms.duration(final)
print(f"[완료] {final} {secs:.1f}초 / 그림: {ms.IMG_LOG}")

tok = ms.bot_token()
chat = ms.chat_id() if tok else ""
if tok and chat:
    with open(final, "rb") as f:
        r = requests.post(f"https://api.telegram.org/bot{tok}/sendVideo", timeout=300,
                          data={"chat_id": chat, "supports_streaming": "true",
                                "caption": f"🎬 썰 만화 미리보기 ({secs:.0f}초) — {EP['series']}: {EP['title']}\n(업로드 안 함)"},
                          files={"video": ("toon.mp4", f, "video/mp4")})
    print("[텔레그램]", r.status_code, r.text[:200] if not r.ok else "")
