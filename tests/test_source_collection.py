import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from research_app.source_collection import _public_address, _Text, collect_sources


class CollectionTests(unittest.TestCase):
    def test_fragment_variants_reuse_one_document_and_preserve_query(self):
        fetch = Mock(return_value={'text': 'Report'})
        results = [dict(result_rank=i, url=url, snippet='') for i, url in enumerate([
            'https://example.com/Report?id=1', 'https://EXAMPLE.com/Report?id=1#main',
            'https://example.com/Report?id=2'], 1)]
        assessments = [dict(result_rank=i, label='candidate_evidence') for i in range(1, 4)]
        sources = collect_sources(results, assessments, 'run', fetch=fetch)
        self.assertEqual(len(sources), 2)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(len(next(iter(sources.values()))['search_results']), 2)

    def test_links_are_preserved_and_failed_direct_fetch_is_not_repeated(self):
        parser = _Text()
        parser.feed('<a href="/report.pdf">Report</a>')
        self.assertEqual(parser.links, ['/report.pdf'])
        fetch = Mock(return_value=dict(text='Report index', links=['https://example.com/report.pdf']))
        sources = collect_sources(self.results, self.assessments, 'run', fetch=fetch)
        self.assertEqual(next(iter(sources.values()))['links'], ['https://example.com/report.pdf'])

    def test_pdf_parser_rejects_image_only_documents_and_extracts_text(self):
        from io import BytesIO
        from pypdf import PdfWriter
        from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
        from research_app.source_collection import pdf_text
        writer = PdfWriter()
        page = writer.add_blank_page(300, 300)
        output = BytesIO()
        writer.write(output)
        with self.assertRaisesRegex(ValueError, 'OCR'):
            pdf_text(output.getvalue())
        font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica')})
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
        stream = DecodedStreamObject()
        stream.set_data(b'BT /F1 12 Tf 20 250 Td (Official report age 47) Tj ET')
        page[NameObject('/Contents')] = stream
        output = BytesIO()
        writer.write(output)
        self.assertIn('Official report age 47', pdf_text(output.getvalue()))

    def setUp(self):
        self.results = [dict(result_rank=1, url='https://example.com/article', title='Report', snippet='Excerpt')]
        self.assessments = [dict(result_rank=1, label='candidate_evidence')]

    def test_full_text_is_saved_and_reused(self):
        fetch = Mock(return_value=dict(text='Full report.', raw_base64='abc', final_url='https://example.com/article'))
        with tempfile.TemporaryDirectory() as directory:
            sources = collect_sources(self.results, self.assessments, 'run', volume_path=directory, fetch=fetch)
            source = next(iter(sources.values()))
            self.assertEqual(source['text'], 'Full report.')
            self.assertEqual(source['evidence_kind'], 'source_text')
            self.assertEqual(source['retrieval_status'], 'retrieved')
            self.assertEqual(json.loads(Path(source['artifact_path']).read_text())['source'], source)
            again = collect_sources(self.results, self.assessments, 'other-run', existing_sources=sources, fetch=fetch)
            self.assertEqual(len(again), 1)
            self.assertEqual(again[source['source_id']]['search_results'], [
                {'search_run_id': 'run', 'result_rank': 1, 'search_result_id': None},
                {'search_run_id': 'other-run', 'result_rank': 1, 'search_result_id': None},
            ])
            self.assertEqual(len(sources[source['source_id']]['search_results']), 1)
            fetch.assert_called_once()

    def test_failure_keeps_explicit_excerpt(self):
        fetch = Mock(side_effect=ValueError('Unsupported PDF'))
        sources = collect_sources(self.results, self.assessments, 'run', fetch=fetch)
        source = next(iter(sources.values()))
        self.assertEqual(source['text'], 'Excerpt')
        self.assertEqual(source['evidence_kind'], 'search_excerpt')
        self.assertEqual(source['retrieval_status'], 'failed')
        self.assertEqual(source['retrieval_error'], 'Unsupported PDF')
        again = collect_sources(self.results, self.assessments, 'retry', existing_sources=sources, fetch=fetch)
        self.assertEqual(len(again), 1)
        fetch.assert_called_once()

    def test_triage_exclusions_are_not_fetched(self):
        fetch = Mock()
        self.assertEqual(collect_sources(self.results, [dict(result_rank=1, label='irrelevant')], 'run', fetch=fetch), {})
        fetch.assert_not_called()

    def test_fetches_overlap_with_bounded_host_concurrency_and_stable_order(self):
        from threading import Lock
        from time import sleep
        lock = Lock()
        active = 0
        peak = 0
        def fetch(url):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            sleep(.03)
            with lock:
                active -= 1
            return {'text': url}
        results = [dict(result_rank=i, url=f'https://example.com/{i}') for i in range(1, 7)]
        sources = collect_sources(results, [dict(result_rank=i, label='candidate_evidence') for i in range(1, 7)],
                                  'run', fetch=fetch)
        self.assertEqual(peak, 2)
        self.assertEqual([s['url'] for s in sources.values()], [r['url'] for r in results])

    def test_private_and_mixed_dns_are_rejected(self):
        for addresses in [['127.0.0.1'], ['8.8.8.8', '10.1.2.3'], ['::1']]:
            with self.subTest(addresses=addresses), patch('research_app.source_collection.socket.getaddrinfo',
                    return_value=[(2, 1, 6, '', (address, 443)) for address in addresses]):
                with self.assertRaises(ValueError):
                    _public_address('https://example.com')

    def test_credentials_and_non_web_schemes_rejected_before_dns(self):
        for url in ['file:///etc/passwd', 'https://name:pass@example.com', 'http://example.com:8080']:
            with self.subTest(url=url), self.assertRaises(ValueError):
                _public_address(url)

    def test_html_omits_script_and_retains_paragraphs(self):
        parser = _Text()
        parser.feed('<article><p>First &amp; second.</p><script>hidden()</script><p>Next.</p></article>')
        text = ''.join(parser.parts)
        self.assertIn('First & second.', text)
        self.assertIn('Next.', text)
        self.assertNotIn('hidden()', text)
