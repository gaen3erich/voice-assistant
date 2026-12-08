"""Fresh three-way comparison. Run from repo root with PYTHONPATH=."""
import asyncio
from copy import deepcopy
import json
from high import OUT, load, main
from run import SHORT
folder=OUT/'next_agent_high'
folder.mkdir(exist_ok=True)
intro = ('Собери пожалуйста черновик коммерческого предложения из расшифровки голосового сообщения менеджера.\n'
         'Возвращай JSON-объект для следующего агента по схеме\n')
original_intro = SHORT.removesuffix('{schema}')
trials=[]
for source in load(OUT/'raw.jsonl'):
    if source['arm'] not in ('rules','short_demo'):
        continue
    trial={k:source[k] for k in ('id','arm','rep','group','messages')}
    trials.append(trial)
    if trial['arm']=='short_demo':
        variant=deepcopy(trial)
        system=variant['messages'][0]['content']
        assert system.startswith(original_intro) and 'Дополнительные правила клиента:' in system
        variant['messages'][0]['content']=intro+system[len(original_intro):]
        variant['arm']='next_agent_demo'
        trials.append(variant)
assert len(trials)==42
(folder/'inputs.json').write_text(json.dumps(trials,ensure_ascii=False,indent=2))
asyncio.run(main('deepseek-chat',None,trials=trials,results_file=folder/'results.jsonl'))
