#!/usr/bin/env python3
"""Local setup helper; does not modify HA storage, automations, or existing dashboards."""
import argparse
import json
import re
from pathlib import Path
from datetime import datetime
import shutil
import runpy

HERE = Path(__file__).resolve().parent
ENTITY = re.compile(r"[a-z_]+\.[a-z0-9_]+")
LOCAL = "easee_bmw_suite_local.json"
DIR = "easee_bmw_suite_dashboards"
SNIPPET = """lovelace:
  dashboards:
    wallboxen-suite:
      mode: yaml
      title: Wallboxen V5
      icon: mdi:ev-station
      show_in_sidebar: true
      filename: easee_bmw_suite_dashboards/desktop.yaml
    wallboxen-suite-mobil:
      mode: yaml
      title: Wallboxen Mobil V5
      icon: mdi:cellphone
      show_in_sidebar: true
      filename: easee_bmw_suite_dashboards/mobile.yaml
"""

def load(path):
    d=json.loads(path.read_text(encoding="utf-8"))
    m=d["entity_map"]
    for a,b in m.items():
        if not (isinstance(a,str) and isinstance(b,str) and ENTITY.fullmatch(a) and ENTITY.fullmatch(b) and a.split(".")[0]==b.split(".")[0]):
            raise ValueError("Invalid entity_id mapping")
    return d

def render(source, local):
    mapping=local["entity_map"]
    # Replace whole entity IDs only; no recursive substitution.
    pattern=re.compile(r"\b(?:sensor|binary_sensor|switch|device_tracker|automation|input_text)\.[a-z0-9_]+\b")
    result=pattern.sub(lambda m:mapping.get(m.group(),m.group()),source)
    lines=result.splitlines()
    out=[]
    for line in lines:
        out.append(line)
        match=re.fullmatch(r"(\s*)box: (oben|unten)",line)
        # Card box key is followed by other_status_entity; service action box
        # key is more indented and does not have status/attribution siblings.
        if match and len(out)>=2 and out[-2].strip().startswith("attribution_entity:"):
            indent,b=match.groups()
            other="unten" if b=="oben" else "oben"
            for field,entity in {
                "grid_entity":"sensor.example_grid_power",
                "grid_fallback_entity":"sensor.example_grid_fallback",
                "other_pilot_entity":f"sensor.example_{other}_pilot_mode",
                "bmw_tracker_entity":"device_tracker.demo_vehicle",
                "bmw_lock_entity":"sensor.demo_vehicle_charging_port_plug_lock_state",
                "bmw_plug_entity":"sensor.demo_vehicle_charging_port_plug_state",
            }.items():
                out.append(indent+field+": "+mapping.get(entity,entity))
            hist=local.get("historical_last_session",{}).get(b)
            if hist:out.append(indent+"historical_last_session: "+json.dumps(hist,ensure_ascii=True))
    return "\n".join(out)+"\n"

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config",default="/config",type=Path)
    parser.add_argument("--bmw-prefix",help="Local entity object-ID prefix, without sensor.")
    parser.add_argument("--grid-entity",default="sensor.example_grid_power")
    parser.add_argument("--outdoor-entity",default="sensor.example_outdoor_temperature")
    parser.add_argument("--prefix",action="append",default=[],metavar="EXAMPLE=LOCAL",help="Replace an example object-ID prefix across domains")
    parser.add_argument("--entity",action="append",default=[],metavar="EXAMPLE_ID=LOCAL_ID",help="Explicit local ID mapping")
    parser.add_argument("--install-dashboards",action="store_true",help="Append dashboard configuration only if no lovelace configuration exists")
    parser.add_argument("--refresh-dashboards",action="store_true",help="Replace only the generated V5 YAML files after HACS update")
    args=parser.parse_args()
    base=args.config.resolve();config=base/"configuration.yaml"
    if not config.is_file():parser.error("configuration.yaml not found in "+str(base))
    localpath=base/LOCAL
    if not localpath.exists():
        if not args.bmw_prefix or not re.fullmatch(r"[a-z0-9_]+",args.bmw_prefix):parser.error("First setup requires --bmw-prefix (local entity ID prefix)")
        m={"sensor.example_grid_power":args.grid_entity,"sensor.example_outdoor_temperature":args.outdoor_entity}
        for domain,suffix in (("binary_sensor","_charging_cable"),("device_tracker",""),("sensor","_battery_hv_state_of_charge"),("sensor","_battery_ev_target_state_of_charge"),("sensor","_charging_port_plug_lock_state"),("sensor","_charging_port_plug_state")):
            m[f"{domain}.demo_vehicle{suffix}"]=f"{domain}.{args.bmw_prefix}{suffix}"
        # Enumerate template and policy IDs; mappings are explicit and local only.
        st=runpy.run_path(str(HERE/"settings.py"))
        ids={v for vals in st["POLICY_DEFAULTS"]["wallboxes"].values() for v in vals.values()}
        ids.update(v for vals in st["ENERGY_ENTITIES"].values() for v in vals.values())
        for template in (HERE/"dashboards").glob("*.yaml"):
            ids.update(re.findall(r"\b(?:sensor|binary_sensor|switch|device_tracker|automation|input_text)\.[a-z0-9_]+\b",template.read_text()))
        for pair in args.prefix:
            old,sep,new=pair.partition("=")
            if not sep or not re.fullmatch(r"[a-z0-9_]+",old) or not re.fullmatch(r"[a-z0-9_]+",new):
                parser.error("Invalid --prefix mapping")
            for entity in ids:
                domain,obj=entity.split(".",1)
                if obj.startswith(old):
                    m[entity]=domain+"."+new+obj[len(old):]
        for pair in args.entity:
            old,sep,new=pair.partition("=")
            if not sep:parser.error("Invalid --entity mapping")
            m[old]=new
        if not all(ENTITY.fullmatch(k) and ENTITY.fullmatch(v) and k.split(".")[0]==v.split(".")[0] for k,v in m.items()):parser.error("Invalid entity ID")
        localpath.write_text(json.dumps({"entity_map":m},indent=2)+"\n",encoding="utf-8")
        localpath.chmod(0o600)
        print("Created local mapping: "+str(localpath))
    local=load(localpath)
    out=base/DIR;out.mkdir(exist_ok=True)
    for name,target in (("Wallboxen_Desktop_V5.yaml","desktop.yaml"),("Wallboxen_Mobil_V5.yaml","mobile.yaml")):
        dest=out/target
        if not dest.exists() or args.refresh_dashboards:
            if dest.exists():
                shutil.copy2(dest,dest.with_suffix(".yaml.bak"))
            dest.write_text(render((HERE/"dashboards"/name).read_text(encoding="utf-8"),local),encoding="utf-8")
    print("Both dashboard YAML files ready: "+str(out))
    if args.install_dashboards:
        s=config.read_text(encoding="utf-8")
        if SNIPPET.strip() in s:
            print("Dashboard configuration already present.")
        elif re.search(r"(?m)^[^#\s].*lovelace\s*:",s) or re.search(r"(?m)^\s*lovelace\s*:",s) or "!include" in s and ("\npackages:" in s or "\n  packages:" in s):
            print("Existing Lovelace/packages configuration: not modified. Merge this dashboard mapping manually:")
            print(SNIPPET)
        else:
            backup=config.with_name(config.name+".before-suite-"+datetime.now().strftime("%Y%m%d-%H%M%S"))
            shutil.copy2(config,backup)
            config.write_text(s.rstrip()+"\n\n"+SNIPPET,encoding="utf-8")
            print("Appended dashboard definitions; backup: "+str(backup))
    else:print("Dashboard definitions (merge with any existing lovelace block):\n"+SNIPPET)
    print("Validate HA configuration before restart. Add Lovelace module resource: /easee_bmw_suite/v5/card.js")
    print("No automations, HA storage, or hardware state were changed.")

if __name__=="__main__":main()
