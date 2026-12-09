-- Runs once, on first initialisation of the Postgres data volume.
CREATE EXTENSION IF NOT EXISTS vector;   -- pgvector: embedding storage + ANN indexes
CREATE EXTENSION IF NOT EXISTS pg_trgm;  -- trigram similarity, used for hybrid/keyword search
