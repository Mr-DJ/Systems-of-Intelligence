"""Team repo watcher: one GitHub GraphQL call every 10 s, one stdout line per change.

  python3 .claude/skills/pr-watch/watch.py >> logs/watch.log 2>&1 &

Lines look like:
  12:01:02 PR#8 by alice [others] changed[head,reviews] head=3ba1e511 decision=CHANGES_REQUESTED
  12:01:02 PR#9 by me [mine] closed/merged
  12:01:12 ISSUE#3 by bob comments=2 last_by=alice mentions_me=1 Title...
Costs ~360 GraphQL points/hour (limit 5000). Backs off up to 2 min on errors or rate limits.
Needs only `gh` logged in; reads the repo from the current checkout. Never prints tokens.
"""
import json
import subprocess
import sys
import time


def gh(*args: str) -> str:
    out = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=30)
    if out.returncode:
        raise RuntimeError(out.stderr.strip()[:200])
    return out.stdout


owner, name = gh("repo", "view", "--json", "owner,name", "--jq", '.owner.login + " " + .name').split()
me = gh("api", "user", "--jq", ".login").strip()
Q = """query{repository(owner:"%s",name:"%s"){
 pullRequests(states:OPEN,first:30){nodes{number author{login} headRefOid reviewDecision
  reviews(last:30){nodes{author{login} state submittedAt}}
  comments{totalCount}
  reviewThreads(last:50){nodes{isResolved comments(last:1){nodes{author{login} createdAt}}}}}}
 issues(states:OPEN,last:40){nodes{number title author{login} body
  comments(last:1){totalCount nodes{author{login} body}}}}}}""" % (owner, name)


def login(node: dict) -> str:
    """GitHub returns author: null for deleted accounts."""
    return (node.get("author") or {}).get("login") or "ghost"


def stamp() -> str:
    return time.strftime("%H:%M:%S")


prs, issues, backoff = {}, {}, 10
print(f"{stamp()} watching {owner}/{name} as {me}", flush=True)
while True:
    try:
        repo = json.loads(gh("api", "graphql", "-f", f"query={Q}"))["data"]["repository"]
        seen = set()
        for p in repo["pullRequests"]["nodes"]:
            n, author = p["number"], login(p)
            seen.add(n)
            fp = {"head": p["headRefOid"][:8], "decision": p["reviewDecision"],
                  "reviews": [(login(r), r["state"], r["submittedAt"]) for r in p["reviews"]["nodes"]],
                  "comments": p["comments"]["totalCount"],
                  "threads": [(t["isResolved"], t["comments"]["nodes"][0]["createdAt"] if t["comments"]["nodes"] else "")
                              for t in p["reviewThreads"]["nodes"]]}
            old = prs.get(n)
            if old != fp:
                what = "new" if old is None else ",".join(k for k in fp if fp[k] != old[k])
                whose = "mine" if author == me else "others"
                print(f"{stamp()} PR#{n} by {author} [{whose}] changed[{what}] head={fp['head']} decision={fp['decision']}", flush=True)
                prs[n] = fp
        for n in [n for n in prs if n not in seen]:
            print(f"{stamp()} PR#{n} closed/merged", flush=True)
            del prs[n]
        for i in repo["issues"]["nodes"]:
            c = i["comments"]
            if issues.get(i["number"]) != c["totalCount"]:
                last = c["nodes"][0] if c["nodes"] else i
                mention = int(f"@{me}".lower() in (last.get("body") or "").lower())
                print(f"{stamp()} ISSUE#{i['number']} by {login(i)} comments={c['totalCount']} "
                      f"last_by={login(last)} mentions_me={mention} {i['title'][:80]}", flush=True)
                issues[i["number"]] = c["totalCount"]
        backoff = 10
    except Exception as exc:  # network blip, rate limit, auth: back off, keep running
        print(f"{stamp()} poll error {exc}", flush=True)
        backoff = min(120, backoff * 2)
    time.sleep(backoff)
