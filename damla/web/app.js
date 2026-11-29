/* Damla dashboard: live mode (Flask API + SSE) or offline demo mode (embedded season data). */
(() => {
  'use strict';

  const $ = (s, el = document) => el.querySelector(s);
  const NF = {};
  const fmt = (v, d = 0) => {
    if (v == null || !Number.isFinite(v)) return '–';
    NF[d] = NF[d] || new Intl.NumberFormat('tr-TR', { minimumFractionDigits: d, maximumFractionDigits: d });
    return NF[d].format(v);
  };
  const MONTHS = ['Oca', 'Şub', 'Mar', 'Nis', 'May', 'Haz', 'Tem', 'Ağu', 'Eyl', 'Eki', 'Kas', 'Ara'];
  const MONTHS_LONG = ['Ocak', 'Şubat', 'Mart', 'Nisan', 'Mayıs', 'Haziran', 'Temmuz', 'Ağustos', 'Eylül', 'Ekim', 'Kasım', 'Aralık'];
  const WEEKDAYS = ['Paz', 'Pzt', 'Sal', 'Çar', 'Per', 'Cum', 'Cmt'];
  const STRATEGY_ORDER = ['geleneksel', 'takvim', 'esik', 'damla', 'kahin'];
  const STRATEGY_LABELS = {
    geleneksel: 'Geleneksel karık', takvim: 'Takvimli damla', esik: 'Sensör eşikli damla',
    damla: 'Damla (EnKF + MPC)', kahin: 'Kâhin (tam bilgi)'
  };
  const CROP = { ky: 0.85, ymax: 6000, eceTh: 7.7 };

  const S = {
    mode: 'live', strategy: 'damla', zones: [], data: null, cursor: -1, total: 0,
    running: false, speed: 6, timer: null, es: null, zoneSel: null, tab: 'today',
    experiments: null, capacity: 1500, demo: null
  };

  /* ------------------------------------------------------------------ data */
  const ZF = ['gross', 'dr_true', 'dr_est', 'dr_sd', 'dr_raw', 'taw', 'raw', 'zr', 'ks', 'eta', 'etc', 'dp', 'perc',
    'ece', 'ece_est', 'wt', 'kc_est', 'kc_true', 'bias_est', 'cr'];
  const DF = ['t', 'date', 'das', 'stage', 'season', 'et0', 'rain', 'tmax', 'tmin', 'rh', 'heat', 'cap', 'used'];

  function emptyData(keys) {
    const d = { days: {}, zones: {}, notes: [], plans: [], forecasts: [] };
    DF.forEach(k => { d.days[k] = []; });
    keys.forEach(z => {
      d.zones[z] = { probes: [], flags: [], alerts: [] };
      ZF.forEach(f => { d.zones[z][f] = []; });
    });
    return d;
  }

  function appendDay(d, day) {
    DF.forEach(k => d.days[k].push(day[k]));
    Object.entries(day.zones).forEach(([z, v]) => {
      if (!d.zones[z]) return;
      ZF.forEach(f => d.zones[z][f].push(v[f]));
      d.zones[z].probes.push(v.probes);
      d.zones[z].flags.push(v.flags);
      d.zones[z].alerts.push(v.alerts);
    });
    d.notes.push(day.notes); d.plans.push(day.plan); d.forecasts.push(day.forecast);
  }

  const nDays = () => (S.data ? S.data.days.date.length : 0);
  const parseDate = iso => { const [y, m, d] = iso.split('-').map(Number); return new Date(y, m - 1, d); };
  const longDate = iso => { const d = parseDate(iso); return `${d.getDate()} ${MONTHS_LONG[d.getMonth()]} ${d.getFullYear()}`; };

  function dative(name) {
    const last = name.trim().split(/\s+/).pop();
    const letters = { A: "'ya", I: "'ya", K: "'ya", O: "'ya", U: "'ya" };
    if (last.length === 1) return name + (letters[last.toUpperCase()] || "'ye");
    const vowels = last.toLowerCase().match(/[aıoueiöü]/g) || ['e'];
    const back = 'aıou'.includes(vowels[vowels.length - 1]);
    const endsVowel = /[aıoueiöü]$/i.test(last);
    return name + "'" + (endsVowel ? (back ? 'ya' : 'ye') : (back ? 'a' : 'e'));
  }

  /* -------------------------------------------------------------- metrics */
  function zoneAt(z, i) {
    const c = S.data.zones[z];
    const taw = c.taw[i] || 1;
    const awPct = v => (v == null ? null : Math.max(0, Math.min(100, 100 * (1 - v / taw))));
    return {
      taw, raw: c.raw[i], dr: c.dr_est[i], sd: c.dr_sd[i], drRaw: c.dr_raw[i], drTrue: c.dr_true[i],
      aw: awPct(c.dr_est[i]), awRaw: awPct(c.dr_raw[i]), awTrue: awPct(c.dr_true[i]),
      stressLine: 100 * (1 - c.raw[i] / taw), sdPct: 100 * c.dr_sd[i] / taw,
      gross: c.gross[i], zr: c.zr[i], wt: c.wt[i], ece: c.ece[i], eceEst: c.ece_est[i], kc: c.kc_est[i],
      etc: c.etc[i], probes: c.probes[i], flags: c.flags[i], alerts: c.alerts[i]
    };
  }

  function seasonMetrics(i) {
    const keys = S.zones.map(z => z.key);
    const area = S.zones.reduce((a, z) => a + z.area_ha, 0) || 1;
    let m3 = 0, dpMm = 0, yieldKgHa = 0, stress = 0, events = 0, rejected = 0;
    keys.forEach((k, zi) => {
      const c = S.data.zones[k];
      const a = S.zones[zi].area_ha;
      let eta = 0, etc = 0, dp = 0, g = 0, st = 0;
      for (let t = 0; t <= i; t++) {
        g += c.gross[t]; dp += c.dp[t];
        if (c.gross[t] > 0) events += 1;
        const das = S.data.days.das[t];
        if (das >= 0 && das < 180) {
          eta += c.eta[t]; etc += c.etc[t];
          if (c.ks[t] < 0.95) st += 1;
        }
        rejected += (c.flags[t] || []).filter(f => f === 'spike').length;
      }
      const rel = etc > 0 ? Math.max(0, 1 - CROP.ky * (1 - eta / etc)) : 1;
      yieldKgHa += CROP.ymax * rel * a;
      m3 += g * a * 10; dpMm += dp * a; stress += st;
    });
    const irrMm = m3 / (area * 10);
    const y = yieldKgHa / area;
    const wts = keys.map(k => S.data.zones[k].wt.slice(0, i + 1));
    const ece = keys.map(k => S.data.zones[k].ece_est[i]);
    return {
      irrMm, m3, yieldKgDa: y / 10, rel: y / CROP.ymax, dpMm: dpMm / area,
      wp: m3 > 0 ? (y * area) / m3 : null, stressDays: stress / keys.length,
      wtNow: keys.reduce((a, k) => a + S.data.zones[k].wt[i], 0) / keys.length,
      wtMin: Math.min(...wts.flat()), eceMax: Math.max(...ece), events, rejected
    };
  }

  /* --------------------------------------------------------------- icons */
  const ICON = {
    good: '<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="7" fill="var(--good)"/><path d="M4.6 8.3l2.2 2.2 4.6-4.8" stroke="#fff" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    warning: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 1.5l7 12.5H1z" fill="var(--warning)"/><path d="M8 6v4" stroke="#0b0b0b" stroke-width="1.7" stroke-linecap="round"/><circle cx="8" cy="12" r="1" fill="#0b0b0b"/></svg>',
    critical: '<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="7" fill="var(--critical)"/><path d="M5.5 5.5l5 5M10.5 5.5l-5 5" stroke="#fff" stroke-width="1.8" stroke-linecap="round"/></svg>'
  };
  const status = (kind, text) => `<span class="status">${ICON[kind]}<span>${text}</span></span>`;

  /* ------------------------------------------------------------- header */
  function renderHeader(i) {
    const d = S.data.days;
    const das = d.das[i], stage = d.stage[i];
    let phase;
    if (das < 0) phase = `ekime ${-das} gün var`;
    else if (stage === 'nadas') phase = 'hasat sonrası';
    else phase = `ekimden sonra ${das + 1}. gün, ${stage} evresi`;
    $('#today').innerHTML = `<strong>${longDate(d.date[i])}</strong><br>${phase}`;
    const total = S.total || nDays();
    $('#progress').style.width = `${Math.min(100, 100 * (i + 1) / Math.max(total, 1))}%`;
    const area = S.zones.reduce((a, z) => a + z.area_ha, 0);
    $('#where').textContent = `Harran Ovası, ${fmt(area)} ha pamuk, ${S.zones.length} parsel`;
  }

  /* ------------------------------------------------------------ decision */
  function renderDecision(i) {
    const d = S.data.days;
    const parts = [];
    let m3 = 0;
    S.zones.forEach(z => {
      const g = S.data.zones[z.key].gross[i];
      if (g > 0.05) { parts.push({ z, g }); m3 += g * z.area_ha * 10; }
    });
    let sentence, sub;
    const cap = d.cap[i];
    if (!parts.length) {
      sentence = 'Bugün sulama yok.';
      const nxt = nextPlanned(i);
      sub = nxt ? `Sonraki sulama: ${dative(nxt.z.name)} ${nxt.k === 1 ? 'yarın' : nxt.k + ' gün sonra'}, ${fmt(nxt.g)} mm.`
        : 'Parsellerde yeterli su var.';
    } else {
      const list = parts.map(p => `${dative(p.z.name)} ${fmt(p.g)} mm`);
      const joined = list.length > 1 ? list.slice(0, -1).join(', ') + ' ve ' + list[list.length - 1] : list[0];
      sentence = `Bugün ${joined} su verin.`;
      sub = `Toplam ${fmt(m3)} m³` + (cap > 0 && S.strategy !== 'geleneksel' ? `; günlük pompa kapasitesinin %${fmt(100 * m3 / cap)}${poss(100 * m3 / cap)}.` : '.');
    }
    const pct = cap > 0 ? Math.min(100, 100 * m3 / cap) : 0;
    const notes = (S.data.notes[i] || []).map(n => `<li>${escapeHtml(n)}</li>`).join('');
    const heat = d.heat[i] ? ' <span class="heat-flag">Sıcak hava dalgası</span>' : '';
    const rain = d.rain[i] > 0.2 ? `${fmt(d.rain[i], 1)} mm` : 'yok';
    $('#decision').innerHTML = `
      <p class="sentence">${sentence}</p>
      <p class="sub">${sub}</p>
      ${cap > 0 && S.strategy !== 'geleneksel' ? `<div class="capbar"><span>Pompa</span><div class="track" role="img" aria-label="Kapasite kullanımı yüzde ${fmt(pct)}"><div class="fill" style="width:${pct}%"></div></div><span>${fmt(m3)} / ${fmt(cap)} m³</span></div>` : ''}
      ${notes ? `<details class="why"><summary>Neden bu karar?</summary><ul>${notes}</ul></details>` : ''}
      <div class="wx"><span>En yüksek <b>${fmt(d.tmax[i])} °C</b></span><span>Referans buharlaşma <b>${fmt(d.et0[i], 1)} mm</b></span><span>Yağış <b>${rain}</b></span>${heat}</div>`;
  }

  function nextPlanned(i) {
    const plan = S.data.plans[i];
    if (!plan) return null;
    for (let k = 1; k < plan[0].length; k++) {
      for (let zi = 0; zi < S.zones.length; zi++) {
        if (plan[zi][k] > 0.05) return { z: S.zones[zi], k, g: plan[zi][k] };
      }
    }
    return null;
  }

  // Turkish 3rd-person possessive suffix after a number: %57'si, %74'ü, %100'ü
  function poss(n) {
    const v = Math.round(Math.abs(n));
    const ones = { 1: "'i", 2: "'si", 3: "'ü", 4: "'ü", 5: "'i", 6: "'sı", 7: "'si", 8: "'i", 9: "'u" };
    const tens = { 1: "'u", 2: "'si", 3: "'u", 4: "'ı", 5: "'si", 6: "'ı", 7: "'i", 8: "'i", 9: "'ı" };
    if (v === 0) return "'ı";
    if (v % 1000 === 0) return "'i";
    if (v % 100 === 0) return "'ü";
    if (v % 10 === 0) return tens[(v / 10) % 10];
    return ones[v % 10];
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  }

  /* --------------------------------------------------------------- zones */
  function profileSvg(zi) {
    const H = 210, W = 112, maxD = 3.5;
    const y = m => 12 + (Math.min(m, maxD) / maxD) * (H - 22);
    const zr = zi.zr || 0.3, wt = zi.wt;
    const probes = (zi.probes || []).map((v, k) => ({ depth: [0.2, 0.4, 0.6][k], v, flag: (zi.flags || [])[k] }));
    let s = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Toprak profili: kök derinliği ${fmt(zr, 2)} metre, taban suyu ${fmt(wt, 1)} metre">`;
    s += `<rect x="4" y="${y(0)}" width="34" height="${y(zr) - y(0)}" fill="var(--soil)" fill-opacity="0.34" rx="2"/>`;
    s += `<rect x="4" y="${y(zr)}" width="34" height="${Math.max(0, y(1.2) - y(zr))}" fill="var(--soil)" fill-opacity="0.15"/>`;
    s += `<rect x="4" y="${y(1.2)}" width="34" height="${y(maxD) - y(1.2)}" fill="var(--soil)" fill-opacity="0.06"/>`;
    if (wt < maxD) {
      s += `<rect x="4" y="${y(wt)}" width="34" height="${y(maxD) - y(wt)}" fill="var(--series-1)" fill-opacity="0.18"/>`;
      s += `<line x1="2" x2="44" y1="${y(wt)}" y2="${y(wt)}" stroke="var(--series-1)" stroke-width="2"/>`;
    }
    s += `<line x1="1" x2="44" y1="${y(0)}" y2="${y(0)}" stroke="var(--soil-line)" stroke-width="2" stroke-linecap="round"/>`;
    s += `<line x1="4" x2="44" y1="${y(zr)}" y2="${y(zr)}" stroke="var(--soil-line)" stroke-width="1"/>`;
    s += `<path d="M21 ${y(0)} v-8 M21 ${y(0) - 4} q-5 -2 -6 -6 M21 ${y(0) - 5} q5 -2 6 -6" stroke="var(--good-text)" stroke-width="1.5" fill="none" stroke-linecap="round"/>`;
    probes.forEach(p => {
      const cy = y(p.depth);
      if (p.v == null) s += `<circle cx="38" cy="${cy}" r="3.5" fill="var(--surface)" stroke="var(--muted-dot)" stroke-width="1.5"/>`;
      else if (p.flag === 'spike') s += `<circle cx="38" cy="${cy}" r="4" fill="var(--critical)" stroke="var(--surface)" stroke-width="1.5"/>`;
      else s += `<circle cx="38" cy="${cy}" r="4" fill="var(--ink-2)" stroke="var(--surface)" stroke-width="1.5"/>`;
    });
    s += `<text x="48" y="${y(zr) + 4}" font-size="10.5" fill="var(--ink-2)">kök ${fmt(zr, 2)} m</text>`;
    if (wt < maxD) s += `<text x="48" y="${Math.min(H - 4, Math.max(y(zr) + 18, y(wt) + 4))}" font-size="10.5" fill="var(--ink-2)">taban suyu</text><text x="48" y="${Math.min(H - 4, Math.max(y(zr) + 18, y(wt) + 4)) + 12}" font-size="10.5" fill="var(--ink-2)">${fmt(wt, 1)} m</text>`;
    s += `<text x="48" y="${y(0.4) + 4}" font-size="10.5" fill="var(--ink-2)">sondalar</text>`;
    s += '</svg>';
    return s;
  }

  function gaugeSvg(zi) {
    const W = 200, x = v => 2 + (W - 4) * Math.max(0, Math.min(100, v)) / 100;
    const stress = Math.max(0, Math.min(100, zi.stressLine));
    const lo = zi.aw - zi.sdPct, hi = zi.aw + zi.sdPct;
    let s = `<svg class="gauge" viewBox="0 0 ${W} 40" preserveAspectRatio="none" role="img" aria-label="Kullanılabilir su yüzde ${fmt(zi.aw)}, stres sınırı yüzde ${fmt(stress)}">`;
    s += `<defs><pattern id="hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><line x1="0" y1="0" x2="0" y2="6" stroke="var(--serious)" stroke-width="2" stroke-opacity="0.5"/></pattern></defs>`;
    s += `<rect x="2" y="8" width="${W - 4}" height="16" rx="8" fill="var(--surface-2)" stroke="var(--hair)"/>`;
    s += `<rect x="2" y="8" width="${x(stress) - 2}" height="16" rx="8" fill="url(#hatch)"/>`;
    s += `<rect x="${x(lo)}" y="10" width="${Math.max(0, x(hi) - x(lo))}" height="12" rx="6" fill="var(--series-1)" fill-opacity="0.22"/>`;
    s += `<rect x="2" y="11" width="${Math.max(0, x(zi.aw) - 2)}" height="10" rx="5" fill="var(--series-1)"/>`;
    s += `<line x1="${x(stress)}" x2="${x(stress)}" y1="4" y2="28" stroke="var(--serious)" stroke-width="2"/>`;
    const anchor = stress < 15 ? 'start' : stress > 85 ? 'end' : 'middle';
    s += `<text x="${x(stress)}" y="38" font-size="9.5" text-anchor="${anchor}" fill="var(--ink-2)">stres sınırı</text>`;
    s += '</svg>';
    return s;
  }

  function renderZones(i) {
    const fc = S.data.forecasts[i] || [];
    const et0f = fc.length ? fc.reduce((a, f) => a + f.et0, 0) / fc.length : S.data.days.et0[i];
    const html = S.zones.map(z => {
      const zi = zoneAt(z.key, i);
      const kcEff = S.data.days.et0[i] > 0 ? zi.etc / S.data.days.et0[i] : 1;
      const etcF = Math.max(0.3, kcEff * et0f);
      let stressTxt;
      if (zi.dr >= zi.raw) stressTxt = status('warning', 'Stres sınırının altında');
      else {
        const days = (zi.raw - zi.dr) / etcF;
        stressTxt = days > 14 ? 'Stres sınırına iki haftadan fazla var' : `Sulanmazsa yaklaşık ${fmt(days)} gün sonra stres başlar`;
      }
      const act = zi.gross > 0.05 ? `<span class="action go">Bugün ${fmt(zi.gross)} mm sula</span>`
        : '<span class="action wait">Bugün bekle</span>';
      const flags = zi.flags || [];
      const missing = flags.filter(f => f === 'missing').length;
      const spikes = flags.filter(f => f === 'spike').length;
      const okN = flags.length - missing - spikes;
      let sensor;
      if (spikes) sensor = status('critical', `${spikes} sonda hatalı okudu, yok sayıldı`);
      else if (missing) sensor = status('warning', `${okN}/${flags.length} sonda veri gönderdi`);
      else sensor = status('good', `${flags.length}/${flags.length} sonda çalışıyor`);
      const eceKind = zi.eceEst >= CROP.eceTh ? 'critical' : zi.eceEst >= 5.5 ? 'warning' : 'good';
      return `<article class="zone" aria-label="${z.name}">
        <header><h3>${z.name}</h3><span>${z.soil}, ${fmt(z.area_ha)} ha</span></header>
        <div class="profile">${profileSvg(zi)}</div>
        <div>
          <div class="aw">${fmt(zi.aw)}<small>%</small></div>
          <div class="aw-label">kullanılabilir su, ±${fmt(zi.sdPct)} puan belirsizlik</div>
          ${gaugeSvg(zi)}
          <div class="eta-stress">${stressTxt}</div>
          ${act}
          <ul class="facts">
            <li>${sensor}</li>
            <li>${status(eceKind, `Tuzluluk <b>${fmt(zi.eceEst, 1)} dS/m</b> (eşik 7,7)`)}</li>
            <li>Öğrenilen bitki katsayısı çarpanı <b>${fmt(zi.kc, 2)}</b></li>
            <li>Taban suyu <b>${fmt(zi.wt, 1)} m</b> derinde</li>
          </ul>
        </div>
      </article>`;
    }).join('');
    $('#zones').innerHTML = html;
  }

  /* ---------------------------------------------------------------- plan */
  function renderPlan(i) {
    const plan = S.data.plans[i];
    const fc = S.data.forecasts[i] || [];
    if (!plan) {
      const g = S.zones.map(z => `${z.name}: ${fmt(S.data.zones[z.key].gross[i])} mm`).join(', ');
      $('#plan').innerHTML = `<div class="empty">${STRATEGY_LABELS[S.strategy] || S.strategy} ileriye dönük plan üretmez; kararı günü gününe verir. Bugün: ${g}.</div>`;
      return;
    }
    const h = plan[0].length;
    const maxMm = Math.max(25, ...plan.flat());
    const head = fc.slice(0, h).map((f, k) => {
      const dt = parseDate(f.date);
      const name = k === 0 ? 'Bugün' : k === 1 ? 'Yarın' : `${WEEKDAYS[dt.getDay()]} ${dt.getDate()}`;
      const rain = f.rain >= 1 ? `, yağış ${fmt(f.rain)} mm` : '';
      return `<th scope="col"><span class="d">${name}</span>ET₀ ${fmt(f.et0, 1)}${rain}</th>`;
    }).join('');
    const rows = S.zones.map((z, zi) => `<tr><th scope="row">${z.name}</th>${plan[zi].map((g, k) => {
      if (g <= 0.05) return `<td class="${k === 0 ? 'today' : ''}"><span class="zero">0</span></td>`;
      const a = (0.14 + 0.6 * Math.min(1, g / maxMm)).toFixed(2);
      const ink = a > 0.5 ? '#ffffff' : 'var(--ink)';
      return `<td class="${k === 0 ? 'today' : ''}"><span class="mm" style="background:rgb(37 125 224 / ${a});color:${ink}">${fmt(g)}</span></td>`;
    }).join('')}</tr>`).join('');
    const caps = fc.slice(0, h).map((f, k) => {
      const used = S.zones.reduce((a, z, zi) => a + plan[zi][k] * z.area_ha * 10, 0);
      const dCap = capacityOn(f.date);
      return `<td>${dCap > 0 ? '%' + fmt(100 * used / dCap) : 'su yok'}</td>`;
    }).join('');
    $('#plan').innerHTML = `<table><caption class="sr-only">Parsel ve gün bazında planlanan brüt sulama, mm</caption>
      <thead><tr><th scope="col">mm, brüt</th>${head}</tr></thead><tbody>${rows}</tbody>
      <tfoot><tr><th scope="row">Pompa kullanımı</th>${caps}</tr></tfoot></table>`;
  }

  function capacityOn(iso) {
    const pattern = (S.config && S.config.delivery_pattern) || '1111111';
    const wd = (parseDate(iso).getDay() + 6) % 7; // Monday = 0
    return pattern[wd] === '1' ? S.capacity : 0;
  }

  /* ---------------------------------------------------------------- KPIs */
  function renderKpis(i) {
    const m = seasonMetrics(i);
    const seasonClosed = S.data.days.das[i] >= 165;
    const items = [
      ['Toplam sulama', `${fmt(m.irrMm)}<small>mm</small>`, `${fmt(m.m3)} m³; parsel başına ${fmt(m.events / S.zones.length)} sulama`],
      ['Tahmini kütlü verim', `${fmt(m.yieldKgDa)}<small>kg/da</small>`, `potansiyelin %${fmt(100 * m.rel)}${poss(100 * m.rel)}`],
      ['Derine sızan su', `${fmt(m.dpMm)}<small>mm</small>`, 'taban suyunu besleyen kayıp'],
      seasonClosed ? ['Su verimliliği', `${fmt(m.wp, 2)}<small>kg/m³</small>`, 'kütlü pamuk / sulama suyu']
        : ['Su verimliliği', '<small>sezon sonunda</small>', 'sulama bitince hesaplanır'],
      ['Stresli gün', `${fmt(m.stressDays)}<small>gün</small>`, 'parsel ortalaması'],
      ['Taban suyu', `${fmt(m.wtNow, 1)}<small>m</small>`, `sezonun en sığı ${fmt(m.wtMin, 1)} m`],
      ['En yüksek tuzluluk', `${fmt(m.eceMax, 1)}<small>dS/m</small>`, 'pamuk eşiği 7,7 dS/m'],
      ['Reddedilen okuma', `${fmt(m.rejected)}`, 'hatalı sonda değeri, yok sayıldı']
    ];
    $('#kpis').innerHTML = items.map(([k, v, n]) => `<div class="kpi"><dt>${k}</dt><dd>${v}</dd><div class="note">${n}</div></div>`).join('');
  }

  /* -------------------------------------------------------------- charts */
  function timeChart(el, o) {
    const W = Math.max(280, el.clientWidth || 600), H = o.height || 220;
    const pad = { l: 40, r: o.padR || 16, t: 10, b: 24 };
    const N = Math.max(o.total, 2);
    const step = (W - pad.l - pad.r) / (N - 1);
    const X = k => pad.l + k * step;
    const [y0, y1] = o.y.domain;
    const Y = v => o.y.invert ? pad.t + (v - y0) / (y1 - y0) * (H - pad.t - pad.b) : H - pad.b - (v - y0) / (y1 - y0) * (H - pad.t - pad.b);
    const last = o.last;
    let s = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="${o.label}">`;
    o.y.ticks.forEach(v => {
      s += `<line x1="${pad.l}" x2="${W - pad.r}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--hair)"/>`;
      s += `<text x="${pad.l - 6}" y="${Y(v) + 4}" font-size="11" text-anchor="end" fill="var(--ink-2)">${o.y.fmt(v)}</text>`;
    });
    // month ticks
    const dates = o.dates;
    let firstMonth = N;
    for (let k = 1; k < N; k++) { if ((dates[k] || addDays(dates[0], k)).endsWith('-01')) { firstMonth = k; break; } }
    const showStart = X(firstMonth) - X(0) > 48;
    for (let k = 0; k < N; k++) {
      const iso = dates[k] || addDays(dates[0], k);
      if (iso.endsWith('-01') || (k === 0 && showStart)) {
        const dt = parseDate(iso);
        s += `<line x1="${X(k)}" x2="${X(k)}" y1="${H - pad.b}" y2="${H - pad.b + 4}" stroke="var(--axis)"/>`;
        s += `<text x="${X(k)}" y="${H - 6}" font-size="11" text-anchor="${k === 0 ? 'start' : 'middle'}" fill="var(--ink-2)">${MONTHS[dt.getMonth()]}${k === 0 ? ' ' + dt.getDate() : ''}</text>`;
      }
    }
    s += `<line x1="${pad.l}" x2="${W - pad.r}" y1="${o.y.invert ? pad.t : H - pad.b}" y2="${o.y.invert ? pad.t : H - pad.b}" stroke="var(--axis)"/>`;
    o.layers.forEach(L => {
      if (L.type === 'band') {
        let up = '', dn = '';
        for (let k = 0; k <= last; k++) { if (L.hi[k] == null) continue; up += `${up ? 'L' : 'M'}${X(k)},${Y(L.hi[k])}`; }
        for (let k = last; k >= 0; k--) { if (L.lo[k] == null) continue; dn += `L${X(k)},${Y(L.lo[k])}`; }
        if (up) s += `<path d="${up}${dn}Z" fill="${L.color}" fill-opacity="${L.opacity || 0.14}" stroke="none"/>`;
      } else if (L.type === 'line') {
        let d = '';
        for (let k = 0; k <= last; k++) {
          const v = L.values[k];
          if (v == null || !Number.isFinite(v)) { continue; }
          d += `${d ? 'L' : 'M'}${X(k)},${Y(Math.max(y0, Math.min(y1, v)))}`;
        }
        if (d) s += `<path d="${d}" fill="none" stroke="${L.color}" stroke-width="${L.width || 2}" stroke-linejoin="round" stroke-linecap="round"${L.opacity ? ` stroke-opacity="${L.opacity}"` : ''}/>`;
      } else if (L.type === 'dots') {
        for (let k = 0; k <= last; k += (L.every || 1)) {
          const v = L.values[k];
          if (v == null) continue;
          s += `<circle cx="${X(k)}" cy="${Y(Math.max(y0, Math.min(y1, v)))}" r="${L.r || 2}" fill="${L.color}" fill-opacity="${L.opacity || 0.8}"/>`;
        }
      } else if (L.type === 'bars') {
        const bw = Math.max(1.6, Math.min(8, step * 0.72));
        for (let k = 0; k <= last; k++) {
          const v = L.values[k];
          if (!v || v <= 0.05) continue;
          const vv = Math.min(v, y1);
          const top = Y(vv), base = Y(0);
          s += `<rect x="${X(k) - bw / 2 + (L.offset || 0)}" y="${top}" width="${bw}" height="${Math.max(1, base - top)}" rx="${Math.min(2, bw / 2)}" fill="${L.color}"/>`;
          if (v > y1) s += `<text x="${X(k)}" y="${top - 3}" font-size="10" text-anchor="middle" fill="var(--ink-2)">${fmt(v)}</text>`;
        }
      }
    });
    (o.refs || []).forEach(r => {
      if (r.values) {
        let d = '';
        for (let k = 0; k <= last; k++) { const v = r.values[k]; if (v == null) continue; d += `${d ? 'L' : 'M'}${X(k)},${Y(v)}`; }
        if (d) s += `<path d="${d}" fill="none" stroke="${r.color || 'var(--ink-2)'}" stroke-width="1.2"/>`;
        const lv = r.values[last];
        if (lv != null) s += `<text x="${Math.min(X(last) + 6, W - pad.r - 2)}" y="${Y(lv) - 5}" font-size="10.5" text-anchor="${X(last) + 70 > W ? 'end' : 'start'}" fill="var(--ink-2)">${r.label}</text>`;
      } else {
        s += `<line x1="${pad.l}" x2="${W - pad.r}" y1="${Y(r.y)}" y2="${Y(r.y)}" stroke="${r.color || 'var(--ink-2)'}" stroke-width="1.2"/>`;
        s += `<text x="${W - pad.r}" y="${Y(r.y) - 5}" font-size="10.5" text-anchor="end" fill="var(--ink-2)">${r.label}</text>`;
      }
    });
    if (last >= 0) {
      (o.endDots || []).forEach(L => {
        const v = L.values[last];
        if (v != null) s += `<circle cx="${X(last)}" cy="${Y(Math.max(y0, Math.min(y1, v)))}" r="4.5" fill="${L.color}" stroke="var(--surface)" stroke-width="2"/>`;
      });
    }
    s += `<line class="xh" x1="0" x2="0" y1="${pad.t}" y2="${H - pad.b}" stroke="var(--ink-2)" stroke-width="1" visibility="hidden"/>`;
    s += `<rect class="hit" x="${pad.l}" y="${pad.t}" width="${W - pad.l - pad.r}" height="${H - pad.t - pad.b}" fill="transparent"/>`;
    s += '</svg>';
    el.innerHTML = s;
    const svg = el.querySelector('svg'), xh = svg.querySelector('.xh'), tip = $('#tip');
    const move = ev => {
      const r = svg.getBoundingClientRect();
      const px = (ev.clientX - r.left) * (W / r.width);
      const k = Math.max(0, Math.min(last, Math.round((px - pad.l) / step)));
      if (last < 0) return;
      xh.setAttribute('x1', X(k)); xh.setAttribute('x2', X(k)); xh.setAttribute('visibility', 'visible');
      tip.innerHTML = `<div class="t">${longDate(dates[k])}</div>` + o.tooltip(k).map(([c, l, v]) =>
        `<div class="r"><span>${c ? `<i style="background:${c}"></i>` : ''}${l}</span><b>${v}</b></div>`).join('');
      tip.classList.add('on');
      const card = el.closest('.chart-card').getBoundingClientRect();
      const tx = ev.clientX + 14 + 180 > window.innerWidth ? ev.clientX - 194 : ev.clientX + 14;
      tip.style.left = `${tx + window.scrollX}px`;
      tip.style.top = `${Math.max(card.top, ev.clientY - 40) + window.scrollY}px`;
    };
    const leave = () => { xh.setAttribute('visibility', 'hidden'); tip.classList.remove('on'); };
    const hit = svg.querySelector('.hit');
    hit.addEventListener('pointermove', move);
    hit.addEventListener('pointerdown', move);
    hit.addEventListener('pointerleave', leave);
  }

  function addDays(iso, k) {
    const d = parseDate(iso); d.setDate(d.getDate() + k);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  }
  function niceTicks(max, n = 4) {
    const raw = max / n, mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const stepv = [1, 2, 2.5, 5, 10].map(m => m * mag).find(m => m >= raw) || raw;
    const out = []; for (let v = 0; v <= max + 1e-9; v += stepv) out.push(+v.toFixed(6));
    return out;
  }
  function legend(el, items) {
    el.innerHTML = items.map(([c, l, k]) => `<span><i class="${k || ''}" style="background:${c}"></i>${l}</span>`).join('');
  }

  function renderCharts(i) {
    const z = S.zoneSel || S.zones[0].key;
    const c = S.data.zones[z], d = S.data.days;
    const total = S.total || nDays();
    const taw = c.taw.map(v => v || 1);
    const aw = c.dr_est.map((v, k) => 100 * (1 - v / taw[k]));
    const lo = c.dr_est.map((v, k) => Math.max(0, 100 * (1 - (v + c.dr_sd[k]) / taw[k])));
    const hi = c.dr_est.map((v, k) => Math.min(100, 100 * (1 - (v - c.dr_sd[k]) / taw[k])));
    const raw = c.dr_raw.map((v, k) => v == null ? null : Math.max(0, Math.min(100, 100 * (1 - v / taw[k]))));
    const truth = c.dr_true.map((v, k) => 100 * (1 - v / taw[k]));
    const stressL = c.raw.map((v, k) => 100 * (1 - v / taw[k]));
    const col = { est: 'var(--series-1)', raw: 'var(--muted-dot)', truth: 'var(--truth)', aqua: 'var(--series-aqua)' };
    legend($('#lg-water'), [[col.est, 'Damla tahmini'], [col.raw, 'Ham sensör', 'dot'], [col.truth, 'Gerçek (simülasyon)']]);
    timeChart($('#ch-water'), {
      label: 'Kullanılabilir su yüzdesi', dates: d.date, total, last: i, height: 240,
      y: { domain: [0, 100], ticks: [0, 25, 50, 75, 100], fmt: v => `%${v}` },
      layers: [
        { type: 'band', lo, hi, color: col.est, opacity: 0.13 },
        { type: 'dots', values: raw, color: col.raw, r: 1.8, opacity: 0.85 },
        { type: 'line', values: truth, color: col.truth, width: 1.3, opacity: 0.75 },
        { type: 'line', values: aw, color: col.est, width: 2 }
      ],
      refs: [{ values: stressL, label: 'stres sınırı', color: 'var(--serious)' }],
      endDots: [{ values: aw, color: col.est }],
      tooltip: k => [[col.est, 'Tahmin', `%${fmt(aw[k])} ±${fmt(100 * c.dr_sd[k] / taw[k])}`],
        [col.raw, 'Ham sensör', raw[k] == null ? 'yok' : `%${fmt(raw[k])}`],
        [col.truth, 'Gerçek', `%${fmt(truth[k])}`], ['', 'Stres sınırı', `%${fmt(stressL[k])}`],
        ['', 'Sulama', `${fmt(c.gross[k])} mm`]]
    });
    const capV = Math.max(30, 1.4 * Math.max(...c.etc.slice(0, i + 1), 1));
    legend($('#lg-flux'), [[col.est, 'Sulama (brüt)', 'box'], [col.aqua, 'Yağış', 'box'], ['var(--ink-2)', 'Bitki su ihtiyacı (ETc)']]);
    timeChart($('#ch-flux'), {
      label: 'Günlük sulama, yağış ve ETc', dates: d.date, total, last: i, height: 200,
      y: { domain: [0, capV], ticks: niceTicks(capV), fmt: v => fmt(v) },
      layers: [
        { type: 'bars', values: d.rain, color: col.aqua },
        { type: 'bars', values: c.gross, color: col.est },
        { type: 'line', values: c.etc, color: 'var(--ink-2)', width: 1.6 }
      ],
      tooltip: k => [[col.est, 'Sulama', `${fmt(c.gross[k], 1)} mm`], [col.aqua, 'Yağış', `${fmt(d.rain[k], 1)} mm`],
        ['var(--ink-2)', 'ETc', `${fmt(c.etc[k], 1)} mm`], ['', 'Derine sızma', `${fmt(c.dp[k], 1)} mm`]]
    });
    const wtMax = Math.max(3.5, ...c.wt.slice(0, i + 1));
    timeChart($('#ch-wt'), {
      label: 'Taban suyu derinliği', dates: d.date, total, last: i, height: 180,
      y: { domain: [0, Math.ceil(wtMax)], ticks: niceTicks(Math.ceil(wtMax), 3), fmt: v => `${fmt(v, 1)} m`, invert: true },
      layers: [{ type: 'line', values: c.wt, color: col.est, width: 2 }],
      refs: [{ values: c.zr, label: 'kök derinliği' }],
      endDots: [{ values: c.wt, color: col.est }],
      tooltip: k => [[col.est, 'Taban suyu', `${fmt(c.wt[k], 2)} m`], ['', 'Kök derinliği', `${fmt(c.zr[k], 2)} m`]]
    });
    const eMax = Math.max(9, ...c.ece.slice(0, i + 1)) * 1.05;
    legend($('#lg-ece'), [[col.est, 'Damla tahmini'], [col.truth, 'Gerçek (simülasyon)']]);
    timeChart($('#ch-ece'), {
      label: 'Kök bölgesi tuzluluğu', dates: d.date, total, last: i, height: 180,
      y: { domain: [0, eMax], ticks: niceTicks(eMax, 3), fmt: v => fmt(v) },
      layers: [{ type: 'line', values: c.ece, color: col.truth, width: 1.3, opacity: 0.75 },
        { type: 'line', values: c.ece_est, color: col.est, width: 2 }],
      refs: [{ y: CROP.eceTh, label: 'pamuk eşiği 7,7' }],
      tooltip: k => [[col.est, 'Tahmin', `${fmt(c.ece_est[k], 2)} dS/m`], [col.truth, 'Gerçek', `${fmt(c.ece[k], 2)} dS/m`]]
    });
  }

  /* ----------------------------------------------------------- comparison */
  function hbar(el, rows, o) {
    const W = Math.max(280, el.clientWidth || 500), rowH = 34, padL = 150, padR = 74, H = rows.length * rowH + 30;
    const lo = o.min ?? 0;
    const max = Math.max(...rows.map(r => r.hi ?? r.v)) * (o.dots ? 1.0 : 1.05);
    const hiAxis = o.dots ? Math.ceil(max / 10) * 10 : max;
    const X = v => padL + (W - padL - padR) * (v - lo) / (hiAxis - lo);
    let s = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="${o.label}">`;
    (o.ticks || []).forEach(t => {
      s += `<line x1="${X(t)}" x2="${X(t)}" y1="0" y2="${H - 24}" stroke="var(--hair)"/>`;
      s += `<text x="${X(t)}" y="${H - 8}" font-size="11" text-anchor="middle" fill="var(--ink-2)">${fmt(t)}</text>`;
    });
    rows.forEach((r, k) => {
      const y = 6 + k * rowH;
      const color = r.key === 'damla' ? 'var(--series-1)' : 'var(--muted-dot)';
      s += `<text x="${padL - 8}" y="${y + 16}" font-size="12.5" text-anchor="end" fill="var(--ink)">${r.label}</text>`;
      if (o.dots) {
        if (r.lo != null) s += `<line x1="${X(r.lo)}" x2="${X(r.hi)}" y1="${y + 12}" y2="${y + 12}" stroke="var(--ink-2)" stroke-width="1.4"/>`;
        s += `<circle cx="${X(r.v)}" cy="${y + 12}" r="5.5" fill="${color}"><title>${r.label}: ${o.fmt(r.v)}</title></circle>`;
        const right = X(r.hi ?? r.v) + 8, fits = right + 70 < W;
        s += `<text x="${fits ? right : X(r.lo ?? r.v) - 8}" y="${y + 16}" font-size="12" text-anchor="${fits ? 'start' : 'end'}" fill="var(--ink)">${o.fmt(r.v)}</text>`;
      } else {
        s += `<rect x="${padL}" y="${y + 6}" width="${Math.max(1, X(r.v) - padL)}" height="14" rx="3" fill="${color}"><title>${r.label}: ${o.fmt(r.v)}</title></rect>`;
        s += `<text x="${X(r.v) + 6}" y="${y + 17}" font-size="12" fill="var(--ink)">${o.fmt(r.v)}</text>`;
      }
    });
    if (!o.dots) s += `<line x1="${padL}" x2="${padL}" y1="0" y2="${H - 24}" stroke="var(--axis)"/>`;
    el.innerHTML = s + '</svg>';
  }

  function renderCompare() {
    const ex = S.experiments && S.experiments.e1_summary;
    if (!ex) {
      $('#cmp-lede').textContent = 'Deney sonuçları bulunamadı. Önce scripts/run_experiments.py çalıştırın.';
      return;
    }
    const by = ex.by_strategy;
    const keys = STRATEGY_ORDER.filter(k => by[k]);
    const g = (k, m) => by[k][m] || {};
    hbar($('#ch-cmp-water'), keys.map(k => ({ key: k, label: STRATEGY_LABELS[k], v: g(k, 'irrigation_mm').mean, lo: g(k, 'irrigation_mm').ci_lo, hi: g(k, 'irrigation_mm').ci_hi })),
      { label: 'Stratejilere göre sezonluk sulama', fmt: v => `${fmt(v)} mm`, ticks: [0, 500, 1000, 1500, 2000] });
    hbar($('#ch-cmp-yield'), keys.map(k => ({ key: k, label: STRATEGY_LABELS[k], v: g(k, 'yield_kg_ha').mean / 10, lo: g(k, 'yield_kg_ha').ci_lo / 10, hi: g(k, 'yield_kg_ha').ci_hi / 10 })),
      { label: 'Stratejilere göre verim', fmt: v => `${fmt(v, 1)} kg/da`, dots: true, min: 540, ticks: [540, 560, 580, 600] });
    const cell = (k, m, d = 0, scale = 1) => {
      const x = g(k, m);
      if (x.mean == null) return '<td>–</td>';
      return `<td>${fmt(x.mean * scale, d)}<span class="ci">${fmt(x.ci_lo * scale, d)}–${fmt(x.ci_hi * scale, d)}</span></td>`;
    };
    $('#cmp-table').innerHTML = `<thead><tr><th>Strateji</th><th>Sulama, mm</th><th>Verim, kg/da</th><th>Derine sızma, mm</th><th>Su verimliliği, kg/m³</th><th>Stresli gün</th><th>Sulama sayısı</th></tr></thead><tbody>` +
      keys.map(k => `<tr class="${k === S.strategy ? 'me' : ''}"><td>${STRATEGY_LABELS[k]}</td>${cell(k, 'irrigation_mm')}${cell(k, 'yield_kg_ha', 0, 0.1)}${cell(k, 'deep_percolation_mm')}${cell(k, 'irrigation_water_productivity', 2)}${cell(k, 'stress_days', 1)}${cell(k, 'events')}</tr>`).join('') + '</tbody>';
    $('#cmp-lede').textContent = `Aynı ${by[keys[0]].n} hava yılı ve aynı tarla her stratejiyle ayrı ayrı simüle edildi. Değerler ortalama; küçük yazı %95 güven aralığı.`;
  }

  /* -------------------------------------------------------------- render */
  function render() {
    const i = S.cursor;
    if (!S.data || i < 0) {
      $('#decision').innerHTML = '<p class="sentence">Sezon henüz başlamadı.</p><p class="sub">Oynat\'a basın; her gün sabah sensörler okunur ve sulama kararı verilir.</p>';
      $('#zones').innerHTML = ''; $('#plan').innerHTML = ''; $('#kpis').innerHTML = ''; $('#today').textContent = '';
      return;
    }
    renderHeader(i);
    if (S.tab === 'today') { renderDecision(i); renderZones(i); renderPlan(i); renderKpis(i); }
    if (S.tab === 'season') { renderSeg(); renderCharts(i); }
    if (S.tab === 'compare') renderCompare();
    $('#play').textContent = S.running ? 'Duraklat' : 'Oynat';
    $('#step').disabled = S.cursor >= (S.total || nDays()) - 1 && S.mode === 'demo';
  }

  function renderSeg() {
    const seg = $('#zone-seg');
    if (!S.zoneSel) S.zoneSel = S.zones[0].key;
    seg.innerHTML = S.zones.map(z => `<button type="button" aria-pressed="${z.key === S.zoneSel}" data-z="${z.key}">${z.name}</button>`).join('');
    seg.querySelectorAll('button').forEach(b => b.addEventListener('click', () => { S.zoneSel = b.dataset.z; render(); }));
  }

  /* ------------------------------------------------------------ controls */
  const TAB_HASH = { today: '#bugun', season: '#sezon', compare: '#karsilastirma' };
  function setTab(tab, push = true) {
    S.tab = tab;
    if (push && location.hash !== TAB_HASH[tab]) history.replaceState(null, '', TAB_HASH[tab]);
    ['today', 'season', 'compare'].forEach(t => {
      $(`#tab-${t}`).setAttribute('aria-selected', String(t === tab));
      $(`#view-${t}`).hidden = t !== tab;
    });
    render();
  }

  async function api(path, body) {
    const r = await fetch(path, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (!r.ok) throw new Error(`${path}: ${r.status}`);
    return r.json();
  }

  function demoTick() {
    if (S.cursor < S.total - 1) { S.cursor += 1; render(); } else { stopDemo(); }
  }
  function stopDemo() { S.running = false; clearInterval(S.timer); S.timer = null; render(); }

  function bindControls() {
    $('#strategy').innerHTML = STRATEGY_ORDER.filter(k => S.mode === 'live' || (S.demo && S.demo.strategies[k]))
      .map(k => `<option value="${k}">${STRATEGY_LABELS[k]}</option>`).join('');
    $('#strategy').value = S.strategy;
    $('#speed').value = String(S.speed);
    $('#strategy').addEventListener('change', async e => {
      S.strategy = e.target.value;
      if (S.mode === 'demo') { loadDemoStrategy(S.strategy, true); render(); }
      else { S.running = false; await api('/api/sim/reset', { strategy: S.strategy }); await loadLive(); }
    });
    $('#play').addEventListener('click', async () => {
      if (S.mode === 'demo') {
        if (S.running) stopDemo();
        else { if (S.cursor >= S.total - 1) S.cursor = 0; S.running = true; S.timer = setInterval(demoTick, 1000 / S.speed); render(); }
      } else if (S.running) { await api('/api/sim/pause', {}); S.running = false; render(); }
      else { await api('/api/sim/run', { speed: S.speed }); S.running = true; render(); }
    });
    $('#step').addEventListener('click', async () => {
      if (S.mode === 'demo') { if (S.running) stopDemo(); demoTick(); }
      else { S.running = false; await api('/api/sim/step', { days: 1 }); }
    });
    $('#speed').addEventListener('change', async e => {
      S.speed = Number(e.target.value);
      if (S.mode === 'demo' && S.running) { clearInterval(S.timer); S.timer = setInterval(demoTick, 1000 / S.speed); }
      if (S.mode === 'live' && S.running) await api('/api/sim/run', { speed: S.speed });
    });
    $('#reset').addEventListener('click', async () => {
      if (S.mode === 'demo') { stopDemo(); S.cursor = 0; render(); }
      else { S.running = false; await api('/api/sim/reset', {}); await loadLive(); }
    });
    ['today', 'season', 'compare'].forEach(t => $(`#tab-${t}`).addEventListener('click', () => setTab(t)));
    const fromHash = Object.keys(TAB_HASH).find(k => TAB_HASH[k] === location.hash);
    if (fromHash) setTab(fromHash, false);
    window.addEventListener('hashchange', () => {
      const t = Object.keys(TAB_HASH).find(k => TAB_HASH[k] === location.hash) || 'today';
      if (t !== S.tab) setTab(t, false);
    });
    let rt;
    window.addEventListener('resize', () => { clearTimeout(rt); rt = setTimeout(render, 120); });
  }

  /* ---------------------------------------------------------- live / demo */
  async function loadLive() {
    const snap = await api('/api/state');
    S.strategy = snap.strategy; S.zones = snap.zones; S.total = snap.n_days; S.running = snap.running;
    S.config = snap.config; S.capacity = snap.config.capacity_m3_day;
    const hist = await api('/api/history');
    S.data = emptyData(S.zones.map(z => z.key));
    Object.assign(S.data, hist);
    S.cursor = nDays() - 1;
    $('#strategy').value = S.strategy;
    render();
  }

  function openStream() {
    if (S.es) S.es.close();
    S.es = new EventSource('/api/stream');
    S.es.addEventListener('day', ev => {
      const msg = JSON.parse(ev.data);
      if (!S.data || msg.day.t !== nDays()) { loadLive(); return; }
      appendDay(S.data, msg.day);
      S.cursor = nDays() - 1;
      render();
    });
    S.es.addEventListener('snapshot', ev => {
      const snap = JSON.parse(ev.data);
      if (!S.data || snap.t !== nDays() || snap.strategy !== S.strategy) loadLive();
    });
    S.es.addEventListener('status', ev => { S.running = JSON.parse(ev.data).running; render(); });
  }

  function loadDemoStrategy(key, keepCursor) {
    const ds = S.demo.strategies[key];
    S.strategy = key; S.zones = ds.zones; S.data = ds.history; S.total = ds.history.days.date.length;
    S.config = ds.config; S.capacity = ds.config.capacity_m3_day;
    if (!keepCursor) {
      const k = ds.history.days.das.indexOf(S.demo.start_das ?? 75);
      S.cursor = k >= 0 ? k : 0;
    }
    S.cursor = Math.min(S.cursor, S.total - 1);
  }

  async function boot() {
    if (!window.DAMLA_DEMO && window.DAMLA_DEMO_URL) {
      try { window.DAMLA_DEMO = await (await fetch(window.DAMLA_DEMO_URL)).json(); }
      catch (e) { $('#mode').textContent = 'Demo verisi yüklenemedi.'; return; }
    }
    if (window.DAMLA_DEMO) {
      S.mode = 'demo'; S.demo = window.DAMLA_DEMO; S.experiments = S.demo.experiments || null;
      loadDemoStrategy(S.demo.default_strategy || 'damla', false);
      $('#mode').textContent = 'Çevrimdışı demo: kayıtlı bir sezon oynatılıyor';
      bindControls(); render();
      return;
    }
    try {
      await api('/api/health');
      S.mode = 'live';
      $('#mode').textContent = 'Canlı: Damla sunucusuna bağlı';
      bindControls();
      await loadLive();
      if (new URLSearchParams(location.search).get('stream') !== '0') openStream();
      try { S.experiments = await api('/api/experiments'); } catch (e) { S.experiments = null; }
    } catch (err) {
      $('#mode').textContent = 'Sunucuya ulaşılamadı. python -m damla.api ile başlatın.';
      $('#decision').innerHTML = '<p class="sentence">Damla sunucusu çalışmıyor.</p><p class="sub">Terminalde <code>python -m damla.api</code> komutunu çalıştırıp sayfayı yenileyin.</p>';
    }
    if ('serviceWorker' in navigator && location.protocol.startsWith('http')) {
      navigator.serviceWorker.register('sw.js').catch(() => {});
    }
  }

  window.addEventListener('error', e => {
    const m = $('#mode');
    if (m) m.textContent = `Beklenmeyen hata: ${e.message}`;
    document.body.dataset.error = `${e.message} @ ${e.lineno}:${e.colno}`;
  });
  window.addEventListener('unhandledrejection', e => {
    const m = $('#mode');
    if (m) m.textContent = `Beklenmeyen hata: ${e.reason && e.reason.message ? e.reason.message : e.reason}`;
    document.body.dataset.error = String(e.reason && e.reason.stack ? e.reason.stack : e.reason);
  });
  document.addEventListener('DOMContentLoaded', boot);
})();
