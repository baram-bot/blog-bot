# -*- coding: utf-8 -*-
"""영상 상태 점검(읽기 전용): CHECK_IDS 영상의 공개 상태·연령 제한·아동용·처리 상태를 출력."""
import json
import os
import requests

API = "https://www.googleapis.com/youtube/v3"
tok = requests.post("https://oauth2.googleapis.com/token", data={
    "client_id": os.environ["YT_CLIENT_ID"], "client_secret": os.environ["YT_CLIENT_SECRET"],
    "refresh_token": os.environ["YOUTUBE_REFRESH_TOKEN"], "grant_type": "refresh_token"}, timeout=30).json()["access_token"]
ids = os.environ.get("CHECK_IDS", "")
r = requests.get(f"{API}/videos", params={"part": "status,contentDetails,statistics,snippet", "id": ids},
                 headers={"Authorization": "Bearer " + tok}, timeout=30).json()
for v in r.get("items", []):
    print(json.dumps({"id": v["id"], "title": v["snippet"]["title"][:30], "status": v["status"],
                      "rating": v["contentDetails"].get("contentRating"), "region": v["contentDetails"].get("regionRestriction"),
                      "views": v["statistics"].get("viewCount")}, ensure_ascii=False))
