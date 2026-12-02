import os, re, glob, json, math, array, base64, asyncio, subprocess, urllib.request, urllib.error
from PIL import Image, ImageDraw, ImageFont

OUT_DIR = "exports"
EMOJI_CACHE = "emoji_cache"
os.makedirs(OUT_DIR, exist_ok=True)
os.makedirs(EMOJI_CACHE, exist_ok=True)

_CACHED_MODELS = None

def parse_ts(t):
    t = str(t).strip()
    if t.replace(".", "", 1).isdigit():
        return float(t)
    p = [float(x) for x in t.split(":")]
    return p[0]*3600 + p[1]*60 + p[2] if len(p) == 3 else (p[0]*60 + p[1] if len(p) == 2 else p[0])

def fmt_ts(sec):
    sec = max(0, int(round(sec)))
    return f"{sec // 60:02d}:{sec % 60:02d}"

def parse_tg_url(url):
    clean = url.strip().split("?", 1)[0].rstrip("/")
    m_priv = re.search(r"(?:t\.me|telegram\.me)/c/(\d+)(?:/\d+)?/(\d+)$", clean)
    if m_priv:
        return int("-100" + m_priv.group(1)), int(m_priv.group(2)), True
    m_pub = re.search(r"(?:t\.me|telegram\.me)/(?:s/)?([A-Za-z0-9_]{3,})(?:/\d+)?/(\d+)$", clean)
    if m_pub:
        return m_pub.group(1), int(m_pub.group(2)), False
    raise RuntimeError("Invalid Telegram link. Post var Copy Link dabun link taka (e.g. https://t.me/channelname/123).")

def download_telegram(url, out):
    api_id = os.environ.get("TG_API_ID", "").strip()
    api_hash = os.environ.get("TG_API_HASH", "").strip()
    bot_token = os.environ.get("TG_BOT_TOKEN", "").strip()
    session_str = os.environ.get("TG_SESSION", "").strip()
    if not (api_id and api_hash):
        raise RuntimeError("TG_API_ID ani TG_API_HASH missing! GitHub Secrets madhe add kara.")
    if not (bot_token or session_str):
        raise RuntimeError("TG_BOT_TOKEN missing! GitHub Secrets madhe TG_BOT_TOKEN add kara.")
    chat_ref, msg_id, is_private = parse_tg_url(url)
    from telethon import TelegramClient
    from telethon.sessions import StringSession, MemorySession

    async def _dl():
        if bot_token:
            if is_private:
                raise RuntimeError("Bot mode madhe private /c/ link chalat nahi. Random Public storage channel link vapra.")
            client = TelegramClient(MemorySession(), int(api_id), api_hash)
            await client.start(bot_token=bot_token)
            try:
                entity = await client.get_entity(chat_ref)
                msg = await client.get_messages(entity, ids=msg_id)
                if not msg or not msg.media:
                    raise RuntimeError("Video sapadla nahi! Bot tya channel madhe Admin aahe ka te check kara.")
                print(f"Downloading via Bot from @{chat_ref} (msg {msg_id})...")
                await client.download_media(msg, file=out)
            finally:
                await client.disconnect()
        else:
            async with TelegramClient(StringSession(session_str), int(api_id), api_hash) as client:
                if is_private:
                    await client.get_dialogs()
                try:
                    msg = await client.get_messages(chat_ref, ids=msg_id)
                except ValueError:
                    await client.get_dialogs()
                    msg = await client.get_messages(chat_ref, ids=msg_id)
                if not msg or not msg.media:
                    raise RuntimeError("Telegram post madhe video sapadla nahi.")
                print(f"Downloading via Session from {chat_ref} (msg {msg_id})...")
                await client.download_media(msg, file=out)

    asyncio.run(_dl())

def download_source(url):
    out, url = "source.mp4", url.strip()
    if os.path.isfile(out):
        os.remove(out)
    if "t.me/" in url or "telegram.me/" in url:
        download_telegram(url, out)
    elif "drive.google.com" in url:
        subprocess.run(["gdown", "--fuzzy", "-O", out, url], check=True)
    elif "youtu.be" in url or "youtube.com" in url:
        ck = os.environ.get("YT_COOKIES", "").strip()
        cargs = []
        if ck:
            open("cookies.txt", "w", encoding="utf-8").write(ck)
            cargs = ["--cookies", "cookies.txt"]
        cmd = ["yt-dlp", "--no-playlist", "--no-warnings", "-f", "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best", "--merge-output-format", "mp4", *cargs, "-o", out, url]
        if subprocess.run(cmd).returncode != 0 or not os.path.isfile(out):
            subprocess.run(["yt-dlp", "--no-playlist", "--no-warnings", "-f", "best[ext=mp4]/best", *cargs, "-o", out, url], check=True)
    else:
        subprocess.run(["curl", "-fsSL", "-L", "-o", out, url], check=True)
    if not os.path.isfile(out) or os.path.getsize(out) < 50000:
        raise RuntimeError("Video download failed.")
    return out

def probe_info(src):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration", "-of", "json", src], capture_output=True, text=True, check=True)
    d = json.loads(r.stdout)
    v_st = next(s for s in d["streams"] if s.get("codec_type") == "video")
    has_audio = any(s.get("codec_type") == "audio" for s in d["streams"])
    dur = float(d.get("format", {}).get("duration") or v_st.get("duration") or 0)
    return int(v_st["width"]), int(v_st["height"]), dur, has_audio

def analyze_audio(src, step=0.25):
    sr = 8000
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", src, "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"], capture_output=True)
    if p.returncode != 0 or not p.stdout:
        return []
    samples = array.array("h")
    samples.frombytes(p.stdout[:len(p.stdout) - (len(p.stdout) % 2)])
    win = int(sr * step)
    energies = []
    for i in range(0, len(samples), win):
        chunk = samples[i:i + win:4]
        if not chunk:
            break
        energies.append(math.sqrt(sum(s*s for s in chunk) / len(chunk)))
    return energies

def detect_scene_cuts(src):
    try:
        p = subprocess.run(
            ["ffmpeg", "-v", "info", "-i", src, "-vf", "fps=2,scale=160:90,select='gt(scene,0.32)',showinfo", "-f", "null", "-"],
            capture_output=True, text=True, timeout=180
        )
        cuts = sorted({float(m) for m in re.findall(r"pts_time:([0-9]+(?:\.[0-9]+)?)", p.stderr)})
        print(f"Detected {len(cuts)} visual scene cuts.")
        return cuts
    except Exception:
        return []

def extract_mp3(src, out_mp3, st=None, dur=None, bitrate="24k"):
    cmd = ["ffmpeg", "-y", "-v", "error"]
    if st is not None:
        cmd += ["-ss", f"{st:.2f}"]
    if dur is not None:
        cmd += ["-t", f"{dur:.2f}"]
    cmd += ["-i", src, "-vn", "-ac", "1", "-ar", "16000", "-b:a", bitrate, out_mp3]
    subprocess.run(cmd, check=True)
    return out_mp3

def upload_gemini_file(api_key, filepath, mime_type="audio/mp3"):
    data = open(filepath, "rb").read()
    init_req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/upload/v1beta/files?key={api_key}",
        data=json.dumps({"file": {"display_name": os.path.basename(filepath)}}).encode("utf-8"),
        headers={
            "X-Goog-Upload-Protocol": "resumable",
            "X-Goog-Upload-Command": "start",
            "X-Goog-Upload-Header-Content-Length": str(len(data)),
            "X-Goog-Upload-Header-Content-Type": mime_type,
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(init_req, timeout=60) as resp:
        upload_url = resp.headers.get("x-goog-upload-url") or resp.headers.get("X-Goog-Upload-URL")
    up_req = urllib.request.Request(
        upload_url,
        data=data,
        headers={
            "Content-Length": str(len(data)),
            "X-Goog-Upload-Offset": "0",
            "X-Goog-Upload-Command": "upload, finalize",
        },
    )
    with urllib.request.urlopen(up_req, timeout=120) as resp:
        info = json.loads(resp.read().decode("utf-8"))
    return info["file"]["uri"]

def get_gemini_models(api_key):
    global _CACHED_MODELS
    if _CACHED_MODELS is not None:
        return _CACHED_MODELS
    models = ["gemini-3.8-flash", "gemini-3.5-flash-lite"]
    try:
        req = urllib.request.Request(f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}")
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        discovered = []
        for m in data.get("models", []):
            name = m.get("name", "").replace("models/", "")
            methods = m.get("supportedGenerationMethods", [])
            if "generateContent" in methods and "flash" in name.lower() and "tts" not in name.lower() and "image" not in name.lower():
                if name not in models:
                    discovered.append(name)
        discovered.sort(reverse=True)
        models.extend(discovered[:3])
    except Exception:
        pass
    _CACHED_MODELS = models
    return models

def call_gemini_with_audio(mp3_path, prompt):
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("GEMINI NOTE: GEMINI_API_KEY secret is empty or not passed in reelcut.yml!")
        return None
    fsize = os.path.getsize(mp3_path)
    if fsize <= 13 * 1024 * 1024:
        b64 = base64.b64encode(open(mp3_path, "rb").read()).decode("ascii")
        audio_part = {"inline_data": {"mime_type": "audio/mp3", "data": b64}}
    else:
        print(f"Uploading large audio ({fsize // 1024 // 1024} MB) to Gemini Files API...")
        uri = upload_gemini_file(api_key, mp3_path, "audio/mp3")
        audio_part = {"file_data": {"mime_type": "audio/mp3", "file_uri": uri}}

    payload = json.dumps({
        "contents": [{"parts": [audio_part, {"text": prompt}]}],
        "generationConfig": {"temperature": 0.65, "responseMimeType": "application/json"}
    }).encode("utf-8")

    for model_name in get_gemini_models(api_key):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
        try:
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=180) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                txt = data["candidates"][0]["content"]["parts"][0]["text"]
                m = re.search(r"(\[.*\]|\{.*\})", txt, re.S)
                if m:
                    print(f"Gemini Audio AI ({model_name}) succeeded!")
                    return json.loads(m.group(1))
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")[:250]
            print(f"Gemini ({model_name}) HTTP {e.code}: {err_body}")
        except Exception as e:
            print(f"Gemini ({model_name}) error: {e}")
    return None

def ai_analyze_episode_audio(src, total_dur, clip_type, plen, max_cnt, dynamic_only):
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("=== AI STATUS: GEMINI_API_KEY NOT SET -> USING LOCAL ENGINE ===")
        return None
    print("=== AI STATUS: GEMINI DIRECT AUDIO ANALYSIS STARTED ===")
    mp3_path = "episode_ai.mp3"
    extract_mp3(src, mp3_path, bitrate="24k")
    mb = os.path.getsize(mp3_path) / (1024 * 1024)
    print(f"Extracted compact episode audio ({mb:.1f} MB). Sending to Gemini AI to listen...")

    target_count = f"best 4 to {min(12, max_cnt)} strongest viral scenes" if dynamic_only else f"exact {max_cnt} best scenes"
    min_len = max(25, int(plen * 0.72))
    max_len = min(130, int(plen * 1.25))

    prompt = f"""You are an elite Indian Instagram Reels editor for viral Hindi comedy & TV show pages (like TMKOC).
Listen carefully to the FULL audio of this episode (total duration {fmt_ts(total_dur)} / {int(total_dur)} seconds) — catch every character voice, Hindi dialogue, joke, argument, shock moment, and punchline.

Pick the {target_count} for clip style: "{clip_type}".

STRICT EDITING RULES:
1. Each clip MUST be {min_len}s to {max_len}s long and form a COMPLETE mini-story (Hook -> Buildup -> Payoff/Punchline).
2. Start right at the clean start of a dialogue/scene (NEVER mid-sentence). End 1.5-2 seconds AFTER the punchline/reaction finishes.
3. Skip intro song and outro recap. Zero overlap between clips.
4. Style focus:
   - viral_hook / teaser_hook: instant curiosity/chaos in first 3s + hilarious or shocking payoff at the end.
   - comedy: funniest banter, misunderstandings, loudest comedy beats.
   - punchline: sharp savage comeback, roast, or sudden twist at the end.
   - serious: emotional, heartwarming, or deep life-lesson moment.
5. Also pick "teaser_start" (MM:SS timestamp INSIDE that clip where the single funniest/most shocking 2.5s moment occurs).
6. BESPOKE CAPTION RULE (MOST IMPORTANT):
   - Analyze THAT EXACT CLIP's dialogues and characters (e.g. Jethalal, Bhide, Bapuji, Popatlal, Daya, Iyer, Sodhi, Mehta, Bagha, etc. if present).
   - Write 1 ultra-catchy, viral Hinglish top caption (5 to 9 words + 1-2 matching emojis).
   - It MUST specifically reference what actually happens in THAT clip, create curiosity WITHOUT spoiling the final punchline, and sound like a top Indian Reels meme/edit page.
   - NEVER use boring generic fillers like "Yeh scene dekh kar hasi nahi rukegi" or "End tak dekho asli maza wahi hai". Every single clip must have a fresh, scene-specific caption!

Return ONLY a JSON array using MM:SS timestamps:
[{{"start": "03:18", "end": "04:04", "teaser_start": "03:58", "caption": "Bhide ke ghar ke bahar goni me kya nikla 😱😂"}}]"""

    res = call_gemini_with_audio(mp3_path, prompt)
    if os.path.isfile(mp3_path):
        os.remove(mp3_path)
    if not isinstance(res, list):
        return None

    picked = []
    for item in res:
        try:
            st = max(0.0, parse_ts(item["start"]))
            en = min(total_dur, parse_ts(item["end"]))
            if en - st < 15.0 or en - st > 150.0:
                continue
            if any(not (en <= p[0] + 2.0 or st >= p[1] - 2.0) for p in picked):
                continue
            ts = None
            if clip_type == "teaser_hook":
                raw_ts = parse_ts(item.get("teaser_start")) if item.get("teaser_start") else (en - 6.0)
                ts = min(max(st + 4.0, raw_ts), max(st + 4.0, en - 3.0))
            cap = " ".join(str(item.get("caption", "")).split())
            picked.append((st, en, ts, cap))
        except Exception:
            continue

    picked.sort(key=lambda x: x[0])
    picked = picked[:max_cnt]
    if picked:
        print(f"=== GEMINI AI SELECTED {len(picked)} CLIPS WITH SCENE-SPECIFIC CAPTIONS ===")
        return picked
    return None

def ai_caption_from_clip_audio(src, st, en, clip_type, used_captions):
    if not os.environ.get("GEMINI_API_KEY", "").strip():
        return None
    tmp_mp3 = "clip_ai.mp3"
    try:
        extract_mp3(src, tmp_mp3, st=st, dur=min(90.0, max(5.0, en - st)), bitrate="24k")
        prompt = f"""Listen to this short Hindi TV/video clip audio carefully.
Write 1 viral Indian Instagram Reel top hook caption in Hinglish (5-9 words + 1-2 fitting emojis) for style "{clip_type}".
Rules:
- Directly match the exact characters, dialogue, or twist heard in THIS clip.
- Build curiosity without spoiling the ending.
- NEVER use generic lines like "End tak dekho" or repeat these: {list(used_captions)[-8:]}.
Return ONLY JSON: {{"caption": "..."}}"""
        res = call_gemini_with_audio(tmp_mp3, prompt)
        if isinstance(res, dict) and str(res.get("caption", "")).strip():
            return " ".join(str(res["caption"]).split())
    except Exception as e:
        print(f"Per-clip AI caption note: {e}")
    finally:
        if os.path.isfile(tmp_mp3):
            os.remove(tmp_mp3)
    return None

def snap_to_cut(t, cuts):
    if not cuts:
        return t
    near = min(cuts, key=lambda x: abs(x - t))
    return near if abs(near - t) <= 2.2 else t

def select_smart_clips_local(energies, cuts, total_dur, clip_type, plen, max_cnt, dynamic_only):
    step = 0.25
    win_bins = max(16, int(round(plen / step)))
    if len(energies) <= win_bins + 8:
        return [(0.0, total_dur, None)]

    skip_start, skip_end = int(min(35.0, total_dur*0.07)/step), int(min(25.0, total_dur*0.05)/step)
    start_lim = skip_start if (len(energies) - skip_start - skip_end) > win_bins else 0
    end_lim = len(energies) - skip_end - win_bins if start_lim > 0 else len(energies) - win_bins

    sorted_e = sorted(energies[start_lim:end_lim + win_bins])
    n_e = max(1, len(sorted_e))
    med = sorted_e[n_e // 2] or 1.0
    p25 = sorted_e[n_e // 4] or 1.0
    p85 = sorted_e[int(n_e * 0.85)] or (med * 1.6)

    scored, stride, hook_bins = [], max(4, int(3.0 / step)), int(3.0 / step)
    for idx in range(start_lim, max(start_lim + 1, end_lim), stride):
        if idx + win_bins > len(energies):
            continue
        seg = energies[idx:idx + win_bins]
        open3, mid, tail = seg[:hook_bins], seg[hook_bins:int(len(seg)*0.65)], seg[int(len(seg)*0.60):]
        mean_e = sum(seg) / len(seg)
        open_mean = sum(open3) / max(1, len(open3))
        open_peak = max(open3) if open3 else 0.0
        open_quiet = sum(1 for e in open3 if e < p25)

        max_dead, cur_dead = 0, 0
        for e in seg:
            cur_dead = (cur_dead + 1) if e < p25 else 0
            if cur_dead > max_dead:
                max_dead = cur_dead

        bursts = sum(1 for e in seg if e > p85)
        tail_peak = max(tail) if tail else mean_e
        tail_peak_rel = tail.index(tail_peak) if tail else 0
        pre_mean = (sum(mid) / max(1, len(mid))) or 1.0
        tail_jump = tail_peak / pre_mean
        std_e = math.sqrt(sum((e - mean_e)**2 for e in seg) / len(seg))
        quiet_ratio = sum(1 for e in seg if e < p25) / len(seg)

        if clip_type in ("viral_hook", "teaser_hook"):
            dead_pen = 3.5 if max_dead >= 10 else (1.5 if max_dead >= 6 else 0.0)
            score = ((open_mean/med)*3.6 + (open_peak/med)*2.0 - open_quiet*0.9) + ((tail_peak/med)*3.0 + (bursts/len(seg))*12.0 + (std_e/med)*2.0) - dead_pen
        elif clip_type == "comedy":
            score = (bursts/len(seg))*18.0 + (mean_e/med)*2.8 + (open_mean/med)*2.0 + (std_e/med)*2.0
        elif clip_type == "punchline":
            score = tail_jump*4.5 + (open_mean/med)*2.0 + (tail_peak/med)*1.5
        else:
            score = (sum(1 for e in seg if p25 <= e <= p85)/len(seg))*5.0 + quiet_ratio*2.0 + (open_mean/med)*1.5 - (bursts/len(seg))*6.0

        st = max(0.0, snap_to_cut(idx * step, cuts))
        if clip_type in ("viral_hook", "teaser_hook") and plen <= 56.0:
            en_target = min(total_dur, max(st + 28.0, min(st + plen, st + (int(len(seg)*0.60) + tail_peak_rel)*step + 2.2)))
        else:
            en_target = min(total_dur, st + plen)
        en = min(total_dur, max(st + 20.0, snap_to_cut(en_target, cuts)))

        teaser_start = None
        if clip_type == "teaser_hook":
            c_lo, c_hi = int(len(seg)*0.35), max(int(len(seg)*0.35) + 1, len(seg) - 12)
            best_c, best_ct = -1.0, st + 10.0
            for ci in range(c_lo, c_hi):
                c_val = sum(seg[ci:ci+10]) / 10.0
                if c_val > best_c:
                    best_c, best_ct = c_val, st + ci*step
            teaser_start = min(max(st + 4.0, best_ct), max(st + 4.0, en - 3.0))

        scored.append((score, st, en, teaser_start))

    scored.sort(key=lambda x: x[0], reverse=True)
    pool, min_gap = [], max(20.0, plen * 0.72)
    for sc, st, en, ts in scored:
        if all(abs(st - cst) >= min_gap for _, cst, _, _ in pool):
            pool.append((sc, st, en, ts))

    if dynamic_only and len(pool) > 3:
        sc_vals = [x[0] for x in pool]
        mean_sc = sum(sc_vals) / len(sc_vals)
        std_sc = math.sqrt(sum((v - mean_sc)**2 for v in sc_vals) / len(sc_vals))
        filtered = [x for x in pool if x[0] >= mean_sc + 0.20*std_sc] or pool[:3]
        chosen = filtered[:max_cnt]
    else:
        chosen = pool[:max_cnt]

    chosen.sort(key=lambda x: x[1])
    print(f"=== LOCAL FALLBACK ENGINE SELECTED {len(chosen)} CLIPS ===")
    return [(st, en, ts) for _, st, en, ts in chosen]

def fallback_caption(clip_type, used_set, idx):
    pools = {
        "teaser_hook": ["End me jo hua vishwas nahi hoga 🤯🔥", "Last 5 sec miss mat karna 💀🔥", "Dekho aakhir me kya scene bana 😱🤣"],
        "viral_hook": ["Yeh scene dekh kar hasi nahi rukegi 😂🔥", "End tak dekho asli maza wahi hai 💀😂", "Is reaction ka koi jawab nahi 🤣🔥"],
        "comedy": ["Hasi rok ke dikhao is scene me 😂🔥", "Dialogue sun kar pet dard ho jayega 🤣😭", "Non-stop comedy scene miss mat karna 💀😂"],
        "punchline": ["Last dialogue ne game over kar diya 💀🔥", "Wait for the savage reply 🤯😂", "Aakhiri 5 second sabse khatarnak hai 🔥😂"],
        "serious": ["Yeh baat har kisi ko sunni chahiye 🥺❤️", "Kuch baatein seedha dil pe lagti hai ❤️😔", "Aaj tak ka sabse real dialogue 💯🔥"],
        "sequential": [f"Part {idx} — Asli twist ab aayega 🤯🔥", f"Part {idx} — Aage jo hua dekho 😱💀"],
    }
    for c in pools.get(clip_type, pools["viral_hook"]):
        if c not in used_set:
            used_set.add(c)
            return c
    fb = f"Part {idx} — Wait for the end 😂🔥"
    used_set.add(fb)
    return fb

def find_font(paths):
    for p in paths:
        if os.path.isfile(p) and os.path.getsize(p) > 10000:
            return p
    return None

def is_emoji_base(cp):
    return (0x1F300 <= cp <= 0x1FAFF) or (0x2600 <= cp <= 0x27BF) or (0x1F1E6 <= cp <= 0x1F1FF) or cp in (0x231A, 0x231B, 0x23E9, 0x23EA, 0x23F0, 0x23F3, 0x25FD, 0x25FE, 0x2B50, 0x2B55, 0x3030, 0x303D, 0x3297, 0x3299)

def tokenize_text_and_emojis(text):
    tokens, i, n = [], 0, len(text)
    while i < n:
        ch, cp = text[i], ord(text[i])
        if is_emoji_base(cp):
            cluster = ch
            i += 1
            if 0x1F1E6 <= cp <= 0x1F1FF and i < n and 0x1F1E6 <= ord(text[i]) <= 0x1F1FF:
                cluster += text[i]
                i += 1
            while i < n:
                ncp = ord(text[i])
                if ncp in (0xFE0F, 0xFE0E) or (0x1F3FB <= ncp <= 0x1F3FF):
                    cluster += text[i]
                    i += 1
                elif ncp == 0x200D and i + 1 < n:
                    cluster += text[i] + text[i + 1]
                    i += 2
                else:
                    break
            tokens.append(("emoji", cluster))
        elif cp in (0xFE0F, 0xFE0E, 0x200D):
            i += 1
        else:
            tokens.append(("text", ch))
            i += 1
    return tokens

def fetch_emoji_png(cluster, style):
    cps = [f"{ord(c):x}" for c in cluster]
    full_hex = "-".join(cps)
    no_fe0f = "-".join(h for h in cps if h != "fe0f")
    cands = [full_hex] + ([no_fe0f] if no_fe0f and no_fe0f != full_hex else [])
    pkg = "emoji-datasource-apple@16.0.0/img/apple/64" if style == "ios" else "emoji-datasource-google@16.0.0/img/google/64"
    for hx in cands:
        local = os.path.join(EMOJI_CACHE, f"{style}_{hx}.png")
        if os.path.isfile(local) and os.path.getsize(local) > 200:
            try:
                return Image.open(local).convert("RGBA")
            except Exception:
                pass
        try:
            req = urllib.request.Request(f"https://cdn.jsdelivr.net/npm/{pkg}/{hx}.png", headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = resp.read()
                if len(data) > 200:
                    open(local, "wb").write(data)
                    return Image.open(local).convert("RGBA")
        except Exception:
            continue
    return None

def make_overlay_png(out_png, W, H, box_y, box_h, caption, watermark, emoji_style):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    sc = W / 720.0
    fs = int(round(42 * sc))
    tp = find_font(["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"])
    tf = ImageFont.truetype(tp, fs) if tp else ImageFont.load_default()
    noto_p = find_font(["/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"])
    noto_f = ImageFont.truetype(noto_p, 109) if noto_p else None

    def draw_mixed(text, cx, yb, fnt, fsize, fill_rgba, shadow_rgba):
        tokens = tokenize_text_and_emojis(text)
        parts, tw = [], 0
        for kind, val in tokens:
            if kind == "emoji":
                eimg = fetch_emoji_png(val, emoji_style)
                if eimg is not None:
                    bb = eimg.getbbox()
                    if bb:
                        eimg = eimg.crop(bb)
                    nh = int(round(fsize * 1.12))
                    nw = max(1, int(round(eimg.width * nh / max(1, eimg.height))))
                    parts.append(("img", eimg.resize((nw, nh), Image.LANCZOS), nw))
                    tw += nw + 4
                    continue
                elif noto_f:
                    try:
                        tmp = Image.new("RGBA", (180, 180), (0, 0, 0, 0))
                        ImageDraw.Draw(tmp).text((10, 10), val[0], font=noto_f, embedded_color=True)
                        bb = tmp.getbbox()
                        if bb:
                            cr = tmp.crop(bb)
                            nh = int(round(fsize * 1.05))
                            nw = max(1, int(round(cr.width * nh / max(1, cr.height))))
                            parts.append(("img", cr.resize((nw, nh), Image.LANCZOS), nw))
                            tw += nw + 4
                            continue
                    except Exception:
                        pass
            bb = draw.textbbox((0, 0), val, font=fnt)
            w = max(0, bb[2] - bb[0])
            parts.append(("txt", val, w))
            tw += w
        x = int(cx - tw / 2)
        for k, v, w in parts:
            if k == "img":
                img.alpha_composite(v, (x, int(yb - v.height + fsize * 0.14)))
                x += w + 4
            else:
                if shadow_rgba:
                    draw.text((x + 2, yb - fsize + 2), v, font=fnt, fill=shadow_rgba)
                draw.text((x, yb - fsize), v, font=fnt, fill=fill_rgba)
                x += w

    if caption.strip():
        lines, cur = [], ""
        for w in caption.strip().split():
            t = (cur + " " + w).strip()
            if len(t) > 25 and cur:
                lines.append(cur)
                cur = w
            else:
                cur = t
        if cur:
            lines.append(cur)
        lh = int(round(fs * 1.32))
        by = max(lh * len(lines) + 20, box_y - int(round(28 * sc)))
        for idx, line in enumerate(lines):
            draw_mixed(line, W // 2, by - (len(lines) - 1 - idx) * lh, tf, fs, (255, 255, 255, 255), (0, 0, 0, 210))

    if watermark.strip():
        wm_fs = int(round(30 * sc))
        wf = ImageFont.truetype(tp, wm_fs) if tp else ImageFont.load_default()
        wy = min(H - 45, box_y + box_h + int(round(38 * sc)))
        draw_mixed(watermark.strip(), W // 2, wy, wf, wm_fs, (255, 255, 255, 165), (0, 0, 0, 120))

    img.save(out_png)

def render_clip(src, vw, vh, has_audio, idx, st, en, teaser_st, caption, watermark, emoji_style, aspect_raw, face_zoom_raw, tag):
    dur = max(1.0, en - st)
    res_h = "540" if "540" in aspect_raw else ("1080" if "1080" in aspect_raw else "720")
    W, H = {"540": (540, 960), "720": (720, 1280), "1080": (1080, 1920)}[res_h]
    face_fix = 0.75 if "0.75" in face_zoom_raw else (1.0 if "1.0" in face_zoom_raw else 0.84)
    zoom = 1.4 if "1.4" in face_zoom_raw else (1.25 if "1.25" in face_zoom_raw else 1.0)
    eff_ar = (vw / max(1, vh)) * face_fix

    if aspect_raw.startswith("1:1"):
        box_h = W
    elif aspect_raw.startswith("4:3"):
        box_h = int(round(W * 0.75))
    elif aspect_raw.startswith("9:16"):
        box_h = H
    else:
        box_h = min(H, int(round(W / max(0.2, eff_ar))))
    box_h -= box_h % 2
    box_y = (H - box_h) // 2

    if eff_ar > (W / max(1, box_h)):
        bh, bw = box_h, box_h * eff_ar
    else:
        bw, bh = W, W / max(0.2, eff_ar)

    grade = "eq=contrast=1.06:saturation=1.12:brightness=0.01,unsharp=3:3:0.35:3:3:0.0"

    def scale_crop_chain(z_val):
        dw = max(W, int(round(bw * z_val)))
        dh = max(box_h, int(round(bh * z_val)))
        dw += dw % 2
        dh += dh % 2
        cx, cy = max(0, (dw - W) // 2), max(0, (dh - box_h) // 2)
        return f"scale={dw}:{dh}:flags=lanczos,crop={W}:{box_h}:{cx}:{cy},{grade},pad={W}:{H}:0:{box_y}:black,setsar=1"

    base_chain = scale_crop_chain(zoom)
    out_mp4 = os.path.join(OUT_DIR, f"{tag}_{idx:02d}.mp4")
    use_ov = bool(caption.strip() or watermark.strip())
    ov = f"ov_{idx}.png"
    if use_ov:
        make_overlay_png(ov, W, H, box_y, box_h, caption, watermark, emoji_style)

    fade_out_t = max(0.2, dur - 0.25)
    audio_fx = f"loudnorm=I=-14:TP=-1.5:LRA=11,aresample=44100,afade=t=in:d=0.15,afade=t=out:st={fade_out_t:.2f}:d=0.20"

    if teaser_st is not None and has_audio:
        t_chain = scale_crop_chain(min(1.6, zoom * 1.10))
        tot_out = max(1.0, dur + 2.5 - 0.25)
        cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{teaser_st:.3f}", "-t", "2.5", "-i", src, "-ss", f"{st:.3f}", "-t", f"{dur:.3f}", "-i", src]
        fc_parts = [
            f"[0:v]{t_chain},fps=30,setpts=PTS-STARTPTS[v0]",
            "[0:a]aresample=async=1,asetpts=PTS-STARTPTS[a0]",
            f"[1:v]{base_chain},fps=30,setpts=PTS-STARTPTS[v1]",
            "[1:a]aresample=async=1,asetpts=PTS-STARTPTS[a1]",
            "[v0][a0][v1][a1]concat=n=2:v=1:a=1[vc][ac_raw]",
            f"[ac_raw]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=44100,afade=t=in:d=0.15,afade=t=out:st={tot_out:.2f}:d=0.20[ac]"
        ]
        if use_ov:
            cmd += ["-i", ov]
            fc_parts.append("[vc][2:v]overlay=0:0:format=auto,format=yuv420p[vout]")
        else:
            fc_parts.append("[vc]format=yuv420p[vout]")
        cmd += ["-filter_complex", ";".join(fc_parts), "-map", "[vout]", "-map", "[ac]"]
    else:
        cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{st:.3f}", "-t", f"{dur:.3f}", "-i", src]
        if use_ov:
            fc = f"[0:v]{base_chain}[bg];[bg][1:v]overlay=0:0:format=auto,format=yuv420p[vout]"
            if has_audio:
                fc += f";[0:a]{audio_fx}[aout]"
                cmd += ["-i", ov, "-filter_complex", fc, "-map", "[vout]", "-map", "[aout]"]
            else:
                cmd += ["-i", ov, "-filter_complex", fc, "-map", "[vout]"]
        else:
            cmd += ["-vf", f"{base_chain},format=yuv420p", "-map", "0:v:0"]
            if has_audio:
                cmd += ["-af", audio_fx, "-map", "0:a:0"]

    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-threads", "0", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", out_mp4]
    subprocess.run(cmd, check=True)
    if use_ov and os.path.isfile(ov):
        os.remove(ov)
    print(f"Done: {out_mp4} ({fmt_ts(st)} -> {fmt_ts(en)}) | Caption: {caption}")

def main():
    url = os.environ["VIDEO_URL"]
    ctype = os.environ.get("CLIP_TYPE", "viral_hook").strip().lower()
    clen = os.environ.get("CLIP_LENGTH", "auto (35-55s)").strip().lower()
    craw = os.environ.get("CLIP_COUNT", "best hooks only").strip().lower()
    clips_raw = os.environ.get("CLIPS", "")
    cap_def = os.environ.get("CAPTION", "auto").strip()
    wm = os.environ.get("WATERMARK", "")
    em_style = os.environ.get("EMOJI_STYLE", "ios").strip().lower()
    am = os.environ.get("ASPECT_MODE", "1:1")
    fz = os.environ.get("FACE_ZOOM", "0.84 (Default)")

    src = download_source(url)
    vw, vh, total_dur, has_audio = probe_info(src)
    dur_map = {"30 sec": 30.0, "45 sec": 45.0, "1 min": 60.0, "2 min": 120.0}
    auto_cap_mode = cap_def.lower() in ("", "auto")
    no_cap_mode = cap_def.lower() in ("off", "none")

    jobs = []
    if ctype == "manual":
        for i, item in enumerate([x.strip() for x in clips_raw.split(";") if x.strip()], 1):
            p = [s.strip() for s in item.split("|", 1)]
            cap = p[1].replace("{part}", str(i)) if len(p) > 1 else ("__AUTO__" if auto_cap_mode else ("" if no_cap_mode else cap_def.replace("{part}", str(i))))
            t0, t1 = p[0].split("-", 1)
            jobs.append((parse_ts(t0), parse_ts(t1), None, cap))
    elif ctype in ("viral_hook", "teaser_hook", "comedy", "punchline", "serious"):
        dynamic_only = craw in ("best hooks only", "all")
        max_cnt = 30 if dynamic_only else max(1, min(30, int(re.sub(r"\D", "", craw) or "15")))
        plen = dur_map.get(clen, 45.0)

        ai_picked = ai_analyze_episode_audio(src, total_dur, ctype, plen, max_cnt, dynamic_only) if has_audio else None
        if ai_picked:
            for i, (st, en, ts, ai_cap) in enumerate(ai_picked, 1):
                cap = ai_cap if (auto_cap_mode and ai_cap) else ("__AUTO__" if auto_cap_mode else ("" if no_cap_mode else cap_def.replace("{part}", str(i))))
                jobs.append((st, en, ts, cap))
        else:
            energies = analyze_audio(src, step=0.25)
            cuts = detect_scene_cuts(src)
            picked = select_smart_clips_local(energies, cuts, total_dur, ctype, plen, max_cnt, dynamic_only)
            for i, (st, en, ts) in enumerate(picked, 1):
                cap = "__AUTO__" if auto_cap_mode else ("" if no_cap_mode else cap_def.replace("{part}", str(i)))
                jobs.append((st, en, ts, cap))
    else:
        if clen in dur_map:
            plen = dur_map[clen]
            max_cnt = 999 if craw in ("all", "best hooks only") else max(1, min(30, int(re.sub(r"\D", "", craw) or "20")))
            for i in range(max_cnt):
                st = i * plen
                if st >= total_dur - 2.0:
                    break
                en = min(total_dur, st + plen)
                if (en - st) < 2.0 and i > 0:
                    break
                cap = "__AUTO__" if auto_cap_mode else ("" if no_cap_mode else cap_def.replace("{part}", str(i + 1)))
                jobs.append((st, en, None, cap))
        else:
            cnt = 20 if craw in ("all", "best hooks only") else max(1, min(30, int(re.sub(r"\D", "", craw) or "20")))
            plen = total_dur / cnt
            for i in range(cnt):
                cap = "__AUTO__" if auto_cap_mode else ("" if no_cap_mode else cap_def.replace("{part}", str(i + 1)))
                jobs.append((i*plen, total_dur if i == cnt - 1 else (i + 1)*plen, None, cap))

    tag = ctype if ctype in ("viral_hook", "teaser_hook", "comedy", "punchline", "serious") else "part"
    used_hooks = set()
    for i, (st, en, ts, cap) in enumerate(jobs, 1):
        if cap == "__AUTO__":
            ai_c = ai_caption_from_clip_audio(src, st, en, ctype, used_hooks) if has_audio else None
            if ai_c and ai_c not in used_hooks:
                cap = ai_c
                used_hooks.add(cap)
            else:
                cap = fallback_caption(ctype, used_hooks, i)
        else:
            used_hooks.add(cap)
        render_clip(src, vw, vh, has_audio, i, st, en, ts, cap, wm, em_style, am, fz, tag)

if __name__ == "__main__":
    main()
