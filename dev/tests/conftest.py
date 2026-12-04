import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "box"))
os.environ.setdefault("BOX_TOKEN", "test-token-0123456789")
os.environ.setdefault("LLM_BACKENDS", "")
os.environ.setdefault("FIRECRAWL_API_KEY", "")
os.environ.setdefault("PROXIES", "")
