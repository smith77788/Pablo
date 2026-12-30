"""Offline regression tests for the allowlisted OpenAPI exporter."""

import json
from pathlib import Path
import unittest

from scripts.export_ai_openapi import render_spec

ROOT = Path(__file__).resolve().parents[1]
REST = '''
raise RuntimeError("Never import this module")
def add_routes(app, pool, bot):
    async def api_health(request):
        return web.json_response({"status": "ok", "service": "Infragram REST API v1"})
    app.router.add_get("/api/v1/health", api_health)
    app.router.add_get("/private-data", internal_handler)
'''
WEBHOOK = '''
raise RuntimeError("Never import this module")
def make_app(pool, bot):
    async def health(request):
        return web.Response(text="OK")
    app.router.add_get("/health", health)
'''


class ExportTests(unittest.TestCase):
    def test_only_two_reviewed_routes_exported_without_import(self):
        spec = json.loads(render_spec(REST, WEBHOOK))
        self.assertEqual(set(spec["paths"]), {"/api/v1/health", "/health"})
        self.assertEqual(spec["security"], [])
        self.assertEqual(spec["paths"]["/health"]["get"]["security"], [])
        self.assertNotIn("private-data", json.dumps(spec))

    def test_unreviewed_response_fields_rejected(self):
        changed = REST.replace('"service": "Infragram REST API v1"',
                               '"service": "Infragram REST API v1", "contact": "private"')
        with self.assertRaises(ValueError):
            render_spec(changed, WEBHOOK)

    def test_dynamic_response_rejected(self):
        changed = WEBHOOK.replace('text="OK"', "text=get_status()")
        with self.assertRaises(ValueError):
            render_spec(REST, changed)

    def test_route_missing_rejected(self):
        changed = WEBHOOK.replace('"/health"', '"/different"')
        with self.assertRaises(ValueError):
            render_spec(REST, changed)

    def test_route_ambiguous_rejected(self):
        changed = WEBHOOK + '\ndef another(app):\n    app.router.add_get("/health", health)\n'
        with self.assertRaises(ValueError):
            render_spec(REST, changed)

    def test_wrong_handler_binding_rejected(self):
        changed = REST.replace('"/api/v1/health", api_health', '"/api/v1/health", internal_handler')
        with self.assertRaises(ValueError):
            render_spec(changed, WEBHOOK)

    def test_reviewed_handler_side_effect_changes_are_rejected(self):
        changed = REST.replace('return web.json_response', 'perform_action()\n        return web.json_response')
        with self.assertRaises(ValueError):
            render_spec(changed, WEBHOOK)

    def test_checked_in_file_equals_current_source_export(self):
        expected = render_spec(
            (ROOT / "tg-manager/services/rest_api.py").read_text(encoding="utf-8"),
            (ROOT / "tg-manager/services/payment_webhook.py").read_text(encoding="utf-8"),
        )
        self.assertEqual((ROOT / "docs/openapi.json").read_bytes(), expected.encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
