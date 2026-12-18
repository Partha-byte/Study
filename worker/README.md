# QB Master Global Leaderboard Worker ($0 Free Tier)

## Deploy Steps
1. Create D1 database: `npx wrangler d1 create qb-master-lb`
2. Apply schema: `npx wrangler d1 execute qb-master-lb --remote --file=schema.sql`
3. Update `database_id` and `GOOGLE_CLIENT_ID` in `wrangler.toml`
4. Set secret salt (never commit): `npx wrangler secret put WORKER_SALT`
5. Deploy Worker: `npx wrangler deploy`

## Required Cloudflare Free Dashboard Rules
- **R2 Custom Domain / CDN Cache:** Serve `leaderboard.json` behind a custom domain with `Cache-Control: public, max-age=600, s-maxage=600` (Edge TTL 10 minutes) so Cloudflare CDN absorbs 99%+ reads and R2 Class B stays under `50k/month`.
- **WAF Rate Limiting (Free Tier):** Add rule matching `http.request.method eq "POST" and http.request.uri.path eq "/api/score"` → max **5 requests per 10 minutes per IP**, action **Block**.
- **Google Cloud Console OAuth:** Publish OAuth consent screen (`drive.appdata` non-sensitive scope) with homepage + privacy policy URL to lift the 100-user testing cap.
