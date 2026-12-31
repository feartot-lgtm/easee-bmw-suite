from homeassistant.components.sensor import SensorEntity
from homeassistant.core import callback
from .settings import DOMAIN
from .energy import EnergyEntity

async def async_setup_entry(hass,entry,async_add_entities):
    bundle=hass.data[DOMAIN]["bundle"]
    entities=[ControlEntity(bundle)]
    if bundle["energy"]:entities.extend(EnergyEntity(bundle["energy"],i) for i in range(2))
    async_add_entities(entities)

class ControlEntity(SensorEntity):
    _attr_name="Easee BMW Ladesteuerung"
    _attr_unique_id=DOMAIN+"_control"
    _attr_should_poll=False
    _unrecorded_attributes=frozenset({"event_count","timer_count","write_count","command_count","status_query_count","status_query_error_count","timer_armed","last_plan","consumed_start_oben","consumed_start_unten","consumed_stop_oben","consumed_stop_unten","auth_cutoff"})
    _attr_icon="mdi:ev-station"
    entity_id="sensor.easee_bmw_ladesteuerung"
    def __init__(self,bundle):
        self.bundle=bundle;self.control=bundle["control"];self._last=None
        self.refresh_fields()
    def refresh_fields(self):
        a=self.control.view()
        a["energy_enabled"]=self.bundle["options"]["energy_enabled"]
        a["energy_error"]=self.bundle["energy_error"]
        a["energy_running"]=self.bundle["energy"] is not None
        self._attr_native_value=("gesperrt" if a["fault"] or a["setup_error"] or a["inhibited"] or not a["ready"]
                                 else "shadow" if a["mode"]=="shadow" else a["phase"])
        self._attr_extra_state_attributes=a
        return (self._attr_native_value,a)
    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.control.entities.append(self)
        self.async_on_remove(lambda:self.control.entities.remove(self) if self in self.control.entities else None)
        self._last=self.refresh_fields()
    @callback
    def refresh(self):
        value=self.refresh_fields()
        if value!=self._last:
            self._last=value;self.async_write_ha_state()
