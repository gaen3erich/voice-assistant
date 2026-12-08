from pathlib import Path
import json
from statistics import median
from high import key, load, normalize

p=Path(__file__).parent
cases={c['id']:c for c in json.loads((p/'cases.json').read_text())}
before={key(r):r for r in load(p/'raw.jsonl')}
after={key(r):r for r in load(p/'high_deepseek-chat.jsonl')}
assert before.keys()==after.keys() and len(after)==56
for r in before.values():
    d=r['draft']
    r['pdf_ok']=r['financial_ok'] and normalize(d['client_company'] or d['client_name'])==normalize(cases[r['id']]['company'])
arms={'short':'Короткий','short_demo':'Короткий + демо','rules':'Базовый','production':'Базовый + демо'}
fields=['primary_ok','quantity_ok','financial_ok','pdf_ok']
lines=['# Явный thinking high и предыдущий прогон','',
'Сравниваем 56 пар с одинаковыми текстами сообщений из raw.jsonl. В новых запросах дополнительно переданы thinking.type=enabled и reasoning_effort=high. В обоих прогонах запрошены deepseek-chat, JSON, temperature=0 и лимит 2000 токенов. Предыдущий прогон использовал режим провайдера по умолчанию.','',
'В сводку входит первая попытка на каждом из 11 зачетных текстов. Повторы и неоднозначный текст приведены отдельно ниже. В последней колонке учитывается видимое в PDF имя получателя и финансовый состав документа (SKU, количество, цена, скидки), по данным извлечения и расчета.','',
'| Промпт | Поле компании и количества | SKU и количества | Финансовые поля | Получатель и финансовые поля |','|---|---:|---:|---:|---:|']
for arm,label in arms.items():
    keys=[k for k,r in before.items() if r['arm']==arm and r['rep']==1 and r['group']!='ambiguous']
    lines.append('| '+' | '.join([label]+[f"{sum(bool(before[k].get(f)) for k in keys)} → {sum(bool(after[k].get(f)) for k in keys)}" for f in fields])+' |')
lines+=['','## По отдельным запросам','','| Сценарий | Промпт | Попытка | Получатель и количества раньше | Получатель и количества high | Финансовые поля high | Признак thinking в финальном ответе |','|---|---|---:|---|---|---|---|']
def describe(r):
    if 'draft' not in r:return 'Нет валидного документа'
    d=r['draft']; return (d['client_company'] or d['client_name'] or '—')+', '+', '.join(f"{i['matched_sku']} × {i['quantity']}" for i in d['items'])
for k in sorted(after):
    a=after[k]; b=before[k]
    lines.append(f"| {k[0]} | {arms[k[1]]} | {k[2]} | {describe(b)} | {describe(a)} | {a.get('financial_ok','—')} | {a['calls'][-1]['reasoning_observed']} |")
calls=[call for r in after.values() for call in r['calls']]

stats=f"Ответов с признаками thinking: {sum(c['reasoning_observed'] for c in calls)} из {len(calls)}. Модель ответа: {sorted(set(c['model'] for c in calls))}. Валидных черновиков: {sum(r['valid'] for r in after.values())}/56. Медианное время на пример: {median(r['seconds'] for r in after.values()):.1f} с."
lines+=['',stats,'','| Промпт | Финальных ответов с признаком thinking из 14 | Верный получатель и финансы в двух режимах: улучшилось / ухудшилось из 11 |','|---|---:|---:|']
for arm,label in arms.items():
    keys=[k for k,r in after.items() if r['arm']==arm]
    mainkeys=[k for k in keys if k[2]==1 and after[k]['group']!='ambiguous']
    better=sum(not before[k]['pdf_ok'] and after[k].get('pdf_ok',False) for k in mainkeys)
    worse=sum(before[k]['pdf_ok'] and not after[k].get('pdf_ok',False) for k in mainkeys)
    observed=sum(after[k]['calls'][-1]['reasoning_observed'] for k in keys)
    lines.append(f'| {label} | {observed}/14 | {better} / {worse} |')
print('\n'.join(lines[-6:]))
(p/'report_high.md').write_text('\n'.join(lines)+'\n')
print('\n'.join(lines[:11]),stats,sep='\n')
for k,r in sorted(after.items()):
    if k[0]=='sever_exact' or (k[2]==1 and r['group']!='ambiguous' and not r.get('pdf_ok')):
        print(k, describe(r),r.get('financial_ok'))
