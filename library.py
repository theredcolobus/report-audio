"""Library shelf: commissioned pieces from the LIBRARY database, read aloud, kept forever.

Borrows render.py's reading and rendering; never edits it and never shares its tmp folder,
so the hourly Reports job is untouched. Dry run by default; --go renders.
  python3 library.py                  dry run: what would be read, with previews
  python3 library.py --go             render every Ready row with no Audio yet
  python3 library.py --go --only=Ep 3 only rows whose title contains "Ep 3"
  python3 library.py --go --redo=Ep 3 re-render rows that already have Audio
"""
import datetime as dt
import json, os, re, sys, urllib.request
from email.utils import format_datetime
from xml.sax.saxutils import escape

import render as R

LIB_DB = "42b63939ae9a8158a33ef3a3ccdae3d5"
LIB = R.PUBLIC / "library"
STATE, STATUS = R.ROOT / "library.json", R.ROOT / "library_status.json"
DEFAULT_VOICE = "heart"  # af_heart; the Say It As Voices row "Library" overrides it

# Separate working folders from the hourly Reports job.
R.EPS = LIB
R.TMP = R.ROOT / "tmp-library"


def ready_rows():
    body = {"filter": {"property": "Status", "select": {"equals": "Ready"}},
            "sorts": [{"property": "Series", "direction": "ascending"},
                      {"property": "Episode", "direction": "ascending"}], "page_size": 100}
    out = []
    while True:
        d = R.notion("POST", f"/databases/{LIB_DB}/query", body)
        out += d["results"]
        if not d.get("has_more"):
            return out
        body["start_cursor"] = d["next_cursor"]


def parse(x):
    p = x["properties"]
    raw = R.rt(p["Title"]["title"]).strip()
    name = re.sub(r"^\s*ep(isode)?\.?\s*\d+\s*[—–-]\s*", "", raw, flags=re.I)
    series = ((p["Series"]["select"] or {}).get("name") or "").strip()
    n = p["Episode"]["number"]
    n = int(n) if n is not None else None
    date = ((p["Date"]["date"] or {}).get("start") or x["created_time"])[:10]
    title = " — ".join(s for s in (series, f"Episode {n}" if n is not None else "", name) if s)
    return dict(id=x["id"], raw=raw, title=title, series=series, ep=n, date=date,
                created=x["created_time"], audio=p["Audio"]["url"], kind="Library")


def pub_time(r):
    base = dt.datetime.fromisoformat(r["date"] + "T12:00:00+00:00")
    return (base + dt.timedelta(minutes=r["ep"] or 0)).isoformat()


def write_feed(eps):
    items = []
    for e in sorted(eps, key=lambda e: e["pub"], reverse=True):
        pub = format_datetime(dt.datetime.fromisoformat(e["pub"]))
        epn = f"<itunes:episode>{e['ep']}</itunes:episode>" if e.get("ep") else ""
        items.append(f"<item><title>{escape(e['title'])}</title>"
                     f"<guid isPermaLink=\"false\">{e['guid']}</guid><pubDate>{pub}</pubDate>"
                     f"<enclosure url=\"{R.BASE}/library/{e['file']}\" length=\"{e['bytes']}\" type=\"audio/x-m4a\"/>"
                     f"<itunes:duration>{int(e['secs'])}</itunes:duration>{epn}"
                     f"<description>{escape(e['title'])}</description></item>")
    xml = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
           "<rss version=\"2.0\" xmlns:itunes=\"http://www.itunes.com/dtds/podcast-1.0.dtd\"><channel>"
           f"<title>Library</title><link>{R.BASE}/</link>"
           "<description>Commissioned long reads, read aloud by veraVOICE and kept. Tailnet only.</description>"
           "<language>en-us</language><itunes:author>veraVOICE</itunes:author><itunes:type>serial</itunes:type>"
           "<itunes:block>Yes</itunes:block>" + "".join(items) + "</channel></rss>\n")
    part = R.PUBLIC / "library.xml.part"
    part.write_text(xml)
    os.replace(part, R.PUBLIC / "library.xml")


def main():
    a = sys.argv[1:]
    go = "--go" in a

    def opt(k):
        return next((x.split("=", 1)[1] for x in a if x.startswith(f"--{k}=")), None)
    only, redo = opt("only"), opt("redo")
    for d in (R.PUBLIC, LIB, R.PREVIEW):
        d.mkdir(parents=True, exist_ok=True)
    started = R.now_iso()
    pairs, vmap = R.say_it_as()
    VOICE = vmap.get("library", DEFAULT_VOICE)
    sub = R.subber(pairs)
    known = set(json.load(urllib.request.urlopen("http://127.0.0.1:8790/health", timeout=10))["voices"])
    if VOICE not in known:
        raise SystemExit(f"REFUSED: voice {VOICE!r} is not in veraVOICE's registry")
    rows = [parse(x) for x in ready_rows()]
    if only:
        rows = [r for r in rows if only.lower() in r["raw"].lower()]
    redo_ids = {r["id"] for r in rows if redo and redo.lower() in r["raw"].lower() and r["audio"]}
    rows = [r for r in rows if not r["audio"] or r["id"] in redo_ids]
    eps = json.loads(STATE.read_text()) if STATE.exists() else []
    done = {e["row"]: e for e in eps}
    print(f"{'GO' if go else 'DRY RUN'} · Library · voice {VOICE} · say-it-as {len(pairs)} "
          f"· {len(rows)} row(s) to read")
    rendered, errors = [], []
    for r in rows:
        print(f"\n== {r['title']}")
        try:
            r["voice"] = VOICE
            hits = {}
            segs, skipped, zone = R.heard(r)
            if zone != "between the first two dividers":
                raise RuntimeError("a Library page needs two top-level dividers to bound what is spoken")
            spoken = [("chapter", r["title"], sub(R.spoken_title(r["title"]), hits))]
            spoken += [(k, t.rstrip("."), sub(t, hits)) for k, t in segs]
            chars = sum(len(s) for _, _, s in spoken)
            nch = sum(1 for k, _, _ in spoken if k == "chapter")
            print(f"   chapters {nch} · paragraphs {len(spoken) - nch} · {chars:,} chars · "
                  f"~{chars / 14 / 60:.1f} min")
            print("   skipped blocks:", ", ".join(f"{k}×{v}" for k, v in sorted(skipped.items())) or "none")
            print("   say-it-as hits:", ", ".join(f"{k}×{v}" for k, v in sorted(hits.items())) or "none")
            pv = R.PREVIEW / ("library-" + R.slug(r["title"], r["date"]) + f"-ep{r['ep'] or 0:02d}.txt")
            pv.write_text("\n\n".join(("## " + s) if k == "chapter" else s for k, _, s in spoken) + "\n")
            print(f"   preview: {pv.relative_to(R.ROOT)}")
            bad = skipped.get("unreadable mention", 0)
            if bad:
                raise RuntimeError(f"{bad} unreadable mention(s) in the spoken zone; rewrite as words + (link)")
            if not go:
                continue
            old = done.get(r["id"])
            if old and r["id"] not in redo_ids and (LIB / old["file"]).exists():
                e = old
                print("   already rendered; retrying the Audio write only")
            else:
                tag = f"-ep{r['ep'] or 0:02d}"
                if r["id"] in redo_ids:
                    tag += "-r" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M")
                r["vtag"] = tag
                name, size, secs = R.render(r, spoken)
                e = dict(guid=r["id"] + tag, row=r["id"], title=r["title"], ep=r["ep"], file=name,
                         bytes=size, secs=round(secs, 1), pub=pub_time(r))
                eps = [x for x in eps if x["row"] != r["id"]] + [e]
                done[r["id"]] = e
                STATE.write_text(json.dumps(eps, indent=1))
                write_feed(eps)
                if old and old["file"] != name:
                    op = (LIB / old["file"]).resolve()
                    if op.parent == LIB.resolve() and op.exists():
                        op.unlink()
                print(f"   rendered {int(secs // 60)}:{int(secs % 60):02d} · {size / 1e6:.1f} MB · library/{name}")
            R.set_audio(r["id"], f"{R.BASE}/library/{e['file']}")
            print("   Audio link written and read back: ok")
            rendered.append(r["title"])
        except Exception as ex:
            msg = f"{type(ex).__name__}: {ex}"[:400]
            errors.append({"row": r["title"], "error": msg})
            print("   ERROR:", msg)
    if go:
        write_feed(eps)
    STATUS.write_text(json.dumps(dict(started=started, finished=R.now_iso(), mode="go" if go else "dry",
                                      considered=len(rows), rendered=rendered, errors=errors,
                                      episodes_in_feed=len(eps)), indent=1))
    print(f"\n{'GO' if go else 'DRY RUN'} done · considered {len(rows)} · rendered {len(rendered)} "
          f"· errors {len(errors)} · feed {R.BASE}/library.xml")


if __name__ == "__main__":
    main()
    sys.exit(1 if json.loads(STATUS.read_text())["errors"] else 0)
