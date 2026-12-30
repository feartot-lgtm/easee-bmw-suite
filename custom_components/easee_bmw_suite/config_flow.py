"""Central options. Changing options reloads both modules; perform only while idle."""
import re
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from .settings import DOMAIN, DEFAULT_OPTIONS, LOCAL_CONFIG, remap

def schema(opts):
    return vol.Schema({
        vol.Required("mode",default=opts["mode"]):vol.In(["shadow","active"]),
        vol.Required("energy_enabled",default=opts["energy_enabled"]):bool,
        vol.Required("legacy_automation",default=opts["legacy_automation"]):str,
        vol.Required("initial_match_seconds",default=opts["initial_match_seconds"]):vol.All(vol.Coerce(int),vol.Range(min=15,max=600)),
        vol.Required("replug_window_seconds",default=opts["replug_window_seconds"]):vol.All(vol.Coerce(int),vol.Range(min=5,max=600)),
        vol.Required("manual_request_timeout_seconds",default=opts["manual_request_timeout_seconds"]):vol.All(vol.Coerce(int),vol.Range(min=30,max=600)),
    })
def errors(data):
    v=data["legacy_automation"].strip()
    if v!="none" and not re.fullmatch(r"automation\.[a-z0-9_]+",v):
        return {"legacy_automation":"invalid_automation"}
    data["legacy_automation"]=v
    return {}

class ConfigFlow(config_entries.ConfigFlow,domain=DOMAIN):
    VERSION=1
    async def async_step_user(self,user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        defaults=DEFAULT_OPTIONS.copy()
        try:
            from .local_config import load_local
            local=await self.hass.async_add_executor_job(load_local,self.hass.config.path(LOCAL_CONFIG))
            defaults["legacy_automation"]=remap(defaults["legacy_automation"],local)
        except (OSError,ValueError,TypeError):
            pass
        errs={}
        if user_input is not None:
            errs=errors(user_input)
            if not errs:
                # Explicit initial mode; active is guarded by the one-time controller migration.
                return self.async_create_entry(title="Easee BMW Suite",data=user_input)
        return self.async_show_form(step_id="user",data_schema=schema({**defaults,**(user_input or {})}),errors=errs)
    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return Options()

class Options(config_entries.OptionsFlow):
    async def async_step_init(self,user_input=None):
        opts={**DEFAULT_OPTIONS,**self.config_entry.data,**self.config_entry.options}
        errs={}
        if user_input is not None:
            errs=errors(user_input)
            if not errs:return self.async_create_entry(title="",data=user_input)
        return self.async_show_form(step_id="init",data_schema=schema({**opts,**(user_input or {})}),errors=errs)
