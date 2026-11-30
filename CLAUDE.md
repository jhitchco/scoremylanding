# Notes for Claude

Repo: jhitchco/scoremylanding (public). Site: https://jhitchco.github.io/scoremylanding/ (Railway: https://scoremylanding.up.railway.app, live data after the SML-5 cutover)
Owner: Jeremy Hitchcock. His aircraft is N31SF (SF50, on LADD); it is anonymized like every other aircraft.
He works on Windows PowerShell 5.1: give him `;` between commands, never `&&`.

## Layout
- `debrief/collect.py` fleet collector: day queue, adsb.lol ingest, per-aircraft encrypted state, `publish()` writes anonymized `data/public`.
- `debrief/adsblol.py` streams a day's adsb.lol release (split tar, resumable range requests) and extracts tracked ICAO addresses.
- `debrief/anon.py` pseudonyms (HMAC of ICAO with SML_SECRET), AES-GCM seal/unseal (gzip inside), LADD/PIA flags.
- `debrief/analyze.py` landing / go-around / coverage-gap detection, gate measurement. Go-arounds are measured like landings up to the low point (`ga.low_ft`, `ga.low_x`, `ga.kind`); `rep` counts arrivals at the same airport within 45 min. Profile rows are `[track nm, height, est IAS, cross-track ft, track error deg, along-track nm]`.
- `debrief/fleet.py` FAA registry (`fleet_registry(cache, "SF50")` returns {hex: tail}).
- `site/` static front end. `score.js` is the only scoring implementation; `app.js` is the leaderboard, detail view and owner unlock (WebCrypto).
- `tools/summarize.js` fleet.json (per-aircraft averages at every Vref). `tools/privacy_check.py` deploy gate.
- `.github/workflows/collect.yml` every 3 h; state on the `data` branch (force-pushed single commit). Being replaced by the Railway `collector` (SML-5 turns it off).
- `debrief/railway.py` one Railway collector run (`Dockerfile.collector`, cron every 3 h): pull `state/` from the Bucket, collect, summarize, privacy gate, optional emails (`SML_NOTIFY=1`), push state (even if the gate fails), then mirror `data/public` to `SML_PUBLISH_PREFIX` with `publish.json` last. Refuses to start with no state in the Bucket. `tools/import_data_branch.py` is the one-time copy of the `data` branch into the Bucket.
- `debrief/notify.py` + `tools/notify_render.js` post-flight email after each run. Secrets: SML_SUBSCRIBERS (`TAIL[:VREF]=email`), SMTP_USER, SMTP_PASS (Gmail app password), optional SMTP_HOST/SMTP_FROM. Only flights from the last 4 days are sent; sent state is `state/notify.bin`. Logs must never name a tail or address (Actions logs are public).
- `server/` + Docker: the web server. With `SML_LOOKUP=0` (Railway `web`) it is the public site: no tail lookup, no refresh thread, no tail list in `/api/health`, and a thread that syncs published files from the Bucket `public/` prefix when `publish.json` changes. With the lookup on it is the private ADS-B Exchange lookup by tail (SML-3 puts that behind sign-in).
- `debrief/bucket.py` Railway Bucket (S3) helpers: pull, push (optional mirror, refuses an empty folder, marker uploaded last), read_text. Uses Railway's BUCKET/ENDPOINT/REGION/ACCESS_KEY_ID/SECRET_ACCESS_KEY.
- `.railway/railway.ts` Railway infrastructure as code (`npm install`, then `railway config plan` / `apply`). Moving off GitHub Actions and Pages: SML-2 web service and Bucket, SML-4 collector cron, SML-5 cutover. The Dockerfile build runs the Python tests, so a failing test never deploys.
- `debrief/owners.py` reads `owner_since.bin` (owner-change dates per tail, encrypted with SML_SECRET). Days to process before the queue come from the `SML_PRIORITY_DAYS` variable (or a local, untracked `priority_days.txt`); never commit the list, it reveals one aircraft's flying days. `tails.txt` is the lookup server's tracked tails.

- `ANALYSIS_VERSION` in collect.py: bump it when stored fields change; days processed under an older version are re-queued behind new days. Go-around categories (practice, weather, over the runway) live in `site/score.js` so they can be tuned without reprocessing.

## Rules
- Never use em dashes in copy, comments or UI text.
- Nothing identifying may reach `data/public`: no tail, ICAO, owner, exact time, METAR; no airport/runway/elevation for LADD/PIA aircraft. Extend `tools/privacy_check.py` when adding fields.
- Landing JSON is a contract between `analyze.measure()`, `collect.public_landing()`, `site/score.js` and `site/app.js`. Change them together; keep tests passing.
- Never print or commit SML_SECRET.
- Run `python -m unittest discover -s tests` and `node tests/score.test.js` before committing (`pip install -r requirements.txt` first; without fastapi the server tests skip).
- Work in the Score My Landing Queue in Notion: one branch per ticket (`sml-<n>-slug`), PR into main, Jeremy merges.

## Ideas not built yet
- Non-US SF50s (needs a type lookup beyond the FAA registry, e.g. the tar1090 aircraft database).
- Other types (`--type` works if aircraft.py has a Vref table), with a type switcher on the site.
- Baro altitude plus METAR altimeter as the touchdown reference when coverage ends early.
- Avionics data-log import for real IAS, flaps and gear.
