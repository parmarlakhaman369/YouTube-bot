import os, json, re, random, asyncio, pathlib, textwrap
import requests, edge_tts
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from moviepy.editor import (AudioFileClip, ImageClip,
                            CompositeVideoClip, concatenate_videoclips)
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

W, H = 1080, 1920
VOICE = os.getenv("TTS_VOICE", "hi-IN-SwaraNeural")
FONT = os.getenv("FONT_PATH", "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf")
PRIVACY = os.getenv("PRIVACY", "public")
HISTORY = pathlib.Path("history.json")
WORK = pathlib.Path("work"); WORK.mkdir(exist_ok=True)
GEM = "https://generativelanguage.googleapis.com/v1beta/models"

PALETTES = [
    ((20, 20, 60), (120, 40, 160)),
    ((10, 40, 60), (20, 140, 140)),
    ((60, 20, 20), (220, 120, 40)),
    ((15, 15, 15), (70, 70, 110)),
    ((20, 50, 30), (120, 180, 90)),
]


def gemini_models(key):
    r = requests.get(GEM, headers={"x-goog-api-key": key}, params={"pageSize": 100}, timeout=30)
    r.raise_for_status()
    names = []
    for m in r.json().get("models", []):
        n = m["name"].split("/")[-1]
        if ("flash" in n and "generateContent" in m.get("supportedGenerationMethods", [])
                and not any(x in n for x in ("image", "tts", "live", "audio", "embedding", "robotics"))):
            names.append(n)
    return sorted(names, reverse=True)


def generate_script(past_titles):
    key = os.environ["GEMINI_API_KEY"]
    kind = random.choice(["ek hairan karne wala sach fact", "ek motivational kahani ya vichaar"])
    prompt = f"""Tum ek YouTube Shorts writer ho. Topic type: {kind}.
Sirf JSON do, aur kuch nahi. Keys:
- title: Hindi, max 70 characters, bina hashtag
- voiceover: Hindi (Devanagari), 70-100 shabd, pehli line mein strong hook, sirf sahi aur verify hone layak facts, koi medical/financial dawa nahi
- description: Hindi, 2 lines
- tags: 8 tags ki list
In purane titles ko repeat mat karo: {past_titles}"""
    last_err = None
    for model in gemini_models(key)[:6]:
        r = requests.post(f"{GEM}/{model}:generateContent",
                          headers={"x-goog-api-key": key},
                          json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=120)
        if r.status_code != 200:
            last_err = f"{model}: {r.status_code} {r.text[:200]}"
            continue
        try:
            parts = r.json()["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts)
            return json.loads(re.search(r"\{.*\}", text, re.S).group(0))
        except Exception as e:
            last_err = f"{model}: {e}"
    raise RuntimeError("Gemini se script nahi mili: " + str(last_err))


def make_voice(text):
    path = str(WORK / "voice.mp3")
    asyncio.run(edge_tts.Communicate(text, VOICE).save(path))
    return path


def gradient(c1, c2):
    t = np.linspace(0, 1, H)[:, None, None]
    arr = (np.array(c1) * (1 - t) + np.array(c2) * t).astype("uint8")
    return np.repeat(arr, W, axis=1)


def caption_image(text):
    font = ImageFont.truetype(FONT, 90, layout_engine=ImageFont.Layout.RAQM)
    img = Image.new("RGBA", (W, 420), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    y = 0
    for line in textwrap.wrap(text, 16)[:3]:
        box = d.textbbox((0, 0), line, font=font)
        d.text(((W - (box[2] - box[0])) // 2, y), line, font=font,
               fill="white", stroke_width=6, stroke_fill="black")
        y += 115
    return img


def build_video(data, voice_path):
    audio = AudioFileClip(voice_path)
    total = audio.duration + 0.5
    palettes = random.sample(PALETTES, 4)
    per = total / len(palettes)
    scenes = [ImageClip(gradient(*p)).set_duration(per) for p in palettes]
    base = concatenate_videoclips(scenes)

    words = data["voiceover"].split()
    overlays, t = [], 0.0
    for i in range(0, len(words), 4):
        chunk = words[i:i + 4]
        d = audio.duration * len(chunk) / len(words)
        overlays.append(ImageClip(np.array(caption_image(" ".join(chunk))))
                        .set_start(t).set_duration(d).set_position(("center", 750)))
        t += d

    final = CompositeVideoClip([base] + overlays, size=(W, H)).set_duration(total).set_audio(audio)
    out = str(WORK / "final.mp4")
    final.write_videofile(out, fps=24, codec="libx264", audio_codec="aac", threads=2, logger=None)
    return out


def upload(path, data):
    creds = Credentials(None, refresh_token=os.environ["YT_REFRESH_TOKEN"],
                        client_id=os.environ["YT_CLIENT_ID"],
                        client_secret=os.environ["YT_CLIENT_SECRET"],
                        token_uri="https://oauth2.googleapis.com/token",
                        scopes=["https://www.googleapis.com/auth/youtube.upload"])
    yt = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {"title": (data["title"] + " #Shorts")[:100],
                    "description": data["description"] + "\n\n#Shorts #Facts #Motivation",
                    "tags": data["tags"], "categoryId": "27",
                    "defaultLanguage": "hi", "defaultAudioLanguage": "hi"},
        "status": {"privacyStatus": PRIVACY, "selfDeclaredMadeForKids": False,
                   "containsSyntheticMedia": True},
    }
    req = yt.videos().insert(part="snippet,status", body=body,
                             media_body=MediaFileUpload(path, chunksize=-1, resumable=True))
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    return resp["id"]


def main():
    history = json.loads(HISTORY.read_text()) if HISTORY.exists() else []
    data = generate_script(history[-30:])
    print("Title:", data["title"])
    video = build_video(data, make_voice(data["voiceover"]))
    vid = upload(video, data)
    history.append(data["title"])
    HISTORY.write_text(json.dumps(history, ensure_ascii=False, indent=1))
    print("Uploaded: https://youtube.com/shorts/" + vid)


if __name__ == "__main__":
    main()
