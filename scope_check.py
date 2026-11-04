import sys, json
d = json.load(sys.stdin)
if "results" not in d:
    print("NOTION ERROR:", d.get("code"), d.get("message"))
    sys.exit(0)
def title(o):
    if o["object"] == "database":
        return "".join(x["plain_text"] for x in o.get("title", []))
    for p in o.get("properties", {}).values():
        if p.get("type") == "title":
            return "".join(x["plain_text"] for x in p["title"])
    return "?"
dbs = [o for o in d["results"] if o["object"] == "database"]
ids = {o["id"] for o in dbs}
rows = [o for o in d["results"] if o["object"] == "page" and o["parent"].get("database_id") in ids]
other = [o for o in d["results"] if o not in dbs and o not in rows]
for o in dbs:
    print("DATABASE:", title(o))
print("rows inside it:", len(rows))
for o in other:
    print("PAGE:", title(o))
print("more beyond 100:", d.get("has_more"))
