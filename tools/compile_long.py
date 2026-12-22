# -*- coding: utf-8 -*-
"""잘 된 쇼츠를 묶어 '사연 몰아보기' 롱폼(16:9)을 만들고 예약 업로드한다.

입력(env): IDS="id1,id2,..." (보여 줄 순서), TITLE, PUBLISH_KST="YYYY-MM-DD HH:MM" (비우면 내일 19:00)
각 쇼츠를 yt-dlp로 받아 → 가운데 세로 영상 + 흐린 배경 + 왼쪽에 'N화 제목' → 이어 붙임.
설명란에 실제 타임스탬프 목차를 넣어 유튜브 챕터가 생기게 한다.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

from PIL import Image, ImageDraw, ImageFilter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "shorts"))
import make_short as ms  # noqa: E402

WORK = os.path.join(ROOT, "_compile")
FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
KST = timezone(timedelta(hours=9))


def sh(cmd):
    print("$", " ".join(cmd)[:200])
    subprocess.run(cmd, check=True)


def dur(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         capture_output=True, text=True).stdout.strip()
    return float(out or 0)


def titles(ids):
    tok = ms.yt_access_token()
    r = ms.requests.get("https://www.googleapis.com/youtube/v3/videos", params={"part": "snippet", "id": ",".join(ids)},
                        headers={"Authorization": f"Bearer {tok}"}, timeout=30).json()
    m = {v["id"]: v["snippet"]["title"].replace("#shorts", "").replace("#Shorts", "").strip() for v in r.get("items", [])}
    return [m.get(i, "") for i in ids]


def label_png(n, title, path):
    img = Image.new("RGBA", (560, 1080), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    f1, f2 = ms.font(64), ms.font(46)
    d.text((40, 360), f"{n}화", font=f1, fill=(255, 226, 90), stroke_width=5, stroke_fill=(0, 0, 0))
    y = 450
    for line in ms.wrap_ko(title, 10)[:4]:
        d.text((40, y), line, font=f2, fill=(255, 255, 255), stroke_width=5, stroke_fill=(0, 0, 0))
        y += 66
    img.save(path)


def main():
    ids = [i.strip() for i in os.environ["IDS"].split(",") if i.strip()]
    title = os.environ.get("TITLE") or f"끝까지 들으면 소름 돋는 반전 사연 {len(ids)}편 몰아보기"
    os.makedirs(WORK, exist_ok=True)
    names = titles(ids)
    clips, chapters, t = [], [], 0.0
    for n, (vid, name) in enumerate(zip(ids, names), 1):
        raw = os.path.join(WORK, f"raw{n}.mp4")
        try:
            sh(["yt-dlp", "-q", "-f", "bv*[height<=1920]+ba/b", "--merge-output-format", "mp4", "-o", raw,
                f"https://www.youtube.com/shorts/{vid}"])
        except subprocess.CalledProcessError:
            print(f"[건너뜀] {vid} 다운로드 실패")
            continue
        lab = os.path.join(WORK, f"lab{n}.png")
        label_png(len(clips) + 1, name, lab)
        out = os.path.join(WORK, f"clip{n}.mp4")
        sh(["ffmpeg", "-y", "-loglevel", "error", "-i", raw, "-i", lab, "-filter_complex",
            "[0:v]scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,boxblur=24:4,eq=brightness=-0.18[bg];"
            "[0:v]scale=-2:1080[fg];[bg][fg]overlay=(W-w)/2:0[v1];[v1][1:v]overlay=0:0,format=yuv420p[v]",
            "-map", "[v]", "-map", "0:a?", "-r", "30", "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "160k", out])
        chapters.append((t, name))
        t += dur(out)
        clips.append(out)
    if len(clips) < 3:
        raise SystemExit(f"쓸 수 있는 쇼츠가 {len(clips)}편뿐 → 만들지 않음 (다운로드가 막혔을 수 있음)")
    lst = os.path.join(WORK, "list.txt")
    open(lst, "w").write("".join(f"file '{c}'\n" for c in clips))
    final = os.path.join(WORK, "compile.mp4")
    sh(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy",
        "-movflags", "+faststart", final])
    print(f"[완성] {len(clips)}편, {dur(final)/60:.1f}분")

    # 썸네일: 첫 사연 한 장면 + 큰 글씨
    thumb = os.path.join(WORK, "thumb.jpg")
    sh(["ffmpeg", "-y", "-loglevel", "error", "-ss", "6", "-i", clips[0], "-frames:v", "1", thumb])
    img = Image.open(thumb).convert("RGB").resize((1280, 720)).filter(ImageFilter.GaussianBlur(1))
    d = ImageDraw.Draw(img, "RGBA")
    d.rectangle([0, 0, 1280, 720], fill=(0, 0, 0, 100))
    d.rectangle([0, 560, 1280, 720], fill=(190, 20, 20, 235))
    f = ms.font(96)
    y = 150
    for line in ["반전 사연", f"{len(clips)}편 몰아보기"]:
        w = d.textlength(line, font=f)
        d.text(((1280 - w) / 2, y), line, font=f, fill=(255, 226, 90), stroke_width=8, stroke_fill=(0, 0, 0))
        y += 140
    f2 = ms.font(58)
    sub = "끝까지 들으면 소름 돋는 이야기"
    d.text(((1280 - d.textlength(sub, font=f2)) / 2, 600), sub, font=f2, fill=(255, 255, 255))
    img.save(thumb, quality=90)

    toc = "\n".join(f"{int(s)//60}:{int(s)%60:02d} {n}화. {nm}" for n, (s, nm) in enumerate(chapters, 1))
    desc = (f"많은 분들이 끝까지 보신 반전 사연 {len(clips)}편을 한 번에 모았습니다.\n"
            "편안하게 틀어 두고 들어 보세요. 여러분이라면 어떤 선택을 하셨을지 댓글로 들려주세요.\n\n"
            f"📖 목차\n{toc}\n\n구독과 좋아요는 큰 힘이 됩니다 🙏\n"
            "※ 이 영상은 사연을 바탕으로 각색했으며, 등장인물과 단체는 실제와 관계가 없습니다.")
    tags = ["사연", "반전사연", "시니어사연", "사연모음", "몰아보기", "오디오북", "인생사연", "가족사연"]
    pk = os.environ.get("PUBLISH_KST", "").strip()
    when = datetime.strptime(pk, "%Y-%m-%d %H:%M").replace(tzinfo=KST) if pk else \
        (datetime.now(KST) + timedelta(days=1)).replace(hour=19, minute=0, second=0, microsecond=0)
    publish_at = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    res = ms.yt_upload(final, title, desc, tags, shorts=False, publish_at=publish_at)
    vid = res[0] if isinstance(res, (list, tuple)) else res
    print(f"[유튜브] {vid} 예약 공개 {when:%m/%d %H:%M}")
    if vid:
        tok = ms.yt_access_token()
        with open(thumb, "rb") as fh:
            r = ms.requests.post(f"https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId={vid}",
                                 headers={"Authorization": f"Bearer {tok}", "Content-Type": "image/jpeg"},
                                 data=fh.read(), timeout=60)
        print(f"[썸네일] {r.status_code}")
        with open(os.path.join(ROOT, "data", "compilations.txt"), "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now(KST):%Y-%m-%d} | {vid} | {when:%Y-%m-%d %H:%M} | {','.join(ids)} | {title}\n")
        try:
            ms.tg("sendMessage", {"chat_id": ms.chat_id(), "text":
                  f"📚 사연 모음 롱폼 예약 완료\n{title}\n{len(clips)}편 · {dur(final)/60:.0f}분\n"
                  f"{when:%m/%d %H:%M} 공개 예정\nhttps://youtu.be/{vid}"})
        except Exception as e:  # noqa: BLE001
            print("[텔레그램] 실패", e)


if __name__ == "__main__":
    main()
