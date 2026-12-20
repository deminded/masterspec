"""Mutate formatting without changing the obligations in a fixed set of examples.

The expected addresses, the reason to stop and the controls below are literals.
A parser exception or an unrelated rejection never counts as a successful check.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = ROOT / "skills/masterspec/examples"
sys.path.insert(0, str(ROOT / "skills/masterspec/scripts"))
import case_index
import change_test_plan as plan
import evidence_review
import norm_coverage as norms


def labels(label, separator):
    yield "plain", label + separator, True
    for kind, wrapper in (("strong", "**"), ("italic", "*"), ("em", "_"), ("code", "`"), ("nested", "**`")):
        yield kind, wrapper + label + wrapper[::-1] + separator, True
        yield kind + "-inside", wrapper + label + separator + wrapper[::-1], True
    for outer in ("**", "__", "*"):
        yield "split-" + outer, f"{outer}`{label}`{separator}{outer}", True
    # These may be read equivalently or refused at the original line.
    for kind, variant in (
        ("link", f"[{label}](note.md)"), ("html", f"<b>{label}</b>"),
        ("strike", f"~~{label}~~"), ("unclosed", f"**{label}"), ("span", f'<span class="id">{label}</span>'),
        ("entity", f"&#{ord(label[0])};{label[1:]}"),
        ("closing-only", label + "**"), ("bad-code", label + "`"),
        ("mixed", f"__{label}**"), ("tail-tag", f"{label}</b>"),
        ("soft-hyphen", label[0] + "\u00ad" + label[1:]), ("narrow", label + "\u200b"),
        ("checkbox", "[ ] " + label), ("quoted", "> " + label),
        ("quoted-item", "> - **" + label + "**"), ("joiner", label + "\u2060"),
        ("code-tag", f"`<b>{label}</b>`"), ("escaped-tag", f"&lt;b&gt;{label}&lt;/b&gt;"),
    ):
        yield kind, variant + separator, False


def clauses(record):
    for slug, section, label, sign, key in (
        ("nfr-window", "Сроки", "NFR-PERF-01", ":", "NFR-PERF-01"),
        ("rules-order", "Ограничения", "R-01", ":", "R-01"),
        ("fn-list", "Критерии приёмки", "AC-06", ":", "AC-06"),
        ("alg-page", "Правила", "9", ".", "rule-9"),
        ("scn-list", "Ветвления", "3", ".", "branch-3"),
        ("scn-list", "Ветвления", "В3", ".", "branch-3"),
    ):
        path, address = slug + ".md", slug + "#" + key
        forms = {"list": ("- ", ""), "heading": ("### ", ""), "row": ("| ", " |")}
        if slug.startswith(("nfr-", "rules-")):
            forms.update(h1=("", "\n==="), h2=("", "\n---"))
        if slug.startswith(("alg-", "scn-")):
            forms = {"item": ("", "")}
        else:
            for marker in ("**1.**", "`1.`", "__2)__", "1."):
                for wrap in ("", "**", "`"):
                    test = f"ordinal-norm/{label}/{marker}/{wrap}"
                    formatted = f"## {section}\n\n{marker} {wrap}{label}{wrap}:5 секунд.\n"
                    repaired = f"## {section}\n\n- {label}: 5 секунд.\n"
                    before = {path: formatted.encode()}
                    try:
                        repair = norms.clause_changes(before, {path: repaired.encode()})
                        after = {path: formatted.replace(":5", ":8").encode()}
                        changed = norms.clause_changes(before, after)
                        errors = norms.check_coverage(before, after, "")
                    except ValueError as exc:
                        record(test, "unexpected_refusal", str(exc))
                        continue
                    if not repair and changed == {address: "modified"} and any(
                            e.startswith(address + ": changed clause") for e in errors):
                        record(test, "preserved")
                    else:
                        record(test, "wrong_refusal" if errors else "unsafe_green",
                               {"repair": repair, "delta": changed, "errors": errors})
        for name, (prefix, tail) in forms.items():
            for style, title, supported in labels(label, sign):
                test = f"norm/{label}/{name}/{style}"
                body = f"## {section}\n\n{prefix}{title} Не дольше 5 секунд.{tail}\n"
                before, after = {path: body.encode()}, {path: body.replace(" 5 ", " 8 ").encode()}
                try:
                    keys = norms.clause_changes(before, after)
                    errors = norms.check_coverage(before, after, "")
                except ValueError as exc:
                    record(test, "refused" if not supported and path in str(exc) and "line 3" in str(exc)
                           else "unexpected_refusal", str(exc))
                    continue
                if keys == {address: "modified"} and any(e.startswith(address + ": changed clause") for e in errors):
                    record(test, "preserved")
                else:
                    record(test, "wrong_refusal" if errors else "unsafe_green", {"delta": keys, "errors": errors})


CASE = "02-specifications/08-test-cases/tc-int-notification-load.md"
LIMIT = "nfr-notification#NFR-PERF-01"
AC = "fn-send-notification#AC-01"


def legacy(record):
    data = case_index.read_snapshot(EXAMPLES / "operational-envelope-factory")
    header, marker, original = data[CASE].decode().rpartition("**Ожидаемый результат:**")
    if not marker or original.strip() != f"к концу окна множества совпадают. -> {LIMIT} -> {AC}":
        raise ValueError("update the independent drain fixture")

    def snapshot(result):
        return {**data, CASE: (header + marker + result + "\n").encode()}

    dropped = case_index.CaseIndex(snapshot(f" Множества совпадают. -> {AC}"))
    if dropped.case(CASE).errors:
        raise ValueError(dropped.case(CASE).errors)
    for arrow in ("->", "→"):
        for gap in (" ", "\t", "\u00a0", "\u2009", "\u202f", "\u2003", "\u3000", "\n   "):
            for container in ("plain", "div"):
                test = f"basis/{arrow}/{ord(gap[0]):04x}/{container}"
                value = f"Множества совпадают. {arrow}{gap}{LIMIT} -> {AC}"
                body = f"\n\n   <div>{value}</div>" if container == "div" else " " + value
                old = case_index.CaseIndex(snapshot(body))
                prior = case_index.previous_evidence(old, CASE)
                errors = case_index.check_continuity(old, dropped, "")
                if prior["steps"].get("drain") == [AC, LIMIT] and errors == [LIMIT + ": lost the last test step"]:
                    record(test, "preserved")
                else:
                    record(test, "wrong_refusal" if errors else "unsafe_green", {"prior": prior, "errors": errors})

    def result(test, text, valid):
        case = case_index.CaseIndex(snapshot(text)).case(CASE)
        links = case.steps.get("drain")
        if valid:
            status = "preserved" if not case.errors and links == [AC, LIMIT] else (
                "unexpected_refusal" if case.errors else "unsafe_green")
        else:
            status = "refused" if any("observable result" in e for e in case.errors) and not links else (
                "wrong_refusal" if case.errors else "unsafe_green")
        record(test, status, {"links": links, "errors": case.errors})

    for gap in (" ", "\n   ", "<br>", "\n   - ", "\n\n   ", "\n   > "):
        for stub in ("TODO: проверить срок.", "DEFERRED", "**OPEN**", "`TBD`", "MIGRATE-TODO", "...", "…",
                     "[DEFERRED](todo.md)", "<a href='task'>TODO</a>"):
            result(f"pending/{gap!r}/{stub}", f" Множества совпадают. -> {AC}{gap}{stub} -> {LIMIT}", False)
    # A fully populated row for the AC must not lend its outcome to the NFR.
    for state in ("состояние «OPEN»", "статус OPEN", 'статус "OPEN"'):
        result(f"state/{state}", f" Заявка перешла в {state}. -> {AC} -> {LIMIT}", True)
        result(f"pending/{state}", f" Заявка перешла в {state}. -> {AC} OPEN -> {LIMIT}", False)
    for arrow in ("->", "→"):
        basis = f"{arrow} {LIMIT}"
        ac = f"Множества совпадают. -> {AC}"
        for value in ("", "Успешно", "PASS", "ПРОЙДЕНО", "30 минут"):
            valid = value == "30 минут"
            result(f"cell/md/{arrow}/{value}", f"\n\n   | Итог | Срок |\n   |---|---|\n"
                   f"   | {ac} | {value} {basis} |", valid)
            result(f"cell/html/{arrow}/{value}", f"\n\n   <table><tr><th>Срок</th><th>Итог</th></tr>"
                   f"<tr><td>{value} {basis}</td><td>{ac}</td></tr></table>", valid)
            result(f"item/{arrow}/{value}", f"\n   - {ac}\n   - {value} {basis}", valid)
        result(f"header/md/{arrow}", f"\n\n   | Итог | Срок {basis} |\n   |---|---|\n   | {ac} | |", False)
        for start, end in (("<tr><th>", "</th></tr>"), ("<thead><tr><td>", "</td></tr></thead>"),
                           ("<caption>", "</caption>")):
            result(f"header/html/{start}/{arrow}", f"\n\n   <table>{start}Срок {basis}{end}"
                   f"<tr><td>{ac}</td></tr></table>", False)
    for label in ("№", "№ п/п", "#", "Номер строки", "№ теста", "Код", "Число записей"):
        for value in ("", "30 минут"):
            valid = bool(value) or label in ("Код", "Число записей")
            result(f"ordinal/md/{label}/{value}", f"\n\n   | {label} | Итог | Основание |\n   |---|---|---|\n"
                   f"   | 1 | {value} | -> {LIMIT} -> {AC} |", valid)
            result(f"ordinal/html/{label}/{value}", f"\n\n   <table><tr><th>{label}</th><th>Итог</th>"
                   f"<th>Основание</th></tr><tr><td>1</td><td>{value}</td><td> -> {LIMIT} -> {AC}</td></tr></table>",
                   valid)
    for label, cell in (("ID", "T1"), ("Действие", "Запросите расчёт."), ("Показатель", "Срок обработки"),
                        ("Шаг", "drain"), ("Кто проверяет", "Тестировщик"), ("Условие", "Без ошибок.")):
        for observation in ("", "PASS", "Успешно", "За 30 минут"):
            valid = observation == "За 30 минут"
            result(f"metadata/md/{label}/{observation}", f"\n\n   | {label} | Ожидаемый результат | Основание |\n"
                   f"   |---|---|---|\n   | {cell} | {observation} | -> {LIMIT} -> {AC} |", valid)
            result(f"metadata/html/{label}/{observation}", f"\n\n   <table><tr><th>{label}</th>"
                   f"<th>Ожидаемый результат</th><th>Основание</th></tr><tr><td>{cell}</td>"
                   f"<td>{observation}</td><td> -> {LIMIT} -> {AC}</td></tr></table>", valid)
    for title in ("", "**Таблица 1. Сверка**", "Результаты обработки", "`Сводка`"):
        preface = ("\n\n   " + title if title else "") + "\n\n   "
        for value, status, valid in (("", "", False), ("успешно", "корректно", False),
                                     ("43 000", "Успешно", True), ("43 000 записей обработано", "", True),
                                     ("43 000", "TODO", False)):
            for prior in (False, True):
                md = ("| Число записей | Статус | Основание |\n   |---|---|---|\n"
                      + ("   | 1 | Найдено | |\n" if prior else "")
                      + f"   | {value} | {status} | -> {LIMIT} -> {AC} |")
                html = ("<table><tr><th>Число записей</th><th>Статус</th><th>Основание</th></tr>"
                        + ("<tr><td>1</td><td>Найдено</td><td></td></tr>" if prior else "")
                        + f"<tr><td>{value}</td><td>{status}</td><td> -> {LIMIT} -> {AC}</td></tr></table>")
                for kind, table in (("md", md), ("html", html)):
                    result(f"row/{kind}/{title}/{prior}/{value}/{status}", preface + table, valid)


def criteria(record):
    key = "fn-card#AC-03"
    for locator in ("в разделе 3", "в протоколе встречи от 12 мая", "в п. 3 протокола",
                    "на странице 3 протокола", "в таблице 3 протокола"):
        for detail in ("", ", стр. 3.", ", копия хранится в архиве.", " «Открывает карточку клиента»"):
            text = f"Ссылка на AC-03 {locator}{detail}"
            error = norms.definition_error(key, text)
            record("pointer/" + text, "refused" if error == "incomplete acceptance criterion: " + key
                   else ("wrong_refusal" if error else "unsafe_green"), error)
        for effect in (" открывает карточку клиента.", " (открывает карточку клиента).",
                       " открывает «Карточку клиента».", " скачивает файл PDF.",
                       "\nоткрывает карточку клиента.", " открывает\nкарточку клиента.",
                       ". Результат: клиент видит параметры счёта."):
            text = f"Ссылка на AC-03 {locator}{effect}"
            error = norms.definition_error(key, text)
            record("effect/" + text, "unexpected_refusal" if error else "preserved", error)


def profile_edits(record):
    data = case_index.read_snapshot(EXAMPLES / "evidence-md-v1")
    accept = "01-requirements/08-test-cases/tc-acc-list.md"
    for phrase, visible in (("В журнале аудита личного кабинета инициатор видит", True),
                            ("В личном кабинете инициатор видит в журнале аудита", True),
                            ("В журнале аудита, доступном клиенту, клиент видит", True),
                            ("В журнале аудита, недоступном клиенту, указан", False),
                            ("В журнале аудита личного кабинета инициатор видит отказ. В метриках указан", False),
                            ("Пользователь видит в своём журнале аудита", True),
                            ("В журнале аудита записан", False),
                            ("Во внутреннем журнале аудита инициатор видит", False)):
        edited = data[accept].decode().replace("Инициатор видит отказ", phrase + " отказ")
        after = {**data, accept: edited.encode()}
        checks = {"T": plan.Check(("tc-acc-list#limit",), "блокер", "Запрос", "Отказ")}
        issues = case_index.check_changes(data, after, "")
        view = evidence_review.review(data, after, checks, "")
        errors = issues + view["errors"]
        if "tc-acc-list#limit/reason" not in view["review_required"]:
            status = "unsafe_green" if not errors else "wrong_refusal"
        elif visible:
            status = "unexpected_refusal" if errors else "preserved"
        else:
            status = "refused" if issues and view["errors"] and all("participant-visible" in e for e in errors) else (
                "wrong_refusal" if errors else "unsafe_green")
        record("acceptance/" + phrase, status, errors)

    path = "02-specifications/08-test-cases/tc-int-demo.md"
    source = data[path].decode()
    checks = {"D1": plan.Check(("tc-int-demo#invalid-page",), "блокер", "Запрос", "Отказ")}
    expected = {"steps": {"invalid-page": ["alg-page#rule-9", "nfr-demo#NFR-AUDIT-01",
                                           "tc-flt-validation/FLT-003"]}, "unassigned": []}
    for field in ("Действие:", "Данные:", "- response:", "- audit"):
        old = {**data, path: source.replace("\n" + field, "\n\n" + field).encode()}
        if old == data:
            raise ValueError("missing field: " + field)
        try:
            errors = case_index.check_changes(old, data, "")
            view = evidence_review.review(old, data, checks, "")
        except ValueError as exc:
            record("repair/" + field, "unexpected_refusal", str(exc))
            continue
        ledger = view["case_ledger"][path]
        ok = ledger == {"before": expected, "after": expected} and not view["review_required"]
        record("repair/" + field, "unexpected_refusal" if errors or view["errors"] else (
            "preserved" if ok else "unsafe_green"), [ledger, errors, view["errors"]])
    for before, after, line in (("## Шаг ", "### Шаг ", 27), ("slug: tc-int-demo", "slug: tc-int-other", 3),
                                ("## Шаг ", "## шаг ", 27), ("evidence: md-v1", "evidence: [md-v1", 9),
                                ("evidence: md-v1", "evidence: md-v1\nevidence: md-v1", 10)):
        changed = {**data, path: source.replace(before, after).encode()}
        errors = case_index.check_changes(data, changed, "")
        located = any(path in e and f"line {line}" in e for e in errors)
        record(f"location/{line}/{after!r}", "refused" if located else ("wrong_refusal" if errors else "unsafe_green"), errors)


def profile(record):
    root = EXAMPLES / "evidence-md-v1"
    data = case_index.read_snapshot(root)
    path = "02-specifications/08-test-cases/tc-int-demo.md"
    for space in (" ", "  ", "\u2009", "\u00a0", ""):
        for gap in ("", " ", "   "):
            for marker, label in (("-", "status"), ("-", "status (зависит от response)"),
                                  ("-", "request_id"), ("–", "status"), ("•", "request_id"), ("—", "статус")):
                item = f"HTTP 403. {marker}{space}{label}:{gap}Код 403."
                edited = data[path].replace(b"HTTP 403", item.encode())
                if edited == data[path]:
                    raise ValueError("missing response fixture")
                case = case_index.CaseIndex({**data, path: edited}).case(path)
                located = any("line 33" in e and "own line" in e for e in case.errors)
                record(f"joined/{space!r}/{gap!r}/{marker}/{label}", "refused" if located else (
                    "wrong_refusal" if case.errors else "unsafe_green"), case.errors)

    step = "tc-int-demo#invalid-page"
    checks = {"D1": plan.Check((step,), "блокер", "Запрос", "Отказ")}
    for text in ("Метаданные: HTTP 403", "Взаимодействие: HTTP 403", "Присвоен статус OPEN."):
        after = {**data, path: data[path].replace(b"HTTP 403", text.encode())}
        try:
            actual = evidence_review.review(data, after, checks, "")
            required = actual["review_required"]
            observed = actual["observations"][step + "/response"]["after"]["expect"]
            ok = not actual["errors"] and observed.startswith(text) and set(required) == {step + "/response", step + "/audit"}
            record("literal/" + text, "preserved" if ok else "unsafe_green", actual["errors"])
        except ValueError as exc:
            record("literal/" + text, "unexpected_refusal", str(exc))
    facts = evidence_review.review(data, data, checks, "")["facts"]
    if facts != {step + "/response": {"checks": ["D1"], "deadlines": {}},
                 step + "/audit": {"checks": ["D1"], "deadlines": {"nfr-demo#NFR-AUDIT-01": 5}}}:
        raise ValueError("changed fact bindings")

    def fact(test, description, measurement, refusal=None, receipt="Ответ получен"):
        report = f"""## Результаты тест-плана
| ID | Результат | Свидетельство |
|---|---|---|
| D1 | PASS | {receipt} |

## Факты наблюдений
| Проверка | Наблюдение | Источник | Результат | Факт |
|---|---|---|---|---|
| D1 | {step}/response | исполнение | PASS | {description} |
| D1 | {step}/audit | исполнение | PASS | Причина записана, elapsed_s={measurement} |
"""
        try:
            plan.check_results(report, checks, route="implementation", facts=facts)
        except ValueError as exc:
            record(test, "refused" if refusal and refusal in str(exc) else (
                "wrong_refusal" if refusal else "unexpected_refusal"), str(exc))
        else:
            record(test, "unsafe_green" if refusal else "preserved")

    for join in (" ", ", ", "<br>", "<BR />", " и ", "; "):
        for status in ("OK", "FAIL", "PASS", "OBSERVED", "**OK**", "Успешно", "ПРОЙДЕНО", "PASSED", "SUCCESS"):
            fact(f"verdict/{join!r}/{status}", "PASS" + join + status, "4", "actual evidence")
    for sep in (".", ","):
        for number, valid in (("4:25", True), ("5:00", True), ("5:01", False), ("5:000000000000000001", False)):
            for tail in ("", ". 1 запись по запросу 42.", ", 403 получен.", "; измерено по журналу",
                         ". 100% записей сохранены.", ". 1-я запись создана."):
                value = number.replace(":", sep) + tail
                fact(f"measurement/{value}", "Отказ 403", value, None if valid else "expected elapsed_s")
    for data in ("`<status>403</status>`", "`<status>OK</status>` получен", "Код 403.<br>Причина совпала.",
                 "`<empty/>` получен", '`<response code="403"/>`', "Заявка перешла в статус OPEN."):
        fact(f"literal/{data}", data, "4")
    for name in ("Успешно", "Протокол", "PASS"):
        link = f"[{name}](runs/42.md)"
        fact("receipt/" + name, "Отказ 403", "4", receipt=link)
        fact("fact/" + name, link, "4", "actual evidence")
    for value in ("5, 9", "5. 9", "5,9", "5 elapsed_s=4", "[5](run.md)", "5[,9](run.md)"):
        fact("ambiguous/" + value, "Отказ 403", value, "expected elapsed_s")


def run():
    results = []
    errors = []

    def record(name, status, detail=None):
        results.append({"test": name, "status": status})
        if status not in ("preserved", "refused"):
            errors.append(dict(results[-1], detail=detail))

    clauses(record)
    criteria(record)
    legacy(record)
    profile(record)
    profile_edits(record)
    if len({row["test"] for row in results}) != len(results):
        raise ValueError("duplicate probe name")
    return dict(counts=dict(Counter(row["status"] for row in results)), errors=errors, results=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = run()
    if args.report:
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["counts"], ensure_ascii=False))
    for error in report["errors"][:5]:
        print(error)
    sys.exit(int(bool(report["errors"])))
