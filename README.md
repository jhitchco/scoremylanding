# Score my landing

Stabilized-approach scores for every landing by every Cirrus SF50, built from open ADS-B data and published at **https://scoremylanding.up.railway.app/**.

Each arrival is checked at the 1,000 ft and 500 ft gates: lined up, on a 3° path, sink under 1,000 fpm, speed within limits. Threshold crossing, touchdown point and float are scored too. Surface wind, gusts, winds aloft, night, IMC and runway length are shown as context for a fast or high arrival. The home page ranks the whole fleet; each aircraft has its own debrief with a percentile against the rest.

![vertical profile](docs/profile.png)

## How it works

```
adsb.lol daily archive (3.5 GB, streamed) ─┐
FAA registry: every US SF50 ───────────────┤  debrief.collect                 Railway Bucket (private state)
OurAirports runways ───────────────────────┼─> detect landings, measure  ──>  data/public/*.json  ──> Railway web
IEM METARs, Open-Meteo winds aloft ────────┘  gates, estimate IAS             (privacy-gated)       site/ scores at your Vref
```

- The Railway `collector` cron service (`python -m debrief.railway`) runs every 3 hours. It takes the newest days not yet processed (yesterday first, then backfilling to `SML_SINCE`), streams each day's adsb.lol archive, keeps only the registered SF50s, and scores every landing.
- State lives in a private Railway Bucket, one file per aircraft. Each run regenerates the public files from it, runs a privacy gate, and publishes to the Bucket, where the Railway `web` service picks them up.
- Scoring lives only in `site/score.js`, so the Vref slider re-scores everything in the browser, and `tools/summarize.js` uses the same code to build the fleet leaderboard.

## Privacy

- Aircraft are listed by tail number.
- Aircraft on the FAA LADD or PIA lists appear only under an anonymous ID such as `sf50-7c3a9e12` (an HMAC of the ICAO address with a private key, so it can't be reversed by hashing every tail), with airports and runways withheld. An owner can ask for their own LADD aircraft to be shown (`SML_SHOW_TAILS`).
- Not published: ICAO addresses, owners, exact times, raw METARs.
- `tools/privacy_check.py` fails the publish if a LADD/PIA tail, any tail outside its own aircraft's files, an ICAO address, a timestamp, a METAR or an owner field reaches the public files.

Anonymous IDs hide LADD/PIA tails, but someone who already knows where and when a given airplane flew could still match it to its landing history.

## Setup

Infrastructure is code in `.railway/railway.ts`: `npm install`, `railway link`, then `railway config plan` and `railway config apply`. The collector keeps its id key with its state in the Bucket (`state/meta/key`); losing it renames every LADD/PIA anonymous ID.

## Run it locally

```
pip install -r requirements.txt
export SML_NEW_KEY=1                        # first run only: makes data/meta/key
python -m debrief.collect --data data --day 2026-10-03
node tools/summarize.js data/public
mkdir _site; cp -r site/* _site/; cp -r data/public _site/data
python -m http.server -d _site 8080
```

For a private, on-demand lookup of any single tail from ADS-B Exchange (your own aircraft, for example), the Docker server in `server/` still works: `docker compose up -d`, then search a tail number on http://localhost:8000.

## Data sources and licenses

| Source | Used for | Terms |
|---|---|---|
| [adsb.lol](https://adsb.lol) open data | Tracks for the public site | ODbL 1.0. The scored data published here is shared under the same license. |
| FAA releasable aircraft database | Which ICAO addresses are SF50s | Public |
| OurAirports | Runway thresholds | Public domain |
| Iowa Environmental Mesonet | METAR history | Free |
| Open-Meteo | Winds aloft | Free tier with a daily limit; falls back to surface wind |
| ADS-B Exchange | Docker on-demand mode only | Personal use; not used for the public site |

Accuracy: airspeed is estimated from groundspeed minus modeled wind (about ±5 kt). ADS-B has no flap, gear, power or indicated airspeed. Heights use GPS altitude in 25 ft steps. Where receiver coverage stops before touchdown (common at small fields), the gates are scored and touchdown is not.
