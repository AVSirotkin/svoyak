# -*- coding: utf-8 -*-
"""Сверка старых боёв: подсказка пакета, подтверждение связей, права."""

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

WORK_DIR = tempfile.mkdtemp(prefix='svoyak-legacy-')
WORK_DB = os.path.join(WORK_DIR, 'legacy.db')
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
ROOM = 2041
TITLES = ['Реки %s' % index for index in range(6)]


def db():
    conn = sqlite3.connect(WORK_DB)
    conn.row_factory = sqlite3.Row
    return conn


def package_data(titles):
    return {
        "topics": [
            {"topic": title,
             "questions": [{"value": 10, "text": "Вопрос темы %s" % title,
                            "answer": "ответ"}]}
            for title in titles
        ],
        "sourceFileName": "legacy.json",
    }


def legacy_row(gameindex, titles):
    answers = []
    for title in titles:
        answers.append({"theme": title, "value": 10,
                        "playerAnswers": [True, False, None, None]})
    return json.dumps({
        "roomid": ROOM,
        "gameindex": gameindex,
        "scores": [{"name": "Игрок", "score": "10"}],
        "detailed": {
            "players": ["Игрок", "", "", ""],
            "scores": [10, 0, 0, 0],
            "answers": answers,
            "date": "2020-01-01",
        },
    }, ensure_ascii=False)


class LegacyBase(unittest.TestCase):
    def setUp(self):
        package_library.reset_caches()
        site.DB_PATH = WORK_DB
        self.suffix = uuid.uuid4().hex[:6]
        self.admin = self.registered('Администратор', site.ROLE_ADMIN)
        self.host = self.registered('Ведущий', 'ведущий')
        self.titles = ['Реки %s %s' % (self.suffix, index) for index in range(6)]
        self.libraryid = self.upload(self.titles)
        conn = db()
        conn.execute("DELETE FROM log WHERE roomid = ?", (ROOM,))
        conn.execute("DELETE FROM results WHERE roomid = ?", (ROOM,))
        conn.execute("DELETE FROM battle_themes WHERE roomid = ?", (ROOM,))
        conn.execute("INSERT INTO log (date, roomid, event, data) VALUES (?, ?, ?, ?)",
                     ('Wed Nov 19 20:00:00 2020', ROOM, 'save game result',
                      legacy_row(1, self.titles)))
        for position in range(1, 5):
            conn.execute(
                "INSERT INTO results (roomid, gameindex, playerid, name, score, position) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (ROOM, 1, position, 'Игрок %s' % position, 10 * position, position))
        conn.commit()
        conn.close()

    def registered(self, name, role):
        client = site.app.test_client()
        login = 'lg_' + uuid.uuid4().hex[:8]
        response = client.post(BASE + '/register', data={
            'login': login, 'name': name + ' ' + login,
            'password': 'secret123', 'password2': 'secret123'})
        self.assertEqual(response.status_code, 302, response.get_data(as_text=True))
        conn = db()
        userid = conn.execute("SELECT userid FROM users WHERE login = ?",
                              (login,)).fetchone()[0]
        conn.execute("UPDATE users SET role = ? WHERE userid = ?", (role, userid))
        conn.commit()
        conn.close()
        client.userid = userid
        return client

    def upload(self, titles):
        conn = db()
        try:
            package_library.ensure_library(conn)
            cursor = conn.execute("INSERT INTO package_library (name) VALUES (?)",
                                  ("Старый пакет " + self.suffix,))
            libraryid = cursor.lastrowid
            package_library.add_revision(conn, libraryid, package_data(titles))
            conn.commit()
        finally:
            conn.close()
        return libraryid

    def suggest(self):
        response = self.admin.get(BASE + '/api/legacy/suggest')
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        rooms = json.loads(response.get_data(as_text=True))['rooms']
        return [room for room in rooms if room['roomid'] == ROOM]


class SuggestionTests(LegacyBase):
    def test_suggests_package_with_positions(self):
        rooms = self.suggest()
        self.assertEqual(len(rooms), 1, rooms)
        battle = rooms[0]['battles'][0]
        self.assertTrue(battle['ready'])
        self.assertEqual(battle['positions'], [0, 1, 2, 3, 4, 5])
        self.assertEqual(rooms[0]['coverage'], 1.0)

    def test_battle_without_package_is_not_ready(self):
        conn = db()
        conn.execute("INSERT INTO log (date, roomid, event, data) VALUES (?, ?, ?, ?)",
                     ('Wed Nov 19 21:00:00 2020', ROOM, 'save game result',
                      legacy_row(2, ['Неизвестная тема %s' % self.suffix])))
        conn.execute(
            "INSERT INTO results (roomid, gameindex, playerid, name, score, position) "
            "VALUES (?, ?, ?, ?, ?, ?)", (ROOM, 2, 1, 'Игрок 1', 10, 1))
        conn.commit()
        conn.close()
        rooms = self.suggest()
        battles = {item['gameindex']: item for item in rooms[0]['battles']}
        self.assertTrue(battles[1]['ready'])
        self.assertFalse(battles[2]['ready'])
        self.assertEqual(battles[2]['missing'], ['Неизвестная тема %s' % self.suffix])


class ConfirmTests(LegacyBase):
    def confirm(self, battles):
        return self.admin.post(BASE + '/api/legacy/%d/confirm' % ROOM,
                               json={'battles': battles})

    def test_confirm_writes_legacy_links(self):
        response = self.confirm([{'gameindex': 1,
                                  'positions': [0, 1, 2, 3, 4, 5]}])
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = json.loads(response.get_data(as_text=True))
        self.assertEqual(body['links'], 6)
        conn = db()
        try:
            rows = conn.execute(
                "SELECT themeid, version FROM battle_themes "
                "WHERE roomid = ? AND gameindex = 1 AND source = 'legacy' "
                "ORDER BY position", (ROOM,)).fetchall()
            self.assertEqual(len(rows), 6)
            self.assertTrue(all(row['version'] == 1 for row in rows))
            plays = conn.execute(
                "SELECT plays FROM theme_stats WHERE themeid = ?",
                (rows[0]['themeid'],)).fetchone()[0]
            self.assertEqual(plays, 1)
        finally:
            conn.close()

    def test_confirm_rejects_other_positions(self):
        response = self.confirm([{'gameindex': 1,
                                  'positions': [0, 1, 2, 3, 4, 6]}])
        self.assertEqual(response.status_code, 400, response.get_data(as_text=True))
        conn = db()
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM battle_themes WHERE roomid = ?", (ROOM,)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 0)

    def test_confirm_is_idempotent(self):
        first = self.confirm([{'gameindex': 1, 'positions': [0, 1, 2, 3, 4, 5]}])
        second = self.confirm([{'gameindex': 1, 'positions': [0, 1, 2, 3, 4, 5]}])
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        conn = db()
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM battle_themes WHERE roomid = ?", (ROOM,)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 6)


class RightsTests(LegacyBase):
    def test_host_cannot_open_page(self):
        response = self.host.get(BASE + '/admin/legacy')
        self.assertEqual(response.status_code, 403)

    def test_guest_is_redirected_to_login(self):
        guest = site.app.test_client()
        response = guest.get(BASE + '/admin/legacy')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response.headers['Location'])

    def test_host_cannot_use_api(self):
        response = self.host.get(BASE + '/api/legacy/suggest')
        self.assertEqual(response.status_code, 403)
        response = self.host.post(BASE + '/api/legacy/%d/confirm' % ROOM,
                                  json={'battles': [{'gameindex': 1,
                                                     'positions': [0, 1, 2, 3, 4, 5]}]})
        self.assertEqual(response.status_code, 403)

    def test_admin_sees_page(self):
        page = self.admin.get(BASE + '/admin/legacy')
        self.assertEqual(page.status_code, 200, page.get_data(as_text=True))
        self.assertIn('Старые бои', page.get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()