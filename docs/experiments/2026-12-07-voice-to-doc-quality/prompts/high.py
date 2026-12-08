"""Replay the archived extractor inputs with explicitly enabled thinking."""
import asyncio
import argparse
from collections import Counter
from decimal import Decimal
from pathlib import Path
import json
import random
import time

import httpx
from run import normalize
from app.config import Settings, PROJECT_ROOT
from app.core.tenants import TenantRegistry
from app.core.pricing import price_proposal
from app.adapters.llm.openai_compat import OpenAICompatibleExtractor as Extractor, REPAIR_PROMPT
from app.adapters.catalog.csv_loader import CsvCatalogProvider

OUT = Path(__file__).parent
def load(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
def key(r):
    return r['id'], r['arm'], r['rep']

async def main(model, limit, *, trials=None, results_file=None):
    settings=Settings()
    old=load(OUT/'raw.jsonl') if trials is None else trials
    assert len(set(map(key,old)))==len(old)
    cases={c['id']:c for c in json.loads((OUT/'cases.json').read_text())}
    dest=results_file or OUT/f'high_{model}.jsonl'
    done=set(map(key,load(dest)))
    rows=[r for r in old if key(r) not in done]
    random.Random(1207).shuffle(rows)
    if limit: rows=rows[:limit]
    sem=asyncio.Semaphore(4)
    tenant=TenantRegistry(PROJECT_ROOT/'tenants').load('demo')
    catalog={i.sku:i for i in await CsvCatalogProvider(tenant.catalog_path()).get_items('demo')}
    async with httpx.AsyncClient(timeout=70,headers={'Authorization':'Bearer '+settings.require_secret('llm_api_key')}) as client:
        async def one(r):
            async with sem:
                started=time.perf_counter()
                messages=r['messages'].copy()
                c=cases[r['id']]
                meta=[]
                row={k:r[k] for k in ('id','arm','rep','group')}
                row.update(model=model,thinking={'type':'enabled'},reasoning_effort='high',max_tokens=2000)
                for attempt in range(2):
                    payload={'model':model,'thinking':{'type':'enabled'},'reasoning_effort':'high','messages':messages,'max_tokens':2000,'temperature':0,'response_format':{'type':'json_object'}}
                    resp=await client.post(settings.llm_base_url.rstrip('/')+'/chat/completions',json=payload)
                    if resp.status_code!=200: raise RuntimeError(f'Provider HTTP {resp.status_code}')
                    body=resp.json()
                    choice=body['choices'][0]; message=choice['message']
                    usage=body.get('usage') or {}
                    n=(usage.get('completion_tokens_details') or {}).get('reasoning_tokens',0)
                    evidence=bool(message.get('reasoning_content') or n)
                    meta.append(dict(model=body.get('model'),finish=choice.get('finish_reason'),reasoning_observed=evidence,reasoning_tokens=n,output_tokens=usage.get('completion_tokens')))
                    text=message.get('content') or ''
                    draft,error=Extractor._try_parse(text)
                    if draft is not None: break
                    if not text.strip(): break
                    messages += [{'role':'assistant','content':text},{'role':'user','content':REPAIR_PROMPT.format(error=error)}]
                row.update(calls=meta,seconds=round(time.perf_counter()-started,2),valid=draft is not None)
                if draft is not None:
                    priced=price_proposal(draft,catalog,proposal_number='test',date_str='',vat_mode=tenant.pricing.vat_mode,vat_rate=tenant.pricing.vat_rate)
                    got=Counter((i.sku,i.quantity,i.unit_price,i.discount_percent) for i in priced.items)
                    want=Counter((i['sku'],*(Decimal(str(i[k])) for k in ('quantity','unit_price','discount_percent'))) for i in c['items'])
                    qty=Counter((i.sku,i.quantity) for i in priced.items)==Counter((i['sku'],Decimal(str(i['quantity']))) for i in c['items'])
                    fin=got==want and draft.global_discount_percent==Decimal(str(c['global_discount']))
                    company=normalize(draft.client_company)==normalize(c['company'])
                    pdf=normalize(draft.client_company or draft.client_name)==normalize(c['company'])
                    row.update(draft=draft.model_dump(mode='json'),quantity_ok=qty,financial_ok=fin,primary_ok=qty and company,pdf_ok=pdf and fin)
                with dest.open('a',encoding='utf-8') as f: f.write(json.dumps(row,ensure_ascii=False)+'\n')
                print(*key(r),row.get('pdf_ok'),meta[-1]['finish'],flush=True)
        await asyncio.gather(*(one(r) for r in rows))

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--model',default='deepseek-chat')
    parser.add_argument('--limit',type=int)
    args=parser.parse_args()
    asyncio.run(main(args.model,args.limit))
