import os, re, json, math, array, subprocess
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

def analyze_audio_energies(src, step=0.5):
    sr = 8000
    p = subprocess.run([
        "ffmpeg", "-v", "error", "-i", src, "-vn",
        "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"
    ], capture_output=True)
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
        rms = math.sqrt(sum(s * s for s in chunk) / len(chunk))
        energies.append(rms)
    return energies

def select_smart_clips(src, total_dur, clip_type, plen, cnt):
    energies = analyze_audio_energies(src, step=0.5)
    step = 0.5
    win_bins = max(4, int(round(plen / step)))
    if len(energies) <= win_bins:
        return [(0.0, total_dur)]

    sorted_e = sorted(energies)
    med = sorted_e[len(sorted_e) // 2] or 1.0
    p25 = sorted_e[len(sorted_e) // 4] or 1.0
    p80 = sorted_e[int(len(sorted_e) * 0.80)] or (med * 1.5)

    scored = []
    stride = max(2, win_bins // 4)
    for idx in range(0, len(energies) - win_bins + 1, stride):
        seg = energies[idx:idx + win_bins]
        mean_e = sum(seg) / len(seg)
        peak_e = max(seg)
        bursts = sum(1 for e in seg if e > p80)
        quiet = sum(1 for e in seg if e < p25)
        var_e = sum((e - mean_e) ** 2 for e in seg) / len(seg)
        std_e = math.sqrt(var_e)

        if clip_type == "comedy":
            score = (bursts * 2.5) + (mean_e / med) * 3.0 + (std_e / med) * 2.0
        elif clip_type == "punchline":
            split_pt = int(len(seg) * 0.6)
            pre = seg[:split_pt]
            post = seg[split_pt:]
            pre_mean = (sum(pre) / max(1, len(pre))) or 1.0
            post_peak = max(post) if post else pre_mean
            has_dip = 1.4 if any(e < med * 0.85 for e in seg[max(1, split_pt - 3):split_pt + 2]) else 0.8
            score = (post_peak / pre_mean) * 4.0 * has_dip + (peak_e / med)
        else:
            speech_bins = sum(1 for e in seg if p25 <= e <= p80)
            score = (speech_bins / len(seg)) * 5.0 + (quiet / len(seg)) * 3.0 - (bursts / len(seg)) * 4.0

        st = idx * step
        en = min(total_dur, st + plen)
        scored.append((score, st, en))

    scored.sort(key=lambda x: x[0], reverse=True)
    chosen = []
    min_gap = plen * 0.65
    for sc, st, en in scored:
        if all(abs(st - cst) >= min_gap for cst, _ in chosen):
            chosen.append((st, en))
            if len(chosen) >= cnt:
                break

    chosen.sort(key=lambda x: x[0])
    return chosen

def find_font(paths):
    for p in paths:
        if os.path.isfile(p) and os.path.getsize(p) > 10000:
            return p
    return None

def is_emoji(ch):
    cp = ord(ch)
    return (0x1F300 <= cp <= 0x1FAFF) or (0x2600 <= cp <= 0x27BF) or cp in (0xFE0F, 0x200D)

def load_emoji_font(style, fallback_fs):
    ios_paths = ["ios_emoji.ttf", "emoji.ttf", "/usr/share/fonts/truetype/apple/AppleColorEmoji.ttf"]
    and_paths = ["/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"]
    paths = (ios_paths + and_paths) if style == "ios" else (and_paths + ios_paths)
    ep = find_font(paths)
    if not ep:
        return None
    for sz in (160, 109, 96, 128, 64, 48, fallback_fs):
        try:
            return ImageFont.truetype(ep, sz)
        except Exception:
            pass
    return None

def make_overlay_png(out_png, W, H, box_y, box_h, caption, watermark, emoji_style):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    sc = W / 720.0
    fs = int(round(42 * sc))
    tp = find_font(["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"])
    tf = ImageFont.truetype(tp, fs) if tp else ImageFont.load_default()
    ef = load_emoji_font(emoji_style, fs)

    def draw_mixed(text, cx, yb, fnt, fsize, fill_rgba, shadow_rgba):
        parts, tw = [], 0
        for ch in text:
            if ch in ("\ufe0f", "\u200d"):
                continue
            if is_emoji(ch) and ef:
                try:
                    tmp = Image.new("RGBA", (220, 220), (0, 0, 0, 0))
                    ImageDraw.Draw(tmp).text((15, 15), ch, font=ef, embedded_color=True)
                    bb = tmp.getbbox()
                    if bb:
                        cr = tmp.crop(bb)
                        nh = int(round(fsize * 1.08))
                        nw = max(1, int(round(cr.width * nh / max(1, cr.height))))
                        parts.append(("img", cr.resize((nw, nh), Image.LANCZOS), nw))
                        tw += nw + 4
                        continue
                except Exception:
                    pass
            bb = draw.textbbox((0, 0), ch, font=fnt)
            w = max(0, bb[2] - bb[0])
            parts.append(("txt", ch, w))
            tw += w
        x = int(cx - tw / 2)
        for k, v, w in parts:
            if k == "img":
                img.alpha_composite(v, (x, int(yb - v.height + fsize * 0.1)))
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
            draw_mixed(line, W // 2, by - (len(lines) - 1 - idx) * lh, tf, fs, (255, 255, 255, 255), (0, 0, 0, 180))

    if watermark.strip():
        wm_fs = int(round(30 * sc))
        wf = ImageFont.truetype(tp, wm_fs) if tp else ImageFont.load_default()
        wy = min(H - 45, box_y + box_h + int(round(38 * sc)))
        draw_mixed(watermark.strip(), W // 2, wy, wf, wm_fs, (255, 255, 255, 165), (0, 0, 0, 120))

    img.save(out_png)

def render_clip(src, vw, vh, idx, st, en, caption, watermark, emoji_style, aspect_raw, face_zoom_raw, tag):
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

    dw = max(W, int(round(bw * zoom)))
    dh = max(box_h, int(round(bh * zoom)))
    dw += dw % 2
    dh += dh % 2
    cx, cy = max(0, (dw - W) // 2), max(0, (dh - box_h) // 2)

    out_mp4 = os.path.join(OUT_DIR, f"{tag}_{idx:02d}.mp4")
    use_ov = bool(caption.strip() or watermark.strip())
    cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{st:.3f}", "-t", f"{dur:.3f}", "-i", src]

    if use_ov:
        ov = f"ov_{idx}.png"
        make_overlay_png(ov, W, H, box_y, box_h, caption, watermark, emoji_style)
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
    ctype = os.environ.get("CLIP_TYPE", "comedy").strip().lower()
    clen = os.environ.get("CLIP_LENGTH", "1 min").strip().lower()
    craw = os.environ.get("CLIP_COUNT", "20").strip().lower()
    clips_raw = os.environ.get("CLIPS", "")
    cap_def = os.environ.get("CAPTION", "")
    wm = os.environ.get("WATERMARK", "")
    em_style = os.environ.get("EMOJI_STYLE", "ios").strip().lower()
    am = os.environ.get("ASPECT_MODE", "1:1")
    fz = os.environ.get("FACE_ZOOM", "0.84 (Default)")

    src = download_source(url)
    vw, vh, total_dur = probe_info(src)
    dur_map = {"30 sec": 30.0, "45 sec": 45.0, "1 min": 60.0, "2 min": 120.0}
    jobs = []

    if ctype == "manual":
        for i, item in enumerate([x.strip() for x in clips_raw.split(";") if x.strip()], 1):
            p = [s.strip() for s in item.split("|", 1)]
            cap = (p[1] if len(p) > 1 else cap_def).replace("{part}", str(i))
            t0, t1 = p[0].split("-", 1)
            jobs.append((parse_ts(t0), parse_ts(t1), cap))
    elif ctype in ("comedy", "serious", "punchline"):
        cnt = 15 if craw == "all" else max(1, min(30, int(re.sub(r"\D", "", craw) or "20")))
        plen = dur_map.get(clen, max(20.0, min(60.0, total_dur / cnt)))
        picked = select_smart_clips(src, total_dur, ctype, plen, cnt)
        for i, (st, en) in enumerate(picked, 1):
            jobs.append((st, en, cap_def.replace("{part}", str(i))))
    else:
        if clen in dur_map:
            plen = dur_map[clen]
            max_cnt = 999 if craw == "all" else max(1, min(30, int(re.sub(r"\D", "", craw) or "20")))
            for i in range(max_cnt):
                st = i * plen
                if st >= total_dur - 2.0:
                    break
                en = min(total_dur, st + plen)
                if (en - st) < 2.0 and i > 0:
                    break
                jobs.append((st, en, cap_def.replace("{part}", str(i + 1))))
        else:
            cnt = 20 if craw == "all" else max(1, min(30, int(re.sub(r"\D", "", craw) or "20")))
            plen = total_dur / cnt
            for i in range(cnt):
                jobs.append((i * plen, total_dur if i == cnt - 1 else (i + 1) * plen, cap_def.replace("{part}", str(i + 1))))

    tag = ctype if ctype in ("comedy", "serious", "punchline") else "part"
    for i, (st, en, cap) in enumerate(jobs, 1):
        render_clip(src, vw, vh, i, st, en, cap, wm, em_style, am, fz, tag)

if __name__ == "__main__":
    main()
