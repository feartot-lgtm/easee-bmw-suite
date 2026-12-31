const assert=require("node:assert/strict");
const {spawnSync}=require("node:child_process");
const path=require("node:path");
let checks=0;
function eq(actual,expected){assert.deepEqual(actual,expected);checks++;}
class FakeNode {constructor(){this.textContent="";this.style={};this.hidden=false;this.classList={toggle(){}}}}
class FakeRoot {
  set innerHTML(markup){this.markup=markup;this.nodes=Object.fromEntries([...markup.matchAll(/\bid="([^"]+)"/g)].map(m=>[m[1],new FakeNode()]));}
  getElementById(id){assert(this.nodes[id],id);return this.nodes[id]}
}
class FakeElement {constructor(){this.isConnected=false;}attachShadow(){this.shadowRoot=new FakeRoot();}}
global.HTMLElement=FakeElement;
const registry=new Map();
global.customElements={get:n=>registry.get(n),define:(n,c)=>registry.set(n,c)};
global.document={hidden:false,addEventListener(){},removeEventListener(){}};
global.window={};
require("../custom_components/easee_bmw_suite/frontend/card.js");
const configs={};
// These IDs mirror both dashboard configurations; YAML validation is separate.
for (const box of ["oben","unten"]) {
 const s="sensor.example_"+box+"_", other=box==="oben"?"unten":"oben";
 configs[box]={type:"custom:easee-bmw-suite-card",box,name:"Wallbox "+box,status_entity:s+"status_connector",availability_entity:"switch.example_"+box+"_availability",charge_control_entity:"switch.example_"+box+"_charge_control",power_entities:[s+"power_active_import"],session_entity:s+"energy_session",energy_entity:s+"energy_active_import_register",transaction_entity:s+"transaction_id",pilot_entity:s+"pilot_mode",other_status_entity:"sensor.example_"+other+"_status_connector",controller_entity:"sensor.easee_bmw_ladesteuerung",soc_entity:"sensor.demo_vehicle_battery_hv_state_of_charge",target_soc_entity:"sensor.demo_vehicle_battery_ev_target_state_of_charge",outdoor_temperature_entity:"sensor.example_outdoor_temperature",wallbox_temperature_entity:s+"temperature",attribution_entity:"sensor.easee_bmw_energie_"+box};
}
const EPOCH=Date.parse("2026-12-29T12:00:00Z");
let now=EPOCH;
Date.now=()=>now;
const at=m=>EPOCH+m*60000;
const states={},log={};
function push(id,s,stamp,unit){
  states[id]={state:String(s),last_changed:new Date(stamp).toISOString(),attributes:{unit_of_measurement:unit}};
  (log[id]??=[]).push({s:String(s),lu:stamp/1000});
}
function change(b,field,s,m){push(configs[b][field],s,at(m));}
function state(id,s,unit){push(id,s,now,unit);}
function time(m){now=at(m);}
let calls=[],failHistory=false,delayed=null;
const hass={states,config:{time_zone:"Europe/Berlin"},connection:{connected:true},callWS:async req=>{
  calls.push(req);
  if(req.type==="history/history_during_period"){
    if(failHistory)throw Error("history down");
    const start=Date.parse(req.start_time),end=Date.parse(req.end_time);
    const result=Object.fromEntries(req.entity_ids.map(id=>{
      const all=(log[id]??[]).filter(r=>r.lu*1000<=end);
      const older=all.filter(r=>r.lu*1000<start).at(-1);
      return [id,[...(older?[{s:older.s,lu:start/1000}]:[]),...all.filter(r=>r.lu*1000>=start)]];
    }));
    if(delayed)await delayed;
    return result;
  }
  throw Error("Unexpected energy statistics query");
}};
const cards={};
function val(b,id){return cards[b]._el(id).textContent;}
function expect(b,d,p){eq(val(b,"duration"),d);eq(val(b,"connected"),p);}
function update(){Object.values(cards).forEach(c=>c.hass=hass);}
function render(){Object.values(cards).forEach(c=>c._render());}
async function create(b){const c=new (registry.get("easee-bmw-suite-card"))();cards[b]=c;c.setConfig(configs[b]);c.hass=hass;c.isConnected=true;await c._refreshHistory();return c;}
function fixtures(b){
  change(b,"status_entity","Available",-60);
  change(b,"transaction_entity","0",-60);
  change(b,"pilot_entity","a",-60);
  state(configs[b].availability_entity,"on");
  state(configs[b].charge_control_entity,"on");
  state(configs[b].power_entities[0],0,"kW");
  state(configs[b].session_entity,4.33,"kWh");
  state(configs[b].energy_entity,1010,"kWh");
  state(configs[b].wallbox_temperature_entity,24,"°C");
  states[configs[b].attribution_entity]={state:"1010",attributes:{energy_mode:"ledger_v2",
    week:{grid:39.86,pv:0,battery:0,unknown:0},month:{grid:47.66,pv:0,battery:0,unknown:0},
    lifetime:{grid:1010,pv:0,battery:0,unknown:0},historical_seed_id:"v4",storage_ok:true}};
}
(async()=>{
  fixtures("oben");fixtures("unten");
  state(configs.oben.soc_entity,97,"%");
  state(configs.oben.target_soc_entity,85,"%");
  state(configs.oben.outdoor_temperature_entity,7.2,"°C");
  // Plug at t=0, authorization takes 2 min, charge 20, pause 15, charge 15, pause.
  change("oben","pilot_entity","b",0);
  change("oben","status_entity","Preparing",0);
  change("oben","transaction_entity","12345",2);
  change("oben","status_entity","Charging",2);
  change("oben","pilot_entity","c",2);
  change("oben","status_entity","SuspendedEV",22);
  change("oben","pilot_entity","b",22);
  change("oben","status_entity","Charging",37);
  change("oben","pilot_entity","c",37);
  change("oben","status_entity","SuspendedEV",52);
  change("oben","pilot_entity","b",52);
  time(52);await create("oben");await create("unten");
  expect("oben","35 min","52 min");expect("unten","—","—");
  eq(val("oben","session-dates"),"Beginn: 29.12.2026, 13:02 Uhr");
  eq(val("oben","total"),"1.010 kWh");eq(val("oben","week"),"40 kWh");
  eq(val("oben","month"),"48 kWh");eq(val("oben","session"),"4,3 kWh");
  eq(val("oben","status"),"Pause durch Fahrzeug");eq(val("oben","soc"),"97 %");eq(val("oben","target"),"/ 85 %");
  eq(val("oben","power"),"0,0 kW");eq(val("oben","temp-out"),"7,2 °C");
  eq(val("oben","temp-box"),"24,0 °C");eq(val("oben","temp-hv"),"—");
  // Pauses do not count, even when displayed continuously for days.
  time(60);render();expect("oben","35 min","1 h 00 min");
  time(2*1440+3*60+17);render();expect("oben","35 min","2 T 03 h");
  // Closing and reopening with no in-memory state: history yields same result.
  cards.oben.disconnectedCallback();await create("oben");expect("oben","35 min","2 T 03 h");
  // Resume, pause by wallbox, resume. Live state stops the counter before Recorder refresh.
  let m=2*1440+3*60+17;
  change("oben","status_entity","Charging",m);change("oben","pilot_entity","c",m);update();
  time(m+7);render();expect("oben","42 min","2 T 03 h");
  change("oben","status_entity","SuspendedEVSE",m+7);update();
  time(m+17);render();expect("oben","42 min","2 T 03 h");
  change("oben","status_entity","Charging",m+17);update();
  time(m+20);render();expect("oben","45 min","2 T 03 h");
  // Manual stop, cable remains, active time retains last session.
  change("oben","transaction_entity","0",m+20);
  change("oben","status_entity","Unavailable",m+20);
  change("oben","pilot_entity","b",m+20);update();
  time(m+22);render();expect("oben","45 min","2 T 03 h");
  eq(val("oben","session-dates"),"Beginn: 29.12.2026, 13:02 Uhr · Ende: 31.12.2026, 16:37 Uhr");
  // New transaction while cable remains: time resets, cable duration persists.
  change("oben","transaction_entity","23456",m+22);
  change("oben","status_entity","Charging",m+22);update();
  time(m+25);render();expect("oben","3 min","2 T 03 h");
  // Switch upper to lower.
  change("oben","status_entity","Available",m+25);
  change("oben","transaction_entity","0",m+25);
  change("oben","pilot_entity","a",m+25);
  change("unten","pilot_entity","b",m+25);
  change("unten","status_entity","Preparing",m+25);update();
  expect("oben","3 min","—");expect("unten","—","0 min");
  // Local Charging before transaction ID; avoid using last session.
  time(m+26);change("unten","status_entity","Charging",m+26);update();expect("unten","—","1 min");
  change("unten","transaction_entity","34567",m+26);update();
  time(m+30);render();expect("unten","4 min","5 min");
  // Unavailable OCPP status creates a marked lower bound, never counts the gap.
  change("unten","status_entity","unavailable",m+30);update();eq(val("unten","duration"),"—");
  time(m+35);change("unten","status_entity","Charging",m+35);update();
  time(m+37);render();expect("unten","6 min","12 min");eq(cards.unten._el("duration").title.includes("Mindestdauer"),true);
  // Cloud-only failure: active time still runs, connection not guessed.
  change("unten","pilot_entity","h",m+37);update();expect("unten","6 min","—");
  time(m+39);change("unten","pilot_entity","b",m+39);update();expect("unten","8 min","—");
  // Unplug and replug: authoritative new plug, lower box resets independently.
  change("unten","status_entity","Available",m+39);
  change("unten","transaction_entity","0",m+39);
  change("unten","pilot_entity","a",m+39);update();
  time(m+40);change("unten","pilot_entity","b",m+40);change("unten","status_entity","Preparing",m+40);update();
  expect("unten","—","0 min");
  time(m+41);change("unten","transaction_entity","45678",m+41);change("unten","status_entity","Charging",m+41);update();
  time(m+46);render();expect("unten","5 min","6 min");
  // Delayed response from history started before pause is not allowed to restart clock.
  let release;delayed=new Promise(resolve=>release=resolve);
  // Ensure previous automatic requests settled before deferring the next response.
  await new Promise(resolve=>setImmediate(resolve));
  cards.unten._historyLast=0;
  const before=calls.length;
  let pending=cards.unten._refreshHistory();
  eq(calls.length,before+1);
  eq(cards.unten._historyBusy,true);
  change("unten","status_entity","SuspendedEV",m+46);update();
  time(m+49);render();expect("unten","5 min","9 min");
  release();delayed=null;await pending;
  expect("unten","5 min","9 min");
  // Loss of history: no false time based on Time.Session nor fabricated totals.
  await new Promise(resolve=>setImmediate(resolve));
  cards.unten._historyLast=0;failHistory=true;await cards.unten._refreshHistory();expect("unten","—","—");
  failHistory=false;cards.unten._historyLast=0;await cards.unten._refreshHistory();expect("unten","5 min","9 min");
  hass.connection.connected=false;update();expect("unten","—","—");
  hass.connection.connected=true;cards.unten._historyLast=0;await Promise.all([cards.unten._refreshHistory(),cards.oben._refreshHistory()]);expect("unten","5 min","9 min");
  // Target reached; StopTransaction may arrive while connector still SuspendedEV.
  change("unten","transaction_entity","0",m+49);update();expect("unten","5 min","9 min");
  // Returning same transaction ID after a spurious 0 does not restart the clock.
  time(m+50);change("unten","transaction_entity","45678",m+50);update();expect("unten","5 min","10 min");
  // Reverse transfer, independent histories.
  change("unten","status_entity","Available",m+50);change("unten","transaction_entity","0",m+50);
  change("unten","pilot_entity","a",m+50);change("oben","pilot_entity","b",m+50);
  change("oben","status_entity","Preparing",m+50);update();expect("unten","5 min","—");expect("oben","—","0 min");
  time(m+51);change("oben","transaction_entity","56789",m+51);change("oben","status_entity","Charging",m+51);update();
  time(m+53);render();expect("oben","2 min","3 min");
  // Card closed across pause and resume, reconstruct without client timers.
  cards.oben.disconnectedCallback();delete cards.oben;
  change("oben","status_entity","SuspendedEV",m+53);
  change("oben","status_entity","Charging",m+63);
  time(m+68);await create("oben");expect("oben","7 min","18 min");
  // Long running active duration itself also formats days/hours, not minutes.
  time(m+63+2*1440+180);render();
  expect("oben","2 T 03 h","2 T 03 h");
  // Incomplete recorder history: cannot guess the beginning of a transaction or cable connection.
  for(const field of ["transaction_entity","pilot_entity"]) {
    const id=configs.oben[field];
    log[id]=log[id].slice(-1);
  }
  cards.oben.disconnectedCallback();delete cards.oben;
  await create("oben");expect("oben","—","—");
  // Verify new configuration remains read-only and history query matches official API.
  eq(calls.every(r=>r.type==="history/history_during_period"),true);
  eq(calls.filter(r=>r.type==="history/history_during_period").every(r=>r.entity_ids.length===3&&r.minimal_response&&r.no_attributes),true);
  eq(cards.unten.shadowRoot.markup.includes("repeat(3,minmax(0,1fr))"),true);
  // Energy displays and cable lock with cloud availability represented independently.
  const a=states[configs.oben.attribution_entity]={state:"10",attributes:{energy_mode:"ledger_v2",historical_seed_id:"v4",live_at:now/1000,live_status:"Charging",live_kw:[3,2,2.4,0],house_grid_kw:3,grid_source:"shelly",session_tx:"56789",session:{grid:1,pv:2,battery:1.33,unknown:0,cost:0.993479},week:{grid:3,pv:2,battery:1,unknown:0},month:{grid:3,pv:2,battery:1,unknown:0},lifetime:{grid:3,pv:2,battery:1,unknown:0},cable_lock:"locked",cable_lock_entity:"binary_sensor.example_oben_cable_lock",storage_ok:true}};
  state("sensor.example_grid_power",3000,"W");update();eq(val("oben","cable-lock"),"🔒 Verriegelt");eq(val("oben","power"),"7,4 kW");eq(val("oben","house-grid"),"3,0 kW");
  eq(val("oben","session-cost"),"(0,99 €)");
  eq(cards.oben._el("session-split").innerHTML.includes("#469af0"),true);
  a.attributes.cable_lock="unlocked";update();eq(val("oben","cable-lock"),"🔓 Entriegelt");
  a.attributes.cable_lock=null;update();eq(val("oben","cable-lock"),"—");
  a.attributes.session={grid:0,pv:0,battery:0,unknown:0,cost:0};update();eq(val("oben","session-cost"),"(— €)");
  eq(cards.oben._el("session-split").innerHTML.includes("4,3"),true);
  eq(cards.oben._el("week-split").innerHTML.includes("Unbekannt"),false);
  // Same ledger supplies totals and fractions, no repeated Recorder energy reads.
  for(const b of ["oben","unten"]){
    eq(cards[b].shadowRoot.markup.includes('>BMW</div>'),true);
    eq(cards[b].shadowRoot.markup.includes('>Ladedauer</div>'),true);
    const attr=states[configs[b].attribution_entity]??={state:"0",attributes:{}};
    attr.attributes.energy_mode="ledger_v2";attr.attributes.historical_seed_id="v4";
    for(const id of ["week","month","lifetime"]) attr.attributes[id]={grid:0,pv:0,battery:0,unknown:0};
    update();
    for(const id of ["week","month","total"]) eq(cards[b]._el(id+"-split").innerHTML,"");
    eq(val(b,"week"),"0 kWh");eq(val(b,"month"),"0 kWh");eq(val(b,"total"),"0 kWh");
    eq(val(b,"period-coverage"),"Zähler/Bilanz weichen vorübergehend ab");
    attr.attributes.week={grid:0,pv:0,battery:0,unknown:39.86};
    attr.attributes.month={grid:0.01,pv:0,battery:0,unknown:0};
    attr.attributes.lifetime={grid:0,pv:0,battery:0,unknown:1010};
    update();
    eq(cards[b]._el("week-split").innerHTML,"");eq(cards[b]._el("total-split").innerHTML,"");
    eq(val(b,"period-coverage"),"Zuordnung fehlt");
    attr.attributes.week={grid:19.93,pv:11.958,battery:7.972,unknown:0};
    attr.attributes.month={grid:10,pv:5,battery:5,unknown:3};
    attr.attributes.lifetime={grid:500,pv:300,battery:210,unknown:0};
    update();
    const w=cards[b]._el("week-split").innerHTML, m=cards[b]._el("month-split").innerHTML;
    for(const v of ["50%","30%","20%"])eq(w.includes(v),true);
    eq(w.includes('title="Unbekannt"'),false);
    eq(m.includes('title="Unbekannt"'),true);
    eq(val(b,"week"),"40 kWh");eq(val(b,"month"),"23 kWh");eq(val(b,"total"),"1.010 kWh");
    eq(val(b,"period-coverage"),"Grau: nicht zugeordnet");
    attr.attributes.month={grid:47.66,pv:0,battery:0,unknown:0};
    update();eq(val(b,"period-coverage"),"");
    delete states[configs[b].attribution_entity];
    update();
    for(const id of ["week","month","total"])eq(cards[b]._el(id+"-split").innerHTML,"");
    eq(val(b,"week"),"— kWh");eq(val(b,"total"),"1.010 kWh");
  }
  eq(calls.every(r=>r.type==="history/history_during_period"),true);
  eq(val("oben","cable-lock"),"—");
  // BMW CarData: actual confirmed entity IDs; independent of Easee lock.
  const prefix="sensor.demo_vehicle_";
  const lock=prefix+"charging_port_plug_lock_state", plug=prefix+"charging_port_plug_state", tracker="device_tracker.demo_vehicle";
  const visible=(b)=>!cards[b]._el("bmw-lock-box").hidden;
  function expectBMW(o,u,ol="—",ul="—") {
    eq(visible("oben"),o);eq(visible("unten"),u);
    eq(val("oben","bmw-lock"),ol);eq(val("unten","bmw-lock"),ul);
  }
  state(tracker,"home");state(plug,"connected");state(lock,"charging_cable_locked");update();
  expectBMW(true,false,"🔒 Verriegelt");
  state(lock,"CHARGING_CABLE_NOT_LOCKED");update();expectBMW(true,false,"🔓 Entriegelt");
  state(lock,"charging_cable_locking_error_detected");update();expectBMW(true,false,"⚠ Verriegelungsfehler");
  for(const x of ["unknown","unavailable","invalid","unexpected"]) {state(lock,x);update();expectBMW(true,false);}
  delete states[lock];update();expectBMW(true,false);
  state(lock,"charging_cable_locked");state(plug,"disconnected");update();expectBMW(true,false,"Nicht verbunden");
  state(plug,"unavailable");update();expectBMW(true,false);
  state(plug,"connected");state(tracker,"not_home");update();expectBMW(true,false,"Nicht zu Hause");
  state(tracker,"unknown");update();expectBMW(true,false);
  state(tracker,"home");state(configs.unten.pilot_entity,"b");update();expectBMW(true,false,"Nicht zugeordnet");
  state(configs.unten.pilot_entity,"h");update();expectBMW(true,false,"Nicht zugeordnet");
  state(configs.unten.pilot_entity,"a");state(configs.unten.status_entity,"Charging");update();expectBMW(true,false,"Nicht zugeordnet");
  state(configs.unten.status_entity,"Available");update();expectBMW(true,false,"🔒 Verriegelt");
  // Wallbox can be disabled or charging paused while its plug remains connected.
  state(configs.oben.status_entity,"Unavailable");update();expectBMW(true,false,"🔒 Verriegelt");
  hass.connection.connected=false;update();expectBMW(true,false);
  hass.connection.connected=true;update();expectBMW(true,false,"🔒 Verriegelt");
  // Move BMW to lower box: no duplicate display, opposite pilot and status checked.
  state(configs.oben.pilot_entity,"a");state(configs.unten.pilot_entity,"b");state(configs.unten.status_entity,"SuspendedEV");update();
  expectBMW(false,true,"—","🔒 Verriegelt");
  const controller={selected_box:"oben",mode:"active",ready:true,phase:"j"};
  state(configs.oben.controller_entity,"j");states[configs.oben.controller_entity].attributes={...controller};update();expectBMW(false,true,"—","Nicht zugeordnet");
  controller.selected_box="unten";state(configs.oben.controller_entity,"j");states[configs.oben.controller_entity].attributes={...controller};update();expectBMW(false,true,"—","🔒 Verriegelt");
  // Idle on both boxes: exactly the card with SOC shows BMW disconnected.
  state(configs.unten.status_entity,"Available");state(configs.unten.pilot_entity,"a");state(plug,"disconnected");
  delete states[configs.oben.controller_entity];update();expectBMW(true,false,"Nicht verbunden");
  eq(cards.oben._el("soc-box").hidden,false);eq(cards.unten._el("soc-box").hidden,true);
  // Lower box attached but disabled: SOC and BMW lock move together, no duplicate fallback above.
  state(configs.unten.status_entity,"Unavailable");state(configs.unten.pilot_entity,"b");state(plug,"connected");update();
  expectBMW(false,true,"—","🔒 Verriegelt");eq(cards.oben._el("soc-box").hidden,true);eq(cards.unten._el("soc-box").hidden,false);
  // Incoming BMW cloud lock value can be old; it remains a labelled last report.
  eq(cards.unten._el("bmw-lock").title.includes("keine Live-Bestätigung"),true);
  eq(cards.unten._el("bmw-lock").title.includes("HA-Zeitstempel"),true);
  // Original lock remains separately displayed (even when BMW cannot be assigned).
  states[configs.oben.attribution_entity]={state:"10",attributes:{cable_lock:"unlocked"}};
  update();eq(val("oben","cable-lock"),"🔓 Entriegelt");
  // Power measurements age out; signed GoodWe fallback works without an active ledger.
  state(configs.oben.status_entity,"Charging");
  state(configs.oben.power_entities[0],7.4,"kW");
  state("sensor.example_grid_power",3100,"W");
  state("sensor.example_grid_fallback",-2900,"W");
  delete states[configs.oben.attribution_entity];
  update();eq(val("oben","power"),"7,4 kW");eq(val("oben","house-grid"),"3,1 kW");
  now+=80_000;render();eq(val("oben","power"),"— kW");
  now+=15_000;state("sensor.example_grid_fallback",-2900,"W");render();
  eq(val("oben","house-grid"),"2,9 kW");
  now+=95_000;render();eq(val("oben","house-grid"),"— kW");
  // Idle cards update locally and do not request new recorder energy or duration data.
  state(configs.oben.status_entity,"Available");state(configs.unten.status_entity,"Available");
  state(configs.oben.pilot_entity,"a");state(configs.unten.pilot_entity,"a");update();
  await new Promise(resolve=>setImmediate(resolve));
  now+=61_000;await Promise.all(Object.values(cards).map(c=>c._refreshHistory()));
  const idleCalls=calls.length;
  for(let i=0;i<10;i++){now+=61_000;state("sensor.example_grid_power",100+i,"W");update();await Promise.all(Object.values(cards).map(c=>c._refreshHistory()));}
  eq(calls.length,idleCalls);
  // Synthetic imported historical session: never double book or override a real new session.
  configs.oben.historical_last_session={box:"oben",seed:"synthetic-seed-v1",tx:"123456",register:120,bridge:20,kwh:2.5,price:.35};
  cards.oben.setConfig(configs.oben);
  const h=states[configs.oben.attribution_entity]={state:"120.00",attributes:{
    energy_mode:"ledger_v2",historical_seed_id:"synthetic-seed-v1",
    historical_estimated_kwh:120.00,bridge_kwh:20.00,register_kwh:120.00,
    bootstrap_pending:false,register_anomaly:false,storage_ok:true,live_status:"Available",
    session_tx:null,session:{grid:0,pv:0,battery:0,unknown:0,cost:0},
    week:{grid:16.01,pv:0,battery:0,unknown:0},month:{grid:60.00,pv:0,battery:0,unknown:0},
    lifetime:{grid:70.00,pv:30.00,battery:20.00,unknown:0}}};
  state(configs.oben.status_entity,"Available");
  state(configs.oben.transaction_entity,"unknown");
  state(configs.oben.energy_entity,120.00,"kWh");
  state(configs.oben.session_entity,2.50,"kWh");
  const original=JSON.stringify(h.attributes);
  update();
  eq(val("oben","session"),"2,5 kWh");eq(val("oben","session-cost"),"(0,88 €)");
  eq(val("oben","session-coverage"),"");eq(val("oben","period-coverage"),"");
  eq(cards.oben._el("session-split").innerHTML.includes("width:100%;background:#469af0"),true);
  eq(cards.oben._el("session-split").innerHTML.includes('title="Unbekannt"'),false);
  eq(cards.oben._el("session").title.includes("historisch geschätzt"),true);
  eq(JSON.stringify(h.attributes),original);eq(val("oben","week"),"16 kWh");
  eq(val("oben","month"),"60 kWh");eq(val("oben","total"),"120 kWh");
  // No fallback on another box, even if its raw inputs reproduce the same numbers.
  states[configs.unten.attribution_entity]={state:h.state,attributes:structuredClone(h.attributes)};
  state(configs.unten.status_entity,"Available");state(configs.unten.energy_entity,120.00,"kWh");
  state(configs.unten.session_entity,2.50,"kWh");state(configs.unten.transaction_entity,"0");update();
  eq(val("unten","session-cost"),"(— €)");eq(val("unten","session-coverage"),"");
  // Repeated snapshots / restart of the card keep the same estimate, not the underlying ledger.
  cards.oben.disconnectedCallback();await create("oben");
  eq(val("oben","session-cost"),"(0,88 €)");eq(JSON.stringify(h.attributes),original);
  // Various races and mismatches: hidden fallback, real warnings remain visible.
  for(const [key,bad] of [["register_kwh",120.01],["historical_estimated_kwh",119.99],
     ["bridge_kwh",19.99],["historical_seed_id","other-seed"],["session_tx","987654"],
     ["storage_ok",false],["register_anomaly",true],["bootstrap_pending",true]]) {
    const old=h.attributes[key];h.attributes[key]=bad;update();
    eq(val("oben","session-cost"),"(— €)");
    eq(cards.oben._el("session").title,"");
    if(key==="storage_ok"||key==="register_anomaly")eq(val("oben","session-coverage").length>0,true);
    h.attributes[key]=old;update();eq(val("oben","session-cost"),"(0,88 €)");
  }
  for(const [field,bad,good,unit] of [["energy_entity",120.02,120.00,"kWh"],
    ["session_entity",2.51,2.50,"kWh"],["transaction_entity","987654","0",undefined],
    ["status_entity","Charging","Available",undefined],["status_entity","Preparing","Available",undefined],
    ["status_entity","SuspendedEV","Available",undefined]]) {
    state(configs.oben[field],bad,unit);update();
    eq(val("oben","session-cost"),"(— €)");
    state(configs.oben[field],good,unit);update();eq(val("oben","session-cost"),"(0,88 €)");
  }
  hass.connection.connected=false;update();eq(val("oben","session-cost"),"(— €)");
  hass.connection.connected=true;update();eq(val("oben","session-cost"),"(0,88 €)");
  // First actual session with the same energy must never reuse the historical split.
  state(configs.oben.transaction_entity,"987654");
  h.attributes.session_tx="987654";h.attributes.session={grid:0,pv:2.50,battery:0,unknown:0,cost:.175};
  state(configs.oben.energy_entity,122.50,"kWh");h.attributes.register_kwh=122.50;
  h.attributes.lifetime.grid=70.00;h.attributes.lifetime.pv=32.50;
  update();eq(val("oben","session-cost"),"(0,18 €)");eq(cards.oben._el("session").title,"");
  eq(cards.oben._el("session-split").innerHTML.includes("width:100%;background:#56bd77"),true);
  state(configs.oben.transaction_entity,"0");update();eq(val("oben","session-cost"),"(0,18 €)");
  h.attributes.storage_ok=false;update();eq(val("oben","session-coverage").includes("Speicherfehler"),true);
  // Easee fallback: matching imported last day, read-only even across card restart.
  const lower=states[configs.unten.attribution_entity]={state:"40",attributes:{
    energy_mode:"ledger_v2",live_status:"Unavailable",storage_ok:true,
    register_anomaly:false,bootstrap_pending:false,register_kwh:40,
    last_session_fallback:{source:"historical",day:"2026-12-27",kwh:3.25,parts:{grid:3.25,pv:0,battery:0,unknown:0,cost:1.30}}}};
  state(configs.unten.status_entity,"Unavailable");
  state(configs.unten.transaction_entity,"unknown");
  state(configs.unten.energy_entity,40,"kWh");
  state(configs.unten.session_entity,"unknown","kWh");update();
  eq(val("unten","session"),"3,3 kWh");eq(val("unten","session-cost"),"(1,30 €)");
  eq(cards.unten._el("session").title.includes("geschätzt"),true);
  eq(val("unten","session-dates"),"Letzter Ladetag: 27.12.2026");
  lower.attributes.last_session_fallback.start=Date.parse("2026-12-26T22:00:00+01:00")/1000;
  lower.attributes.last_session_fallback.end=Date.parse("2026-12-27T07:15:00+01:00")/1000;
  update();eq(val("unten","session-dates"),"Beginn: 26.12.2026, 22:00 Uhr · Ende: 27.12.2026, 07:15 Uhr");
  const old=JSON.stringify(lower.attributes);
  cards.unten.disconnectedCallback();await create("unten");
  eq(JSON.stringify(lower.attributes),old);eq(val("unten","session"),"3,3 kWh");
  eq(val("unten","session-dates"),"Beginn: 26.12.2026, 22:00 Uhr · Ende: 27.12.2026, 07:15 Uhr");
  // No stale fallback after register advances, during new transaction, or in cloud/HA outage.
  state(configs.unten.energy_entity,40.01,"kWh");update();eq(val("unten","session"),"— kWh");eq(val("unten","session-dates"),"");
  state(configs.unten.energy_entity,40,"kWh");
  state(configs.unten.transaction_entity,"20");update();eq(val("unten","session"),"— kWh");
  state(configs.unten.transaction_entity,"0");
  state(configs.unten.status_entity,"Preparing");update();eq(val("unten","session"),"— kWh");
  state(configs.unten.status_entity,"Charging");update();eq(val("unten","session"),"— kWh");
  state(configs.unten.status_entity,"Unavailable");update();eq(val("unten","session"),"3,3 kWh");
  hass.connection.connected=false;update();eq(val("unten","session"),"— kWh");
  hass.connection.connected=true;
  // Valid OCPP always wins over a cloud value; unknown origin can't imply free charging.
  state(configs.unten.session_entity,2.1,"kWh");update();eq(val("unten","session"),"2,1 kWh");
  eq(val("unten","session-cost"),"(— €)");
  state(configs.unten.session_entity,"unknown","kWh");
  lower.attributes.last_session_fallback={source:"easee",kwh:3.25,parts:null};update();
  eq(val("unten","session"),"3,3 kWh");eq(val("unten","session-cost"),"(— €)");
  lower.attributes.last_session_fallback={source:"ledger",kwh:2.1,parts:{grid:2.1,pv:0,battery:0,unknown:0,cost:.84}};update();
  eq(val("unten","session"),"≥ 2,1 kWh");eq(val("unten","session-cost"),"(≥ 0,84 €)");
  lower.attributes.storage_ok=false;update();eq(val("unten","session"),"— kWh");
  // Stored timestamps work even if recorder is unavailable or has purged a session.
  lower.attributes.storage_ok=true;lower.attributes.session_tx="90909";lower.attributes.session_start=at(-30)/1000;lower.attributes.session_end=at(-10)/1000;
  lower.attributes.last_session_fallback=null;state(configs.unten.session_entity,2.1,"kWh");
  cards.unten._history=null;update();
  eq(val("unten","session-dates"),"Beginn: 29.12.2026, 12:30 Uhr · Ende: 29.12.2026, 12:50 Uhr");
  state(configs.unten.transaction_entity,"90910");update();eq(val("unten","session-dates"),"");
  console.log(checks+" assertions passed (mocked HA histories, pause/resume, 2 days, race, reconnect, energy and lock)");
})().catch(err=>{console.error(err);process.exit(1)});
