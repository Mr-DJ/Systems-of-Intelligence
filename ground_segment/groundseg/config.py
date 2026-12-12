"""Runtime configuration. The team token is read from the environment or a local .env file
(gitignored) and is never logged or written to the database."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = PKG_ROOT.parent


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv(PROJECT_ROOT / ".env")


@dataclass(frozen=True)
class Config:
    base_url: str
    token: str | None
    db_path: Path
    source_tag: str = "daemon"

    @property
    def ws_base(self) -> str:
        if self.base_url.startswith("https://"):
            return "wss://" + self.base_url[len("https://"):]
        if self.base_url.startswith("http://"):
            return "ws://" + self.base_url[len("http://"):]
        return self.base_url

    def require_token(self) -> str:
        if not self.token:
            raise SystemExit(
                "SPACERACE_API_TOKEN is not set. Put it in ground_segment/.env (see .env.example) "
                "or export it in your shell."
            )
        return self.token


def load() -> Config:
    db = Path(os.environ.get("GROUNDSEG_DB", str(PROJECT_ROOT / "data" / "groundseg.sqlite3")))
    if not db.is_absolute():
        db = (PROJECT_ROOT / db).resolve()
    return Config(
        base_url=os.environ.get("SPACERACE_BASE_URL", "https://space-race.durableintel.com").rstrip("/"),
        token=os.environ.get("SPACERACE_API_TOKEN") or None,
        db_path=db,
    )
