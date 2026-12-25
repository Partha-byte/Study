// QB Master Global Leaderboard Worker ($0 Free Tier Architecture)
// Implements all 5 Auditor guards:
// 1) Indexed Top 100 + 100-bucket histogram (atomic db.batch(), ~200 rows read/cron, <2ms CPU)
// 2) Client enforces once-a-day sync throttle; server enforces last_sync_date deltas
// 3) R2 leaderboard.json served with Cache-Control: public, max-age=600, s-maxage=600
// 4) Google ID Token verification via cached JWKS (oauth2/v3/certs) + server-derived SHA-256 user_id
// 5) Server-side plausibility guards + display_name sanitization (pair with Cloudflare WAF rate limit)

const GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs";
const GOOGLE_ISSUERS = new Set(["https://accounts.google.com", "accounts.google.com"]);
const JWKS_TTL_MS = 3600 * 1000;
const JWKS_FORCE_REFRESH_MIN_MS = 60 * 1000;
const MAX_BODY_BYTES = 4096;
const LB_CACHE_CONTROL = "public, max-age=600, s-maxage=600";
const MIN_SOLVED_TOP100 = 100;
const MAX_DAILY_DELTA_SOLVED = 500;
const MAX_INITIAL_SOLVED = 50000;
const MAX_INITIAL_STREAK = 365;
const CORS_HEADERS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type, Authorization",
  "Access-Control-Max-Age": "86400",
};

function daysBetweenUtc(fromDateStr, toDateStr) {
  const a = Date.parse(`${fromDateStr}T00:00:00Z`);
  const b = Date.parse(`${toDateStr}T00:00:00Z`);
  if (!Number.isFinite(a) || !Number.isFinite(b) || b <= a) return 0;
  return Math.floor((b - a) / (24 * 3600 * 1000));
}

let _jwksCache = { keys: null, fetchedAt: 0, lastForceRefreshAt: 0 };

export function sanitizeDisplayName(raw) {
  if (typeof raw !== "string") return "শিক্ষার্থী";
  // Strip control characters and collapse whitespace
  const cleaned = raw
    .replace(/[\u0000-\u001F\u007F-\u009F\u2028\u2029<>]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  if (!cleaned) return "শিক্ষার্থী";
  return [...cleaned].slice(0, 24).join("");
}

export function computeScoreAndBucket(correct, solved, streak) {
  if (!Number.isFinite(solved) || solved <= 0 || !Number.isFinite(correct) || correct < 0) {
    return { score: 0, bucket: 0 };
  }
  const c = Math.min(correct, solved);
  const acc = c / solved; // 0..1
  const volBonus = Math.min(3000, Math.log10(solved + 1) * 900); // 0..3000
  const streakBonus = Math.min(1000, Math.max(0, streak || 0) * 20); // 0..1000
  const score = Math.round((acc * 6000 + volBonus + streakBonus) * 10) / 10;
  const clamped = Math.max(0, Math.min(9999.9, score));
  const bucket = Math.max(0, Math.min(99, Math.floor(clamped / 100)));
  return { score: clamped, bucket };
}

export function validateSubmission(prev, next, todayStr) {
  if (!next || typeof next !== "object") {
    return { ok: false, error: "Invalid payload" };
  }
  const solved = Number(next.solved);
  const correct = Number(next.correct);
  const streak = Number(next.streak ?? 0);

  if (!Number.isInteger(solved) || !Number.isInteger(correct) || !Number.isInteger(streak)) {
    return { ok: false, error: "solved, correct, streak must be integers" };
  }
  if (solved < 0 || correct < 0 || correct > solved || streak < 0) {
    return { ok: false, error: "Out-of-range score values" };
  }
  if (typeof todayStr !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(todayStr)) {
    return { ok: false, error: "Invalid server date" };
  }

  if (!prev) {
    if (solved > MAX_INITIAL_SOLVED) {
      return { ok: false, error: `Initial solved exceeds cap (${MAX_INITIAL_SOLVED})` };
    }
    if (streak > MAX_INITIAL_STREAK) {
      return { ok: false, error: `Initial streak exceeds cap (${MAX_INITIAL_STREAK})` };
    }
    if (streak > solved) {
      return { ok: false, error: "Initial streak cannot exceed solved count" };
    }
    return { ok: true, solved, correct, streak };
  }

  if (prev.last_sync_date === todayStr) {
    return { ok: false, error: "Already synced today", status: 429 };
  }
  if (solved < prev.solved) {
    return { ok: false, error: "Score cannot decrease" };
  }
  const daysElapsed = Math.max(1, Math.min(7, daysBetweenUtc(prev.last_sync_date, todayStr)));
  const maxDeltaSolved = daysElapsed * MAX_DAILY_DELTA_SOLVED;
  const deltaSolved = solved - prev.solved;
  if (deltaSolved > maxDeltaSolved) {
    return { ok: false, error: `delta_solved exceeds ${maxDeltaSolved} for ${daysElapsed} day(s)` };
  }
  if (correct < prev.correct) {
    const correctDrop = prev.correct - correct;
    if (deltaSolved <= 0 || correctDrop > maxDeltaSolved) {
      return { ok: false, error: "Score cannot decrease" };
    }
  }
  const deltaStreak = streak - prev.streak;
  if (deltaStreak > daysElapsed) {
    return { ok: false, error: `delta_streak exceeds ${daysElapsed} for ${daysElapsed} day(s)` };
  }
  return { ok: true, solved, correct, streak };
}

function base64UrlToUint8Array(b64url) {
  const b64 = b64url.replace(/-/g, "+").replace(/_/g, "/");
  const padded = b64 + "=".repeat((4 - (b64.length % 4)) % 4);
  const bin = atob(padded);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

function decodeJwtPart(b64url) {
  const bytes = base64UrlToUint8Array(b64url);
  return JSON.parse(new TextDecoder().decode(bytes));
}

async function getGoogleJwks(fetchFn = fetch, nowMs = Date.now(), forceRefresh = false) {
  if (!forceRefresh && _jwksCache.keys && nowMs - _jwksCache.fetchedAt < JWKS_TTL_MS) {
    return _jwksCache.keys;
  }
  if (forceRefresh && _jwksCache.keys && nowMs - _jwksCache.lastForceRefreshAt < JWKS_FORCE_REFRESH_MIN_MS) {
    return _jwksCache.keys;
  }
  const res = await fetchFn(GOOGLE_JWKS_URL);
  if (!res.ok) throw new Error(`JWKS fetch failed (${res.status})`);
  const data = await res.json();
  if (!data || !Array.isArray(data.keys)) throw new Error("Invalid JWKS payload");
  _jwksCache = {
    keys: data.keys,
    fetchedAt: nowMs,
    lastForceRefreshAt: forceRefresh ? nowMs : _jwksCache.lastForceRefreshAt,
  };
  return data.keys;
}

export async function verifyGoogleIdToken(token, { clientId, fetchFn = fetch, nowSec = Math.floor(Date.now() / 1000) } = {}) {
  if (!token || typeof token !== "string") throw new Error("Missing ID token");
  if (!clientId) throw new Error("Server GOOGLE_CLIENT_ID not configured");
  const parts = token.split(".");
  if (parts.length !== 3) throw new Error("Malformed JWT");

  const header = decodeJwtPart(parts[0]);
  const payload = decodeJwtPart(parts[1]);

  if (header.alg !== "RS256" || !header.kid) throw new Error("Unsupported JWT alg/kid");
  if (!GOOGLE_ISSUERS.has(payload.iss)) throw new Error("Invalid token issuer");
  if (payload.aud !== clientId) throw new Error("Token audience mismatch");
  if (!payload.sub || typeof payload.sub !== "string") throw new Error("Missing sub claim");
  if (!Number.isFinite(payload.exp) || payload.exp <= nowSec) throw new Error("Token expired");

  let keys = await getGoogleJwks(fetchFn, nowSec * 1000, false);
  let jwk = keys.find(k => k.kid === header.kid && k.kty === "RSA");
  if (!jwk) {
    keys = await getGoogleJwks(fetchFn, nowSec * 1000, true);
    jwk = keys.find(k => k.kid === header.kid && k.kty === "RSA");
  }
  if (!jwk) throw new Error("Signing key not found in Google JWKS");

  const cryptoKey = await crypto.subtle.importKey(
    "jwk",
    jwk,
    { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
    false,
    ["verify"]
  );
  const signingInput = new TextEncoder().encode(`${parts[0]}.${parts[1]}`);
  const signature = base64UrlToUint8Array(parts[2]);
  const valid = await crypto.subtle.verify("RSASSA-PKCS1-v1_5", cryptoKey, signature, signingInput);
  if (!valid) throw new Error("Invalid JWT signature");

  return { sub: payload.sub, name: payload.name || "" };
}

export async function deriveUserId(sub, salt) {
  if (!sub || !salt) throw new Error("sub and WORKER_SALT are required");
  const data = new TextEncoder().encode(`${sub}:${salt}`);
  const digest = await crypto.subtle.digest("SHA-256", data);
  return [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, "0")).join("");
}

export function buildLeaderboardSnapshot({ topRows = [], bucketRows = [], generatedAt = new Date().toISOString() }) {
  const buckets = new Array(100).fill(0);
  let totalUsers = 0;
  for (const row of bucketRows) {
    const b = Number(row.bucket);
    const c = Math.max(0, Number(row.cnt) || 0);
    if (Number.isInteger(b) && b >= 0 && b <= 99) {
      buckets[b] = c;
      totalUsers += c;
    }
  }
  const top100 = topRows.slice(0, 100).map((r, idx) => ({
    rank: idx + 1,
    name: sanitizeDisplayName(r.display_name),
    score: Number(r.score) || 0,
    solved: Number(r.solved) || 0,
    correct: Number(r.correct) || 0,
    accuracy: r.solved > 0 ? Math.round((Number(r.correct) / Number(r.solved)) * 1000) / 10 : 0,
    streak: Number(r.streak) || 0,
  }));
  return {
    schema: 1,
    generatedAt,
    minSolvedTop100: MIN_SOLVED_TOP100,
    totalUsers,
    buckets,
    top100,
  };
}

function jsonRes(obj, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      ...CORS_HEADERS,
      ...extraHeaders,
    },
  });
}

async function handleScorePost(request, env) {
  const clHeader = request.headers.get("Content-Length");
  if (clHeader !== null && Number.isFinite(Number(clHeader)) && Number(clHeader) > MAX_BODY_BYTES) {
    return jsonRes({ ok: false, error: "Payload too large" }, 413);
  }

  const auth = request.headers.get("Authorization") || "";
  const match = auth.match(/^Bearer\s+(.+)$/i);
  if (!match) return jsonRes({ ok: false, error: "Missing Bearer token" }, 401);

  let verified;
  try {
    verified = await verifyGoogleIdToken(match[1], { clientId: env.GOOGLE_CLIENT_ID });
  } catch (err) {
    return jsonRes({ ok: false, error: err.message || "Unauthorized" }, 401);
  }

  let rawBody;
  try {
    rawBody = await request.text();
  } catch {
    return jsonRes({ ok: false, error: "Failed to read body" }, 400);
  }
  if (new TextEncoder().encode(rawBody).byteLength > MAX_BODY_BYTES) {
    return jsonRes({ ok: false, error: "Payload too large" }, 413);
  }

  let body;
  try {
    body = JSON.parse(rawBody);
  } catch {
    return jsonRes({ ok: false, error: "Invalid JSON body" }, 400);
  }

  let userId;
  try {
    userId = await deriveUserId(verified.sub, env.WORKER_SALT);
  } catch (err) {
    return jsonRes({ ok: false, error: err.message || "Server configuration error" }, 500);
  }
  const todayStr = new Date().toISOString().slice(0, 10);

  const prev = await env.DB
    .prepare("SELECT solved, correct, streak, bucket, last_sync_date FROM leaderboard_scores WHERE user_id = ?")
    .bind(userId)
    .first();

  const check = validateSubmission(prev, body, todayStr);
  if (!check.ok) {
    return jsonRes({ ok: false, error: check.error }, check.status || 400);
  }

  const displayName = sanitizeDisplayName(body.displayName || verified.name);
  const { score, bucket } = computeScoreAndBucket(check.correct, check.solved, check.streak);
  const nowSec = Math.floor(Date.now() / 1000);

  const upsertRes = await env.DB.prepare(
    `INSERT INTO leaderboard_scores (user_id, display_name, solved, correct, streak, score, bucket, last_sync_date, updated_at)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT(user_id) DO UPDATE SET
       display_name = excluded.display_name,
       solved = excluded.solved,
       correct = excluded.correct,
       streak = excluded.streak,
       score = excluded.score,
       bucket = excluded.bucket,
       last_sync_date = excluded.last_sync_date,
       updated_at = excluded.updated_at
     WHERE leaderboard_scores.last_sync_date < excluded.last_sync_date`
  ).bind(userId, displayName, check.solved, check.correct, check.streak, score, bucket, todayStr, nowSec).run();

  if (Number(upsertRes?.meta?.changes || 0) === 0) {
    return jsonRes({ ok: false, error: "Already synced today" }, 429);
  }

  const bucketStmts = [];
  if (!prev) {
    bucketStmts.push(env.DB.prepare("UPDATE score_buckets SET cnt = cnt + 1 WHERE bucket = ?").bind(bucket));
  } else if (prev.bucket !== bucket) {
    bucketStmts.push(env.DB.prepare("UPDATE score_buckets SET cnt = MAX(0, cnt - 1) WHERE bucket = ?").bind(prev.bucket));
    bucketStmts.push(env.DB.prepare("UPDATE score_buckets SET cnt = cnt + 1 WHERE bucket = ?").bind(bucket));
  }
  if (bucketStmts.length) {
    await env.DB.batch(bucketStmts);
  }
  return jsonRes({ ok: true, score, bucket, syncedDate: todayStr });
}

async function rebuildAndPublishLeaderboard(env) {
  const topRes = await env.DB
    .prepare(
      `SELECT display_name, solved, correct, streak, score
       FROM leaderboard_scores
       WHERE solved >= ?
       ORDER BY score DESC, solved DESC, updated_at ASC
       LIMIT 100`
    )
    .bind(MIN_SOLVED_TOP100)
    .all();

  const bucketRes = await env.DB
    .prepare("SELECT bucket, cnt FROM score_buckets ORDER BY bucket ASC")
    .all();

  const snapshot = buildLeaderboardSnapshot({
    topRows: topRes.results || [],
    bucketRows: bucketRes.results || [],
  });

  const key = env.LB_OBJECT_KEY || "leaderboard.json";
  await env.LB_BUCKET.put(key, JSON.stringify(snapshot), {
    httpMetadata: {
      contentType: "application/json; charset=utf-8",
      cacheControl: LB_CACHE_CONTROL,
    },
  });
  return snapshot;
}

export default {
  async fetch(request, env) {
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS_HEADERS });
    }
    const url = new URL(request.url);
    if (request.method === "POST" && url.pathname === "/api/score") {
      return handleScorePost(request, env);
    }
    if (request.method === "GET" && url.pathname === "/leaderboard.json") {
      const key = env.LB_OBJECT_KEY || "leaderboard.json";
      const obj = await env.LB_BUCKET.get(key);
      if (!obj) {
        return jsonRes(buildLeaderboardSnapshot({}), 200, { "Cache-Control": "public, max-age=60, s-maxage=60" });
      }
      return new Response(obj.body, {
        status: 200,
        headers: {
          "Content-Type": "application/json; charset=utf-8",
          "Cache-Control": LB_CACHE_CONTROL,
          ...CORS_HEADERS,
        },
      });
    }
    return jsonRes({ ok: false, error: "Not found" }, 404);
  },

  async scheduled(_event, env, ctx) {
    ctx.waitUntil(rebuildAndPublishLeaderboard(env));
  },
};
