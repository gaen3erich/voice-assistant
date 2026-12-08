"""Рендер КП в PDF: Jinja2-шаблон тенанта + WeasyPrint (ADR-0005)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.core.errors import RenderError
from app.core.formatting import currency_symbol, format_date_ru, format_money, slugify
from app.core.models import DocumentArtifact, PricedProposal
from app.core.tenants import TenantConfig


class WeasyPdfRenderer:
    """Собирает HTML шаблона тенанта и конвертирует его в PDF в отдельном потоке."""

    def __init__(self, timeout_sec: float = 20.0) -> None:
        self.timeout_sec = timeout_sec
        self._environments: dict[Path, Environment] = {}

    async def render_proposal(self, tenant: TenantConfig, proposal: PricedProposal) -> DocumentArtifact:
        html = self._render_html(tenant, proposal)
        try:
            pdf = await asyncio.wait_for(
                asyncio.to_thread(self._write_pdf, html, tenant.base_dir),
                timeout=self.timeout_sec,
            )
        except TimeoutError as exc:
            raise RenderError(f"WeasyPrint не уложился в {self.timeout_sec:.0f} с") from exc

        day = datetime.strptime(proposal.date_str, "%d.%m.%Y").date()
        client = proposal.draft.client_company or proposal.draft.client_name or "client"
        filename = f"KP_{day:%Y-%m-%d}_{slugify(client)}.pdf"

        summary_lines = [
            f"Коммерческое предложение №{proposal.proposal_number} от {proposal.date_str}.",
            f"Получатель: {proposal.draft.client_company or proposal.draft.client_name or 'не указан'}.",
        ]
        if proposal.pricing_complete:
            summary_lines.append(
                f"Позиций: {len(proposal.items)}. Итого: "
                f"{format_money(proposal.grand_total)} {currency_symbol(proposal.currency)}."
            )
        else:
            summary_lines.append(
                f"Позиций: {len(proposal.items)}. Итог требует уточнения: "
                f"{proposal.missing_price_count} поз. без цены."
            )
        if proposal.warnings:
            summary_lines.append("Проверьте: " + "; ".join(proposal.warnings))

        return DocumentArtifact(
            summary_text="\n".join(summary_lines),
            filename=filename,
            content_bytes=pdf,
            mime_type="application/pdf",
        )

    def _environment(self, tenant: TenantConfig) -> Environment:
        templates_dir = tenant.templates_dir
        environment = self._environments.get(templates_dir)
        if environment is None:
            environment = Environment(
                loader=FileSystemLoader(str(templates_dir)),
                autoescape=select_autoescape(enabled_extensions=("html", "xml")),
                trim_blocks=True,
                lstrip_blocks=True,
            )
            environment.filters["money"] = format_money
            self._environments[templates_dir] = environment
        return environment

    def _render_html(self, tenant: TenantConfig, proposal: PricedProposal) -> str:
        template_path = tenant.templates_dir / "proposal.html"
        if not template_path.is_file():
            raise RenderError(f"Нет шаблона КП: {template_path}")

        try:
            template = self._environment(tenant).get_template("proposal.html")
        except Exception as exc:  # noqa: BLE001 - ошибки синтаксиса шаблона одинаковы для клиента
            raise RenderError(f"Ошибка шаблона КП: {exc}") from exc

        day = datetime.strptime(proposal.date_str, "%d.%m.%Y").date()
        valid_until = day + timedelta(days=tenant.company_details.valid_days)

        return template.render(
            tenant=tenant,
            company=tenant.company_details,
            proposal=proposal,
            draft=proposal.draft,
            items=proposal.items,
            warnings=proposal.warnings,
            valid_until=format_date_ru(valid_until),
            client_title=proposal.draft.client_company or proposal.draft.client_name or "Клиент",
            format_money=format_money,
        )

    @staticmethod
    def _write_pdf(html: str, base_url: Path) -> bytes:
        try:
            from weasyprint import HTML  # noqa: PLC0415 - тяжёлый импорт только при рендере
        except Exception as exc:  # noqa: BLE001 - на Windows часто нет Pango/GTK
            raise RenderError(
                "WeasyPrint не загрузился: проверьте системные библиотеки Pango "
                "(на Windows — GTK3, ADR-0012)"
            ) from exc

        try:
            return HTML(string=html, base_url=str(base_url)).write_pdf()
        except Exception as exc:  # noqa: BLE001 - любая ошибка вёрстки отдаётся как ошибка рендера
            raise RenderError(f"WeasyPrint не смог собрать PDF: {exc}") from exc
