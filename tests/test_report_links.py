"""REPORT-CS-001 and the handoff open from the README: every relative link in them points at a file in the repository."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


def test_readme_reaches_the_report_and_the_handoff_and_their_links_resolve():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "docs/reports/REPORT-CS-001.md" in readme and "docs/HANDOFF.md" in readme
    for doc in ("docs/reports/REPORT-CS-001.md", "docs/HANDOFF.md"):
        path = ROOT / doc
        targets = [t for t in LINK.findall(path.read_text(encoding="utf-8")) if not t.startswith(("http://", "https://"))]
        assert targets, doc
        missing = [t for t in targets if not (path.parent / t).resolve().exists()]
        assert missing == [], f"{doc}: {missing}"
