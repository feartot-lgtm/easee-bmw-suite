"""One-time, validated V2 ledger copy. Never overwrite an existing V5 ledger."""
from datetime import datetime,timezone
from .energy_engine import Engine
from .settings import BOXES

async def import_ledger(old_store,new_store,tz):
    current=await new_store.async_load()
    if current is None:
        data=await old_store.async_load()
        if not isinstance(data,dict) or "seed" not in data or set(data.get("boxes",{}))!=set(BOXES):
            raise ValueError("Bestehende V2-Energiebilanz fehlt; Wiederherstellung erforderlich")
        Engine(tz,data,None,datetime.now(timezone.utc).timestamp())
        await new_store.async_save(data)
        return True
    if not isinstance(current,dict) or "seed" not in current:
        raise ValueError("V5-Energiebilanz ungültig; Wiederherstellung erforderlich")
    Engine(tz,current,None,datetime.now(timezone.utc).timestamp())
    return False
