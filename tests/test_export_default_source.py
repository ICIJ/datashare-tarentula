import csv
import json
import os
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import responses
from click.testing import CliRunner

from tarentula.cli import cli
from tarentula.export_by_query import ExportByQuery

DATASHARE_URL = 'http://datashare.test'
ELASTICSEARCH_URL = 'http://elasticsearch.test'
PROJECT = 'test-project'
DOCUMENT_ONLY_FIELDS = ('contentType', 'contentLength', 'extractionDate', 'path')
NAMED_ENTITY_FIELDS = ('mention', 'mentionNorm', 'language', 'category')


def mock_search_responses(hits):
    responses.add(
        responses.POST,
        f'{ELASTICSEARCH_URL}/{PROJECT}/_count',
        json={'count': len(hits)},
    )
    responses.add(
        responses.POST,
        f'{ELASTICSEARCH_URL}/{PROJECT}/_search',
        json={'hits': {'hits': hits}},
    )
    if hits:
        responses.add(
            responses.POST,
            f'{ELASTICSEARCH_URL}/{PROJECT}/_search',
            json={'hits': {'hits': []}},
        )


def search_request_body():
    search_calls = [call for call in responses.calls if call.request.url.endswith('/_search')]
    return json.loads(search_calls[0].request.body)


def read_csv(path):
    with open(path, newline='') as csv_file:
        reader = csv.DictReader(csv_file)
        return reader.fieldnames, list(reader)


class TestExportDefaultSource(TestCase):
    """Verify type-dependent default `_source` fields in ExportByQuery and the CLI."""

    def make_export(self, output_file, **kwargs):
        return ExportByQuery(
            datashare_url=DATASHARE_URL,
            elasticsearch_url=ELASTICSEARCH_URL,
            datashare_project=PROJECT,
            output_file=output_file,
            progressbar=False,
            **kwargs,
        )

    def invoke_export(self, output_file, *extra_args):
        return CliRunner().invoke(
            cli,
            [
                'export-by-query',
                '--datashare-url', DATASHARE_URL,
                '--elasticsearch-url', ELASTICSEARCH_URL,
                '--datashare-project', PROJECT,
                '--no-progressbar',
                '--output-file', output_file,
                *extra_args,
            ],
        )

    @responses.activate
    def test_document_default_source_is_unchanged(self):
        mock_search_responses([{
            '_id': 'doc-1',
            '_routing': 'doc-1',
            '_source': {
                'contentType': 'application/pdf',
                'extractionDate': '2026-01-01T00:00:00.000Z',
                'path': '/inbox/report.pdf',
            },
        }])
        with TemporaryDirectory() as tmp:
            output_file = os.path.join(tmp, 'documents.csv')
            self.make_export(output_file).start()
            fields, rows = read_csv(output_file)

        self.assertEqual(search_request_body()['_source'], list(DOCUMENT_ONLY_FIELDS))
        self.assertEqual(
            fields,
            ['query', 'documentUrl', 'documentId', 'rootId', 'documentNumber', *DOCUMENT_ONLY_FIELDS],
        )
        self.assertEqual(rows[0]['contentType'], 'application/pdf')
        self.assertEqual(rows[0]['contentLength'], '0')
        self.assertEqual(rows[0]['extractionDate'], '2026-01-01T00:00:00.000Z')
        self.assertEqual(rows[0]['path'], '/inbox/report.pdf')

    @responses.activate
    def test_named_entity_default_source_uses_entity_fields(self):
        mock_search_responses([{
            '_id': 'ne-1',
            '_routing': 'doc-1',
            '_source': {
                'mention': 'John Doe',
                'mentionNorm': 'john doe',
                'language': 'en',
                'category': 'PERSON',
            },
        }])
        with TemporaryDirectory() as tmp:
            output_file = os.path.join(tmp, 'entities.csv')
            self.make_export(output_file, type='NamedEntity').start()
            fields, rows = read_csv(output_file)

        requested_source = search_request_body()['_source']
        self.assertEqual(requested_source, list(NAMED_ENTITY_FIELDS))
        for doc_field in DOCUMENT_ONLY_FIELDS:
            self.assertNotIn(doc_field, requested_source)
            self.assertNotIn(doc_field, fields)
        self.assertEqual(
            fields,
            ['query', 'documentUrl', 'documentId', 'rootId', 'documentNumber', *NAMED_ENTITY_FIELDS],
        )
        self.assertEqual(rows[0]['mention'], 'John Doe')
        self.assertEqual(rows[0]['mentionNorm'], 'john doe')
        self.assertEqual(rows[0]['language'], 'en')
        self.assertEqual(rows[0]['category'], 'PERSON')

    @responses.activate
    def test_duplicate_type_keeps_document_default_source(self):
        mock_search_responses([])
        with TemporaryDirectory() as tmp:
            output_file = os.path.join(tmp, 'duplicates.csv')
            self.make_export(output_file, type='Duplicate').start()

        self.assertEqual(search_request_body()['_source'], list(DOCUMENT_ONLY_FIELDS))

    @responses.activate
    def test_explicit_source_wins_for_named_entity(self):
        mock_search_responses([{
            '_id': 'ne-2',
            '_routing': 'doc-2',
            '_source': {'mention': 'Acme Corp'},
        }])
        with TemporaryDirectory() as tmp:
            output_file = os.path.join(tmp, 'entities.csv')
            self.make_export(output_file, type='NamedEntity', source='mention, category : UNKNOWN').start()
            fields, rows = read_csv(output_file)

        self.assertEqual(search_request_body()['_source'], ['mention', 'category'])
        self.assertEqual(
            fields,
            ['query', 'documentUrl', 'documentId', 'rootId', 'documentNumber', 'mention', 'category'],
        )
        self.assertEqual(rows[0]['mention'], 'Acme Corp')
        self.assertEqual(rows[0]['category'], 'UNKNOWN')

    @responses.activate
    def test_explicit_source_wins_for_document(self):
        mock_search_responses([{
            '_id': 'doc-2',
            '_routing': 'doc-2',
            '_source': {'path': '/a/b.txt', 'language': 'fr'},
        }])
        with TemporaryDirectory() as tmp:
            output_file = os.path.join(tmp, 'documents.csv')
            self.make_export(output_file, type='Document', source='path,language').start()
            fields, rows = read_csv(output_file)

        self.assertEqual(search_request_body()['_source'], ['path', 'language'])
        self.assertEqual(
            fields,
            ['query', 'documentUrl', 'documentId', 'rootId', 'documentNumber', 'path', 'language'],
        )
        self.assertEqual(rows[0]['path'], '/a/b.txt')
        self.assertEqual(rows[0]['language'], 'fr')

    @responses.activate
    def test_explicit_empty_source_is_not_overridden_by_default(self):
        mock_search_responses([{
            '_id': 'ne-3',
            '_routing': 'doc-3',
            '_source': {},
        }])
        with TemporaryDirectory() as tmp:
            output_file = os.path.join(tmp, 'entities.csv')
            self.make_export(output_file, type='NamedEntity', source='').start()
            fields, _ = read_csv(output_file)

        self.assertEqual(search_request_body()['_source'], [])
        self.assertEqual(fields, ['query', 'documentUrl', 'documentId', 'rootId', 'documentNumber'])

    def test_cli_named_entity_without_source_passes_none(self):
        with patch('tarentula.cli.ExportByQuery') as export_cls:
            result = CliRunner().invoke(cli, ['export-by-query', '--type', 'NamedEntity'])

        self.assertEqual(result.exit_code, 0, result.exception)
        export_cls.assert_called_once()
        kwargs = export_cls.call_args.kwargs
        self.assertEqual(kwargs['type'], 'NamedEntity')
        self.assertIsNone(kwargs['source'])
        export_cls.return_value.start.assert_called_once()

    @responses.activate
    def test_cli_named_entity_without_source_exports_entity_fields(self):
        mock_search_responses([{
            '_id': 'ne-10',
            '_routing': 'doc-10',
            '_source': {
                'mention': 'Jane Smith',
                'mentionNorm': 'jane smith',
                'language': 'en',
                'category': 'PERSON',
            },
        }])
        with TemporaryDirectory() as tmp:
            output_file = os.path.join(tmp, 'entities.csv')
            result = self.invoke_export(output_file, '--type', 'NamedEntity')
            self.assertEqual(result.exit_code, 0, result.exception)
            fields, rows = read_csv(output_file)

        body = search_request_body()
        self.assertIn({'match': {'type': 'NamedEntity'}}, body['query']['bool']['must'])
        self.assertEqual(body['_source'], list(NAMED_ENTITY_FIELDS))
        for doc_field in DOCUMENT_ONLY_FIELDS:
            self.assertNotIn(doc_field, fields)
        self.assertEqual(rows[0]['mention'], 'Jane Smith')
        self.assertEqual(rows[0]['mentionNorm'], 'jane smith')
        self.assertEqual(rows[0]['language'], 'en')
        self.assertEqual(rows[0]['category'], 'PERSON')

    @responses.activate
    def test_cli_document_without_source_exports_document_fields(self):
        mock_search_responses([])
        with TemporaryDirectory() as tmp:
            output_file = os.path.join(tmp, 'documents.csv')
            result = self.invoke_export(output_file)
            self.assertEqual(result.exit_code, 0, result.exception)

        body = search_request_body()
        self.assertIn({'match': {'type': 'Document'}}, body['query']['bool']['must'])
        self.assertEqual(body['_source'], list(DOCUMENT_ONLY_FIELDS))

    @responses.activate
    def test_cli_explicit_source_passes_through_for_named_entity(self):
        mock_search_responses([])
        with TemporaryDirectory() as tmp:
            output_file = os.path.join(tmp, 'entities.csv')
            result = self.invoke_export(output_file, '--type', 'NamedEntity', '--source', 'mention,category')
            self.assertEqual(result.exit_code, 0, result.exception)

        self.assertEqual(search_request_body()['_source'], ['mention', 'category'])

    @responses.activate
    def test_cli_explicit_source_passes_through_for_document(self):
        mock_search_responses([])
        with TemporaryDirectory() as tmp:
            output_file = os.path.join(tmp, 'documents.csv')
            result = self.invoke_export(output_file, '--type', 'Document', '--source', 'path,language')
            self.assertEqual(result.exit_code, 0, result.exception)

        self.assertEqual(search_request_body()['_source'], ['path', 'language'])

    def test_cli_help_describes_type_dependent_source_default(self):
        result = CliRunner().invoke(cli, ['export-by-query', '--help'])

        self.assertEqual(result.exit_code, 0, result.exception)
        normalized = ' '.join(result.output.split())
        unwrapped = normalized.replace(', ', ',')
        self.assertIn('--source TEXT', normalized)
        self.assertIn('Default depends on --type', normalized)
        self.assertIn('document fields', normalized)
        self.assertIn('named-entity fields', normalized)
        self.assertIn('mention,mentionNorm,language,category', unwrapped)
        self.assertIn('contentType,contentLength:0,extractionDate,path', unwrapped)
