# -*- coding: utf-8 -*-
"""Идентификаторы тем: одна тема — один номер, правка — новая версия."""

import json
import os
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import package_library  # noqa: E402
import theme_identity  # noqa: E402


def make_db():
    path = os.path.join(tempfile.mkdtemp(prefix="svoyak-themes-"), "themes.db")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        "CREATE TABLE package_revisions ("
        " libraryid INTEGER NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL,"
        " hash TEXT NOT NULL, note TEXT, created_by INTEGER, created_at TEXT,"
        " PRIMARY KEY (libraryid, revision));"
        "CREATE TABLE game_questions (roomid INTEGER, gameindex INTEGER, packageid INTEGER,"
        " payload TEXT, updated_at TEXT);"
        "CREATE TABLE game_protocols (roomid INTEGER, gameindex INTEGER, payload TEXT,"
        " updated_at TEXT, updated_by TEXT, revision INTEGER, mode TEXT);"
        "CREATE TABLE results (roomid INTEGER, gameindex INTEGER, playerid INTEGER,"
        " name TEXT, score INTEGER, position REAL, points REAL, gamenumber INTEGER);"
    )
    theme_identity.ensure_theme_tables(conn)
    return conn


def theme(title, questions, answers=None):
    answers = answers or ["ответ %s" % index for index in range(len(questions))]
    return {
        "topic": title,
        "questions": [
            {"value": 10 * (index + 1), "text": text, "answer": answers[index]}
            for index, text in enumerate(questions)
        ],
    }


def package(*themes):
    return json.dumps({"topics": list(themes), "sourceFileName": "test.json"},
                      ensure_ascii=False)


QUESTIONS = ["Первый вопрос про реки и озёра",
             "Второй вопрос про горы и вершины",
             "Третий вопрос про моря и океаны",
             "Четвёртый вопрос про города и страны",
             "Пятый вопрос про людей и события"]


def other_questions(name):
    return ["%s: вопрос %s про реки и озёра" % (name, index) for index in range(5)]


class ResolveTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()

    def tearDown(self):
        self.conn.close()

    def test_same_theme_twice_is_one_id(self):
        one = theme_identity.resolve_theme(self.conn, theme("Реки", QUESTIONS))
        two = theme_identity.resolve_theme(self.conn, theme("Реки", QUESTIONS))
        self.assertEqual(one, two)
        self.assertEqual(theme_identity.report(self.conn)["themes"], 1)
        self.assertEqual(theme_identity.report(self.conn)["versions"], 1)

    def test_same_questions_other_title_is_one_theme(self):
        one = theme_identity.resolve_theme(self.conn, theme("Реки", QUESTIONS))
        two = theme_identity.resolve_theme(self.conn, theme("Водоёмы", QUESTIONS))
        self.assertEqual(one, two)

    def test_edit_is_new_version(self):
        one = theme_identity.resolve_theme(self.conn, theme("Реки", QUESTIONS))
        edited = list(QUESTIONS)
        edited[0] = "Первый вопрос про реки, озёра и болота"
        two = theme_identity.resolve_theme(self.conn, theme("Реки", edited))
        self.assertEqual(one, two)
        card = theme_identity.theme_card(self.conn, one)
        self.assertEqual(len(card["versions"]), 2)

    def test_heavy_edit_is_new_theme(self):
        one = theme_identity.resolve_theme(self.conn, theme("Реки", QUESTIONS))
        changed = [text + " (совсем другой вопрос)" for text in QUESTIONS]
        two = theme_identity.resolve_theme(self.conn, theme("Реки", changed))
        self.assertNotEqual(one, two)

    def test_namesake_is_separate_theme(self):
        one = theme_identity.resolve_theme(self.conn, theme("Столицы", QUESTIONS))
        other = ["Совсем иные вопросы про столицы",
                 "Ещё один вопрос про столицы мира",
                 "Третий вопрос про столицы Европы",
                 "Четвёртый вопрос про столицы Азии",
                 "Пятый вопрос про столицы Африки"]
        two = theme_identity.resolve_theme(self.conn, theme("Столицы", other))
        self.assertNotEqual(one, two)
        self.assertEqual(theme_identity.report(self.conn)["namesakes"], 1)

    def test_title_only_is_alias(self):
        result = theme_identity.resolve_theme(self.conn, {"topic": "Старая тема"})
        self.assertIsNone(result)
        self.assertEqual(theme_identity.report(self.conn)["aliases"], 1)

    def test_merge_moves_versions_and_links(self):
        one = theme_identity.resolve_theme(self.conn, theme("Реки", QUESTIONS))
        other = ["Совсем иные вопросы про столицы",
                 "Ещё один вопрос про столицы мира",
                 "Третий вопрос про столицы Европы",
                 "Четвёртый вопрос про столицы Азии",
                 "Пятый вопрос про столицы Африки"]
        two = theme_identity.resolve_theme(self.conn, theme("Столицы", other))
        moved = theme_identity.merge_themes(self.conn, two, one, note="одна тема")
        self.assertGreaterEqual(moved, 1)
        self.assertEqual(theme_identity.report(self.conn)["themes"], 1)
        # Старый номер ведёт к настоящей теме.
        self.assertEqual(theme_identity.theme_card(self.conn, two)["themeid"], one)


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()

    def tearDown(self):
        self.conn.close()

    def test_revision_links_themes_idempotent(self):
        data = package(theme("Реки", QUESTIONS), theme("Горы", other_questions("горы")))
        stats = theme_identity.record_package_themes(self.conn, 1, 1, data)
        self.assertEqual(stats["themes"], 2)
        first = theme_identity.report(self.conn)
        theme_identity.record_package_themes(self.conn, 1, 1, data)
        second = theme_identity.report(self.conn)
        self.assertEqual(first["themes"], second["themes"])
        self.assertEqual(first["links"], second["links"])
        self.assertEqual(first["links"], 2)
        versions = [row[0] for row in self.conn.execute(
            "SELECT version FROM package_themes WHERE libraryid = 1 AND revision = 1 "
            "ORDER BY position")]
        self.assertEqual(versions, [1, 1])

    def test_backfill_walks_revisions_plans_and_protocols(self):
        self.conn.execute(
            "INSERT INTO package_revisions (libraryid, revision, data, hash) VALUES (1, 1, ?, 'h')",
            (package(theme("Реки", QUESTIONS)),))
        plan = {"themes": [theme("Горы", other_questions("горы"))]}
        self.conn.execute(
            "INSERT INTO game_questions (roomid, gameindex, packageid, payload) "
            "VALUES (500, 1, 1, ?)", (json.dumps(plan, ensure_ascii=False),))
        protocol = {"themes": [theme("Моря", other_questions("моря"))]}
        self.conn.execute(
            "INSERT INTO game_protocols (roomid, gameindex, payload) VALUES (500, 1, ?)",
            (json.dumps(protocol, ensure_ascii=False),))
        # Бой 500/1 сыгран: только у сыгранного боя темы попадают в связи.
        self.conn.execute(
            "INSERT INTO results (roomid, gameindex, playerid, name, score) "
            "VALUES (500, 1, 1, 'Игрок', 10)")
        stats = theme_identity.backfill(self.conn)
        # Все три темы — разные наборы вопросов: три темы.
        self.assertEqual(stats["themes"], 3)
        self.assertEqual(theme_identity.report(self.conn)["battles"], 2)
        again = theme_identity.backfill(self.conn)
        self.assertNotIn("themes", again)
        self.assertEqual(theme_identity.report(self.conn)["themes"], 3)

    def test_battle_themes_replace_on_rebind(self):
        first_id = theme_identity.resolve_theme(self.conn, theme("Реки", QUESTIONS))
        self.conn.execute(
            "INSERT INTO results (roomid, gameindex, playerid, name, score) "
            "VALUES (501, 1, 1, 'Игрок', 10)")
        theme_identity.record_battle_themes(
            self.conn, 501, 1, "plan", [theme("Реки", QUESTIONS)])
        first = theme_identity.theme_card(self.conn, first_id)
        self.assertEqual(len(first["battles"]), 1)
        self.assertEqual(first["battles"][0]["version"], 1)
        theme_identity.record_battle_themes(
            self.conn, 501, 1, "plan", [theme("Горы", other_questions("горы"))])
        card = theme_identity.theme_card(self.conn, first_id)
        self.assertEqual(len(card["battles"]), 0)

    def test_unplayed_battle_has_no_links(self):
        # Раскладку сохранили, а бой не играли: связей нет.
        theme_identity.record_battle_themes(
            self.conn, 502, 1, "plan", [theme("Реки", QUESTIONS)])
        self.assertEqual(theme_identity.report(self.conn)["battles"], 0)
        self.conn.execute(
            "INSERT INTO results (roomid, gameindex, playerid, name, score) "
            "VALUES (502, 1, 1, 'Игрок', 10)")
        theme_identity.record_battle_themes(
            self.conn, 502, 1, "plan", [theme("Реки", QUESTIONS)])
        self.assertEqual(theme_identity.report(self.conn)["battles"], 1)

    def test_prune_removes_links_of_unplayed_battle(self):
        self.conn.execute(
            "INSERT INTO results (roomid, gameindex, playerid, name, score) "
            "VALUES (503, 1, 1, 'Игрок', 10)")
        theme_identity.record_battle_themes(
            self.conn, 503, 1, "plan", [theme("Реки", QUESTIONS)])
        self.assertEqual(theme_identity.report(self.conn)["battles"], 1)
        # Результат удалили (бой отменили) — связи тоже должны уйти.
        self.conn.execute("DELETE FROM results WHERE roomid = 503")
        self.assertEqual(theme_identity.prune_unplayed(self.conn), 1)
        self.assertEqual(theme_identity.report(self.conn)["battles"], 0)


class QuestionIndexTests(unittest.TestCase):
    """Индекс вопросов: производное от версий тем, пересобирается из JSON."""

    def setUp(self):
        self.conn = make_db()

    def tearDown(self):
        self.conn.close()

    def test_questions_are_indexed_from_package(self):
        theme_identity.record_package_themes(
            self.conn, 1, 1, package(theme("Реки", QUESTIONS)))
        rows = self.conn.execute(
            "SELECT themeid, version, position, value, text, words FROM question_index "
            "ORDER BY position").fetchall()
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0]["version"], 1)
        self.assertEqual(rows[0]["value"], 10)
        self.assertGreater(rows[0]["words"], 0)

    def test_search_finds_question_by_word(self):
        theme_identity.record_package_themes(
            self.conn, 1, 1, package(theme("Реки", QUESTIONS)))
        found = theme_identity.search_questions(self.conn, "озёра")
        self.assertEqual(len(found), 1)
        self.assertIn("озёра", found[0]["text"])
        self.assertEqual(found[0]["title"], "Реки")

    def test_search_uses_only_latest_version(self):
        theme_identity.resolve_theme(self.conn, theme("Реки", QUESTIONS))
        edited = list(QUESTIONS)
        edited[0] = "Первый вопрос про реки, озёра и болота"
        theme_identity.resolve_theme(self.conn, theme("Реки", edited))
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM question_index").fetchone()[0], 10)
        # Правленый вопрос находится, старая версия в выдачу не попадает.
        found = theme_identity.search_questions(self.conn, "болота")
        self.assertEqual(len(found), 1)
        self.assertEqual(len(theme_identity.search_questions(self.conn, "озёра")), 1)

    def test_rebuild_is_idempotent(self):
        theme_identity.record_package_themes(
            self.conn, 1, 1, package(theme("Реки", QUESTIONS)))
        first = theme_identity.report(self.conn)["questions"]
        self.assertEqual(first, 5)
        # Всё уже собрано — второй прогон ничего не делает.
        self.assertEqual(theme_identity.rebuild_questions(self.conn), 0)
        self.assertEqual(theme_identity.rebuild_questions(self.conn, force=True), 5)
        self.assertEqual(theme_identity.report(self.conn)["questions"], 5)
        self.assertEqual(len(theme_identity.search_questions(self.conn, "горы")), 1)

    def test_theme_stats_counts_plays(self):
        theme_identity.record_package_themes(
            self.conn, 1, 1, package(theme("Реки", QUESTIONS)))
        self.conn.execute(
            "INSERT INTO results (roomid, gameindex, playerid, name, score) "
            "VALUES (504, 1, 1, 'Игрок', 10)")
        theme_identity.record_battle_themes(
            self.conn, 504, 1, "plan", [theme("Реки", QUESTIONS)])
        row = self.conn.execute("SELECT * FROM theme_stats").fetchone()
        self.assertEqual(row["plays"], 1)
        self.assertEqual(row["questions"], 5)
        self.assertEqual(row["packages"], 1)


if __name__ == "__main__":
    unittest.main()