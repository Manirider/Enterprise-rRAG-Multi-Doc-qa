"""Debug: why does the off-topic query clear the threshold?"""

from __future__ import annotations

import asyncio
import sys

sys.path.insert(0, "src")

from api.dependencies.container import Container
from core.config import Settings
from tests.helpers.factories import build_pdf, sample_report_pages
from tests.helpers.fakes import FakeEmbedder, FakeLLM, FakeVectorStore


async def main() -> None:
    settings = Settings(
        ENVIRONMENT="test",
        DATABASE_URL="sqlite+aiosqlite:///:memory:",
        OPENAI_API_KEY="test-key",
        QDRANT_URL="http://qdrant.invalid:6333",
        RATE_LIMIT_ENABLED=False,
        SCORE_THRESHOLD=0.35,
    )
    container = Container(settings)
    container.replace(embedder=FakeEmbedder(), llm=FakeLLM(), vector_store=FakeVectorStore())
    await container.startup()

    from services.ingestion.validators import IngestionInput

    data = build_pdf(sample_report_pages())
    item = IngestionInput(
        filename="annual_report.pdf", data=data, extension="pdf",
        content_type="application/pdf",
    )
    result = await container.pipeline.ingest(item)
    print("ingested:", result.chunks, "chunks")

    for query in (
        "What was total revenue in 2023?",
        "What is the airspeed velocity of a swallow?",
        "purple elephant quantum zebra",
    ):
        retrieval = await container.retriever.retrieve(query)
        print(
            f"\nquery={query!r}\n  has_context={retrieval.has_context} "
            f"outcome={retrieval.outcome} best={retrieval.best_score:.4f}"
        )
        for scored in retrieval.candidates[:3]:
            print(f"    {scored.score:.4f} {scored.chunk.text[:60]!r}")

    await container.shutdown()


asyncio.run(main())
