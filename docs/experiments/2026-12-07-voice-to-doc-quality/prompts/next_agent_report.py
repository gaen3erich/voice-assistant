from pathlib import Path
from statistics import median
import json
from high import OUT, load, key

folder=OUT/'next_agent_high'
inputs=json.loads((folder/'inputs.json').read_text())
cases={c['id']:c for c in json.loads((OUT/'cases.json').read_text())}
results=load(folder/'results.jsonl')
old=load(OUT/'high_deepseek-chat.jsonl')
arms={'short_demo':'Короткий + демо','rules':'Базовый без демо','next_agent_demo':'Для следующего агента + демо'}
assert len(results)==42 and set(map(key,results))==set(map(key,inputs))
assert all(r['thinking']=={'type':'enabled'} and r['reasoning_effort']=='high' for r in results)
def total(g,field): return sum(bool(r.get(field)) for r in g)
def scored(rows,arm): return [r for r in rows if r['arm']==arm and r['rep']==1 and r['group']!='ambiguous']
intro=next(t['messages'][0]['content'] for t in inputs if t['arm']=='next_agent_demo').split('{"')[0].rstrip()
lines=['# Три промпта при thinking high','','Новый промпт перед JSON-схемой','',intro,'','После схемы к этому промпту добавлены инструкции демо-клиента. Для каждого из трех вариантов отправлены те же 12 расшифровок, исходная фраза про три лампы проверена трижды. Основной счет учитывает первые ответы на 11 текстов с эталоном. Финансовые поля охватывают SKU, количество, цену после сверки с прайсом, скидки по позициям и общую скидку. Получатель взят из поля, которое использует шаблон PDF.','','| Промпт | Получатель и финансы из 11 | Финансы из 11 | Компания в поле компании и количества из 11 | Исходный пример из 3 | Финальные ответы с признаком thinking из 14 | Медиана, с |','|---|---:|---:|---:|---:|---:|---:|']
for arm,label in arms.items():
    g=scored(results,arm)
    all_arm=[r for r in results if r['arm']==arm]
    exact=[r for r in all_arm if r['id']=='sever_exact']
    lines.append(f"| {label} | {total(g,'pdf_ok')} | {total(g,'financial_ok')} | {total(g,'primary_ok')} | {total(exact,'pdf_ok')} | {sum(r['calls'][-1]['reasoning_observed'] for r in all_arm)} | {median(r['seconds'] for r in all_arm):.1f} |")
lines+=['','## Сравнение с предыдущим прогоном high','','| Промпт | Получатель и финансы раньше → сейчас | Финансы раньше → сейчас |','|---|---:|---:|']
for arm in ('short_demo','rules'):
    a,b=scored(old,arm),scored(results,arm)
    lines.append(f"| {arms[arm]} | {total(a,'pdf_ok')} → {total(b,'pdf_ok')} | {total(a,'financial_ok')} → {total(b,'financial_ok')} |")
lines+=['','## Все попытки','','| Текст | Промпт | Попытка | Получатель | SKU × количество | Финансовые поля |','|---|---|---:|---|---|---|']
for r in sorted(results,key=key):
    d=r.get('draft',{})
    items=', '.join(f"{i['matched_sku']} × {i['quantity']}" for i in d.get('items',[]))
    details=(d.get('client_company') or d.get('client_name') or '—')
    score='без оценки' if r['group']=='ambiguous' else 'да' if r.get('financial_ok') else 'нет'
    lines.append(f"| {r['id']} | {arms[r['arm']]} | {r['rep']} | {details} | {items} | {score} |")
(folder/'report.md').write_text('\n'.join(lines)+'\n')
print('\n'.join(lines[:22]))
for r in results:
    if r['arm']=='next_agent_demo' and (not r.get('pdf_ok') or r['id']=='sever_exact'):
        print(r['id'],r['rep'],r.get('draft',{}).get('client_company'),[(i['matched_sku'],i['quantity'],i['override_price'],i['discount_percent']) for i in r.get('draft',{}).get('items',[])],r.get('financial_ok'),r.get('draft',{}).get('global_discount_percent'))
print('valid',total(results,'valid'),'calls',sum(len(r['calls']) for r in results),'models',{c['model'] for r in results for c in r['calls']})
