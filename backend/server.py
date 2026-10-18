"""Family recipe store. Run `python server.py --help` for service and recovery commands."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from functools import partial
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import sqlite3
import sys
from urllib.parse import unquote, urlsplit
from uuid import UUID, uuid4

from markdown_it import MarkdownIt

IDS = ('congee', 'oatmeal', 'sushi', 'rice-pudding', 'brownie', 'druzhba',
       'millet-porridge', 'buckwheat', 'pea-puree')
MARKDOWN = MarkdownIt('js-default', {'html': False}).disable('image')
MAX_REQUEST = 64 * 1024


def render_markdown(source):
    tokens = MARKDOWN.parse(source)
    for token in tokens:
        if token.type in ('heading_open', 'heading_close'):
            token.tag = f'h{max(4, int(token.tag[1:]))}'
    return MARKDOWN.renderer.render(tokens, MARKDOWN.options, {})


def now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


class Conflict(Exception):
    pass


class Store:
    def __init__(self, path, seed):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Schema creation and initial seed share one transaction; restart never reapplies seed.
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS recipes (id TEXT PRIMARY KEY, title TEXT NOT NULL, body_markdown TEXT NOT NULL, version INTEGER NOT NULL, updated_at TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS revisions (id TEXT NOT NULL, title TEXT NOT NULL, body_markdown TEXT NOT NULL, version INTEGER NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY(id, version))')
            if not db.execute("SELECT value FROM metadata WHERE key='store_epoch'").fetchone():
                recipes = json.loads(Path(seed).read_text())
                if {r['id'] for r in recipes} != set(IDS) or len(recipes) != len(IDS):
                    raise ValueError('Seed must contain the nine fixed recipes')
                db.execute("INSERT INTO metadata VALUES ('store_epoch', ?)", (str(uuid4()),))
                db.executemany('INSERT INTO recipes VALUES (?, ?, ?, 1, ?)',
                               [(r['id'], r['title'], r['body_markdown'], now()) for r in recipes])

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def epoch(db):
        return db.execute("SELECT value FROM metadata WHERE key='store_epoch'").fetchone()[0]

    @staticmethod
    def public(row, epoch):
        result = dict(row)
        result['store_epoch'] = epoch
        result['body_html'] = render_markdown(result['body_markdown'])
        return result

    def read_all(self):
        with closing(self.connect()) as db, db:
            db.execute('BEGIN')
            epoch = self.epoch(db)
            return {row['id']: self.public(row, epoch) for row in db.execute('SELECT * FROM recipes')}

    def read(self, recipe_id):
        return self.read_all()[recipe_id]

    def save(self, recipe_id, title, body, version, epoch):
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT * FROM recipes WHERE id=?', (recipe_id,)).fetchone()
            if current['version'] != version or self.epoch(db) != epoch:
                raise Conflict()
            db.execute('INSERT INTO revisions SELECT * FROM recipes WHERE id=?', (recipe_id,))
            db.execute('UPDATE recipes SET title=?, body_markdown=?, version=version+1, updated_at=? WHERE id=?',
                       (title, body, now(), recipe_id))
            db.execute('DELETE FROM revisions WHERE id=? AND version NOT IN (SELECT version FROM revisions WHERE id=? ORDER BY version DESC LIMIT 20)', (recipe_id, recipe_id))
            row = db.execute('SELECT * FROM recipes WHERE id=?', (recipe_id,)).fetchone()
            return self.public(row, epoch)

    def backup(self, target):
        target = Path(target)
        # Exclusive creation avoids overwriting an existing backup or the live DB.
        with target.open('xb'):
            pass
        with closing(self.connect()) as source, closing(sqlite3.connect(target)) as destination:
            source.backup(destination)

    def restore_recipe(self, recipe_id, old_version, expected_version, expected_epoch):
        with closing(self.connect()) as db:
            row = db.execute('SELECT * FROM revisions WHERE id=? AND version=?', (recipe_id, old_version)).fetchone()
        if not row:
            raise ValueError('Requested revision is not retained')
        return self.save(recipe_id, row['title'], row['body_markdown'], expected_version, expected_epoch)


def restore_backup(source, target):
    source, target = Path(source).resolve(), Path(target).resolve()
    if not source.is_file():
        raise ValueError('Backup does not exist')
    with target.open('xb'):
        pass
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as original, closing(sqlite3.connect(target)) as restored:
        original.backup(restored)
        if restored.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('Backup integrity check failed')
        if {r[0] for r in restored.execute('SELECT id FROM recipes')} != set(IDS):
            raise ValueError('Backup has unexpected recipe IDs')
        with restored:
            restored.execute("UPDATE metadata SET value=? WHERE key='store_epoch'", (str(uuid4()),))


def render_page(template, recipes):
    # Update only trusted navigation; user Markdown link labels are recipe content.
    def replace_link(match):
        return match[1] + html.escape(recipes[match[2]]['title']) + match[3]
    def replace_navigation(match):
        return re.sub(r'(<a\b[^>]*href="#(' + '|'.join(IDS) + r')"[^>]*>).*?(</a>)',
                      replace_link, match[0], flags=re.S)
    template = re.sub(r'<nav\b[^>]*>.*?</nav>|<ul\b[^>]*class="recipe-links"[^>]*>.*?</ul>',
                      replace_navigation, template, flags=re.S)
    # The scaffold is trusted repository HTML; user text is escaped/rendered separately.
    for recipe_id, recipe in recipes.items():
        section_pattern = r'(<section\b[^>]*\bid="' + recipe_id + r'"[^>]*>)(.*?)(</section>)'
        def replace_section(match):
            content = re.sub(r'(<h3\b[^>]*>).*?(</h3>)',
                             lambda m: m[1] + html.escape(recipe['title']) + m[2], match[2], count=1, flags=re.S)
            content, count = re.subn(r'(<div\b[^>]*class="recipe-body"[^>]*>).*?(</div>)',
                                     lambda m: m[1] + recipe['body_html'] + m[2], content, count=1, flags=re.S)
            if count != 1:
                raise ValueError(f'Missing recipe-body scaffold: {recipe_id}')
            return match[1] + content + match[3]
        template, count = re.subn(section_pattern, replace_section, template, count=1, flags=re.S)
        if count != 1:
            raise ValueError(f'Missing recipe scaffold: {recipe_id}')
    return template


class Handler(BaseHTTPRequestHandler):
    server_version = 'Panda'

    def __init__(self, *args, store, site, origin, **kwargs):
        self.store, self.site, self.origin = store, Path(site).resolve(), origin
        super().__init__(*args, **kwargs)

    def send(self, status, body, content_type='application/json; charset=utf-8'):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if status == 405:
            self.send_header('Allow', 'GET, PUT' if self.path.startswith('/panda/api/') else 'GET')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        if code == 501:
            return self.error(405, 'method_not_allowed', 'Этот метод не поддерживается.')
        super().send_error(code, message, explain)

    def error(self, status, code, message):
        self.send(status, {'error': code, 'message': message})

    def route(self):
        path = unquote(urlsplit(self.path).path)
        if path.startswith('/panda/api/'):
            match = re.fullmatch(r'/panda/api/recipes/([^/]+)', path)
            if not match or match[1] not in IDS:
                self.error(404, 'not_found', 'Рецепт не найден.')
            elif self.command not in ('GET', 'PUT'):
                self.error(405, 'method_not_allowed', 'Этот метод не поддерживается.')
            elif self.command == 'GET':
                self.send(200, self.store.read(match[1]))
            else:
                self.save_recipe(match[1])
        elif self.command != 'GET':
            self.error(405, 'method_not_allowed', 'Этот метод не поддерживается.')
        elif path in ('/panda/', '/panda/index.html'):
            template = (self.site / 'index.html').read_text()
            self.send(200, render_page(template, self.store.read_all()), 'text/html; charset=utf-8')
        elif path.startswith('/panda/'):
            target = (self.site / path[len('/panda/'):]).resolve()
            if (not target.is_relative_to(self.site) or not target.is_file()
                    or target.name.startswith('.') or target == self.site / 'index.html'):
                self.error(404, 'not_found', 'Файл не найден.')
            else:
                self.send(200, target.read_bytes(), mimetypes.guess_type(target)[0] or 'application/octet-stream')
        else:
            self.error(404, 'not_found', 'Страница не найдена.')

    def save_recipe(self, recipe_id):
        if self.headers.get_all('Origin') != [self.origin]:
            return self.error(403, 'forbidden_origin', 'Сохранение с этого адреса не разрешено.')
        content_type = self.headers.get_all('Content-Type') or []
        if len(content_type) != 1 or content_type[0].split(';')[0].strip().lower() != 'application/json':
            return self.error(415, 'unsupported_media_type', 'Ожидается application/json.')
        lengths = self.headers.get_all('Content-Length') or []
        if len(lengths) != 1 or not re.fullmatch(r'[0-9]+', lengths[0]) or self.headers.get('Transfer-Encoding'):
            return self.error(400, 'invalid_request', 'Нужна корректная длина тела запроса.')
        decimal_length = lengths[0].lstrip('0') or '0'
        maximum = str(MAX_REQUEST)
        if (len(decimal_length) > len(maximum)
                or len(decimal_length) == len(maximum) and decimal_length > maximum):
            return self.error(413, 'payload_too_large', 'Запрос превышает 64 КиБ.')
        length = int(decimal_length)
        try:
            def unique(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError('Duplicate field')
                    result[key] = value
                return result
            payload = json.loads(self.rfile.read(length), object_pairs_hook=unique,
                                 parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Invalid constant')))
            if not isinstance(payload, dict) or set(payload) != {'title', 'body_markdown', 'version', 'store_epoch'}:
                raise ValueError('Fields')
            title, body, version, epoch = (payload[k] for k in ('title', 'body_markdown', 'version', 'store_epoch'))
            if not isinstance(title, str) or not title.strip() or not 1 <= len(title) <= 120:
                raise ValueError('Title')
            if not isinstance(body, str) or not body.strip() or not 1 <= len(body) <= 12000:
                raise ValueError('Body')
            title.encode('utf-8')
            body.encode('utf-8')
            if type(version) is not int or version < 1:
                raise ValueError('Version')
            if not isinstance(epoch, str) or str(UUID(epoch)) != epoch:
                raise ValueError('Epoch')
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return self.error(400, 'invalid_request', 'Проверьте название, текст и версию рецепта.')
        try:
            saved = self.store.save(recipe_id, title, body, version, epoch)
        except Conflict:
            return self.error(409, 'conflict', 'Версия рецепта изменилась. Черновик сохранён в редакторе; обновите рецепт перед повторным сохранением.')
        self.send(200, saved)

    def dispatch(self):
        self.connection.settimeout(15)
        try:
            self.route()
        except (sqlite3.Error, OSError, ValueError):
            self.log_error('Request failed: %s', sys.exc_info()[1])
            self.error(503, 'unavailable', 'Сервис временно недоступен. Попробуйте ещё раз.')

    do_GET = do_PUT = do_POST = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = dispatch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=Path(os.environ.get('PANDA_DB', '/data/panda.sqlite3')))
    parser.add_argument('--seed', type=Path, default=Path(__file__).with_name('seed.json'))
    commands = parser.add_subparsers(dest='command')
    commands.add_parser('serve')
    backup = commands.add_parser('backup')
    backup.add_argument('target', type=Path)
    restore = commands.add_parser('restore-backup')
    restore.add_argument('source', type=Path)
    restore.add_argument('target', type=Path)
    recipe = commands.add_parser('restore-recipe')
    recipe.add_argument('id', choices=IDS)
    recipe.add_argument('old_version', type=int)
    recipe.add_argument('--expected-version', required=True, type=int)
    recipe.add_argument('--expected-epoch', required=True)
    args = parser.parse_args()
    if args.command == 'restore-backup':
        restore_backup(args.source, args.target)
        print(f'Restored separate database: {args.target}; store_epoch rotated')
        return
    if args.command in ('backup', 'restore-recipe') and not args.db.is_file():
        parser.error('The source database must already exist')
    store = Store(args.db, args.seed)
    if args.command == 'backup':
        store.backup(args.target)
        print(f'Consistent backup: {args.target}')
    elif args.command == 'restore-recipe':
        print(json.dumps(store.restore_recipe(args.id, args.old_version, args.expected_version, args.expected_epoch), ensure_ascii=False))
    else:
        origin = os.environ.get('PANDA_ORIGIN')
        if not origin or urlsplit(origin).scheme not in ('http', 'https') or not urlsplit(origin).netloc or urlsplit(origin).path or urlsplit(origin).query or urlsplit(origin).fragment:
            parser.error('PANDA_ORIGIN must be an explicit HTTP(S) origin without path')
        site = Path(os.environ.get('PANDA_SITE', Path(__file__).resolve().parent.parent / 'site'))
        server = ThreadingHTTPServer((os.environ.get('PANDA_HOST', '0.0.0.0'), int(os.environ.get('PANDA_PORT', 8080))), partial(Handler, store=store, site=site, origin=origin))
        print(f'Panda listening on {server.server_address}', flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
