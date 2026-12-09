# Phase 2 — Document ingestion

## 1. What we built

A pipeline that turns uploaded PDF, DOCX, Markdown and TXT files into
access-controlled, searchable vector chunks:

```
upload ─► validate (size, type, magic bytes, ACL) ─► dedupe (SHA-256) ─► store raw ─► 202 Accepted
                                                                              │ async (Kafka / background)
parse ─► clean ─► metadata ─► chunk ─► embed (batched) ─► replace chunks ─► status = ready
```

Every chunk stores: document id, chunk id, title, source, department, security
level, doc type, section heading path, page, token count, timestamp, its
384-dimension embedding and a generated full-text `tsvector`.

## 2. Files

| File | Responsibility |
|---|---|
| `app/ingestion/loaders/__init__.py` | format loaders → `ParsedDocument(blocks=[Block(text, heading, page)])`, magic-byte sniffing |
| `app/ingestion/parsers/cleaner.py` | Unicode NFKC, control chars, de-hyphenation, whitespace, PDF header/footer removal |
| `app/ingestion/parsers/metadata.py` | title inference, keywords, headings, counts |
| `app/ingestion/chunking/chunker.py` | structure-aware recursive chunker with overlap |
| `app/ingestion/embeddings/embedder.py` | `Embedder` interface, `HashingEmbedder`, `OpenAIEmbedder` |
| `app/ingestion/pipeline.py` | `register_upload` (sync) and `process` (async, idempotent) |
| `app/database/models.py` | `Document`, `DocumentChunk` (pgvector + generated tsvector, HNSW + GIN indexes) |
| `migrations/versions/20261006_0001_initial_schema.py` | schema incl. `CREATE EXTENSION vector` |
| `app/api/documents.py` | upload / get / list / reprocess / delete |

## 3. Key code explained

**Loaders keep structure.** `load_markdown` walks lines, tracks a heading stack
and emits a block per section with a path like `Payments API Runbook > 502 Bad
Gateway errors`. Code fences are skipped so `# comment` inside code is not a
heading. `load_docx` maps Word heading styles the same way; `load_pdf` emits one
block per page so citations can say "page 2".

**Cleaning PDFs.** `remove_repeated_page_lines` counts short lines that appear
on ≥60% of pages (running headers like "ACME Corp Internal", footers like "Page 1 of 3")
and drops them — otherwise every chunk carries boilerplate that pollutes retrieval.

**Chunking.** `RecursiveChunker._units` splits into paragraphs, then sentences for
oversized paragraphs, then word windows as a last resort. `_chunk_block` packs units
up to `chunk_size` tokens and starts the next chunk with `overlap` tokens of trailing
sentences. Chunks never cross a block (section/page) boundary.

**Contextual chunk headers.** The pipeline embeds `title + section + text` but
stores only `text`. A chunk that says "Restart the pods gradually" is now
retrievable for "payments 502" because its heading carries that context.

**Idempotent processing.** `process()` deletes the document's existing chunks and
inserts the new set in one transaction. A redelivered Kafka event or an admin
"reprocess" produces the same end state.

**Upload guardrails.** `validate()` rejects: empty/oversized files, unknown types,
content whose magic bytes contradict the extension (`fake.pdf`), and — importantly —
uploads into a department the uploader doesn't belong to or above their clearance
(prevents *data planting*: injecting instructions into another team's corpus).

## 4. Why this is production-appropriate

* The request path does only cheap validation; heavy parsing/embedding is async.
* Content-hash dedupe prevents duplicate vectors from re-uploads.
* ACL metadata is supplied and validated, never inferred from content.
* Embeddings are batched; the embedder is swappable behind one interface.
* Raw bytes are retained so documents can be re-chunked/re-embedded later
  (in AWS this column becomes an S3 key; the bucket already exists in Terraform).

## 5. Alternatives and trade-offs

| Decision | Alternative | Trade-off |
|---|---|---|
| Structure-aware recursive chunking | Fixed-size windows; semantic chunking (embedding similarity breaks) | Fixed windows split sentences/sections; semantic chunking costs an embedding pass per sentence |
| 350 tokens, 50 overlap | 512–1,000 tokens | Larger chunks give more context per hit but dilute similarity and waste context budget |
| pypdf | unstructured.io, PyMuPDF, AWS Textract | Textract handles scans/tables (OCR) at a per-page cost; pypdf is free but text-layer only |
| Hashing embedder (local) | sentence-transformers (e5/bge), OpenAI | Hashing is deterministic and free but lexical; neural embedders capture paraphrase |
| Raw bytes in Postgres | S3 object + key | Simple locally; S3 is the right home at scale (bucket provisioned) |

## 6. Commands

```bash
make migrate && make seed            # ingests data/sample_corpus (14 docs, 3 formats)
curl -X POST localhost:8000/api/v1/documents -H "Authorization: Bearer $TOKEN" \
  -F file=@data/sample_corpus/payments-api-runbook.md \
  -F department=engineering -F security_level=1 -F doc_type=runbook
pytest tests/unit/test_ingestion.py -q
```

## 7. Expected output (real)

Seeding:

```
ingestion.completed  chunks=3 document_id=618bdfba-… embedder=hashing-v1   (engineering-onboarding-guide.pdf)
ingestion.completed  chunks=3 document_id=ac345c10-… embedder=hashing-v1   (on-call-handbook.docx)
```

Chunks of the runbook keep their heading path:

```
[2] section='Payments API Runbook > 502 Bad Gateway errors' tokens=212 :: 'A spike of 502 errors from payments-api…'
```

Upload responses: `202 {"id": "...", "status": "pending", "processing": "background"}`;
a second identical upload returns `409 duplicate_document`.

## 8. Interview questions

1. **How do you choose chunk size and overlap?** Start ~300–500 tokens, measure recall@k/faithfulness on a golden set, tune. Overlap protects facts spanning boundaries; too much wastes budget and duplicates hits.
2. **Why keep heading paths?** They give tiny chunks semantic context (embedded as "contextual headers") and make citations precise.
3. **How do you handle scanned PDFs?** Detect empty text layers (we raise a clear error) and route to OCR (Textract/Tesseract) as a separate pipeline step.
4. **What happens when you change embedding models?** Old and new vectors aren't comparable: re-embed everything (we record the embedder per document), ideally into a new column/index and switch atomically.
5. **How do you make ingestion idempotent?** Deterministic replace-by-document in one transaction + content-hash dedupe + consumer-side event ids.
6. **How do you stop someone poisoning the knowledge base?** Upload ACLs (own department, ≤ own clearance), audit logs, indirect-injection neutralisation at retrieval, and validation of answers.
7. **Why store chunk ACL fields denormalised?** So the vector search query filters by them directly with an index, instead of joining at query time.
8. **What indexes back retrieval?** HNSW (`vector_cosine_ops`, m=16, ef_construction=64) on embeddings, GIN on the generated `tsvector`, B-tree on (department, security_level).
