// SML-2: Score My Landing on Railway. Plan with `railway config plan`, apply with
// `railway config apply`. Replaces GitHub Actions and GitHub Pages (JPH, Nov 29).
//
// web        the public site: server/app.py with the tail lookup off, serving the
//            published files it syncs from the Bucket's public/ prefix.
// collector  SML-4, SML-8: python -m debrief.railway every 3 h for the SF50 (Dockerfile.collector),
//            with a volume for the download cache. Secrets are preserve(): set on Railway,
//            never in this file.
// collector-more  SML-7: the same image for SR20, SR22, SR22T, PC-12 and TBM, state under
//            state-more/, its own cache volume.
// sml        the Bucket: state/ and state-more/ (private collector state and the id key),
//            public/<TYPE>/ (live site data, one folder and marker per type).
import { bucket, defineRailway, github, group, preserve, project, ref, service, volume } from "railway/iac";

export default defineRailway(() => {
  const store = bucket("sml", { region: "iad" });

  const web = service("web", {
    source: github("jhitchco/scoremylanding", { branch: "main" }),
    // The repo-root Dockerfile; its build runs the Python tests.
    build: { builder: "DOCKERFILE", dockerfilePath: "Dockerfile" },
    healthcheck: "/api/health",
    healthcheckTimeout: 120,
    replicas: 1,
    // Railway's generated domain first (`railway domain`); a custom domain is a
    // DNS change JPH approves separately.
    domains: [],
    env: {
      // Public mode: no ADS-B Exchange lookup, no refresh thread, no tail list.
      SML_LOOKUP: "0",
      SML_PUBLIC_PREFIX: "public/",
      SML_SYNC_MINUTES: "10",
      BUCKET: ref(store, "BUCKET"),
      ENDPOINT: ref(store, "ENDPOINT"),
      REGION: ref(store, "REGION"),
      ACCESS_KEY_ID: ref(store, "ACCESS_KEY_ID"),
      SECRET_ACCESS_KEY: ref(store, "SECRET_ACCESS_KEY"),
      // Alert signups (SML-11): the confirmation email goes out from the web service.
      SML_SITE_URL: "https://scoremylanding.up.railway.app/",
      SMTP_USER: preserve(),
      SMTP_PASS: preserve(),
      SMTP_HOST: preserve(),
      SMTP_FROM: preserve(),
      // Who gets the "someone signed up / unsubscribed" email (SML-13).
      SML_OWNER_EMAIL: preserve(),
    },
  });

  // Region and size as Railway created them; leaving them out reads as a destructive change.
  const cache = volume("collector-cache", { region: "iad", sizeMB: 50000 });

  const collector = service("collector", {
    source: github("jhitchco/scoremylanding", { branch: "main" }),
    // Its build runs the Python and JS tests.
    build: { builder: "DOCKERFILE", dockerfilePath: "Dockerfile.collector" },
    // Every 3 h (the old collect.yml slot). Railway skips
    // a run while the previous one is still going; SML_MAX_MINUTES keeps runs under 3 h.
    deploy: { cronSchedule: "23 */3 * * *", restartPolicyType: "NEVER" },
    volumeMounts: { "/data/cache": cache },
    env: {
      SML_TYPE: "SF50",
      SML_SINCE: "2025-10-13",
      SML_MAX_DAYS: "10",
      SML_MAX_MINUTES: "165",
      SML_CACHE: "/data/cache",
      // SML-8 cutover: this is the only collector and publishes the live site.
      SML_PUBLISH_PREFIX: "public/",
      // Post-flight emails (needs SML_SUBSCRIBERS and SMTP_* set on Railway).
      SML_NOTIFY: "1",
      SML_SITE_URL: "https://scoremylanding.up.railway.app/",
      BUCKET: ref(store, "BUCKET"),
      ENDPOINT: ref(store, "ENDPOINT"),
      REGION: ref(store, "REGION"),
      ACCESS_KEY_ID: ref(store, "ACCESS_KEY_ID"),
      SECRET_ACCESS_KEY: ref(store, "SECRET_ACCESS_KEY"),
      // Only for the one-time tools/migrate_plain_state.py; the id key then lives in
      // the Bucket (state/meta/key). Safe to delete from Railway afterwards.
      SML_SECRET: preserve(),
      SML_PRIORITY_DAYS: preserve(),
      // LADD/PIA tails to show anyway (an owner's own aircraft), comma separated.
      SML_SHOW_TAILS: preserve(),
      SML_SUBSCRIBERS: preserve(),
      SMTP_USER: preserve(),
      SMTP_PASS: preserve(),
      SMTP_HOST: preserve(),
      SMTP_FROM: preserve(),
    },
  });

  // SML-7: the other types in a second collector, so SF50 runs and emails are never slowed
  // down. Its own state prefix and cache; raw tracks are pruned once scored (big fleets).
  const moreCache = volume("collector-more-cache", { region: "iad", sizeMB: 20000 });

  const collectorMore = service("collector-more", {
    source: github("jhitchco/scoremylanding", { branch: "main" }),
    build: { builder: "DOCKERFILE", dockerfilePath: "Dockerfile.collector" },
    // 30 minutes after the SF50 collector.
    deploy: { cronSchedule: "53 */3 * * *", restartPolicyType: "NEVER" },
    volumeMounts: { "/data/cache": moreCache },
    env: {
      SML_TYPE: "SR20,SR22,SR22T,PC12,TBM",
      SML_SINCE: "2026-09-01",
      SML_MAX_DAYS: "10",
      SML_MAX_MINUTES: "165",
      SML_CACHE: "/data/cache",
      SML_STATE_PREFIX: "state-more/",
      SML_PRUNE_RAW: "1",
      SML_PUBLISH_PREFIX: "public/",
      SML_NOTIFY: "1",
      SML_SITE_URL: "https://scoremylanding.up.railway.app/",
      BUCKET: ref(store, "BUCKET"),
      ENDPOINT: ref(store, "ENDPOINT"),
      REGION: ref(store, "REGION"),
      ACCESS_KEY_ID: ref(store, "ACCESS_KEY_ID"),
      SECRET_ACCESS_KEY: ref(store, "SECRET_ACCESS_KEY"),
      SMTP_USER: preserve(),
      SMTP_PASS: preserve(),
      SMTP_HOST: preserve(),
      SMTP_FROM: preserve(),
    },
  });

  return project("scoremylanding", {
    resources: [group("Score My Landing", [web, collector, collectorMore, store, cache, moreCache])],
  });
});
