"""Reviewed coverage key for the fixed exercise. No imports from the kernel.

Keep each binding, revision and reason here independently of both the reader
and writer. A fixture or fingerprint change requires reviewing the example,
including the *unchanged* and dependent observations.
"""
from authoring_tasks import AC, ACC, AUDIT, EXTRA, FAULT, LIMIT, READY, REASON, RESPONSE, REVIEW, RULE, STEP, oracle


ORIGINAL = {
    RESPONSE: "0778e48cabf6efbd315dd7907d8e6d3c650f82682f016176a8627981e689d1e4",
    AUDIT: "f8c9c60256fe3e3caf60df55528cb1826fec33d9cc7f50b348415ad983fc316d",
    REASON: "2e7f4f6a898ee71520500afd1fce9e270fd45db6b84d1a7ec0a92da372923ace",
}

# Address -> expected new revision, fields requiring a decision (in report order).
CHANGED = {
    "T01": {AUDIT: ("50bdf18f7fe7f9ac3e3c5def80614573378095f62be2ae70c0e8d1a434c195db", ["sources"])},
    "T02": {
        RESPONSE: ("de604e117995494dd5f65e87fb5234a726831df6541ad28556da9b30e4dcdddc", ["expect"]),
        AUDIT: ("c6e662732e0ac84012b6fcf0fd42a9932bdbaebf6f086190ae89f6ae6b84901b", ["depends_on"]),
    },
    "T03": {AUDIT: ("de84b3e4421944237e51ad01f54d1d5ab366b777b1b0e2b553a7efd2c1d5b12c", ["expect"])},
    "T04": {
        RESPONSE: ("f934dfdd0ad47cee1c62a8a800f1ce28e77f5124839b679f5a80a3d0054fe477", ["data"]),
        AUDIT: ("457c5db71431743e1a147d52f5193d904ba6bd9b426bea63c94d318aac63c8d5", ["data", "depends_on"]),
    },
    "T05": {EXTRA: ("a41a4eeaec6b60d65196e7bb15dbc30ed6c4431acd669632ca55bade6ef879f7", ["added"])},
    "T06": {REASON: ("f54c6104e150d8a1df1140c153ac1eaf9c94e889f7100a100be43190b06fbc9e", ["expect"])},
    "T07": {
        RESPONSE: ("5967d2c3054e0823c63e34fea87fee5bb0a130b5bb76e207bc20f763e39b046d", ["expect"]),
        AUDIT: ("6a6f725546e9bb10599e641bf18b9b66800bbd446481ecf3b58d57612d9e1389", ["depends_on"]),
    },
    "T08": {},
    "edge": {AUDIT: ("d6396c89769fae15699772224ab2da4be798123463b0c5c4991b1e802bb0404d", ["depends_on"])},
}
LINES = {RESPONSE: 33, AUDIT: 34, EXTRA: 35, REASON: 37}
RULE_TEXT = "При размере страницы больше 100 вернуть HTTP 403 с причиной «недопустимый размер страницы»."
BASES = {
    RULE: RULE_TEXT,
    FAULT: {
        "row": ["FLT-003", "Размер страницы", "business-reject", "healthy",
                "HTTP 403 из-за недопустимого размера страницы", "-> alg-page#rule-9", "feasible", "-> tc-int-demo"],
        "sources": {RULE: RULE_TEXT},
    },
    AC: "При запросе более 100 записей инициатор получает отказ с причиной «недопустимый размер страницы».",
}
CONTEXT = {
    STEP: dict(preconditions={}, surface=dict(step="invalid-page", role="stimulate", target="alg-page/rule-9",
               condition="Вызов с правом чтения и заведомо превышенным размером страницы")),
    ACC: dict(preconditions={"Граница наблюдения": ["Инициатор видит решение по запросу и его причину."],
                             "Предварительные действия": ["Право чтения у инициатора есть."]}, surface=None),
}


def observation(key, records, revisions):
    if key not in records:
        return None
    step = key.partition("/")[0]
    item = records[key]
    sources = {ref: records[LIMIT] if ref == LIMIT else BASES[ref] for ref in item["refs"]}
    dependencies = {name: revisions[step + "/" + name] for name in item["depends_on"]}
    return dict(**records[step], expect=item["expect"], refs=item["refs"], sources=sources, context=CONTEXT[step],
                depends_on=dependencies, revision=revisions[key], line=LINES[key])


def expected_coverage(task):
    delta = CHANGED["T01" if task.key == "stale" else task.key]
    original, records = oracle(), oracle(task)
    step = ACC if task.section == ACC else STEP
    selected = [k for k in records if k.startswith(step + "/")]
    needed = {k: v for k, (v, _) in delta.items()}
    current = {k: v for k, v in {**ORIGINAL, **needed}.items() if k in selected}
    pairs, facts = {}, {}
    for key in selected:
        pairs[key] = dict(before=observation(key, original, ORIGINAL), after=observation(key, records, current),
                          changes=delta[key][1] if key in delta else [])
        facts[key] = dict(checks=["D1"], deadlines={LIMIT: records[LIMIT]["deadline_s"]} if key == AUDIT else {})
    ledger = {}
    if task.changes and task.section != LIMIT:
        path = ("01-requirements/08-test-cases/tc-acc-list.md" if step == ACC
                else "02-specifications/08-test-cases/tc-int-demo.md")
        bindings = {"limit": [AC]} if step == ACC else {"invalid-page": [RULE, LIMIT, FAULT]}
        ledger[path] = {side: dict(steps=bindings, unassigned=[]) for side in ("before", "after")}
    return dict(stage="coverage", result=REVIEW if needed else READY, required=sorted(task.required),
                clauses=[LIMIT] if task.section == LIMIT else [],
                changes=[task.section.partition("#")[0]] if task.changes else [], records=records,
                revisions=current, review_required=needed, observations=pairs, facts=facts,
                full_cases=[step.partition("#")[0]] if task.changes else [], case_ledger=ledger,
                acceptance_review={})
