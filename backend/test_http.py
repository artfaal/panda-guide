"""HTTP owns read-only recipes, renderer safety and SSR; CLI owns recovery.

Credible regressions: old write route retained, unsafe renderer, seed reapplied on
restart, lost revision/epoch on recovery. Fixtures model pre-existing family edits.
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

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / 'backend/server.py'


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
        env = dict(os.environ, PANDA_DB=str(self.db), PANDA_SITE=str(self.site),
                   PANDA_HOST='127.0.0.1', PANDA_PORT='0')
        env.pop('PANDA_ORIGIN', None)
        self.process = subprocess.Popen([sys.executable, str(SERVER), 'serve'], env=env,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        line = self.process.stdout.readline()
        match = re.search(r", (\d+)\)", line)
        if not match:
            error = self.process.stderr.read()
            self.stop()
            self.fail(f'Service failed to start without PANDA_ORIGIN: {line} {error}')
        self.port = int(match[1])

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=5)
        self.process.stdout.close()
        self.process.stderr.close()

    def request(self, method='GET', path='/panda/api/recipes/congee', payload=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        self.addCleanup(connection.close)
        body = json.dumps(payload).encode() if payload is not None else None
        connection.request(method, path, body=body,
                           headers={'Origin': 'https://family.example', 'Content-Type': 'application/json'})
        response = connection.getresponse()
        raw = response.read()
        result = json.loads(raw) if 'application/json' in response.getheader('Content-Type', '') and raw else raw.decode(errors='replace')
        return response.status, result, dict(response.getheaders())

    def current(self):
        status, recipe, headers = self.request()
        self.assertEqual(status, 200)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        return recipe

    def previous_edit(self, title='Семейный рецепт <новый>', body='## Приготовление\n\n1. Вода **180 мл**.\n2. Варите.'):
        # Existing recipe/history rows come from the removed editor, not a test-only API.
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO revisions SELECT * FROM recipes WHERE id='congee'")
            db.execute("UPDATE recipes SET title=?, body_markdown=?, version=version+1, updated_at=? WHERE id='congee'",
                       (title, body, '2026-10-20T12:34:56.123456+00:00'))
        return self.current()

    def snapshot(self, path=None):
        with closing(sqlite3.connect(path or self.db)) as db:
            return {
                'schema': db.execute('SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name').fetchall(),
                **{table: db.execute(f'SELECT * FROM {table} ORDER BY 1, 2').fetchall()
                   for table in ('recipes', 'revisions', 'metadata')},
            }

    def cli(self, *args, db=None, success=True):
        result = subprocess.run([sys.executable, str(SERVER), '--db', str(db or self.db), *map(str, args)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result

    def test_saved_recipes_ssr_and_restart_preserve_database(self):
        original = self.current()
        self.assertEqual(original['version'], 1)
        self.assertEqual(original['id'], 'congee')
        self.assertEqual(set(original), {'id', 'title', 'body_markdown', 'body_html', 'version', 'store_epoch', 'updated_at'})
        saved = self.previous_edit()
        before = self.snapshot()
        for path in ('/panda/', '/panda/index.html'):
            status, page, headers = self.request(path=path)
            self.assertEqual(status, 200)
            self.assertEqual(headers['Cache-Control'], 'no-store')
            labels = [text for attrs, text in DOM(page).anchors
                      if attrs.get('href') == '#congee' and attrs.get('class') != 'recipe-link']
            self.assertGreaterEqual(len(labels), 2)
            self.assertTrue(all(text == saved['title'] for text in labels), labels)
            self.assertIn('Семейный рецепт &lt;новый&gt;', page)
            self.assertIn('Вода <strong>180 мл</strong>', page)
        self.stop()
        self.start()
        self.assertEqual(self.current(), saved)
        self.assertEqual(self.snapshot(), before)
        seed = json.loads((ROOT / 'backend/seed.json').read_text())
        self.assertEqual(seed[0]['title'], original['title'])
        self.assertEqual(seed[0]['body_markdown'], original['body_markdown'])

    def test_http_is_read_only_and_preserves_existing_history(self):
        saved = self.previous_edit()
        before = self.snapshot()
        payload = {key: saved[key] for key in ('title', 'body_markdown', 'version', 'store_epoch')}
        payload['title'] = 'Запись больше недоступна'
        for method in ('PUT', 'POST', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS', 'TRACE'):
            with self.subTest(method=method):
                status, _, headers = self.request(method, payload=payload)
                self.assertEqual(status, 405)
                self.assertEqual(headers['Allow'], 'GET')
        for path in ('/panda/api/recipes/other-grains', '/panda/api/recipes/new',
                     '/panda/api/recipes/congee/anything', '/panda/api/recipes'):
            self.assertEqual(self.request(path=path)[0], 404)
            self.assertEqual(self.request('PUT', path, payload=payload)[0], 404)
        self.assertEqual(self.request(path='/panda/%2e%2e/backend/server.py')[0], 404)
        self.assertEqual(self.request(path='/panda/style.css')[0], 200)
        self.assertEqual(self.current(), saved)
        self.stop()
        self.start()
        self.assertEqual(self.current(), saved)
        self.assertEqual(self.snapshot(), before)

    def test_user_fragment_link_label_survives_ssr_navigation_updates(self):
        saved = self.previous_edit('Новое название', '[Внутренняя ссылка](#oatmeal)')
        self.assertEqual(saved['body_html'], '<p><a href="#oatmeal">Внутренняя ссылка</a></p>\n')
        status, page, _ = self.request(path='/panda/')
        self.assertEqual(status, 200)
        self.assertIn(saved['body_html'], page)
        labels = [text for attrs, text in DOM(page).anchors
                  if attrs.get('href') == '#congee' and attrs.get('class') != 'recipe-link']
        self.assertGreaterEqual(len(labels), 2)
        self.assertEqual(set(labels), {'Новое название'})

    def test_encoded_index_routes_cannot_serve_stale_template(self):
        saved = self.previous_edit('Актуальная общая правка', 'Обновлённый текст после сохранения.')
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

    def test_user_html_links_and_headings_are_safe_in_api_and_ssr(self):
        text = '# Own ID\n\n<script>alert(1)</script>\n\n</textarea><img src=x onerror=alert(1)>\n\n[Bad](javascript:alert(1)) [Data](data:text/html,a)\n\n![Image](https://evil.example/pixel)\n\n[Good](https://example.com/)'
        saved = self.previous_edit('<img onerror=alert(1)>', text)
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

    def test_backup_restore_preserves_recipes_history_and_rotates_epoch(self):
        saved = self.previous_edit()
        before = self.snapshot()
        backup = self.home / 'backup.sqlite3'
        self.cli('backup', backup)
        self.assertEqual(self.snapshot(backup), before)
        self.cli('backup', backup, success=False)
        self.cli('backup', self.db, success=False)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.snapshot(backup), before)
        restored_db = self.home / 'restored.sqlite3'
        self.cli('restore-backup', backup, restored_db)
        restored = self.snapshot(restored_db)
        self.assertEqual(restored['schema'], before['schema'])
        self.assertEqual(restored['recipes'], before['recipes'])
        self.assertEqual(restored['revisions'], before['revisions'])
        self.assertEqual(set(dict(restored['metadata'])), set(dict(before['metadata'])))
        self.assertNotEqual(dict(restored['metadata'])['store_epoch'], saved['store_epoch'])
        for key, value in before['metadata']:
            if key != 'store_epoch':
                self.assertEqual(dict(restored['metadata'])[key], value)
        self.cli('restore-backup', backup, restored_db, success=False)
        self.cli('restore-backup', backup, self.db, success=False)
        self.cli('restore-backup', backup, backup, success=False)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.snapshot(backup), before)
        self.assertEqual(self.snapshot(restored_db), restored)
        self.stop()
        self.db = restored_db
        self.start()
        self.assertEqual(self.current(), dict(saved, store_epoch=dict(restored['metadata'])['store_epoch']))
        self.assertEqual(self.snapshot(), restored)


if __name__ == '__main__':
    unittest.main(verbosity=2)
