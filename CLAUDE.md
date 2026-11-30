# Notes for Claude

Repo: jhitchco/scoremylanding (public). Site: https://scoremylanding.up.railway.app (Railway). The old GitHub Pages URL forwards there.
Owner: Jeremy Hitchcock. His aircraft is N31SF (SF50, on LADD); it is shown by tail only because SML_SHOW_TAILS lists it.
He works on Windows PowerShell 5.1: give him `;` between commands, never `&&`.

## Layout
- `debrief/collect.py` fleet collector: day queue, adsb.lol ingest, per-aircraft encrypted state, `publish()` writes anonymized `data/public`.
- `debrief/adsblol.py` streams a day's adsb.lol release (split tar, resumable range requests) and extracts tracked ICAO addresses.
- `debrief/anon.py` keyed ids (HMAC of ICAO with the id key in `data/meta/key`, taken once from SML_SECRET), `shown()` (tail published unless LADD/PIA, plus SML_SHOW_TAILS), plain gzip JSON state (`read_obj`/`write_obj`, still reads an old sealed `.bin`), LADD/PIA flags.
- `debrief/analyze.py` landing / go-around / coverage-gap detection, gate measurement. Go-arounds are measured like landings up to the low point (`ga.low_ft`, `ga.low_x`, `ga.kind`); `rep` counts arrivals at the same airport within 45 min. Profile rows are `[track nm, height, est IAS, cross-track ft, track error deg, along-track nm]`.
- `debrief/fleet.py` FAA registry (`fleet_registry(cache, "SF50")` returns {hex: tail}).
- `site/` static front end. `score.js` is the only scoring implementation; `app.js` is the leaderboard and detail view (tails from `index.json`; no owner unlock; flown path colored by estimated airspeed, SML-9; alerts signup form). SML-14 permalinks: `/TAIL/date/AIRPORT-RUNWAY` (`-2` for a second one that day, `-ga` for go-arounds; `/ID/date/N` when airports are withheld); `server/app.py` PERMALINK serves the page for those paths, `index.html` has `<base href="/">`. Old `?ac=&l=` links still work and get rewritten. Never put an exact time in a link.
- `tools/summarize.js` fleet.json (per-aircraft averages at every Vref). `tools/privacy_check.py` deploy gate.
- No GitHub Actions. The `data` branch is the read-only, encrypted pre-Railway archive.
- `debrief/railway.py` one Railway collector run (`Dockerfile.collector`, cron every 3 h): pull `state/` from the Bucket, collect, summarize, privacy gate, optional emails (`SML_NOTIFY=1`), push state (even if the gate fails), then mirror `data/public` to `SML_PUBLISH_PREFIX` with `publish.json` last. Refuses to start with no state in the Bucket. One-time tools: `tools/import_data_branch.py` (copy the `data` branch into the Bucket) and `tools/migrate_plain_state.py` (decrypt it with SML_SECRET, SML-8; done 2026-11-30, the state is plain now).
- `debrief/notify.py` + `tools/notify_render.js` post-flight email after each run, to confirmed site signups plus the SML_SUBSCRIBERS variable (`TAIL[:VREF]=email`); SML_NOTIFY=1 turns it on. Only flights from the last 4 days are sent; sent state is `state/notify.json.gz`, keyed by tail (variable) or `sub:<token>` (signup). Logs must never name an address or a LADD/PIA tail.
- `debrief/alerts.py` site signups (SML-11): double opt-in, `alerts/pending/` and `alerts/subs/<token>.json` in the Bucket, one unsubscribe link per subscription. Server endpoints `POST /api/alerts`, `/api/alerts/confirm`, `/api/alerts/unsubscribe`, rate limited per IP and per address. Not offered for LADD/PIA aircraft. SML-13: the web service emails `SML_OWNER_EMAIL` (Jeremy) when a signup is confirmed or a confirmed one unsubscribes, with the address, tail and total count.
- `debrief/mail.py` SMTP. Both services use SendGrid (`smtp.sendgrid.net`, user `apikey`, the Starlight key) from `Score My Landing <jeremy@newnorthvc.com>`; the SMTP_* variables are on `web` and `collector`.
- `server/` + Docker: the web server. With `SML_LOOKUP=0` (Railway `web`) it is the public site: no tail lookup, no refresh thread, no tail list in `/api/health`, and a thread that syncs published files from the Bucket `public/` prefix when `publish.json` changes. With the lookup on it is the private ADS-B Exchange lookup by tail (SML-3 puts that behind sign-in).
- `debrief/bucket.py` Railway Bucket (S3) helpers: pull, push (optional mirror, refuses an empty folder, marker uploaded last), read_text. Uses Railway's BUCKET/ENDPOINT/REGION/ACCESS_KEY_ID/SECRET_ACCESS_KEY.
- `.railway/railway.ts` Railway infrastructure as code (`npm install`, then `railway config plan` / `apply`). Moving off GitHub Actions and Pages: SML-2 web service and Bucket, SML-4 collector cron, SML-5 cutover. The Dockerfile build runs the Python tests, so a failing test never deploys.
- `debrief/owners.py` owner-change dates per tail in `data/meta/owner_since.json.gz` (Bucket); the repo's encrypted `owner_since.bin` is read only by the migration. Days to process before the queue come from the `SML_PRIORITY_DAYS` variable (or a local, untracked `priority_days.txt`); never commit the list, it reveals one aircraft's flying days. `tails.txt` is the lookup server's tracked tails.

- `ANALYSIS_VERSION` in collect.py: bump it when stored fields change; days processed under an older version are re-queued behind new days. Go-around categories (practice, weather, over the runway) live in `site/score.js` so they can be tuned without reprocessing.

## Rules
- Never use em dashes in copy, comments or UI text.
- In `data/public`, a tail appears only as its own aircraft's `tail` (never LADD/PIA unless in SML_SHOW_TAILS); never ICAO, owner, exact time, METAR; no airport/runway/elevation for LADD/PIA aircraft. Extend `tools/privacy_check.py` when adding fields.
- Landing JSON is a contract between `analyze.measure()`, `collect.public_landing()`, `site/score.js` and `site/app.js`. Change them together; keep tests passing.
- Never print or commit SML_SECRET or the id key (`state/meta/key`). Private state never goes into git.
- Run `python -m unittest discover -s tests` and `node tests/score.test.js` before committing (`pip install -r requirements.txt` first; without fastapi the server tests skip).
- Work in the Score My Landing Queue in Notion: one branch per ticket (`sml-<n>-slug`), PR into main, Jeremy merges.

## Aircraft types (SML-7)
- Types on the site: SF50, SR20, SR22, SR22T, PC12, TBM (`aircraft.SCORED` holds the FAA registry match rules; the FAA lists every TBM as "TBM 700", and the manufacturer rule keeps Grumman's TBM-3 out). Ids are `<type>-<hmac>` (`sr22t-1a2b3c4d`).
- Two collectors: `collector` (SF50, state under `state/`, since 2025-10-13) and `collector-more` (the rest, `SML_STATE_PREFIX=state-more/`, since 2026-09-01, `SML_PRUNE_RAW=1` deletes raw tracks once a day and the next are scored). One run reads each ADS-B day once for all its types.
- Each type publishes to `public/<TYPE>/` with its own `publish.json`; the web service syncs only the types whose marker changed into `data/<TYPE>/`, writes `data/types.json` and keeps a tail lookup across types (`/api/find?q=`).
- Site: type switcher (`?type=SR22`); an aircraft's type comes from its id prefix or `/api/find`.

## Ideas not built yet
- Non-US SF50s (needs a type lookup beyond the FAA registry, e.g. the tar1090 aircraft database).
- Baro altitude plus METAR altimeter as the touchdown reference when coverage ends early.
- Avionics data-log import for real IAS, flaps and gear.
