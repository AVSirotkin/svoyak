# -*- coding: utf-8 -*-
"""Поиск по вопросам: что находится и кому что видно."""

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

WORK_DIR = tempfile.mkdtemp(prefix='svoyak-questions-')
WORK_DB = os.path.join(WORK_DIR, 'questions.db')
shutil.copyfile(os.path.join(ROOT, 'svoyak-test.db'), WORK_DB)

os.environ['SVOYAK_DB'] = WORK_DB
os.environ['SVOYAK_SERVER_NAME'] = 'localhost'
os.environ.pop('SVOYAK_TELEGRAM_TOKEN', None)

import package_library  # noqa: E402
import theme_identity  # noqa: E402
import svoyak_site_app as site  # noqa: E402

site.app.subdomain_matching = True
site.DB_PATH = WORK_DB
site.ensure_tournament_tables()
site.ensure_auth_tables()
theme_identity.ensure_theme_tables(site.get_db_connection())

BASE = 'http://svoyak.localhost'


def db():
    conn = sqlite3.connect(WORK_DB)
    conn.row_factory = sqlite3.Row
    return conn


class QuestionSearchTests(unittest.TestCase):
    def setUp(self):
        package_library.reset_caches()
        site.DB_PATH = WORK_DB
        self.word = 'Квазар' + uuid.uuid4().hex[:6]
        self.admin = self.registered(site.ROLE_ADMIN)
        self.user = self.registered('ведущий')
        self.organizer = self.registered('организатор')
        self.libraryid = self.upload()
        conn = db()
        try:
            package_library.grant_package_right(
                conn, self.libraryid, self.organizer.userid,
                package_library.ROLE_ORGANIZER)
            conn.commit()
        finally:
            conn.close()

    def registered(self, role):
        client = site.app.test_client()
        login = 'qs_' + uuid.uuid4().hex[:8]
        response = client.post(BASE + '/register', data={
            'login': login, 'name': 'Игрок ' + login,
            'password': 'secret123', 'password2': 'secret123'})
        self.assertEqual(response.status_code, 302, response.get_data(as_text=True))
        conn = db()
        try:
            userid = conn.execute("SELECT userid FROM users WHERE login = ?",
                                  (login,)).fetchone()[0]
            conn.execute("UPDATE users SET role = ? WHERE userid = ?", (role, userid))
            conn.commit()
        finally:
            conn.close()
        client.userid = userid
        return client

    def upload(self):
        data = {
            "topics": [{
                "topic": "Астрономия " + self.word,
                "questions": [{
                    "value": 600,
                    "text": "Этот объект называют %s: вопрос про него." % self.word,
                    "answer": "Квазар",
                    "comment": "комментарий",
                    "source": "источник",
                }],
            }],
            "sourceFileName": "quasar.json",
        }
        conn = db()
        try:
            package_library.ensure_library(conn)
            cursor = conn.execute("INSERT INTO package_library (name) VALUES (?)",
                                  ("Пакет с " + self.word,))
            libraryid = cursor.lastrowid
            package_library.add_revision(conn, libraryid, data)
            conn.commit()
        finally:
            conn.close()
        return libraryid

    def search(self, client, query):
        response = client.get(BASE + '/api/questions/search?q=' + query)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(response.mimetype, 'application/json')
        return json.loads(response.get_data(as_text=True))['items']

    def test_admin_finds_question_with_answer(self):
        items = self.search(self.admin, self.word)
        self.assertEqual(len(items), 1, items)
        item = items[0]
        self.assertIn('вопрос про него', item['text'])
        self.assertEqual(item['answer'], 'Квазар')
        self.assertEqual(item['value'], 600)
        self.assertEqual(item['title'], 'Астрономия ' + self.word)
        self.assertIn('Пакет с ' + self.word, item['packages'])

    def test_question_counts_plays(self):
        items = self.search(self.admin, self.word)
        self.assertEqual(items[0]['plays'], 0)
        conn = db()
        try:
            themeid = conn.execute(
                "SELECT themeid FROM package_themes WHERE libraryid = ?",
                (self.libraryid,)).fetchone()[0]
            conn.execute(
                "INSERT INTO results (roomid, gameindex, playerid, name, score, position) "
                "VALUES (?, ?, ?, ?, ?, ?)", (9911, 1, 1, 'Игрок', 10, 1))
            conn.execute(
                "INSERT INTO battle_themes (roomid, gameindex, source, position, themeid, version) "
                "VALUES (?, ?, 'legacy', 0, ?, 1)", (9911, 1, themeid))
            conn.commit()
        finally:
            conn.close()
        items = self.search(self.admin, self.word)
        self.assertEqual(items[0]['plays'], 1)

    def test_user_without_rights_sees_nothing(self):
        self.assertEqual(self.search(self.user, self.word), [])

    def test_organizer_sees_the_question(self):
        items = self.search(self.organizer, self.word)
        self.assertEqual(len(items), 1, items)
        self.assertEqual(items[0]['answer'], 'Квазар')

    def test_short_query_returns_nothing(self):
        self.assertEqual(self.search(self.admin, 'К'), [])

    def test_unknown_word_returns_nothing(self):
        self.assertEqual(self.search(self.admin, 'НетТакогоСлова' + uuid.uuid4().hex[:6]), [])

    def test_page_requires_login(self):
        guest = site.app.test_client()
        response = guest.get(BASE + '/questions')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response.headers['Location'])

    def test_page_has_search_form(self):
        page = self.admin.get(BASE + '/questions')
        self.assertEqual(page.status_code, 200, page.get_data(as_text=True))
        self.assertIn('id="questionsQuery"', page.get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()