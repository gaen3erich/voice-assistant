import json
from pathlib import Path
out = Path(__file__).parent
cases = json.loads((out/'cases.json').read_text())
rows = [json.loads(x) for x in (out/'raw.jsonl').read_text().splitlines()]
arms = ('short','short_demo','rules','production')
assert len(rows)==56 and len({(r['id'],r['arm'],r['rep']) for r in rows})==56
lines = ['# Как deepseek-chat разобрал название компании и количество товара','',
         'Один набор из 12 текстов подготовлен до запуска с участием Sol 6.2. Для всех вариантов использованы одна схема JSON, исходный текст, кандидаты из демопрайса и температура 0. Первые три варианта запускались вперемешку. Вариант short_demo проверен позднее на тех же текстах. Для исходной диктовки выполнены три запроса на вариант. В общий счет вошел первый из них. Один заведомо неоднозначный текст вынесен за пределы счета.','',
         '| Вариант | Компания и количества по SKU | Только компания | Только количества по SKU | Строки с ценами и скидками, общая скидка |','|---|---:|---:|---:|---:|']
for arm in arms:
    grp = [r for r in rows if r['arm']==arm and r['rep']==1 and r['group']!='ambiguous']
    lines.append('| '+' | '.join([arm]+[f"{sum(r[k] for r in grp)}/{len(grp)}" for k in ('primary_ok','company_ok','quantity_ok','financial_ok')])+' |')
lines += ['','short — короткий промпт пользователя. short_demo — тот же промпт с добавкой демо-клиента. rules — базовый промпт с правилами. production — базовый промпт с правилами и добавкой демо-клиента. Финансовая оценка отражает результат после подстановки каталожной цены. При сравнении названия учитываются цифры и игнорируются регистр, кавычки, пробелы и дефисы. Состав и количество товаров сравниваются с учетом повторов.','']
for c in cases:
    lines += ['## '+c['id'],'',c['text'],'']
    if c['group']!='ambiguous':
        expected=', '.join(f"{i['sku']} × {i['quantity']}" for i in c['items'])
        lines += [f"Эталон — {c['company']}, {expected}.",'']
    else:
        lines += ['Исходный текст допускает несколько трактовок. В общий счет не входит.','']
    lines += ['| Вариант | Попытка | Компания | SKU и количество | Предупреждения |','|---|---:|---|---|---|']
    for arm in arms:
        for r in sorted((r for r in rows if r['arm']==arm and r['id']==c['id']),key=lambda r:r['rep']):
            d=r['draft']; items=', '.join(f"{i['matched_sku']} × {i['quantity']}" for i in d['items'])
            warns=' '.join(d['warnings']).replace('|','/').replace('\n',' ')
            lines.append(f"| {arm} | {r['rep']} | {d['client_company']} | {items} | {warns} |")
    lines += ['']
(out/'report.md').write_text('\n'.join(lines),encoding='utf-8')
print('\n'.join(lines[:10]))
