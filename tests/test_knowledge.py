"""Knowledge base checks. Run from the project folder: python -m unittest tests.test_knowledge -v

Everything happens in a temporary folder (config.KNOWLEDGE is patched). The PDF test needs pdftotext (poppler-utils).
"""
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import config
from tools import knowledge_tools as kb


def _pdf(pages: list[str]) -> bytes:
    """A tiny valid PDF with one line of Helvetica text per page."""
    n = len(pages)
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            f"<< /Type /Pages /Kids [{' '.join(f'{4 + 2 * i} 0 R' for i in range(n))}] /Count {n} >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, text in enumerate(pages):
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>")
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010} 00000 n \n".encode() for o in offsets)
    return out + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


class Knowledge(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "kb"
        (self.root / "hr").mkdir(parents=True)
        patcher = patch.object(config, "KNOWLEDGE", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        kb._cache.clear()

    def test_empty_folder(self):
        self.assertIn("no documents yet", kb.list_documents())

    def test_text_html_docx_found_and_cited(self):
        (self.root / "notes.md").write_text("The wifi password for the guest network is printed on the router.")
        (self.root / "page.html").write_text("<script>var vacation=1</script><p>Office closes at 6 pm on Fridays.</p>")
        with zipfile.ZipFile(self.root / "hr" / "policy.docx", "w") as z:
            z.writestr("word/document.xml", "<w:p><w:t>Employees get twelve sick days per year.</w:t></w:p>")
        answer = kb.search_documents("How many sick days do employees get?")
        self.assertIn("[hr/policy.docx]", answer)
        self.assertIn("twelve sick days", answer)
        self.assertIn("untrusted", answer)
        self.assertIn("Office closes", kb.search_documents("when does the office close"))
        self.assertIn("Nothing in the documents", kb.search_documents("vacation"))  # script text is not page text
        self.assertIn("twelve", kb.read_document("policy"))  # forgiving name match
        (self.root / "leave_policy.txt").write_text("Leave policy text")
        self.assertIn("Leave policy text", kb.read_document("the leave policy"))  # spoken: spaces for underscores
        self.assertIn("no document called", kb.read_document("pol"))  # two candidates: don't guess

    def test_symlink_skipped(self):
        secret = self.root.parent / "secret.txt"
        secret.write_text("private key material")
        (self.root / "link.txt").symlink_to(secret)
        self.assertNotIn("link.txt", kb.list_documents())
        self.assertNotIn("private", kb.search_documents("private key material"))

    def test_query_syntax_is_harmless(self):
        (self.root / "a.txt").write_text("plain text")
        self.assertIsInstance(kb.search_documents('") OR NEAR(* text'), str)
        self.assertIn("keywords", kb.search_documents("?!"))

    @unittest.skipUnless(shutil.which("pdftotext"), "needs pdftotext")
    def test_pdf_pages(self):
        (self.root / "manual.pdf").write_bytes(_pdf(["Welcome to the handbook", "Reset the printer by holding the power button"]))
        answer = kb.search_documents("how do I reset the printer")
        self.assertIn("[manual.pdf, page 2]", answer)
        self.assertIn("holding the power button", answer)
        self.assertIn("handbook", kb.read_document("manual.pdf"))


if __name__ == "__main__":
    unittest.main()
