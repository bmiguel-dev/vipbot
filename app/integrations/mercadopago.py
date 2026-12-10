"""
Camada de Integração: Isola toda comunicação HTTP com a API do Mercado Pago.
- Se `MERCADO_PAGO_ACCESS_TOKEN` for o token de exemplo (`TEST-EXEMPLO...`),
  opera em Modo Simulador para permitir testes completos sem conta criada.
- Quando você colocar um token real (`APP_USR-...`), chama a API oficial Checkout Pro.
"""

import uuid
from dataclasses import dataclass
from typing import Optional
import httpx
from app.core.config import Settings
from app.domain.models import Plano


@dataclass
class StatusPagamentoMP:
    aprovado: bool
    status_detalhe: str
    email_pagador: Optional[str] = None


class MercadoPagoGateway:
    BASE_URL = "https://api.mercadopago.com"

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.http_client = http_client

    async def criar_checkout(
        self, id_telegram: int, nome_cliente: str, plano: Plano
    ) -> tuple[str, str]:
        """
        Cria uma preferência de pagamento e retorna `(codigo_pagamento, link_checkout)`.
        """
        codigo_referencia = f"VIP-{id_telegram}-{uuid.uuid4().hex[:8].upper()}"

        if self.settings.is_mp_mock_mode:
            # Link de exemplo funcional para testes locais sem conta Mercado Pago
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
        self, codigo_pagamento: str, simular_falha: bool = False
    ) -> StatusPagamentoMP:
        """
        Consulta o status real do pagamento pelo `external_reference` no Mercado Pago.
        Em modo exemplo, permite testar tanto o caminho de aprovação quanto o de falha.
        """
        if self.settings.is_mp_mock_mode:
            if simular_falha:
                return StatusPagamentoMP(
                    aprovado=False,
                    status_detalhe="rejected (Simulação de saldo insuficiente / PIX expirado)",
                )
            return StatusPagamentoMP(
                aprovado=True,
                status_detalhe="approved",
                email_pagador=f"cliente_{codigo_pagamento.lower()}@exemplo.com",
            )

        headers = {
            "Authorization": f"Bearer {self.settings.MERCADO_PAGO_ACCESS_TOKEN}",
        }
        resp = await self.http_client.get(
            f"{self.BASE_URL}/v1/payments/search",
            params={"external_reference": codigo_pagamento},
            headers=headers,
        )
        resp.raise_for_status()
        resultados = resp.json().get("results", [])

        if not resultados:
            return StatusPagamentoMP(
                aprovado=False,
                status_detalhe="Pagamento ainda não identificado no Mercado Pago.",
            )

        ultimo_pgto = resultados[0]
        status = ultimo_pgto.get("status", "pending")
        payer_email = ultimo_pgto.get("payer", {}).get("email")

        return StatusPagamentoMP(
            aprovado=(status == "approved"),
            status_detalhe=status,
            email_pagador=payer_email,
        )