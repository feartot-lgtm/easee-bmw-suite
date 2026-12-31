/* Easee BMW Suite V5.0 – kompakte, rein lesende Lovelace-Karte mit BMW-Ladesteckerverriegelung.
 * Keine externen Abhängigkeiten. Energieperioden aus ereignisgesteuerter lokaler Bilanz.
 * Die Ladeaktionen verbleiben in den vorhandenen Dashboard-Schaltflächen.
 */
(() => {
  const TAG = "easee-bmw-suite-card";
  if (customElements.get(TAG)) return;
  const refreshMs = 60_000;
  // Historienabfrage nur bei sichtbarer Karte nach Start/Wiederverbindung/Zustandswechsel. 60 s Mindestabstand.
  const historyDays = 10;
  const historyMs = historyDays * 86400_000;
  const pilotConnected = new Set(["b","c","d"]);
  const knownStatus = new Set(["Available","Preparing","Charging","SuspendedEV",
    "SuspendedEVSE","Finishing","Unavailable","Faulted","Reserved"]);
  const formatter = new Intl.NumberFormat("de-DE", {
    minimumFractionDigits: 2, maximumFractionDigits: 2
  });
  const active = new Set(["Charging", "SuspendedEV", "SuspendedEVSE"]);
  const statusMap = {
    Available: ["Bereit", "gray"], Preparing: ["Wartet auf Freigabe", "amber"],
    Charging: ["Lädt", "green"], SuspendedEV: ["Pause durch Fahrzeug", "amber"],
    SuspendedEVSE: ["Pause durch Wallbox", "amber"], Finishing: ["Laden beendet", "gray"],
    Unavailable: ["Deaktiviert", "gray"], Faulted: ["Fehler", "red"],
    Reserved: ["Reserviert", "amber"], unknown: ["Unbekannt", "red"],
    unavailable: ["OCPP nicht verfügbar", "red"]
  };
  function number(raw, signed = false) {
    if (typeof raw !== "number" && (typeof raw !== "string" || raw.trim() === "")) return null;
    const value = Number(raw);
    return Number.isFinite(value) && (signed || value >= 0) ? value : null;
  }
  function reading(entity, baseUnit) {
    const n = number(entity?.state);
    const unit = entity?.attributes?.unit_of_measurement;
    if (n === null) return null;
    if (unit === baseUnit) return n;
    if (unit === "k" + baseUnit) return n * 1000;
    return null;
  }
  function houseGrid(states,c) {
    for (const [id,sign,source] of [[c.grid_entity ?? "sensor.example_grid_power",1,"Shelly Pro 3EM"],[c.grid_fallback_entity ?? "sensor.example_grid_fallback",-1,"GoodWe (Fallback)"]]) {
      const e=states[id], raw=number(e?.state,true), unit=e?.attributes?.unit_of_measurement;
      const t=Date.parse(e?.last_reported ?? e?.last_updated ?? e?.last_changed);
      if (raw===null || !["W","kW"].includes(unit) || !Number.isFinite(t) || Date.now()-t>90_000 || t>Date.now()+5_000) continue;
      return {kw:sign*raw/(unit==="W"?1000:1),source};
    }
    return {kw:null,source:"Kein gültiger Netzmesswert"};
  }
  const format = (n, unit) => n === null ? "— " + unit : formatter.format(n) + " " + unit;
  const oneDecimal = new Intl.NumberFormat("de-DE", {
    minimumFractionDigits: 1, maximumFractionDigits: 1
  });
  const integer = new Intl.NumberFormat("de-DE", {maximumFractionDigits: 0});
  const sourceKeys = ["grid","pv","battery","unknown"];
  const sourceNames = ["Netz","PV","Batterie","Unbekannt"];
  const sourceColors = ["#469af0","#56bd77","#e5af49","#8a8f97"];
  const euros = n => new Intl.NumberFormat("de-DE",{style:"currency",currency:"EUR"}).format(n);
  function splitRound(values, scale=1, normalized=false) {
    const total = values.reduce((a,b)=>a+b,0);
    if (!total) return values.map(()=>0);
    const raw = values.map(v=>normalized?v/total*100:v*scale);
    const out=raw.map(Math.floor);
    let left=(normalized?100:Math.round(total*scale))-out.reduce((a,b)=>a+b,0);
    const order=raw.map((v,i)=>[i,v-out[i]]).sort((a,b)=>b[1]-a[1]||a[0]-b[0]);
    for (let k=0;k<left;k++) out[order[k%order.length][0]]++;
    return out.map(v=>normalized?v:v/scale);
  }
  function partsOf(bucket) {
    if (!bucket||typeof bucket!=="object") return null;
    const a=sourceKeys.map(k=>number(bucket[k]));
    return a.some(v=>v===null)?null:a;
  }
  // Optional local historical last-session snapshot (display only, never booked again).
  const historicalIdle = new Set(["Available","Unavailable","Finishing","Reserved"]);
  function historicalSession(c,states,att,mode,sessionTotal,tx,connected) {
    const h=c.historical_last_session;
    if (!h || typeof h!=="object" || !Number.isFinite(h.kwh) || !Number.isFinite(h.price) || h.kwh<=0 || h.price<0) return null;
    const matches=(value,expected)=>number(value)!==null&&Math.abs(Number(value)-expected)<0.0005;
    const reg=reading(states[c.energy_entity],"Wh");
    const observed=partsOf(att?.session);
    if (!connected || c.box!==h.box || !historicalIdle.has(mode) ||
        att?.energy_mode!=="ledger_v2" || att.historical_seed_id!==h.seed ||
        att.storage_ok!==true || att.bootstrap_pending!==false || att.register_anomaly!==false ||
        att.live_status!==mode ||
        !matches(att.register_kwh,h.register) ||
        !matches(att.historical_estimated_kwh,h.register) || !matches(att.bridge_kwh,h.bridge) ||
        reg===null || !matches(reg/1000,h.register) || !matches(sessionTotal,h.kwh) ||
        (validTx(tx) && String(tx)!==h.tx) ||
        (att.session_tx!=null && String(att.session_tx)!==h.tx) ||
        !observed || observed.some(v=>v>1e-8)) return null;
    return {parts:[h.kwh,0,0,0],cost:h.kwh*h.price};
  }
  function energyBar(parts, percentages=false) {
    if (!Array.isArray(parts)||parts.length!==4||parts.some(v=>typeof v!=="number"||!Number.isFinite(v)||v<0)) return '<span class="missing">—</span>';
    const total=parts.reduce((a,b)=>a+b,0);
    if (!total) return '<span class="missing">—</span>';
    const labels=splitRound(parts,10,percentages);
    const n=parts[3]>1e-7?4:3;
    const bar=parts.slice(0,n).map((v,i)=>`<span style="width:${100*v/total}%;background:${sourceColors[i]}"></span>`).join("");
    const label=labels.slice(0,n).map((v,i)=>`<span style="color:${sourceColors[i]}" title="${sourceNames[i]}">${percentages?integer.format(v)+"%":oneDecimal.format(v)}</span>`).join(percentages?'<span class="slash">/</span><wbr>':'<span class="slash">/</span>');
    const title=parts.slice(0,n).map((v,i)=>`${sourceNames[i]}: ${oneDecimal.format(v)}${percentages?" kWh":""}`).join(" · ");
    return `<div class="source-track" title="${title}">${bar}</div><div class="source-values">${label}</div>`;
  }

  function temperature(entity) {
    const n = number(entity?.state, true);
    const unit = entity?.attributes?.unit_of_measurement;
    if (n === null) return null;
    if (unit === "°C") return n;
    if (unit === "°F") return (n - 32) * 5 / 9;
    if (unit === "K") return n - 273.15;
    return null;
  }
  function duration(n) {
    if (n === null || !Number.isFinite(n) || n < 0) return "—";
    const m = Math.floor(n);
    const days = Math.floor(m / 1440);
    const hours = Math.floor(m / 60) % 24;
    if (days) return days + " T " + String(hours).padStart(2, "0") + " h";
    return hours ? hours + " h " + String(m % 60).padStart(2, "0") + " min" : m + " min";
  }
  // Home Assistant History WS: s=state, lc/lu=Unix-Sekunden. Ein künstlicher
  // Anfangszustand am Abfragebeginn ist KEIN nachgewiesenes Anschlussereignis.
  function historyRows(rows, from, now) {
    if (!Array.isArray(rows)) return [];
    return rows.flatMap(r => {
      const t = Math.floor((r.lc ?? r.lu) * 1000);
      if (!Number.isFinite(t) || typeof r.s !== "string" || t > now) return [];
      return [{t:Math.max(t,from),s:r.s}];
    });
  }
  function timeline(rows, live, from, now) {
    const byTime = new Map();
    for (const r of [...rows,...live]) {
      if (r.t >= from && r.t <= now) byTime.set(r.t,r);
    }
    const result = [];
    for (const r of [...byTime.values()].sort((a,b)=>a.t-b.t)) {
      if (result.at(-1)?.s !== r.s) result.push(r);
    }
    return result;
  }
  const validTx = s => /^\d+$/.test(s ?? "") && Number(s) > 0;
  // Aktuelle oder letzte OCPP-1.6-Transaktion. Kein Rückgriff auf Time.Session.
  function transaction(rows) {
    let tx=null, previous=null;
    for (const r of rows) {
      if (validTx(r.s)) {
        if (tx?.id === r.s) {
          // Dieselbe eindeutige ID kann nach einem kurzen Integrationsausfall
          // oder einer irrtümlichen 0-Meldung wieder erscheinen.
          tx.end=null;tx.endObserved=false;
        } else {
          // Positive ID nach 0/anderer ID belegt eine neue Transaktion.
          // Wenn die Historie mit einer laufenden ID beginnt: Start nicht beweisbar.
          const observed = previous === "0" || (validTx(previous) && previous !== r.s) ||
            (tx !== null && tx.id !== r.s);
          tx={id:r.s,start:observed?r.t:null,end:null,startObserved:previous==="0" || validTx(previous),endObserved:false};
        }
      } else if (r.s === "0" && tx && tx.end === null) {
        tx.end=r.t;tx.endObserved=previous===tx.id;
      }
      previous=r.s;
    }
    return tx;
  }
  function chargingTime(rows, start, end) {
    if (start === null || end < start || !rows.length) return null;
    let at=start, state=null, ms=0, incomplete=false;
    for (const r of rows) {
      if (r.t <= start) {state=r.s;continue;}
      if (r.t >= end) break;
      if (state === "Charging") ms += r.t-at;
      else if (!knownStatus.has(state)) incomplete=true;
      state=r.s;at=r.t;
    }
    if (state === "Charging") ms += end-at;
    else if (!knownStatus.has(state) && end>at) incomplete=true;
    return {minutes:ms/60_000,incomplete};
  }
  // Pilot Mode bleibt auch bei abgeschalteter Easee-Wallbox verfügbar.
  // Nur a -> b/c/d gilt als sicher beobachteter Anschluss. Unbekannte Zustände
  // können einen nicht beobachteten Replug verbergen, daher dann kein Schätzwert.
  function connectedSince(rows) {
    let prev=null, start=null;
    for (const r of rows) {
      if (pilotConnected.has(r.s)) {
        if (prev === "a") start=r.t;
        else if (!pilotConnected.has(prev)) start=null;
      } else start=null;
      prev=r.s;
    }
    return pilotConnected.has(prev)?start:null;
  }
  const formatTemp = n => n === null ? "—" : oneDecimal.format(n) + " °C";
  const involved = mode => active.has(mode) || mode === "Preparing";
  class EaseeCompact extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({mode: "open"});
      this.shadowRoot.innerHTML = `
        <style>
          :host { display:block; }
          ha-card {
            box-sizing:border-box; display:block; padding: 18px 14px 18px;
            color:var(--primary-text-color); font-family:inherit;
            font-size:14px; line-height:1.4; overflow:hidden;
          }
          .heading { font-size:16px; font-weight:600; line-height:1.35; }
          .top { display:grid; grid-template-columns:minmax(0,1fr) auto; align-items:center; gap:5px; }
          .top.no-soc { grid-template-columns:1fr; }
          .soc { text-align:right; min-width:65px; padding-top:5px; }
          .soc[hidden] { display:none; }
          .soc-values {display:flex; align-items:baseline; gap:4px; justify-content:flex-end; flex-wrap:wrap;}
          .target {font-size:13px;font-weight:600;color:var(--secondary-text-color);white-space:nowrap;}
          .soc-value { color:var(--success-color,#57c38b); font-size:21px; font-weight:700; line-height:1.35; margin-top:4px; white-space:nowrap; }
          .soc-track { background:var(--divider-color,#424242); border-radius:100px; height:5px; margin:4px 0 0 auto; width:100%; min-width:62px; overflow:hidden; }
          .soc-fill { background:var(--success-color,#57c38b); height:100%; width:0; border-radius:100px; }
          .power { font-size:25px; line-height:1.25; font-weight:700; margin-top:12px; }
          .status { display:flex; align-items:center; gap:7px; margin-top:7px; min-height:20px; font-size:13px; }
          .dot { width:13px; height:13px; flex:none; border-radius:50%; background:#80858b; box-shadow:inset 0 1px 3px #ffffff40; }
          .dot.green { background:linear-gradient(145deg,#8af1bf,#29965a); }
          .dot.amber { background:linear-gradient(145deg,#ffe599,#d59a28); }
          .dot.red { background:linear-gradient(145deg,#ff9d9d,#d04444); }
          .line { height:1px; background:var(--divider-color,rgba(128,128,128,.25)); margin:16px 0 14px; }
          .label { font-size:14px; color:var(--secondary-text-color); line-height:1.4; }
          .session { font-size:clamp(14px,4.6cqi,20px); font-weight:650; line-height:1.4; margin-top:9px; }
          .periods { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; }
          .metric { font-size:clamp(13px,4cqi,16px); font-weight:650; margin-top:10px; line-height:1.35; overflow-wrap:normal; }
          .temps { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:5px; }
          .temps .label { font-size:12px; }
          .temp { margin-top:6px; font-weight:600; font-size:14px; white-space:nowrap; }
          .power,.session,.metric,.temp,.soc-value { font-variant-numeric:tabular-nums; }
          ha-card { container-type:inline-size; }
          @container (max-width:340px) {
            .session-row .label {min-height:2.8em;font-size:12px;}
            .session {font-size:clamp(13px,4.5cqi,17px);}
            .metric {font-size:clamp(12px,4cqi,15px);}
          }
          @container (max-width:235px) {
            .power {font-size:21px;}
            .session {font-size:13px;}
            .label {font-size:12px;}
            .metric {font-size:12px;}
            .temp {font-size:12px;}
            .soc-value {font-size:18px;}
            .temps .label {font-size:11px;}
            .soc-track {min-width:52px;}
            .target {font-size:11px;}
            .soc-values {gap:3px;}
          }
          .session {overflow-wrap:normal;}
          .heading {margin-bottom:8px;}
          .top {display:block;}
          .top .headrow {display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap;}
          .legend {display:flex;align-items:center;gap:7px;flex-wrap:wrap;font-size:13px;font-weight:650;}
          .legend span {white-space:nowrap;}
          .legend .n {color:#469af0;} .legend .p {color:#56bd77;} .legend .b {color:#e5af49;}
          .soc {padding:0;min-width:0;}
          .soc-values {gap:3px;white-space:nowrap;flex-wrap:nowrap;font-size:14px;}
          .soc-label {font-size:13px;color:var(--secondary-text-color);}
          .soc-value {font-size:16px;margin:0;color:#56bd77;}
          .target {font-size:15px;font-weight:800;color:var(--primary-text-color);}
          .soc-track {height:4px;margin-top:2px;max-width:95px;}
          .power-row {display:flex;gap:8px;align-items:baseline;justify-content:space-between;flex-wrap:wrap;margin-top:11px;}
          .power {font-size:26px;margin:0;}
          .status {font-size:15px;font-weight:600;margin:0;gap:7px;}
          .dot {width:15px;height:15px;}
          .source-track {height:6px;display:flex;overflow:hidden;border-radius:20px;background:var(--divider-color,#444);margin-top:7px;}
          .source-track span {height:100%;display:block;}
          .source-values {display:flex;gap:2px;align-items:center;flex-wrap:wrap;font-size:12px;font-weight:650;margin-top:4px;font-variant-numeric:tabular-nums;}
          .energy-periods .source-values {display:block;white-space:normal;overflow-wrap:normal;word-break:normal;font-size:clamp(10px,2.7cqi,12px);line-height:1.35;}
          .energy-periods .source-values span {white-space:nowrap;}
          .energy-periods .slash {margin:0 1px;}
          .session-main {display:flex;align-items:baseline;gap:4px;flex-wrap:wrap;}
          #live-split .source-values,#session-split .source-values {font-size:14px;gap:5px;}
          #live-split .source-values::after {content:" kW";color:var(--secondary-text-color);font-weight:400;}
          #session-split .source-values::after {content:" kWh";color:var(--secondary-text-color);font-weight:400;}
          .slash,.missing,.coverage {color:var(--secondary-text-color);}
          .house {display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;font-size:13px;margin-top:8px;font-variant-numeric:tabular-nums;}
          .locks {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:7px;margin-top:8px;}
          .locks .label {font-size:12px;}
          .cable {font-size:13px;font-weight:600;overflow-wrap:anywhere;}
          .cable[data-lock="locked"] {color:#56bd77;}
          .cable[data-lock="error"] {color:var(--error-color,#e17f7f);}
          .cable[data-lock="unknown"] {color:var(--secondary-text-color);}
          #bmw-lock-box[hidden] {display:none;}
          @container (max-width:235px) {.locks{grid-template-columns:1fr;gap:4px;}}
          .house b {color:var(--primary-text-color);font-weight:650;}
          .coverage:empty,.session-dates:empty {display:none;}
          .session-dates {font-size:12px;line-height:1.4;margin-top:3px;color:var(--primary-text-color);white-space:nowrap;letter-spacing:-.1px;}
          .coverage {font-size:11px;line-height:1.3;margin-top:4px;overflow-wrap:anywhere;}
          .cost {font-size:12px;color:var(--secondary-text-color);font-weight:600;white-space:nowrap;}
          .session {font-size:clamp(13px,4.6cqi,19px);}
          .metric {font-size:clamp(13px,4cqi,16px);}
          .line {margin:13px 0 11px;}
          @container (max-width:320px) { .legend {font-size:12px;gap:5px;} .soc-values {font-size:12px;} .soc-label {font-size:12px;} .target {font-size:13px;} .soc-value {font-size:14px;} .source-values {font-size:11px;} .status {font-size:14px;} }


        </style>
        <ha-card>
          <div class="heading" id="name"></div>
          <div class="top" id="top">
            <div class="headrow">
              <div class="legend"><span class="n">● Netz</span><span class="p">● PV</span><span class="b">● Batterie</span></div>
              <div class="soc" id="soc-box">
                <div class="soc-values"><span class="soc-label">BMW</span><span class="soc-value" id="soc">— %</span><span class="target" id="target" title="Eingestelltes Ladeziel">/ — %</span></div>
                <div class="soc-track" aria-hidden="true"><div class="soc-fill" id="soc-fill"></div></div>
              </div>
            </div>
            <div class="power-row"><div class="power" id="power">— kW</div><div class="status"><span class="dot" id="dot" aria-hidden="true"></span><span id="status">Unbekannt</span></div></div>
            <div id="live-split" aria-label="Momentane Leistungsaufteilung"></div><div class="coverage" id="live-coverage"></div>
            <div class="house"><span>Netzbezug Haus: <b id="house-grid">— kW</b></span></div>
            <div class="locks">
              <div><div class="label">Wallbox</div><div class="cable" id="cable-lock" title="Easee: Verriegelung an der Wallbox">—</div></div>
              <div id="bmw-lock-box" hidden><div class="label">BMW</div><div class="cable" id="bmw-lock" title="Letzter gemeldeter Verriegelungsstatus am Fahrzeug">—</div></div>
            </div>
          </div>
          <div class="line"></div>
          <div class="periods session-row">
            <div><div class="label" id="session-label">Aktuelle Session</div><div class="session-main"><span class="session" id="session">— kWh</span><span class="cost" id="session-cost"></span></div></div>
            <div><div class="label" title="Nur OCPP-Status Charging in dieser Transaktion">Ladedauer</div><div class="session" id="duration">—</div></div>
            <div><div class="label" title="Zeit seit erkanntem Anschluss des Fahrzeugs (Easee Pilot Mode)">Angeschlossen</div><div class="session" id="connected">—</div></div>
          </div>
          <div class="session-dates" id="session-dates"></div>
          <div id="session-split"></div><div class="coverage" id="session-coverage"></div>
          <div class="line"></div>
          <div class="periods energy-periods">
            <div><div class="label">Woche</div><div class="metric" id="week">— kWh</div><div id="week-split"></div></div>
            <div><div class="label">Monat</div><div class="metric" id="month">— kWh</div><div id="month-split"></div></div>
            <div><div class="label">Insgesamt</div><div class="metric" id="total">— kWh</div><div id="total-split"></div></div>
          </div>
          <div class="coverage" id="period-coverage"></div>
          <div class="line"></div>
          <div class="temps">
            <div><div class="label">Außen</div><div class="temp" id="temp-out">—</div></div>
            <div><div class="label" title="Temperatur der BMW-Hochvoltbatterie">BMW-HV-Akku</div><div class="temp" id="temp-hv">—</div></div>
            <div><div class="label" title="Interne Temperatur der Wallbox">Wallbox</div><div class="temp" id="temp-box">—</div></div>
          </div>
        </ha-card>`;
      this._resetHistory();
      this._visibility = () => {
        if (!document.hidden) {
          this._resetHistory();
          this._collectLive();
          this._render();
          this._refreshHistory();
        }
      };
    }
    setConfig(config) {
      // Abwärtskompatibel mit vorherigem Dashboard-YAML.
      const bmwBase=typeof config.soc_entity === "string" && config.soc_entity.endsWith("_battery_hv_state_of_charge")
        ? config.soc_entity.slice(0,-"_battery_hv_state_of_charge".length) : null;
      config={...config,
        bmw_lock_entity:config.bmw_lock_entity ?? (bmwBase ? bmwBase+"_charging_port_plug_lock_state" : null),
        bmw_plug_entity:config.bmw_plug_entity ?? (bmwBase ? bmwBase+"_charging_port_plug_state" : null),
        bmw_tracker_entity:config.bmw_tracker_entity ?? (bmwBase?.startsWith("sensor.") ? "device_tracker."+bmwBase.slice(7) : null),
        other_pilot_entity:config.other_pilot_entity ?? (config.box === "oben" ? "sensor.example_unten_pilot_mode" : config.box === "unten" ? "sensor.example_oben_pilot_mode" : null),
        transaction_entity:config.transaction_entity ?? `sensor.example_${config.box}_transaction_id`,
        pilot_entity:config.pilot_entity ?? `sensor.example_${config.box}_pilot_mode`,
        attribution_entity:config.attribution_entity ?? `sensor.easee_energie_${config.box}`};
      const fields = ["status_entity","availability_entity","charge_control_entity","session_entity","energy_entity", "transaction_entity","pilot_entity", "soc_entity", "target_soc_entity", "outdoor_temperature_entity", "wallbox_temperature_entity", "other_status_entity", "controller_entity"];
      if (!config.name || fields.some(k => typeof config[k] !== "string" || !config[k].includes(".")) ||
          !Array.isArray(config.power_entities) || !config.power_entities.length ||
          config.power_entities.some(e => typeof e !== "string" || !e.includes("."))) {
        throw new Error("Easee-Karte: Name und Entitäts-IDs konfigurieren.");
      }
      this._config = {...config, power_entities:[...config.power_entities]};
      this._resetHistory();
      this._collectLive();
      this._render();
      this._refreshHistory();
    }
    set hass(hass) {
      this._hass = hass;
      if (hass?.connection?.connected === false) {
        if (this._history || this._historyBusy) this._resetHistory();
      } else this._collectLive();
      this._render();
      this._refreshHistory();
    }
    connectedCallback() {
      clearInterval(this._timer);
      this._timer = setInterval(() => {
        if (!document.hidden) {
          this._render();
          this._refreshHistory();
        }
      }, 10_000);
      document.addEventListener("visibilitychange", this._visibility);
      this._collectLive();
      this._refreshHistory();
    }
    disconnectedCallback() {
      clearInterval(this._timer);
      document.removeEventListener("visibilitychange", this._visibility);
      this._resetHistory();
    }
    getCardSize() { return 8; }
    _el(id) { return this.shadowRoot.getElementById(id); }
    _render() {
      const c = this._config;
      if (!c) return;
      this._el("name").textContent = c.name;
      const s = this._hass?.states ?? {};
      const mode = s[c.status_entity]?.state ?? "unknown";
      let [status,color] = statusMap[mode] ?? ["Unbekannt","red"];
      if (mode === "Unavailable" &&
          (s[c.availability_entity]?.state !== "off" || s[c.charge_control_entity]?.state !== "off")) {
        [status,color] = ["Lokale Zustände prüfen","amber"];
      }
      this._el("dot").className = "dot " + color;
      this._el("status").textContent = status;

      let watts = null;
      for (const id of c.power_entities) {
        const entity=s[id], value = reading(entity, "W");
        const stamp=Date.parse(entity?.last_reported ?? entity?.last_updated ?? entity?.last_changed);
        const changed=Date.parse(s[c.status_entity]?.last_changed);
        if (value !== null && Number.isFinite(stamp) && Date.now()-stamp<=75_000 &&
            stamp<=Date.now()+5_000 && (mode!=="Charging" || !Number.isFinite(changed) || stamp>=changed-5_000)) {
          watts = value; break;
        }
      }
      // Kein alter positiver Messwert als gegenwärtige Ladeleistung anzeigen.
      const current = mode === "Charging" || (watts === 0 && !["unknown","unavailable","Faulted"].includes(mode));
      const companion=s[c.attribution_entity];
      const att=companion && !["unknown","unavailable"].includes(companion.state)?companion.attributes:null;
      const liveFresh=att?.energy_mode!=="ledger_v2" || mode!=="Charging" || (number(att.live_at)!==null && Date.now()-1000*att.live_at<=90_000 && Date.now()-1000*att.live_at>=-5_000);
      const live=liveFresh && att?.live_status===mode && Array.isArray(att?.live_kw) && att.live_kw.length===4 && att.live_kw.every(v=>number(v)!==null)?att.live_kw.map(Number):null;
      const load=this._hass?.connection?.connected===false?null:mode==="Charging"?(live&&live.reduce((a,b)=>a+b,0)>0?live.reduce((a,b)=>a+b,0):current&&watts!==null?watts/1000:null):knownStatus.has(mode)&&mode!=="Faulted"?0:null;
      this._el("power").textContent=load===null?"— kW":oneDecimal.format(load)+" kW";
      this._el("live-split").innerHTML=mode==="Charging"&&live&&live.reduce((a,b)=>a+b,0)>0?energyBar(live):"";
      this._el("live-coverage").textContent=mode==="Charging"&&live&&live[3]>0.001?"Grau: unbekannt":"";
      const houseReading=houseGrid(s,c);
      const house=this._hass?.connection?.connected===false ? null : houseReading.kw;
      const lock=this._el("cable-lock");
      const lockState=this._hass?.connection?.connected===false?null:att?.cable_lock;
      lock.textContent=lockState==="locked"?"🔒 Verriegelt":lockState==="unlocked"?"🔓 Entriegelt":"—";
      if (lock.dataset) lock.dataset.lock=lockState??"unknown";
      lock.title=att?.cable_lock_entity?`${att.cable_lock_entity} · Letzter Easee-Cloud-Status (Wallbox-Buchse)`:"Kein eindeutiger Verriegelungssensor verfügbar";
      this._el("house-grid").textContent=house===null?"— kW":oneDecimal.format(Math.max(0,house))+" kW";
      this._el("house-grid").title=houseReading.source;
      this._el("power").title = current && watts !== null ? "" : "Kein eindeutiger aktueller Leistungsmesswert";

      const sessionWh = reading(s[c.session_entity], "Wh");
      this._el("session-label").textContent = active.has(mode) ? "Aktuelle Session" :
        mode === "Preparing" ? "Session (wartet)" : "Letzte Session";
      const tx=s[c.transaction_entity]?.state;
      const fallback=att?.last_session_fallback;
      const fallbackReg=reading(s[c.energy_entity],"Wh");
      // Cloud/ledger fallback is strictly for the idle box and never for a new
      // transaction, a backend fault, or a stale/disconnected browser.
      const useFallback=this._hass?.connection?.connected!==false && historicalIdle.has(mode)
        && !validTx(tx) && att?.live_status===mode && att.storage_ok===true
        && att.register_anomaly===false && att.bootstrap_pending===false
        && fallbackReg!==null && number(att.register_kwh)!==null && Math.abs(fallbackReg/1000-att.register_kwh)<0.0005
        && (sessionWh===null || sessionWh===0)
        && ["historical","easee","ledger"].includes(fallback?.source)
        && number(fallback.kwh)!==null && fallback.kwh>0;
      const sessionTotal=mode==="Preparing"?null:useFallback?Number(fallback.kwh):sessionWh===null?null:sessionWh/1000;
      this._el("session").textContent=sessionTotal===null?"— kWh":
        (useFallback&&fallback.source==="ledger"?"≥ ":"")+oneDecimal.format(sessionTotal)+" kWh";
      const sessionValid=att && att.session_tx && (validTx(tx)?String(att.session_tx)===String(tx):historicalIdle.has(mode));
      const historic=historicalSession(c,s,att,mode,sessionTotal,tx,this._hass?.connection?.connected!==false);
      const sessionParts=historic?.parts??(useFallback?partsOf(fallback.parts):sessionValid?partsOf(att.session):null);
      const observed=sessionParts?.reduce((a,b)=>a+b,0)??0;
      const cost=historic?.cost??(useFallback?number(fallback.parts?.cost):sessionValid?number(att.session?.cost):null);
      const coherent=sessionTotal!==null && sessionParts && observed<=sessionTotal+0.011;
      const complete=coherent && Math.abs(sessionTotal-observed)<=0.005 && sessionParts[3]<0.001 && !(useFallback&&fallback.source==="ledger");
      this._el("session-cost").textContent=coherent&&observed>0&&cost!==null&&(cost>0||complete)?`(${complete?"":"≥ "}${euros(cost)})`:"(— €)";
      const shownSession=coherent?sessionParts.map((x,i)=>i===3?x+Math.max(0,sessionTotal-observed):x):sessionTotal!==null&&sessionTotal>0?[0,0,0,sessionTotal]:null;
      this._el("session-split").innerHTML=att&&shownSession&&sessionTotal>0?energyBar(shownSession):"";
      const estimateTitle=historic?"Letzte Session laut Easee-/OCPP-Export; Netzanteil historisch geschätzt. Bereits in der Energiebilanz enthalten.":
        useFallback?({historical:"Easee-Session und passender letzter historischer Tag; Aufteilung geschätzt, bereits in der Bilanz enthalten.",
          easee:"Letzte von Easee gemeldete Session; Quelle und Kosten nicht belegt.",
          ledger:"Letzter dauerhaft erfasster Bilanzstand; OCPP-Sessionzähler nicht verfügbar."}[fallback.source]):"";
      for (const id of ["session","session-cost","session-split"]) this._el(id).title=estimateTitle;
      this._el("session-coverage").textContent=!att?"Energieaufteilung nicht verfügbar":att.storage_ok===false?"Speicherfehler – Werte noch nicht dauerhaft gespeichert":att.register_anomaly?"Zählerstand rückläufig – Zuordnung pausiert":
        coherent&&observed>0&&!complete&&!useFallback?`Erfasst ${oneDecimal.format(observed)} von ${oneDecimal.format(sessionTotal)} kWh · grau: unbekannt`:"";

      this._renderTimes(mode,att,sessionTotal,useFallback?fallback:null);
      const totalWh=reading(s[c.energy_entity],"Wh");


      // Nur einmal anzeigen: an der ausgewählten/angeschlossenen Box, sonst oben.
      // BMW-Akku ist ein Fahrzeugwert; keine Fahrzeugidentifizierung durch OCPP.
      const otherMode = s[c.other_status_entity]?.state ?? "unknown";
      const controller = s[c.controller_entity]?.attributes ?? {};
      const selected = ["oben","unten"].includes(controller.selected_box) && controller.mode==="active" && controller.ready && !controller.fault && !controller.inhibited ? controller.selected_box : null;
      const fallbackSoc = involved(mode) !== involved(otherMode) ? involved(mode) :
        selected !== null ? c.box === selected : c.box === "oben";
      // BMW ist ein Fahrzeugwert, kein Identitätsnachweis der Wallbox.
      // Das Label bleibt auch ohne Zuordnung einmal sichtbar (am BMW-SOC).
      // Nur bei plausibler, widerspruchsfreier Zuordnung wird der Lock-Rohwert
      // als Verriegelungsstatus dargestellt, sonst eine neutrale Information.
      const lower = e => typeof s[e]?.state === "string" ? s[e].state.toLowerCase() : "unknown";
      const frontendOnline=this._hass?.connection?.connected!==false;
      const bmwHome=lower(c.bmw_tracker_entity), bmwPlug=lower(c.bmw_plug_entity);
      const ownPilot=lower(c.pilot_entity), otherPilot=lower(c.other_pilot_entity);
      const otherBox=c.box==="oben"?"unten":"oben";
      const canAssign=frontendOnline && bmwHome==="home" && bmwPlug==="connected";
      const ownsBmw=canAssign && pilotConnected.has(ownPilot) && otherPilot==="a" &&
        ["Available","Unavailable"].includes(otherMode) && (selected===null || selected===c.box);
      const otherOwnsBmw=canAssign && pilotConnected.has(otherPilot) && ownPilot==="a" &&
        ["Available","Unavailable"].includes(mode) && (selected===null || selected===otherBox);
      const showSoc=ownsBmw || (!otherOwnsBmw && fallbackSoc);
      const bmwLockBox=this._el("bmw-lock-box"), bmwLock=this._el("bmw-lock");
      bmwLockBox.hidden=!showSoc;
      const bmwLockEntity=s[c.bmw_lock_entity];
      const bmwState=lower(c.bmw_lock_entity);
      let bmwLabel="—",bmwStyle="unknown";
      if (showSoc && frontendOnline) {
        if (ownsBmw) {
          [bmwLabel,bmwStyle]=({
            charging_cable_locked:["🔒 Verriegelt","locked"],
            charging_cable_not_locked:["🔓 Entriegelt","unlocked"],
            charging_cable_locking_error_detected:["⚠ Verriegelungsfehler","error"],
            charging_plug_locked:["🔒 Verriegelt","locked"],
            charging_plug_unlocked:["🔓 Entriegelt","unlocked"]
          }[bmwState] ?? ["—","unknown"]);
        } else if (bmwPlug==="disconnected") bmwLabel="Nicht verbunden";
        else if (bmwHome==="not_home") bmwLabel="Nicht zu Hause";
        else if (bmwHome==="home" && bmwPlug==="connected") bmwLabel="Nicht zugeordnet";
      }
      bmwLock.textContent=bmwLabel;
      if (bmwLock.dataset) bmwLock.dataset.lock=bmwStyle;
      const bmwStamp=Date.parse(bmwLockEntity?.last_updated ?? bmwLockEntity?.last_changed ?? "");
      bmwLock.title=ownsBmw ? "Letzter BMW-Cloud-Status; keine Live-Bestätigung" +
        (Number.isFinite(bmwStamp) ? " · HA-Zeitstempel: "+new Date(bmwStamp).toLocaleString("de-DE") : "") :
        "BMW-Cloud: keine bestätigte Verriegelung an dieser Wallbox";
      this._el("soc-box").hidden = !showSoc;
      this._el("top").classList.toggle("no-soc", !showSoc);
      const carSoc = s[c.soc_entity];
      const rawSoc = number(carSoc?.state);
      const soc = carSoc?.attributes?.unit_of_measurement === "%" && rawSoc !== null && rawSoc <= 100 ? rawSoc : null;
      this._el("soc").textContent = soc === null ? "— %" : integer.format(soc) + " %";
      const targetEntity = s[c.target_soc_entity];
      const rawTarget = number(targetEntity?.state);
      const target = targetEntity?.attributes?.unit_of_measurement === "%" &&
        rawTarget !== null && rawTarget <= 100 ? rawTarget : null;
      this._el("target").textContent = target === null ? "/ — %" : "/ " + integer.format(target) + " %";
      this._el("target").title = "BMW-Ladeziel";
      this._el("soc-fill").style.width = (soc ?? 0) + "%";
      this._el("soc-box").title = soc === null ? "Kein gültiger BMW-Ladestand" :
        "Zuletzt von BMW CarData gemeldeter Ladestand" + (carSoc?.last_updated ? " · " +
          new Date(carSoc.last_updated).toLocaleString("de-DE") : "");

      for (const [field,id] of [["temp-out",c.outdoor_temperature_entity],["temp-hv",c.hv_temperature_entity],["temp-box",c.wallbox_temperature_entity]]) {
        const value = id ? temperature(s[id]) : null;
        const el = this._el(field);
        el.textContent = formatTemp(value);
        el.title = !id ? "Kein Sensor für die BMW-Hochvoltbatterietemperatur verfügbar" :
          value === null ? "Messwert nicht verfügbar" : "";
      }
      // Same source of truth for period totals and shares. No Recorder energy-statistics
      // queries; historical imported days and live register increments are already reconciled.
      const ledger=att?.energy_mode==="ledger_v2";
      let periodHasUnknown=false,periodUnknownOnly=false;
      for (const [id,bucket] of [["week",att?.week],["month",att?.month],["total",att?.lifetime]]) {
        const parts=ledger?partsOf(bucket):null;
        const total=parts?parts.reduce((a,b)=>a+b,0):id==="total"&&totalWh!==null?totalWh/1000:null;
        const metric=this._el(id);
        metric.textContent=total===null?"— kWh":integer.format(total)+" kWh";
        const el=this._el(`${id}-split`);
        const show=!!(parts&&total>0&&splitRound(parts,1,true).slice(0,3).some(x=>x>0));
        el.innerHTML=show?energyBar(parts,true):"";
        periodHasUnknown ||= !!(show&&parts[3]>1e-7);
        periodUnknownOnly ||= !!(parts&&total>0&&!show&&parts[3]>1e-7);
        const explanation=ledger?"Importierte historische Anteile sind Schätzwerte; neue Energie aus OCPP-Zählerdifferenzen.":"Ereignis-Bilanz nicht verfügbar.";
        metric.title=explanation;
        el.title=explanation;
      }
      const lifetime=ledger?partsOf(att.lifetime):null;
      const registerMismatch=lifetime&&totalWh!==null&&Math.abs(lifetime.reduce((a,b)=>a+b,0)-totalWh/1000)>0.03;
      this._el("period-coverage").textContent=!ledger?"Energieaufteilung nicht verfügbar":
        att.storage_ok===false?"Speicherfehler – Bilanz noch nicht dauerhaft gespeichert":
        att.bootstrap_pending?"Historischer Import wartet auf gültigen OCPP-Zähler":
        att.register_anomaly?"Zählerstand rückläufig – Zuordnung pausiert":
        registerMismatch?"Zähler/Bilanz weichen vorübergehend ab":
        [periodHasUnknown?"Grau: nicht zugeordnet":"",periodUnknownOnly?"Zuordnung fehlt":""].filter(Boolean).join(" · ");
    }
    _resetHistory() {
      this._historyGeneration=(this._historyGeneration??0)+1;
      this._history=null;
      this._historyBusy=false;
      this._historyLast=0;
      this._historyDirty=true;
      this._live={};
      this._timeCache=null;
    }
    _historyIds() {
      const c=this._config;
      return c?[c.status_entity,c.transaction_entity,c.pilot_entity]:[];
    }
    _collectLive() {
      if (document.hidden || this._hass?.connection?.connected===false) return;
      const now=Date.now();
      for (const id of this._historyIds()) {
        const e=this._hass?.states?.[id];
        const t=Date.parse(e?.last_changed);
        if (!Number.isFinite(t) || t>now || t<now-historyMs || typeof e?.state!=="string") continue;
        const rows=this._live[id]??=[];
        // Live-Updates schließen die Recorder-Verzögerung; nur tatsächliche
        // Zustandswechsel, keine Attribut-Updates oder doppelten Meldungen.
        if (rows.at(-1)?.t!==t || rows.at(-1)?.s!==e.state) {
          rows.push({t,s:e.state});
          this._live[id]=rows.filter(r=>r.t>=now-historyMs);
          this._timeCache=null;
          this._historyDirty=true;
        }
      }
    }
    _renderTimes(mode,att,sessionTotal,fallback) {
      const now=Date.now(), c=this._config, states=this._hass?.states??{};
      const elapsed=this._el("duration"), plug=this._el("connected"), dates=this._el("session-dates");
      const tz=this._hass?.config?.time_zone;
      const dateText=t=>new Intl.DateTimeFormat("de-DE",{day:"2-digit",month:"2-digit",year:"numeric",timeZone:tz}).format(new Date(t));
      const clockText=t=>new Intl.DateTimeFormat("de-DE",{hour:"2-digit",minute:"2-digit",timeZone:tz}).format(new Date(t));
      const timestamp=v=>typeof v==="number"&&Number.isFinite(v)&&v>0&&v*1000<=now?v*1000:null;
      const display=(start,end)=>{
        if(start!==null&&end!==null&&end<start)return false;
        if(start===null&&end===null)return false;
        if(start!==null&&end!==null){
          const a=dateText(start),b=dateText(end);
          dates.textContent=a===b?`${a} · ${clockText(start)}–${clockText(end)} Uhr`:
            `${a} ${clockText(start)} – ${b} ${clockText(end)}`;
        }else{
          const t=start??end;
          dates.textContent=`${start!==null?"Beginn":"Ende"}: ${dateText(t)} ${clockText(t)} Uhr`;
        }
        dates.title="Zeitzone von Home Assistant; Sessionzeitraum, nicht reine aktive Ladezeit.";
        return true;
      };
      const actual=states[c.transaction_entity]?.state;
      const validView=this._hass?.connection?.connected!==false&&!document.hidden&&mode!=="Preparing"&&knownStatus.has(mode)
        && (sessionTotal>0 || (active.has(mode)&&validTx(actual)))
        && (!att || att.storage_ok!==false);
      const matching=validView&&att?.storage_ok===true&&att.session_tx&&att.live_status===mode&&(
        validTx(actual)?String(att.session_tx)===String(actual):historicalIdle.has(mode))&&(!fallback||fallback.source==="ledger");

      const key=[Math.floor(now/10_000),mode,document.hidden,
        this._hass?.connection?.connected===false,
        ...this._historyIds().map(id=>states[id]?.state),sessionTotal,att?.storage_ok,att?.live_status,att?.session_tx,att?.session_start,att?.session_end,
        fallback?.source,fallback?.day,fallback?.start,fallback?.end,tz].join("|");
      if (this._timeCache?.key===key && this._timeCache.history===this._history) return;
      this._timeCache={key,history:this._history};
      elapsed.textContent="—";plug.textContent="—";dates.textContent="";dates.title="";
      if(validView){
        if(fallback?.source==="historical"){
          if(!display(timestamp(fallback.start),timestamp(fallback.end))&&/^\d{4}-\d{2}-\d{2}$/.test(fallback.day??"")){
            dates.textContent="Letzter Ladetag: "+fallback.day.split("-").reverse().join(".");
            dates.title="Historische Tagesbilanz; keine verifizierte Uhrzeit verfügbar.";
          }
        }else if(matching){
          display(timestamp(att.session_start),historicalIdle.has(mode)&&!validTx(actual)?timestamp(att.session_end):null);
        }
      }
      elapsed.title="Keine vollständige OCPP-Transaktionshistorie verfügbar";
      plug.title="Kein sicher beobachteter Anschluss im Easee-Pilot-Mode-Verlauf";
      if (!this._history || document.hidden || this._hass?.connection?.connected===false) return;
      const series=id=>timeline(this._history.rows[id]??[],this._live[id]??[],
        this._history.from,now);
      const pilot=series(c.pilot_entity);
      if (pilot.at(-1)?.s===states[c.pilot_entity]?.state) {
        const since=connectedSince(pilot);
        if (since!==null) {
          plug.textContent=duration((now-since)/60_000);
          plug.title="Angeschlossen seit "+new Date(since).toLocaleString("de-DE");
        } else if (states[c.pilot_entity]?.state==="a") plug.title="Kein Fahrzeug angeschlossen";
      }
      if (mode==="Preparing" || !knownStatus.has(mode)) return;
      const ids=series(c.transaction_entity), statuses=series(c.status_entity);
      const actualId=states[c.transaction_entity]?.state;
      // Eine verspätete Historienantwort darf einen neuen Live-Zustand nicht überschreiben.
      if (ids.at(-1)?.s!==actualId || statuses.at(-1)?.s!==mode) return;
      if (!validTx(actualId) && actualId!=="0") return;
      if (actualId==="0" && mode==="Charging") return; // ID noch nicht bestätigt
      const tx=transaction(ids);
      if (!tx) return;
      if(validView&&(!fallback||fallback.source==="ledger")&&(!att?.session_tx||String(att.session_tx)===tx.id)){
        const start=(matching?timestamp(att.session_start):null)??(tx.startObserved?tx.start:null);
        const end=historicalIdle.has(mode)&&actualId==="0"?
          ((matching?timestamp(att.session_end):null)??(tx.endObserved?tx.end:null)):null;
        display(start,end);
      }
      if(tx.start===null)return;
      // Eine beendete Transaktion darf bei nachfolgendem Fahrzeug-/Wallbox-
      // Pausenstatus sichtbar bleiben, aber nicht als neue Session erscheinen.
      if (actualId==="0" && active.has(mode) && tx.end!==null &&
          (statuses.some(r=>r.t>=tx.end && ["Preparing","Available"].includes(r.s)) ||
           (connectedSince(pilot)??-Infinity)>tx.end)) return;
      const time=chargingTime(statuses,tx.start,tx.end??now);
      if (time) {
        elapsed.textContent=duration(time.minutes);
        elapsed.title=(time.incomplete?"Mindestdauer: OCPP-Historie enthält Lücken; die tatsächliche Ladedauer kann länger sein. ":"")+
          "Aktive Ladezeit laut OCPP: "+Math.floor(time.minutes)+" min";
      }
    }
    async _refreshHistory() {
      if (!this.isConnected || document.hidden || !this._config || !this._hass?.callWS ||
          this._hass?.connection?.connected===false || this._historyBusy ||
          (this._history && !this._historyDirty && this._historyLast!==0) ||
          Date.now()-this._historyLast<refreshMs) return;
      const now=Date.now(), from=now-historyMs, generation=this._historyGeneration;
      this._historyBusy=true; this._historyLast=now;
      let timer;
      try {
        const ids=this._historyIds();
        const value=await Promise.race([
          this._hass.callWS({type:"history/history_during_period",
            start_time:new Date(from).toISOString(),end_time:new Date(now).toISOString(),
            entity_ids:ids,include_start_time_state:true,significant_changes_only:true,
            minimal_response:true,no_attributes:true}),
          new Promise((_,reject)=>{timer=setTimeout(()=>reject(new Error("timeout")),15_000);})
        ]);
        if (generation!==this._historyGeneration || !this.isConnected) return;
        if (!value || Array.isArray(value) || typeof value!=="object") throw Error("history");
        const rows=Object.fromEntries(ids.map(id=>[id,historyRows(value[id],from,now)]));
        this._history={from,rows};
        this._collectLive();
        this._historyDirty=false;
      } catch (_) {
        if (generation===this._historyGeneration) this._history=null;
      } finally {
        clearTimeout(timer);
        if (generation===this._historyGeneration) {
          this._historyBusy=false;
          this._render();
        }
      }
    }

  }
  customElements.define(TAG, EaseeCompact);
  window.customCards = window.customCards || [];
  window.customCards.push({type:TAG,name:"Easee BMW Kompakt",description:"Ladeleistung, Energiequellen, BMW-Akku, Kosten und Temperatur"});
})();
