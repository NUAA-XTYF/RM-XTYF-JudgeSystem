import json
from pathlib import Path
import tempfile
import unittest

from rm_judge_sim.scenario import Scenario
from rm_judge_sim.schema import FieldSpec, MessageSpec


def specs():
    return {1: MessageSpec(1, "state", (FieldSpec("value", "value", maximum=20),),
                           1, 1, lambda data: bytes([data["value"]]))}


class ScenarioTests(unittest.TestCase):
    def valid(self):
        return {"protocol_year": 2027, "protocol_version": "1.0.0", "name": "test", "description": "scenario",
                "initial": {"0x0001": {"value": 2}},
                "events": [{"at_ms": 0, "updates": {"0x0001": {"value": 3}}, "emit": ["0x0001"]},
                           {"at_ms": 1000, "updates": {"0x0001": {"value": 4}}}]}

    def test_validated_partial_updates_and_round_trip(self):
        scenario = Scenario.from_dict(self.valid(), specs())
        self.assertEqual(scenario.initial, {1: {"value": 2}})
        self.assertEqual(scenario.events[0].emit, (1,))
        self.assertEqual(Scenario.from_dict(scenario.to_dict(), specs()), scenario)

    def test_loads_utf8_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scenario.json"
            path.write_text(json.dumps(self.valid()), encoding="utf-8-sig")
            self.assertEqual(Scenario.from_file(path, specs()).name, "test")

    def test_rejects_version_unknown_fields_ranges_and_unsorted_times(self):
        mutations = [
            lambda d: d.update(protocol_version="1.2.0"),
            lambda d: d["initial"].update({"0x9999": {}}),
            lambda d: d["initial"]["0x0001"].update(unknown=1),
            lambda d: d["initial"]["0x0001"].update(value=21),
            lambda d: d["events"][1].update(at_ms=-1),
            lambda d: d["events"][0].update(at_ms=2000),
            lambda d: d["events"][0].update(emit=["0x9999"]),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                data = self.valid()
                mutate(data)
                with self.assertRaises(ValueError):
                    Scenario.from_dict(data, specs())


if __name__ == "__main__":
    unittest.main()
