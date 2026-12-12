"""Write the Durable Intelligence proxy settings from the free `whoami` into an env file (mode 0600).

    .venv/bin/python scripts/di_env.py /path/to/di.env

Reads SPACERACE_API_URL / SPACERACE_API_TOKEN from the environment or .env. Writes DI_ANTHROPIC_PROXY_URL,
DI_API_KEY and DI_PROJECT; prints only the proxy host (never the key)."""
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]


def _find_di(o):
    """The `durable_intelligence` block (the dict holding `anthropic_proxy_url`), wherever whoami nests it."""
    if isinstance(o, dict):
        if "anthropic_proxy_url" in o:
            return o
        for v in o.values():
            found = _find_di(v)
            if found:
                return found
    return {}


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: di_env.py OUTPUT_FILE", file=sys.stderr)
        return 2
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    base = os.environ.get("SPACERACE_API_URL", "https://space-race.durableintel.com").rstrip("/")
    token = os.environ.get("SPACERACE_API_TOKEN")
    if not token:
        print("SPACERACE_API_TOKEN not set", file=sys.stderr)
        return 1
    r = httpx.get(f"{base}/v1/company/whoami", headers={"Authorization": f"Bearer {token}"}, timeout=20)
    r.raise_for_status()
    di = _find_di(r.json())
    url, key, project = di.get("anthropic_proxy_url"), di.get("api_key"), di.get("project_id")
    if not (url and key and project):
        print("whoami has no complete durable_intelligence block", file=sys.stderr)
        return 1
    out = Path(sys.argv[1])
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"DI_ANTHROPIC_PROXY_URL={url}\nDI_API_KEY={key}\nDI_PROJECT={project}\n")
    os.chmod(out, 0o600)
    print(f"wrote DI proxy settings for {urlsplit(url).hostname} to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
