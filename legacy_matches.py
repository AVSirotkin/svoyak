# -*- coding: utf-8 -*-
"""Сверка старых боёв с пакетами.

До появления библиотеки у боёв сохранялись только названия тем: вопросов в
записи нет. Поэтому пакет ищем по названиям — если все темы боя нашлись в
одном пакете на разных позициях, бой почти наверняка играли из него.

Модуль ничего не пишет: он только предлагает. Запись связей — отдельным
подтверждением (его делает страница администратора).
"""

import sqlite3

import package_library as lib
import theme_identity

# Источник связей, поставленных вручную со страницы сверки.
SOURCE = "legacy"


def library_index(conn):
    """Название темы -> где она лежит: пакет, ревизия, позиция, themeid, версия."""
    index = {}
    packages = {}
    for row in conn.execute(
            "SELECT libraryid, name FROM package_library ORDER BY libraryid"):
        packages[row["libraryid"]] = row["name"]
    revisions = {}
    for row in conn.execute(
            "SELECT libraryid, MAX(revision) AS revision FROM package_revisions "
            "GROUP BY libraryid"):
        revisions[row["libraryid"]] = row["revision"]
    for libraryid, revision in revisions.items():
        row = conn.execute(
            "SELECT data FROM package_revisions WHERE libraryid = ? AND revision = ?",
            (libraryid, revision)).fetchone()
        if row is None:
            continue
        themes = [theme for theme in lib.package_topics(lib.load_json(row["data"]))
                  if isinstance(theme, dict)]
        for position, theme in enumerate(themes):
            title = lib.theme_title(theme)
            key = lib.theme_title_key(title)
            if not key:
                continue
            try:
                link = conn.execute(
                    "SELECT themeid, version FROM package_themes "
                    "WHERE libraryid = ? AND revision = ? AND position = ?",
                    (libraryid, revision, position)).fetchone()
            except sqlite3.Error:
                link = None
            if link is None:
                continue
            index.setdefault(key, []).append({
                "libraryid": libraryid,
                "package": packages.get(libraryid) or "",
                "revision": revision,
                "position": position,
                "themeid": link["themeid"],
                "version": link["version"],
                "title": title,
            })
    return index


def _played(conn):
    try:
        return {(row[0], row[1]) for row in conn.execute(
            "SELECT DISTINCT roomid, gameindex FROM results")}
    except sqlite3.Error:
        return set()


def _linked(conn):
    try:
        return {(row[0], row[1]) for row in conn.execute(
            "SELECT DISTINCT roomid, gameindex FROM battle_themes")}
    except sqlite3.Error:
        return set()


def _best_package(titles, index):
    """Лучший пакет для набора названий: позиции, пропуски, доля совпадений."""
    by_package = {}
    for title in titles:
        for place in index.get(lib.theme_title_key(title), []):
            by_package.setdefault(place["libraryid"], {}).setdefault(
                title, []).append(place)
    best = None
    for libraryid, found in by_package.items():
        positions = []
        missing = []
        duplicate = []
        for title in titles:
            places = found.get(title) or []
            if not places:
                missing.append(title)
                continue
            positions.append(places[0]["position"])
            if len(places) > 1:
                duplicate.append(title)
        coverage = (len(titles) - len(missing)) / float(len(titles) or 1)
        candidate = {
            "libraryid": libraryid,
            "package": (found[next(iter(found))][0]["package"] if found else ""),
            "positions": positions,
            "missing": missing,
            "duplicate": duplicate,
            "coverage": round(coverage, 3),
            "ready": not missing and len(set(positions)) == len(positions),
        }
        if best is None or (candidate["coverage"], candidate["ready"]) > (
                best["coverage"], best["ready"]):
            best = candidate
    return best


def suggest(conn, include_linked=False):
    """Комнаты, где есть несыгранные связи: по боям — пакет и позиции.

    Уже связанные бои и бои без результата не предлагаем. Бой, которому не
    нашлось пакета, остаётся в списке с пустыми позициями: так видно, каким
    комнатам нужен пакет.
    """
    index = library_index(conn)
    layouts = lib.legacy_layouts(conn)
    played = _played(conn)
    linked = _linked(conn)
    rooms = {}
    for (roomid, gameindex), game in layouts.items():
        place = (roomid, gameindex)
        if place not in played:
            continue
        if not include_linked and place in linked:
            continue
        titles = [title for title in game.get("titles") or [] if title.strip()]
        if not titles:
            continue
        best = _best_package(titles, index)
        if best is None:
            best = {"libraryid": None, "package": "", "positions": [],
                    "missing": titles, "duplicate": [], "coverage": 0.0,
                    "ready": False}
        item = {
            "gameindex": gameindex,
            "titles": titles,
            "players": list(game.get("players") or []),
            "package": best["package"],
            "libraryid": best["libraryid"],
            "positions": best["positions"],
            "missing": best["missing"],
            "duplicate": best["duplicate"],
            "coverage": best["coverage"],
            "ready": best["ready"],
        }
        rooms.setdefault(roomid, []).append(item)
    result = []
    for roomid, battles in sorted(rooms.items()):
        battles.sort(key=lambda item: int(item["gameindex"]))
        total = sum(len(item["titles"]) for item in battles)
        found = sum(len(item["titles"]) - len(item["missing"]) for item in battles)
        packages = sorted({item["libraryid"] for item in battles
                           if item["libraryid"] is not None})
        result.append({
            "roomid": roomid,
            "battles": battles,
            "packages": packages,
            "coverage": round(found / float(total or 1), 3),
            "ready": any(item["ready"] for item in battles),
        })
    return result


def room_suggestion(conn, roomid, include_linked=False):
    """Предложение по одной комнате: то же, что в общем списке."""
    for room in suggest(conn, include_linked=include_linked):
        if room["roomid"] == roomid:
            return room
    return None


def confirm(conn, roomid, battles):
    """Записывает подтверждённые связи. Возвращает число связей.

    battles — [{"gameindex": 1, "positions": [0, 2, 4]}]. Позиции сверяются с
    предложением: подделать запрос и связать произвольные темы нельзя.
    """
    theme_identity.ensure_theme_tables(conn)
    # Считаем предложение и по уже связанным боям: повторное подтверждение
    # тех же позиций — это не ошибка, а тот же результат.
    room = room_suggestion(conn, roomid, include_linked=True)
    if room is None:
        raise ValueError("для комнаты нет предложения")
    by_index = {int(item["gameindex"]): item for item in room["battles"]}
    written = 0
    for item in battles:
        try:
            gameindex = int(item.get("gameindex"))
        except (TypeError, ValueError):
            raise ValueError("некорректный номер боя")
        proposal = by_index.get(gameindex)
        if proposal is None:
            raise ValueError("бой %s не предлагался" % gameindex)
        positions = [int(value) for value in item.get("positions") or []]
        if not proposal.get("positions"):
            raise ValueError("бою %s не нашлось пакета" % gameindex)
        if positions != proposal["positions"]:
            raise ValueError("позиции боя %s не совпадают с предложением" % gameindex)
        conn.execute(
            "DELETE FROM battle_themes WHERE roomid = ? AND gameindex = ? AND source = ?",
            (roomid, gameindex, SOURCE))
        for position, place in enumerate(_places(conn, proposal["libraryid"], positions)):
            conn.execute(
                "INSERT OR REPLACE INTO battle_themes "
                "(roomid, gameindex, source, position, themeid, version) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (roomid, gameindex, SOURCE, position, place["themeid"],
                 place["version"]))
            written += 1
    return written


def _places(conn, libraryid, positions):
    """Темы пакета по позициям — из последней ревизии."""
    revision = conn.execute(
        "SELECT MAX(revision) FROM package_revisions WHERE libraryid = ?",
        (libraryid,)).fetchone()[0]
    result = []
    for position in positions:
        row = conn.execute(
            "SELECT themeid, version FROM package_themes "
            "WHERE libraryid = ? AND revision = ? AND position = ?",
            (libraryid, revision, position)).fetchone()
        if row is None:
            raise ValueError("в пакете нет позиции %s" % position)
        result.append({"themeid": row["themeid"], "version": row["version"]})
    return result