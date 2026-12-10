"""
Camada de Domínio: Exceções semânticas de negócio.
Permitem que os handlers respondam mensagens amigáveis sem expor erros internos.
"""


class BotVipError(Exception):
    """Classe base para erros de regra de negócio."""


class UsuarioBanidoError(BotVipError):
    """Disparada quando um usuário com status 'banido' tenta assinar."""


class PlanoNaoEncontradoError(BotVipError):
    """Disparada quando o plano selecionado não existe ou foi desativado."""


class CodigoJaResgatadoError(BotVipError):
    """Disparada quando tentam reutilizar um código PIX/transação já resgatado."""


class EmailJaUtilizadoError(BotVipError):
    """Disparada quando o e-mail do comprovante já está vinculado a outro Telegram ID."""


class PagamentoNaoAprovadoError(BotVipError):
    """Disparada quando o pagamento ainda está pendente, expirado ou foi recusado."""