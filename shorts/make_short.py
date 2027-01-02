# -*- coding: utf-8 -*-
"""쇼츠 영상 자동 제작기 (무료 도구만 사용).

shorts/queue/*.json 대본을 읽어
  1) 장면마다 무료 AI 음성(edge-tts)으로 내레이션을 만들고
  2) 무료 AI 이미지(pollinations)로 배경을 만들고 (실패하면 그라데이션 배경)
  3) 큰 자막·상단 제목을 얹어 9:16 세로 영상(1080x1920)으로 합친 뒤
  4) 텔레그램으로 영상과 제목·설명·태그를 보낸다.
처리한 대본은 shorts/done/ 으로 옮긴다.

대본 형식(JSON):
{
  "title": "유튜브 제목",
  "hook": "영상 상단에 계속 떠 있을 짧은 문구(14자 이내 권장)",
  "voice": "ko-KR-SunHiNeural" (여성) 또는 "ko-KR-InJoonNeural" (남성),
  "scenes": [{"text": "내레이션 겸 자막 한두 문장", "image": "english image prompt"}],
  "description": "유튜브 설명란",
  "tags": ["#태그", ...],
  "pinned_comment": "고정 댓글(선택)"
}
"""
import asyncio
import glob
import json
import os
import random
import re
import shutil
import subprocess
import sys
import textwrap
import time
import urllib.parse

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tts_pro  # noqa: E402

# 채널 구분: SHORTS_CHANNEL=econ 이면 '구름 위 경제노트' 채널(shorts_econ/ 폴더), 아니면 시니어 사연 채널(shorts/)
CHANNEL = os.environ.get("SHORTS_CHANNEL", "senior").strip() or "senior"
ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    {"econ": "shorts_econ", "kids": "shorts_kids"}.get(CHANNEL, "shorts"))
QUEUE = os.path.join(ROOT, "queue")
DONE = os.path.join(ROOT, "done")
WORK = os.path.join(ROOT, "_work")
OUT = os.path.join(ROOT, "_out")
W, H, FPS = 1080, 1920, 30

FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Black.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]


def font(size):
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            # .ttc 안에서 KR 글꼴 인덱스를 찾는다
            for idx in range(10):
                try:
                    f = ImageFont.truetype(path, size, index=idx)
                    if "KR" in " ".join(f.getname()):
                        return f
                except Exception:  # noqa: BLE001
                    break
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"명령 실패: {' '.join(cmd[:6])}...\n{p.stderr[-1500:]}")
    return p.stdout


def duration(path):
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path])
    return float(out.strip())


# ---------------------------------------------------------------- 음성

async def _tts(text, voice, path):
    import edge_tts
    com = edge_tts.Communicate(text, voice, rate="+0%" if CHANNEL == "senior" else "+8%")  # 시니어 사연은 천천히
    await com.save(path)


def tts(text, voice, path):
    if CHANNEL == "senior" and tts_pro.active():  # 시니어 사연 채널은 고품질 음성(타입캐스트 키가 있을 때)
        return tts_pro.synth(text, tts_pro.narrator_role(voice), path)
    for attempt in range(3):
        try:
            asyncio.run(_tts(text, voice, path))
            if os.path.getsize(path) > 1000:
                return
        except Exception as e:  # noqa: BLE001
            print(f"[음성] 재시도 {attempt + 1}: {e}")
            time.sleep(3)
    raise RuntimeError("음성 생성 실패")


# ---------------------------------------------------------------- 이미지

STYLE = ("cinematic, warm soft light, emotional, photorealistic, Korean people, "
         "vertical composition, high detail, no text, no watermark")


def _save_if_image(content, path):
    if len(content) < 20000:
        return False
    with open(path, "wb") as f:
        f.write(content)
    try:
        Image.open(path).verify()
        with Image.open(path) as im:
            im.load()
        return True
    except Exception:  # noqa: BLE001
        return False


CREDITS = []
IMG_LOG = []
UA = {"User-Agent": "BaramShortsBot/1.0 (https://baram-salim.blogspot.com; shorts maker)"}
OK_LICENSE = ("public domain", "pd", "cc0", "cc by", "cc-by")


def commons_image(query, path, seed):
    """위키미디어 공용 무료 사진 (퍼블릭 도메인/CC0 우선, CC BY 계열은 출처를 설명란에 표기)."""
    words = [w for w in query.replace(",", " ").split() if len(w) > 2]
    started = time.time()
    for q in (" ".join(words[:3]), " ".join(words[:2]), words[0] if words else ""):
        if not q or time.time() - started > 30:
            continue
        try:
            r = requests.get("https://commons.wikimedia.org/w/api.php", headers=UA, timeout=15, params={
                "action": "query", "format": "json", "generator": "search",
                "gsrsearch": f"filetype:bitmap {q}", "gsrnamespace": 6, "gsrlimit": 20,
                "prop": "imageinfo", "iiprop": "url|size|extmetadata", "iiurlwidth": 1200})
            pages = list((r.json().get("query") or {}).get("pages", {}).values()) if r.ok else []
        except Exception as e:  # noqa: BLE001
            print(f"[이미지] Commons 오류: {e}")
            continue
        cands = []
        for pg in pages:
            ii = (pg.get("imageinfo") or [{}])[0]
            meta = ii.get("extmetadata") or {}
            lic = (meta.get("LicenseShortName", {}).get("value") or "").lower()
            if not any(k in lic for k in OK_LICENSE) or "nc" in lic or "nd" in lic:
                continue
            if (ii.get("width") or 0) < 800 or not ii.get("thumburl"):
                continue
            artist = re.sub(r"<[^>]+>", "", meta.get("Artist", {}).get("value") or "").strip()[:60]
            pd_first = 0 if ("public" in lic or "cc0" in lic or lic == "pd") else 1
            tall = -(ii.get("height") or 1) / max(1, ii.get("width") or 1)
            cands.append((pd_first, tall, ii["thumburl"], lic, artist, pg.get("title", "")))
        cands.sort()
        rnd = random.Random(seed)
        top = cands[:5]
        rnd.shuffle(top)
        for _, _, url, lic, artist, title in top[:3]:
            try:
                img = requests.get(url, headers=UA, timeout=15)
                if img.ok and _save_if_image(img.content, path):
                    print(f"[이미지] Commons: {q} ({lic})")
                    if "public" not in lic and "cc0" not in lic and lic != "pd":
                        CREDITS.append(f"{title.replace('File:', '')} / {artist or 'Wikimedia Commons'} / {lic.upper()}")
                    return True
            except Exception:  # noqa: BLE001
                continue
    return False


def openverse_image(query, path, seed):
    """Openverse 무료 사진(CC0·퍼블릭 도메인만 — 출처 표기 의무 없음)."""
    words = [w for w in query.replace(",", " ").split() if len(w) > 2][:6]
    started = time.time()
    for q in (" ".join(words[:4]), " ".join(words[:2])):
        if time.time() - started > 25:
            break
        if not q:
            continue
        try:
            r = requests.get("https://api.openverse.org/v1/images/",
                             params={"q": q, "license": "cc0,pdm", "page_size": 20, "mature": "false"},
                             headers={"User-Agent": "shorts-bot/1.0"}, timeout=6)
            results = r.json().get("results", []) if r.ok else []
        except Exception as e:  # noqa: BLE001
            print(f"[이미지] Openverse 오류: {e}")
            results = []
        # 세로로 긴 사진·큰 사진을 우선
        results.sort(key=lambda x: (-(x.get("height") or 0) / max(1, (x.get("width") or 1)),
                                    -(x.get("width") or 0)))
        rnd = random.Random(seed)
        pool = results[:6]
        rnd.shuffle(pool)
        for item in pool[:3]:
            if time.time() - started > 25:
                break
            url = item.get("url")
            if not url or (item.get("width") or 0) < 600:
                continue
            try:
                img = requests.get(url, timeout=12, headers={"User-Agent": "shorts-bot/1.0"})
                if img.ok and _save_if_image(img.content, path):
                    print(f"[이미지] Openverse: {q} ({item.get('license')})")
                    return True
            except Exception:  # noqa: BLE001
                continue
    return False


_POLLI_OK = [True]


def cloudflare_image(prompt, path, seed):
    """Cloudflare Workers AI (무료 하루 1만 뉴런 ≈ 사진 150장) — 장면에 딱 맞는 AI 사진."""
    acc = os.environ.get("CF_ACCOUNT_ID", "").strip()
    tok = os.environ.get("CF_API_TOKEN", "").strip()
    if not (acc and tok):
        IMG_LOG.append(f"CF키없음 acc={bool(acc)} tok={bool(tok)}")
        return False
    try:
        r = requests.post(
            f"https://api.cloudflare.com/client/v4/accounts/{acc}/ai/run/@cf/black-forest-labs/flux-1-schnell",
            headers={"Authorization": f"Bearer {tok}"},
            json={"prompt": prompt, "steps": 4},
            timeout=90)
        img = (r.json().get("result") or {}).get("image") if r.ok else None
        if img:
            import base64
            with open(path, "wb") as f:
                f.write(base64.b64decode(img))
            Image.open(path).verify()
            print("[이미지] Cloudflare AI")
            IMG_LOG.append("AI")
            return True
        print(f"[이미지] Cloudflare 응답 {r.status_code}: {r.text[:200]}")
        IMG_LOG.append(f"CF실패 {r.status_code}: {r.text[:300]}")
    except Exception as e:  # noqa: BLE001
        print(f"[이미지] Cloudflare 오류: {e}")
        IMG_LOG.append(f"CF오류: {e}")
    return False


# 경제노트 채널: AI 그림을 쓰지 않고(무료 한도는 시니어 사연 영상에 양보) 단조로운 바다 사진만 쓴다
ECON_SEA = ["calm ocean horizon", "blue sea water waves", "ocean sunrise horizon",
            "calm sea under blue sky", "turquoise sea water", "ocean sunset horizon",
            "sea horizon clouds", "gentle ocean waves"]


# 육아연구소 채널: AI 그림 없이 밝고 포근한 자연 사진(꽃밭·초원·하늘)
KIDS_BG = ["flower meadow in spring sunlight", "green meadow under blue sky", "soft white clouds blue sky",
           "field of daisies", "sunflower field summer", "pastel sunset sky clouds",
           "green forest path sunlight", "colorful tulip field"]


AI_PHOTO = [""]


def fetch_image(prompt, path, seed, commons_query=None):
    if AI_PHOTO[0] and commons_query == AI_PHOTO[0]:  # 대표 그림: AI 로 한 장(사람·글자 없이), 안 되면 무료 사진
        if cloudflare_image(prompt, path, seed):
            return True
        return openverse_image(commons_query, path, seed) or commons_image(commons_query, path, seed)
    if CHANNEL in ("econ", "kids"):
        q = commons_query or "calm ocean horizon"
        return openverse_image(q, path, seed) or commons_image(q, path, seed)
    # 0순위: Cloudflare AI (키가 있을 때)
    if cloudflare_image(prompt, path, seed):
        return True
    # 1순위: Pollinations AI 이미지 (한 번 막히면 이번 영상에선 다시 시도하지 않음)
    if not _POLLI_OK[0]:
        return commons_image(commons_query or prompt, path, seed) or openverse_image(commons_query or prompt, path, seed)
    url = ("https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt)
           + f"?width={W}&height={H}&nologo=true&seed={seed}")
    try:
        r = requests.get(url, timeout=45)
        if r.status_code == 200 and _save_if_image(r.content, path):
            print("[이미지] Pollinations AI")
            return True
        print(f"[이미지] Pollinations 응답 {r.status_code} → 무료 사진으로 대체")
        if r.status_code in (401, 402, 403, 429):
            _POLLI_OK[0] = False
    except Exception as e:  # noqa: BLE001
        print(f"[이미지] Pollinations 오류: {e}")
        _POLLI_OK[0] = False
    # 2순위: 위키미디어 공용 무료 사진, 3순위: Openverse
    q = commons_query or prompt
    return commons_image(q, path, seed) or openverse_image(q, path, seed)


def gradient_bg(path, seed):
    rnd = random.Random(seed)
    palettes = [((24, 32, 58), (88, 62, 92)), ((30, 44, 52), (120, 92, 60)),
                ((40, 28, 36), (140, 96, 80)), ((20, 40, 60), (70, 110, 130))]
    a, b = rnd.choice(palettes)
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3)))
    for _ in range(6):
        r = rnd.randint(120, 380)
        x, y = rnd.randint(0, W), rnd.randint(0, H)
        d.ellipse([x - r, y - r, x + r, y + r], fill=tuple(min(255, c + 25) for c in b))
    img.filter(ImageFilter.GaussianBlur(60)).save(path)


def prepare_image(src, dst):
    try:
        img = Image.open(src)
        img.load()  # 덜 받아진(잘린) 그림은 여기서 걸러진다
        img = img.convert("RGB")
    except Exception as e:  # noqa: BLE001
        print(f"[이미지] 깨진 그림이라 다시 만듦: {os.path.basename(src)} ({e})")
        gradient_bg(src, random.randint(1, 10_000_000))
        img = Image.open(src).convert("RGB")
    # 세로 9:16 으로 꽉 차게 자르기
    scale = max(W / img.width, H / img.height)
    img = img.resize((int(img.width * scale) + 1, int(img.height * scale) + 1), Image.LANCZOS)
    left, top = (img.width - W) // 2, (img.height - H) // 2
    img = img.crop((left, top, left + W, top + H))
    img.save(dst, quality=92)


# ---------------------------------------------------------------- 자막 그림

def wrap_ko(text, width):
    lines = []
    for para in text.split("\n"):
        lines += textwrap.wrap(para, width=width, break_long_words=True) or [""]
    return lines


AD_BADGE = [False]  # 쿠팡 링크가 붙는 영상이면 화면 내내 '유료광고 포함' 표시(쿠팡 파트너스 규정)


def ad_badge(d, x=36, y=34, size=40):
    f = font(size)
    t = "유료광고 포함"
    tw = d.textlength(t, font=f)
    d.rounded_rectangle([x, y, x + tw + 40, y + size + 26], radius=12, fill=(0, 0, 0, 200),
                        outline=(255, 255, 255, 230), width=3)
    d.text((x + 20, y + 10), t, font=f, fill=(255, 255, 255))


def overlay_png(hook, subtitle, path, outro=False):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # 위·아래만 살짝 어둡게(가운데 사진은 그대로 보이게)
    for y in range(0, 330):
        d.line([(0, y), (W, y)], fill=(0, 0, 0, int(120 * (1 - y / 330))))
    for y in range(H - 620, H):
        d.line([(0, y), (W, y)], fill=(0, 0, 0, int(130 * (y - (H - 620)) / 620)))
    # 상단 제목: 크게, 하지만 2줄까지만·글자 크기만큼의 띠로(사진을 가리지 않게)
    f_hook = font(104)
    lines = wrap_ko(hook, 10)[:2]
    band = {"econ": (28, 92, 210, 235), "kids": (240, 118, 40, 235)}.get(CHANNEL, (214, 28, 38, 235))
    y = 120
    for k, line in enumerate(lines):
        last = k == len(lines) - 1
        tw = d.textlength(line, font=f_hook)
        x = (W - tw) / 2
        d.rounded_rectangle([x - 30, y - 6, x + tw + 30, y + 128], radius=26,
                            fill=band if last else (0, 0, 0, 170))
        d.text((x, y), line, font=f_hook, fill=(255, 240, 0) if last else (255, 255, 255),
               stroke_width=7, stroke_fill=(0, 0, 0))
        y += 146
    # 하단 자막: 화면 아래쪽에 작게 붙여서 사진 가운데는 비워 둔다
    f_sub = font(64)
    lines = wrap_ko(subtitle, 14)[:3]
    total = len(lines) * 88
    top = H - 330 - total
    d.rounded_rectangle([60, top - 30, W - 60, top + total + 20], radius=28, fill=(0, 0, 0, 140))
    y = top
    for line in lines:
        tw = d.textlength(line, font=f_sub)
        d.text(((W - tw) / 2, y), line, font=f_sub, fill=(255, 255, 255),
               stroke_width=4, stroke_fill=(0, 0, 0))
        y += 88
    if AD_BADGE[0]:
        ad_badge(d)
    if outro:
        f_b = font(70)
        for k, (label, color) in enumerate([("👍 좋아요", (255, 255, 255)), ("🔔 구독", (255, 255, 255))]):
            label = label.split(" ", 1)[1]
            bx = W // 2 - 400 + k * 420
            by = H // 2 - 120
            d.rounded_rectangle([bx, by, bx + 380, by + 140], radius=70,
                                fill=(230, 30, 40, 235) if k == 1 else (40, 40, 40, 220))
            tw = d.textlength(label, font=f_b)
            d.text((bx + (380 - tw) / 2, by + 28), label, font=f_b, fill=color)
    img.save(path)


# ---------------------------------------------------------------- 영상

SCENERY = [
    "golden sunset over calm sea", "misty mountains at dawn", "autumn maple leaves path in a park",
    "quiet countryside rice field at golden hour", "starry night sky over hills", "soft clouds in blue sky",
    "cherry blossom trees by a river", "snowy pine forest in winter", "calm lake reflection at sunrise",
    "old stone wall alley with warm street lights at night", "rain drops on a window with blurred city lights",
    "wildflower meadow under evening sky", "lighthouse by the sea at dusk", "bamboo forest with sunlight",
]
MOOD_SCENERY = [
    (r"아버지|어머니|엄마|아빠|부모|아들|딸|자식|가족|며느리|손주|형제|남편|아내|고향",
     ["warm sunset over a quiet Korean countryside village", "old traditional Korean house with tiled roof at dusk",
      "persimmon tree in autumn countryside", "country road lined with autumn trees at golden hour",
      "old wooden porch with warm lamp light at evening", "rice field at sunset with mountains behind",
      "falling autumn leaves in an old village alley", "starry night sky over a quiet village"]),
    (r"돈|통장|연금|저축|월급|재산|상속|노후|은퇴|빚|보험|집값|아파트",
     ["calm lake reflection at sunrise", "golden wheat field under soft clouds", "quiet city skyline at dawn",
      "sunrise over the sea horizon", "peaceful garden path in spring", "mountain trail with morning mist"]),
    (r"건강|병원|약|무릎|허리|혈압|당뇨|치매|잠|운동|음식",
     ["fresh green forest with morning sunlight", "calm sea waves on a sandy beach", "green tea field on hills",
      "clear mountain stream in a forest", "flower garden in spring morning", "walking path by a river in spring"]),
    (r"겨울|눈|추위|연말|설날|크리스마스",
     ["snowy pine forest in winter", "snow covered traditional village at night", "frosty winter morning field"]),
    (r"봄|벚꽃|꽃",
     ["cherry blossom trees by a river", "spring flower field under blue sky"]),
]
PEOPLE_OK = ("photorealistic korean drama still, intense emotional facial expression, cinematic dramatic lighting, "
             "high contrast, close-up, fictional people, no text, no letters, no watermark, no blood, no weapon, vertical")
# 2027-01-02 대표님 "화면도 자극적으로": bg 에 인물이 있으면 감정 표정이 보이는 드라마 장면으로 그린다
PEOPLE_RE = re.compile(r"\b(man|woman|men|women|grand(mother|father|ma|pa)|elderly|old (man|woman|couple)|person|people|"
                       r"husband|wife|son|daughter|mother|father|face|hands?|couple|widow|family)\b", re.I)
NO_PEOPLE = "no people, no person, no hands, no faces, no text, no watermark, cinematic, soft warm light, high detail, vertical"


def pick_scenery(script, i, seed):
    title = script.get("title", "") + " " + script.get("hook", "")
    for pat, options in MOOD_SCENERY:
        if re.search(pat, title):
            return options[(seed + i) % len(options)]
    return SCENERY[(seed + i) % len(SCENERY)]


# 수익화(광고 적합성) 안전장치: 대본에 혹시 섞인 위험한 말을 순화한다
SAFE_WORDS = {"성관계": "관계", "잠자리": "만남", "섹스": "관계", "알몸": "모습", "자살": "극단적인 선택",
              "살해": "사건", "살인": "사건", "피투성이": "다친 채", "죽여": "가만두지 않아",
              "씨발": "", "개새끼": "", "미친년": "그 사람", "미친놈": "그 사람", "년아": "", "놈아": ""}


def safe_text(t):
    for k, v in SAFE_WORDS.items():
        if k in (t or ""):
            print(f"[안전] '{k}' 순화")
            t = t.replace(k, v)
    return re.sub(r"\s{2,}", " ", t or "").strip()


def clean_title(t):
    return re.sub(r"\s*#\S+", "", t or "").strip()


def make_scene(i, scene, voice, hook, base_seed, script=None):
    audio = os.path.join(WORK, f"a{i}.mp3")
    raw = os.path.join(WORK, f"raw{i}.jpg")
    bg = os.path.join(WORK, f"bg{i}.jpg")
    ov = os.path.join(WORK, f"ov{i}.png")
    clip = os.path.join(WORK, f"c{i:02d}.mp4")
    tts(scene["text"], voice, audio)
    scenery = scene.get("bg") or pick_scenery(script or {}, i, base_seed)
    if os.path.exists(raw):
        pass  # 미리 받아 둔 사진
    elif CHANNEL == "senior" and PEOPLE_RE.search(scenery):
        # 인물 장면은 AI 로만 그린다(무료 사진에서 실존 인물이 나오지 않게). 안 되면 인물 없는 풍경 사진
        if not cloudflare_image(f"{scenery}, {PEOPLE_OK}", raw, base_seed + i):
            alt = pick_scenery(script or {}, i, base_seed)
            if not fetch_image(f"{alt}, {NO_PEOPLE}", raw, base_seed + i, commons_query=alt):
                print(f"[이미지] 장면 {i}: 그라데이션 배경으로 대체")
                gradient_bg(raw, base_seed + i)
    elif not fetch_image(f"{scenery}, {NO_PEOPLE}", raw, base_seed + i, commons_query=scenery):
        print(f"[이미지] 장면 {i}: 그라데이션 배경으로 대체")
        gradient_bg(raw, base_seed + i)
    prepare_image(raw, bg)
    overlay_png(hook, scene["text"], ov, outro=scene.get("outro", False))
    dur = duration(audio) + 0.35
    frames = int(dur * FPS) + 1
    zoom_in = i % 2 == 0
    z = "min(1+0.0009*on,1.12)" if zoom_in else "max(1.12-0.0009*on,1.0)"
    vf = (f"[0:v]scale={int(W * 1.12)}:{int(H * 1.12)},"
          f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS}[bg];"
          f"[bg][1:v]overlay=0:0,format=yuv420p[v]")
    run(["ffmpeg", "-y", "-loop", "1", "-i", bg, "-i", ov, "-i", audio,
         "-filter_complex", vf, "-map", "[v]", "-map", "2:a",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
         "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2",
         "-t", f"{dur:.2f}", "-r", str(FPS), clip])
    return clip


def build_video(script, out_path):
    for _ in range(3):  # 도중에 유료 음성이 끊기면 목소리가 섞이지 않게 처음부터 다시(다음 서비스→무료 음성)
        try:
            return _build_video(script, out_path)
        except tts_pro.ProFailed:
            tts_pro.fallback()
    return _build_video(script, out_path)


def _build_video(script, out_path):
    CREDITS.clear()
    shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(WORK, exist_ok=True)
    voice = script.get("voice") or "ko-KR-SunHiNeural"
    hook = safe_text(clean_title(script["title"]) or script.get("hook", ""))
    AD_BADGE[0] = bool(pick_coupang(script)[0])
    seed = random.randint(1, 10_000_000)
    scenes = [dict(sc, text=safe_text(sc.get("text", ""))) for sc in script["scenes"]]
    one = str(script.get("photo") or "").strip()  # 대표 사진 한 장(경제 AI·미래산업 편): 모든 장면에 같은 그림
    AI_PHOTO[0] = one if CHANNEL == "econ" else ""
    if AI_PHOTO[0]:
        scenes = [dict(sc, bg=one) for sc in scenes]
    elif CHANNEL in ("econ", "kids"):  # 대본의 bg 대신 채널 배경으로 통일(경제=바다, 육아=꽃밭·하늘)
        pool = ECON_SEA if CHANNEL == "econ" else KIDS_BG
        scenes = [dict(sc, bg=pool[(seed + i) % len(pool)]) for i, sc in enumerate(scenes)]
    # 시니어 사연: 첫 장면(=쇼츠 썸네일로 보이는 화면)은 제목과 딱 맞는 인물·드라마 장면 사진
    cover = str(script.get("cover_bg") or "").strip()
    if not cover and script.get("from_long"):  # 짝 롱폼 썸네일과 같은 장면을 쇼츠 첫 화면으로
        try:
            lp = os.path.join(os.path.dirname(ROOT), script["from_long"])
            cover = str(json.load(open(lp, encoding="utf-8")).get("thumbnail_prompt") or "").strip()
        except Exception as e:  # noqa: BLE001
            print(f"[표지] 롱폼 썸네일 장면 읽기 실패: {e}")
    if cover and CHANNEL == "senior" and scenes:
        scenes[0] = dict(scenes[0], bg=cover, people=True)
    # 마지막에 구독·좋아요 인사 장면
    outro = script.get("outro") or {
        "econ": "오늘 정보가 도움 되셨다면, 구독과 좋아요 꼭 부탁드려요.",
        "kids": "우리 아이 이야기, 구독과 좋아요로 함께 나눠요.",
    }.get(CHANNEL, "오늘 이야기가 마음에 닿으셨다면, 구독과 좋아요 꼭 부탁드려요.")
    scenes.append({"text": outro, "bg": AI_PHOTO[0] or {"econ": "ocean sunset horizon", "kids": "pastel sunset sky clouds"}.get(
        CHANNEL, "warm sunset sky with soft clouds over calm hills"), "outro": True})
    # 사진을 한꺼번에 미리 받아 두기(빠르게)
    from concurrent.futures import ThreadPoolExecutor

    def _pre(i_s):
        i, sc = i_s
        scenery = sc.get("bg") or pick_scenery(script, i, seed)
        raw = os.path.join(WORK, f"raw{i}.jpg")
        try:
            fetch_image(f"{scenery}, {PEOPLE_OK if sc.get('people') else NO_PEOPLE}", raw, seed + i, commons_query=scenery)
        except Exception as e:  # noqa: BLE001
            print(f"[이미지] 미리받기 실패 {i}: {e}")
    # 같은 bg 를 쓰는 장면은 사진 한 장을 같이 쓴다(물건 사진 3~4장으로 이어 가기)
    first = {}
    for i, sc in enumerate(scenes):
        first.setdefault((sc.get("bg") or "").strip().lower() or f"#{i}", i)
    uniq = sorted(set(first.values()))
    with ThreadPoolExecutor(max_workers=4) as ex:
        list(ex.map(_pre, [(i, scenes[i]) for i in uniq]))
    for i, sc in enumerate(scenes):
        j = first[(sc.get("bg") or "").strip().lower() or f"#{i}"]
        src = os.path.join(WORK, f"raw{j}.jpg")
        if j != i and os.path.exists(src):
            shutil.copy(src, os.path.join(WORK, f"raw{i}.jpg"))
    clips = [make_scene(i, s, voice, hook, seed, script) for i, s in enumerate(scenes)]
    listfile = os.path.join(WORK, "list.txt")
    with open(listfile, "w") as f:
        f.writelines(f"file '{c}'\n" for c in clips)
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", listfile,
         "-c", "copy", "-movflags", "+faststart", out_path])
    return duration(out_path)


# ---------------------------------------------------------------- 텔레그램

CHAT_FILE = os.path.join(os.path.dirname(ROOT), "data", "shorts_chat_id.txt")


def bot_token():
    return (os.environ.get("SHORTS_BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()


def chat_id():
    """채팅방 번호: 비밀값 → 저장된 파일 → 봇에게 온 최근 메시지 순서로 찾는다."""
    cid = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    if cid:
        return cid
    if os.path.exists(CHAT_FILE):
        cid = open(CHAT_FILE).read().strip()
        if cid:
            return cid
    res = tg("getUpdates", data={"limit": 100, "allowed_updates": json.dumps(["message", "my_chat_member"])})
    me = tg("getMe").get("result", {})
    print(f"[텔레그램] 봇 @{me.get('username')} / 받은 메시지 {len(res.get('result', []))}개")
    for upd in reversed(res.get("result", [])):
        msg = upd.get("message") or upd.get("my_chat_member") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") == "private" and chat.get("id"):
            cid = str(chat["id"])
            os.makedirs(os.path.dirname(CHAT_FILE), exist_ok=True)
            open(CHAT_FILE, "w").write(cid + "\n")
            return cid
    raise RuntimeError("텔레그램 채팅방을 못 찾음: 쇼츠 봇에게 /start 메시지를 먼저 보내 주세요")


def tg(method, data=None, files=None):
    token = bot_token()
    r = requests.post(f"https://api.telegram.org/bot{token}/{method}", data=data, files=files, timeout=300)
    if not r.ok:
        raise RuntimeError(f"텔레그램 실패 {r.status_code}: {r.text[:300]}")
    return r.json()


# 육아 채널은 육아용품 목록만 쓴다(없으면 쿠팡 링크 없이 올림)
COUPANG_FILE = os.path.join(os.path.dirname(ROOT), "data",
                            "kids_coupang.txt" if CHANNEL == "kids" else "shorts_coupang.txt")
DISCLOSURE = "이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다."


def pick_coupang(script):
    """대본의 coupang.keywords 와 가장 잘 맞는 쿠팡 파트너스 링크 1개를 고른다.
    data/shorts_coupang.txt 형식: 단축링크 | 상품명 | 키워드1,키워드2,..."""
    want = script.get("coupang") or {}
    if os.getenv("NO_COUPANG"):  # 쇼츠 노출 시험: 쿠팡 링크·광고 표시 없이 올림
        return None, want
    keys = [k.strip() for k in want.get("keywords", []) if k.strip()]
    # 쿠팡 API 키가 있으면: 영상 주제 키워드로 실제 상품을 검색해 링크를 만든다(한 번만, 결과는 대본에 기록)
    if want.get("api_url"):
        return (want["api_url"], want.get("api_name", ""), ",".join(keys)), want
    if keys and not want.get("api_tried"):
        want["api_tried"] = True
        script["coupang"] = want
        try:
            import coupang_api
            terms = [want["search"]] if want.get("search") else []
            exact = (want.get("url") or "").strip()
            if exact and os.path.exists(COUPANG_FILE):  # 작가가 고른 목록 상품의 이름(브랜드 뺀 뒤쪽 낱말)도 검색어 후보로
                for line in open(COUPANG_FILE, encoding="utf-8"):
                    parts = [x.strip() for x in line.split("|")]
                    if len(parts) >= 2 and parts[0] == exact:
                        terms.append(" ".join(parts[1].split()[-2:]))
                        break
            hit = coupang_api.find(terms + keys)
        except Exception as e:  # noqa: BLE001
            print(f"[쿠팡 API] 건너뜀: {e}")
            hit = None
        if hit:
            want.update(api_url=hit[0], api_name=hit[1], url=hit[0])
            return (hit[0], hit[1], ",".join(keys)), want
    if not os.path.exists(COUPANG_FILE):
        return None, want
    rows = []
    for line in open(COUPANG_FILE, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [x.strip() for x in line.split("|")]
        if len(parts) >= 2 and parts[0].startswith("http"):
            rows.append((parts[0], parts[1], parts[2] if len(parts) > 2 else ""))
    if not rows:
        return None, want
    exact = (want.get("url") or "").strip()
    for r in rows:
        if exact and r[0] == exact:
            return r, want
    def score(row):
        hay = row[1] + " " + row[2]
        return sum(3 if k in row[2] else 1 for k in keys if k in hay)
    best = max(rows, key=score)
    if score(best) == 0:
        best = random.choice(rows)
    return best, want


YT_TITLE_MAX = 100


def yt_clean(text):
    return (text or "").replace("<", "〈").replace(">", "〉")


def yt_access_token():
    rt = os.environ.get("YOUTUBE_REFRESH_TOKEN", "").strip()
    if not rt:
        return ""
    r = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": os.environ.get("YT_CLIENT_ID", "").strip() or os.environ.get("GOOGLE_CLIENT_ID", ""),
        "client_secret": os.environ.get("YT_CLIENT_SECRET", "").strip() or os.environ.get("GOOGLE_CLIENT_SECRET", ""),
        "refresh_token": rt, "grant_type": "refresh_token"}, timeout=30)
    tok = r.json().get("access_token")
    if not tok:
        raise RuntimeError(f"유튜브 연결 토큰 오류: {r.text[:300]}")
    return tok


def yt_find_same_title(tok, title):
    """최근 업로드 20개 중 제목이 같은 영상 (id, 공개상태). 확인 실패 시 None(업로드는 계속)."""
    try:
        h = {"Authorization": f"Bearer {tok}"}
        api = "https://www.googleapis.com/youtube/v3"
        ch = requests.get(f"{api}/channels", params={"part": "contentDetails", "mine": "true"}, headers=h, timeout=30).json()
        up = ch["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
        items = requests.get(f"{api}/playlistItems", params={"part": "snippet,status", "playlistId": up, "maxResults": 20},
                             headers=h, timeout=30).json().get("items", [])
        norm = lambda s: re.sub(r"\s+", "", (s or "").lower())  # noqa: E731  ('#shorts' 유무까지 같아야 중복: 롱폼과 같은 제목의 예고편 쇼츠는 따로 올림)
        for it in items:
            if norm(it["snippet"].get("title")) == norm(title):
                return it["snippet"]["resourceId"]["videoId"], (it.get("status") or {}).get("privacyStatus", "")
    except Exception as e:  # noqa: BLE001
        print(f"[유튜브] 중복 확인 실패(업로드 계속): {e}")
    return None


def yt_upload(video, title, desc, tags, privacy=None, shorts=True, publish_at=None):
    """유튜브에 바로 올림. 구글 심사 전에는 유튜브가 자동으로 비공개 처리함."""
    tok = yt_access_token()
    if not tok:
        print("[유튜브] 연결 토큰(YOUTUBE_REFRESH_TOKEN) 없음 → 업로드 건너뜀, 텔레그램으로만 전송")
        return None
    title = yt_clean(title)
    if shorts and "#shorts" not in title.lower() and len(title) + 8 <= YT_TITLE_MAX:
        title += " #shorts"
    clean_tags, total = [], 0
    for t in tags:
        t = yt_clean(t.lstrip("#")).strip()
        if t and total + len(t) + 2 < 450:
            clean_tags.append(t)
            total += len(t) + 2
    meta = {
        "snippet": {"title": title[:YT_TITLE_MAX], "description": yt_clean(desc)[:4900],
                    "tags": clean_tags, "categoryId": "22",
                    "defaultLanguage": "ko", "defaultAudioLanguage": "ko"},
        "status": {"privacyStatus": privacy or os.environ.get("YT_PRIVACY", "public"),
                   "selfDeclaredMadeForKids": False},
    }
    if publish_at:  # 예약 공개: 비공개로 올리고 지정 시각에 유튜브가 자동 공개
        meta["status"]["privacyStatus"] = "private"
        meta["status"]["publishAt"] = publish_at
    dup = yt_find_same_title(tok, meta["snippet"]["title"])
    if dup:  # 지난 실행이 기록만 못 남기고 끝난 경우: 같은 영상을 다시 올리지 않음
        print(f"[유튜브] 같은 제목 영상이 이미 있음 → 다시 올리지 않음: {dup[0]}")
        return dup
    size = os.path.getsize(video)
    r = requests.post(
        "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json; charset=UTF-8",
                 "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)},
        data=json.dumps(meta), timeout=60)
    if r.status_code >= 300 or "Location" not in r.headers:
        raise RuntimeError(f"유튜브 업로드 시작 실패 {r.status_code}: {r.text[:300]}")
    with open(video, "rb") as f:
        up = requests.put(r.headers["Location"], data=f,
                          headers={"Authorization": f"Bearer {tok}", "Content-Type": "video/mp4"},
                          timeout=600)
    if up.status_code >= 300:
        raise RuntimeError(f"유튜브 업로드 실패 {up.status_code}: {up.text[:300]}")
    info = up.json()
    if "link.coupang.com" in desc and info.get("id"):  # 유튜브 '유료 광고 포함' 표시 켜기(실패해도 업로드는 유지)
        try:
            pr = requests.put("https://www.googleapis.com/youtube/v3/videos",
                              params={"part": "paidProductPlacementDetails"},
                              headers={"Authorization": f"Bearer {tok}"},
                              json={"id": info["id"], "paidProductPlacementDetails": {"hasPaidProductPlacement": True}},
                              timeout=30)
            print(f"[유튜브] 유료 광고 표시 {'켬' if pr.ok else '실패 ' + str(pr.status_code) + ' ' + pr.text[:150]}")
        except Exception as e:  # noqa: BLE001
            print(f"[유튜브] 유료 광고 표시 실패: {e}")
    return info.get("id"), info.get("status", {}).get("privacyStatus", "")


def build_texts(script):
    product, want = pick_coupang(script)
    desc = script.get("description", "")
    if CREDITS:
        desc += "\n\n📷 사진 출처(위키미디어 공용):\n" + "\n".join(f"- {c}" for c in CREDITS[:8])
    blog_lines = []
    # 채널별로 짝이 되는 블로그만 연결 (경제노트 ↔ 경제노트 블로그, 시니어 ↔ 노후 블로그)
    if CHANNEL == "econ":
        if "baram-salim" not in desc:
            blog_lines.append("📖 이 내용 자세히 보기 — 구름 위 경제노트 블로그: https://baram-salim.blogspot.com")
    elif CHANNEL == "kids":
        if "gureum-yuga-lab" not in desc:
            blog_lines.append("📖 더 자세한 육아 이야기 — 구름 위 육아연구소 블로그: https://gureum-yuga-lab.blogspot.com")
    elif "dundeun-nohu" not in desc:
        blog_lines.append("📖 노후·연금·상속 정보 블로그: https://dundeun-nohu.blogspot.com")
    if CHANNEL not in ("econ", "kids"):  # 시니어: 1시간 사연 이어 듣기 재생목록(시청 시간↑)
        pf = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "playlist_senior.txt")
        if os.path.exists(pf) and "playlist?list=" not in desc:
            blog_lines.insert(0, "🎧 1시간 사연 이어 듣기(틀어 두면 계속 이어져요): https://www.youtube.com/playlist?list="
                              + open(pf).read().strip())
    if "threads" not in desc:
        blog_lines.append("🧵 스레드에서 매일 생활 꿀팁·꿀템 받기: https://www.threads.net/@baek.gk")
    if blog_lines:
        desc += "\n\n" + "\n".join(blog_lines)
    if os.getenv("NO_COUPANG"):
        desc = "\n".join(l for l in desc.split("\n") if "coupang" not in l and "쿠팡" not in l and "[광고]" not in l)
    if product:
        desc = f"📢 [광고] {DISCLOSURE}\n\n{desc}\n\n🛒 {product[1]}\n{product[0]}"
    return desc, product, want


def send(script, video, secs):
    chat = chat_id()
    tags = " ".join(script.get("tags", []))
    desc, product, want = build_texts(script)

    yt, yt_err = None, ""
    try:
        yt = yt_upload(video, script["title"], desc, script.get("tags", []), script.get("privacy"))
        if yt:
            print(f"[유튜브] 업로드 완료: {yt[0]} ({yt[1]})")
    except Exception as e:  # noqa: BLE001
        yt_err = str(e)[:300]
        print(f"[유튜브] {yt_err}")

    markup = None
    if yt:
        vid, privacy = yt
        studio = f"https://studio.youtube.com/video/{vid}/edit"
        if privacy == "public":
            head = "✅ 유튜브 쇼츠에 공개로 올라갔어요!"
            buttons = [[{"text": "▶ 쇼츠 보기", "url": f"https://youtube.com/shorts/{vid}"}],
                       [{"text": "✏️ 스튜디오에서 수정", "url": studio}]]
        else:
            head = ("✅ 유튜브에 올려 두었어요 (지금은 비공개)\n"
                    "👇 [게시하기] → 공개 상태 → '공개' → 저장 하면 끝!")
            buttons = [[{"text": "📤 게시하기 (공개로 바꾸기)", "url": studio}],
                       [{"text": "▶ 미리 보기", "url": f"https://youtube.com/shorts/{vid}"}]]
        markup = json.dumps({"inline_keyboard": buttons})
    elif yt_err:
        head = f"⚠️ 유튜브 자동 업로드 실패 — 직접 올려 주세요\n({yt_err[:150]})"
    else:
        head = "👇 아래 메시지의 설명·태그를 복사해서 유튜브 앱으로 올려 주세요."
    ai_n = sum(1 for x in IMG_LOG if x == "AI")
    label = {"econ": "💰 경제노트 쇼츠", "kids": "🧸 육아연구소 쇼츠"}.get(CHANNEL, "🎬 오늘의 쇼츠")
    caption = f"{label} ({secs:.0f}초) · AI사진 {ai_n}장\n\n📌 {script['title']}\n\n{head}"
    try:
        with open(os.path.join(os.path.dirname(ROOT), "data", "shorts_img_log.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(IMG_LOG))
    except Exception:  # noqa: BLE001
        pass
    data = {"chat_id": chat, "caption": caption[:1000], "supports_streaming": "true"}
    if markup:
        data["reply_markup"] = markup
    with open(video, "rb") as f:
        tg("sendVideo", data=data, files={"video": (os.path.basename(video), f, "video/mp4")})

    text = f"[제목]\n{script['title']}\n\n[설명]\n{desc}\n\n[태그]\n{tags}"
    if script.get("pinned_comment"):
        text += f"\n\n[고정 댓글] (공개 후 댓글로 달고 고정해 주세요)\n{script['pinned_comment']}"
    if product:
        text += f"\n\n[쿠팡 상품]\n🛒 {product[1]}\n{product[0]}"
        if want.get("reason"):
            text += f"\n(고른 이유: {want['reason']})"
    elif want.get("keywords"):
        text += f"\n\n[쿠팡 추천 검색어]\n{', '.join(want['keywords'])}"
    if not yt:
        text += ("\n\n[업로드 체크]\n✅ 유튜브 앱 → + → 동영상 업로드 → 이 영상 선택\n"
                 "✅ 쿠팡 링크를 넣었다면: 설정에서 '유료 프로모션 포함'에 체크")
    tg("sendMessage", data={"chat_id": chat, "text": text[:4000]})
    return yt[0] if yt else None


FORMULA = re.compile(r"몰래|빼돌린|챙긴|^\s*[\d,.]+\s*(억|만|천)|^[^,]{0,8}\d+\s*(억|만 원|천)")


def hold_reason(script):
    """시니어 채널: (1) 12/12~12/13 낮 회차는 쉬어 가기(노출 회복), (2) '금액+몰래/배신' 틀 제목이 3편 연속이면 보류."""
    if CHANNEL != "senior":
        return ""
    import datetime as _dt
    now = _dt.datetime.utcnow() + _dt.timedelta(hours=9)
    if now.strftime("%m-%d") in ("12-12", "12-13") and now.hour < 16:
        return "노출 회복 기간(12/12~13)에는 하루 1편(저녁)만 올림"
    t = script.get("title", "")
    if not FORMULA.search(t):
        return ""
    recent = sorted(glob.glob(os.path.join(DONE, "*.json")))[-2:]
    same = sum(1 for f in recent if FORMULA.search(json.load(open(f, encoding="utf-8")).get("title", "")))
    if same >= 2:
        return "최근 제목과 같은 틀(금액·몰래·빼돌린)이 3편째 — 유튜브 반복 콘텐츠로 묶일 수 있어 보류"
    return ""


def main():
    os.makedirs(DONE, exist_ok=True)
    os.makedirs(OUT, exist_ok=True)
    files = sorted(glob.glob(os.path.join(QUEUE, "*.json")))
    if not files:
        print("대기 중인 쇼츠 대본 없음")
        return 0
    failed = 0
    for path in files:
        name = os.path.splitext(os.path.basename(path))[0]
        if os.path.exists(os.path.join(DONE, os.path.basename(path))):
            print(f"[건너뜀] {name}: 이미 처리된 대본")
            os.remove(path)
            continue
        try:
            script = json.load(open(path, encoding="utf-8"))
            why = hold_reason(script)
            if why:  # 반복 틀 제목·회복 기간이면 올리지 않고 보류함으로
                hold = os.path.join(os.path.dirname(QUEUE), "hold")
                os.makedirs(hold, exist_ok=True)
                shutil.move(path, os.path.join(hold, os.path.basename(path)))
                print(f"[보류] {name}: {why}")
                try:
                    tg("sendMessage", data={"chat_id": chat_id(), "text": f"[쇼츠] 보류: {script.get('title', '')}\n{why}"})
                except Exception:  # noqa: BLE001
                    pass
                continue
            video = os.path.join(OUT, f"{name}.mp4")
            secs = build_video(script, video)
            print(f"[완성] {name}: {secs:.1f}초")
            if not bot_token():
                raise RuntimeError("텔레그램 봇 토큰(SHORTS_BOT_TOKEN)이 GitHub 비밀값에 없음 — 영상은 Actions 보관함에만 있음")
            vid = send(script, video, secs)
            print("[텔레그램] 전송 완료")
            if vid:  # 롱폼과 짝지을 때 쓰도록 영상 ID 기록
                script["yt_id"] = vid
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(script, fh, ensure_ascii=False, indent=2)
            shutil.move(path, os.path.join(DONE, os.path.basename(path)))
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"[실패] {name}: {e}")
            try:
                tg("sendMessage", data={"chat_id": chat_id(),
                                        "text": f"[쇼츠] 제작 실패: {name}\n{str(e)[:500]}"})
            except Exception:  # noqa: BLE001
                pass
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
