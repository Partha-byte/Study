-- QB Master Global Leaderboard Schema (Cloudflare D1)
-- Guard #1: Indexed Top 100 + 100-bucket histogram to stay far under 5M reads/day & 10ms CPU

CREATE TABLE IF NOT EXISTS leaderboard_scores (
  user_id TEXT PRIMARY KEY,
  display_name TEXT NOT NULL,
  solved INTEGER NOT NULL CHECK (solved >= 0),
  correct INTEGER NOT NULL CHECK (correct >= 0 AND correct <= solved),
  streak INTEGER NOT NULL DEFAULT 0 CHECK (streak >= 0),
  score REAL NOT NULL DEFAULT 0,
  bucket INTEGER NOT NULL DEFAULT 0 CHECK (bucket >= 0 AND bucket <= 99),
  last_sync_date TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_lb_top
  ON leaderboard_scores (score DESC, solved DESC, updated_at ASC)
  WHERE solved >= 100;

CREATE TABLE IF NOT EXISTS score_buckets (
  bucket INTEGER PRIMARY KEY CHECK (bucket >= 0 AND bucket <= 99),
  cnt INTEGER NOT NULL DEFAULT 0
);

WITH RECURSIVE seq(n) AS (
  SELECT 0
  UNION ALL
  SELECT n + 1 FROM seq WHERE n < 99
)
INSERT OR IGNORE INTO score_buckets (bucket, cnt)
SELECT n, 0 FROM seq;
