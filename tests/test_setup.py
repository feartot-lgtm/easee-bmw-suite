"""Public packaging/local configuration checks, no real HA instance."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import subprocess
import sys
import yaml

root=Path(__file__).resolve().parents[1]
src=root/'custom_components/easee_bmw_suite/setup.py'
spec=importlib.util.spec_from_file_location('setup_helper',src)
helper=importlib.util.module_from_spec(spec);spec.loader.exec_module(helper)

class Setup(unittest.TestCase):
    def run_setup(self,base,*args):
        return subprocess.run([sys.executable,str(src),'--config',str(base),*args],check=True,capture_output=True,text=True)
    def test_dashboard_generation_and_repeat(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d);cfg=base/'configuration.yaml';cfg.write_text('default_config:\n')
            self.run_setup(base,'--bmw-prefix','synthetic_bmw','--grid-entity','sensor.test_grid','--install-dashboards')
            first=cfg.read_text()
            self.run_setup(base,'--install-dashboards')
            self.assertEqual(cfg.read_text(),first)
            self.assertIn('wallboxen-suite-mobil',yaml.safe_load(first)['lovelace']['dashboards'])
            for p in (base/helper.DIR).glob('*.yaml'):
                text=p.read_text();yaml.safe_load(text)
                self.assertIn('sensor.synthetic_bmw_battery_hv_state_of_charge',text)
                self.assertIn('grid_entity: sensor.test_grid',text)
                self.assertNotIn('demo_vehicle',text)
            self.assertEqual(json.loads((base/helper.LOCAL).read_text())['entity_map']['sensor.example_grid_power'],'sensor.test_grid')
    def test_existing_lovelace_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d);cfg=base/'configuration.yaml';original='lovelace:\n  resource_mode: yaml\n';cfg.write_text(original)
            r=self.run_setup(base,'--bmw-prefix','synthetic_bmw','--install-dashboards')
            self.assertEqual(cfg.read_text(),original)
            self.assertIn('not modified',r.stdout)
