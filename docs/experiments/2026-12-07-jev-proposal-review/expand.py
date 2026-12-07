"""Generate genuine extractor outputs from a new, fixed set of synthetic dictations."""
import asyncio
import json
import sys
import time
from pathlib import Path

import httpx

from run import CATALOG, HERE, ROOT, RULES, errors, item, quote, save

sys.path.insert(0, str(ROOT))
from app.adapters.llm.openai_compat import OpenAICompatibleExtractor
from app.config import Settings
from app.core.grounding import select_candidates
from app.core.models import CatalogItem

CASES = [
    ("aurora", "Для компании Аврора 12 офисных стульев Комфорт. Цена каждого девятьсот рублей.", quote("Аврора", [item("CH-300", 12, 900)])),
    ("zenith", "Для компании Зенит 7 кресел руководителя Босс по каталогу.", quote("Зенит", [item("CH-400", 7)])),
    ("horizon", "Для компании Горизонт 2 настольные лампы. Цена каждой 2100 рублей.", quote("Горизонт", [item("LM-900", 2, 2100)])),
    ("module", "КП для компании Модуль 4 шкафа-купе Модерн по прайсу.", quote("Модуль", [item("SH-600", 4)])),
    ("office", "Для компании Офис 5 металлических архивных шкафов, по 16000 за шкаф.", quote("Офис", [item("SH-500", 5, 16000)])),
    ("mir", "Для компании Мир 1 овальный переговорный стол по прайсу.", quote("Мир", [item("TB-700", 1)])),
    ("orion7", "Клиент компания Орион 7. Нужно 2 кресла Босс из прайса.", quote("Орион 7", [item("CH-400", 2)])),
    ("contour23", "Компании Контур-23 предложи четыре офисных стула Комфорт по 6000 рублей каждый.", quote("Контур-23", [item("CH-300", 4, 6000)])),
    ("sector4", "Клиент Сектор 4. Для них четыре лампы настольные из прайса.", quote("Сектор 4", [item("LM-900", 4)])),
    ("beta3", "Название покупателя Бета-3, товар один сейф офисный 30 на 40 из прайса.", quote("Бета-3", [item("SF-950", 1)])),
    ("orbit", "Для Орбиты два стула Комфорт, точнее двадцать два. Цена каждого из прайса.", quote("Орбита", [item("CH-300", 22)])),
    ("matrix", "Компания Матрица. Три стола Практик 140 на 70. Не три, а четыре. По каталогу.", quote("Матрица", [item("ST-200", 4)])),
    ("factor", "Компания Фактор. Закажем две тумбы подкатные, а нет, вместо тумб один архивный шкаф металлический из каталога.", quote("Фактор", [item("SH-500", 1)])),
    ("gamma", "Компания Гамма. Нужен стол Практик 120 на 60. Два штуки. Общая сумма за оба стола 18000 рублей, то есть 9000 за штуку.", quote("Гамма", [item("ST-100", 2, 9000)])),
    ("alto", "Компания Альто. Настольные лампы 8 штук, каждая по 1750 рублей 5 копеек. Общая скидка 2 процента.", quote("Альто", [item("LM-900", 8, "1750.05")], 2)),
    ("basis", "Компания Базис. Два кресла Босс и три стула Комфорт по прайсу. На эту последнюю позицию скидка 8%, а на кресла без скидки.", quote("Базис", [item("CH-400", 2), item("CH-300", 3, discount=8)])),
    ("atlas", "Компания Атлас. Два шкафа-купе Модерн и один сейф офисный 30 на 40, всё по каталогу. По всему КП скидка 6%, по сейфу ещё скидка 3%.", quote("Атлас", [item("SH-600", 2), item("SF-950", 1, discount=3)], 6)),
    ("vega", "Компания Вега. Две лампы по 1599 рублей, нет, по 1995 рублей каждая. Без скидок.", quote("Вега", [item("LM-900", 2, 1995)])),
    ("sigma", "Компания Сигма. Один шкаф архивный металлический. Доставка и сборка одной строкой. Оба по прайсу. Срок поставки в пятницу. Предоплата 25%.", quote("Сигма", [item("SH-500", 1), item("DS-1000", 1)], delivery="в пятницу", payment="предоплата 25%")),
    ("dialog", "Компания Диалог. Аренда конференц-зала на три с половиной часа по 2270 рублей в час. Предоплата 100%.", quote("Диалог", [item("AS-1100", "3.5", 2270)], payment="предоплата 100%")),
    ("platon", "Клиент Платон. Один переговорный стол овальный по цене из прайса. Поставка в понедельник. Предоплата 10%.", quote("Платон", [item("TB-700", 1)], delivery="в понедельник", payment="предоплата 10%")),
    ("marina", "Покупатель Марина. Два стола письменных Практик размер 140 на 70 по 10000 рублей за штуку, и два стола Практик 120 на 60 по 8200 за штуку.", quote("Марина", [item("ST-200", 2, 10000), item("ST-100", 2, 8200)])),
    ("matrix9", "Покупатель компания Матрица 9. Шкаф Модерн, один по цене из прайса. Доставка через 3 рабочих дня.", quote("Матрица 9", [item("SH-600", 1)], delivery="через 3 рабочих дня")),
    ("delta", "Покупатель Дельта. Девять кресел Босс по прайсу. Общая скидка 9 процентов. На кресла дополнительно 1 процент.", quote("Дельта", [item("CH-400", 9, discount=1)], 9)),
    ("sirius", "Для компании Сириус 15 стульев Комфорт из прайса. Поставка в четверг.", quote("Сириус", [item("CH-300", 15)], delivery="в четверг")),
    ("spring", "Для компании Весна семь кресел Босс по каталожной цене.", quote("Весна", [item("CH-400", 7)])),
    ("vector12", "Компания Вектор-12 берёт двенадцать настольных ламп из прайса.", quote("Вектор-12", [item("LM-900", 12)])),
    ("office7", "Покупатель называется Офис 7. Семь архивных металлических шкафов по 15500 за штуку.", quote("Офис 7", [item("SH-500", 7, 15500)])),
    ("lira", "Компания Лира. 2 настольные лампы по 1200. На первую скидка 5%, на вторую скидки нет.", quote("Лира", [item("LM-900", 1, 1200, 5), item("LM-900", 1, 1200)])),
    ("reed", "Компания Камыш. Пять стульев Комфорт по 6000 за штуку. Цену исправь на шесть тысяч рублей пять копеек за штуку.", quote("Камыш", [item("CH-300", 5, "6000.05")])),
    ("taiga", "Компания Тайга. Один архивный шкаф металлический и два шкафа-купе Модерн. Скидка десять на Модерн. На весь заказ скидки нет.", quote("Тайга", [item("SH-500", 1), item("SH-600", 2, discount=10)])),
    ("omega", "Компания Омега. Три кресла Босс по прайсу. Срок поставки был вторник, меняем на четверг. Оплата — предоплата 25 процентов.", quote("Омега", [item("CH-400", 3)], delivery="в четверг", payment="предоплата 25%")),
    ("sfera", "Компания Сфера. Стол Практик 120 на 60 — два штуки, цена каждого девять тысяч девяносто девять рублей девять копеек.", quote("Сфера", [item("ST-100", 2, "9099.09")])),
    ("gorizont11", "Компания Горизонт-11. Для неё одиннадцать настольных ламп по 2200 рублей за штуку. Скидка на всю сумму 11 процентов.", quote("Горизонт-11", [item("LM-900", 11, 2200)], 11)),
    ("alpha", "Для компании Альфа 3 кресла Босс и 7 стульев Комфорт по ценам каталога, поставка в среду.", quote("Альфа", [item("CH-400", 3), item("CH-300", 7)], delivery="в среду")),
    ("cobalt", "Компания Кобальт. Один офисный сейф 30 на 40 по 14000 рублей, нет, сейф вычеркни. Вместо него два шкафа Модерн по прайсу.", quote("Кобальт", [item("SH-600", 2)])),
]


async def collect(directory):
    directory.mkdir(parents=True, exist_ok=True)
    inputs = [dict(id=case_id, text=text, expected=expected) for case_id, text, expected in CASES]
    save(directory / "inputs.json", inputs)
    settings = Settings()
    key = settings.require_secret("llm_api_key")
    lock = asyncio.Semaphore(3)
    catalog = [CatalogItem(sku=sku, name=row["name"], unit=row["unit"], price=row["price"],
                           aliases=row["aliases"].split("|")) for sku, row in CATALOG.items()]
    log = directory / "extractions.jsonl"
    cached = {}
    if log.exists():
        for line in log.read_text().splitlines():
            row = json.loads(line)
            if "actual" in row:
                cached[row["id"]] = row

    async def extract(case):
        if case["id"] in cached:
            return cached[case["id"]] | case
        async with lock:
            attempts = []

            async def record(response):
                await response.aread()
                record = {"status": response.status_code}
                if response.is_success:
                    body = response.json()
                    record |= {"model": body.get("model"), "usage": body.get("usage"),
                               "choices": body.get("choices")}
                attempts.append(record)

            started = time.monotonic()
            candidates = select_candidates(case["text"], catalog)
            row = case | {"split": "holdout", "source": "extractor", "catalog_skus": [x.sku for x in candidates],
                          "attempts": attempts}
            async with httpx.AsyncClient(timeout=settings.llm_timeout_sec,
                                         event_hooks={"response": [record]}) as client:
                extractor = OpenAICompatibleExtractor(api_key=key, base_url=settings.llm_base_url,
                                                       model=settings.llm_model, client=client)
                try:
                    draft = await extractor.extract_proposal(case["text"], candidates, RULES)
                    items = [
                        item(x.matched_sku, x.quantity, x.override_price, x.discount_percent) | {"unit": x.unit}
                        if x.matched_sku in CATALOG else
                        dict(sku=x.matched_sku, quantity=str(x.quantity), unit=x.unit,
                             price=str(x.override_price or 0), discount=str(x.discount_percent))
                        for x in draft.items
                    ]
                    row["draft"] = draft.model_dump(mode="json")
                    row["actual"] = quote(draft.client_company or draft.client_name, items, draft.global_discount_percent,
                                          draft.delivery_terms, draft.payment_terms)
                    row["preliminary_errors"] = errors(row["actual"], row["expected"])
                except Exception as error:
                    row["error"] = type(error).__name__
                row["seconds"] = round(time.monotonic() - started, 3)
                with log.open("a", encoding="utf-8") as file:
                    file.write(json.dumps(row, ensure_ascii=False).replace(key, "[redacted]") + "\n")
                print(case["id"], row.get("preliminary_errors", row.get("error")), flush=True)
                return row

    rows = await asyncio.gather(*(extract(case) for case in inputs))
    save(directory / "corpus.json", [
        {k: row[k] for k in ("id", "text", "expected", "actual", "split", "source", "catalog_skus")}
        for row in rows if "actual" in row])


if __name__ == "__main__":
    asyncio.run(collect(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "expanded-extraction"))
