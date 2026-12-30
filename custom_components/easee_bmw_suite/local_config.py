"""Local-only configuration shared by the integration and setup script."""
import json
import re
from pathlib import Path
from .settings import LOCAL_CONFIG, POLICY_DEFAULTS, ENERGY_ENTITIES, GRID, GRID_FALLBACK, PV, BATTERY

ENTITY = re.compile(r"[a-z_]+\.[a-z0-9_]+")

def load_local(path):
    data=json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data,dict) or not isinstance(data.get("entity_map"),dict):
        raise ValueError("Invalid local entity mapping")
    mapping=data["entity_map"]
    for a,b in mapping.items():
        if not isinstance(a,str) or not isinstance(b,str) or not ENTITY.fullmatch(a) or not ENTITY.fullmatch(b) or a.split(".")[0]!=b.split(".")[0]:
            raise ValueError("Invalid entity ID or domain mismatch")
    required=[POLICY_DEFAULTS["bmw_cable"],POLICY_DEFAULTS["bmw_tracker"]]+[v for box in POLICY_DEFAULTS["wallboxes"].values() for v in box.values()]
    if any(mapping.get(e,e).split(".")[1].startswith(("demo_vehicle","example_")) for e in required):
        raise ValueError("Configure all physical control entities in "+LOCAL_CONFIG)
    physical=[mapping.get(e,e) for e in required]
    if len(set(physical))!=len(physical):
        raise ValueError("Duplicate physical control entities")
    return data
