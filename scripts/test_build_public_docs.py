"""Tests for the curated static discovery publication boundary."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from build_public_docs import PUBLIC_FILES, build, validate


REPOSITORY = Path(__file__).resolve().parent.parent


class PublicDocsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.content = {
            name: (REPOSITORY / "docs" / name).read_text(encoding="utf-8")
            for name in PUBLIC_FILES
        }

    def test_real_documents_validate(self) -> None:
        validate(self.content)

    def test_export_is_exact_allowlist_despite_extra_internal_sources(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            source = base / "docs"
            source.mkdir()
            for name in PUBLIC_FILES:
                (source / name).write_bytes((REPOSITORY / "docs" / name).read_bytes())
            (source / "audit.md").write_text("synthetic private material", encoding="utf-8")
            (base / "secret.txt").write_text("synthetic test material", encoding="utf-8")
            (source / "unknown-link").symlink_to(base / "secret.txt")
            output = base / "site"
            build(source, output)
            self.assertEqual({path.name for path in output.iterdir()}, set(PUBLIC_FILES))
            for name in PUBLIC_FILES:
                self.assertEqual((output / name).read_bytes(), (source / name).read_bytes())

    def test_reject_required_symlink_before_writing_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            source = base / "docs"
            source.mkdir()
            for name in PUBLIC_FILES:
                (source / name).write_text(self.content[name], encoding="utf-8")
            (source / "llms.txt").unlink()
            (source / "llms.txt").symlink_to(REPOSITORY / "docs" / "llms.txt")
            output = base / "site"
            with self.assertRaises(ValueError):
                build(source, output)
            self.assertFalse(output.exists())

    def test_public_contract_cannot_gain_private_path_or_write_method(self) -> None:
        api = json.loads(self.content["openapi.json"])
        api["paths"]["/outside-public-contract"] = api["paths"]["/health"]
        with self.assertRaises(ValueError):
            validate({**self.content, "openapi.json": json.dumps(api)})
        api = json.loads(self.content["openapi.json"])
        api["paths"]["/health"]["post"] = api["paths"]["/health"]["get"]
        with self.assertRaises(ValueError):
            validate({**self.content, "openapi.json": json.dumps(api)})

    def test_reject_executable_markup_broken_links_and_rating_claims(self) -> None:
        html = self.content["index.html"]
        for changed in (
            html.replace("</head>", "<script>void 0</script></head>"),
            html.replace('href="llms.txt"', 'href="missing.txt"'),
            html.replace('"featureList"', '"aggregateRating": {"ratingValue": 5}, "featureList"'),
            html.replace('Copied.', 'Sent.'),
            html.replace("base-uri 'none'", "connect-src *; base-uri 'none'"),
            html.replace('</head>', '<meta http-equiv="refresh" content="1"></head>'),
            html.replace('data-faq-answer>', 'data-faq-answer>Modified visible answer. ', 1),
            html.replace('INFRAGRAM_API_URL&quot;', 'INFRAGRAM_API_KEY&quot;'),
        ):
            with self.subTest(changed=changed != html), self.assertRaises(ValueError):
                validate({**self.content, "index.html": changed})

    def test_discovery_conventions_and_exact_sitemap_scope(self) -> None:
        for filename, changed in (
            ("llms.txt", self.content["llms.txt"].replace("## Key Capabilities", "## Other")),
            ("llms-full.txt", self.content["llms-full.txt"].replace("## API & Agent Integration", "## Other")),
            ("robots.txt", self.content["robots.txt"].replace("User-agent: ChatGPT-User", "# omitted")),
            ("sitemap.xml", self.content["sitemap.xml"].replace("2026-12-30</lastmod>", "not-a-date</lastmod>", 1)),
            ("sitemap.xml", self.content["sitemap.xml"].replace("/Pablo/llms.txt", "/Pablo/internal.md")),
        ):
            with self.subTest(filename=filename), self.assertRaises(ValueError):
                validate({**self.content, filename: changed})

    def test_credential_pattern_detected_without_actual_credentials(self) -> None:
        with self.assertRaises(ValueError):
            validate({
                **self.content,
                "llms-full.txt": self.content["llms-full.txt"] + "\n-----BEGIN PRIVATE KEY-----",
            })


if __name__ == "__main__":
    unittest.main()
