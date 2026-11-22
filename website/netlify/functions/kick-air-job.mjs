// Runs on Netlify every hour at :17 (UTC) and asks GitHub to run the air-site workflow (hourly data + smog alert).
// Why: GitHub's own schedule ("17 * * * *" in air-site.yml) starts only every 4–9 hours on a quiet free repo, so
// the data was often too old for the air page and the 18:00–20:59 smog-alert window was missed. GitHub's schedule
// stays on as a backup; a duplicate run is harmless (the pages queue, the alert goes out at most once a day).
//
// It also checks how old the published data is and logs an error when it's over 4 h. Netlify > Logs > Functions.
//
// Environment variables (Netlify > Site configuration > Environment variables; mark the token as a secret):
//   GH_DISPATCH_TOKEN    GitHub fine-grained token: only this repository, permission "Actions: Read and write"
//   GH_REPO              optional, default below
//   DATA_URL             already set for the site (the GitHub Pages data folder)
//   ALERT_TO             optional: your address, to get an email when something is wrong (needs the two below)
//   BREVO_API_KEY, BREVO_SENDER_EMAIL   for that email (the sender must be verified in Brevo)
// The emails are rate-limited without storing anything: "data stale" only in the hour it passes 6 h old,
// "GitHub refused" only in the 06:17 UTC run. So at most one of each per day.

const REPO = "marinescumarius134/adia";
const WORKFLOW = "air-site.yml";
const STALE_H = 4;          // same as the air page's warning
const MAIL_STALE_H = 6;     // email once, in the hour the data passes this age
const MAIL_FAIL_UTC_H = 6;  // email about a failing trigger only in this run (08:17 Romanian time in winter)

const env = () => (globalThis.Netlify?.env?.toObject?.() ?? process.env);

async function dispatch(e) {
  if (!e.GH_DISPATCH_TOKEN) return { ok: false, why: "GH_DISPATCH_TOKEN isn't set" };
  const repo = e.GH_REPO || REPO;
  const res = await fetch(`https://api.github.com/repos/${repo}/actions/workflows/${WORKFLOW}/dispatches`, {
    method: "POST",
    headers: {
      authorization: `Bearer ${e.GH_DISPATCH_TOKEN}`,
      accept: "application/vnd.github+json",
      "x-github-api-version": "2022-11-28",
      "user-agent": "adia-hourly",
      "content-type": "application/json",
    },
    body: JSON.stringify({ ref: "main" }),
  }).catch(err => ({ ok: false, status: 0, text: async () => String(err) }));
  if (res.status === 204 || res.ok) return { ok: true };
  const body = (await res.text()).slice(0, 200);
  const hint = res.status === 401 ? " (token wrong or expired: make a new one)"
    : res.status === 403 || res.status === 404 ? " (token can't see the repo or lacks Actions: Read and write)" : "";
  return { ok: false, why: `GitHub answered ${res.status}${hint}: ${body}` };
}

async function dataAge(e, siteUrl) {
  const base = (e.DATA_URL || (siteUrl ? `${siteUrl}/data` : "")).replace(/\/+$/, "");
  if (!base) return { hours: null, why: "no DATA_URL" };
  const res = await fetch(`${base}/air.json`, { headers: { "cache-control": "no-cache" } }).catch(() => null);
  if (!res || !res.ok) return { hours: null, why: `air.json didn't load (${res ? res.status : "network"})` };
  const d = await res.json().catch(() => ({}));
  const end = Date.parse(d.latest) + 3600e3;   // "latest" is the start of the newest hour with readings
  if (!Number.isFinite(end)) return { hours: null, why: "air.json has no 'latest'" };
  return { hours: (Date.now() - end) / 3600e3 };
}

async function mail(e, subject, text) {
  if (!e.ALERT_TO || !e.BREVO_API_KEY || !e.BREVO_SENDER_EMAIL) return;
  const res = await fetch("https://api.brevo.com/v3/smtp/email", {
    method: "POST",
    headers: { "api-key": e.BREVO_API_KEY, "content-type": "application/json", accept: "application/json" },
    body: JSON.stringify({
      sender: { email: e.BREVO_SENDER_EMAIL, name: "Adia site" },
      to: [{ email: e.ALERT_TO }],
      subject,
      textContent: text,
    }),
  }).catch(err => ({ ok: false, status: 0, text: async () => String(err) }));
  if (!res.ok) console.error(`kick-air-job: the email to you failed (${res.status}): ${(await res.text()).slice(0, 200)}`);
}

export default async (req, context) => {
  const e = env();
  const now = new Date();
  const kicked = await dispatch(e);
  if (kicked.ok) console.log("kick-air-job: GitHub workflow started");
  else {
    console.error(`kick-air-job: couldn't start the GitHub workflow: ${kicked.why}`);
    if (now.getUTCHours() === MAIL_FAIL_UTC_H)
      await mail(e, "Adia: the hourly data job couldn't be started",
        `Netlify couldn't start the GitHub workflow that updates the air data.\n\n${kicked.why}\n\n` +
        "GitHub's own schedule still runs it now and then, but the data will often be old. " +
        "Fix: a new fine-grained token (only the adia repository, Actions: Read and write) in Netlify as GH_DISPATCH_TOKEN.");
  }

  const age = await dataAge(e, context?.site?.url || e.URL);
  if (age.hours == null) console.error(`kick-air-job: couldn't check the data: ${age.why}`);
  else if (age.hours > STALE_H) {
    console.error(`kick-air-job: the data is ${age.hours.toFixed(1)} h old (over ${STALE_H} h)`);
    if (age.hours >= MAIL_STALE_H && age.hours < MAIL_STALE_H + 1)
      await mail(e, `Adia: the air data is ${Math.floor(age.hours)} hours old`,
        `The newest reading on the site is ${age.hours.toFixed(1)} hours old. The air page gives no advice past 8 hours ` +
        "and the smog email doesn't go out past 4.\n\nLook at GitHub > Actions > air-site (failed or missing runs) " +
        "and at Netlify > Logs > Functions > kick-air-job.");
  } else console.log(`kick-air-job: data is ${age.hours.toFixed(1)} h old`);
  return new Response("ok");
};

export const config = { schedule: "17 * * * *" };
