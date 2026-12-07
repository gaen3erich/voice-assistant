"""Run from the repository root: PYTHONPATH=. python docs/experiments/2026-12-07-voice-to-doc-quality/prompts/run.py."""
import asyncio
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
import random
import re

from app.adapters.catalog.csv_loader import CsvCatalogProvider
from app.adapters.llm.openai_compat import OpenAICompatibleExtractor
from app.config import Settings, PROJECT_ROOT
from app.core.grounding import select_candidates
from app.core.models import ExtractedProposalDraft
from app.core.pricing import price_proposal
from app.core.tenants import TenantRegistry

OUT = Path(__file__).parent
SHORT = """Ты собираешь черновик коммерческого предложения из расшифровки голосового сообщения менеджера.
Верни ТОЛЬКО JSON-объект по схеме ниже.
JSON Schema:
{schema}"""
ARMS = ['short', 'rules', 'production', 'short_demo']


class TrialExtractor(OpenAICompatibleExtractor):
    def _build_messages(self, transcript, candidate_items, system_override):
        messages = super()._build_messages(transcript, candidate_items, system_override)
        if self.arm in ('short', 'short_demo'):
            schema = json.dumps(ExtractedProposalDraft.model_json_schema(), ensure_ascii=False)
            messages[0]['content'] = SHORT.format(schema=schema)
            if system_override:
                messages[0]['content'] += f"\n\nДополнительные правила клиента:\n{system_override}"
        return messages


def normalize(name):
    # Capitalization, quotes, spaces and hyphens are cosmetic. Digits are retained.
    return re.sub(r'[^\w]', '', (name or '').casefold().replace('ё', 'е'))


async def main():
    cases = json.loads((OUT/'cases.json').read_text())
    settings = Settings()
    tenant = TenantRegistry(PROJECT_ROOT/'tenants').load('demo')
    catalog = await CsvCatalogProvider(tenant.catalog_path()).get_items('demo')
    by_sku = {i.sku:i for i in catalog}
    extractors = {}
    for arm in ARMS:
        ex = TrialExtractor(api_key=settings.require_secret('llm_api_key'), base_url=settings.llm_base_url, model=settings.llm_model, timeout_sec=settings.llm_timeout_sec, retries=settings.llm_retries)
        ex.arm = arm
        extractors[arm] = ex
    original = next(c for c in cases if c['text'].startswith('Для компании Север 3 настольные светодиодные лампы. Цена каждой 1499'))
    tasks = [(c, arm, rep) for c in cases for arm in ARMS for rep in range(1,4 if c == original else 2)]
    random.Random(20261206).shuffle(tasks)
    sem = asyncio.Semaphore(3)
    logfile = OUT/'raw.jsonl'
    previous = [json.loads(line) for line in logfile.read_text().splitlines()] if logfile.exists() else []
    done = {(r['id'], r['arm'], r['rep']) for r in previous}
    async def one(c, arm, rep):
        if (c['id'],arm,rep) in done: return
        ex = extractors[arm]
        override = tenant.load_prompt_override() if arm in ('production', 'short_demo') else None
        candidates = select_candidates(c['text'],catalog)
        messages = ex._build_messages(c['text'],candidates,override)
        async with sem:
            draft = await ex.extract_proposal(c['text'],candidates,override)
            priced = price_proposal(draft,by_sku,proposal_number='test',date_str='',vat_mode=tenant.pricing.vat_mode,vat_rate=tenant.pricing.vat_rate)
            quantity = Counter((i.sku,i.quantity) for i in priced.items)
            want_q = Counter((i['sku'],Decimal(str(i['quantity']))) for i in c['items'])
            prices = Counter((i.sku,i.quantity,i.unit_price,i.discount_percent) for i in priced.items)
            want_p = Counter((i['sku'],*(Decimal(str(i[k])) for k in ('quantity','unit_price','discount_percent'))) for i in c['items'])
            company_ok = normalize(draft.client_company) == normalize(c['company'])
            row = dict(id=c['id'],group=c['group'],arm=arm,rep=rep,model=ex.model,company_ok=company_ok,quantity_ok=quantity==want_q,primary_ok=company_ok and quantity==want_q,financial_ok=prices==want_p and draft.global_discount_percent==Decimal(str(c['global_discount'])),draft=draft.model_dump(mode='json'), messages=messages)
            with logfile.open('a',encoding='utf-8') as f: f.write(json.dumps(row,ensure_ascii=False)+'\n')
            print(c['id'],arm,rep,row['primary_ok'],flush=True)
    try:
        await asyncio.gather(*(one(*t) for t in tasks))
    finally:
        await asyncio.gather(*(ex.aclose() for ex in extractors.values()))

if __name__=='__main__':
    asyncio.run(main())
