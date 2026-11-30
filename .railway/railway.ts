// SML-2: Score My Landing on Railway. Plan with `railway config plan`, apply with
// `railway config apply`. Replaces GitHub Actions and GitHub Pages (JPH, Nov 29).
//
// web        the public site: server/app.py with the tail lookup off, serving the
//            published files it syncs from the Bucket's public/ prefix.
// collector  added in SML-4 (cron every 3 h, volume for the adsb.lol cache).
// sml        the Bucket: state/ (encrypted, collector only), public/ (live site
//            data), staging/ (while SML-5 runs both collectors side by side).
import { bucket, defineRailway, github, group, project, ref, service } from "railway/iac";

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

  return project("scoremylanding", {
    resources: [group("Score My Landing", [web, store])],
  });
});
