"""Agent 1 & 2: Source Discovery Agent + Source Validation Agent.

Discovers trusted sources for a competitor, validates credibility, and assigns trust scores.
"""

import re
import concurrent.futures
from typing import Optional
from sqlalchemy.orm import Session
from datetime import datetime, timezone
from app.models import Competitor, Source, TimelineEvent
from app.services.llm_service import LLMService
from app.utils.parsers import fetch_and_parse_url, fetch_and_parse_url_sync


def utcnow():
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Built-in source discovery patterns
# ---------------------------------------------------------------------------
SOURCE_PATTERNS = {
    "official_website": {
        "domains": [],
        "weight": 1.0,
        "type": "official",
    },
    "blog": {
        "subdomains": ["blog", "news"],
        "paths": ["/blog", "/news", "/updates"],
        "weight": 0.9,
        "type": "official",
    },
    "linkedin": {
        "patterns": ["linkedin.com/company/"],
        "weight": 0.85,
        "type": "social",
    },
    "twitter_x": {
        "patterns": ["x.com/", "twitter.com/"],
        "weight": 0.7,
        "type": "social",
    },
    "github": {
        "patterns": ["github.com/"],
        "weight": 0.8,
        "type": "social",
    },
    "youtube": {
        "patterns": ["youtube.com/@", "youtube.com/channel/"],
        "weight": 0.75,
        "type": "social",
    },
    "medium": {
        "patterns": ["medium.com/@"],
        "weight": 0.7,
        "type": "social",
    },
}


# ---------------------------------------------------------------------------
# Trust score configuration
# ---------------------------------------------------------------------------
TRUST_SCORES = {
    "official_website": 1.0,
    "sec_filing": 1.0,
    "official_blog": 0.95,
    "press_release": 0.95,
    "reuters": 0.95,
    "bloomberg": 0.95,
    "techcrunch": 0.85,
    "forbes": 0.85,
    "business_insider": 0.80,
    "linkedin_official": 0.85,
    "github_official": 0.85,
    "youtube_official": 0.80,
    "medium_official": 0.65,
    "twitter_official": 0.70,
    "news_article": 0.75,
    "research_paper": 0.90,
    "product_docs": 0.95,
    "blog_post": 0.60,
    "unknown": 0.30,
}


class CompetitorDiscoveryService:
    """Discovers and validates trusted sources for a competitor."""

    def __init__(self, db: Session):
        self.db = db
        self.llm = LLMService()

    def discover_and_create_competitor(self, name: str) -> Competitor:
        """Full pipeline: discover sources, validate, create competitor."""
        # Normalize name
        name = name.strip()

        # Check if already exists
        existing = self.db.query(Competitor).filter(Competitor.name == name).first()
        if existing:
            return existing

        # Step 1: Use LLM to discover sources
        discovered_sources = self._discover_sources_llm(name)

        # Step 2: Validate and assign trust scores
        validated_sources = self._validate_sources(discovered_sources)

        # Step 3: Create competitor
        competitor = Competitor(
            name=name,
            industry="",  # Will be filled during extraction
            description=f"Intelligence workspace for {name}",
            website=next(
                (s["url"] for s in validated_sources if s["source_type"] == "official_website"),
                None
            ),
        )
        self.db.add(competitor)
        self.db.flush()

        # Step 4: Create sources
        for s in validated_sources:
            source = Source(
                competitor_id=competitor.id,
                url=s["url"],
                title=s.get("title", ""),
                source_type=s["source_type"],
                category=s.get("category", "unknown"),
                trust_score=s.get("trust_score", 0.5),
                is_active=True,
                metadata_json=s.get("metadata", None),
            )
            self.db.add(source)

        self.db.commit()
        self.db.refresh(competitor)
        return competitor

    def _discover_sources_llm(self, competitor_name: str) -> list[dict]:
        """Use LLM to discover relevant sources for a competitor."""
        prompt = f"""You are a competitive intelligence source discovery agent.
Your task is to find trusted information sources for the company: {competitor_name}

Return a JSON array of source objects. For each source provide:
- url: The full URL
- title: A descriptive title for this source
- source_type: One of: official_website, official_blog, press_release, sec_filing, reuters, bloomberg, techcrunch, forbes, business_insider, linkedin_official, github_official, youtube_official, twitter_official, medium_official, news_article, research_paper, product_docs, blog_post
- category: One of: official, news, social, public

Include these categories of sources:
1. Official sources (website, blog, product pages, press releases)
2. Social media (LinkedIn, X/Twitter, GitHub, YouTube, Medium)
3. News sources (Reuters, Bloomberg, TechCrunch, Forbes, Business Insider)
4. Public sources (SEC filings, research papers, documentation)

Return ONLY a valid JSON array. No other text.
Example:
[
  {{"url": "https://www.openai.com", "title": "OpenAI Official Website", "source_type": "official_website", "category": "official"}},
  {{"url": "https://blog.openai.com", "title": "OpenAI Blog", "source_type": "official_blog", "category": "official"}}
]"""
        try:
            response = self.llm.client.chat.completions.create(
                model=self.llm.model,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.2,
                max_tokens=2000,
            )
            raw = response.choices[0].message.content.strip()
            result = self.llm._extract_json(raw)
            if isinstance(result, list):
                return result
            return []
        except Exception as e:
            print(f"Source discovery error: {e}")
            # Fallback: return basic sources
            slug = competitor_name.lower().replace(" ", "").replace(".", "")
            return [
                {"url": f"https://www.{slug}.com", "title": f"{competitor_name} Official Website",
                 "source_type": "official_website", "category": "official"},
            ]

    def _validate_sources(self, sources: list[dict]) -> list[dict]:
        """Assign trust scores and filter out low-quality sources."""
        validated = []
        for source in sources:
            source_type = source.get("source_type", "unknown")
            # Assign trust score based on source type
            base_score = TRUST_SCORES.get(source_type, TRUST_SCORES["unknown"])
            source["trust_score"] = base_score

            # Only include sources with trust score >= 0.5
            if base_score >= 0.5:
                validated.append(source)

        return validated

    def recheck_competitor(self, competitor_id: str) -> dict:
        """Recheck all sources for new intelligence.

        Fetches fresh content from each active source, extracts signals,
        and adds only genuinely new signals to the database without
        removing any existing intelligence.
        """
        from app.services.intelligence_service import IntelligenceService
        from app.services.report_service import ReportService
        from app.models import UpdateLog, Source, IntelligenceSignal

        competitor = self.db.query(Competitor).filter(Competitor.id == competitor_id).first()
        if not competitor:
            raise ValueError(f"Competitor {competitor_id} not found")

        # Create update log
        update_log = UpdateLog(
            competitor_id=competitor_id,
            status="running",
        )
        self.db.add(update_log)
        self.db.flush()

        try:
            intel_service = IntelligenceService(self.db)
            active_sources = self.db.query(Source).filter(
                Source.competitor_id == competitor_id, Source.is_active == True
            ).all()

            # Collect all existing active signals for deduplication
            existing_signals = self.db.query(IntelligenceSignal).filter(
                IntelligenceSignal.competitor_id == competitor_id,
                IntelligenceSignal.is_active == True,
            ).all()
            existing_titles = {s.title.strip().lower() for s in existing_signals}
            existing_summaries = {s.summary.strip().lower()[:200] for s in existing_signals}

            def is_duplicate(title: str, summary: str) -> bool:
                """Check if a signal with similar title+summary already exists."""
                return (
                    title.strip().lower() in existing_titles
                    or summary.strip().lower()[:200] in existing_summaries
                )

            new_signals = []
            sources_checked = 0
            sources_failed = 0

            def process_source(source: Source):
                """Fetch and extract intelligence from a single source.
                Returns (checked, failed, signals, timeline_events).
                """
                try:
                    # Fetch with timeout
                    import httpx
                    headers = {
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                    }
                    resp = httpx.get(source.url, headers=headers, timeout=10.0, follow_redirects=True)
                    resp.raise_for_status()

                    from bs4 import BeautifulSoup
                    soup = BeautifulSoup(resp.text, "lxml")
                    for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
                        tag.decompose()
                    content = soup.get_text(separator="\n", strip=True)
                    content_lines = [line.strip() for line in content.split("\n") if line.strip()]
                    content = "\n".join(content_lines)
                    if len(content) > 8000:
                        content = content[:8000] + "\n\n[Content truncated...]"
                except Exception:
                    return (0, 1, [], [])

                # LLM extraction
                try:
                    signals_data = self.llm.extract_intelligence_competitor(
                        company_name=competitor.name,
                        content=content,
                        source_url=source.url,
                    )
                except Exception:
                    return (0, 1, [], [])

                new_sigs = []
                new_events = []
                for signal_data in signals_data:
                    title = signal_data.get("title", "Intelligence Signal")
                    summary = signal_data.get("summary", "")

                    if is_duplicate(title, summary):
                        continue

                    sig = IntelligenceSignal(
                        competitor_id=competitor_id,
                        source_id=source.id,
                        signal_type=signal_data.get("signal_type", "general"),
                        title=title,
                        summary=summary,
                        detail=signal_data.get("detail", None),
                        confidence=signal_data.get("confidence", 0.5),
                        evidence_text=signal_data.get("evidence", content[:1000]),
                        source_url=source.url,
                        tags=signal_data.get("tags", []),
                        detected_at=utcnow(),
                    )
                    new_sigs.append(sig)

                    existing_titles.add(title.strip().lower())
                    existing_summaries.add(summary.strip().lower()[:200])

                    if signal_data.get("is_timeline_event", False):
                        evt = TimelineEvent(
                            competitor_id=competitor_id,
                            event_type=signal_data.get("signal_type", "general"),
                            title=title,
                            description=summary,
                            event_date=utcnow(),
                            source_url=source.url,
                            confidence=signal_data.get("confidence", 0.5),
                        )
                        new_events.append(evt)

                return (1, 0, new_sigs, new_events)

            # Process all sources in parallel using a thread pool
            with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
                futures = {executor.submit(process_source, s): s for s in active_sources}
                for future in concurrent.futures.as_completed(futures):
                    checked, failed, sigs, events = future.result()
                    sources_checked += checked
                    sources_failed += failed
                    for sig in sigs:
                        self.db.add(sig)
                        new_signals.append(sig)
                    for evt in events:
                        self.db.add(evt)

            # Mark all active sources as checked
            for source in active_sources:
                source.last_checked = utcnow()
            self.db.flush()

            # Generate an update report if new signals were found
            if new_signals:
                report_service = ReportService(self.db)
                report_service.generate_update_report(
                    competitor_id, new_signals, [], []
                )

            # Total active signals (old + new)
            total_active = self.db.query(IntelligenceSignal).filter(
                IntelligenceSignal.competitor_id == competitor_id,
                IntelligenceSignal.is_active == True,
            ).count()

            # Update the log
            update_log.status = "completed"
            update_log.new_signals = len(new_signals)
            update_log.changed_signals = 0
            update_log.removed_signals = 0
            update_log.completed_at = utcnow()
            update_log.summary = (
                "Checked " + str(sources_checked) + " sources "
                "(" + str(sources_failed) + " failed). "
                "Found " + str(len(new_signals)) + " new intelligence signals."
            )
            update_log.diff_data = {
                "added": [
                    {"title": s.title, "summary": s.summary}
                    for s in new_signals
                ],
                "sources_checked": sources_checked,
                "sources_failed": sources_failed,
            }

            competitor.last_updated = utcnow()
            self.db.commit()

            return {
                "status": "completed",
                "new_signals": len(new_signals),
                "changed_signals": 0,
                "removed_signals": 0,
                "total_signals": total_active,
                "sources_checked": sources_checked,
                "sources_failed": sources_failed,
            }

        except Exception as e:
            update_log.status = "failed"
            update_log.summary = str(e)
            self.db.commit()
            raise e
