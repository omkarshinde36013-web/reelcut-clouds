import os, re, json, subprocess
from PIL import Image, ImageDraw, ImageFont

OUT_DIR = "exports"
os.makedirs(OUT_DIR, exist_ok=True)

def parse_ts(t):
    t = str(t).strip()
    if t.replace(".", "", 1).isdigit():
        return float(t)
    p = [float(x) for x in t.split(":")]
    return p[0] * 3600 + p[1] * 60 + p[2] if len(p) == 3 else (p[0] * 60 + p[1] if len(p) == 2 else p[0])

def download_source(url):
    out, url = "source.mp4", url.strip()
    if os.path.isfile(out):
        os.remove(out)
    if "drive.google.com" in url:
        subprocess.run(["gdown", "--fuzzy", "-O", out, url], check=True)
    elif "youtu.be" in url or "youtube.com" in url:
        ck = os.environ.get("YT_COOKIES", "").strip()
        cargs = []
        if ck:
            open("cookies.txt", "w", encoding="utf-8").write(ck)
            cargs = ["--cookies", "cookies.txt"]
        cmd = [
            "yt-dlp", "--no-playlist", "--no-warnings",
            "-f", "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
            "--merge-output-format", "mp4", *cargs, "-o", out, url
        ]
        if subprocess.run(cmd).returncode != 0 or not os.path.isfile(out):
            subprocess.run(["yt-dlp", "--no-playlist", "--no-warnings", "-f", "best[ext=mp4]/best", *cargs, "-o", out, url], check=True)
    else:
        subprocess.run(["curl", "-fsSL", "-L", "-o", out, url], check=True)
    if not os.path.isfile(out) or os.path.getsize(out) < 50000:
        raise RuntimeError("Video download failed.")
    return out

def probe_info(src):
    r = subprocess.run([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height:format=duration",
        "-of", "json", src
    ], capture_output=True, text=True, check=True)
    d = json.loads(r.stdout)
    st = d["streams"][0]
    dur = float(d.get("format", {}).get("duration") or st.get("duration") or 0)
    return int(st["width"]), int(st["height"]), dur

def find_font(paths):
    return next((p for p in paths if os.path.isfile(p)), None)

def is_emoji(ch):
    cp = ord(ch)
    return (0x1F300 <= cp <= 0x1FAFF) or (0x2600 <= cp <= 0x27BF) or cp in (0xFE0F, 0x200D)

def make_overlay_png(out_png, W, H, box_y, box_h, caption, watermark):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    sc = W / 720.0
    fs = int(round(42 * sc))
    tp = find_font(["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"])
    ep = find_font(["emoji.ttf", "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"])
    tf = ImageFont.truetype(tp, fs) if tp else ImageFont.load_default()
    ef = None
    if ep:
        for sz in (109, 128, fs):
            try:
                ef = ImageFont.truetype(ep, sz)
                break
            except Exception:
                pass

    def draw_line(line, cx, yb):
        parts, tw = [], 0
        for ch in line:
            if ch in ("\ufe0f", "\u200d"):
                continue
            if is_emoji(ch) and ef:
                try:
                    tmp = Image.new("RGBA", (180, 180), (0, 0, 0, 0))
                    ImageDraw.Draw(tmp).text((10, 10), ch, font=ef, embedded_color=True)
                    bb = tmp.getbbox()
                    if bb:
                        cr = tmp.crop(bb)
                        nh = int(round(fs * 1.05))
                        nw = max(1, int(round(cr.width * nh / max(1, cr.height))))
                        parts.append(("img", cr.resize((nw, nh), Image.LANCZOS), nw))
                        tw += nw + 4
                        continue
                except Exception:
                    pass
            bb = draw.textbbox((0, 0), ch, font=tf)
            w = max(0, bb[2] - bb[0])
            parts.append(("txt", ch, w))
            tw += w
        x = int(cx - tw / 2)
        for k, v, w in parts:
            if k == "img":
                img.alpha_composite(v, (x, int(yb - v.height)))
                x += w + 4
            else:
                draw.text((x + 2, yb - fs + 2), v, font=tf, fill=(0, 0, 0, 180))
                draw.text((x, yb - fs), v, font=tf, fill=(255, 255, 255, 255))
                x += w

    if caption.strip():
        lines, cur = [], ""
        for w in caption.strip().split():
            t = (cur + " " + w).strip()
            if len(t) > 26 and cur:
                lines.append(cur)
                cur = w
            else:
                cur = t
        if cur:
            lines.append(cur)
        lh = int(round(fs * 1.25))
        by = max(lh * len(lines) + 20, box_y - int(round(28 * sc)))
        for idx, line in enumerate(lines):
            draw_line(line, W // 2, by - (len(lines) - 1 - idx) * lh)

    if watermark.strip():
        wf = ImageFont.truetype(tp, int(round(28 * sc))) if tp else ImageFont.load_default()
        bb = draw.textbbox((0, 0), watermark.strip(), font=wf)
        wy = min(H - 50, box_y + box_h + int(round(28 * sc)))
        draw.text(((W - (bb[2] - bb[0])) // 2, wy), watermark.strip(), font=wf, fill=(255, 255, 255, 130))
    img.save(out_png)

def render_clip(src, vw, vh, idx, st, en, caption, watermark, aspect_mode, face_fix, zoom, res_h):
    dur = max(1.0, en - st)
    W, H = {"540": (540, 960), "720": (720, 1280), "1080": (1080, 1920)}.get(str(res_h), (720, 1280))
    eff_ar = (vw / max(1, vh)) * float(face_fix)

    if aspect_mode == "1:1":
        box_h = W
    elif aspect_mode == "4:3":
        box_h = int(round(W * 0.75))
    elif aspect_mode == "9:16":
        box_h = H
    else:
        box_h = min(H, int(round(W / max(0.2, eff_ar))))
    box_h -= box_h % 2
    box_y = (H - box_h) // 2

    if eff_ar > (W / max(1, box_h)):
        bh, bw = box_h, box_h * eff_ar
    else:
        bw, bh = W, W / max(0.2, eff_ar)

    z = max(1.0, float(zoom))
    dw = max(W, int(round(bw * z)))
    dh = max(box_h, int(round(bh * z)))
    dw += dw % 2
    dh += dh % 2
    cx, cy = max(0, (dw - W) // 2), max(0, (dh - box_h) // 2)

    out_mp4 = os.path.join(OUT_DIR, f"part_{idx:02d}.mp4")
    use_ov = bool(caption.strip() or watermark.strip())
    cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{st:.3f}", "-t", f"{dur:.3f}", "-i", src]

    if use_ov:
        ov = f"ov_{idx}.png"
        make_overlay_png(ov, W, H, box_y, box_h, caption, watermark)
        fc = f"[0:v]scale={dw}:{dh}:flags=lanczos,crop={W}:{box_h}:{cx}:{cy},pad={W}:{H}:0:{box_y}:black,setsar=1[bg];[bg][1:v]overlay=0:0:format=auto,format=yuv420p[vout]"
        cmd += ["-i", ov, "-filter_complex", fc, "-map", "[vout]", "-map", "0:a?"]
    else:
        vf = f"scale={dw}:{dh}:flags=lanczos,crop={W}:{box_h}:{cx}:{cy},pad={W}:{H}:0:{box_y}:black,setsar=1,format=yuv420p"
        cmd += ["-vf", vf, "-map", "0:v:0", "-map", "0:a?"]

    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-threads", "0", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", out_mp4]
    subprocess.run(cmd, check=True)
    if use_ov and os.path.isfile(ov):
        os.remove(ov)
    print(f"Done: {out_mp4} ({st:.1f}s -> {en:.1f}s)")

def main():
    url = os.environ["VIDEO_URL"]
    mode = os.environ.get("MODE", "split")
    clip_cnt = max(1, min(30, int(re.sub(r"\D", "", os.environ.get("CLIP_COUNT", "20")) or "20")))
    clips_raw = os.environ.get("CLIPS", "")
    cap_def = os.environ.get("CAPTION", "")
    wm = os.environ.get("WATERMARK", "")
    am = os.environ.get("ASPECT_MODE", "1:1")
    face_fix = float(os.environ.get("FACE_FIX", "0.84"))
    zoom = float(os.environ.get("ZOOM", "1.0"))
    res = os.environ.get("RESOLUTION", "720")

    src = download_source(url)
    vw, vh, total_dur = probe_info(src)
    jobs = []

    if mode == "split":
        plen = total_dur / clip_cnt
        for i in range(clip_cnt):
            jobs.append((i * plen, total_dur if i == clip_cnt - 1 else (i + 1) * plen, cap_def.replace("{part}", str(i + 1))))
    else:
        for i, item in enumerate([x.strip() for x in clips_raw.split(";") if x.strip()], 1):
            p = [s.strip() for s in item.split("|", 1)]
            cap = (p[1] if len(p) > 1 else cap_def).replace("{part}", str(i))
            t0, t1 = p[0].split("-", 1)
            jobs.append((parse_ts(t0), parse_ts(t1), cap))

    for i, (st, en, cap) in enumerate(jobs, 1):
        render_clip(src, vw, vh, i, st, en, cap, wm, am, face_fix, zoom, res)

if __name__ == "__main__":
    main()
