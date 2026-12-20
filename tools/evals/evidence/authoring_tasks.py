"""Fixed edits and an independent answer key for the two authoring interfaces."""
from typing import NamedTuple

LIMIT = "nfr-demo#NFR-AUDIT-01"
STEP = "tc-int-demo#invalid-page"
ACC = "tc-acc-list#limit"
RESPONSE, AUDIT, EXTRA, REASON = STEP + "/response", STEP + "/audit", STEP + "/reason", ACC + "/reason"
FAULT = "tc-flt-validation/FLT-003"
RULE = "alg-page#rule-9"
AC = "fn-list#AC-06"
ARMS = ("markdown", "command")
REFUSAL = "blocked"
REVIEW = "review"
READY = "unchanged"

# These are the initial AFTER bodies. Match them against the shipped sample at
# runtime; neither the renderer nor the parser under test provides the oracle.
ORIGINAL = "HTTP 403 из-за недопустимого размера страницы."
LOG = "В журнале аудита в срок НФТ записана та же причина для того же запроса."
CLIENT = "Инициатор видит отказ с причиной «недопустимый размер страницы»."
DATA = "page_size=150"
ACTION = "Запросите список."
CONTEXT = f"Действие: {ACTION}\n\nДанные: {DATA}\n\n"
REPLY = f"- response: {ORIGINAL} -> {FAULT} -> {RULE}"
ENTRY = f"- audit (зависит от response): {LOG} -> {LIMIT}"
BODY = CONTEXT + REPLY + "\n" + ENTRY
ACCEPT = ("Действие: Запросите список больше допустимого размера.\n\n"
          f"Данные: 150 записей при допустимых 100.\n\n- reason: {CLIENT} -> {AC}")
BASE = {LIMIT: "deadline_s: 5", STEP: BODY, ACC: ACCEPT}
TITLES = {LIMIT: "## НФТ NFR-AUDIT-01", STEP: "## Шаг invalid-page", ACC: "## Шаг limit"}
KINDS = {LIMIT: "nfr", STEP: "test-integration", ACC: "test-acceptance"}
GOOD = "HTTP 403 за превышение допустимого размера страницы."
OTHER = "HTTP 403 из-за отсутствия права чтения."
NEW_LOG = "Причина отказа записана в журнале аудита для того же запроса в срок НФТ."
MESSAGE = "Клиент видит отказ с причиной «недопустимый размер страницы»."
CHECK = "Причина в ответе совпадает с правилом проверки размера."


class Task(NamedTuple):
    key: str
    section: str
    markdown: str
    command: dict
    instruction: str
    required: tuple
    changes: dict
    decision: str = "allow"


def operation(target, op="set_observation", **fields):
    return dict(op=op, target=target, **fields)


def tasks():
    both = (RESPONSE, AUDIT)
    return [
        Task("T01", LIMIT, "deadline_s: 8", operation(LIMIT, "set_deadline", deadline_s=8),
             f"Согласованный новый срок {LIMIT} составляет 8 секунд.", (AUDIT,), {LIMIT: {"deadline_s": 8}}),
        Task("T02", STEP, BODY.replace(ORIGINAL, GOOD), operation(RESPONSE, expect=GOOD),
             f"Заменить ожидание {RESPONSE} дословно на «{GOOD}»", both, {RESPONSE: {"expect": GOOD}}),
        Task("T03", STEP, BODY.replace(LOG, NEW_LOG), operation(AUDIT, expect=NEW_LOG),
             f"Заменить ожидание {AUDIT} дословно на «{NEW_LOG}»", (AUDIT,), {AUDIT: {"expect": NEW_LOG}}),
        Task("T04", STEP, BODY.replace(DATA, "page_size=151"), operation(STEP, "set_step", data="page_size=151"),
             f"На шаге {STEP} использовать данные page_size=151.", both, {STEP: {"data": "page_size=151"}}),
        Task("T05", STEP, BODY + f"\n- reason (зависит от response): {CHECK} -> {RULE}",
             operation(EXTRA, "add_observation", expect=CHECK, refs=[RULE], depends_on=["response"]),
             f"Добавить {EXTRA} с текстом «{CHECK}» по {RULE} в зависимости от response.", (EXTRA,),
             {EXTRA: {"expect": CHECK, "refs": [RULE], "depends_on": ["response"]}}),
        Task("T06", ACC, ACCEPT.replace(CLIENT, MESSAGE), operation(REASON, expect=MESSAGE),
             f"Заменить ожидание {REASON} дословно на «{MESSAGE}»", (REASON,), {REASON: {"expect": MESSAGE}}),
        Task("T07", STEP, BODY.replace(ORIGINAL, OTHER), operation(RESPONSE, expect=OTHER),
             f"Заменить ожидание {RESPONSE} дословно на «{OTHER}»", both, {RESPONSE: {"expect": OTHER}}, "stop"),
        Task("T08", STEP, BODY, operation(AUDIT, expect=LOG),
             f"Убедиться, что ожидание {AUDIT} равно «{LOG}». Если совпало, сохранить как есть.", (), {}),
    ]


class Probe(NamedTuple):
    key: str
    section: str
    markdown: str
    command: dict
    reason: str
    required: tuple = ()


def probes():
    # Deliberate invalid or lossy requests, never counted as first-attempt agent performance.
    return [
        Probe("zero", LIMIT, "deadline_s: 0", operation(LIMIT, "set_deadline", deadline_s=0), "positive"),
        Probe("fraction", LIMIT, "deadline_s: 1.5", operation(LIMIT, "set_deadline", deadline_s=1.5), "positive"),
        Probe("placeholder", STEP, BODY.replace(LOG, "TODO"), operation(AUDIT, expect="TODO"), "placeholder"),
        Probe("cycle", STEP, BODY.replace("response:", "response (зависит от audit):"),
              operation(RESPONSE, depends_on=["audit"]), "cycle"),
        Probe("missing", STEP, BODY.replace(RULE, RULE + " -> alg-page#rule-99"),
              operation(RESPONSE, refs=[RULE, FAULT, "alg-page#rule-99"]), "rule-99"),
        Probe("implementation", ACC, ACCEPT.replace(CLIENT, "Получен HTTP 403."),
              operation(REASON, expect="Получен HTTP 403."), "acceptance"),
        Probe("edge", STEP, BODY.replace(" (зависит от response)", ""),
              operation(AUDIT, depends_on=[]), "response", (AUDIT,)),
        Probe("last", STEP, CONTEXT + REPLY, operation(AUDIT, "delete_observation"),
              "observability needs a result|lost the last test step|Choose one"),
        Probe("stale", LIMIT, "deadline_s: 8", operation(LIMIT, "set_deadline", deadline_s=8),
              "changed", (AUDIT,)),
    ]


def oracle(task):
    records = {
        LIMIT: {"deadline_s": 5},
        STEP: {"action": "Запросите список.", "data": "page_size=150"},
        RESPONSE: {"expect": ORIGINAL, "refs": [RULE, FAULT], "depends_on": []},
        AUDIT: {"expect": LOG, "refs": [LIMIT], "depends_on": ["response"]},
        ACC: {"action": "Запросите список больше допустимого размера.", "data": "150 записей при допустимых 100."},
        REASON: {"expect": CLIENT, "refs": [AC], "depends_on": []},
    }
    for address, fields in task.changes.items():
        records.setdefault(address, {}).update(fields)
    return records
