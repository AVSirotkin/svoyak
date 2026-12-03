"""Подробный отчёт боя: берётся последнее сохранение, а не первое."""

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

WORK_DIR = tempfile.mkdtemp(prefix='svoyak-detailed-')
WORK_DB = os.path.join(WORK_DIR, 'detailed.db')
shutil.copyfile(os.path.join(ROOT, 'svoyak-test.db'), WORK_DB)

os.environ['SVOYAK_DB'] = WORK_DB
os.environ['SVOYAK_SERVER_NAME'] = 'localhost'
os.environ.pop('SVOYAK_TELEGRAM_TOKEN', None)

import svoyak_site_app as site  # noqa: E402

site.app.subdomain_matching = True
site.DB_PATH = WORK_DB
site.ensure_tournament_tables()
site.ensure_auth_tables()
BASE = 'http://svoyak.localhost'
ROOM = 2041


def db():
    conn = sqlite3.connect(WORK_DB)
    conn.row_factory = sqlite3.Row
    return conn


def detailed_row(gameindex, players, scores):
    return json.dumps({
        'gameindex': gameindex,
        'scores': [{'name': name, 'score': str(score)}
                   for name, score in zip(players, scores)],
        'detailed': {
            'players': players,
            'scores': scores,
            'answers': [{'theme': 'Тема', 'value': 100,
                         'playerAnswers': [True, False, None, None]}],
        },
    }, ensure_ascii=False)


class DetailedReportTests(unittest.TestCase):
    def setUp(self):
        site.DB_PATH = WORK_DB
        conn = db()
        conn.execute("DELETE FROM log WHERE roomid = ?", (ROOM,))
        conn.commit()
        conn.close()
        self.client = site.app.test_client()

    def add_save(self, gameindex, players, scores):
        conn = db()
        conn.execute("INSERT INTO log (date, roomid, event, data) VALUES (?, ?, ?, ?)",
                     ('Wed Nov 19 20:00:00 2026', ROOM, 'save game result',
                      detailed_row(gameindex, players, scores)))
        conn.commit()
        conn.close()

    def report(self, gameindex):
        response = self.client.get(BASE + '/api/detailed/%d/%d' % (ROOM, gameindex))
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return json.loads(response.get_data(as_text=True))

    def test_report_uses_latest_save(self):
        # Бой сохранили дважды: сначала ошиблись, потом поправили счёт.
        self.add_save(3, ['Старый Игрок', 'Второй', '', ''], [-10, 20, 0, 0])
        self.add_save(3, ['Ковба Алексей', 'Паутов Виталий', '', ''], [70, 90, 0, 0])
        report = self.report(3)
        self.assertEqual(report['players'], ['Ковба Алексей', 'Паутов Виталий', '', ''])
        self.assertEqual(report['scores'], [70, 90, 0, 0])

    def test_report_of_other_battle_is_untouched(self):
        self.add_save(2, ['Первый', '', '', ''], [10, 0, 0, 0])
        self.add_save(4, ['Второй', '', '', ''], [20, 0, 0, 0])
        self.assertEqual(self.report(4)['players'], ['Второй', '', '', ''])
        self.assertEqual(self.report(2)['players'], ['Первый', '', '', ''])

    def test_missing_report_is_null(self):
        self.assertIsNone(self.report(9))

    def test_bracket_page_can_open_details(self):
        # Кнопка «Детали» в турнирной сетке должна открывать окно: раньше
        # функция была только в пульте, и клик падал с ошибкой в консоли.
        conn = db()
        conn.execute("DELETE FROM rules WHERE roomid = ?", (ROOM,))
        conn.execute(
            "INSERT INTO rules(roomid, name, parameters, brackets) VALUES(?,?,?,?)",
            (ROOM, 'детали', '{}', json.dumps(
                {'name': 'детали',
                 'matches': [{'id': '1', 'type': 'seed', 'participantSlots': 4}]},
                ensure_ascii=False)))
        conn.commit()
        conn.close()
        try:
            page = self.client.get(BASE + '/viewbrackets/%d' % ROOM)
            self.assertEqual(page.status_code, 200, page.get_data(as_text=True))
            text = page.get_data(as_text=True)
            self.assertIn('function showMatchDetailsModal', text)
            self.assertIn('id="gameDetailsModal"', text)
        finally:
            conn = db()
            conn.execute("DELETE FROM rules WHERE roomid = ?", (ROOM,))
            conn.commit()
            conn.close()

    def test_string_gameindex_is_the_same_battle(self):
        # Старые бои писали номер строкой: «5» — это пятый бой.
        self.add_save('5', ['Первый', 'Второй', '', ''], [10, 20, 0, 0])
        report = self.report(5)
        self.assertEqual(report['players'], ['Первый', 'Второй', '', ''])
        self.assertEqual(report['scores'], [10, 20, 0, 0])

    def test_protocol_battle_has_details_without_log(self):
        # Новый бой: старого detailed нет, подробности берём из протокола.
        conn = db()
        conn.execute(
            "INSERT OR REPLACE INTO game_protocols (roomid, gameindex, payload, updated_at) "
            "VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
            (ROOM, 6, json.dumps({
                "players": [{"playerid": 11, "name": "Аня", "place": 1},
                            {"playerid": 22, "name": "Боря", "place": 2}],
                "scores": {"11": 30, "22": -10},
                "marks": {"0:11": "plus", "1:22": "minus"},
                "themes": [
                    {"topic": "Реки", "questions": [
                        {"value": 10, "text": "первый", "answer": "ответ"},
                        {"value": 20, "text": "второй", "answer": "ответ"}]},
                    {"topic": "Горы", "questions": [
                        {"value": 10, "text": "третий", "answer": "ответ"}]},
                ],
            }, ensure_ascii=False)))
        conn.commit()
        conn.close()
        report = self.report(6)
        self.assertEqual(report['players'], ['Аня', 'Боря'])
        self.assertEqual(report['scores'], [30, -10])
        self.assertEqual([item['theme'] for item in report['answers']],
                         ['Реки', 'Реки', 'Горы'])
        self.assertEqual(report['answers'][0]['playerAnswers'], [True, None])
        self.assertEqual(report['answers'][1]['playerAnswers'], [None, False])
        self.assertEqual(report['answers'][2]['playerAnswers'], [None, None])


if __name__ == '__main__':
    unittest.main()
