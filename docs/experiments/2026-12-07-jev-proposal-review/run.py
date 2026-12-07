"""Offline evaluation of OpenAI Decisions and three review prompts on demo quotes."""
import argparse
import asyncio
import copy
import csv
import json
import re
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path

import httpx
from dotenv import dotenv_values

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
ARCHIVE = HERE.parent / "2026-12-07-voice-to-doc-quality/prompts"
DEMO = ROOT / "tenants/demo"
with (DEMO / "catalog.csv").open(encoding="utf-8-sig") as file:
    CATALOG = {row["sku"]: row for row in csv.DictReader(file)}
RULES = (DEMO / "prompt_override.txt").read_text(encoding="utf-8")
AXES = {
    "recipient_accurate": "Верно ли указан получатель из диктовки, включая границу между цифрой в названии и количеством товара?",
    "quantities_accurate": "Верны ли количества и единицы представленных продиктованных товаров, с учётом самоисправлений? Пропуск товара оценивается отдельно.",
    "pricing_accurate": "Верны ли цены за единицу и скидки представленных продиктованных товаров и общая скидка? Используй прайс при отсутствии явной цены. Любая явно названная менеджером цена допустима.",
    "completeness": "Сохранены ли все позиции и условия оплаты и доставки, без выдуманных позиций или условий? Применяй правило клиента о сроке по умолчанию только при отсутствии продиктованного срока.",
}
QUESTIONS = [{"type": "predicate", "name": name, "instructions": question}
             for name, question in AXES.items()]
FORMAT = """Верни JSON-объект с полями recipient, items, global_discount, delivery, payment.
items — массив объектов sku, quantity, unit, price (итоговая цена за единицу до скидки),
discount (процент скидки на строку). global_discount — процент на всё КП.
delivery и payment — строки либо null. Применяй правила клиента. Не рассчитывай суммы."""
ARMS = {
    "A": "Собери новый черновик по диктовке.",
    "B": "Проверь исходный черновик целиком. Сохрани подтверждённые поля.",
    "C": "Проверь исходный черновик целиком. Сохрани подтверждённые поля.",
}


def number(value):
    return str(Decimal(str(value).replace(",", ".")).normalize())


def item(sku, quantity, price=None, discount=0):
    return {"sku": sku, "quantity": number(quantity), "unit": CATALOG[sku]["unit"],
            "price": number(price if price is not None else CATALOG[sku]["price"]),
            "discount": number(discount)}


def quote(recipient, items, global_discount=0, delivery="5 рабочих дней", payment=None):
    return dict(recipient=recipient, items=items, global_discount=number(global_discount),
                delivery=delivery, payment=payment)


def archived():
    cases = {c["id"]: c for c in json.loads((ARCHIVE / "cases.json").read_text())}
    seen = set()
    for line in (ARCHIVE / "next_agent_high/results.jsonl").read_text().splitlines():
        row = json.loads(line)
        if not row["valid"] or row["arm"] not in {"short_demo", "next_agent_demo"}:
            continue
        case = cases[row["id"]]
        draft = row["draft"]
        actual = quote(draft["client_company"] or draft["client_name"], [
            item(x["matched_sku"], x["quantity"], x["override_price"], x["discount_percent"])
            | {"unit": x["unit"]} for x in draft["items"]
        ], draft["global_discount_percent"], draft["delivery_terms"], draft["payment_terms"])
        key = (case["id"], json.dumps(actual, sort_keys=True))
        if key in seen:
            continue
        seen.add(key)
        expected = quote(case["company"], [
            item(x["sku"], x["quantity"], x["unit_price"], x["discount_percent"])
            for x in case["items"]
        ], case["global_discount"])
        split = {"boundary": "holdout", "numbered": "holdout", "control": "holdout", "ambiguous": "diagnostic"}[case["group"]]
        yield dict(id=f'{case["id"]}/{row["arm"]}/{row["rep"]}', text=case["text"],
                   actual=actual, expected=expected, split=split, source="archive")


def controlled():
    examples = [
        ("chairs", "Для компании Ромашка. Один стул Комфорт, нет, одиннадцать, по 1500 рублей за штуку. Доставка в пятницу. Предоплата 50%.",
         quote("Ромашка", [item("CH-300", 11, 1500)], delivery="в пятницу", payment="предоплата 50%"),
         {"quantity": ("items", 0, "quantity", "1"), "delivery": ("delivery", "5 рабочих дней"),
          "payment": ("payment", None)}, "calibration"),
        ("desks", "Для компании Маяк два стола Практик 120 на 60 из прайса. Скидка на всё КП 5%.",
         quote("Маяк", [item("ST-100", 2)], 5),
         {"price": ("items", 0, "price", "8E+2"), "recipient": ("recipient", "Маяк 2")}, "calibration"),
        ("rent", "Клиент Ирина. Аренда конференц-зала на два с половиной часа по 2300 рублей в час. Предоплата 30%.",
         quote("Ирина", [item("AS-1100", "2.5", 2300)], payment="предоплата 30%"),
         {"quantity": ("items", 0, "quantity", "25"), "price": ("items", 0, "price", "5750"),
          "payment": ("payment", None)}, "holdout"),
        ("discount", "Для компании Альта три стула Комфорт из прайса и два кресла Босс по 9000 за штуку. Скидка 7% только на кресла. Поставка в пятницу.",
         quote("Альта", [item("CH-300", 3), item("CH-400", 2, 9000, 7)], delivery="в пятницу"),
         {"scope": ("global_discount", "7"), "missing_item": ("items", [item("CH-300", 3)]),
          "delivery": ("delivery", "5 рабочих дней")}, "holdout"),
    ]
    for name, transcript, expected, changes, split in examples:
        yield dict(id=f"{name}/control", text=transcript, actual=expected, expected=expected,
                   source="control", split=split)
        for label, assignment in changes.items():
            actual = copy.deepcopy(expected)
            target = actual
            for key in assignment[:-2]:
                target = target[key]
            target[assignment[-2]] = assignment[-1]
            yield dict(id=f"{name}/{label}", text=transcript, actual=actual, expected=expected,
                       source="mutation", split=split)
    loss = quote("Ромашка", [item("CH-300", 11, 1500)])
    yield dict(id="chairs/stt_loss", text="КП для Ромашки. 11 офисных стульев Комфорт по 1500 рублей за штуку.",
               actual=loss, expected=loss, audio_expected=examples[0][2], split="diagnostic", source="stt_loss")


def normalize(text):
    return re.sub(r"[\W_]+", "", (text or "").lower().replace("ё", "е"))


def normalize_delivery(text):
    text = normalize(text).removeprefix("срокпоставки").removeprefix("поставка").removeprefix("доставка")
    if text in {"впонедельник", "вовторник", "всреду", "вчетверг", "впятницу", "всубботу", "ввоскресенье"}:
        text = text.removeprefix("во") if text == "вовторник" else text.removeprefix("в")
    return {"среду": "среда", "пятницу": "пятница", "субботу": "суббота"}.get(
        text, text.removeprefix("через"))


def errors(actual, expected):
    def group(items):
        by_sku = {}
        for row in items:
            by_sku.setdefault(row["sku"], []).append(row)
        return by_sku

    by_sku = group(actual["items"])
    exp = group(expected["items"])
    comparable = {sku for sku in set(by_sku) & set(exp) if len(by_sku[sku]) == len(exp[sku])}

    def quantity(row):
        return number(row["quantity"]), normalize(row["unit"])

    def pricing(row):
        return number(row["price"]), number(row["discount"])

    invalid = []
    if normalize(actual["recipient"]) != normalize(expected["recipient"]):
        invalid.append("recipient_accurate")
    if any(Counter(map(quantity, by_sku[k])) != Counter(map(quantity, exp[k])) for k in comparable):
        invalid.append("quantities_accurate")
    if number(actual["global_discount"]) != expected["global_discount"] or any(
        Counter((quantity(row), pricing(row)) for row in by_sku[k]) !=
        Counter((quantity(row), pricing(row)) for row in exp[k])
        if Counter(map(quantity, by_sku[k])) == Counter(map(quantity, exp[k]))
        else Counter(map(pricing, by_sku[k])) != Counter(map(pricing, exp[k])) for k in comparable
    ):
        invalid.append("pricing_accurate")
    if ({sku: len(rows) for sku, rows in by_sku.items()} != {sku: len(rows) for sku, rows in exp.items()}
        or normalize_delivery(actual["delivery"]) != normalize_delivery(expected["delivery"])
        or normalize(actual["payment"]) != normalize(expected["payment"])):
        invalid.append("completeness")
    return invalid


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


async def run(output, second_model, phase, corpus_file=None, fixed_threshold=None):
    output.mkdir(parents=True, exist_ok=True)
    corpus = json.loads(corpus_file.read_text()) if corpus_file else list(archived()) + list(controlled())
    save(output / "corpus.json", corpus)
    save(output / "protocol.json", {"questions": QUESTIONS, "threshold_grid": [.5,.6,.7,.8,.9,.95],
         "selection": "Minimize calibration misses, then false alarms, then threshold." if fixed_threshold is None else "Fixed before run.",
         "fixed_threshold": fixed_threshold,
         "decision_model": "gpt-6-luna", "second_model": second_model, "format": FORMAT,
         "arms": ARMS, "reasoning_effort": "medium", "catalog": CATALOG, "rules": RULES})
    if phase == "prepare":
        return
    key = dotenv_values(ROOT / ".env")["OPEN_AI_API_KEY"]
    if not key:
        raise SystemExit("OPEN_AI_API_KEY is empty")
    log = output / "attempts.jsonl"
    cached = {}
    if log.exists():
        for line in log.read_text().splitlines():
            row = json.loads(line)
            if row["status"] == 200:
                cached[row["id"], row["arm"]] = row
    limit = asyncio.Semaphore(3)
    async with httpx.AsyncClient(base_url="https://api.openai.com/v1", timeout=70,
                                 headers={"Authorization": f"Bearer {key}"}) as client:
        async def post(case, arm, path, body):
            if (case["id"], arm) in cached:
                return cached[case["id"], arm]
            async with limit:
                started = time.monotonic()
                row = {"id": case["id"], "arm": arm, "request": body}
                try:
                    response = await client.post(path, json=body)
                    row["status"] = response.status_code
                    row["response"] = json.loads(response.text.replace(key, "[redacted]"))
                    if response.status_code >= 400:
                        print(arm, response.status_code, row["response"].get("error", {}).get("code"), flush=True)
                except (httpx.HTTPError, ValueError) as exc:
                    row.update(status=0, response={"error": type(exc).__name__})
                row["seconds"] = round(time.monotonic() - started, 3)
                with log.open("a", encoding="utf-8") as file:
                    file.write(json.dumps(row, ensure_ascii=False) + "\n")
                return row

        def state(case):
            skus = set(case["catalog_skus"]) if "catalog_skus" in case else {x["sku"] for x in case["actual"]["items"] if x["sku"] in CATALOG}
            if "кресл" in case["text"].lower(): skus.add("CH-400")
            if "стул" in case["text"].lower(): skus.add("CH-300")
            return {"диктовка": case["text"], "правила клиента": RULES,
                    "прайс": {sku: {k: CATALOG[sku][k] for k in ("name", "price", "unit")} for sku in sorted(skus)}}

        async def decision(case):
            contents = state(case) | {"черновик": case["actual"]}
            result = await post(case, "decision", "/decisions",
                {"model": "gpt-6-luna", "input": json.dumps(contents, ensure_ascii=False), "questions": QUESTIONS})
            return {x["name"]: x["probability"] for x in result["response"].get("answers", [])
                    if x["type"] == "predicate"}

        scores = dict(zip((c["id"] for c in corpus), await asyncio.gather(*(decision(c) for c in corpus))))
        grid = []
        for threshold in [.5,.6,.7,.8,.9,.95]:
            counts = Counter()
            for c in corpus:
                if c["split"] != "calibration":
                    continue
                wrong = bool(errors(c["actual"], c["expected"]))
                routed = min(scores[c["id"]].values(), default=0) < threshold
                counts["misses"] += wrong and not routed
                counts["false_alarms"] += routed and not wrong
            grid.append(dict(threshold=threshold, **counts))
        threshold = fixed_threshold if fixed_threshold is not None else min(
            grid, key=lambda x: (x["misses"], x["false_alarms"], x["threshold"])
        )["threshold"]
        save(output / "gate.json", dict(scores=scores, calibration=grid, threshold=threshold))
        if phase == "decision":
            return

        async def review(case, arm, axes):
            context = state(case)
            if arm != "A":
                context["исходный черновик"] = case["actual"]
            if arm == "C":
                context["вопросы, требующие внимания"] = [AXES[axis] for axis in axes]
            instructions = ARMS[arm] + "\n" + FORMAT
            if arm != "A":
                instructions += ("\nДобавь decision (confirm, correct или ambiguous) и evidence — список "
                                 "объектов field, quote с точными цитатами для исправлений. "
                                 "При неоднозначности сохрани спорные поля.")
            await post(case, arm, "/responses", {"model": second_model, "store": False,
                "instructions": instructions, "input": "Ответ в JSON.\n" + json.dumps(context, ensure_ascii=False),
                "reasoning": {"effort": "medium"}, "text": {"format": {"type": "json_object"}},
                "max_output_tokens": 2000})

        await asyncio.gather(*(review(c, arm, [a for a, p in scores[c["id"]].items() if p < threshold])
            for c in corpus if c["split"] == "holdout"
            and (len(scores[c["id"]]) != len(AXES) or min(scores[c["id"]].values()) < threshold)
            for arm in ARMS))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=HERE / "openai-run")
    parser.add_argument("--second-model", default="gpt-6.2-sol")
    parser.add_argument("--phase", choices=["prepare", "decision", "all"], default="all")
    parser.add_argument("--corpus", type=Path)
    parser.add_argument("--threshold", type=float)
    args = parser.parse_args()
    asyncio.run(run(args.output, args.second_model, args.phase, args.corpus, args.threshold))
