import os
import sys
from pathlib import Path
import unittest
os.environ['DATABASE_URL'] = 'sqlite:///:memory:'
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import app, db, ChainStep, Chain, ALLOWED_CATEGORIES

class CategoryTest(unittest.TestCase):
    def test_record_export_and_duplicate(self):
        client = app.test_client()
        client.get('/start')
        with app.app_context():
            self.assertEqual(ChainStep.query.count(), 0)
        data = dict(chain_id='new', step=1, uuid='test-uuid', race='Black', category=ALLOWED_CATEGORIES[2], consent=True)
        self.assertEqual(client.post('/api/chain/track', json={**data, 'consent': False}).status_code, 400)
        response = client.post('/api/chain/track', json=data)
        self.assertEqual(response.status_code, 200, response.get_json())
        cid = response.get_json()['chain_id']
        self.assertEqual(client.get('/api/chains').get_json()[0]['category'], data['category'])
        self.assertEqual(client.get('/api/chain/'+cid).get_json()['steps'][0]['race'], 'Black')
        self.assertEqual(client.post('/api/chain/track', json=data).status_code, 409)
        self.assertEqual(client.post('/api/reset').status_code, 403)
        with app.app_context():
            self.assertEqual(ChainStep.query.count(), 1)
            self.assertEqual(Chain.query.count(), 1)

if __name__ == '__main__': unittest.main()
