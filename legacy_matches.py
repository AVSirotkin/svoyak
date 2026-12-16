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
    """Что уже связано: {(комната, бой): [{"position", "themeid"}, …]}.

    Позиции боя важны сами по себе: если две темы боя записаны одним themeid,
    бой всё равно связан по обеим позициям, и страница не должна терять одну
    из них.
    """
    try:
        rows = list(conn.execute(
            "SELECT roomid, gameindex, position, themeid FROM battle_themes "
            "ORDER BY roomid, CAST(gameindex AS INTEGER), position"))
    except sqlite3.Error:
        return {}
    linked = {}
    for row in rows:
        key = (row["roomid"], str(row["gameindex"]))
        linked.setdefault(key, []).append({"position": row["position"],
                                           "themeid": row["themeid"]})
    return linked


def _assign(titles, index):
    """Раскладка боя: какие темы из какого пакета и на каких позициях.

    Бой мог собирать не только из одного пакета, поэтому раскладка — это
    список частей, по части на пакет. Основным считаем пакет, который
    покрывает больше тем; остальные темы добираем из других пакетов, следя,
    чтобы позиция внутри пакета не повторилась.
    """
    by_package = {}
    for title in titles:
        for place in index.get(lib.theme_title_key(title), []):
            by_package.setdefault(place["libraryid"], {}).setdefault(
                title, []).append(place)
    repeat = [title for title in titles if titles.count(title) > 1]
    best = None
    for primary in by_package:
        candidate = _assign_with_primary(titles, by_package, primary)
        if best is None or _score(candidate) > _score(best):
            best = candidate
    if best is None:
        best = {"parts": [], "items": [], "choices": [], "missing": list(titles),
                "duplicate": repeat, "coverage": 0.0, "ready": False}
    if repeat:
        best["duplicate"] = repeat
        best["ready"] = False
    return best


def _score(assignment):
    """Больше найденных тем — лучше; при равенстве меньше пакетов."""
    found = sum(len(part["positions"]) for part in assignment["parts"])
    return (found, -len(assignment["parts"]))


def _assign_with_primary(titles, by_package, primary):
    used = {}
    chosen = {}
    for title in titles:
        for place in by_package[primary].get(title) or []:
            if place["position"] in used.get(primary, set()):
                continue
            chosen[title] = place
            used.setdefault(primary, set()).add(place["position"])
            break
    others = [libraryid for libraryid in by_package if libraryid != primary]
    for title in titles:
        if title in chosen:
            continue
        for libraryid in [primary] + sorted(others):
            taken = used.setdefault(libraryid, set())
            for place in by_package[libraryid].get(title) or []:
                if place["position"] in taken:
                    continue
                chosen[title] = place
                taken.add(place["position"])
                break
            if title in chosen:
                break
    parts = []
    by_library = {}
    missing = []
    items = []
    for title in titles:
        place = chosen.get(title)
        if place is None:
            missing.append(title)
            continue
        part = by_library.get(place["libraryid"])
        if part is None:
            part = {"libraryid": place["libraryid"], "package": place["package"],
                    "positions": []}
            by_library[place["libraryid"]] = part
            parts.append(part)
        part["positions"].append(place["position"])
        # Порядок боя: в бою темы могли идти через пакет, поэтому запоминаем
        # последовательность отдельно от группировки по пакетам.
        items.append({"libraryid": place["libraryid"],
                      "position": place["position"]})
    found = len(titles) - len(missing)
    # Одноимённых тем в пакете бывает несколько: какая из них игралась, по
    # названию не понять, но ведущий может знать позицию. Показываем все
    # варианты, чтобы он выбрал нужный.
    choices = []
    for number, title in enumerate(titles):
        if title not in chosen:
            continue
        options = []
        seen = set()
        for entry in by_package.values():
            for place in entry.get(title) or []:
                pair = (place["libraryid"], place["position"])
                if pair in seen:
                    continue
                seen.add(pair)
                options.append({"libraryid": place["libraryid"],
                                "package": place["package"],
                                "position": place["position"],
                                "themeid": place["themeid"]})
        if len(options) < 2:
            continue
        options.sort(key=lambda option: (option["libraryid"], option["position"]))
        chosen_place = chosen[title]
        choices.append({
            "index": number,
            "title": title,
            "options": options,
            "selected_libraryid": chosen_place["libraryid"],
            "selected_position": chosen_place["position"],
        })
    return {
        "parts": parts,
        "items": items,
        "choices": choices,
        "missing": missing,
        "duplicate": [],
        "coverage": round(found / float(len(titles) or 1), 3),
        "ready": not missing,
    }


def _current(row, place_by_id):
    """Где стоит связь боя: позиция боя и место темы в библиотеке."""
    place = place_by_id.get(row["themeid"]) or {}
    return {
        "position": row["position"],
        "themeid": row["themeid"],
        "title": place.get("title") or "",
        "package": place.get("package") or "",
        "libraryid": place.get("libraryid"),
        "place": place.get("position"),
    }


def _catalog(assignment, catalog_by_library):
    """Все темы пакетов боя: из чего администратор выбирает вручную.

    Подсказка ищет тему по названию, а название могло измениться или
    отличаться. Тогда ведущий может указать позицию сам, поэтому в списке
    лежат все темы пакета, а не только совпавшие.
    """
    entries = []
    seen = set()
    for part in assignment["parts"]:
        places = catalog_by_library.get(part["libraryid"]) or {}
        for position in sorted(places):
            place = places[position]
            pair = (place["libraryid"], place["position"])
            if pair in seen:
                continue
            seen.add(pair)
            entries.append({"libraryid": place["libraryid"],
                            "package": place["package"],
                            "position": place["position"],
                            "title": place["title"],
                            "themeid": place["themeid"]})
    return entries


def suggest(conn, include_linked=False, room=None):
    """Комнаты, где есть несыгранные связи: по боям — пакет и позиции.

    Уже связанные бои и бои без результата не предлагаем. Бой, которому не
    нашлось пакета, остаётся в списке с пустыми позициями: так видно, каким
    комнатам нужен пакет.

    room — показать одну комнату целиком, вместе со связанными боями: так
    можно перепроверить уже «исправленную» комнату и переписать неверную
    привязку.
    """
    index = library_index(conn)
    by_place = {}
    place_by_id = {}
    catalog_by_library = {}
    for places in index.values():
        for place in places:
            by_place[(place["libraryid"], place["position"])] = place["themeid"]
            place_by_id.setdefault(place["themeid"], place)
            catalog_by_library.setdefault(place["libraryid"], {}).setdefault(
                place["position"], place)
    layouts = lib.legacy_layouts(conn)
    played = _played(conn)
    linked = _linked(conn)
    keys_by_id = {}
    try:
        for row in conn.execute("SELECT themeid, title_key FROM themes"):
            keys_by_id[row["themeid"]] = row["title_key"]
    except sqlite3.Error:
        keys_by_id = {}
    if room is not None:
        include_linked = True
    rooms = {}
    for (roomid, gameindex), game in layouts.items():
        if room is not None and roomid != room:
            continue
        place = (roomid, gameindex)
        if place not in played:
            continue
        titles = [title for title in game.get("titles") or [] if title.strip()]
        if not titles:
            continue
        entry = linked.get((roomid, str(gameindex))) or []
        by_position = {row["position"]: row["themeid"] for row in entry}
        themeids = [row["themeid"] for row in entry]
        # Сверяем по позициям боя, а не по «сколько разных themeid набралось»:
        # две темы боя могут указывать на одну тему пакета (одноимённые), и
        # связь при этом стоит на месте.
        unlinked = []
        for number, title in enumerate(titles):
            themeid = by_position.get(number)
            key = lib.theme_title_key(title)
            candidates = {place["themeid"] for place in index.get(key) or []}
            if themeid is None or themeid not in candidates:
                unlinked.append(title)
        if not include_linked and not unlinked:
            continue
        best = _assign(titles, index)
        # Текущая связь может указывать на тему, которой уже нет в библиотеке
        # (пакет переехал в новую ревизию). Тогда подставлять предлагаемую
        # позицию нельзя: это молча переписало бы связь.
        reachable = set()
        for chosen_place in best["items"]:
            themeid = by_place.get(
                (chosen_place["libraryid"], chosen_place["position"]))
            if themeid is not None:
                reachable.add(themeid)
        for choice in best["choices"]:
            for option in choice["options"]:
                reachable.add(option["themeid"])
        stray = [themeid for themeid in themeids if themeid not in reachable]
        # Что записано в связях: показываем в таблице именно это, иначе после
        # подтверждения в колонках осталось бы предложение, а не факт.
        linked_parts = []
        by_library = {}
        for themeid in themeids:
            found_place = place_by_id.get(themeid)
            if found_place is None:
                continue
            part = by_library.get(found_place["libraryid"])
            if part is None:
                part = {"libraryid": found_place["libraryid"],
                        "package": found_place["package"],
                        "positions": []}
                by_library[found_place["libraryid"]] = part
                linked_parts.append(part)
            part["positions"].append(found_place["position"])
        item = {
            "gameindex": gameindex,
            "titles": titles,
            "players": list(game.get("players") or []),
            "parts": best["parts"],
            "linked_parts": linked_parts,
            "items": best["items"],
            "choices": best["choices"],
            "missing": best["missing"],
            "duplicate": best["duplicate"],
            "coverage": best["coverage"],
            "ready": best["ready"],
            "linked": len(titles) - len(unlinked),
            "unlinked": unlinked,
            "themeids": themeids,
            # Текущая привязка по позициям боя: что именно стоит и где лежит.
            "current": [_current(row, place_by_id) for row in entry],
            # Из чего выбирать вручную: все темы пакетов боя, а не только
            # совпавшие по названию.
            "catalog": _catalog(best, catalog_by_library),
            "stray": stray,
        }
        rooms.setdefault(roomid, []).append(item)
    result = []
    for roomid, battles in sorted(rooms.items()):
        battles.sort(key=lambda item: int(item["gameindex"]))
        total = sum(len(item["titles"]) for item in battles)
        found = sum(len(item["titles"]) - len(item["missing"]) for item in battles)
        packages = sorted({part["libraryid"] for item in battles
                           for part in item["parts"]})
        used = {}
        for battle in battles:
            for themeid in battle.get("themeids") or []:
                used.setdefault(themeid, []).append(battle["gameindex"])
        # В подсказке выбора видно, в каком ещё бою стоит эта же тема: так
        # проще заметить, что в двух боях выбрана одна из одноимённых.
        for battle in battles:
            for choice in battle.get("choices") or []:
                for option in choice["options"]:
                    places = [number for number in used.get(option.get("themeid")) or []
                              if number != battle["gameindex"]]
                    option["battles"] = places
            for place in battle.get("catalog") or []:
                place["battles"] = [
                    number for number in used.get(place.get("themeid")) or []
                    if number != battle["gameindex"]]
        result.append({
            "roomid": roomid,
            "battles": battles,
            "packages": packages,
            "coverage": round(found / float(total or 1), 3),
            "ready": any(item["ready"] for item in battles),
            "repeats": _repeats(battles, index, keys_by_id),
        })
    return result


def _repeats(battles, index, keys_by_id):
    """Темы, привязанные к нескольким боям и имеющие одноимённого двойника.

    Так выглядит промах с одноимёнными темами: в двух боях стоит один и тот
    же themeid, а его двойник из пакета не сыгран ни разу. Повтор без
    двойника — обычная переигровка, о ней не сообщаем.
    """
    places = {}
    for battle in battles:
        for position, themeid in enumerate(battle.get("themeids") or []):
            if themeid is None:
                continue
            title = (battle["titles"][position]
                     if position < len(battle["titles"]) else "")
            places.setdefault(themeid, {"themeid": themeid, "title": title,
                                        "battles": []})
            places[themeid]["battles"].append(battle["gameindex"])
    result = []
    for themeid, entry in places.items():
        if len(entry["battles"]) < 2:
            continue
        key = keys_by_id.get(themeid)
        twins = {place["themeid"] for place in index.get(key) or []}
        if len(twins) < 2:
            continue
        result.append(entry)
    return result


def room_suggestion(conn, roomid, include_linked=False):
    """Предложение по одной комнате: то же, что в общем списке."""
    for room in suggest(conn, include_linked=include_linked, room=roomid):
        if room["roomid"] == roomid:
            return room
    return None


def confirm(conn, roomid, battles):
    """Записывает подтверждённые связи. Возвращает число связей.

    battles — [{"gameindex": 1, "items": [{"libraryid": 8, "position": 0}, …]}],
    порядок items — порядок тем в бою. Бой может быть собран из нескольких
    пакетов. Каждая пара «пакет + позиция» проверяется: на этой позиции
    должна стоять тема с тем же названием, что и в бою. Поэтому подделать
    запрос нельзя, а выбрать другую из одноимённых тем — можно.
    """
    theme_identity.ensure_theme_tables(conn)
    # Считаем предложение и по уже связанным боям: повторное подтверждение
    # тех же позиций — это не ошибка, а тот же результат.
    room = room_suggestion(conn, roomid, include_linked=True)
    if room is None:
        raise ValueError("для комнаты нет предложения")
    by_index = {int(item["gameindex"]): item for item in room["battles"]}
    index = library_index(conn)
    pair_place = {}
    for places in index.values():
        for candidate in places:
            pair_place[(candidate["libraryid"], candidate["position"])] = candidate
    written = 0
    for item in battles:
        gameindex = _number(item.get("gameindex"), "некорректный номер боя")
        proposal = by_index.get(gameindex)
        if proposal is None:
            raise ValueError("бой %s не предлагался" % gameindex)
        titles = proposal["titles"]
        if not proposal["items"]:
            raise ValueError("бою %s не нашлось пакета" % gameindex)
        items = item.get("items")
        if not isinstance(items, list) or len(items) != len(titles):
            raise ValueError("в бое %s должно быть %s тем" % (gameindex, len(titles)))
        # Ручная привязка: ведущий сам указывает позицию, потому что название
        # в записи боя могло отличаться. Тогда проверяем только, что такая
        # позиция в пакете существует.
        manual = bool(item.get("allow_mismatch"))
        resolved = []
        for number, choice in enumerate(items):
            if not isinstance(choice, dict):
                raise ValueError("некорректная тема в бое %s" % gameindex)
            libraryid = _number(choice.get("libraryid"), "некорректный пакет")
            place = _number(choice.get("position"), "некорректная позиция")
            title = titles[number]
            key = lib.theme_title_key(title)
            found = None
            for candidate in index.get(key) or []:
                if (candidate["libraryid"], candidate["position"]) == (libraryid, place):
                    found = candidate
                    break
            if found is None and manual:
                found = pair_place.get((libraryid, place))
            if found is None:
                raise ValueError(
                    "тема «%s» не стоит на позиции %s в пакете %s"
                    % (title, place, libraryid))
            resolved.append(found)
        # Решение администратора главнее: связи боя, поставленные планом или
        # протоколом, заменяем целиком, иначе один и тот же бой считался бы
        # прочитанным дважды.
        conn.execute(
            "DELETE FROM battle_themes WHERE roomid = ? AND gameindex = ?",
            (roomid, gameindex))
        for position, place in enumerate(resolved):
            conn.execute(
                "INSERT OR REPLACE INTO battle_themes "
                "(roomid, gameindex, source, position, themeid, version) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (roomid, gameindex, SOURCE, position, place["themeid"],
                 place["version"]))
            written += 1
    return written


def _number(value, message):
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(message)