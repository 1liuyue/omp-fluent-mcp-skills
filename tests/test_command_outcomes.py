"""Command promises are independent of incidental fields in the JSON envelope."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from omp_fluent_mcp.cli import main
from omp_platform.store import sha256_file


def cli(*args):
    stream = io.StringIO()
    with redirect_stdout(stream):
        code = main(list(map(str, args)))
    return code, json.loads(stream.getvalue())


class ResearchBundle(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.report = self.root / 'research-report.md'
        self.report.write_text('# Independent review\n', encoding='utf-8')
        self.files = {self.report.name: sha256_file(self.report)}
        self.formats = []

    def verify(self, *args):
        (self.root / 'research-manifest.json').write_text(json.dumps(dict(files=self.files, formats=self.formats)))
        return cli('research-report', '--verify', '--out', self.root, *args)

    def test_changed_report_fails_despite_returning_file_inventory(self):
        self.assertEqual(self.verify()[0], 0)
        self.report.write_text('revised')
        code, data = self.verify()
        self.assertEqual(data['files'], self.files)
        self.assertEqual(data['verdict'], 'FAIL')
        self.assertIn('research-report.md:sha256_mismatch', data['errors'])
        self.assertNotEqual(code, 0)

    def test_explicit_content_errors_cannot_be_cleared_by_a_success_label(self):
        for audit in (dict(verdict='EVIDENCE-COMPLETE', errors=['caption_mismatch']),
                      dict(verdict='FAIL', errors=[]), {}):
            with self.subTest(audit=audit):
                data = dict(files=self.files, formats=[], audit=audit)
                (self.root / 'research-manifest.json').write_text(json.dumps(data))
                code, result = cli('research-report', '--verify', '--out', self.root)
                self.assertNotEqual(code, 0)
                self.assertEqual(result['verdict'], 'FAIL')
                self.assertEqual(result['files'], self.files)
                self.assertIn('content_audit_failed', result['errors'])
                self.assertFalse(result['command_outcome']['met'])

    def test_format_must_be_generated_registered_and_valid(self):
        self.assertNotEqual(self.verify('--format', 'docx')[0], 0)
        self.formats.append('docx')
        self.assertNotEqual(self.verify('--format', 'docx')[0], 0)
        path = self.root / 'research-report.docx'
        path.write_bytes(b'not an OpenXML document')
        self.files[path.name] = sha256_file(path)
        code, data = self.verify()
        self.assertNotEqual(code, 0)
        self.assertTrue(any('openxml_invalid' in e for e in data['errors']))

    def test_inventory_requires_base_report_and_actual_files(self):
        self.report.unlink()
        code, data = self.verify()
        self.assertNotEqual(code, 0)
        self.assertIn('missing', str(data))
        self.files.clear()
        self.assertNotEqual(self.verify()[0], 0)
        other = self.root / 'extra.md'
        other.write_text('extra')
        self.files[other.name] = sha256_file(other)
        self.assertNotEqual(self.verify()[0], 0)

    def test_well_formed_xml_that_is_not_a_word_document_is_not_a_report(self):
        import zipfile
        path = self.root / 'research-report.docx'
        self.formats = ['docx']
        with zipfile.ZipFile(path, 'w') as archive:
            archive.writestr('word/document.xml', '<not_a_document/>')
        self.files[path.name] = sha256_file(path)
        code, result = self.verify('--format', 'docx')
        self.assertNotEqual(code, 0)
        self.assertFalse(result['command_outcome']['met'])
        self.assertEqual(result['verdict'], 'FAIL')
        self.assertEqual(result['files'], self.files)

    def test_empty_markdown_is_not_a_verified_report_even_with_matching_hash(self):
        self.report.write_text('  ')
        self.files[self.report.name] = sha256_file(self.report)
        self.assertNotEqual(self.verify()[0], 0)
