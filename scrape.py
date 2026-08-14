#!/usr/bin/env python3
"""
LangChain scraper — Stage 1 evidence gatherer for the SG QSR queue-analytics agent.

Pipeline (a deterministic chain, not an autonomous agent):
    search(brand)  -> candidate {url} via a web-search tool
    fetch(url)     -> cleaned page text (LangChain WebBaseLoader) + robots/rate-limit
    extract(text)  -> Claude via ChatAnthropic with a Pydantic schema pulls an
                      outlet-specific queue/service signal, or returns nulls
    assemble       -> rows matching score.py's outlets JSON schema

Standards enforced here (not left to prose):
    - The LLM only reads and extracts; it never scores (score.py stays deterministic).
    - Every extracted field defaults to None -> score.py reads that as "not found"/0.
    - camera_evidence is filled ONLY when the page explicitly states a camera/CCTV
      exists. Contacts/emails are NOT extracted here at all (a separate enrichment
      stage owns those) -- so nothing in this file can invent a contact or a camera.

Model: defaults to claude-opus-5 (override with ANTHROPIC_MODEL, e.g.
       ANTHROPIC_MODEL=claude-haiku-4-5 for a cheaper high-volume run -- your call).

Usage:
    export ANTHROPIC_API_KEY=...            # or `ant auth login`
    python3 scrape.py --config config.json --out outlets.json --limit 8
    python3 scrape.py --dry-run             # search+fetch only, no API key needed
    python3 score.py --config config.json --outlets outlets.json --out prospects
"""
import argparse
import json
import os
import time
import urllib.robotparser
from typing import List, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, Field

UA = "zapdos-qsr-research/0.1 (+contact: your-email@example.com)"
os.environ.setdefault("USER_AGENT", UA)

DEFAULT_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5")
REQUEST_DELAY = float(os.environ.get("SCRAPE_DELAY", "1.5"))  # polite gap between fetches
MAX_CHARS = int(os.environ.get("SCRAPE_MAX_CHARS", "6000"))   # bound tokens per page
RESULTS_PER_QUERY = int(os.environ.get("SCRAPE_RESULTS", "3"))

QUERY_TEMPLATES = [
    "{brand} Singapore long queue slow service review",
    "{brand} Singapore 24 hours outlet crowded waiting",
]


# --------------------------------------------------------------------------- #
# Extraction schema — every field optional so "unknown" is representable
# --------------------------------------------------------------------------- #
class OutletSignal(BaseModel):
    """Structured evidence pulled from ONE page. Fill only what the page states."""
    is_relevant: bool = Field(
        description="True only if the page gives outlet-specific evidence of queue / "
        "slow-service / crowding at a NAMED QSR outlet in Singapore.")
    brand: Optional[str] = Field(default=None, description="Brand, e.g. 'McDonald's'.")
    outlet: Optional[str] = Field(
        default=None,
        description="Specific outlet/location, e.g. 'Jewel Changi Airport'. Null if not named.")
    venue_type: Optional[str] = Field(
        default=None,
        description="One of: airport, mrt_interchange, mall, cbd, tourist_belt, "
        "heartland, other. Null if unclear.")
    hours_class: Optional[str] = Field(
        default=None, description="One of: 24h, late, standard. Null if the page doesn't say.")
    queue_evidence_strength: Optional[str] = Field(
        default=None,
        description="strong (explicit, repeated queue/slow-service complaints), "
        "moderate, weak, or none. Null if no queue signal.")
    evidence_quote: Optional[str] = Field(
        default=None,
        description="A short VERBATIM quote from the page evidencing the queue/service "
        "signal. Null if there is none. Do not paraphrase or invent.")
    camera_evidence: Optional[str] = Field(
        default=None,
        description="Fill ONLY if the page explicitly mentions existing camera / CCTV / "
        "computer-vision infrastructure at this outlet. Otherwise null. NEVER guess.")


EXTRACT_SYSTEM = (
    "You extract structured evidence for a B2B research pipeline that finds Singapore "
    "QSR outlets with queue / service-time problems (the product is camera-based queue "
    "analytics). You read ONE web page and report only what it actually says.\n"
    "Rules:\n"
    "- If a field is not supported by the page text, return null. Never infer or guess.\n"
    "- evidence_quote must be a verbatim span from the page, or null.\n"
    "- camera_evidence: only if the page explicitly states a camera/CCTV exists. Else null.\n"
    "- Do not extract emails, names, or contact details -- that is not your job."
)
EXTRACT_HUMAN = (
    "Brand hint: {brand}\nSource URL: {url}\n\n--- PAGE TEXT (truncated) ---\n{page_text}"
)


# --------------------------------------------------------------------------- #
# Capabilities, exposed as LangChain @tools (a fixed chain drives them; an
# agent could bind them instead -- same tools, different control flow)
# --------------------------------------------------------------------------- #
def _search_urls(query: str, k: int) -> List[str]:
    """Return up to k result URLs. Tavily if TAVILY_API_KEY is set, else DuckDuckGo."""
    if os.environ.get("TAVILY_API_KEY"):
        from langchain_community.utilities.tavily_search import TavilySearchAPIWrapper
        rows = TavilySearchAPIWrapper().results(query, max_results=k)
        return [r["url"] for r in rows if r.get("url")]
    
    from langchain_community.utilities import DuckDuckGoSearchAPIWrapper
    rows = DuckDuckGoSearchAPIWrapper().results(query, max_results=k)
    return [r["link"] for r in rows if r.get("link")]


def _allowed_by_robots(url: str) -> bool:
    try:
        p = urlparse(url)
        rp = urllib.robotparser.RobotFileParser()
        rp.set_url(f"{p.scheme}://{p.netloc}/robots.txt")
        rp.read()
        return rp.can_fetch(UA, url)
    except Exception:
        return True  # unreadable robots.txt -> proceed, politely and rate-limited


def _fetch_clean_text(url: str, max_chars: int = MAX_CHARS) -> str:
    """Fetch one page and return cleaned text, or '' if blocked/failed."""
    if not _allowed_by_robots(url):
        print(f"    robots.txt disallows {url} -- skipping")
        return ""
    from langchain_community.document_loaders import WebBaseLoader
    try:
        loader = WebBaseLoader(url, header_template={"User-Agent": UA})
        docs = loader.load()
    except Exception as e:
        print(f"    fetch failed ({e.__class__.__name__}) for {url}")
        return ""
    text = "\n".join(d.page_content for d in docs)
    return " ".join(text.split())[:max_chars]


# LangChain tool wrappers (import guarded so the module loads without langchain_core)
try:
    from langchain_core.tools import tool

    @tool
    def web_search(query: str) -> List[str]:
        """Search the web and return candidate result URLs for a query."""
        return _search_urls(query, RESULTS_PER_QUERY)

    @tool
    def fetch_page(url: str) -> str:
        """Fetch a URL and return cleaned, truncated page text (robots-respecting)."""
        return _fetch_clean_text(url)

    TOOLS = [web_search, fetch_page]
except Exception:  # pragma: no cover
    TOOLS = []


# --------------------------------------------------------------------------- #
# LLM extractor
# --------------------------------------------------------------------------- #
_EXTRACTOR = None


def _get_extractor():
    global _EXTRACTOR
    if _EXTRACTOR is None:
        from langchain_anthropic import ChatAnthropic
        from langchain_core.prompts import ChatPromptTemplate
        # No temperature/top_p -> current Opus/Sonnet reject sampling params.
        llm = ChatAnthropic(model=DEFAULT_MODEL, max_tokens=1024, timeout=60)
        prompt = ChatPromptTemplate.from_messages(
            [("system", EXTRACT_SYSTEM), ("human", EXTRACT_HUMAN)])
        _EXTRACTOR = prompt | llm.with_structured_output(OutletSignal)
    return _EXTRACTOR


def extract(brand: str, url: str, page_text: str) -> OutletSignal:
    return _get_extractor().invoke(
        {"brand": brand, "url": url, "page_text": page_text})


# --------------------------------------------------------------------------- #
# Assemble a row. Emit only the fields we actually extracted; score.py reads
# every other column with .get(), so anything omitted renders as "not found".
# --------------------------------------------------------------------------- #
def to_row(sig: OutletSignal, brand: str, url: str) -> dict:
    signals = []
    if sig.queue_evidence_strength and sig.queue_evidence_strength != "none":
        signals.append("queue/slow-service reviews")
    if sig.venue_type in ("airport", "mrt_interchange", "mall", "cbd", "tourist_belt"):
        signals.append(f"{sig.venue_type} high-footfall")
    if sig.hours_class in ("24h", "late"):
        signals.append(f"{sig.hours_class} hours")
    if sig.camera_evidence:
        signals.append("existing camera infra (evidenced)")

    row = {
        "brand": sig.brand or brand,
        "outlet": sig.outlet,
        "venue_type": sig.venue_type,
        "hours_class": sig.hours_class,
        "queue_evidence_strength": sig.queue_evidence_strength,
        "signals": signals,
    }
    if sig.evidence_quote:
        row["evidence"] = [{"text": sig.evidence_quote, "url": url}]
    if sig.camera_evidence:
        row["camera_evidence"] = {"text": sig.camera_evidence, "url": url}
    return row


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #
def run(brands: List[str], limit: int, dry_run: bool) -> List[dict]:
    rows, seen_urls = [], set()
    for brand in brands:
        for template in QUERY_TEMPLATES:
            query = template.format(brand=brand)
            print(f"[search] {query}")
            try:
                urls = _search_urls(query, RESULTS_PER_QUERY)
            except Exception as e:
                print(f"    search backend error ({e.__class__.__name__}): {e}")
                continue
            for url in urls:
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                print(f"  [fetch] {url}")
                text = _fetch_clean_text(url)
                time.sleep(REQUEST_DELAY)
                if not text:
                    continue
                if dry_run:
                    print(f"    (dry-run) {len(text)} chars; first 160: {text[:160]}")
                    continue
                sig = extract(brand, url, text)
                if not sig.is_relevant or not sig.outlet:
                    print(f"    no outlet-specific signal -- skipped")
                    continue
                rows.append(to_row(sig, brand, url))
                print(f"    + {sig.brand or brand} — {sig.outlet} "
                      f"[queue={sig.queue_evidence_strength}]")
                if len(rows) >= limit:
                    return rows
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--out", default="outlets.json")
    ap.add_argument("--limit", type=int, default=8, help="stop after N qualified rows")
    ap.add_argument("--dry-run", action="store_true",
                    help="search + fetch only; no LLM, no API key needed")
    args = ap.parse_args()

    cfg = json.loads(open(args.config).read())
    brands = cfg.get("target_brands") or []
    if not brands:
        raise SystemExit("config.target_brands is empty")

    rows = run(brands, args.limit, args.dry_run)
    if args.dry_run:
        print("\nDry run complete (no outlets.json written).")
        return
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=2, ensure_ascii=False)
    print(f"\nWrote {len(rows)} evidence rows -> {args.out}")
    print(f"Next: python3 score.py --config {args.config} --outlets {args.out} --out prospects")


if __name__ == "__main__":
    main()
