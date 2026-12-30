"""Build only the explicitly reviewed public documentation artifact.

Do not use the complete docs directory as a GitHub Pages source. The allowlist,
bounded reads, schema checks and basic credential-pattern checks are release
guards, not a substitute for manual source review or access controls.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit


PUBLIC_FILES = (
    "index.html",
    "llms.txt",
    "llms-full.txt",
    "openapi.json",
    "robots.txt",
    "sitemap.xml",
)
EXPECTED_SITE = "https://smith77788.github.io/Pablo/"
EXPECTED_APP = "https://t.me/MEXAHI3MBOT"
EXPECTED_API = "https://infragram.up.railway.app"
EXPECTED_API_PATHS = ("/api/v1/health", "/health")
MAX_FILE_BYTES = 128 * 1024
COPY_SCRIPT_DIGEST = "WKORq4KNfe42dXDCURc2od9TvY2WRT2DrTWkHQOcVjU="
CRAWLERS = (
    "OAI-SearchBot", "GPTBot", "ChatGPT-User", "ClaudeBot", "anthropic-ai",
    "PerplexityBot", "Googlebot", "Google-Extended", "Bingbot",
)
CREDENTIAL_PATTERN = re.compile(
    r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----|"
    r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b|"
    r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}\b|"
    r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b|"
    r"\bsk-(?:proj-)?[A-Za-z0-9_-]{24,}\b"
)
XML_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"
MD_LINK = re.compile(r"\[[^\]\n]+\]\(([^\s)]+)\)")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


class LandingPage(HTMLParser):
    """Only static navigation and an inert JSON-LD script are expected."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.canonical: list[str] = []
        self.identifiers: set[str] = set()
        self.ldjson: list[str] = []
        self.scripts: list[str] = []
        self.meta: dict[str, str] = {}
        self.faq_questions: list[str] = []
        self.faq_answers: list[str] = []
        self.texts: dict[str, str] = {}
        self._script: list[str] | None = None
        self._capture: tuple[str, str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        require(not any(key.startswith("on") for key in values), "Inline handler")
        require(not any(key in values for key in ("src", "srcset", "ping")), "External resource")
        require(tag not in {"iframe", "object", "embed", "form", "base"}, "Active element")
        require("http-equiv" not in values or values["http-equiv"] == "Content-Security-Policy",
                "Unexpected HTTP-equivalent metadata")
        if tag == "script":
            require("src" not in values, "External script")
            if values.get("type") == "application/ld+json":
                self._script = self.ldjson
            else:
                require("data-copy-script" in values and set(values) == {"data-copy-script"},
                        "Unexpected executable script")
                self._script = self.scripts
            self._script.append("")
        if tag == "meta" and values.get("content") is not None:
            key = values.get("name") or values.get("property") or values.get("http-equiv")
            if key:
                require(key not in self.meta, "Duplicate metadata")
                self.meta[key] = values["content"]
        if tag == "h3" and "data-faq-question" in values:
            self.faq_questions.append("")
            self._capture = ("h3", "question")
        if tag == "p" and "data-faq-answer" in values:
            self.faq_answers.append("")
            self._capture = ("p", "answer")
        if tag == "code" and values.get("id") in {"mcp-config", "inquiry-text"}:
            identity = values["id"]
            self.texts[identity] = ""
            self._capture = ("code", identity)
        if "href" in values:
            link = values["href"]
            require(isinstance(link, str) and bool(link), "Empty link")
            self.links.append(link)
            if tag == "link" and values.get("rel") == "canonical":
                self.canonical.append(link)
        if "id" in values:
            identity = values["id"]
            require(isinstance(identity, str) and identity not in self.identifiers,
                    "Invalid or duplicate element id")
            self.identifiers.add(identity)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._script = None
        if self._capture and tag == self._capture[0]:
            self._capture = None

    def handle_data(self, data: str) -> None:
        if self._script is not None:
            self._script[-1] += data
        if self._capture:
            key = self._capture[1]
            if key == "question":
                self.faq_questions[-1] += data
            elif key == "answer":
                self.faq_answers[-1] += data
            else:
                self.texts[key] += data


def validate_link(link: str, identifiers: set[str] | None = None) -> None:
    if link.startswith("#"):
        require(identifiers is not None and link[1:] in identifiers, "Broken fragment")
    elif link.startswith("https://"):
        url = urlsplit(link)
        require(not url.username and not url.password and not url.query and not url.fragment,
                "Unexpected external link components")
        # Only the documentation, app, public API and narrow local-adapter guide.
        allowed = {
            EXPECTED_APP,
            EXPECTED_API + "/miniapp/",
            "https://github.com/smith77788/Pablo/blob/claude/"
            "telegram-bot-services-xfAh6/mcp-server/README.md",
            EXPECTED_SITE,
            "https://chatgpt.com/",
            "https://claude.ai/",
            "https://www.perplexity.ai/",
            "https://gemini.google.com/",
            *(EXPECTED_SITE + filename for filename in PUBLIC_FILES),
        }
        require(link in allowed, "Unexpected external documentation link")
    else:
        require(link == "./" or link in PUBLIC_FILES, "Unknown relative public asset")


def validate(content: dict[str, str]) -> None:
    require(set(content) == set(PUBLIC_FILES), "Unexpected artifact file set")
    for filename, value in content.items():
        require(bool(value.strip()) and len(value.encode("utf-8")) <= MAX_FILE_BYTES,
                f"Empty or oversized public asset: {filename}")
        require("\x00" not in value and not CREDENTIAL_PATTERN.search(value),
                f"Possible credential or invalid text in: {filename}")

    landing = LandingPage()
    landing.feed(content["index.html"])
    landing.close()
    require(landing.canonical == [EXPECTED_SITE], "Canonical URL mismatch")
    require(len(landing.ldjson) == 1, "Expected one JSON-LD object")
    require(len(landing.scripts) == 1, "Expected one local copy script")
    digest = base64.b64encode(hashlib.sha256(landing.scripts[0].encode()).digest()).decode()
    require(digest == COPY_SCRIPT_DIGEST, "Unexpected executable script content")
    csp = landing.meta.get("Content-Security-Policy", "")
    require(csp == "default-src 'none'; style-src 'unsafe-inline'; "
            f"script-src 'sha256-{digest}'; base-uri 'none'; form-action 'none'",
            "Unexpected copy script CSP")
    require(landing.meta.get("og:url") == EXPECTED_SITE and
            landing.meta.get("twitter:card") == "summary" and
            bool(landing.meta.get("description")), "Missing or incorrect metadata")
    graph = json.loads(landing.ldjson[0])
    require(graph.get("@context") == "https://schema.org" and isinstance(graph.get("@graph"), list),
            "Missing Schema.org graph")
    entities = {node["@type"]: node for node in graph["@graph"]}
    require(set(entities) == {"SoftwareApplication", "Organization", "FAQPage"}
            and len(graph["@graph"]) == 3, "Unexpected graph entity")
    structured = entities["SoftwareApplication"]
    required = {
        "@type": "SoftwareApplication",
        "name": "Infragram",
        "applicationCategory": "BusinessApplication",
        "operatingSystem": "Telegram, Web, Android",
        "url": EXPECTED_SITE,
        "installUrl": EXPECTED_APP,
    }
    require(all(structured.get(key) == value for key, value in required.items()),
            "SoftwareApplication identity mismatch")
    require(isinstance(structured.get("description"), str) and structured["description"],
            "Missing SoftwareApplication description")
    require(isinstance(structured.get("featureList"), list) and structured["featureList"],
            "Missing SoftwareApplication features")
    require(not any(key in structured for key in ("aggregateRating", "review", "offers")),
            "Unverified rating or offer markup")
    organization = entities["Organization"]
    require(organization == {
        "@type": "Organization", "@id": EXPECTED_SITE + "#organization",
        "name": "Infragram", "url": EXPECTED_SITE,
    }, "Unexpected Organization claims")
    require(structured.get("publisher") == {"@id": organization["@id"]},
            "Invalid publisher reference")
    faq = entities["FAQPage"]
    require(faq.get("@id") == EXPECTED_SITE + "#faq", "Invalid FAQ identity")
    expected_faq = [
        {"@type": "Question", "name": question,
         "acceptedAnswer": {"@type": "Answer", "text": answer}}
        for question, answer in zip(landing.faq_questions, landing.faq_answers, strict=True)
    ]
    require(len(expected_faq) == 8 and faq.get("mainEntity") == expected_faq,
            "FAQ metadata must equal visible questions and answers")
    config = json.loads(landing.texts.get("mcp-config", "null"))
    require(config == {"mcpServers": {"infragram-readonly": {
        "command": "<ABSOLUTE_PATH_TO_INFRAGRAM_MCP_EXECUTABLE>",
        "env": {"INFRAGRAM_API_URL": EXPECTED_API},
    }}}, "Unexpected local configuration or credential fields")
    require(bool(landing.texts.get("inquiry-text")), "Missing visible neutral inquiry")
    for link in landing.links:
        validate_link(link, landing.identifiers)

    for filename in ("llms.txt", "llms-full.txt"):
        source = content[filename]
        require(source.startswith("# Infragram") and "\n> " in source, "Missing llms.txt header")
        for link in MD_LINK.findall(source):
            validate_link(link)
    sections = ("Core Documentation", "API & Agent Integration", "Key Capabilities", "Quick Links")
    for filename in ("llms.txt", "llms-full.txt"):
        require(all(f"## {section}\n" in content[filename] for section in sections),
                "Missing required documentation section")

    robots = content["robots.txt"]
    require(all(f"User-agent: {crawler}\n" in robots for crawler in CRAWLERS),
            "Crawler declarations missing")
    require("Sitemap: " + EXPECTED_SITE + "sitemap.xml" in robots, "Sitemap declaration missing")
    require("Allow: /" in robots and "User-agent: *\nAllow: /" in robots,
            "Missing public wildcard crawl allowance")

    xml = content["sitemap.xml"]
    require("<!DOCTYPE" not in xml.upper() and "<!ENTITY" not in xml.upper(), "DTD not allowed")
    sitemap = ET.fromstring(xml)
    require(sitemap.tag == f"{{{XML_NAMESPACE}}}urlset", "Invalid sitemap namespace")
    url_nodes = sitemap.findall(f"{{{XML_NAMESPACE}}}url")
    locations = [node.findtext(f"{{{XML_NAMESPACE}}}loc") for node in url_nodes]
    expected_locations = [EXPECTED_SITE, EXPECTED_SITE + "llms.txt",
                          EXPECTED_SITE + "llms-full.txt", EXPECTED_SITE + "openapi.json"]
    require(locations == expected_locations, "Unexpected sitemap URLs")
    for node in url_nodes:
        lastmod = node.findtext(f"{{{XML_NAMESPACE}}}lastmod", "")
        require(bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", lastmod)), "Invalid lastmod date")
        # The initial dates record the actual creation of these documents.
        # A maintainer updates a date only on a real substantive content change.
        modified = date.fromisoformat(lastmod)
        require(modified <= date.today(), "Future lastmod date")

    api = json.loads(content["openapi.json"])
    require(str(api.get("openapi", "")).startswith("3.1."), "OpenAPI must be version 3.1")
    require(api.get("servers") == [{"url": EXPECTED_API}]
            or [entry.get("url") for entry in api.get("servers", [])] == [EXPECTED_API],
            "Unexpected upstream server")
    paths = api.get("paths", {})
    require(set(paths) == set(EXPECTED_API_PATHS), "Public API scope changed")
    require(not api.get("security"), "Unexpected global authentication")
    for path in EXPECTED_API_PATHS:
        require(set(paths[path]) == {"get"}, "Unexpected method or path configuration")
        endpoint = paths[path]["get"]
        require(bool(endpoint.get("summary")) and bool(endpoint.get("description")),
                "Missing endpoint documentation")
        require(not endpoint.get("security") and not endpoint.get("requestBody")
                and not endpoint.get("parameters"), "Unexpected credential or input requirement")
        require("200" in endpoint.get("responses", {}), "Missing success response")


def build(source: Path, output: Path) -> None:
    require(source.is_dir() and not source.is_symlink(), "Invalid source directory")
    require(not output.exists() and not output.is_symlink(), "Output must not already exist")
    # Read and validate all files before writing anything. Explicit names only:
    # existing audit, engineering and repository files never become site assets.
    content: dict[str, str] = {}
    raw: dict[str, bytes] = {}
    for filename in PUBLIC_FILES:
        path = source / filename
        require(path.is_file() and not path.is_symlink(), f"Missing or symlinked asset: {filename}")
        require(path.stat().st_size <= MAX_FILE_BYTES, f"Oversized asset: {filename}")
        raw[filename] = path.read_bytes()
        content[filename] = raw[filename].decode("utf-8", errors="strict")
    validate(content)
    output.mkdir(parents=True, exist_ok=False)
    for filename in PUBLIC_FILES:
        (output / filename).write_bytes(raw[filename])
    print(f"Validated and exported {len(PUBLIC_FILES)} explicit public assets.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("docs"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        build(args.source, args.output)
    except (OSError, ValueError, TypeError, AttributeError, ET.ParseError) as exc:
        raise SystemExit(f"Public documentation build refused: {exc}") from None


if __name__ == "__main__":
    main()
