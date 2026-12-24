import hashlib
from pathlib import Path
import tempfile
import unittest
from fastapi.testclient import TestClient

from support_workbench.airline.api import create_app
from support_workbench.airline.context_runtime import mount_session_routes
from support_workbench.airline.contracts import Actor, AirlineError
from support_workbench.airline.session_hub import SessionHub, WORKFLOWS


class Service:
    workspace = 'demo'

    def session(self, actor):
        return dict(workspace=self.workspace, user_id=actor.user_id,
                    role='operator' if actor.user_id == 'operator' else 'traveler')


class SessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'hub.sqlite3'
        self.service = Service()
        self.tokens = {hashlib.sha256(x.encode()).hexdigest(): x for x in ('owner', 'other', 'operator')}
        app = create_app(self.service, self.tokens)
        mount_session_routes(app, session_hub=SessionHub(self.path, self.service))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.assertFalse(self.path.exists())
        self.client.headers['Authorization'] = 'Bearer owner'
        self.thread = self.client.post('/sessions', json={}).json()['thread_id']
        self.url = '/sessions/' + self.thread
        self.turn = dict(turn_id='a', workflow=WORKFLOWS[0], user_text='票规', slots={'cabin': 'economy'})

    def test_workflows_replay_conflict(self):
        for i, workflow in enumerate(WORKFLOWS):
            body = dict(self.turn, turn_id=str(i), workflow=workflow)
            response = self.client.post(self.url + '/turns', json=body)
            self.assertEqual(response.status_code, 200)
            if not i:
                first = response.json()
        replay = dict(self.turn, turn_id='0')
        self.assertEqual(self.client.post(self.url + '/turns', json=replay).json(), first)
        conflict = self.client.post(self.url + '/turns', json=dict(replay, user_text='changed'))
        self.assertEqual(conflict.status_code, 409)
        session = self.client.get(self.url).json()
        self.assertEqual(len(session['turns']), 4)
        self.assertEqual(session['active_workflow'], WORKFLOWS[-1])

    def test_isolation(self):
        for actor, status in [('other', 404), ('operator', 403)]:
            self.client.headers['Authorization'] = 'Bearer ' + actor
            self.assertEqual(self.client.get(self.url).status_code, status)
            self.assertEqual(self.client.post(self.url + '/turns', json=self.turn).status_code, status)
        self.assertEqual(self.client.post('/sessions', json={}).status_code, 403)
        self.service.workspace = 'other'
        self.client.headers['Authorization'] = 'Bearer owner'
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_restart_private_storage(self):
        turn = self.client.post(self.url + '/turns', json=self.turn).json()
        hub = SessionHub(self.path, self.service)
        self.assertEqual(hub.get(Actor('owner'), self.thread)['turns'], [turn])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        link = self.path.with_suffix('.link')
        link.symlink_to(self.path)
        with self.assertRaises(AirlineError):
            SessionHub(link, self.service).get(Actor('owner'), self.thread)
