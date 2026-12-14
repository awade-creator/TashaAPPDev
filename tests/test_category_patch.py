import os
import sys
from pathlib import Path
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch, Mock
import requests
os.environ['DATABASE_URL'] = 'sqlite:///:memory:'
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import app, db, ChainStep, Chain, ALLOWED_CATEGORIES, ALLOWED_RACES, participation_location

class CategoryTest(unittest.TestCase):
    def setUp(self):
        self.token_patch = patch.dict(os.environ, {'RESEARCH_EXPORT_TOKEN': 'test-only-token'})
        self.token_patch.start()
        self.addCleanup(self.token_patch.stop)
        self.auth = {'Authorization': 'Bearer test-only-token'}
        with app.app_context():
            ChainStep.query.delete()
            Chain.query.delete()
            db.session.commit()

    def test_record_export_and_duplicate(self):
        client = app.test_client()
        client.get('/start')
        with app.app_context():
            self.assertEqual(ChainStep.query.count(), 0)
        data = dict(chain_id='new', step=1, uuid='test-uuid', race='Black', category=ALLOWED_CATEGORIES[2], consent=True)
        self.assertEqual(client.post('/api/chain/track', json={**data, 'consent': False}).status_code, 400)
        self.assertEqual(client.post('/api/chain/track', json={**data, 'race': 'Prefer not to say'}).status_code, 400)
        response = client.post('/api/chain/track', json=data)
        self.assertEqual(response.status_code, 200, response.get_json())
        cid = response.get_json()['chain_id']
        self.assertEqual(client.get('/api/chains', headers=self.auth).get_json()[0]['category'], data['category'])
        self.assertEqual(client.get('/api/chain/'+cid, headers=self.auth).get_json()['steps'][0]['race'], 'Black')
        self.assertEqual(client.post('/api/chain/track', json=data).status_code, 409)
        self.assertEqual(client.post('/api/reset').status_code, 403)
        with app.app_context():
            self.assertEqual(ChainStep.query.count(), 1)
            self.assertEqual(Chain.query.count(), 1)

    def test_all_dropdown_values_and_fallback(self):
        for index, category in enumerate(ALLOWED_CATEGORIES):
            client = app.test_client()
            race = ALLOWED_RACES[index % len(ALLOWED_RACES)]
            response = client.post('/api/chain/track', json=dict(chain_id='new', uuid=f'test-{index}', race=race, category=category, consent=True))
            self.assertEqual(response.status_code, 200, response.get_json())
        with app.app_context():
            rows = ChainStep.query.order_by(ChainStep.id).all()
            self.assertEqual(len(rows), len(ALLOWED_CATEGORIES))
            for row, category in zip(rows, ALLOWED_CATEGORIES):
                self.assertEqual(row.category, category)
                self.assertEqual((row.lat, row.lon), (0.0, 0.0))
                self.assertEqual(row.geo_lookup_status, 'failed')
                self.assertIsNotNone(row.consent_at)

    def test_single_lookup_success_and_failure(self):
        with patch('app.requests.get') as get:
            get.return_value = Mock(status_code=200)
            get.return_value.json.return_value = dict(latitude=0, longitude=40, city='Test', region='Test', country_name='Test')
            self.assertEqual(participation_location('8.8.8.8')[:2], (0.0, 40.0))
            self.assertEqual(get.call_count, 1)
        with patch('app.requests.get', side_effect=requests.Timeout) as get:
            self.assertEqual(participation_location('8.8.8.8'), (0.0, 0.0, None, None, None, 'failed'))
            self.assertEqual(get.call_count, 1)
        with patch('app.requests.get') as get:
            get.return_value = Mock(status_code=200)
            get.return_value.json.return_value = dict(latitude=999, longitude=20)
            self.assertEqual(participation_location('8.8.8.8')[-1], 'failed')
            self.assertEqual(get.call_count, 1)

    def test_protected_full_export(self):
        client = app.test_client()
        self.assertEqual(client.post('/api/chain/track', json=dict(chain_id='new', uuid='export-test', race='Black', category=ALLOWED_CATEGORIES[0], consent=True)).status_code, 200)
        with patch.dict(os.environ, {'RESEARCH_EXPORT_TOKEN': 'test-only-token'}):
            self.assertEqual(client.get('/api/research/export').status_code, 401)
            self.assertEqual(client.get('/debug/geo').status_code, 401)
            response = client.get('/api/research/export', headers={'Authorization':'Bearer test-only-token'})
            self.assertEqual(response.status_code, 200)
            data = response.get_json()
            self.assertEqual(set(data['chain_steps'][0]), {c.name for c in ChainStep.__table__.columns} - {'data_quality_status'})
            self.assertEqual(data['research_incidents'][0]['ticket'], 'Tckt12132026')
            self.assertNotIn('ip', client.get('/api/chains', headers=self.auth).get_json()[0])

    def test_analytics_config_and_exclusion(self):
        with patch.dict(os.environ, {'GA_MEASUREMENT_ID':'G-TEST123'}):
            client = app.test_client()
            self.assertIn(b'G-TEST123', client.get('/').data)
            self.assertNotIn(b'G-TEST123', client.get('/chains').data)
            self.assertNotIn(b'G-TEST123', client.get('/api/chains', headers=self.auth).data)

    def test_reporting_quality_exclusion(self):
        client = app.test_client()
        with app.app_context():
            for i, (quality, source) in enumerate([
                ('submission_validated', 'participant_submission'),
                ('suspected_automatic', 'legacy'),
                ('legacy_unverified', 'legacy'),
                ('qa_test', 'controlled_test'),
                ('submission_validated', 'controlled_test')
            ]):
                db.session.add(ChainStep(chain_id=f'QUALITY{i}', step=1,
                    uuid=f'quality-{i}', device_id=f'device-{i}', ip='192.0.2.1',
                    race='Black', category=ALLOWED_CATEGORIES[0],
                    lat=35.0, lon=-78.0, geo_lookup_status='success',
                    record_source=source, data_quality_status=quality))
            db.session.commit()
        self.assertEqual(len(client.get('/api/chains', headers=self.auth).get_json()), 1)
        self.assertEqual(client.get('/api/hits').get_json()['total_steps'], 1)
        self.assertEqual(client.get('/api/hits').get_json()['unique_participants'], 1)
        self.assertEqual(client.get('/api/hits').get_json()['total_chains'], 1)
        self.assertEqual(client.get('/api/chain/summary', headers=self.auth).get_json()['total_steps_logged'], 1)
        self.assertEqual(client.get('/api/analytics/categories', headers=self.auth).get_json()['total_steps'], 1)
        self.assertEqual(client.get('/api/analytics/map', headers=self.auth).get_json()['total_located_steps'], 1)
        self.assertEqual(sum(x['count'] for x in client.get('/api/analytics/timeline', headers=self.auth).get_json()['races']), 1)
        self.assertEqual(client.get('/api/chain/QUALITY1', headers=self.auth).status_code, 404)
        recorded = client.get('/api/chains?scope=recorded', headers=self.auth).get_json()
        self.assertEqual(len(recorded), 3)
        self.assertEqual({row['data_quality_status'] for row in recorded}, {'submission_validated', 'suspected_automatic', 'legacy_unverified'})
        self.assertEqual(client.get('/api/chains?scope=recorded').status_code, 401)
        self.assertEqual(client.get('/api/chain/summary?scope=recorded', headers=self.auth).get_json()['total_steps_logged'], 3)
        self.assertEqual(client.get('/api/analytics/categories?scope=recorded', headers=self.auth).get_json()['total_steps'], 3)
        self.assertEqual(sum(x['count'] for x in client.get('/api/analytics/timeline?scope=recorded', headers=self.auth).get_json()['races']), 3)
        self.assertEqual(client.get('/api/chain/QUALITY1?scope=recorded', headers=self.auth).status_code, 200)
        self.assertEqual(client.get('/api/chain/QUALITY3?scope=recorded', headers=self.auth).status_code, 404)
        self.assertEqual(client.get('/api/hits?scope=recorded').get_json()['total_steps'], 1)
        with patch.dict(os.environ, {'RESEARCH_EXPORT_TOKEN': 'test-only-token'}):
            data = client.get('/api/research/export?scope=audit', headers={'Authorization':'Bearer test-only-token'}).get_json()
            self.assertEqual(len(data['chain_steps']), 5)

    def test_privacy_boundary(self):
        client = app.test_client()
        response = client.post('/api/chain/track', json=dict(chain_id='new', uuid='privacy-test', race='Black', category=ALLOWED_CATEGORIES[0], consent=True))
        self.assertEqual(response.status_code, 200)
        cid = response.get_json()['chain_id']
        for path in ['/api/chains', '/api/chain/summary', '/api/analytics/categories', '/api/analytics/map', '/api/analytics/timeline', '/api/research/export']:
            denied = client.get(path)
            self.assertEqual(denied.status_code, 401, path)
            self.assertEqual(denied.headers['Cache-Control'], 'no-store')
            self.assertEqual(client.get(path, headers=self.auth).status_code, 200, path)
        public = client.get('/api/chain/'+cid).get_json()
        self.assertEqual(public['steps'], [{'step': 1}])
        self.assertEqual(client.get('/api/chain/'+cid, headers=self.auth).get_json()['steps'][0]['race'], 'Black')
        self.assertEqual(client.post('/api/track', json={'race':'Black'}).status_code, 410)
        self.assertEqual(client.get('/api/hits').status_code, 200)

    def test_clean_download_order_and_scope(self):
        client = app.test_client()
        with app.app_context():
            for i, (quality, source, day) in enumerate([
                ('submission_validated', 'participant_submission', 1),
                ('suspected_automatic', 'legacy', 5),
                ('legacy_unverified', 'legacy', 3),
                ('qa_test', 'controlled_test', 6),
                ('submission_validated', 'participant_submission', 4),
            ]):
                db.session.add(ChainStep(chain_id=f'EXPORT{i}', step=1,
                    uuid=f'export-{i}', device_id=f'device-{i}', ip='192.0.2.1',
                    race='Black', category=ALLOWED_CATEGORIES[0],
                    record_source=source, data_quality_status=quality,
                    timestamp=datetime(2026, 1, day)))
            db.session.commit()
        expected = ['EXPORT3', 'EXPORT1', 'EXPORT4', 'EXPORT2', 'EXPORT0']
        csv_rows = client.get('/api/chains?scope=recorded&download=1', headers=self.auth).get_json()
        self.assertEqual([r['chain_id'] for r in csv_rows], expected)
        data = client.get('/api/research/export', headers=self.auth).get_json()
        self.assertEqual([r['chain_id'] for r in data['chain_steps']], expected)
        self.assertTrue(all('data_quality_status' not in r for r in csv_rows + data['chain_steps']))
        self.assertEqual(len(client.get('/api/chains?scope=recorded&download=1&chain_id=EXPORT1', headers=self.auth).get_json()), 1)
        self.assertEqual([r['chain_id'] for r in client.get('/api/research/export?scope=validated', headers=self.auth).get_json()['chain_steps']], ['EXPORT4', 'EXPORT0'])
        self.assertEqual([r['chain_id'] for r in client.get('/api/chains?scope=validated&download=1', headers=self.auth).get_json()], ['EXPORT4', 'EXPORT0'])
        self.assertEqual(client.get('/api/research/export?scope=audit').status_code, 401)
        audit = client.get('/api/research/export?scope=audit', headers=self.auth).get_json()
        self.assertEqual(len(audit['chain_steps']), 5)
        self.assertIn('suspected_automatic', {r['data_quality_status'] for r in audit['chain_steps']})
        self.assertEqual(client.get('/api/chain/summary?scope=recorded', headers=self.auth).get_json()['total_steps_logged'], 4)
        with app.app_context():
            self.assertEqual(ChainStep.query.count(), 5)

if __name__ == '__main__': unittest.main()
