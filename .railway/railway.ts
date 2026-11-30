// SML-2: Score My Landing on Railway. Plan with `railway config plan`, apply with
// `railway config apply`. Replaces GitHub Actions and GitHub Pages (JPH, Nov 29).
//
// web        the public site: server/app.py with the tail lookup off, serving the
//            published files it syncs from the Bucket's public/ prefix.
// collector  SML-4: python -m debrief.railway every 3 h (Dockerfile.collector), with a
//            volume for the download cache. Secrets are preserve(): set on Railway,
//            never in this file.
// sml        the Bucket: state/ (encrypted, collector only), public/ (live site
//            data), staging/ (while SML-5 runs both collectors side by side).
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
      // The web service never needs SML_SECRET: owner unlock decrypts in the browser.
    },
  });

  const cache = volume("collector-cache");

  const collector = service("collector", {
    source: github("jhitchco/scoremylanding", { branch: "main" }),
    // Its build runs the Python and JS tests.
    build: { builder: "DOCKERFILE", dockerfilePath: "Dockerfile.collector" },
    // Same slot as collect.yml, so SML-5 can compare the two side by side. Railway skips
    // a run while the previous one is still going; SML_MAX_MINUTES keeps runs under 3 h.
    deploy: { cronSchedule: "23 */3 * * *", restartPolicyType: "NEVER" },
    volumeMounts: { "/data/cache": cache },
    env: {
      SML_TYPE: "SF50",
      SML_SINCE: "2025-10-13",
      SML_MAX_DAYS: "10",
      SML_MAX_MINUTES: "165",
      SML_CACHE: "/data/cache",
      // staging/ while SML-5 runs both collectors; public/ at cutover.
      SML_PUBLISH_PREFIX: "staging/",
      // Post-flight emails stay on Actions until cutover, so owners never get two.
      SML_NOTIFY: "0",
      BUCKET: ref(store, "BUCKET"),
      ENDPOINT: ref(store, "ENDPOINT"),
      REGION: ref(store, "REGION"),
      ACCESS_KEY_ID: ref(store, "ACCESS_KEY_ID"),
      SECRET_ACCESS_KEY: ref(store, "SECRET_ACCESS_KEY"),
      SML_SECRET: preserve(),
      SML_PRIORITY_DAYS: preserve(),
      SML_SUBSCRIBERS: preserve(),
      SMTP_USER: preserve(),
      SMTP_PASS: preserve(),
      SMTP_HOST: preserve(),
      SMTP_FROM: preserve(),
    },
  });

  return project("scoremylanding", {
    resources: [group("Score My Landing", [web, collector, store, cache])],
  });
});
