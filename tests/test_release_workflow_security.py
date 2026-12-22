"""Release template safety contracts (no network or cloud access)."""
import re
import unittest
from pathlib import Path

import yaml
from llm_promote.init_cmd import STARTER_WORKFLOW_YML, MOCK_DEMO_WORKFLOW_YML

ROOT = Path(__file__).resolve().parents[1]


class TestReleaseWorkflowSecurity(unittest.TestCase):
    def test_starter_live_workflow_requires_reviewed_main_and_explicit_opt_in(self):
        wf = yaml.load(STARTER_WORKFLOW_YML, Loader=yaml.BaseLoader)
        self.assertEqual(set(wf["on"]), {"workflow_dispatch"})
        job = wf["jobs"]["slo-gate"]
        self.assertIn("refs/heads/main", job["if"])
        self.assertIn("LLMP_LEGACY_STAGING_READY == 'true'", job["if"])
        self.assertEqual(job["environment"], "llmp-staging")
        self.assertEqual(wf["permissions"], {"contents": "read"})

    def test_all_shipped_workflows_use_pinned_actions_and_nonpersisted_checkout(self):
        templates = [STARTER_WORKFLOW_YML, MOCK_DEMO_WORKFLOW_YML]
        templates.extend(p.read_text(encoding="utf-8")
                         for p in (ROOT / ".github" / "workflows").glob("*.yml"))
        for text in templates:
            wf = yaml.load(text, Loader=yaml.BaseLoader)
            self.assertEqual(wf["permissions"], {"contents": "read"})
            for job in wf["jobs"].values():
                for step in job["steps"]:
                    if "uses" not in step:
                        continue
                    self.assertRegex(step["uses"], r"^actions/[^@]+@[a-f0-9]{40}$")
                    if step["uses"].startswith("actions/checkout@"):
                        self.assertEqual(step["with"]["persist-credentials"], "false")

    def test_composite_action_forwards_manifest_as_quoted_argument(self):
        action = yaml.load((ROOT / "action.yml").read_text(encoding="utf-8"),
                           Loader=yaml.BaseLoader)
        self.assertEqual(action["inputs"]["deployment-manifest"]["default"], "")
        step = action["runs"]["steps"][-1]
        self.assertEqual(step["env"]["MANIFEST_PATH"],
                         "${{ inputs.deployment-manifest }}")
        self.assertIn('args+=(--deployment-manifest "$MANIFEST_PATH")', step["run"])
