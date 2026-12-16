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
        return self.upload_data(package_data(titles))

    def upload_data(self, data):
        conn = db()
        try:
            package_library.ensure_library(conn)
            cursor = conn.execute("INSERT INTO package_library (name) VALUES (?)",
                                  ("Старый пакет " + self.suffix,))
            libraryid = cursor.lastrowid
            package_library.add_revision(conn, libraryid, data)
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
        self.assertEqual(battle['parts'], [{'libraryid': self.libraryid,
                                            'package': 'Старый пакет ' + self.suffix,
                                            'positions': [0, 1, 2, 3, 4, 5]}])
        self.assertEqual(rooms[0]['coverage'], 1.0)

    def test_battle_from_two_packages(self):
        second = self.upload(['Вторая %s %s' % (self.suffix, index)
                              for index in range(2)])
        self.assertEqual(second, self.libraryid + 1)
        conn = db()
        conn.execute("DELETE FROM log WHERE roomid = ?", (ROOM,))
        conn.execute("INSERT INTO log (date, roomid, event, data) VALUES (?, ?, ?, ?)",
                     ('Wed Nov 19 20:00:00 2020', ROOM, 'save game result',
                      legacy_row(1, [self.titles[0], self.titles[1],
                                     'Вторая %s 0' % self.suffix,
                                     self.titles[2],
                                     'Вторая %s 1' % self.suffix,
                                     self.titles[3]])))
        conn.commit()
        conn.close()
        rooms = self.suggest()
        battle = rooms[0]['battles'][0]
        self.assertTrue(battle['ready'], battle)
        self.assertEqual([part['libraryid'] for part in battle['parts']],
                         [self.libraryid, second])
        self.assertEqual([part['positions'] for part in battle['parts']],
                         [[0, 1, 2, 3], [0, 1]])

    def test_partially_linked_battle_stays_in_list(self):
        # Так бывало: связи записались не на весь бой, а страница считала
        # бой исправленным и больше его не показывала.
        def confirm():
            return self.admin.post(BASE + '/api/legacy/%d/confirm' % ROOM, json={
                'battles': [{'gameindex': 1,
                             'items': items_for(self.libraryid, 6)}]})
        first = confirm()
        self.assertEqual(first.status_code, 200, first.get_data(as_text=True))
        conn = db()
        conn.execute(
            "DELETE FROM battle_themes WHERE roomid = ? AND gameindex = 1 "
            "AND position >= 4", (ROOM,))
        conn.commit()
        conn.close()
        rooms = self.suggest()
        self.assertEqual(len(rooms), 1, rooms)
        battle = rooms[0]['battles'][0]
        self.assertEqual(battle['linked'], 4, battle)
        self.assertEqual(battle['unlinked'], self.titles[4:], battle)
        self.assertTrue(battle['ready'], battle)
        # Дозаписываем остаток: бой закрывается целиком.
        second = confirm()
        self.assertEqual(second.status_code, 200, second.get_data(as_text=True))
        self.assertEqual(self.suggest(), [])

    def test_confirm_replaces_plan_links(self):
        # План боя уже связал темы: подтверждение со страницы сверки должно
        # заменить эти связи, а не добавить второй набор.
        conn = db()
        try:
            row = conn.execute(
                "SELECT data FROM package_revisions WHERE libraryid = ? "
                "AND revision = 1", (self.libraryid,)).fetchone()
            themes = json.loads(row['data'])['topics']
            conn.execute(
                "INSERT INTO game_questions (roomid, gameindex, payload) "
                "VALUES (?, ?, ?)",
                (ROOM, 1, json.dumps({'themes': themes}, ensure_ascii=False)))
            conn.commit()
        finally:
            conn.close()
        self.suggest()  # собирает связи по плану
        conn = db()
        try:
            sources = [row['source'] for row in conn.execute(
                "SELECT source FROM battle_themes WHERE roomid = ? "
                "AND gameindex = 1", (ROOM,))]
        finally:
            conn.close()
        self.assertEqual(sources, ['plan'] * 6, sources)

        response = self.admin.post(BASE + '/api/legacy/%d/confirm' % ROOM, json={
            'battles': [{'gameindex': 1, 'items': items_for(self.libraryid, 6)}]})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        conn = db()
        try:
            sources = [row['source'] for row in conn.execute(
                "SELECT source FROM battle_themes WHERE roomid = ? "
                "AND gameindex = 1", (ROOM,))]
        finally:
            conn.close()
        self.assertEqual(sources, ['legacy'] * 6, sources)

        self.suggest()  # повторная сборка не должна вернуть план
        conn = db()
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM battle_themes WHERE roomid = ? "
                "AND gameindex = 1", (ROOM,)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 6)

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


def items_for(libraryid, count):
    return [{'libraryid': libraryid, 'position': position}
            for position in range(count)]


class ConfirmTests(LegacyBase):
    def confirm(self, battles):
        return self.admin.post(BASE + '/api/legacy/%d/confirm' % ROOM,
                               json={'battles': battles})

    def test_confirm_writes_legacy_links(self):
        response = self.confirm([{'gameindex': 1,
                                  'items': items_for(self.libraryid, 6)}])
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

    def test_confirm_writes_two_packages_in_battle_order(self):
        second = self.upload(['Вторая %s %s' % (self.suffix, index)
                              for index in range(2)])
        conn = db()
        conn.execute("DELETE FROM log WHERE roomid = ?", (ROOM,))
        conn.execute("INSERT INTO log (date, roomid, event, data) VALUES (?, ?, ?, ?)",
                     ('Wed Nov 19 20:00:00 2020', ROOM, 'save game result',
                      legacy_row(1, [self.titles[0], 'Вторая %s 0' % self.suffix,
                                     self.titles[1], 'Вторая %s 1' % self.suffix])))
        conn.commit()
        conn.close()
        response = self.confirm([{'gameindex': 1, 'items': [
            {'libraryid': self.libraryid, 'position': 0},
            {'libraryid': second, 'position': 0},
            {'libraryid': self.libraryid, 'position': 1},
            {'libraryid': second, 'position': 1},
        ]}])
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(json.loads(response.get_data(as_text=True))['links'], 4)
        conn = db()
        try:
            rows = conn.execute(
                "SELECT position, themeid FROM battle_themes "
                "WHERE roomid = ? AND gameindex = 1 AND source = 'legacy' "
                "ORDER BY position", (ROOM,)).fetchall()
            self.assertEqual([row['position'] for row in rows], [0, 1, 2, 3])
            # Порядок боя: темы идут через пакет — первый, второй, первый, второй.
            expected = []
            for libraryid, position in ((self.libraryid, 0), (second, 0),
                                        (self.libraryid, 1), (second, 1)):
                expected.append(conn.execute(
                    "SELECT themeid FROM package_themes WHERE libraryid = ? "
                    "AND revision = 1 AND position = ?",
                    (libraryid, position)).fetchone()[0])
            self.assertEqual([row['themeid'] for row in rows], expected)
            self.assertEqual(len(set(expected)), 4)
        finally:
            conn.close()

    def test_confirm_rejects_other_positions(self):
        response = self.confirm([{'gameindex': 1, 'items': [
            {'libraryid': self.libraryid, 'position': position}
            for position in (0, 1, 2, 3, 4, 6)]}])
        self.assertEqual(response.status_code, 400, response.get_data(as_text=True))
        conn = db()
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM battle_themes WHERE roomid = ?", (ROOM,)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 0)

    def test_confirm_is_idempotent(self):
        payload = [{'gameindex': 1, 'items': items_for(self.libraryid, 6)}]
        first = self.confirm(payload)
        second = self.confirm(payload)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        conn = db()
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM battle_themes WHERE roomid = ?", (ROOM,)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 6)


class LibraryHistoryTests(LegacyBase):
    def test_confirmed_battle_counts_in_library(self):
        response = self.admin.post(BASE + '/api/legacy/%d/confirm' % ROOM,
                                   json={'battles': [{'gameindex': 1, 
                                        'items': items_for(self.libraryid, 6)}]})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        conn = db()
        try:
            rows = {row["libraryid"]: row
                    for row in package_library.library_rows(conn, None)}
            self.assertGreaterEqual(rows[self.libraryid]["games"], 1)
            usage = package_library.library_usage(conn, self.libraryid)
            places = {(item["roomid"], item["gameindex"]) for item in usage}
            self.assertIn((ROOM, 1), places)
        finally:
            conn.close()


class PlanFactTests(LegacyBase):
    def test_plan_page_shows_played_themes(self):
        response = self.admin.post(BASE + '/api/legacy/%d/confirm' % ROOM,
                                   json={'battles': [{'gameindex': 1, 
                                        'items': items_for(self.libraryid, 6)}]})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        conn = db()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO activerooms (roomid, date, venueid, finished) "
                "VALUES (?, '2020-11-19', 0, 1)", (ROOM,))
            conn.commit()
        finally:
            conn.close()
        page = self.admin.get(BASE + '/plan/%d/questions' % ROOM)
        self.assertEqual(page.status_code, 200, page.get_data(as_text=True))
        text = page.get_data(as_text=True)
        self.assertIn('по факту', text)
        self.assertIn(self.titles[0], text)


class DuplicateTitleTests(LegacyBase):
    """Одноимённые темы: ведущий выбирает нужную позицию руками."""

    def setUp(self):
        super().setUp()
        self.title = 'Дубль ' + self.suffix
        self.other = 'Ещё ' + self.suffix
        self.libraryid = self.upload_data({
            "topics": [
                {"topic": self.title, "questions": [
                    {"value": 10, "text": "первый вариант", "answer": "а"}]},
                {"topic": self.title, "questions": [
                    {"value": 20, "text": "второй вариант", "answer": "б"}]},
                {"topic": self.other, "questions": [
                    {"value": 30, "text": "третья тема", "answer": "в"}]},
            ],
            "sourceFileName": "dup.json",
        })
        conn = db()
        try:
            conn.execute("DELETE FROM log WHERE roomid = ?", (ROOM,))
            conn.execute(
                "INSERT INTO log (date, roomid, event, data) VALUES (?, ?, ?, ?)",
                ('Wed Nov 19 20:00:00 2020', ROOM, 'save game result',
                 legacy_row(1, [self.title, self.other])))
            conn.commit()
        finally:
            conn.close()

    def battle(self):
        rooms = self.suggest()
        self.assertTrue(rooms, rooms)
        return rooms[0]['battles'][0]

    def test_choices_list_both_positions(self):
        battle = self.battle()
        self.assertTrue(battle['ready'], battle)
        self.assertEqual(len(battle['choices']), 1, battle)
        choice = battle['choices'][0]
        self.assertEqual(choice['title'], self.title)
        self.assertEqual([option['position'] for option in choice['options']],
                         [0, 1])

    def test_confirm_uses_chosen_position(self):
        response = self.admin.post(BASE + '/api/legacy/%d/confirm' % ROOM, json={
            'battles': [{'gameindex': 1, 'items': [
                {'libraryid': self.libraryid, 'position': 1},
                {'libraryid': self.libraryid, 'position': 2},
            ]}]})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        conn = db()
        try:
            rows = conn.execute(
                "SELECT position, themeid FROM battle_themes "
                "WHERE roomid = ? AND gameindex = 1 AND source = 'legacy' "
                "ORDER BY position", (ROOM,)).fetchall()
            self.assertEqual([row['position'] for row in rows], [0, 1])
            second = conn.execute(
                "SELECT themeid FROM package_themes WHERE libraryid = ? "
                "AND revision = 1 AND position = 1",
                (self.libraryid,)).fetchone()[0]
            self.assertEqual(rows[0]['themeid'], second)
        finally:
            conn.close()

    def test_linked_room_reopens_with_current_links(self):
        first = self.admin.post(BASE + '/api/legacy/%d/confirm' % ROOM, json={
            'battles': [{'gameindex': 1, 'items': [
                {'libraryid': self.libraryid, 'position': 1},
                {'libraryid': self.libraryid, 'position': 2},
            ]}]})
        self.assertEqual(first.status_code, 200, first.get_data(as_text=True))
        # В общем списке комната уже не нужна.
        self.assertEqual([room for room in self.suggest()
                          if room['roomid'] == ROOM], [])

        response = self.admin.get(BASE + '/api/legacy/suggest?room=%d' % ROOM)
        self.assertEqual(response.status_code, 200)
        rooms = json.loads(response.get_data(as_text=True))['rooms']
        self.assertEqual(len(rooms), 1, rooms)
        battle = rooms[0]['battles'][0]
        self.assertEqual(battle['linked'], 2, battle)
        self.assertEqual([part['positions'] for part in battle['linked_parts']],
                         [[1, 2]], battle)
        conn = db()
        try:
            expected = conn.execute(
                "SELECT themeid FROM package_themes WHERE libraryid = ? "
                "AND revision = 1 AND position = 1",
                (self.libraryid,)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(battle['themeids'][0], expected)

        # Переписываем привязку на другую одноимённую тему.
        second = self.admin.post(BASE + '/api/legacy/%d/confirm' % ROOM, json={
            'battles': [{'gameindex': 1, 'items': [
                {'libraryid': self.libraryid, 'position': 0},
                {'libraryid': self.libraryid, 'position': 2},
            ]}]})
        self.assertEqual(second.status_code, 200, second.get_data(as_text=True))
        conn = db()
        try:
            rows = conn.execute(
                "SELECT position, themeid FROM battle_themes "
                "WHERE roomid = ? AND gameindex = 1 ORDER BY position",
                (ROOM,)).fetchall()
            first_theme = conn.execute(
                "SELECT themeid FROM package_themes WHERE libraryid = ? "
                "AND revision = 1 AND position = 0",
                (self.libraryid,)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(len(rows), 2, rows)
        self.assertEqual(rows[0]['themeid'], first_theme)

    def test_room_reports_repeated_theme(self):
        # Один и тот же themeid в двух боях: подсказка, что игралась другая
        # из одноимённых тем.
        conn = db()
        try:
            conn.execute(
                "INSERT INTO log (date, roomid, event, data) VALUES (?, ?, ?, ?)",
                ('Wed Nov 19 21:00:00 2020', ROOM, 'save game result',
                 legacy_row(2, [self.title, self.other])))
            conn.execute(
                "INSERT INTO results (roomid, gameindex, playerid, name, score, position) "
                "VALUES (?, ?, ?, ?, ?, ?)", (ROOM, 2, 1, 'Игрок 1', 10, 1))
            conn.commit()
        finally:
            conn.close()
        for gameindex in (1, 2):
            response = self.admin.post(BASE + '/api/legacy/%d/confirm' % ROOM, json={
                'battles': [{'gameindex': gameindex, 'items': [
                    {'libraryid': self.libraryid, 'position': 0},
                    {'libraryid': self.libraryid, 'position': 2},
                ]}]})
            self.assertEqual(response.status_code, 200,
                             response.get_data(as_text=True))
        response = self.admin.get(BASE + '/api/legacy/suggest?room=%d' % ROOM)
        room = json.loads(response.get_data(as_text=True))['rooms'][0]
        self.assertEqual(len(room['repeats']), 1, room['repeats'])
        self.assertEqual(room['repeats'][0]['title'], self.title)
        self.assertEqual(room['repeats'][0]['battles'], [1, 2])
        # В выборе видно, что эта же тема уже стоит в другом бою.
        choice = room['battles'][1]['choices'][0]
        self.assertEqual([option['battles'] for option in choice['options']],
                         [[1], []], choice)

        # Исправляем второй бой на двойника — подсказка пропадает.
        response = self.admin.post(BASE + '/api/legacy/%d/confirm' % ROOM, json={
            'battles': [{'gameindex': 2, 'items': [
                {'libraryid': self.libraryid, 'position': 1},
                {'libraryid': self.libraryid, 'position': 2},
            ]}]})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        response = self.admin.get(BASE + '/api/legacy/suggest?room=%d' % ROOM)
        room = json.loads(response.get_data(as_text=True))['rooms'][0]
        self.assertEqual(room['repeats'], [])

    def test_confirm_rejects_position_with_other_title(self):
        response = self.admin.post(BASE + '/api/legacy/%d/confirm' % ROOM, json={
            'battles': [{'gameindex': 1, 'items': [
                {'libraryid': self.libraryid, 'position': 2},
                {'libraryid': self.libraryid, 'position': 0},
            ]}]})
        self.assertEqual(response.status_code, 400, response.get_data(as_text=True))
        conn = db()
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM battle_themes WHERE roomid = ?",
                (ROOM,)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 0)


class ManualBindingTests(LegacyBase):
    """Ручная привязка: видно текущие позиции и можно указать любую тему пакета."""

    def test_catalog_lists_every_package_theme(self):
        battle = self.suggest()[0]['battles'][0]
        self.assertEqual(len(battle['catalog']), 6, battle['catalog'])
        self.assertEqual([place['position'] for place in battle['catalog']],
                         [0, 1, 2, 3, 4, 5])
        self.assertEqual([place['title'] for place in battle['catalog']],
                         self.titles)
        self.assertTrue(all(place['themeid'] for place in battle['catalog']))

    def test_current_shows_written_links_by_position(self):
        response = self.confirm_items([{'libraryid': self.libraryid, 'position': 1},
                                       {'libraryid': self.libraryid, 'position': 0}]
                                      + [{'libraryid': self.libraryid,
                                          'position': position}
                                         for position in range(2, 6)],
                                      allow_mismatch=True)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        battle = self.suggest()[0]['battles'][0]
        current = {row['position']: row for row in battle['current']}
        self.assertEqual(sorted(current), [0, 1, 2, 3, 4, 5])
        self.assertEqual(current[0]['place'], 1)
        self.assertEqual(current[0]['title'], self.titles[1])
        self.assertEqual(current[1]['place'], 0)

    def test_links_count_by_position_not_by_theme(self):
        # Две позиции боя могут указывать на одну тему пакета: обе связи
        # стоят на месте, и бой не должен считаться связанным наполовину.
        self.confirm_items(items_for(self.libraryid, 6))
        conn = db()
        try:
            first = conn.execute(
                "SELECT themeid, version FROM battle_themes WHERE roomid = ? "
                "AND gameindex = 1 AND position = 2", (ROOM,)).fetchone()
            conn.execute(
                "UPDATE battle_themes SET themeid = ?, version = ? "
                "WHERE roomid = ? AND gameindex = 1 AND position = 5",
                (first['themeid'], first['version'], ROOM))
            conn.commit()
        finally:
            conn.close()
        battle = self.suggest()[0]['battles'][0]
        self.assertEqual(battle['linked'], 5, battle)
        self.assertEqual(battle['unlinked'], [self.titles[5]], battle)

    def test_manual_binding_allows_other_title(self):
        response = self.confirm_items([
            {'libraryid': self.libraryid, 'position': 1},
            {'libraryid': self.libraryid, 'position': 0},
            {'libraryid': self.libraryid, 'position': 2},
            {'libraryid': self.libraryid, 'position': 3},
            {'libraryid': self.libraryid, 'position': 4},
            {'libraryid': self.libraryid, 'position': 5},
        ], allow_mismatch=True)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        conn = db()
        try:
            rows = conn.execute(
                "SELECT position, themeid FROM battle_themes WHERE roomid = ? "
                "AND gameindex = 1 ORDER BY position", (ROOM,)).fetchall()
            expected = conn.execute(
                "SELECT themeid FROM package_themes WHERE libraryid = ? "
                "AND revision = 1 AND position = 1", (self.libraryid,)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual([row['themeid'] for row in rows][0], expected)
        self.assertEqual([row['position'] for row in rows], [0, 1, 2, 3, 4, 5])

    def test_manual_binding_still_checks_position_exists(self):
        response = self.confirm_items([
            {'libraryid': self.libraryid, 'position': 99}
        ] + [{'libraryid': self.libraryid, 'position': position}
             for position in range(1, 6)], allow_mismatch=True)
        self.assertEqual(response.status_code, 400, response.get_data(as_text=True))

    def confirm_items(self, items, allow_mismatch=False):
        battle = {'gameindex': 1, 'items': items}
        if allow_mismatch:
            battle['allow_mismatch'] = True
        return self.admin.post(BASE + '/api/legacy/%d/confirm' % ROOM,
                               json={'battles': [battle]})

    def test_catalog_available_when_title_is_missing(self):
        # Одна тема боя не нашлась в пакете: привязать остальные всё равно
        # можно, и в выборе должен быть весь пакет.
        conn = db()
        conn.execute("INSERT INTO log (date, roomid, event, data) VALUES (?, ?, ?, ?)",
                     ('Wed Nov 19 22:00:00 2020', ROOM, 'save game result',
                      legacy_row(3, self.titles[:5] + ['Неизвестная %s' % self.suffix])))
        conn.execute(
            "INSERT INTO results (roomid, gameindex, playerid, name, score, position) "
            "VALUES (?, ?, ?, ?, ?, ?)", (ROOM, 3, 1, 'Игрок 1', 10, 1))
        conn.commit()
        conn.close()
        battles = {item['gameindex']: item for item in self.suggest()[0]['battles']}
        battle = battles[3]
        self.assertEqual(battle['missing'], ['Неизвестная %s' % self.suffix])
        self.assertEqual(len(battle['catalog']), 6, battle['catalog'])

    def test_page_has_binding_panel(self):
        page = self.admin.get(BASE + '/admin/legacy')
        text = page.get_data(as_text=True)
        self.assertIn('Привязка по позициям', text)
        self.assertIn('renderBindingPanel', text)
        self.assertIn('allow_mismatch', text)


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
                                        'items': items_for(self.libraryid, 6)}]})
        self.assertEqual(response.status_code, 403)

    def test_admin_sees_page(self):
        page = self.admin.get(BASE + '/admin/legacy')
        self.assertEqual(page.status_code, 200, page.get_data(as_text=True))
        self.assertIn('Старые бои', page.get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()