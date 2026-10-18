"""HTTP owns API validation, renderer safety and CAS; subprocess CLI owns recovery.

Credible regressions: stale client overwrite, browser-origin bypass, unsafe renderer,
seed reapplied on restart, lost revision/epoch on recovery. No test-only service hooks.
"""
from contextlib import closing
import http.client
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / 'backend/server.py'
ORIGIN = 'https://family.example'


class DOM(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.tags, self.anchors, self.stack = [], [], []
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs))
        if tag == 'a':
            self.stack.append([attrs, ''])

    def handle_data(self, value):
        if self.stack:
            self.stack[-1][1] += value

    def handle_endtag(self, tag):
        if tag == 'a' and self.stack:
            self.anchors.append(self.stack.pop())


class HTTPContract(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.db = self.home / 'recipes.sqlite3'
        self.site = self.home / 'site'
        shutil.copytree(ROOT / 'site', self.site)
        self.start()
        self.addCleanup(self.stop)

    def start(self):
        env = dict(os.environ, PANDA_ORIGIN=ORIGIN, PANDA_DB=str(self.db),
                   PANDA_SITE=str(self.site), PANDA_HOST='127.0.0.1', PANDA_PORT='0')
        self.process = subprocess.Popen([sys.executable, str(SERVER), 'serve'], env=env,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        line = self.process.stdout.readline()
        match = re.search(r", (\d+)\)", line)
        if not match:
            self.fail(f'Service failed to start: {line} {self.process.stderr.read()}')
        self.port = int(match[1])

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=5)
        self.process.stdout.close()
        self.process.stderr.close()

    def request(self, method='GET', path='/panda/api/recipes/congee', payload=None,
                body=None, headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        self.addCleanup(connection.close)
        if payload is not None:
            body = json.dumps(payload).encode()
        connection.request(method, path, body=body,
                           headers=headers if headers is not None else {'Origin': ORIGIN, 'Content-Type': 'application/json'})
        response = connection.getresponse()
        raw = response.read()
        result = json.loads(raw) if 'application/json' in response.getheader('Content-Type', '') and raw else raw.decode(errors='replace')
        return response.status, result, dict(response.getheaders())

    def current(self):
        status, recipe, headers = self.request()
        self.assertEqual(status, 200)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        return recipe

    def payload(self, current=None, **updates):
        current = current or self.current()
        result = {key: current[key] for key in ('title', 'body_markdown', 'version', 'store_epoch')}
        result.update(updates)
        return result

    def cli(self, *args, db=None, success=True):
        result = subprocess.run([sys.executable, str(SERVER), '--db', str(db or self.db), *map(str, args)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result

    def test_two_clients_save_ssr_conflict_and_cancel(self):
        client_a, client_b = self.current(), self.current()
        self.assertEqual(client_a['version'], 1)
        self.assertEqual(client_a['id'], 'congee')
        self.assertEqual(set(client_a), {'id', 'title', 'body_markdown', 'body_html', 'version', 'store_epoch', 'updated_at'})
        # An edit cancelled before PUT is only a client draft; reading cannot mutate.
        draft = self.payload(client_a, title='Отменённое название')
        self.assertNotEqual(draft['title'], self.current()['title'])
        saved_status, saved, _ = self.request('PUT', payload=self.payload(client_a, title='Семейный рецепт <новый>', body_markdown='## Приготовление\n\n1. Вода **180 мл**.\n2. Варите.'))
        self.assertEqual(saved_status, 200)
        self.assertEqual(saved['version'], 2)
        self.assertEqual(saved['store_epoch'], client_a['store_epoch'])
        self.assertEqual(self.current(), saved)
        status, error, _ = self.request('PUT', payload=self.payload(client_b, title='Устаревший клиент'))
        self.assertEqual(status, 409)
        self.assertEqual(set(error), {'error', 'message'})
        self.assertEqual(self.current(), saved)
        for path in ('/panda/', '/panda/index.html'):
            status, page, headers = self.request(path=path)
            self.assertEqual(status, 200)
            self.assertEqual(headers['Cache-Control'], 'no-store')
            dom = DOM(page)
            labels = [text for attrs, text in dom.anchors if attrs.get('href') == '#congee' and attrs.get('class') != 'recipe-link']
            self.assertGreaterEqual(len(labels), 2)
            self.assertTrue(all(text == saved['title'] for text in labels), labels)
            self.assertIn('Семейный рецепт &lt;новый&gt;', page)
            self.assertIn('Вода <strong>180 мл</strong>', page)
        self.stop()
        self.start()
        self.assertEqual(self.current(), saved)
        # The committed seed stays unchanged when the database is edited or restarted.
        seed = json.loads((ROOT / 'backend/seed.json').read_text())
        self.assertEqual(seed[0]['title'], client_a['title'])
        self.assertEqual(seed[0]['body_markdown'], client_a['body_markdown'])

    def test_user_fragment_link_label_survives_ssr_navigation_updates(self):
        status, saved, _ = self.request('PUT', payload=self.payload(
            title='Новое название', body_markdown='[Внутренняя ссылка](#oatmeal)'))
        self.assertEqual(status, 200)
        self.assertEqual(saved['body_html'], '<p><a href="#oatmeal">Внутренняя ссылка</a></p>\n')
        status, page, _ = self.request(path='/panda/')
        self.assertEqual(status, 200)
        self.assertIn(saved['body_html'], page)
        labels = [text for attrs, text in DOM(page).anchors
                  if attrs.get('href') == '#congee' and attrs.get('class') != 'recipe-link']
        self.assertGreaterEqual(len(labels), 2)
        self.assertEqual(set(labels), {'Новое название'})

    def test_encoded_index_routes_cannot_serve_stale_template(self):
        status, saved, _ = self.request('PUT', payload=self.payload(
            title='Актуальная общая правка', body_markdown='Обновлённый текст после сохранения.'))
        self.assertEqual(status, 200)
        for path in ('/panda/%69ndex.html', '/panda/index%2ehtml'):
            with self.subTest(path=path):
                status, page, headers = self.request(path=path)
                self.assertEqual(status, 200)
                self.assertEqual(headers['Cache-Control'], 'no-store')
                self.assertIn(saved['body_html'], page)
                self.assertIn(saved['title'], page)
        for path in ('/panda/%2569ndex.html', '/panda/index%252ehtml',
                     '/panda/./index.html', '/panda/assets/../index.html'):
            with self.subTest(path=path):
                self.assertEqual(self.request(path=path)[0], 404)

    def test_oversized_decimal_content_length_is_bounded_before_conversion(self):
        before = self.current()
        status, error, _ = self.request('PUT', body=b'{}', headers={
            'Origin': ORIGIN, 'Content-Type': 'application/json', 'Content-Length': '9' * 4400})
        self.assertEqual(status, 413)
        self.assertEqual(error['error'], 'payload_too_large')
        self.assertEqual(self.current(), before)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM revisions').fetchone()[0], 0)

    def test_deep_json_gets_validation_error_without_mutation(self):
        before = self.current()
        raw = (b'{"title":' + b'[' * 16000 + b'0' + b']' * 16000
               + b',"body_markdown":"x","version":1,"store_epoch":"'
               + before['store_epoch'].encode() + b'"}')
        self.assertLess(len(raw), 65536)
        status, error, _ = self.request('PUT', body=raw)
        self.assertEqual(status, 400)
        self.assertEqual(error['error'], 'invalid_request')
        self.assertEqual(self.current(), before)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM revisions').fetchone()[0], 0)

    def test_validation_and_browser_boundary_do_not_write(self):
        before = self.current()
        invalid = [dict(title=''), dict(title=' '), dict(title='x' * 121), dict(body_markdown=''),
                   dict(body_markdown='x' * 12001), dict(version=True), dict(version=0),
                   dict(version=1.5), dict(store_epoch='wrong'), dict(extra='field'), dict(title=22),
                   dict(title='\ud800'), dict(body_markdown='\udfff')]
        for updates in invalid:
            with self.subTest(updates=str(updates)[:80]):
                status, error, _ = self.request('PUT', payload=self.payload(before, **updates))
                self.assertEqual(status, 400)
                self.assertEqual(set(error), {'error', 'message'})
        duplicate = (json.dumps(self.payload(before))[:-1] + ', \"title\": \"duplicate\"}').encode()
        for raw in (b'{', b'[]', b'null', duplicate, b'\xff'):
            self.assertEqual(self.request('PUT', body=raw)[0], 400)
        for origin in (None, 'https://evil.example', 'null', ORIGIN + '/'):
            headers = {'Content-Type': 'application/json'}
            if origin is not None:
                headers['Origin'] = origin
            self.assertEqual(self.request('PUT', payload=self.payload(before), headers=headers)[0], 403)
        self.assertEqual(self.request('PUT', payload=self.payload(before), headers={'Origin': ORIGIN, 'Content-Type': 'text/plain'})[0], 415)
        self.assertEqual(self.request('PUT', body=b' ' * (65536 + 1))[0], 413)
        self.assertEqual(self.request('PUT', payload=self.payload(before, store_epoch=str(uuid4())))[0], 409)
        for path in ('/panda/api/recipes/other-grains', '/panda/api/recipes/new', '/panda/api/recipes/congee/anything', '/panda/api/recipes'):
            self.assertEqual(self.request(path=path)[0], 404)
            self.assertEqual(self.request('PUT', path, payload=self.payload(before))[0], 404)
        for method in ('POST', 'DELETE', 'PATCH', 'OPTIONS', 'TRACE'):
            self.assertEqual(self.request(method)[0], 405)
        self.assertEqual(self.current(), before)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM revisions').fetchone()[0], 0)
        self.assertEqual(self.request(path='/panda/%2e%2e/backend/server.py')[0], 404)
        self.assertEqual(self.request(path='/panda/style.css')[0], 200)

    def test_user_html_links_and_headings_are_safe_in_api_and_ssr(self):
        text = '# Own ID\n\n<script>alert(1)</script>\n\n</textarea><img src=x onerror=alert(1)>\n\n[Bad](javascript:alert(1)) [Data](data:text/html,a)\n\n![Image](https://evil.example/pixel)\n\n[Good](https://example.com/)'
        status, saved, _ = self.request('PUT', payload=self.payload(title='<img onerror=alert(1)>', body_markdown=text))
        self.assertEqual(status, 200)
        body = DOM(saved['body_html'])
        self.assertFalse(any(tag in ('img', 'script', 'textarea', 'h1', 'h2', 'h3') for tag, _ in body.tags))
        self.assertTrue(any(tag == 'h4' for tag, _ in body.tags))
        self.assertFalse(any('id' in attrs or any(key.startswith('on') for key in attrs) for _, attrs in body.tags))
        links = [attrs['href'] for attrs, _ in body.anchors]
        self.assertEqual(links, ['https://evil.example/pixel', 'https://example.com/'])
        status, page, _ = self.request(path='/panda/')
        self.assertEqual(status, 200)
        self.assertIn(saved['body_html'], page)
        self.assertIn('&lt;img onerror=alert(1)&gt;', page)
        self.assertNotIn('<img onerror=alert(1)>', page)

    def test_history_backup_recipe_restore_and_snapshot_epoch(self):
        original = self.current()
        snapshot = self.home / 'before.sqlite3'
        self.cli('backup', snapshot)
        current = original
        for number in range(22):
            status, current, _ = self.request('PUT', payload=self.payload(current, title=f'Правка {number + 1}'))
            self.assertEqual(status, 200)
        self.assertEqual(current['version'], 23)
        with closing(sqlite3.connect(self.db)) as db:
            versions = [r[0] for r in db.execute("SELECT version FROM revisions WHERE id='congee' ORDER BY version")]
        self.assertEqual(versions, list(range(3, 23)))
        self.cli('restore-recipe', 'congee', 3, '--expected-version', 22, '--expected-epoch', current['store_epoch'], success=False)
        self.assertEqual(self.current(), current)
        self.cli('restore-recipe', 'congee', 3, '--expected-version', 23, '--expected-epoch', current['store_epoch'])
        restored_recipe = self.current()
        self.assertEqual(restored_recipe['version'], 24)
        self.assertEqual(restored_recipe['title'], 'Правка 2')
        self.assertEqual(restored_recipe['body_markdown'], original['body_markdown'])
        restored_db = self.home / 'restored.sqlite3'
        self.cli('restore-backup', snapshot, restored_db)
        self.cli('restore-backup', snapshot, restored_db, success=False)
        self.cli('backup', snapshot, success=False)
        self.stop()
        self.db = restored_db
        self.start()
        snapshot_state = self.current()
        self.assertEqual(snapshot_state['version'], original['version'])
        self.assertEqual(snapshot_state['title'], original['title'])
        self.assertNotEqual(snapshot_state['store_epoch'], original['store_epoch'])
        # Snapshot ABA: even same numerical version cannot let pre-restore clients write.
        self.assertEqual(self.request('PUT', payload=self.payload(original, title='Old generation'))[0], 409)
        self.assertEqual(self.current(), snapshot_state)
        self.assertEqual(self.request('PUT', payload=self.payload(snapshot_state, title='New generation'))[0], 200)


if __name__ == '__main__':
    unittest.main(verbosity=2)
