"""
Camada de Domínio: Modelos de dados imutáveis/tipados trafegados entre
Repositories, Services e Handlers do Bot.
"""

from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional
from pydantic import BaseModel


class Plano(BaseModel):
    id: int
    nome: str
    duracao_dias: int
    valor: Decimal
    descricao: str
    ativo: bool = True


class Cliente(BaseModel):
    id: int
    id_telegram: int
    nome: str
    plano_id: Optional[int] = None
    data_vencimento: Optional[datetime] = None
    proximo_plano_id: Optional[int] = None
    status: Literal["frio", "ativo", "banido", "vencido"] = "frio"
    criado_em: Optional[datetime] = None


class AssinanteDetalhado(Cliente):
    """Cliente enriquecido com o nome do plano atual e do próximo plano (via JOIN)."""
    plano_nome: Optional[str] = None
    proximo_plano_nome: Optional[str] = None


class Transacao(BaseModel):
    id: int
    codigo: str
    email: Optional[str] = None
    id_telegram: int
    plano_id: int
    valor: Decimal
    status: Literal["pendente", "aprovado", "recusado", "resgatado", "reembolsado"]
    eh_renovacao: bool = False
    eh_primeira_compra: bool = False
    criado_em: Optional[datetime] = None
    pago_em: Optional[datetime] = None
    reembolsado_em: Optional[datetime] = None


class CheckoutInfo(BaseModel):
    """Retorno estruturado ao gerar uma cobrança no Mercado Pago."""
    codigo_pagamento: str
    link_pagamento: str
    plano: Plano

class ConfirmacaoAssinaturaResult(BaseModel):
    id_telegram: int
    plano_nome: str
    nova_data_vencimento: datetime
    agendado_como_proximo: bool = False


class RelatorioVendas(BaseModel):
    vendas_hoje: int = 0
    vendas_ontem: int = 0
    qtd_plano_anual: int = 0
    qtd_plano_semestral: int = 0
    qtd_plano_mensal: int = 0
    qtd_renovacoes: int = 0


class ResultadoBroadcast(BaseModel):
    total_destinatarios: int
    enviados: int
    falhas: int