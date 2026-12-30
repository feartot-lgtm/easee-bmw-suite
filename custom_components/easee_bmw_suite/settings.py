"""Generic entity defaults; local entity mapping stays outside the HACS-managed directory."""
DOMAIN = "easee_bmw_suite"
VERSION = "5.0.0-beta.1"
LEGACY_DOMAIN = "easee_energy_attribution"
LEGACY_STORE = "easee_energy_attribution.ledger"
LEGACY_HELPER = "input_text.example_legacy_state"
LEGACY_AUTOMATION = "automation.example_legacy_controller"
CONTROL_STORE = DOMAIN + ".control"
ENERGY_STORE = DOMAIN + ".ledger"
ENERGY_SEED = "easee-bmw-historische-bilanz-v4-import.json"
GRID = "sensor.example_grid_power"
GRID_FALLBACK = "sensor.example_grid_fallback"
PV = "sensor.example_pv_power"
BATTERY = "sensor.example_battery_power"
BOXES = ("oben", "unten")
ENERGY_FIELDS = ("status_connector", "transaction_id", "energy_active_import_register", "cost_per_kwh", "power_active_import", "energy_session")
ENERGY_ENTITIES = {b: {suffix: f"sensor.example_{b}_{suffix}" for suffix in ENERGY_FIELDS} for b in BOXES}
# Frozen policy constants and physical entity mapping. Internal keys are not HA helpers.
POLICY_DEFAULTS = {'bmw_cable': 'binary_sensor.demo_vehicle_charging_cable',
 'bmw_tracker': 'device_tracker.demo_vehicle',
 'memory': '_internal_memory',
 'manual_buttons': {'oben': '_manual_oben', 'unten': '_manual_unten'},
 'stop_buttons': {'oben': '_stop_oben', 'unten': '_stop_unten'},
 'wallboxes': {'oben': {'pilot': 'sensor.example_oben_pilot_mode',
                        'enabled': 'switch.example_easee_oben_charger_enabled',
                        'reason': 'sensor.example_oben_reason_for_no_current',
                        'online': 'binary_sensor.example_easee_oben_online',
                        'status': 'sensor.example_oben_status_connector',
                        'availability': 'switch.example_oben_availability',
                        'control': 'switch.example_oben_charge_control'},
               'unten': {'pilot': 'sensor.example_unten_pilot_mode',
                         'enabled': 'switch.example_easee_unten_charger_enabled',
                         'reason': 'sensor.example_unten_reason_for_no_current',
                         'online': 'binary_sensor.example_easee_unten_online',
                         'status': 'sensor.example_unten_status_connector',
                         'availability': 'switch.example_unten_availability',
                         'control': 'switch.example_unten_charge_control'}},
 'initial_match_seconds': 180,
 'replug_window_seconds': 60,
 'manual_request_timeout_seconds': 120,
 'disconnected_pilot': ['a'],
 'connected_pilot': ['b', 'c'],
 'unknown_states': ['unknown', 'unavailable'],
 'active_statuses': ['Charging', 'SuspendedEV', 'SuspendedEVSE'],
 'fault_statuses': ['Faulted', 'Reserved'],
 'nonactive_statuses': ['Available', 'Preparing', 'Finishing', 'Unavailable'],
 'known_switch_states': ['on', 'off'],
 'initial_collision_wait_seconds': 5,
 'ocpp_confirmation_timeout_seconds': 30}

DEFAULT_OPTIONS = {
    "mode": "shadow", "energy_enabled": False,
    "legacy_automation": LEGACY_AUTOMATION,
    "initial_match_seconds": 180, "replug_window_seconds": 60,
    "manual_request_timeout_seconds": 120,
}


LOCAL_CONFIG = "easee_bmw_suite_local.json"

def remap(entity, options):
    return options.get("entity_map", {}).get(entity, entity)

def mapped_policy(options):
    cfg = {**POLICY_DEFAULTS}
    for k in ("bmw_cable", "bmw_tracker"):
        cfg[k] = remap(cfg[k], options)
    cfg["wallboxes"] = {
        b: {key: remap(entity, options) for key, entity in values.items()}
        for b, values in cfg["wallboxes"].items()
    }
    return cfg

def mapped_energy(options):
    return {b: {k: remap(v, options) for k, v in vals.items()} for b, vals in ENERGY_ENTITIES.items()}
