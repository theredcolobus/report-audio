import json, math, os, re, shutil, struct, subprocess, sys, time, wave
import datetime as dt
import urllib.request, urllib.error
from pathlib import Path
from email.utils import format_datetime
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent
PUBLIC, TMP, PREVIEW = ROOT / "public", ROOT / "tmp", ROOT / "preview"
EPS = PUBLIC / "episodes"
STATE, STATUS = ROOT / "episodes.json", ROOT / "status.json"
REPORTS_DB = "7b776829e16f444cb5dab6d20d248cca"
SAYITAS = "40d63939ae9a81c5a989e0e7d53fed63"
VOICE_URL = "http://127.0.0.1:8790/speak"
BASE = "https://verastudio.tailc4a326.ts.net:8792"
KEEP_DAYS, RATE, CHUNK = 56, 24000, 350
MONTHS = dict(Jan="January", Feb="February", Mar="March", Apr="April", Jun="June", Jul="July",
              Aug="August", Sept="September", Sep="September", Oct="October", Nov="November", Dec="December")
TEXT = {"paragraph", "bulleted_list_item", "numbered_list_item", "to_do", "toggle", "quote", "callout"}
HEAD = {"heading_1", "heading_2", "heading_3"}
PASS = {"column_list", "column", "synced_block"}
DAYS = dict(Mon="Monday", Tue="Tuesday", Tues="Tuesday", Wed="Wednesday", Thu="Thursday", Thur="Thursday",
            Thurs="Thursday", Fri="Friday", Sat="Saturday", Sun="Sunday")
_MON = "|".join(sorted(MONTHS, key=len, reverse=True))
MONRE = re.compile(r"\b(" + _MON + r")\b\.?(?=\s*\d)")
DAYRE = re.compile(r"\b(" + "|".join(sorted(DAYS, key=len, reverse=True)) + r")\b\.?(?=,?\s+(?:" + _MON + r")\b)")
STOP = re.compile(r"^(run notes|also on the shelves|proposed standing questions|standing questions|for the stack)\b", re.I)


def token():
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith("NOTION_TOKEN="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("REFUSED: no NOTION_TOKEN in .env")


TOKEN = token()


def now_iso():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def notion(method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    for attempt in range(4):
        req = urllib.request.Request("https://api.notion.com/v1" + path, data=data, method=method, headers={
            "Authorization": "Bearer " + TOKEN, "Notion-Version": "2022-06-28",
            "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                time.sleep(2 * (attempt + 1))
                continue
            raise RuntimeError(f"Notion {method} {path.split('?')[0]} -> {e.code}: "
                               f"{e.read()[:300].decode(errors='replace')}")
    raise RuntimeError(f"Notion {method} {path.split('?')[0]}: retries exhausted")


def children(bid):
    out, cur = [], None
    while True:
        q = "?page_size=100" + (f"&start_cursor={cur}" if cur else "")
        d = notion("GET", f"/blocks/{bid}/children{q}")
        out += d["results"]
        if not d.get("has_more"):
            return out
        cur = d["next_cursor"]


def rt(rich):
    return "".join(x.get("plain_text", "") for x in rich or [])


def clean(s):
    s = re.sub(r"https?://\S+", "", s)
    s = re.sub(r"\(\s*link\s*\)", "", s, flags=re.I)
    s = re.sub(r"\(\s*\)", "", s)
    s = DAYRE.sub(lambda mo: DAYS[mo.group(1)], s)
    s = MONRE.sub(lambda mo: MONTHS[mo.group(1)], s)
    s = s.replace("\u00b7", ", ").replace("\u00a0", " ")
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s+([,.;:!?])", r"\1", s)
    s = re.sub(r",(\s*,)+", ",", s).strip(" ,")
    if s and s[-1] not in ".!?\u2026:;\"'\u201d\u2019)":
        s += "."
    return s


def said(rich, skipped):
    out = []
    for x in rich or []:
        txt = x.get("plain_text", "")
        linked = x.get("href") or x.get("type") == "mention"
        if linked and txt.strip().strip("()").strip().lower() == "link":
            continue
        if x.get("type") == "mention" and txt.strip() == "Untitled":
            skipped["unreadable mention"] = skipped.get("unreadable mention", 0) + 1
        out.append(txt)
    return "".join(out)


def walk(blocks, segs, skipped):
    for b in blocks:
        t = b["type"]
        if t in HEAD:
            txt = clean(said(b[t]["rich_text"], skipped))
            if txt:
                segs.append(("chapter", txt))
        elif t in TEXT:
            txt = clean(said(b[t]["rich_text"], skipped))
            if txt:
                segs.append(("para", txt))
        elif t in PASS or t == "divider":
            pass
        else:
            skipped[t] = skipped.get(t, 0) + 1
            continue
        if b.get("has_children") and t != "divider":
            walk(children(b["id"]), segs, skipped)


def say_it_as():
    pairs, voices = [], {}
    for b in children(SAYITAS):
        if b["type"] != "table":
            continue
        rows = [[rt(c).strip() for c in row["table_row"]["cells"]] for row in children(b["id"])]
        if not rows or len(rows[0]) < 2:
            continue
        head = rows[0][0].lower()
        for cells in rows[1:]:
            a, v = cells[0], cells[1]
            if not (a and v):
                continue
            if head == "written":
                pairs.append((a, v))
            elif head == "report":
                voices[a.lower()] = v
    return pairs, voices


def subber(pairs):
    if not pairs:
        return lambda s, hits: s
    m = dict(pairs)
    pat = re.compile(r"(?<!\w)(" + "|".join(re.escape(w) for w in sorted(m, key=len, reverse=True)) + r")(?!\w)")

    def f(s, hits):
        def r(mo):
            hits[mo.group(1)] = hits.get(mo.group(1), 0) + 1
            return m[mo.group(1)]
        return pat.sub(r, s)
    return f


def spoken_title(t):
    t = t.replace(" \u2014 ", ". ")
    return re.sub(r"\b(" + "|".join(MONTHS) + r")\b\.?", lambda mo: MONTHS[mo.group(1)], t) + "."


def slug(title, date):
    head = title.split(" \u2014 ")[0]
    return date + "-" + re.sub(r"[^a-z0-9]+", "-", head.lower()).strip("-")


def chunks(text):
    out, cur = [], ""
    for s in re.split(r"(?<=[.!?\u2026])\s+", text):
        while len(s) > CHUNK:
            cut = max(s.rfind(", ", 0, CHUNK), s.rfind("; ", 0, CHUNK))
            if cut < 80:
                cut = s.rfind(" ", 0, CHUNK)
            if cut < 1:
                cut = CHUNK
            piece, s = s[:cut + 1].strip(), s[cut + 1:].strip()
            if cur:
                out.append(cur)
                cur = ""
            out.append(piece)
        if cur and len(cur) + 1 + len(s) > CHUNK:
            out.append(cur)
            cur = s
        else:
            cur = (cur + " " + s).strip()
    if cur:
        out.append(cur)
    return [c for c in out if c.strip()]


def parse(row):
    p = row["properties"]
    date = ((p["Date"]["date"] or {}).get("start") or row["created_time"])[:10]
    return dict(id=row["id"], title=rt(p["Read"]["title"]).strip(), date=date, created=row["created_time"],
                kind=(p["Kind"]["select"] or {}).get("name") or "Report")


def waiting(since, any_audio=False):
    conds = [{"property": "Date", "date": {"on_or_after": since}}]
    if not any_audio:
        conds.insert(0, {"property": "Audio", "url": {"is_empty": True}})
    body = {"filter": {"and": conds},
            "sorts": [{"timestamp": "created_time", "direction": "ascending"}], "page_size": 50}
    return notion("POST", f"/databases/{REPORTS_DB}/query", body)["results"]


def heard(r):
    top = children(r["id"])
    idx = [i for i, b in enumerate(top) if b["type"] == "divider"]
    if len(idx) >= 2:
        top, zone = top[idx[0] + 1:idx[1]], "between the first two dividers"
    elif r["kind"] == "Front Page":
        raise RuntimeError(f"found {len(idx)} divider(s); a Front Page needs 2 to bound the heard zone")
    else:
        if idx:
            top = top[idx[0] + 1:]
        zone = "to the end"
        for i, b in enumerate(top):
            if b["type"] in HEAD and STOP.match(rt(b[b["type"]]["rich_text"]).strip()):
                top, zone = top[:i], "up to heading: " + rt(b[b["type"]]["rich_text"]).strip()
                break
    segs, skipped = [], {}
    walk(top, segs, skipped)
    return segs, skipped, zone


def silence(sec):
    return b"\x00\x00" * int(RATE * sec)


def make_chime():
    out = bytearray()
    for i in range(int(RATE * 0.6)):
        t = i / RATE
        v = 0.18 * math.exp(-t * 6) * (math.sin(2 * math.pi * 880 * t) + 0.5 * math.sin(2 * math.pi * 1320 * t))
        out += struct.pack("<h", int(max(-1.0, min(1.0, v)) * 32767))
    return bytes(out)


CHIME = make_chime()


def speak(text, n, voice="reader"):
    raw, wav = TMP / f"{n:04d}.raw.wav", TMP / f"{n:04d}.wav"
    req = urllib.request.Request(VOICE_URL, method="POST", headers={"Content-Type": "application/json"},
                                 data=json.dumps({"text": text, "voice": voice, "format": "wav"}).encode())
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            raw.write_bytes(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"veraVOICE -> {e.code}: {e.read()[:200].decode(errors='replace')} "
                           f"(chunk {n}, {len(text)} chars)")
    except (TimeoutError, urllib.error.URLError) as e:
        raise RuntimeError(f"veraVOICE gave no answer: {e} (chunk {n}, {len(text)} chars, starts {text[:60]!r})")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(raw), "-ar", str(RATE), "-ac", "1",
                    "-c:a", "pcm_s16le", str(wav)], check=True)
    raw.unlink()
    with wave.open(str(wav)) as w:
        return w.readframes(w.getnframes())


def say(text, n, voice, depth=0):
    try:
        pcm = speak(text, n, voice)
    except RuntimeError as e:
        pcm, why = None, str(e)
    else:
        secs = len(pcm) / 2 / RATE
        why = None if secs <= max(10.0, len(text) * 0.25) else f"ran away: {secs:.0f}s of audio for {len(text)} chars"
    if why is None:
        return pcm
    parts = [s for s in re.split(r'(?<=[.!?\u2026])\s+|(?<=[.!?\u2026]["\u201d\u2019])\s+', text) if s.strip()]
    if depth >= 2 or len(parts) < 2:
        raise RuntimeError(f"{why} (chunk {n}, no smaller split; starts {text[:60]!r})")
    mid = len(parts) // 2
    halves = [" ".join(parts[:mid]), " ".join(parts[mid:])]
    print(f"chunk {n}: {why}; retrying in {len(halves)} parts", flush=True)
    return b"".join(say(h, n * 100 + depth * 10 + i + 1, voice, depth + 1) for i, h in enumerate(halves))


def ffesc(s):
    return re.sub(r"([=;#\\\n])", r"\\\1", s)


def render(r, spoken):
    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir()
    pcm, marks, n = bytearray(), [], 0
    for i, (kind, display, said) in enumerate(spoken):
        if kind == "chapter":
            if pcm:
                pcm.extend(silence(0.4) + CHIME + silence(0.4))
            marks.append((r["title"] if i == 0 else display, len(pcm) // 2))
        for c in chunks(said):
            n += 1
            pcm.extend(say(c, n, r.get("voice", "reader")) + silence(0.12))
        pcm.extend(silence(0.7 if kind == "chapter" else 0.35))
    full, meta = TMP / "full.wav", TMP / "meta.txt"
    with wave.open(str(full), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(bytes(pcm))
    total = len(pcm) // 2
    lines = [";FFMETADATA1", "title=" + ffesc(r["title"]), "artist=veraVOICE", "album=Front Page and Reports"]
    for i, (t, start) in enumerate(marks):
        end = marks[i + 1][1] if i + 1 < len(marks) else total
        lines += ["[CHAPTER]", f"TIMEBASE=1/{RATE}", f"START={start}", f"END={end}", "title=" + ffesc(t)]
    meta.write_text("\n".join(lines) + "\n")
    name = slug(r["title"], r["date"]) + r.get("vtag", "") + ".m4a"
    part = EPS / (name + ".part")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(full), "-f", "ffmetadata", "-i", str(meta),
                    "-map", "0:a", "-map_metadata", "1", "-map_chapters", "1", "-c:a", "aac", "-b:a", "64k",
                    "-movflags", "+faststart", "-f", "mp4", str(part)], check=True)
    os.replace(part, EPS / name)
    shutil.rmtree(TMP, ignore_errors=True)
    return name, (EPS / name).stat().st_size, total / RATE


def write_feed(eps):
    items = []
    for e in sorted(eps, key=lambda e: e["pub"], reverse=True):
        pub = format_datetime(dt.datetime.fromisoformat(e["pub"]))
        items.append(f"<item><title>{escape(e['title'])}</title>"
                     f"<guid isPermaLink=\"false\">{e['guid']}</guid><pubDate>{pub}</pubDate>"
                     f"<enclosure url=\"{BASE}/episodes/{e['file']}\" length=\"{e['bytes']}\" type=\"audio/x-m4a\"/>"
                     f"<itunes:duration>{int(e['secs'])}</itunes:duration>"
                     f"<description>{escape(e['title'])}</description></item>")
    xml = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
           "<rss version=\"2.0\" xmlns:itunes=\"http://www.itunes.com/dtds/podcast-1.0.dtd\"><channel>"
           f"<title>Front Page and Reports</title><link>{BASE}/</link>"
           "<description>The weekly Reports and the Front Page, read aloud by veraVOICE. Tailnet only.</description>"
           "<language>en-us</language><itunes:author>veraVOICE</itunes:author><itunes:block>Yes</itunes:block>"
           + "".join(items) + "</channel></rss>\n")
    part = PUBLIC / "feed.xml.part"
    part.write_text(xml)
    os.replace(part, PUBLIC / "feed.xml")


def prune(eps):
    cut = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=KEEP_DAYS)
    keep, root = [], EPS.resolve()
    for e in eps:
        if dt.datetime.fromisoformat(e["pub"]) >= cut:
            keep.append(e)
            continue
        p = (EPS / e["file"]).resolve()
        if p.parent == root and p.suffix == ".m4a" and p.exists():
            p.unlink()
        print("   pruned", e["file"])
    return keep


def set_audio(pid, url):
    props = {"Audio": {"url": url}}
    if list(props) != ["Audio"]:
        raise RuntimeError("refusing: write path touches more than Audio")
    notion("PATCH", f"/pages/{pid}", {"properties": props})
    got = notion("GET", f"/pages/{pid}")["properties"]["Audio"]["url"]
    if got != url:
        raise RuntimeError(f"Audio read-back mismatch: {got!r}")


def main():
    a = sys.argv[1:]
    go = "--go" in a

    def opt(k, d=None):
        return next((x.split("=", 1)[1] for x in a if x.startswith(f"--{k}=")), d)
    since = opt("since", (dt.date.today() - dt.timedelta(days=7)).isoformat())
    only = opt("only")
    redo = opt("redo")
    for d in (PUBLIC, EPS, TMP, PREVIEW):
        d.mkdir(parents=True, exist_ok=True)
    started = now_iso()
    pairs, voice_map = say_it_as()
    known = set(json.load(urllib.request.urlopen("http://127.0.0.1:8790/health", timeout=10))["voices"])
    sub = subber(pairs)
    rows = [parse(x) for x in waiting(since)]
    redo_ids = set()
    if redo:
        extra = [parse(x) for x in waiting(since, any_audio=True)
                 if redo.lower() in rt(x["properties"]["Read"]["title"]).lower() and x["properties"]["Audio"]["url"]]
        rows += extra
        redo_ids = {r["id"] for r in extra}
    if only:
        rows = [r for r in rows if only.lower() in r["title"].lower()]
    eps = json.loads(STATE.read_text()) if STATE.exists() else []
    done = {e.get("row", e["guid"]): e for e in eps}
    print(f"{'GO' if go else 'DRY RUN'} \u00b7 say-it-as {len(pairs)} entries \u00b7 waiting since {since}: {len(rows)} row(s)")
    rendered, errors = [], []
    for r in rows:
        print(f"\n== {r['title']}  [{r['kind']}, {r['date']}]")
        try:
            head = re.sub(r"\s+report$", "", r["title"].split(" \u2014 ")[0].strip(), flags=re.I).lower()
            r["voice"] = voice_map.get(head, "reader")
            if r["voice"] not in known:
                raise RuntimeError(f"voice {r['voice']!r} for {head!r} is not in veraVOICE's registry")
            print("   voice:", r["voice"])
            hits = {}
            segs, skipped, zone = heard(r)
            print("   heard zone:", zone)
            spoken = [("chapter", r["title"], sub(spoken_title(r["title"]), hits))]
            spoken += [(k, t.rstrip("."), sub(t, hits)) for k, t in segs]
            chars = sum(len(s) for _, _, s in spoken)
            nch = sum(1 for k, _, _ in spoken if k == "chapter")
            print(f"   chapters {nch} \u00b7 paragraphs {len(spoken) - nch} \u00b7 {chars:,} chars \u00b7 "
                  f"~{chars / 14 / 60:.1f} min \u00b7 {sum(len(chunks(s)) for _, _, s in spoken)} chunks")
            print("   chapter titles:", " | ".join(d for k, d, _ in spoken if k == "chapter"))
            print("   skipped blocks:", ", ".join(f"{k}\u00d7{v}" for k, v in sorted(skipped.items())) or "none")
            print("   say-it-as hits:", ", ".join(f"{k}\u00d7{v}" for k, v in sorted(hits.items())) or "none")
            body = " ".join(s for _, _, s in spoken)
            print(f"   opens: {body[:200]!r}")
            print(f"   ends:  {body[-200:]!r}")
            pv = PREVIEW / (slug(r["title"], r["date"]) + ".txt")
            pv.write_text("\n\n".join(("## " + s) if k == "chapter" else s for k, _, s in spoken) + "\n")
            print(f"   preview: {pv.relative_to(ROOT)}")
            bad = skipped.get("unreadable mention", 0)
            if bad:
                print(f"   UNREADABLE: {bad} mention(s) this key can't open would be heard as 'Untitled'")
                if go:
                    raise RuntimeError(f"{bad} unreadable mention(s) in the heard zone; rewrite as words + (link), then rerun")
            if not go:
                continue
            g = r["id"]
            old = done.get(g)
            if old and g not in redo_ids and (EPS / old["file"]).exists():
                e = old
                print("   already rendered; retrying the Audio write only")
            else:
                stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M")
                r["vtag"] = f"-r{stamp}" if g in redo_ids else ""
                name, size, secs = render(r, spoken)
                e = dict(guid=g + r["vtag"], row=g, title=r["title"], file=name, bytes=size,
                         secs=round(secs, 1), pub=r["created"])
                eps = [x for x in eps if x.get("row", x["guid"]) != g] + [e]
                done[g] = e
                STATE.write_text(json.dumps(eps, indent=1))
                write_feed(eps)
                if old and old["file"] != name:
                    op = (EPS / old["file"]).resolve()
                    if op.parent == EPS.resolve() and op.exists():
                        op.unlink()
                print(f"   rendered {int(secs // 60)}:{int(secs % 60):02d} \u00b7 {size / 1e6:.1f} MB \u00b7 episodes/{name}")
            set_audio(g, f"{BASE}/episodes/{e['file']}")
            print("   Audio link written and read back: ok")
            rendered.append(r["title"])
        except Exception as ex:
            msg = f"{type(ex).__name__}: {ex}"[:400]
            errors.append({"row": r["title"], "error": msg})
            print("   ERROR:", msg)
    if go:
        eps = prune(eps)
        STATE.write_text(json.dumps(eps, indent=1))
        write_feed(eps)
    STATUS.write_text(json.dumps(dict(started=started, finished=now_iso(), mode="go" if go else "dry",
                                      since=since, considered=len(rows), rendered=rendered, errors=errors,
                                      episodes_in_feed=len(eps)), indent=1))
    print(f"\n{'GO' if go else 'DRY RUN'} done \u00b7 considered {len(rows)} \u00b7 rendered {len(rendered)} \u00b7 errors {len(errors)}")


if __name__ == "__main__":
    main()
    sys.exit(1 if json.loads(STATUS.read_text())["errors"] else 0)
