"""
Utilitários de data e fuso horário operacional (padrão America/Sao_Paulo).
Evita divergência de virada de dia/mês em servidores rodando em UTC.
"""

from datetime import date, datetime
from zoneinfo import ZoneInfo

TZ_BR = ZoneInfo("America/Sao_Paulo")


def agora_br() -> datetime:
    return datetime.now(TZ_BR)


def hoje_br() -> date:
    return agora_br().date()


def formatar_dt_br(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return f"'{dt.astimezone(TZ_BR).strftime('%d/%m/%Y %H:%M')}"


def formatar_dt_br_texto(dt: datetime | None) -> str:
    """Versão sem apóstrofo para mensagens exibidas no Telegram."""
    if dt is None:
        return "—"
    return dt.astimezone(TZ_BR).strftime("%d/%m/%Y às %H:%M (BRT)")


def formatar_data_br(d: date) -> str:
    # Apóstrofo força texto exato no Google Sheets com USER_ENTERED
    return f"'{d.strftime('%d/%m/%Y')}"


def formatar_mes_ano_br(d: date) -> str:
    # Impede que "12/2026" vire data serial ao gravar com USER_ENTERED
    return f"'{d.strftime('%m/%Y')}"