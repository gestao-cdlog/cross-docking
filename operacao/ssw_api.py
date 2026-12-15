"""Envio de ocorrências ao SSW pela WebAPI.

Documentação: https://ssw.inf.br/ajuda/webapiOcorParceiro.html (recepção de ocorrências)
e https://ssw.inf.br/ajuda/generateToken.html (token, válido por 6 horas).

Pré-requisito no SSW: cadastrar os programas EDI "SSW2269 - WebAPI de Recepção de
Ocorrências de Parceiro" e "SSW2173 - Autoriza geração do token via WebAPI" para o
CNPJ informado em SSW_CNPJ_EDI, e um usuário para a API.

Configuração (variáveis de ambiente): SSW_DOMINIO, SSW_USUARIO, SSW_SENHA,
SSW_CNPJ_EDI e, opcionais, SSW_UNIDADE e SSW_URL (padrão: produção).
"""
import json
import urllib.error
import urllib.request

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

TOKEN_CACHE = "ssw-token"
TOKEN_VALIDADE = 5 * 60 * 60  # o SSW dá 6 h; renova antes


class ErroSSW(Exception):
    pass


def configurado():
    return all([settings.SSW_DOMINIO, settings.SSW_USUARIO, settings.SSW_SENHA, settings.SSW_CNPJ_EDI])


def _post(url, corpo, cabecalhos=None):
    dados = json.dumps(corpo).encode("utf-8")
    req = urllib.request.Request(url, data=dados, method="POST",
                                 headers={"Content-Type": "application/json", **(cabecalhos or {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as erro:
        try:
            return erro.code, json.loads(erro.read().decode("utf-8") or "{}")
        except ValueError:
            return erro.code, {}
    except (urllib.error.URLError, TimeoutError, ValueError) as erro:
        raise ErroSSW(f"SSW fora do ar ou sem resposta: {erro}") from erro


def token(forcar=False):
    if not forcar:
        guardado = cache.get(TOKEN_CACHE)
        if guardado:
            return guardado
    status, resp = _post(f"{settings.SSW_URL}/api/generateToken", {
        "domain": settings.SSW_DOMINIO, "username": settings.SSW_USUARIO,
        "password": settings.SSW_SENHA, "cnpj_edi": settings.SSW_CNPJ_EDI, "force": bool(forcar),
    })
    # o SSW escreve "sucess" (sic)
    if status != 200 or not (resp.get("sucess") or resp.get("success")) or not resp.get("token"):
        raise ErroSSW(f"Token do SSW recusado: {resp.get('message') or status}")
    cache.set(TOKEN_CACHE, resp["token"], TOKEN_VALIDADE)
    return resp["token"]


def montar_corpo(oc):
    nota = oc.nota
    corpo = {
        "cnpjRemetente": oc.ordem.ciclo.cliente.cnpj,
        "nf": {"serieNFe": nota.serie or "1", "numeroNFe": int(nota.numero), "chaveNFe": nota.chave},
        "ocorrencia": {
            "dataHoraEvento": timezone.localtime(oc.ordem.fim_conferencia or timezone.now()).isoformat(timespec="seconds"),
            "codigo": oc.codigo_ssw,
            "descricao": oc.descricao,
            "complemento": oc.complemento,
        },
    }
    if settings.SSW_UNIDADE:
        corpo["ocorrencia"]["unidade"] = settings.SSW_UNIDADE
    return corpo


def enviar_ocorrencia(oc):
    """Envia uma OcorrenciaSSW e grava o resultado nela (sem salvar). Devolve se deu certo."""
    from .models import OcorrenciaSSW

    if not configurado():
        oc.status = OcorrenciaSSW.ERRO
        oc.resposta = "Integração com o SSW não configurada (SSW_DOMINIO, SSW_USUARIO, SSW_SENHA, SSW_CNPJ_EDI)."
        return False
    try:
        corpo = montar_corpo(oc)
        status, resp = _post(f"{settings.SSW_URL}/api/ocorrenciaParceiro", corpo, {"authorization": token()})
        if status == 401:  # token vencido no SSW antes do nosso cache
            status, resp = _post(f"{settings.SSW_URL}/api/ocorrenciaParceiro", corpo, {"authorization": token(forcar=True)})
    except ErroSSW as erro:
        oc.status = OcorrenciaSSW.ERRO
        oc.resposta = str(erro)[:500]
        return False
    oc.resposta = str(resp.get("descricao") or resp.get("message") or status)[:500]
    if status in (200, 201) and str(resp.get("codigo", status)) in ("200", "201"):
        oc.status = OcorrenciaSSW.ENVIADA
        oc.protocolo = str(resp.get("protocolo") or "")[:40]
        oc.enviada_em = timezone.now()
        return True
    oc.status = OcorrenciaSSW.ERRO
    return False
