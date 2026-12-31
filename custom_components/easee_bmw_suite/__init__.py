"""One package, two independently operating modules. No proprietary cloud calls."""
import logging
from pathlib import Path
import voluptuous as vol
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import Platform
from homeassistant.exceptions import HomeAssistantError
from .settings import DOMAIN, DEFAULT_OPTIONS, LEGACY_DOMAIN, LEGACY_STORE, BOXES, LOCAL_CONFIG
from homeassistant.helpers.storage import Store

_LOGGER=logging.getLogger(__name__)
PLATFORMS=[Platform.SENSOR]

async def async_setup(hass,config):
    slot=hass.data.setdefault(DOMAIN,{})
    # Versioned unique route, no external JS file to maintain.
    await hass.http.async_register_static_paths([StaticPathConfig(
        "/easee_bmw_suite/v5/card.js",str(Path(__file__).parent/"frontend"/"card.js"),False)])
    async def manual(call):
        bundle=slot.get("bundle")
        user=await hass.auth.async_get_user(call.context.user_id) if call.context.user_id else None
        if not user or not user.is_active or not user.is_admin:
            raise HomeAssistantError("Nur angemeldete HA-Administratoren dürfen diese Ladesteuerung bedienen.")
        if not bundle:raise HomeAssistantError("Easee BMW Suite nicht geladen")
        try:bundle["control"].request(call.data["box"],"start" if call.service=="manual_start" else "stop",user.id)
        except (RuntimeError,ValueError) as exc:raise HomeAssistantError(str(exc)) from exc
    schema=vol.Schema({vol.Required("box"):vol.In(BOXES)})
    for service in ("manual_start","manual_stop"):
        hass.services.async_register(DOMAIN,service,manual,schema=schema)
    async def repair(call):
        user=await hass.auth.async_get_user(call.context.user_id) if call.context.user_id else None
        if not user or not user.is_active or not user.is_admin:
            raise HomeAssistantError("Nur HA-Administratoren dürfen die Bilanz korrigieren.")
        bundle=slot.get("bundle")
        energy=bundle.get("energy") if bundle else None
        if not energy:raise HomeAssistantError("Energiebilanz nicht geladen")
        try:
            if call.service=='set_historical_session_dates':await energy.set_historical_session_dates(**call.data)
            else:await energy.reconcile_last_session_grid(**call.data)
        except (RuntimeError,ValueError) as exc:raise HomeAssistantError(str(exc)) from exc
    # Deliberately explicit, narrow repair; no automatic historical reallocation.
    hass.services.async_register(DOMAIN,"reconcile_last_session_grid",repair,schema=vol.Schema({
        vol.Required("box"):vol.In(BOXES),
        vol.Required("transaction"):str,
        vol.Required("register_kwh"):vol.Coerce(float),
        vol.Required("session_kwh"):vol.Coerce(float),
        vol.Required("day"):str,
        vol.Required("price"):vol.Coerce(float),
    }))
    hass.services.async_register(DOMAIN,"set_historical_session_dates",repair,schema=vol.Schema({
        vol.Required("box"):vol.In(BOXES),
        vol.Required("register_kwh"):vol.Coerce(float),
        vol.Required("session_kwh"):vol.Coerce(float),
        vol.Required("start"):str,
        vol.Required("end"):str,
    }))
    return True

async def async_setup_entry(hass,entry):
    from .control_adapter import ControlAdapter
    from .policy import Policy
    from .energy import Coordinator
    opts={**DEFAULT_OPTIONS,**entry.data,**entry.options}
    from .local_config import load_local
    try:
        local=await hass.async_add_executor_job(load_local,hass.config.path(LOCAL_CONFIG))
    except (OSError,ValueError,TypeError) as exc:
        raise HomeAssistantError("Lokale Konfiguration fehlt/ist ungültig: "+str(exc)) from exc
    opts["entity_map"]=local["entity_map"]
    slot=hass.data.setdefault(DOMAIN,{})
    if slot.get("bundle"):raise HomeAssistantError("Nur eine Easee BMW Suite zulässig")
    policy=await hass.async_add_executor_job(Policy,opts)
    control=ControlAdapter(hass,opts,policy)
    bundle={"control":control,"energy":None,"energy_error":None,"options":opts}
    slot["bundle"]=bundle
    try:
        # Energy may be unavailable without breaking control. Never run two writers.
        if opts["energy_enabled"]:
            legacy=hass.config_entries.async_entries(LEGACY_DOMAIN)
            if any(e.disabled_by is None or str(e.state) in ("loaded","ConfigEntryState.LOADED") for e in legacy):
                bundle["energy_error"]="Alte Energieintegration zuerst deaktivieren"
            else:
                energy=Coordinator(hass,opts)
                try:
                    # Migration explicitly requires the existing ledger, no automatic reseed.
                    from .migration import import_ledger
                    await import_ledger(Store(hass,1,LEGACY_STORE),energy.store,hass.config.time_zone)
                    await energy.start()
                    bundle["energy"]=energy
                except Exception as exc:
                    bundle["energy_error"]=str(exc)
                    await energy.stop()
                    _LOGGER.exception("Energy module disabled; control remains independent")
        await control.start()
        await hass.config_entries.async_forward_entry_setups(entry,PLATFORMS)
    except Exception:
        await control.stop()
        if bundle["energy"]:await bundle["energy"].stop()
        slot.pop("bundle",None)
        raise
    entry.async_on_unload(entry.add_update_listener(_reload))
    return True

async def _reload(hass,entry):
    await hass.config_entries.async_reload(entry.entry_id)

async def async_unload_entry(hass,entry):
    slot=hass.data.get(DOMAIN,{})
    bundle=slot.get("bundle")
    # Block new dispatches even while entity-platform unloading awaits I/O.
    if bundle:bundle["control"].suspending=True
    if not await hass.config_entries.async_unload_platforms(entry,PLATFORMS):
        if bundle:
            bundle["control"].suspending=False
            from .policy import Event
            bundle["control"].core.enqueue(Event("reset"))
        return False
    bundle=slot.pop("bundle",None)
    if bundle:
        await bundle["control"].stop()
        if bundle["energy"]:await bundle["energy"].stop()
    # Do not delete the ledger on unload or removal: it belongs to the installation.
    return True
