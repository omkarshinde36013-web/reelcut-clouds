import os, re, sys, math, array, subprocess, urllib.request
from PIL import Image, ImageDraw, ImageFont

OUT_DIR = "exports"
os.makedirs(OUT_DIR, exist_ok=True)

def parse_ts(t):
    t = str(t).strip()
    if t.replace(".", "", 1).isdigit():
        return float(t)
    parts = [float(x) for x in t.split(":")]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    return float(parts[0])

def download_source(url):
    out = "source.mp4"
    url = url.strip()
    if os.path.isfile(out):
        os.remove(out)

    if "drive.google.com" in url:
        m = re.search(r"/d/([a-zA-Z0-9_-]+)|[?&]id=([a-zA-Z0-9_-]+)", url)
        file_id = (m.group(1) or m.group(2)) if m else ""
        if not file_id:
            raise RuntimeError("Invalid Google Drive link format.")
        dl_url = f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"
        subprocess.run(["curl", "-fsSL", "-A", "Mozilla/5.0", dl_url, "-o", out], check=True)
    elif "youtu.be" in url or "youtube.com" in url:
        cookies_data = os.environ.get("YT_COOKIES", "").strip()
        cookie_args = []
        if cookies_data:
            with open("cookies.txt", "w", encoding="utf-8") as cf:
                cf.write(cookies_data)
            cookie_args = ["--cookies", "cookies.txt"]

        cmd = [
            "yt-dlp", "--no-playlist", "--no-warnings",
            "-f", "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b",
            "--merge-output-format", "mp4",
            *cookie_args,
            "-o", out, url
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            fb_cmd = [
                "yt-dlp", "--no-playlist", "--no-warnings",
                "-f", "best[ext=mp4]/best",
                *cookie_args,
                "-o", out, url
            ]
            subprocess.run(fb_cmd, check=True)
    else:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=180) as r, open(out, "wb") as f:
            while True:
                chunk = r.read(1024 * 1024)
                if not chunk:
                    break
                f.write(chunk)

    if not os.path.isfile(out) or os.path.getsize(out) < 50000:
        raise RuntimeError("Video download failed. Check Google Drive sharing is 'Anyone with the link' or YT_COOKIES / video availability.")
    return out

def probe_dims(path):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", path],
        capture_output=True, text=True
    )
    try:
        w, h = r.stdout.strip().splitlines()[0].split("x")
        return int(w), int(h)
    except Exception:
        return 1280, 720

def autofind_clips(video_path, count=5, clip_len=45):
    sr = 2000
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", video_path, "-vn", "-ac", "1", "-ar", str(sr),
         "-af", "highpass=f=200,lowpass=f=950", "-f", "s16le", "pipe:1"],
        capture_output=True, check=True
    )
    samples = array.array("h")
    samples.frombytes(proc.stdout[:len(proc.stdout) - (len(proc.stdout) % 2)])
    s_count = len(samples) // sr
    if s_count < clip_len:
        return [(0.0, float(max(2, s_count)), "")]

    rms = []
    for s in range(s_count):
        seg = samples[s * sr:(s + 1) * sr:4]
        rms.append(math.sqrt(sum(v * v for v in seg) / max(1, len(seg))) / 32768.0)

    prefix = [0.0]
    for v in rms:
        prefix.append(prefix[-1] + v)
    surp = []
    for i in range(s_count):
        lo, hi = max(0, i - 5), min(s_count, i + 6)
        avg = (prefix[hi] - prefix[lo]) / max(1, hi - lo)
        surp.append(max(0.0, rms[i] - avg * 1.05))

    intro = min(90, int(s_count * 0.045)) if s_count > 180 else 0
    outro = max(s_count - 75, int(s_count * 0.955)) if s_count > 180 else s_count

    cands = []
    for st in range(0, max(1, s_count - clip_len + 1)):
        sc = max(surp[st:st + clip_len]) * 0.6 + (sum(rms[st:st + clip_len]) / clip_len) * 0.4
        if st < intro or (st + clip_len // 2) > outro:
            sc *= 0.5
        cands.append((sc, st))
    cands.sort(reverse=True)

    picked = []
    min_gap = max(clip_len + 5, int(s_count / max(1, count * 1.8)))
    for gap in (min_gap, clip_len + 2):
        for sc, st in cands:
            if len(picked) >= count:
                break
            if all(abs(st - p) >= gap for p in picked):
                picked.append(st)
    return [(float(st), float(min(s_count, st + clip_len)), "") for st in sorted(picked)]

def load_font(path, size):
    if path and os.path.isfile(path):
        for sz in (size, 109, 96, 64, 48, 160):
            try:
                return ImageFont.truetype(path, sz), sz
            except Exception:
                continue
    for fb in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",):
        if os.path.isfile(fb):
            return ImageFont.truetype(fb, size), size
    return ImageFont.load_default(), size

def make_overlay_png(out_png, W, H, box_y, box_h, caption, watermark):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    scale = W / 720.0
    font_size = int(round(48 * scale))

    text_font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    emoji_font_path = "emoji.ttf" if os.path.isfile("emoji.ttf") else "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"

    t_font, _ = load_font(text_font_path, font_size)
    e_font, e_sz = load_font(emoji_font_path, font_size)

    def draw_mixed_line(text, center_x, y_bottom, fill=(255, 255, 255, 255)):
        chunks = re.findall(r'[\U00010000-\U0010ffff\u2600-\u27bf\ufe0f\u200d]+|[^\U00010000-\U0010ffff\u2600-\u27bf\ufe0f\u200d]+', text)
        parts = []
        total_w = 0
        for ch in chunks:
            is_emoji = bool(re.match(r'^[\U00010000-\U0010ffff\u2600-\u27bf]', ch))
            if is_emoji and os.path.isfile(emoji_font_path):
                tmp = Image.new("RGBA", (max(64, e_sz * 2 * len(ch)), max(64, e_sz * 2)), (0, 0, 0, 0))
                td = ImageDraw.Draw(tmp)
                try:
                    td.text((10, 10), ch, font=e_font, embedded_color=True)
                except Exception:
                    td.text((10, 10), ch, font=t_font, fill=fill)
                bbox = tmp.getbbox()
                if bbox:
                    crop = tmp.crop(bbox)
                    target_h = int(font_size * 1.05)
                    new_w = max(1, int(crop.width * (target_h / max(1, crop.height))))
                    crop = crop.resize((new_w, target_h), Image.Resampling.LANCZOS)
                    parts.append(("img", crop, new_w))
                    total_w += new_w + 4
            else:
                bb = draw.textbbox((0, 0), ch, font=t_font)
                w = max(0, bb[2] - bb[0])
                parts.append(("txt", ch, w))
                total_w += w

        x = int(center_x - total_w / 2)
        for kind, val, w in parts:
            if kind == "img":
                img.alpha_composite(val, (x, int(y_bottom - val.height)))
                x += w + 4
            else:
                draw.text((x + 2, y_bottom - font_size + 2), val, font=t_font, fill=(0, 0, 0, 210))
                draw.text((x, y_bottom - font_size), val, font=t_font, fill=fill)
                x += w

    if caption.strip():
        words = caption.strip().split()
        lines, cur = [], ""
        for w in words:
            test = (cur + " " + w).strip()
            if len(test) > 26 and cur:
                lines.append(cur)
                cur = w
            else:
                cur = test
        if cur:
            lines.append(cur)
        gap = int(round(28 * scale))
        line_h = int(round(font_size * 1.25))
                base_y = max(line_h * len(lines) + 20, box_y - gap)
        for idx, line in enumerate(lines):
            y = base_y - (len(lines) - 1 - idx) * line_h
            draw_mixed_line(line, W // 2, y)

    if watermark.strip():
        wm_font, _ = load_font(text_font_path, int(round(28 * scale)))
        bb = draw.textbbox((0, 0), watermark.strip(), font=wm_font)
        wm_w = bb[2] - bb[0]
        wm_y = min(H - 50, box_y + box_h + int(round(28 * scale)))
        draw.text(((W - wm_w) // 2, wm_y), watermark.strip(), font=wm_font, fill=(255, 255, 255, 130))

    img.save(out_png)

def render_clip(src, idx, start_s, end_s, caption, watermark, aspect_mode, aspect_fix, res_h):
    dur = max(1.0, end_s - start_s)
    res_map = {"540": (540, 960), "720": (720, 1280), "1080": (1080, 1920)}
    W, H = res_map.get(str(res_h), (720, 1280))
    vw, vh = probe_dims(src)
    eff_aspect = (vw / max(1, vh)) * float(aspect_fix)

    if aspect_mode == "1:1":
        box_h = W
    elif aspect_mode == "4:3":
        box_h = int(round(W * 0.75))
    else:
        box_h = int(round(W * max(0.45, min(1.25, 1.0 / max(0.2, eff_aspect)))))
    box_h -= box_h % 2
    box_y = (H - box_h) // 2

    if eff_aspect > (W / max(1, box_h)):
        draw_h, draw_w = box_h, int(round(box_h * eff_aspect))
    else:
        draw_w, draw_h = W, int(round(W / max(0.2, eff_aspect)))
    draw_w += draw_w % 2
    draw_h += draw_h % 2
    cx = max(0, (draw_w - W) // 2)
    cy = max(0, (draw_h - box_h) // 2)

    ov_png = f"ov_{idx}.png"
    make_overlay_png(ov_png, W, H, box_y, box_h, caption, watermark)

    out_mp4 = os.path.join(OUT_DIR, f"clip_{idx:02d}.mp4")
    fc = (
        f"[0:v]scale={draw_w}:{draw_h}:flags=lanczos,crop={W}:{box_h}:{cx}:{cy},"
        f"pad={W}:{H}:0:{box_y}:black,setsar=1[bg];"
        f"[bg][1:v]overlay=0:0:format=auto,format=yuv420p[vout]"
    )
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-ss", f"{start_s:.3f}", "-t", f"{dur:.3f}", "-i", src,
        "-i", ov_png,
        "-filter_complex", fc, "-map", "[vout]", "-map", "0:a?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-threads", "0",
        "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", out_mp4
    ]
    subprocess.run(cmd, check=True)
    os.remove(ov_png)
    print(f"Done: {out_mp4} ({start_s:.1f}s -> {end_s:.1f}s)")

def main():
    url = os.environ["VIDEO_URL"]
    mode = os.environ.get("MODE", "manual")
    clips_raw = os.environ.get("CLIPS", "")
    af_cfg = os.environ.get("AUTOFIND_CONFIG", "5x45")
    default_cap = os.environ.get("CAPTION", "")
    watermark = os.environ.get("WATERMARK", "")
    aspect_mode = os.environ.get("ASPECT_MODE", "1:1")
    face_fix = float(os.environ.get("FACE_FIX", "0.84"))
    res = os.environ.get("RESOLUTION", "720")

    src = download_source(url)
    jobs = []
    if mode == "autofind":
        m = re.match(r"(\d+)\s*[xX]\s*(\d+)", af_cfg.strip())
        cnt, ln = (int(m.group(1)), int(m.group(2))) if m else (5, 45)
        jobs = autofind_clips(src, cnt, ln)
    else:
        for item in [x.strip() for x in clips_raw.split(";") if x.strip()]:
            parts = [p.strip() for p in item.split("|", 1)]
            cap = parts[1] if len(parts) > 1 else default_cap
            t0, t1 = parts[0].split("-", 1)
            jobs.append((parse_ts(t0), parse_ts(t1), cap))

    for i, (st, en, cap) in enumerate(jobs, 1):
        render_clip(src, i, st, en, cap or default_cap, watermark, aspect_mode, face_fix, res)

if __name__ == "__main__":
    main()

