from __future__ import annotations

import math
from pathlib import Path

import pytest

from app.ingestion.chunking.chunker import RecursiveChunker
from app.ingestion.embeddings.embedder import HashingEmbedder
from app.ingestion.loaders import (
    Block,
    UnsupportedDocumentError,
    load_document,
    sniff_matches_extension,
)
from app.ingestion.parsers.cleaner import clean_blocks, clean_text
from app.ingestion.parsers.metadata import infer_title

CORPUS = Path(__file__).resolve().parents[2] / "data" / "sample_corpus"


def test_markdown_loader_tracks_heading_path() -> None:
    md = (
        b"# Runbook\n\nIntro.\n\n## Errors\n\n### 502\n\nRestart the pods.\n\n"
        b"```\n# not a heading\n```\n"
    )
    parsed = load_document("r.md", md)
    assert parsed.title == "Runbook"
    headings = [b.heading for b in parsed.blocks]
    assert "Runbook > Errors > 502" in headings
    assert all("not a heading" not in (h or "") for h in headings)


@pytest.mark.parametrize(
    ("filename", "expected_title"),
    [
        ("engineering-onboarding-guide.pdf", "Engineering Onboarding Guide"),
        ("on-call-handbook.docx", "On-Call Handbook"),
        ("payments-api-runbook.md", "Payments API Runbook"),
    ],
)
def test_all_formats_parse(filename: str, expected_title: str) -> None:
    parsed = load_document(filename, (CORPUS / filename).read_bytes())
    parsed.blocks = clean_blocks(parsed.blocks)
    assert parsed.blocks
    assert infer_title(parsed, filename, None) == expected_title


def test_pdf_running_headers_and_page_numbers_removed() -> None:
    parsed = load_document("g.pdf", (CORPUS / "engineering-onboarding-guide.pdf").read_bytes())
    text = "\n".join(b.text for b in clean_blocks(parsed.blocks))
    assert "ACME Corp Internal" not in text
    assert "Page 1 of 3" not in text
    assert {b.page for b in parsed.blocks} == {1, 2, 3}


def test_unsupported_and_spoofed_files_rejected() -> None:
    with pytest.raises(UnsupportedDocumentError):
        load_document("malware.exe", b"MZ...")
    assert not sniff_matches_extension("fake.pdf", b"not a pdf")
    assert sniff_matches_extension("ok.md", b"# hello")


def test_clean_text_normalises() -> None:
    assert clean_text("infra-\nstructure\x00   ok\n\n\n\nend") == "infrastructure ok\n\nend"


def test_chunker_respects_size_sections_and_overlap() -> None:
    para = " ".join(f"Sentence number {i} explains a detail about the system." for i in range(60))
    blocks = [Block(text=para, heading="A"), Block(text="Short section.", heading="B")]
    chunks = RecursiveChunker(chunk_size=120, overlap=30).chunk(blocks)
    assert all(c.token_count <= 140 for c in chunks)
    assert chunks[-1].section == "B" and chunks[-1].text == "Short section."
    a_chunks = [c for c in chunks if c.section == "A"]
    assert len(a_chunks) > 3
    # overlap: the last unit of chunk n reappears at the start of chunk n+1
    last_unit = a_chunks[0].text.split("\n\n")[-1]
    assert a_chunks[1].text.startswith(a_chunks[1].text.split("\n\n")[0])
    assert last_unit in a_chunks[1].text
    assert [c.index for c in chunks] == list(range(len(chunks)))


def test_chunker_rejects_bad_config() -> None:
    with pytest.raises(ValueError):
        RecursiveChunker(chunk_size=50, overlap=50)


async def test_hashing_embedder_is_deterministic_normalised_and_meaningful() -> None:
    emb = HashingEmbedder()
    v1, v2, v3 = await emb.embed_documents(
        [
            "payments api returns 502 errors when the gateway pool is exhausted",
            "502 errors from the payments API: gateway connection pool exhausted",
            "remote work equipment stipend policy",
        ]
    )
    assert len(v1) == 384
    assert math.isclose(sum(x * x for x in v1), 1.0, rel_tol=1e-6)
    assert (
        await emb.embed_query("payments api returns 502 errors when the gateway pool is exhausted")
    ) == v1

    def cos(a: list[float], b: list[float]) -> float:
        return sum(x * y for x, y in zip(a, b, strict=True))

    assert cos(v1, v2) > cos(v1, v3) + 0.3
