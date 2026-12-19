"""
Camada de Integração: Isola toda comunicação HTTP e criptográfica com o Mercado Pago.
- Com token de exemplo (`TEST-EXEMPLO...`), opera em Modo Simulador.
- Com token real (`APP_USR-...`), chama a API oficial Checkout Pro / Payments.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import time
from typing import Optional
from urllib.parse import quote
import uuid
import httpx
from app.core.config import Settings
from app.domain.models import Plano


@dataclass
class StatusPagamentoMP:
    aprovado: bool
    status_detalhe: str
    email_pagador: Optional[str] = None
    external_reference: Optional[str] = None
    payment_id: Optional[int] = None
    valor_pago: Optional[Decimal] = None
    moeda: Optional[str] = None
    api_status_detail: Optional[str] = None
    valor_reembolsado: Optional[Decimal] = None


def _parse_decimal(valor: object) -> Optional[Decimal]:
    if valor is None:
        return None
    try:
        return Decimal(str(valor))
    except (InvalidOperation, ValueError):
        return None


def _parse_int(valor: object) -> Optional[int]:
    if valor is None:
        return None
    texto = str(valor).strip()
    return int(texto) if texto.isdigit() else None


class MercadoPagoGateway:
    BASE_URL = "https://api.mercadopago.com"

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.http_client = http_client

    @staticmethod
    def _mapear_pagamento(dados: dict) -> StatusPagamentoMP:
        status = str(dados.get("status", "pending"))
        api_status_detail = dados.get("status_detail")
        valor_reembolsado = _parse_decimal(dados.get("transaction_amount_refunded"))
        houve_reembolso_parcial = (
            api_status_detail == "partially_refunded"
            or (valor_reembolsado is not None and valor_reembolsado > 0)
        )

        return StatusPagamentoMP(
            aprovado=(status == "approved" and not houve_reembolso_parcial),
            status_detalhe=status,
            email_pagador=(dados.get("payer") or {}).get("email"),
            external_reference=dados.get("external_reference"),
            payment_id=_parse_int(dados.get("id")),
            valor_pago=_parse_decimal(dados.get("transaction_amount")),
            moeda=dados.get("currency_id"),
            api_status_detail=api_status_detail,
            valor_reembolsado=valor_reembolsado,
            )

    async def criar_checkout(
        self, id_telegram: int, nome_cliente: str, plano: Plano
    ) -> tuple[str, str]:
        """Cria preferência no Checkout Pro e retorna `(codigo_pagamento, link_checkout)`."""
        codigo_referencia = f"VIP-{id_telegram}-{uuid.uuid4().hex[:8].upper()}"

        if self.settings.is_mp_mock_mode:
            link_exemplo = (
                f"https://www.mercadopago.com.br/checkout/v1/redirect"
                f"?pref_id={codigo_referencia}"
            )
            return codigo_referencia, link_exemplo

        headers = {
            "Authorization": f"Bearer {self.settings.MERCADO_PAGO_ACCESS_TOKEN}",
            "Content-Type": "application/json",
            "X-Idempotency-Key": codigo_referencia,
        }
        payload = {
            "items": [
                {
                    "id": str(plano.id),
                    "title": f"Assinatura VIP - Plano {plano.nome}",
                    "description": plano.descricao,
                    "quantity": 1,
                    "currency_id": "BRL",
                    "unit_price": float(plano.valor),
                }
            ],
            "external_reference": codigo_referencia,
            "metadata": {
                "id_telegram": id_telegram,
                "plano_id": plano.id,
                "cliente_nome": nome_cliente,
            },
        }

        resp = await self.http_client.post(
            f"{self.BASE_URL}/checkout/preferences",
            json=payload,
            headers=headers,
        )
        resp.raise_for_status()
        data = resp.json()
        return codigo_referencia, data["init_point"]

    async def consultar_pagamento(
        self,
        codigo_pagamento: str,
        simular_falha: bool = False,
        valor_esperado: Optional[Decimal] = None,
    ) -> StatusPagamentoMP:
        """
        Consulta pagamentos pelo `external_reference`, ordenando do mais recente ao
        mais antigo e priorizando um pagamento `approved` (caso tenha havido tentativa
        recusada antes de um PIX aprovado).
        """
        if self.settings.is_mp_mock_mode:
            if simular_falha:
                return StatusPagamentoMP(
                    aprovado=False,
                    status_detalhe="rejected (Simulação de saldo insuficiente / PIX expirado)",
                    external_reference=codigo_pagamento,
                )
            return StatusPagamentoMP(
                aprovado=True,
                status_detalhe="approved",
                email_pagador=f"cliente_{codigo_pagamento.lower()}@exemplo.com",
                external_reference=codigo_pagamento,
                payment_id=None,
                valor_pago=valor_esperado,
                moeda="BRL",
            )

        headers = {
            "Authorization": f"Bearer {self.settings.MERCADO_PAGO_ACCESS_TOKEN}",
        }
        resp = await self.http_client.get(
            f"{self.BASE_URL}/v1/payments/search",
            params={
                "external_reference": codigo_pagamento,
                "sort": "date_created",
                "criteria": "desc",
                "limit": 10,
            },
            headers=headers,
        )
        resp.raise_for_status()
        resultados = resp.json().get("results", [])

        if not resultados:
            return StatusPagamentoMP(
                aprovado=False,
                status_detalhe="Pagamento ainda não identificado no Mercado Pago.",
                external_reference=codigo_pagamento,
            )

        escolhido = next(
            (item for item in resultados if item.get("status") == "approved"),
            None,
        ) or next(
            (
                item
                for item in resultados
                if item.get("status") in {"refunded", "charged_back"}
            ),
            resultados[0],
        )
        return self._mapear_pagamento(escolhido)

    async def consultar_pagamento_por_id(
        self, payment_id: str, simular_falha: bool = False
    ) -> StatusPagamentoMP:
        """Consulta diretamente `GET /v1/payments/{id}` usando o `data.id` do webhook."""
        if self.settings.is_mp_mock_mode:
            if simular_falha:
                return StatusPagamentoMP(
                    aprovado=False,
                    status_detalhe="rejected (Simulação)",
                    external_reference=payment_id,
                    payment_id=_parse_int(payment_id),
                )
            return StatusPagamentoMP(
                aprovado=True,
                status_detalhe="approved",
                email_pagador=f"cliente_{payment_id}@exemplo.com",
                external_reference=payment_id,
                payment_id=_parse_int(payment_id),
                valor_pago=None,
                moeda="BRL",
            )

        headers = {
            "Authorization": f"Bearer {self.settings.MERCADO_PAGO_ACCESS_TOKEN}",
        }
        payment_id_safe = quote(str(payment_id), safe="")
        resp = await self.http_client.get(
            f"{self.BASE_URL}/v1/payments/{payment_id_safe}",
            headers=headers,
        )
        resp.raise_for_status()
        return self._mapear_pagamento(resp.json())

    def validar_assinatura_webhook(
        self,
        x_signature: Optional[str],
        x_request_id: Optional[str],
        data_id_query: Optional[str],
        max_age_seconds: Optional[int] = 86400,
    ) -> bool:
        """
        Valida HMAC-SHA256 sobre `id:[data.id];request-id:[x-request-id];ts:[ts];`
        em tempo constante e, após autenticar, aplica a janela anti-replay sobre `ts`.
        """
        secret = self.settings.MERCADO_PAGO_WEBHOOK_SECRET
        if not secret or not x_signature:
            return False

        partes: dict[str, str] = {}
        for item in x_signature.split(","):
            if "=" in item:
                chave, valor = item.split("=", 1)
                partes[chave.strip()] = valor.strip()

        ts = partes.get("ts")
        v1 = partes.get("v1")
        if not ts or not v1:
            return False

        campos: list[str] = []
        if data_id_query:
            campos.append(f"id:{data_id_query.lower()};")
        if x_request_id:
            campos.append(f"request-id:{x_request_id};")
        campos.append(f"ts:{ts};")
        manifest = "".join(campos)

        esperada = hmac.new(
            secret.encode("utf-8"),
            manifest.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        if not hmac.compare_digest(
            esperada.encode("utf-8"),
            v1.lower().encode("utf-8"),
        ):
            return False

        if max_age_seconds is None:
            return True

        try:
            ts_int = int(ts)
        except ValueError:
            return False

        # Trata `ts` tanto em milissegundos (13 dígitos) quanto em segundos (10 dígitos)
        # evita anti-replay
        ts_segundos = ts_int / 1000.0 if ts_int >= 1_000_000_000_000 else float(ts_int)
        idade = time.time() - ts_segundos
        return -300 <= idade <= max_age_seconds