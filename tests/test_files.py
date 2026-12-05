"""Files attached to chat messages: text extraction and storage."""

import base64
import io
import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes import make_pdf  # noqa: E402

from bridge.attachments import (  # noqa: E402
    MAX_FILE_BYTES,
    AttachmentError,
    AttachmentStore,
    default_prompt,
    mention_files,
    safe_file_name,
)
from bridge.file_extract import MAX_TEXT_CHARS, extract_text  # noqa: E402
from bridge.providers.common import (  # noqa: E402
    MAX_MESSAGE_FILE_CHARS,
    claude_user_content,
    history_to_messages,
    openai_user_content,
    render_files,
)


def zip_bytes(parts: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in parts.items():
            zf.writestr(name, content)
    return buf.getvalue()


W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'


def data_url(data: bytes, mime: str = "application/octet-stream") -> str:
    return f"data:{mime};base64," + base64.b64encode(data).decode()


class TestExtractText(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def extract(self, name: str, data: bytes, mime: str = "") -> dict:
        path = self.tmp / name
        path.write_bytes(data)
        return extract_text(path, name, mime)

    def test_text_formats_and_encodings(self) -> None:
        out = self.extract("conso.csv", "date;kWh\n01/12;12,5\n".encode("cp1252") + "Été;3\n".encode("cp1252"))
        self.assertEqual(out["kind"], "CSV")
        self.assertIn("Été;3", out["text"])  # cp1252 export from Excel
        self.assertIn('"a": 1', self.extract("x.json", b'\xef\xbb\xbf{"a": 1}')["text"])  # BOM dropped
        self.assertIn("automation:", self.extract("config", b"automation:\n  - id: 1\n")["text"])  # no extension

    def test_docx(self) -> None:
        doc = (f'<w:document {W}><w:body><w:p><w:r><w:t>Notice </w:t></w:r><w:r><w:t>Alfea</w:t></w:r></w:p>'
               '<w:p><w:r><w:t>Mode</w:t><w:tab/><w:t>ECO</w:t></w:r></w:p></w:body></w:document>')
        out = self.extract("notice.docx", zip_bytes({"word/document.xml": doc}))
        self.assertEqual(out["kind"], "Word")
        self.assertEqual(out["text"], "Notice Alfea\nMode\tECO")

    def test_pptx_slides_in_order(self) -> None:
        slide = lambda t: f'<p:sld xmlns:p="p" {A}><a:p><a:r><a:t>{t}</a:t></a:r></a:p></p:sld>'  # noqa: E731
        out = self.extract("deck.pptx", zip_bytes({
            "ppt/slides/slide10.xml": slide("Dix"), "ppt/slides/slide2.xml": slide("Deux"),
        }))
        self.assertEqual(out["kind"], "PowerPoint")
        self.assertLess(out["text"].index("Deux"), out["text"].index("Dix"))

    def test_odt(self) -> None:
        content = ('<office:document-content xmlns:office="o" xmlns:text="t"><office:body><office:text>'
                   '<text:h>Titre</text:h><text:p>Un<text:s/>texte<text:line-break/>suite</text:p>'
                   '</office:text></office:body></office:document-content>')
        out = self.extract("a.odt", zip_bytes({"content.xml": content}))
        self.assertEqual(out["text"], "Titre\nUn texte\nsuite")

    def test_html(self) -> None:
        out = self.extract("page.html", b"<html><script>x()</script><p>Bonjour <b>vous</b></p></html>")
        self.assertEqual(out["text"], "Bonjour vous")

    def test_xlsx(self) -> None:
        try:
            from openpyxl import Workbook
        except ImportError:
            self.skipTest("openpyxl not installed")
        import datetime

        wb = Workbook()
        ws = wb.active
        ws.title = "Décembre"
        ws.append(["date", "kWh"])
        ws.append([datetime.date(2026, 12, 1), 12.5])
        buf = io.BytesIO()
        wb.save(buf)
        out = self.extract("conso.xlsx", buf.getvalue())
        self.assertEqual(out["kind"], "Excel")
        self.assertIn("Feuille « Décembre » (2 lignes)", out["text"])
        self.assertIn("2026-12-01T00:00:00;12.5", out["text"])

    def test_pdf(self) -> None:
        try:
            import pypdf  # noqa: F401
        except ImportError:
            self.skipTest("pypdf not installed")
        out = self.extract("notice.bin", make_pdf("Mode ECO"))  # recognised by its bytes
        self.assertEqual((out["kind"], out["pages"]), ("PDF", 1))
        self.assertIn("Mode ECO", out["text"])

    def test_unreadable_files_explain_why(self) -> None:
        self.assertIn("binaire", self.extract("photo.raw", bytes(range(256)) * 10)["note"])
        self.assertIn(".docx", self.extract("vieux.doc", b"\xd0\xcf\x11\xe0" + bytes(100))["note"])
        broken = self.extract("casse.docx", b"PK pas un zip")
        self.assertEqual(broken["text"], "")
        self.assertIn("Lecture impossible", broken["note"])

    def test_long_text_is_truncated(self) -> None:
        out = self.extract("long.txt", b"a" * (MAX_TEXT_CHARS + 10))
        self.assertEqual(len(out["text"]), MAX_TEXT_CHARS)
        self.assertTrue(out["truncated"])


class TestAttachmentStoreFiles(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.store = AttachmentStore(self.tmp)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_save_resolve_and_history(self) -> None:
        refs = self.store.save_files("conv1", [
            {"name": "../../.meta.json", "data": data_url(b'{"x": 1}', "application/json")},
            {"name": "note.txt", "data": data_url(b"bonjour", "")},
        ])
        self.assertEqual([r["name"] for r in refs], ["meta.json", "note.txt"])  # no path, no hidden name
        self.assertEqual(refs[1]["mime"], "application/octet-stream")
        files = self.store.resolve_files("conv1", refs)
        self.assertEqual(Path(files[0]["path"]).read_bytes(), b'{"x": 1}')  # did not overwrite the metadata
        self.assertEqual(files[1]["text"], "bonjour")
        self.assertEqual(json.loads(Path(files[1]["text_path"]).read_text())["text"], "bonjour")
        history = self.store.with_file_texts("conv1", [{"role": "user", "text": "", "files": refs}])
        self.assertEqual(history[0]["files"][1]["text"], "bonjour")
        self.assertNotIn("text", refs[1])  # the stored references are not modified

        self.assertIsNone(self.store.find_file("conv1", "0" * 32))
        self.assertIsNone(self.store.find_file("../x", refs[0]["id"]))
        self.store.delete_conversation("conv1")
        self.assertIsNone(self.store.find_file("conv1", refs[0]["id"]))

    def test_limits(self) -> None:
        big = data_url(b"a" * (MAX_FILE_BYTES + 1))
        for items in ([{"name": "a", "data": big}], [{"name": "a", "data": data_url(b"x")}] * 5,
                      [{"name": "a", "data": "data:text/plain,bonjour"}], [{"name": "a"}], "x"):
            with self.subTest(items=str(items)[:50]):
                with self.assertRaises(AttachmentError):
                    self.store.save_files("conv1", items)
        nearly = data_url(b"a" * (MAX_FILE_BYTES - 10))
        with self.assertRaises(AttachmentError):  # 2 x 15 MB > 25 MB per message
            self.store.save_files("conv1", [{"name": "a", "data": nearly}, {"name": "b", "data": nearly}])
        self.assertFalse((self.tmp / "attachments" / "conv1").exists())  # nothing written on error

    def test_names_and_prompts(self) -> None:
        self.assertEqual(safe_file_name("C:\\Users\\moi\\Facture <mai>.pdf"), "Facture _mai_.pdf")
        self.assertEqual(safe_file_name(".."), "fichier")
        self.assertTrue(safe_file_name("a" * 300 + ".xlsx").endswith(".xlsx"))
        self.assertEqual(default_prompt([], [{"id": 1}]), "Voici un fichier.")
        self.assertEqual(default_prompt([], [1, 2]), "Voici des fichiers.")
        self.assertEqual(default_prompt([1], []), "Voici une photo.")


def sample_file(**over) -> dict:
    f = {"id": "f1", "name": "conso.csv", "mime": "text/csv", "size": 2048, "kind": "CSV",
         "text": "date;kWh\n01/12;12,5", "truncated": False, "path": "/data/a/conso.csv", "text_path": "/data/a/.text.json"}
    f.update(over)
    return f


class TestFilesForModels(unittest.TestCase):
    def test_render_files(self) -> None:
        text = render_files([sample_file(), sample_file(id="f2", name="scan.pdf", kind="PDF", pages=3, text="",
                                                        note="Aucun texte extractible")])
        self.assertIn("[Fichier joint : conso.csv (CSV, 2 Ko)]\n<contenu_du_fichier>\ndate;kWh\n01/12;12,5\n</contenu_du_fichier>", text)
        self.assertIn("[Fichier joint : scan.pdf (PDF, 3 pages, 2 Ko)]\n(Aucun texte extractible)", text)

    def test_message_budget(self) -> None:
        files = [sample_file(id=str(i), text="#" * 50_000) for i in range(3)]
        text = render_files(files)
        self.assertEqual(text.count("#"), MAX_MESSAGE_FILE_CHARS)
        self.assertIn("limite de taille des fichiers d'un message", text)

    def test_openai_and_history(self) -> None:
        content = openai_user_content("Total ?", None, [sample_file()])
        self.assertTrue(content.startswith("Total ?\n\n[Fichier joint : conso.csv"))
        history = history_to_messages([
            {"role": "user", "text": "", "files": [sample_file()]},
            {"role": "assistant", "text": "Reçu."},
        ])
        self.assertIn("01/12;12,5", history[0]["content"])

    def test_claude_content(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        try:
            pdf_path = tmp / "notice.pdf"
            pdf_path.write_bytes(make_pdf("Mode ECO"))
            pdf = sample_file(id="p1", name="notice.pdf", mime="application/pdf", kind="PDF", text="Mode ECO",
                              path=str(pdf_path), size=pdf_path.stat().st_size)
            blocks = claude_user_content("Résume", None, [pdf, sample_file()], {"p1": "file_A", "f1": "file_B"})
            self.assertEqual([b["type"] for b in blocks], ["document", "container_upload", "container_upload", "text"])
            self.assertEqual(blocks[0]["source"]["media_type"], "application/pdf")
            self.assertEqual(blocks[0]["title"], "notice.pdf")
            self.assertEqual([b["file_id"] for b in blocks[1:3]], ["file_A", "file_B"])
            text = blocks[-1]["text"]
            self.assertIn("(document fourni ci-dessus en entier)", text)  # PDF text not sent twice
            self.assertIn("01/12;12,5", text)
            self.assertIn("bac à sable", text)
            # Fallback: no native PDF, no sandbox copies, all as text.
            plain = claude_user_content("Résume", None, [pdf], None, native_pdf=False)
            self.assertEqual([b["type"] for b in plain], ["text"])
            self.assertIn("Mode ECO", plain[0]["text"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_cli_mentions(self) -> None:
        prompt = mention_files("Lis ça", [sample_file()], mention_prefix="@")
        self.assertIn("- conso.csv (CSV, 2 Ko) : @/data/a/conso.csv", prompt)
        self.assertIn("/data/a/.text.json", prompt)
        self.assertEqual(mention_files("Lis ça", None), "Lis ça")


if __name__ == "__main__":
    unittest.main()
