# Справочник: внешние провайдеры

## Nexara STT

`app/adapters/stt/nexara.py`, настройки — в `app/config.py`.

### Запрос

`POST {NEXARA_API_URL}` (по умолчанию `https://api.nexara.ru/v1/audio/transcriptions`),
`Authorization: Bearer <NEXARA_API_KEY>`, `multipart/form-data`:

| Поле | Значение |
|---|---|
| `file` | нормализованный WAV, `audio/wav` |
| `model` | `NEXARA_MODEL` (`whisper-1`) |
| `language` | `NEXARA_LANGUAGE` (`ru`) |
| `response_format` | `verbose_json` |

`prompt` не отправляется: в Nexara это LLM-постобработка, а не подсказка
словаря распознавания. Словарь брендов живёт в прайсе и передаётся LLM.

Интерфейс адаптера принимает `prompt_hint` (SPEC §6.2): pipeline собирает его из
названий и алиасов прайса, но Nexara не умеет биас распознавания, поэтому
параметр игнорируется и в запрос не попадает.

### Ответ

Текст берётся из `text`; `duration` и `segments` доступны, но не используются
в расчётах. Пустой `text` — `EmptyTranscriptError`.

### Защита от галлюцинаций

На тишине и неречи Nexara возвращает правдоподобный текст («Продолжение
следует…»), а `no_speech_prob` остаётся близким к нулю. Поэтому:

* тишина отсекается до запроса — по пиковой амплитуде нормализованного WAV
  (`AUDIO_SILENCE_PEAK`, по умолчанию 500);
* текст короче 60 символов, содержащий известную фразу-галлюцинацию, считается
  пустым. Список — `HALLUCINATION_PHRASES` в `nexara.py`.

### Ошибки и повторы

| Ответ Nexara | Исключение | HTTP наружу |
|---|---|---|
| `401`, `403` | `STTAuthError` | 500 (конфигурация) |
| `402` | `STTQuotaError` | 402 |
| `413` | `AudioTooLongError` | 413 |
| `400`, `415`, `422` | `STTBadRequestError` | 422 |
| `429`, `5xx` | повтор, затем `STTTransientError` | 503 |
| сеть, таймаут | повтор, затем `STTTransientError` | 503 |

Повторов — `STT_RETRIES` (по умолчанию 2) с экспоненциальной задержкой 1→2 с.
Таймаут запроса — `STT_TIMEOUT_SEC`. Используется синхронный режим: записи
ограничены 300 секундами.

## DeepSeek LLM

`app/adapters/llm/openai_compat.py`.

### Запрос

`POST {LLM_BASE_URL}/chat/completions`, `Authorization: Bearer <LLM_API_KEY>`:

```json
{
  "model": "deepseek-chat",
  "messages": [{"role": "system", "...": "..."}, {"role": "user", "...": "..."}],
  "temperature": 0,
  "response_format": {"type": "json_object"},
  "max_tokens": 2000
}
```

Системный промпт содержит правила извлечения и `JSON Schema` модели
`ExtractedProposalDraft`. Пользовательское сообщение — расшифровка и таблица
кандидатов `sku | название | цена | единица | алиасы`. Правила тенанта из
`prompt_override.txt` дописываются в конец системного промпта.

### Валидация и починка

1. Ответ очищается от markdown-ограждений и разбирается как JSON.
2. Проверяется Pydantic-моделью `ExtractedProposalDraft`.
3. При ошибке — одна повторная попытка с текстом ошибки валидации.
4. Повторная неудача — `ExtractionError`.
5. `matched_sku` и цены адаптер не проверяет и не переписывает: принадлежность
   прайсу, подстановка цен и предупреждения — в `app/core/pricing.py` (ADR-0004).

### Ошибки и повторы

`LLM_RETRIES` (по умолчанию 2) с экспоненциальной задержкой — только сеть,
`429` и `5xx` → `LLMTransientError`; прочие ответы → `ExtractionError`.
Таймаут — `LLM_TIMEOUT_SEC`.

## Хрупкие места

* `response_format=json_object` не гарантирует схему, поэтому починка ответа —
  штатный путь, а не исключение.
* Формулировки системного промпта влияют на качество сильнее, чем код: при
  изменении правил нужно проверять на реальных диктовках.
* Nexara и DeepSeek не проверяют результаты друг друга; расхождение цен
  исключено только тем, что цену всегда берёт `pricing.py`.
