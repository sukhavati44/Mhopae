"""Synthetic exchange cases; no student information or external services."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import ocr_exchange as exchange


def expected():
    return dict(schema_version=exchange.SCHEMA, project_id='project-test', batch_id='batch-test',
                round_id='round-1', model='Hydrogen', items=[
                    dict(file_id='file-01', anonymous_id='SYNTH-01', page=1, item_id='1'),
                    dict(file_id='file-01', anonymous_id='SYNTH-01', page=1, item_id='2')])


def response():
    result = expected()
    result.update(actual_model='Synthetic Hydrogen fixture', complete=True)
    for item in result['items']:
        item.update(raw_text='합성 답안', effective_text='합성 답안', cancelled_text='',
                    continuation='', certainty='confirmed', answer_state='answered', bbox=[0.1, 0.1, 0.9, 0.3])
    return result


class ExchangeTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(exchange.validate_response(response(), expected()), [])

    def test_missing_duplicate_foreign(self):
        value = response()
        value['items'][1] = copy.deepcopy(value['items'][0])
        errors = exchange.validate_response(value, expected())
        self.assertTrue(any('duplicate' in e for e in errors))
        self.assertTrue(any('missing item' in e for e in errors))
        value['items'][1]['anonymous_id'] = 'SYNTH-FOREIGN'
        self.assertTrue(any('foreign' in e for e in exchange.validate_response(value, expected())))

    def test_envelope_truncation_and_type_errors(self):
        for field, bad in [('complete', False), ('complete', 1), ('actual_model', ''),
                           ('round_id', 'wrong'), ('schema_version', 'v0'), ('model', [])]:
            with self.subTest(field=field, bad=bad):
                value = response(); value[field] = bad
                self.assertTrue(exchange.validate_response(value, expected()))

    def test_unhashable_states_and_identifiers(self):
        for field in ['certainty', 'answer_state', 'file_id', 'anonymous_id', 'page', 'item_id']:
            for bad in [[], {}, None]:
                with self.subTest(field=field, bad=bad):
                    value = response(); value['items'][0][field] = bad
                    self.assertTrue(exchange.validate_response(value, expected()))
        value = expected(); value['model'] = {}
        self.assertTrue(exchange.validate_response(response(), value))

    def test_cancellation_and_blank_are_distinct(self):
        value = response(); item = value['items'][0]
        item.update(answer_state='cancelled', effective_text='', cancelled_text='합성 답안', continuation='뒷장')
        self.assertEqual(exchange.validate_response(value, expected()), [])
        item['answer_state'] = 'blank'
        self.assertTrue(exchange.validate_response(value, expected()))
        item.update(raw_text='', cancelled_text='')
        self.assertEqual(exchange.validate_response(value, expected()), [])
        item['effective_text'] = '남으면 안 됨'
        self.assertTrue(exchange.validate_response(value, expected()))

    def test_bbox(self):
        for bbox in [[0, 0, 2, 1], [0.5, 0.5, 0.1, 0.9], [True, 0, 1, 1],
                     [0, 0, float('nan'), 1], [0, 0, 1], {}, 'rectangle']:
            value = response(); value['items'][0]['bbox'] = bbox
            self.assertTrue(exchange.validate_response(value, expected()))
        value['items'][0]['bbox'] = None
        self.assertEqual(exchange.validate_response(value, expected()), [])

    def test_text_bounds(self):
        value = response(); value['items'][0]['raw_text'] = 'x' * (exchange.MAX_TEXT + 1)
        self.assertTrue(exchange.validate_response(value, expected()))
        value['items'][0]['raw_text'] = '\ud800'
        self.assertTrue(exchange.validate_response(value, expected()))

    def test_duplicate_import_revalidates_cached_verdict(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); raw = root / 'input.json'; out = root / 'imports'
            raw.write_text(json.dumps(response()), encoding='utf-8')
            first = exchange.import_response(raw, out, expected())
            record_path = Path(first['raw_path']).with_name('record.json')
            tampered = json.loads(record_path.read_text(encoding='utf-8'))
            tampered.update(valid=False, errors=['fabricated'], data={'items': []}, import_id='fake')
            record_path.write_text(json.dumps(tampered), encoding='utf-8')
            second = exchange.import_response(raw, out, expected())
            self.assertTrue(second['duplicate']); self.assertTrue(second['valid'])
            self.assertEqual(second['errors'], [])
            self.assertEqual(second['data'], response())
            self.assertEqual(second['import_id'], first['import_id'])
            self.assertEqual(len(list(out.glob('import-*'))), 1)
            self.assertEqual(Path(first['raw_path']).read_bytes(), raw.read_bytes())

    def test_invalid_cache_cannot_become_valid(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); raw = root / 'bad.json'; raw.write_bytes(b'{"items":[')
            first = exchange.import_response(raw, root/'imports', expected())
            path = Path(first['raw_path']).with_name('record.json')
            record = json.loads(path.read_text(encoding='utf-8'))
            record.update(valid=True, errors=[], data=response())
            path.write_text(json.dumps(record), encoding='utf-8')
            second = exchange.import_response(raw, root/'imports', expected())
            self.assertFalse(second['valid']); self.assertIsNone(second['data'])
            self.assertTrue(second['duplicate'])

    def test_malformed_json_preserved(self):
        examples = [b'{"items":[', b'{"a":1,"a":2}', b'{"x":NaN}',
                    b'{"x":Infinity}', b'{"x":1e309}', b'\xff\xfe', b'[]']
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for index, content in enumerate(examples):
                raw = root / f'bad{index}.json'; raw.write_bytes(content)
                record = exchange.import_response(raw, root/'imports', expected())
                self.assertFalse(record['valid'])
                self.assertEqual(Path(record['raw_path']).read_bytes(), content)

    def test_escaped_surrogate_is_rejected_but_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); raw = root/'input.json'
            value = response(); value['items'][0]['raw_text'] = '\ud800'
            raw.write_text(json.dumps(value, ensure_ascii=True), encoding='utf-8')
            record = exchange.import_response(raw, root/'imports', expected())
            self.assertFalse(record['valid'])
            self.assertEqual(Path(record['raw_path']).read_bytes(), raw.read_bytes())

    def test_new_revision_and_changed_expectation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); raw = root/'input.json'; out = root/'imports'
            raw.write_text(json.dumps(response()), encoding='utf-8')
            first = exchange.import_response(raw, out, expected())
            value = response(); value['items'][0]['effective_text'] = '수정된 합성 답안'
            raw.write_text(json.dumps(value), encoding='utf-8')
            second = exchange.import_response(raw, out, expected())
            self.assertEqual(second['previous_import_id'], first['import_id'])
            self.assertNotEqual(first['import_id'], second['import_id'])
            other = expected(); other['round_id'] = 'round-2'
            third = exchange.import_response(raw, out, other)
            self.assertFalse(third['valid']); self.assertFalse(third['duplicate'])
            self.assertIsNone(third['previous_import_id'])

    def test_comparison_separates_confidence(self):
        a = response(); b = copy.deepcopy(a)
        b['items'][0]['certainty'] = 'shape'
        b['items'][1]['effective_text'] = '다른 합성 답안'
        result = exchange.compare_responses(a, b)
        self.assertTrue(result[0]['confidence_only'])
        self.assertFalse(result[0]['content_conflict'])
        self.assertTrue(result[1]['content_conflict'])
        b['items'][0]['answer_state'] = 'unreadable'
        self.assertFalse(exchange.compare_responses(a, b)[0]['confidence_only'])

    def test_prompt_redacts_unrelated_metadata_and_selection(self):
        want = expected(); want['local_path'] = 'PRIVATE-PATH-MARKER'
        prompt = exchange.produce_model_prompt(want)
        self.assertNotIn('PRIVATE-PATH-MARKER', prompt)
        blind = exchange.produce_reread_prompt(want, [want['items'][0]])
        self.assertIn('독립 재판독', blind)
        disclosure = response(); disclosure['local_path'] = 'PRIVATE-PATH-MARKER'
        disclosure['items'][1]['raw_text'] = 'UNSELECTED-MARKER'
        shared = exchange.produce_reread_prompt(want, [want['items'][0]], [disclosure])
        self.assertIn('상호 결과 공개', shared)
        self.assertNotIn('PRIVATE-PATH-MARKER', shared)
        self.assertNotIn('UNSELECTED-MARKER', shared)
        with self.assertRaises(ValueError):
            exchange.produce_reread_prompt(want, [want['items'][0]] * 2)
        want['project_id'] = '../bad'
        with self.assertRaises(ValueError):
            exchange.produce_model_prompt(want)


if __name__ == '__main__':
    unittest.main()
