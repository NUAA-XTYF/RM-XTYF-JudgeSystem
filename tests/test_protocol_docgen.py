"""Protocol reference and headless CLI tests."""

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from rm_judge_sim.__main__ import main
from rm_judge_sim.protocol import MESSAGE_SPECS, PROTOCOL_VERSION, PROTOCOL_YEAR, encode_frame
from rm_judge_sim.protocol_docgen import build_protocol_schema, render_protocol_markdown


class ProtocolDocgenTests(unittest.TestCase):
    def test_schema_matches_registered_messages(self):
        schema = build_protocol_schema()
        self.assertEqual(schema["protocol_year"], PROTOCOL_YEAR)
        self.assertEqual(schema["protocol_version"], PROTOCOL_VERSION)
        messages = schema["messages"]
        self.assertEqual([m["cmd_id"] for m in messages],
                         [f"0x{cmd_id:04X}" for cmd_id in sorted(MESSAGE_SPECS)])
        for message in messages:
            with self.subTest(cmd_id=message["cmd_id"]):
                cmd_id = int(message["cmd_id"], 16)
                spec = MESSAGE_SPECS[cmd_id]
                defaults = spec.defaults()
                payload = spec.encode_payload(defaults)
                self.assertEqual(message["payload_bytes"], len(payload))
                self.assertEqual(message["frame_bytes"], len(encode_frame(cmd_id, payload, 0)))
                self.assertEqual(message["frame_bytes"], len(payload) + 9)
                self.assertEqual(message["field_count"], len(spec.fields))
                self.assertEqual({f["name"]: f["default"] for f in message["fields"]}, defaults)

    def test_markdown_overview_and_field_tables(self):
        markdown = render_protocol_markdown()
        self.assertEqual(markdown, render_protocol_markdown(build_protocol_schema()))
        self.assertIn("| cmd_id | name | payload_bytes | frame_bytes | field_count |", markdown)
        self.assertEqual(len(MESSAGE_SPECS), 16)
        for cmd_id, spec in MESSAGE_SPECS.items():
            self.assertIn(f"| 0x{cmd_id:04X} | {spec.name} |", markdown)
            self.assertIn(f"## 0x{cmd_id:04X} {spec.name}", markdown)
            for field in spec.fields:
                self.assertIn(f"| {field.name} |", markdown)

    def run_dump(self, *args):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--dump-protocol-md", *args]), 0)
        return output.getvalue()

    def test_cli_markdown(self):
        self.assertEqual(self.run_dump(), render_protocol_markdown())

    def test_cli_json(self):
        self.assertEqual(json.loads(self.run_dump("--json")), build_protocol_schema())

    def test_cli_report_creates_parent_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            for extension, args in (("md", []), ("json", ["--json"])):
                with self.subTest(extension=extension):
                    path = Path(directory) / extension / "docs" / f"protocol.{extension}"
                    output = self.run_dump(*args, "--report", str(path))
                    self.assertEqual(path.read_text(encoding="utf-8"), output)


if __name__ == "__main__":
    unittest.main()
