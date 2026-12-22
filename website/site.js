/* Shared by every page: who runs the site, the message test, and sending the forms to Netlify. */

/* ---- Who runs the site. Shown in every footer and in the privacy notice. Fill in before going public. ---- */
window.SITE = {
  operator: "Marius-Daniel Marinescu",   // the person (or company) that runs the site
  contact: "",    // a public contact email; best a dedicated address, not your personal one
  instagram: "adiahome_",   // the handle, without @; a plain link only, nothing from Instagram loads on the site
};

window.AC = (() => {
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (e) {} },
  };
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  /* keep hyphenated words whole ("te-ar", "Wi-Fi-ul", "într-un"): a word joiner after the hyphen stops the
     line break there. Tags, links and {placeholders} are left alone, and so are plain codes like "ro-RO". */
  const NB = /(<[^>]*>|https?:\/\/[^\s"'<]+|\{[^}]*\})|([A-Za-zÀ-ɏ])-(?=[A-Za-zÀ-ɏ])/g;
  const nbs = s => (/^[\w.-]*$/.test(s) ? s : s.replace(NB, (m, keep, ch) => keep || ch + "-⁠"));
  function nobr(o) {
    if (typeof o === "string") return nbs(o);
    if (o && typeof o === "object") for (const k of Object.keys(o)) o[k] = nobr(o[k]);
    return o;
  }

  /* ---- message test: which headline brought this visitor (?m=...), and from where (?utm_source= or ?src=).
     Nothing is stored on the device for this (that would need consent): the two values travel in the links
     between our own pages instead (see carry()). ---- */
  const VARIANTS = ["geam", "somn", "smog", "copil", "condens"];
  const q = new URLSearchParams(location.search);
  const m = (q.get("m") || "").toLowerCase();
  const src = (q.get("utm_source") || q.get("src") || "").toLowerCase().replace(/[^a-z0-9_.-]/g, "").slice(0, 40);
  const variant = () => (VARIANTS.includes(m) ? m : "geam");
  const external = document.referrer && !document.referrer.startsWith(location.origin);
  const source = () => src || (external ? "ref" : "direct");
  function carry(root) {
    if (!VARIANTS.includes(m) && !src) return;
    (root || document).querySelectorAll("a[href]").forEach(a => {
      const h = a.getAttribute("href");
      const hit = /^(index|aer|metoda|confidentialitate)\.html(\?[^#]*)?(#.*)?$/.exec(h);
      if (!hit || /[?&](m|src)=/.test(h)) return;
      const p = new URLSearchParams((hit[2] || "").slice(1));
      if (VARIANTS.includes(m)) p.set("m", m);
      if (src) p.set("src", src);
      a.setAttribute("href", `${hit[1]}.html?${p}${hit[3] || ""}`);
    });
  }

  /* fill the hidden fields every form carries */
  function stamp(form, lang) {
    const set = (name, v) => { const f = form.elements[name]; if (f) f.value = v; };
    set("varianta", variant()); set("sursa", source()); set("limba", lang);
    const id = (crypto.randomUUID ? crypto.randomUUID() : Date.now().toString(36) + Math.random().toString(36).slice(2)).slice(0, 36);
    set("id", id);
    return id;
  }

  /* Netlify Forms: a urlencoded POST to "/". Only on the real site (build.py marks it); elsewhere it's a preview. */
  const live = () => document.documentElement.dataset.forms === "netlify";
  function post(form) {
    if (!live()) return Promise.resolve("preview");
    const body = new URLSearchParams(new FormData(form)).toString();
    return fetch("/", { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body })
      .then(r => { if (!r.ok) throw new Error(String(r.status)); return "sent"; });
  }
  const emailOk = s => /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(String(s).trim());

  /* the Instagram profile (window.SITE.instagram); the buttons marked data-ig get its address, or hide without one */
  const igUrl = () => (/^[a-z0-9._]{1,30}$/i.test((window.SITE || {}).instagram || "") ? `https://www.instagram.com/${window.SITE.instagram}/` : "");
  function igLinks(root) {
    (root || document).querySelectorAll("a[data-ig]").forEach(a => { const u = igUrl(); if (u) a.href = u; else a.hidden = true; });
  }

  /* footer line: who runs the site, contact, the air page (not on the air page itself), privacy, method */
  function siteLine(lang, here) {
    const s = window.SITE || {}, ro = lang !== "en";
    const who = s.operator
      ? (ro ? "Site administrat de " : "Site run by ") + esc(s.operator)
      : (ro ? "Datele administratorului site-ului se completează înainte de lansare." : "The site operator's details are added before launch.");
    const mail = s.contact && emailOk(s.contact) ? ` · <a href="mailto:${esc(s.contact)}">${esc(s.contact)}</a>` : "";
    const air = here === "aer" ? "" : ` · <a href="aer.html#${ro ? "ro" : "en"}">${ro ? "Aerul de lângă tine" : "The air near you"}</a>`;
    const ig = igUrl() ? ` · <a href="${igUrl()}" rel="noopener">Instagram</a>` : "";
    // The privacy page is off for now (no forms, so the site collects nothing). To bring it back, put
    // this back between ${ig} and the method link, and uncomment it in build.py:
    //   · <a href="confidentialitate.html">${ro ? "Confidențialitate" : "Privacy"}</a>
    // what the site keeps (the browser storage is only "adia-lang" and "adia-spot"; nothing else is stored)
    const note = ro
      ? "Fără cookie-uri și fără urmărire. Site-ul păstrează în browserul tău doar limba și zona alese de tine; Netlify, furnizorul nostru de găzduire, păstrează jurnale tehnice obișnuite, pentru securitate."
      : "No cookies or tracking. The site saves only your language and area choice, in your browser; our host, Netlify, keeps standard technical logs for security.";
    return nbs(`${note}<br>${who}${mail}${air}${ig} · <a href="metoda.html">${ro ? "Cum estimăm" : "How we estimate"}</a>`);
  }

  /* after the double opt-in link: Brevo sends people to ...?confirmat=1 */
  const confirmed = q.get("confirmat") === "1";

  /* ---- CO₂ scale, the same three levels everywhere (chart, calculator, device): good under 1,000 ppm,
     stale 1,000–1,500, very stale above 1,500. Outdoor air is about 420 ppm. ---- */
  const CO2 = {
    ro: { names: ["Aer bun", "Aer închis", "Foarte închis"], ranges: ["sub 1.000", "1.000–1.500", "peste 1.500"],
          note: "CO₂ se măsoară în ppm (părți per milion). Pentru comparație, aerul de afară are în jur de 420 ppm.",
          aria: (v, n) => `Scara CO₂: aer bun sub 1.000 ppm, aer închis între 1.000 și 1.500 ppm, foarte închis peste 1.500 ppm. Valoarea de aici: ${v} ppm, ${n}.` },
    en: { names: ["Good", "Stale", "Very stale"], ranges: ["under 1,000", "1,000–1,500", "over 1,500"],
          note: "CO₂ is measured in ppm (parts per million). For comparison, outdoor air is around 420 ppm.",
          aria: (v, n) => `CO₂ scale: good under 1,000 ppm, stale from 1,000 to 1,500 ppm, very stale over 1,500 ppm. This value: ${v} ppm, ${n}.` },
  };
  const co2Level = ppm => (ppm < 1000 ? 0 : ppm <= 1500 ? 1 : 2);
  function co2Scale(box, ppm, lang) {
    if (!box) return;
    const L = CO2[lang === "en" ? "en" : "ro"], i = co2Level(ppm);
    // three equal parts; the marker sits inside its part (the top part runs to 3,000 ppm and stops there)
    const part = i === 0 ? Math.max(0, ppm - 400) / 600 : i === 1 ? (ppm - 1000) / 500 : Math.min(1, (ppm - 1500) / 1500);
    const pos = ((i + Math.min(1, part)) / 3) * 100;
    const v = Math.round(ppm).toLocaleString(lang === "en" ? "en-GB" : "ro-RO", { useGrouping: "always" });
    box.innerHTML =
      `<div class="cs-bar">${[0, 1, 2].map(k => `<span class="cs-seg cs-${k}${k === i ? " on" : ""}"></span>`).join("")}<span class="cs-mark"></span></div>` +
      `<div class="cs-legend">${[0, 1, 2].map(k => `<span class="${k === i ? "on" : ""}"><b>${L.names[k]}</b><small>${L.ranges[k]}</small></span>`).join("")}</div>` +
      `<p class="cs-note">${L.note}</p>`;
    box.querySelector(".cs-mark").style.left = pos.toFixed(1) + "%";
    box.setAttribute("role", "img");
    box.setAttribute("aria-label", L.aria(v, L.names[i].toLowerCase()));
  }

  /* ---- the first visit's language: Romanian when the browser lists Romanian, English otherwise. A choice made
     with the RO/EN switch (stored) or #ro / #en in the link still wins; each page checks those first. ---- */
  function browserLang() {
    const list = (navigator.languages && navigator.languages.length ? navigator.languages : [navigator.language || ""]);
    return list.some(l => /^ro\b/i.test(l || "")) ? "ro" : "en";
  }

  /* ---- the outdoor air near a point, from data/air.json (D). Shared by the air page and the home page's live
     screen, so the two never disagree. ---- */
  const air = (() => {
    const MAX_KM = 50;       // farther than this from every station: no advice
    const STALE_H = 4;       // the newest reading is "the last reading", not "now", past this (normally 1-3 h)
    const DEAD_H = 8;        // no advice past this
    const H = 3600e3;
    function km(a, b, c, d) {
      const r = Math.PI / 180, x = Math.sin((c - a) * r / 2) ** 2 + Math.cos(a * r) * Math.cos(c * r) * Math.sin((d - b) * r / 2) ** 2;
      return 12742 * Math.asin(Math.sqrt(x));
    }
    const t0 = D => Date.parse(D.start);
    const fmt = {};
    const clock = (D, j, o) => (fmt[JSON.stringify(o)] ||= new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/Bucharest", hourCycle: "h23", ...o })).format(new Date(t0(D) + j * H));
    const localHour = (D, j) => Number(clock(D, j, { hour: "2-digit" }));
    const hm = (D, j) => clock(D, j, { hour: "2-digit", minute: "2-digit" });
    const hmAt = ms => (fmt.at ||= new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/Bucharest", hourCycle: "h23", hour: "2-digit", minute: "2-digit" })).format(new Date(ms));
    const curIndex = D => Math.floor((Date.now() - t0(D)) / H);
    const level = (D, v, P) => (v == null ? "none" : v > D.limits[P][1] ? "bad" : v > D.limits[P][0] ? "warn" : "good");
    const ORDER = ["none", "good", "warn", "bad"];
    const worse = (a, b) => (ORDER.indexOf(a) >= ORDER.indexOf(b) ? a : b);

    // the estimate for one place: closer stations count more; after the last measurement, the forecast
    // adjusted to this spot and started from the measured value
    function estimate(D, lat, lon) {
      const all = D.stations.map(s => ({ s, d: km(lat, lon, s.lat, s.lon) })).sort((x, y) => x.d - y.d);
      const city = D.areas.map(a => ({ a, d: km(lat, lon, a.lat, a.lon) })).sort((x, y) => x.d - y.d)[0];
      if (!city || city.d > city.a.radius_km + MAX_KM - 15) return { outside: all.length ? all[0].d : city ? city.d : Infinity };
      const A = city.a, P = A.pollutant;
      const st = all.filter(x => x.s.area === A.name && x.s[P]);
      const n = st.length ? st[0].s[P].length : 0;
      const obs = [], med = [];
      for (let i = 0; i < n; i++) {
        let num = 0, den = 0; const here = [];
        for (const { s, d } of st) {
          const v = s[P][i]; if (v == null) continue;
          const w = 1 / Math.max(d, 0.5) ** 2; num += w * v; den += w; here.push(v);
        }
        obs.push(den ? num / den : null);
        here.sort((a, b) => a - b);
        med.push(here.length ? (here.length % 2 ? here[(here.length - 1) / 2] : (here[here.length / 2 - 1] + here[here.length / 2]) / 2) : null);
      }
      let L = n - 1; while (L >= 0 && obs[L] == null) L--;
      // how this spot compares with the area's median over the last day (a lasting local difference)
      let so = 0, sm = 0; for (let i = Math.max(0, n - 24); i < n; i++) if (obs[i] != null && med[i] != null) { so += obs[i]; sm += med[i]; }
      const ratio = sm > 0 ? Math.min(Math.max(so / sm, 0.6), 1.6) : 1;
      const F = A.forecast && A.forecast[P], b = (A.bias && A.bias[P]) || 0;
      const len = F ? F.length : n;
      const est = Array.from({ length: len }, (_, j) => {
        if (j <= L) return obs[j] ?? null;
        if (!F || F[j] == null || L < 0) return null;
        const base = j2 => ratio * Math.max(0, F[j2] + b);
        const start = F[L] != null ? base(L) : obs[L];
        return Math.max(0, base(j) + (obs[L] - start) * Math.exp(-(j - L) / 6));   // starts at the measured value, the gap fades over ~6 h
      });
      const ageMs = L >= 0 ? Date.now() - (t0(D) + (L + 1) * H) : Infinity;
      return { A, P, st, obs, L, est, F: !!F, ageMs };
    }

    // the advice right now: the newest measurement, or null when there is none recent enough to advise on
    function now(D, e) {
      if (!e || e.outside != null || e.L < 0 || e.ageMs > DEAD_H * H) return null;
      const v = e.obs[e.L];
      // citizen sensors: the newest hour is a snapshot taken during that hour (at the update), so it was measured
      // "at 10:17", not "10:00–11:00" while it's 10:33. snap: true, and "to" is the time of the update.
      const end = t0(D) + (e.L + 1) * H, gen = D.source === "citizen" ? Date.parse(D.generated) : NaN;
      const snap = gen > end - H && gen < end;
      return { v, P: e.P, level: level(D, v, e.P), old: e.ageMs > STALE_H * H, from: hm(D, e.L), to: snap ? hmAt(gen) : hm(D, e.L + 1), snap };
    }

    // tonight: the evening until 22:00, the night 22–07 and the morning after, from the estimate (null without a
    // usable forecast). air: when to air before the night: "now" (it's good now), "any" (good all evening),
    // "best" (the cleanest good hour, j), "short" (only moderate hours: briefly, around j), "none", or "" at night.
    function tonight(D, e, cur, nowLevel) {
      const [good, smog] = D.limits[e.P];
      const usable = e.F && cur >= 0 && cur < e.est.length && e.est.slice(cur).some(x => x != null);
      if (!usable) return null;
      const find = (from, test) => { for (let j = from; j < e.est.length; j++) if (test(localHour(D, j))) return j; return -1; };
      const inNight = h => h >= 22 || h < 7;
      const range = (a, b) => { const r = []; for (let j = Math.max(a, 0); j < Math.min(b, e.est.length); j++) if (e.est[j] != null) r.push(j); return r; };
      const started = inNight(localHour(D, cur));
      const nStart = started ? cur : find(cur, h => h === 22);
      const nEnd = nStart < 0 ? -1 : find(nStart, h => h === 7);
      if (nStart < 0 || nEnd < 0) return null;
      const evening = started ? [] : range(cur, nStart), night = range(nStart, nEnd), morning = range(nEnd, nEnd + 3);
      if (!night.length) return null;
      const lvOf = js => (js.length ? js.map(j => level(D, e.est[j], e.P)).reduce(worse, "none") : "none");
      const periods = [];
      if (!started) periods.push(["evening", lvOf(evening)]);
      periods.push([started ? "untilMorning" : "night", lvOf(night)], ["morning", lvOf(morning)]);
      let air = { kind: "" };
      if (evening.length) {
        const goodH = evening.filter(j => e.est[j] <= good), okH = evening.filter(j => e.est[j] <= smog);
        const cleanest = list => list.reduce((x, y) => (e.est[y] < e.est[x] ? y : x));
        if (goodH.length === evening.length) air = { kind: "any" };
        else if (nowLevel === "good") air = { kind: "now" };   // good now: say so, not "best at 14:00" while it's 09:00 and fine
        else if (goodH.length) air = { kind: "best", j: cleanest(goodH) };
        else if (okH.length) air = { kind: "short", j: cleanest(okH) };
        else air = { kind: "none" };
      }
      const bad = night.filter(j => level(D, e.est[j], e.P) === "bad"), warn = night.filter(j => level(D, e.est[j], e.P) !== "good");
      return { started, periods, nightLevel: lvOf(night), night, bad, warn, air };
    }

    // the chart: measured hours (solid) then the forecast (dashed), over the good / moderate / smog bands, night
    // hours shaded, a hover read-out. Used by the air page (the defaults) and the home page (o: a shorter window,
    // the band names written inside the bands, a short key). S: the page's strings, o.lang: "ro" or "en".
    function chart(box, keyBox, D, e, cur, S, o = {}) {
      const NS = "http://www.w3.org/2000/svg", ro = o.lang === "ro", loc = ro ? "ro-RO" : "en-GB";
      const el = (name, attrs, parent, text) => {
        const n = document.createElementNS(NS, name);
        for (const k in attrs) n.setAttribute(k, attrs[k]);
        if (text != null) n.textContent = text;
        parent && parent.appendChild(n);
        return n;
      };
      const fill = (s, v) => s.replace(/\{(\w+)\}/g, (_, k) => (v[k] ?? ""));
      const nf = (v, d = 0) => (v == null || !isFinite(v) ? "–" : v.toLocaleString(loc, { minimumFractionDigits: d, maximumFractionDigits: d }));
      const lf = {};
      const at = (j, f) => (lf[JSON.stringify(f)] ||= new Intl.DateTimeFormat(loc, { timeZone: "Europe/Bucharest", hourCycle: "h23", ...f })).format(new Date(t0(D) + j * H));
      const hh = j => at(j, { hour: "2-digit", minute: "2-digit" }), day = j => at(j, { weekday: "short" }), dayLong = j => at(j, { weekday: "long" });
      const NAME = { pm25: "PM2.5", pm10: "PM10" };
      const P = e.P, [good, smog] = D.limits[P], back = o.back ?? 24, ahead = o.ahead ?? 36;
      box.innerHTML = "";
      const now = Math.min(Math.max(cur, e.L), e.est.length - 1);
      const j0 = Math.max(0, now - back), j1 = Math.min(e.est.length - 1, now + ahead);
      if (j1 <= j0) return false;
      const vals = e.est.slice(j0, j1 + 1).filter(v => v != null);
      // drawn at the box's own width, so 13 px text stays 13 px on a phone
      const W = Math.max(240, Math.round(box.clientWidth || 600)), Ht = o.height ?? 236, x0 = 34, x1 = W - (o.bands ? 66 : 8), yTop = 26, yBot = Ht - 34;
      // the top of the scale is a round number with a label, so the highest hour can be read off it
      const raw = Math.max(smog * 1.6, ...vals) * 1.02, gs = [10, 20, 25, 50, 100, 200, 250, 500].find(s => raw / s <= 5) || 1000;
      const top = Math.ceil(raw / gs) * gs;
      const X = j => x0 + (j - j0) / (j1 - j0) * (x1 - x0), Y = v => yBot - Math.min(v, top) / top * (yBot - yTop);
      const past = e.est.slice(j0, e.L + 1).filter(v => v != null), fut = e.est.slice(e.L + 1, j1 + 1).map((v, i) => [v, e.L + 1 + i]).filter(([v]) => v != null);
      if (!past.length) return false;
      const fmax = fut.length ? fut.reduce((a, b) => (b[0] > a[0] ? b : a)) : null;
      const aria = fut.length
        ? fill(S.chartAria, { p: NAME[P], lo: nf(Math.min(...past)), hi: nf(Math.max(...past)), fmax: nf(fmax[0]), fat: `${dayLong(fmax[1])} ${hh(fmax[1])}` })
        : fill(S.chartAriaNoFc, { p: NAME[P], lo: nf(Math.min(...past)), hi: nf(Math.max(...past)) });
      const svg = el("svg", { viewBox: `0 0 ${W} ${Ht}`, role: "img", "aria-label": aria }, box);
      el("rect", { x: x0, y: Y(good), width: x1 - x0, height: yBot - Y(good), fill: "var(--good-bg)" }, svg);
      el("rect", { x: x0, y: Y(smog), width: x1 - x0, height: Y(good) - Y(smog), fill: "var(--warn-bg)" }, svg);
      el("rect", { x: x0, y: yTop, width: x1 - x0, height: Y(smog) - yTop, fill: "var(--band-bad, var(--bad-bg))" }, svg);
      const step = (x1 - x0) / (j1 - j0);
      for (let j = j0; j <= j1; j++) { const h = localHour(D, j); if (h >= 22 || h < 7) el("rect", { x: X(j) - step / 2, y: yTop, width: step, height: yBot - yTop, fill: "var(--night)" }, svg); }
      for (let v = gs; v <= top; v += gs) {
        if (v <= smog || Y(smog) - Y(v) < 16) continue;   // clear of the limit labels
        el("line", { x1: x0, x2: x1, y1: Y(v), y2: Y(v), stroke: "var(--line)" }, svg);
        el("text", { x: x0 - 6, y: Y(v) + 4, "text-anchor": "end", "font-size": 12, fill: "var(--muted)", "font-family": "var(--font-mono)" }, svg, v);
      }
      for (const v of [good, smog]) {
        el("line", { x1: x0, x2: x1, y1: Y(v), y2: Y(v), stroke: "var(--line-strong)", "stroke-dasharray": "3 4" }, svg);
        el("text", { x: x0 - 6, y: Y(v) + 4, "text-anchor": "end", "font-size": 12, fill: "var(--muted)", "font-family": "var(--font-mono)" }, svg, v);
      }
      // hours with no measurement: hatched, and named when the gap is wide enough
      const hatch = el("pattern", { id: "nodata", width: 6, height: 6, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" }, el("defs", {}, svg));
      el("line", { x1: 0, x2: 0, y1: 0, y2: 6, stroke: "var(--line-strong)", "stroke-width": 1.5, opacity: 0.5 }, hatch);
      for (let j = j0; j <= Math.min(e.L, j1); j++) {
        if (e.est[j] != null) continue;
        let k = j; while (k + 1 <= Math.min(e.L, j1) && e.est[k + 1] == null) k++;
        const xa = Math.max(x0, X(j) - step / 2), xb = Math.min(x1, X(k) + step / 2);
        el("rect", { x: xa, y: yTop, width: xb - xa, height: yBot - yTop, fill: "url(#nodata)" }, svg);
        if (xb - xa > 64) el("text", { x: (xa + xb) / 2, y: yBot - 10, "text-anchor": "middle", "font-size": 12, fill: "var(--fg-2)", stroke: "var(--panel)", "stroke-width": 4, "stroke-linejoin": "round", "paint-order": "stroke" }, svg, S.noData);
        j = k;
      }
      // the band names in a margin right of the plot (home page), so the colours never speak alone and no line
      // crosses a name: each at the middle of its band, pushed up when a thin band would make two names touch
      if (o.bands) {
        let y = Infinity;
        for (const [a, b, name, c] of [[Y(good), yBot, o.bands.good, "var(--good)"], [Y(smog), Y(good), o.bands.warn, "var(--warn)"], [yTop, Y(smog), o.bands.bad, "var(--bad)"]]) {
          y = Math.max(yTop + 4, Math.min((a + b) / 2, y - 15));
          el("rect", { x: x1 + 6, y: y - 4, width: 8, height: 8, rx: 2, fill: c }, svg);
          el("text", { x: x1 + 18, y: y + 4, "font-size": 12, fill: "var(--fg-2)" }, svg, name);
        }
      }
      for (let j = j0; j <= j1; j++) {
        const h = localHour(D, j);
        if (h === 0 || h === 12) {
          el("line", { x1: X(j), x2: X(j), y1: yBot, y2: yBot + 4, stroke: "var(--muted)" }, svg);
          el("text", { x: X(j), y: Ht - 12, "text-anchor": "middle", "font-size": 13, fill: "var(--fg-2)" }, svg, h === 0 ? day(j) : "12:00");
        }
      }
      el("line", { x1: x0, x2: x1, y1: yBot, y2: yBot, stroke: "var(--line-strong)" }, svg);
      const path = (from, to) => {
        let d = "", pen = false;
        for (let j = from; j <= to; j++) { const v = e.est[j]; if (v == null) { pen = false; continue; } d += `${pen ? "L" : "M"}${X(j).toFixed(1)},${Y(v).toFixed(1)} `; pen = true; }
        return d;
      };
      el("path", { d: path(j0, e.L), fill: "none", stroke: "var(--fg)", "stroke-width": 2.5, "stroke-linejoin": "round" }, svg);
      if (e.F) el("path", { d: path(e.L, j1), fill: "none", stroke: "var(--fg-2)", "stroke-width": 2.5, "stroke-dasharray": "6 5", "stroke-linejoin": "round" }, svg);
      el("line", { x1: X(now), x2: X(now), y1: yTop, y2: yBot, stroke: "var(--accent)", "stroke-width": 1.5 }, svg);
      el("text", { x: Math.min(Math.max(X(now), x0 + 16), x1 - 16), y: yTop - 8, "text-anchor": "middle", "font-size": 13, fill: "var(--accent)", "font-weight": 600 }, svg, S.nowLine);
      // hover
      const tip = document.createElement("div"); tip.className = "tip"; tip.hidden = true; box.appendChild(tip);
      const cross = el("line", { y1: yTop, y2: yBot, stroke: "var(--fg-2)", visibility: "hidden" }, svg);
      const hit = el("rect", { x: x0, y: yTop, width: x1 - x0, height: yBot - yTop, fill: "transparent" }, svg);
      const move = ev => {
        const r = svg.getBoundingClientRect(), sx = (ev.clientX - r.left) / r.width * W;
        const j = Math.round(j0 + (sx - x0) / (x1 - x0) * (j1 - j0));
        const gap = j <= e.L && e.est[j] == null;
        if (j < j0 || j > j1 || (e.est[j] == null && !gap)) { tip.hidden = true; return; }
        cross.setAttribute("x1", X(j)); cross.setAttribute("x2", X(j)); cross.setAttribute("visibility", "visible");
        tip.hidden = false;
        tip.textContent = gap ? `${day(j)} ${hh(j)}–${hh(j + 1)} · ${S.noData}` : `${day(j)} ${hh(j)}–${hh(j + 1)} · ${nf(e.est[j])} µg/m³ · ${j <= e.L ? S.measured : S.forecast}`;
        const bx = box.getBoundingClientRect();
        tip.style.left = Math.min(Math.max(r.left - bx.left + X(j) / W * r.width, 110), bx.width - 110) + "px";
        tip.style.top = (r.top - bx.top + (gap ? (yTop + yBot) / 2 : Y(e.est[j])) / Ht * r.height - 10) + "px";
      };
      hit.addEventListener("pointermove", move); hit.addEventListener("pointerdown", move);
      hit.addEventListener("pointerleave", () => { tip.hidden = true; cross.setAttribute("visibility", "hidden"); });
      if (!keyBox) return true;
      const gapKey = e.est.slice(j0, Math.min(e.L, j1) + 1).some(v => v == null)
        ? `<span><i class="zone" aria-hidden="true" style="background:repeating-linear-gradient(45deg,var(--line-strong) 0 1.5px,transparent 1.5px 4px);opacity:.7;outline:1px solid var(--line-strong)"></i>${S.noData}</span>` : "";
      const nightKey = `<span><i class="zone" aria-hidden="true" style="background:var(--night);outline:1px solid var(--line-strong)"></i>${S.night}</span>`;
      keyBox.innerHTML = `<span><i aria-hidden="true"></i>${S.measured}</span>` + (e.F ? `<span><i class="fc" aria-hidden="true"></i>${S.forecast}</span>` : "") +
        (o.bands ? "" :
          `<span><i class="zone" aria-hidden="true" style="background:var(--good-bg);outline:1px solid var(--good)"></i>${fill(S.zGood, { a: good })}</span>` +
          `<span><i class="zone" aria-hidden="true" style="background:var(--warn-bg);outline:1px solid var(--warn)"></i>${S.zWarn}</span>` +
          `<span><i class="zone" aria-hidden="true" style="background:var(--band-bad, var(--bad-bg));outline:1px solid var(--bad)"></i>${fill(S.zBad, { b: smog, p: NAME[P] })}</span>`) +
        nightKey + gapKey;
      return true;
    }

    return { MAX_KM, STALE_H, DEAD_H, km, localHour, hm, curIndex, level, estimate, now, tonight, chart };
  })();

  return { store, esc, nobr, variant, source, carry, stamp, post, live, emailOk, igUrl, igLinks, siteLine, confirmed, co2Level, co2Scale, browserLang, air };
})();
