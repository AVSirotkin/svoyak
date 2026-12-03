# -*- coding: utf-8 -*-
"""Идентификаторы тем: одна тема — один themeid на весь сайт.

Тема опознаётся своими вопросами (набор нормализованных текстов), а не
названием: в библиотеке 506 тем и 22 названия, под которыми стоят разные
вопросы. Название — подпись темы, идентификатор — содержимое.

Схема устроена так, чтобы тексты оставались там, где лежат (в JSON пакетов,
плана и протоколов), а рядом появлялся устойчивый ключ:

    themes          — тема: название, ключ названия, склейка ошибочных
    theme_versions  — версии содержимого: подпись вопросов уникальна
    package_themes  — членство темы в пакете (ревизия и позиция)
    battle_themes   — где тема игралась (план или протокол боя)
    theme_aliases   — то, что не опознать по вопросам: старые названия

Все таблицы производные: их можно удалить и собрать заново из JSON.
"""

import json
import math
import sqlite3

import package_library as lib


# Разные темы с одинаковым названием не склеиваем: правку ищем только там,
# где совпало и название, и почти все вопросы.
VERSION_SHARE = lib.SAME_THEME_SHARE


def has_table(conn, table):
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
    except sqlite3.Error:
        return False
    return row is not None


def ensure_theme_tables(conn):
    """Таблицы идентификаторов. Возвращает True, если что-то создали."""
    existed = has_table(conn, "themes")
    statements = (
        "CREATE TABLE IF NOT EXISTS themes ("
        " themeid INTEGER PRIMARY KEY AUTOINCREMENT,"
        " title TEXT NOT NULL DEFAULT '',"
        " title_key TEXT NOT NULL DEFAULT '',"
        " created_at TEXT DEFAULT CURRENT_TIMESTAMP,"
        " updated_at TEXT DEFAULT CURRENT_TIMESTAMP,"
        " merged_into INTEGER)",
        "CREATE INDEX IF NOT EXISTS idx_themes_title ON themes(title_key)",
        "CREATE TABLE IF NOT EXISTS theme_versions ("
        " themeid INTEGER NOT NULL,"
        " version INTEGER NOT NULL,"
        " signature TEXT NOT NULL UNIQUE,"
        " title TEXT NOT NULL DEFAULT '',"
        " payload TEXT NOT NULL,"
        " created_at TEXT DEFAULT CURRENT_TIMESTAMP,"
        " PRIMARY KEY (themeid, version))",
        "CREATE TABLE IF NOT EXISTS package_themes ("
        " libraryid INTEGER NOT NULL,"
        " revision INTEGER NOT NULL,"
        " position INTEGER NOT NULL,"
        " themeid INTEGER NOT NULL,"
        " version INTEGER NOT NULL,"
        " PRIMARY KEY (libraryid, revision, position))",
        "CREATE INDEX IF NOT EXISTS idx_package_themes_theme ON package_themes(themeid)",
        "CREATE TABLE IF NOT EXISTS battle_themes ("
        " roomid INTEGER NOT NULL,"
        " gameindex INTEGER NOT NULL,"
        " source TEXT NOT NULL,"
        " position INTEGER NOT NULL,"
        " themeid INTEGER NOT NULL,"
        " version INTEGER NOT NULL,"
        " PRIMARY KEY (roomid, gameindex, source, position))",
        "CREATE INDEX IF NOT EXISTS idx_battle_themes_theme ON battle_themes(themeid)",
        "CREATE TABLE IF NOT EXISTS theme_aliases ("
        " alias TEXT PRIMARY KEY,"
        " themeid INTEGER,"
        " kind TEXT NOT NULL DEFAULT 'title',"
        " note TEXT,"
        " created_at TEXT DEFAULT CURRENT_TIMESTAMP)",
        # Индекс вопросов: производное от theme_versions, пересобирается
        # из JSON. Тексты остаются в payload — индекс только для поиска.
        "CREATE TABLE IF NOT EXISTS question_index ("
        " questionid INTEGER PRIMARY KEY AUTOINCREMENT,"
        " themeid INTEGER NOT NULL,"
        " version INTEGER NOT NULL,"
        " position INTEGER NOT NULL,"
        " value INTEGER,"
        " form TEXT,"
        " text TEXT NOT NULL DEFAULT '',"
        " answer TEXT,"
        " additional TEXT,"
        " comment TEXT,"
        " source TEXT,"
        " key TEXT NOT NULL DEFAULT '',"
        " words INTEGER NOT NULL DEFAULT 0,"
        " chars INTEGER NOT NULL DEFAULT 0,"
        " UNIQUE(themeid, version, position))",
        "CREATE INDEX IF NOT EXISTS idx_question_index_theme "
        "ON question_index(themeid, version)",
        "CREATE VIRTUAL TABLE IF NOT EXISTS question_fts USING fts5("
        " text, answer, comment, source, tokenize='unicode61')",
        "CREATE VIEW IF NOT EXISTS theme_stats AS "
        "SELECT t.themeid, t.title, "
        " (SELECT COUNT(*) FROM question_index q WHERE q.themeid = t.themeid) AS questions, "
        " (SELECT COUNT(*) FROM package_themes p WHERE p.themeid = t.themeid) AS packages, "
        " (SELECT COUNT(*) FROM battle_themes b WHERE b.themeid = t.themeid) AS links, "
        " (SELECT COUNT(DISTINCT b.roomid || ':' || b.gameindex) FROM battle_themes b "
        "  WHERE b.themeid = t.themeid) AS plays "
        "FROM themes t WHERE t.merged_into IS NULL",
    )
    for statement in statements:
        conn.execute(statement)
    return not existed


def _payload(theme):
    if isinstance(theme, str):
        try:
            theme = json.loads(theme)
        except ValueError:
            return None
    if not isinstance(theme, dict):
        return None
    return json.dumps(theme, ensure_ascii=False)


def _final(conn, themeid):
    """Сквозь склейку: какая тема считается настоящей."""
    seen = 0
    while themeid is not None and seen < 20:
        row = conn.execute(
            "SELECT merged_into FROM themes WHERE themeid = ?", (themeid,)
        ).fetchone()
        if row is None:
            return None
        if row[0] is None:
            return themeid
        themeid = row[0]
        seen += 1
    return themeid


def _latest_version(conn, themeid):
    row = conn.execute(
        "SELECT version, payload FROM theme_versions WHERE themeid = ? "
        "ORDER BY version DESC LIMIT 1", (themeid,)
    ).fetchone()
    return (int(row[0]), row[1]) if row is not None else (0, None)


def remember_alias(conn, alias, themeid=None, kind="title", note=None):
    """Запоминает подпись, которую нельзя опознать по вопросам."""
    if not alias:
        return
    conn.execute(
        "INSERT INTO theme_aliases (alias, themeid, kind, note) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(alias) DO UPDATE SET themeid = COALESCE(excluded.themeid, "
        "theme_aliases.themeid), kind = excluded.kind, note = COALESCE(excluded.note, "
        "theme_aliases.note)",
        (alias, themeid, kind, note),
    )


def resolve_theme(conn, theme, stats=None):
    """Возвращает themeid темы, создавая её при первом появлении.

    Порядок опознания:
      1. та же подпись вопросов — та же тема (название не важно);
      2. то же название и почти все вопросы совпали — та же тема, новая версия;
      3. иначе — новая тема.
    Тема без вопросов темой не считается: это подпись из старых боёв.
    """
    payload = _payload(theme)
    if payload is None:
        return None
    signature = lib.theme_signature(theme)
    if not signature:
        return None
    if signature.startswith("title:"):
        remember_alias(conn, "title:" + lib.theme_title_key(lib.theme_title(theme)),
                       kind="title")
        if stats is not None:
            stats["aliases"] = stats.get("aliases", 0) + 1
        return None

    exact = conn.execute(
        "SELECT themeid FROM theme_versions WHERE signature = ?", (signature,)
    ).fetchone()
    if exact is not None:
        themeid = _final(conn, exact[0])
        if themeid is not None:
            # То же содержимое под другим названием: тема та же, название — подпись.
            known = conn.execute(
                "SELECT title_key FROM themes WHERE themeid = ?", (themeid,)
            ).fetchone()
            title_key = lib.theme_title_key(lib.theme_title(theme))
            if known is not None and title_key and known[0] != title_key:
                remember_alias(conn, "title:" + title_key, themeid, kind="title")
        if stats is not None:
            stats["exact"] = stats.get("exact", 0) + 1
        return themeid

    title = lib.theme_title(theme)
    title_key = lib.theme_title_key(title)
    if title_key:
        candidates = conn.execute(
            "SELECT themeid FROM themes WHERE title_key = ? AND merged_into IS NULL "
            "ORDER BY themeid", (title_key,)
        ).fetchall()
        for candidate in candidates:
            themeid = _final(conn, candidate[0])
            if themeid is None:
                continue
            _, latest = _latest_version(conn, themeid)
            if not latest:
                continue
            match = lib.theme_match(theme, lib.load_json(latest))
            if _same_theme(match):
                version = _add_version(conn, themeid, signature, title, payload)
                conn.execute(
                    "UPDATE themes SET title = ?, title_key = ?, "
                    "updated_at = CURRENT_TIMESTAMP WHERE themeid = ?",
                    (title, title_key, themeid),
                )
                if stats is not None:
                    stats["versions"] = stats.get("versions", 0) + 1
                    stats["edited"] = stats.get("edited", 0) + 1
                return themeid

    themeid = _create_theme(conn, None, title, title_key, signature, payload)
    if stats is not None:
        stats["themes"] = stats.get("themes", 0) + 1
    return themeid


def _same_theme(match):
    if not match or match.get("total", 0) <= 0:
        return False
    if match.get("exact"):
        return True
    need = max(2, math.ceil(match["total"] * VERSION_SHARE))
    return match.get("matched", 0) >= need


def _add_version(conn, themeid, signature, title, payload):
    version, _ = _latest_version(conn, themeid)
    version += 1
    conn.execute(
        "INSERT INTO theme_versions (themeid, version, signature, title, payload) "
        "VALUES (?, ?, ?, ?, ?)", (themeid, version, signature, title, payload)
    )
    index_version(conn, themeid, version, payload)
    return version


def _create_theme(conn, themeid, title, title_key, signature, payload):
    cursor = conn.execute(
        "INSERT INTO themes (title, title_key) VALUES (?, ?)", (title or "", title_key or "")
    )
    themeid = cursor.lastrowid
    conn.execute(
        "INSERT INTO theme_versions (themeid, version, signature, title, payload) "
        "VALUES (?, 1, ?, ?, ?)", (themeid, signature, title or "", payload)
    )
    index_version(conn, themeid, 1, payload)
    return themeid


def _question_row(question):
    """Строка индекса из вопроса темы."""
    text = str(question.get("text") or "").strip()
    key = lib.normalize_text(text)
    return {
        "value": question.get("value"),
        "form": str(question.get("form") or "").strip(),
        "text": text,
        "answer": str(question.get("answer") or "").strip(),
        "additional": str(question.get("additional") or "").strip(),
        "comment": str(question.get("comment") or "").strip(),
        "source": str(question.get("source") or "").strip(),
        "key": key,
        "words": len(key.split()),
        "chars": len(text),
    }


def index_version(conn, themeid, version, payload):
    """Кладёт вопросы версии темы в индекс. Идемпотентно; возвращает число строк."""
    data = payload if isinstance(payload, dict) else lib.load_json(payload)
    if not isinstance(data, dict):
        data = {}
    if not has_table(conn, "question_index"):
        ensure_theme_tables(conn)
    conn.execute(
        "DELETE FROM question_fts WHERE rowid IN ("
        " SELECT questionid FROM question_index WHERE themeid = ? AND version = ?)",
        (themeid, version))
    conn.execute(
        "DELETE FROM question_index WHERE themeid = ? AND version = ?", (themeid, version))
    count = 0
    for position, question in enumerate(data.get("questions") or []):
        if not isinstance(question, dict):
            continue
        row = _question_row(question)
        cursor = conn.execute(
            "INSERT INTO question_index (themeid, version, position, value, form, text,"
            " answer, additional, comment, source, key, words, chars)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (themeid, version, position, row["value"], row["form"], row["text"],
             row["answer"], row["additional"], row["comment"], row["source"],
             row["key"], row["words"], row["chars"]))
        conn.execute(
            "INSERT INTO question_fts (rowid, text, answer, comment, source)"
            " VALUES (?, ?, ?, ?, ?)",
            (cursor.lastrowid, row["text"], row["answer"], row["comment"], row["source"]))
        count += 1
    return count


def rebuild_questions(conn, force=False):
    """Пересобирает индекс вопросов из версий тем. Возвращает число вопросов."""
    ensure_theme_tables(conn)
    try:
        indexed = conn.execute(
            "SELECT COUNT(DISTINCT themeid || ':' || version) FROM question_index"
        ).fetchone()[0]
        versions = conn.execute("SELECT COUNT(*) FROM theme_versions").fetchone()[0]
    except sqlite3.Error:
        indexed, versions = 0, 0
    if not force and indexed == versions:
        return 0
    conn.execute("DELETE FROM question_index")
    conn.execute("DELETE FROM question_fts")
    total = 0
    for row in conn.execute("SELECT themeid, version, payload FROM theme_versions"):
        total += index_version(conn, row["themeid"], row["version"], row["payload"])
    return total


def search_questions(conn, query, limit=20, themeids=None):
    """Поиск по вопросам: текст, ответ, комментарий, источник.

    Ищем только по действующим версиям тем: у правленых тем в индексе
    лежит и старая версия, но показывать её как отдельный вопрос не нужно.

    themeids — какие темы человеку можно читать: пустое множество значит
    «ничего не найдено», None — без ограничения (внутренние отчёты).
    """
    ensure_theme_tables(conn)
    query = (query or "").strip()
    if not query:
        return []
    if themeids is not None and not themeids:
        return []
    match = " ".join('"%s"' % part.replace('"', '""') for part in query.split())
    sql = (
        "SELECT q.questionid, q.themeid, q.value, q.form, q.text, q.answer,"
        "       q.source, t.title"
        " FROM question_fts f"
        " JOIN question_index q ON q.questionid = f.rowid"
        " JOIN themes t ON t.themeid = q.themeid"
        " WHERE question_fts MATCH ?"
        "   AND q.version = (SELECT MAX(v.version) FROM question_index v"
        "                    WHERE v.themeid = q.themeid)")
    params = [match]
    if themeids is not None:
        ids = list(themeids)
        sql += " AND q.themeid IN (%s)" % ",".join("?" * len(ids))
        params.extend(ids)
    sql += " ORDER BY rank LIMIT ?"
    params.append(limit)
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


def current_version(conn, themeid):
    """Действующая версия темы и её содержимое."""
    version, payload = _latest_version(conn, _final(conn, themeid))
    if payload is None:
        return None
    data = lib.load_json(payload)
    return {"themeid": themeid, "version": version, "theme": data}


def record_package_themes(conn, libraryid, revision, data, stats=None):
    """Связывает темы ревизии пакета с идентификаторами. Идемпотентно."""
    ensure_theme_tables(conn)
    if stats is None:
        stats = {}
    topics = [topic for topic in lib.package_topics(data) if isinstance(topic, dict)]
    existing = conn.execute(
        "SELECT COUNT(*) FROM package_themes WHERE libraryid = ? AND revision = ?",
        (libraryid, revision),
    ).fetchone()[0]
    if existing == len(topics) and existing:
        return stats
    conn.execute(
        "DELETE FROM package_themes WHERE libraryid = ? AND revision = ?",
        (libraryid, revision),
    )
    for position, topic in enumerate(topics):
        themeid = resolve_theme(conn, topic, stats)
        if themeid is None:
            continue
        version, _ = _latest_version(conn, themeid)
        conn.execute(
            "INSERT OR REPLACE INTO package_themes "
            "(libraryid, revision, position, themeid, version) VALUES (?, ?, ?, ?, ?)",
            (libraryid, revision, position, themeid, version),
        )
        if stats is not None:
            stats["links"] = stats.get("links", 0) + 1
    return stats


def battle_played(conn, roomid, gameindex):
    """Сыгран ли бой: есть ли у него результат.

    Раскладку можно сохранить заранее, а протокол ведущий открывает ещё до
    первого вопроса — связывать темы с боем в такие моменты нельзя, иначе
    несыгранный бой попадёт в отчёты «эта тема уже звучала».
    """
    try:
        row = conn.execute(
            "SELECT 1 FROM results WHERE roomid = ? AND gameindex = ? LIMIT 1",
            (roomid, gameindex),
        ).fetchone()
    except sqlite3.Error:
        return False
    return row is not None


def _clear_battle_themes(conn, roomid, gameindex):
    """Убирает связи боя целиком: он оказался черновиком."""
    conn.execute(
        "DELETE FROM battle_themes WHERE roomid = ? AND gameindex = ?",
        (roomid, gameindex),
    )


def record_battle_themes(conn, roomid, gameindex, source, themes, stats=None):
    """Связывает темы сыгранного боя (план или протокол) с идентификаторами."""
    ensure_theme_tables(conn)
    if stats is None:
        stats = {}
    if not battle_played(conn, roomid, gameindex):
        # Черновик плана или открытый протокол: связей быть не должно.
        _clear_battle_themes(conn, roomid, gameindex)
        return stats
    if source != "legacy":
        # Бой уже размечен вручную на странице сверки старых боёв: эта
        # разметка главнее, второй набор связей не дописываем.
        try:
            manual = conn.execute(
                "SELECT 1 FROM battle_themes WHERE roomid = ? AND gameindex = ? "
                "AND source = 'legacy' LIMIT 1", (roomid, gameindex)).fetchone()
        except sqlite3.Error:
            manual = None
        if manual is not None:
            return stats
    themes = [theme for theme in themes or [] if isinstance(theme, dict)]
    conn.execute(
        "DELETE FROM battle_themes WHERE roomid = ? AND gameindex = ? AND source = ?",
        (roomid, gameindex, source),
    )
    for position, theme in enumerate(themes):
        themeid = resolve_theme(conn, theme, stats)
        if themeid is None:
            continue
        version, _ = _latest_version(conn, themeid)
        conn.execute(
            "INSERT OR REPLACE INTO battle_themes "
            "(roomid, gameindex, source, position, themeid, version) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (roomid, gameindex, source, position, themeid, version),
        )
        if stats is not None:
            stats["battles"] = stats.get("battles", 0) + 1
    return stats


def sync_pending(conn, limit=50):
    """Догоняет ревизии, у которых ещё нет связанных тем. Возвращает число ревизий."""
    ensure_theme_tables(conn)
    try:
        rows = conn.execute(
            "SELECT r.libraryid, r.revision, r.data FROM package_revisions r "
            "WHERE NOT EXISTS (SELECT 1 FROM package_themes p "
            " WHERE p.libraryid = r.libraryid AND p.revision = r.revision) "
            "ORDER BY r.libraryid, r.revision LIMIT ?", (limit,)
        ).fetchall()
    except sqlite3.Error:
        return 0
    for row in rows:
        record_package_themes(conn, row["libraryid"], row["revision"], row["data"])
    return len(rows)


def backfill(conn):
    """Разовая сборка: ревизии библиотеки, планы и протоколы."""
    ensure_theme_tables(conn)
    stats = {}
    for row in conn.execute(
        "SELECT libraryid, revision, data FROM package_revisions "
        "ORDER BY libraryid, revision"
    ):
        record_package_themes(conn, row["libraryid"], row["revision"], row["data"], stats)
    try:
        plans = conn.execute("SELECT roomid, gameindex, payload FROM game_questions")
    except sqlite3.Error:
        plans = []
    for row in plans:
        payload = lib.load_json(row["payload"])
        record_battle_themes(conn, row["roomid"], row["gameindex"], "plan",
                             payload.get("themes"), stats)
    try:
        rows = conn.execute("SELECT roomid, gameindex, payload FROM game_protocols")
    except sqlite3.Error:
        rows = []
    for row in rows:
        payload = lib.load_json(row["payload"])
        record_battle_themes(conn, row["roomid"], row["gameindex"], "protocol",
                             payload.get("themes"), stats)
    pruned = prune_unplayed(conn)
    if pruned:
        stats["pruned"] = pruned
    questions = rebuild_questions(conn)
    if questions:
        stats["questions"] = questions
    return stats


def prune_unplayed(conn):
    """Убирает связи боёв без результата: черновики планов и протоколов."""
    ensure_theme_tables(conn)
    try:
        cursor = conn.execute(
            "DELETE FROM battle_themes WHERE NOT EXISTS ("
            " SELECT 1 FROM results WHERE results.roomid = battle_themes.roomid"
            " AND results.gameindex = battle_themes.gameindex)"
        )
    except sqlite3.Error:
        return 0
    return cursor.rowcount if cursor.rowcount > 0 else 0


def theme_card(conn, themeid):
    """Карточка темы: название, версии, пакеты и бои."""
    themeid = _final(conn, themeid)
    if themeid is None:
        return None
    row = conn.execute(
        "SELECT themeid, title, created_at, updated_at FROM themes WHERE themeid = ?",
        (themeid,),
    ).fetchone()
    if row is None:
        return None
    versions = []
    for version in conn.execute(
        "SELECT version, title, signature, created_at FROM theme_versions "
        "WHERE themeid = ? ORDER BY version DESC", (themeid,)
    ):
        versions.append({"version": int(version[0]), "title": version[1],
                         "signature": version[2], "created_at": version[3]})
    packages = []
    for link in conn.execute(
        "SELECT libraryid, revision, position, version FROM package_themes "
        "WHERE themeid = ? ORDER BY libraryid, revision, position", (themeid,)
    ):
        packages.append({"libraryid": link[0], "revision": link[1],
                         "position": link[2], "version": link[3]})
    battles = []
    for link in conn.execute(
        "SELECT roomid, gameindex, source, position, version FROM battle_themes "
        "WHERE themeid = ? ORDER BY roomid, gameindex", (themeid,)
    ):
        battles.append({"roomid": link[0], "gameindex": link[1], "source": link[2],
                        "position": link[3], "version": link[4]})
    return {"themeid": themeid, "title": row[1], "versions": versions,
            "packages": packages, "battles": battles}


def theme_places(conn, themeid):
    """Где тема игралась: комнаты и бои, без повторов источников."""
    themeid = _final(conn, themeid)
    if themeid is None:
        return []
    return [{"roomid": row[0], "gameindex": row[1]}
            for row in conn.execute(
                "SELECT DISTINCT roomid, gameindex FROM battle_themes "
                "WHERE themeid = ? ORDER BY roomid, gameindex", (themeid,))]


def merge_themes(conn, source, target, note=None):
    """Склеивает ошибочно разделённые темы. Все ссылки переезжают на target."""
    ensure_theme_tables(conn)
    source, target = _final(conn, source), _final(conn, target)
    if source is None or target is None or source == target:
        return 0
    moved = 0
    version, _ = _latest_version(conn, target)
    # Версии снимаем и сразу убираем у источника: подпись уникальна на всю
    # базу, и её нельзя вставить, пока старая строка ещё лежит.
    versions = conn.execute(
        "SELECT version, signature, title, payload FROM theme_versions "
        "WHERE themeid = ? ORDER BY version", (source,)
    ).fetchall()
    conn.execute("DELETE FROM theme_versions WHERE themeid = ?", (source,))
    for row in versions:
        version += 1
        conn.execute(
            "INSERT INTO theme_versions (themeid, version, signature, title, payload) "
            "VALUES (?, ?, ?, ?, ?)", (target, version, row[1], row[2], row[3]))
        moved += 1
    conn.execute("UPDATE package_themes SET themeid = ? WHERE themeid = ?", (target, source))
    conn.execute("UPDATE battle_themes SET themeid = ? WHERE themeid = ?", (target, source))
    conn.execute(
        "UPDATE theme_aliases SET themeid = ? WHERE themeid = ?", (target, source))
    conn.execute(
        "UPDATE themes SET merged_into = ?, updated_at = CURRENT_TIMESTAMP "
        "WHERE themeid = ?", (target, source))
    if note:
        remember_alias(conn, "merge:%s" % source, target, kind="merge", note=note)
    return moved


def report(conn):
    """Сводка по идентификаторам: для миграции и страницы админа."""
    ensure_theme_tables(conn)
    titles = conn.execute("SELECT COUNT(*) FROM themes WHERE merged_into IS NULL").fetchone()[0]
    versions = conn.execute("SELECT COUNT(*) FROM theme_versions").fetchone()[0]
    links = conn.execute("SELECT COUNT(*) FROM package_themes").fetchone()[0]
    battle_links = conn.execute("SELECT COUNT(*) FROM battle_themes").fetchone()[0]
    aliases = conn.execute("SELECT COUNT(*) FROM theme_aliases").fetchone()[0]
    merged = conn.execute("SELECT COUNT(*) FROM themes WHERE merged_into IS NOT NULL").fetchone()[0]
    namesakes = conn.execute(
        "SELECT COUNT(*) FROM (SELECT title_key FROM themes WHERE merged_into IS NULL "
        "GROUP BY title_key HAVING COUNT(*) > 1)"
    ).fetchone()[0]
    try:
        questions = conn.execute("SELECT COUNT(*) FROM question_index").fetchone()[0]
    except sqlite3.Error:
        questions = 0
    return {"themes": int(titles), "versions": int(versions), "links": int(links),
            "battles": int(battle_links), "aliases": int(aliases),
            "merged": int(merged), "namesakes": int(namesakes),
            "questions": int(questions)}