"""Mirror the public pre-event ICDs and cookbooks into spacerace-docs/.

The match server is the authoritative source on game day, but the public site
serves the same specs beforehand, which lets you build and test offline.

    python3 tools/fetch_docs.py            # skip files that already exist
    python3 tools/fetch_docs.py --force    # re-fetch everything

Requires: beautifulsoup4, markdownify  (pip install beautifulsoup4 markdownify)
"""

from __future__ import annotations

import argparse
import datetime
import re
import urllib.request
from pathlib import Path

from bs4 import BeautifulSoup
from markdownify import markdownify

DEFAULT_BASE = "https://mntnview-hack.durableintel.com"

PAGES = [
    ("/docs/skill", "SKILL.md"),
    ("/docs/protocol", "PROTOCOL_ICD.md"),
    ("/docs/actions", "ACTIONS_REF.md"),
    ("/docs/physics", "PHYSICS_SPEC.md"),
    ("/docs/flight-vm", "FLIGHT_VM_SPEC.md"),
    ("/cookbooks/stream-ingestor", "COOKBOOK_stream-ingestor.md"),
    ("/cookbooks/astrodynamics-workbench", "COOKBOOK_astrodynamics-workbench.md"),
    ("/cookbooks/local-rk4-hitl-pipeline", "COOKBOOK_local-rk4-hitl-pipeline.md"),
    ("/cookbooks/hybrid-swarm-architecture", "COOKBOOK_hybrid-swarm-architecture.md"),
    ("/cookbooks/site-autonomy-fdir", "COOKBOOK_site-autonomy-fdir.md"),
    ("/cookbooks/azure-deployment-runbook", "COOKBOOK_azure-deployment-runbook.md"),
]


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "hackathon-prep/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read().decode("utf-8", "replace")


def convert(html: str, source_url: str, source_path: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    node = (
        soup.select_one("article.article div.text")
        or soup.select_one("div.text")
        or soup.find("main")
    )
    if node is None:
        raise RuntimeError(f"could not locate article body for {source_url}")
    body = markdownify(str(node), heading_style="ATX", bullets="-")
    body = re.sub(r"\n{4,}", "\n\n\n", body).strip()
    today = datetime.date.today().isoformat()
    header = (
        f"<!-- Source: {source_url} (public pre-event mirror, fetched {today}). "
        f"Live authoritative copy: <MATCH_SERVER>{source_path} -->\n\n"
    )
    return header + body + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=DEFAULT_BASE)
    parser.add_argument("--out", default="spacerace-docs")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for path, name in PAGES:
        dest = out / name
        if dest.exists() and not args.force:
            print(f"skip  {name}")
            continue
        html = fetch(args.base.rstrip("/") + path)
        dest.write_text(convert(html, args.base + path, path), encoding="utf-8")
        print(f"wrote {name}")


if __name__ == "__main__":
    main()
