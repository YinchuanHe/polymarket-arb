"""Shared helpers for the copy-trading study. Read-only public endpoints, no credentials."""
import json, os, time, threading, requests
from concurrent.futures import ThreadPoolExecutor

DATA = "https://data-api.polymarket.com/v2"
GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
DIR = os.environ.get("COPY_STUDY_DIR", "data/copytrading")  # working directory for downloads and results
os.makedirs(DIR, exist_ok=True)

# Fixed clock for the whole study: T = 2026-12-01 00:00 UTC.
T = 1796083200
DAY = 86400
SEL_START, SEL_END = T - 60 * DAY, T - 30 * DAY   # selection window  [T-60d, T-30d)
TEST_START, TEST_END = T - 30 * DAY, T            # test window       [T-30d, T)

_local = threading.local()

def _sess():
    if not hasattr(_local, "s"):
        _local.s = requests.Session()
        _local.s.headers["User-Agent"] = "research-client/0.1"
    return _local.s

def get(url, pause=0.15, **params):
    """GET with retry/back-off. Returns parsed JSON, or None on a non-retryable 4xx."""
    last = None
    for attempt in range(5):
        try:
            r = _sess().get(url, params=params, timeout=40)
            if r.status_code == 429 or r.status_code >= 500:
                last = f"{r.status_code}"
                time.sleep(2 ** attempt)
                continue
            if r.status_code >= 400:
                return None
            time.sleep(pause)
            return r.json()
        except (requests.RequestException, ValueError) as e:
            last = repr(e)
            time.sleep(2 ** attempt)
    print("giving up", url, params, last, flush=True)
    return None

def pmap(fn, items, workers=3):
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(fn, items))

def dump(name, obj):
    with open(f"{DIR}/{name}", "w") as f:
        json.dump(obj, f)

def load(name):
    with open(f"{DIR}/{name}") as f:
        return json.load(f)
