# -*- coding: utf-8 -*-
"""AI 드라마 쇼츠 합치기: SCENES_JSON([{url, sub}]) 장면을 받아 큰 자막·상단 제목·끝 안내 카드를 넣고 out/drama.mp4 로 만든다."""
import json
import os
import subprocess
import urllib.request

FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
W, H = 1080, 1920
scenes = json.loads(os.environ["SCENES_JSON"])
top = os.environ.get("TOP_TITLE", "")
end1 = os.environ.get("END_LINE1", "이 이야기의 진짜 결말은")
end2 = os.environ.get("END_LINE2", "채널 긴 영상에서")
os.makedirs("out", exist_ok=True)


def esc(t):
    return t.replace("\\", "\\\\").replace(":", "\\:").replace("'", "’").replace("%", "\\%")


def run(cmd):
    print(" ".join(cmd)[:300])
    subprocess.run(cmd, check=True)


def has_audio(p):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", p],
                       capture_output=True, text=True)
    return bool(r.stdout.strip())


parts = []
for i, s in enumerate(scenes, 1):
    raw = f"out/raw{i}.mp4"
    req = urllib.request.Request(s["url"], headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=120) as r, open(raw, "wb") as f:
        f.write(r.read())
    vf = (f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps=30,"
          f"drawtext=fontfile={FONT}:text='{esc(s['sub'])}':fontsize=74:fontcolor=white:borderw=6:bordercolor=black:"
          f"x=(w-text_w)/2:y=h*0.70")
    if top:
        vf += (f",drawbox=x=0:y=150:w=iw:h=150:color=black@0.55:t=fill,"
               f"drawtext=fontfile={FONT}:text='{esc(top)}':fontsize=70:fontcolor=yellow:x=(w-text_w)/2:y=190")
    out = f"out/p{i}.mp4"
    if has_audio(raw):
        cmd = ["ffmpeg", "-y", "-i", raw, "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
               "-c:a", "aac", "-ar", "44100", "-ac", "2", out]
    else:
        cmd = ["ffmpeg", "-y", "-i", raw, "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-vf", vf, "-shortest",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", out]
    run(cmd)
    parts.append(out)

end = "out/end.mp4"
vf = (f"drawtext=fontfile={FONT}:text='{esc(end1)}':fontsize=80:fontcolor=white:x=(w-text_w)/2:y=h*0.40,"
      f"drawtext=fontfile={FONT}:text='{esc(end2)}':fontsize=96:fontcolor=yellow:x=(w-text_w)/2:y=h*0.48,"
      f"drawtext=fontfile={FONT}:text='▲ 위 링크를 눌러 보세요':fontsize=64:fontcolor=white:x=(w-text_w)/2:y=h*0.58")
run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c=black:s={W}x{H}:d=3:r=30", "-f", "lavfi", "-i",
     "anullsrc=r=44100:cl=stereo", "-t", "3", "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", end])
parts.append(end)

with open("out/list.txt", "w") as f:
    f.writelines(f"file '{os.path.basename(p)}'\n" for p in parts)
run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "out/list.txt", "-c:v", "libx264", "-preset", "veryfast",
     "-crf", "20", "-c:a", "aac", "-movflags", "+faststart", "out/drama.mp4"])
print("[완료] out/drama.mp4")
tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
if tok and chat:
    import requests
    with open("out/drama.mp4", "rb") as f:
        r = requests.post(f"https://api.telegram.org/bot{tok}/sendVideo", timeout=300,
                          data={"chat_id": chat, "caption": "🎬 AI 드라마 쇼츠 미리보기 — " + (top or ""), "supports_streaming": "true"},
                          files={"video": ("drama.mp4", f, "video/mp4")})
    print("[텔레그램]", r.status_code)
