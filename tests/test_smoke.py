"""Smoke tests for the FaultMap command-line entry points."""

from importlib.util import find_spec
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "faultmap"
CLI = SKILL / "scripts" / "faultmap.py"
COURSE = SKILL / "assets" / "course.json"
COMPOSE = ROOT / "tests" / "fixtures" / "compose.yaml"
PAYLOAD = re.compile(r'<script id="data" type="application/json">(.*?)</script>', re.DOTALL)


class FaultMapSmokeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.report = self.directory / "outage.html"

    def run_cli(self, *args, check=True, env=None):
        return subprocess.run(
            [sys.executable, str(CLI), *map(str, args)],
            cwd=self.directory, capture_output=True, text=True,
            check=check, env=env, timeout=35,
        )

    def read_report(self):
        html = self.report.read_text(encoding="utf-8")
        self.assertNotIn("<!--MODEL-->", html)
        match = PAYLOAD.search(html)
        self.assertIsNotNone(match)
        return json.loads(match.group(1))

    def test_course_outage_and_service_list_fallback(self):
        # Run from outside the checkout with no Graphviz on PATH.
        env = {**os.environ, "PATH": str(self.directory)}
        result = self.run_cli("render", COURSE, "--fail", "redis", "-o", self.report, env=env)
        self.assertIn("Using the dependency list", result.stdout)
        data = self.read_report()
        self.assertIsNone(data["layout"])
        nodes = {node["label"]: index for index, node in enumerate(data["nodes"])}
        self.assertEqual(data["initial"], nodes["Redis"])
        impacts = data["outcomes"][data["initial"]]
        for labels, severity in (
            (["Browse courses", "Course API", "Redis"], "Degraded"),
            (["Request PDF", "Job publisher", "Redis"], "Unavailable"),
        ):
            with self.subTest(feature=labels[0]):
                level, _ = impacts[str(nodes[labels[0]])]
                self.assertEqual(data["states"][level], severity)
                for consumer, dependency in zip(labels, labels[1:]):
                    _, witness = impacts[str(nodes[consumer])]
                    self.assertEqual(data["edges"][witness]["from"], nodes[consumer])
                    self.assertEqual(data["edges"][witness]["to"], nodes[dependency])
        self.assertNotIn(str(nodes["PostgreSQL"]), impacts)

    @unittest.skipUnless(shutil.which("dot"), "Graphviz is required for the map smoke test")
    def test_graphviz_report_contains_all_nodes_and_edges(self):
        self.run_cli("render", COURSE, "-o", self.report)
        data = self.read_report()
        self.assertEqual(data["initial"], -1)
        self.assertEqual(len(data["layout"]["boxes"]), len(data["nodes"]))
        self.assertEqual(len(data["layout"]["curves"]), len(data["edges"]))

    @unittest.skipUnless(find_spec("yaml"), "PyYAML is required for the Compose smoke test")
    def test_scan_compose_and_render_uncertain_impact(self):
        model_path = self.directory / "model.json"
        self.run_cli("scan", COMPOSE, "-o", model_path)
        raw_model = model_path.read_text(encoding="utf-8")
        model = json.loads(raw_model)
        self.assertEqual({node["id"] for node in model["nodes"]}, {"api", "worker", "postgres", "redis"})
        self.assertEqual(
            {(edge["from"], edge["to"], edge["mode"]) for edge in model["edges"]},
            {("api", "postgres", "unknown"), ("api", "redis", "unknown"), ("worker", "redis", "unknown")},
        )
        self.assertNotIn("fixture-only-password", raw_model)
        result = self.run_cli("render", model_path, "--fail", "redis", "-o", self.report)
        self.assertRegex(result.stdout, r"Possible impact\s+api")
        self.assertRegex(result.stdout, r"Possible impact\s+worker")
        self.assertNotIn("fixture-only-password", self.report.read_text(encoding="utf-8"))

    def test_unknown_outage_does_not_create_report(self):
        result = self.run_cli("render", COURSE, "--fail", "missing", "-o", self.report, check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("Unknown outage ID", result.stderr)
        self.assertFalse(self.report.exists())
