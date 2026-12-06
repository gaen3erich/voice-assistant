"""Доменные ошибки: у каждой есть код и текст, который можно показать пользователю."""

from __future__ import annotations


class AppError(Exception):
    """Базовая ошибка приложения: `user_message` пригоден для показа клиенту."""

    code = "internal_error"
    user_message = "Не удалось обработать запрос. Попробуйте ещё раз."

    def __init__(self, message: str | None = None, *, user_message: str | None = None) -> None:
        super().__init__(message or self.user_message)
        if user_message:
            self.user_message = user_message


class TenantNotFoundError(AppError):
    code = "tenant_not_found"
    user_message = "Ссылка недействительна: клиент не найден."


class TenantConfigError(AppError):
    code = "tenant_config_error"
    user_message = "Конфигурация клиента заполнена неверно. Сообщите администратору."


class AuthError(AppError):
    code = "auth_error"
    user_message = "Нужен доступ: откройте персональную ссылку или введите код."


class RateLimitError(AppError):
    code = "rate_limited"
    user_message = "Слишком много попыток входа. Подождите минуту и повторите."


class AudioError(AppError):
    code = "audio_error"
    user_message = "Не удалось обработать аудио. Попробуйте записать ещё раз."


class AudioTooLargeError(AudioError):
    code = "audio_too_large"
    user_message = "Файл слишком большой: запишите сообщение короче."


class AudioTooLongError(AudioError):
    code = "audio_too_long"
    user_message = "Аудио длиннее допустимого: запишите сообщение короче."


class AudioConversionError(AudioError):
    code = "audio_conversion_failed"


class STTError(AppError):
    code = "stt_error"
    user_message = "Не удалось распознать речь. Попробуйте записать сообщение ещё раз."


class EmptyTranscriptError(STTError):
    code = "empty_transcript"
    user_message = "Не удалось распознать речь: запишите сообщение чуть громче."


class STTTransientError(STTError):
    code = "stt_unavailable"
    user_message = "Сервис распознавания временно недоступен. Повторите через минуту."


class STTQuotaError(STTError):
    code = "stt_quota"
    user_message = "Закончились средства на распознавание речи. Сообщите администратору."


class STTAuthError(STTError):
    code = "stt_auth"
    user_message = "Распознавание речи не настроено. Сообщите администратору."


class STTBadRequestError(STTError):
    code = "stt_bad_request"
    user_message = "Аудио не подошло для распознавания. Запишите сообщение ещё раз."


class ExtractionError(AppError):
    code = "extraction_error"
    user_message = "Не удалось разобрать содержание сообщения. Попробуйте сформулировать короче."


class LLMTransientError(ExtractionError):
    code = "llm_unavailable"
    user_message = "Сервис разбора текста временно недоступен. Повторите через минуту."


class RenderError(AppError):
    code = "render_error"
    user_message = "Не удалось собрать документ. Сообщите администратору."


class JobNotFoundError(AppError):
    code = "job_not_found"
    user_message = "Задача не найдена или уже удалена."


class ArtifactGoneError(AppError):
    code = "artifact_gone"
    user_message = "Документ больше недоступен: срок хранения истёк. Соберите заново."


class ArtifactNotReadyError(AppError):
    code = "artifact_not_ready"
    user_message = "Документ ещё не готов."


class QueueFullError(AppError):
    code = "queue_full"
    user_message = "Сервис занят. Подождите минуту и повторите."


class ValidationError(AppError):
    code = "validation_error"
    user_message = "Запрос заполнен неверно."


class MaxError(AppError):
    code = "max_error"
    user_message = "Не удалось отправить ответ в MAX. Попробуйте позже."


class MaxApiError(MaxError):
    """Ошибка MAX API с машинным кодом (например, attachment.not.ready)."""

    def __init__(self, message: str, *, api_code: str | None = None) -> None:
        super().__init__(message)
        self.api_code = api_code


class MaxAuthError(MaxError):
    code = "max_auth"
    user_message = "MAX-бот не настроен. Сообщите администратору."
